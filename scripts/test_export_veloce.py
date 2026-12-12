"""Banco degli interruttori di velocita' dell'export — senza database.

Cosa copre (tutto locale, niente Postgres, niente DuckDB):
  - _apri con NIVULT_EXPORT_PIGZ=1 scrive gzip leggibile il cui CONTENUTO
    decompresso e' identico a quello del gzip di default;
  - _blocchi_keyset_prefetch produce esattamente gli stessi blocchi/righe e
    la stessa sequenza SQL del _blocchi_keyset seriale, e chiude la
    connessione del thread quando il consumatore finisce (o abbandona);
  - scripts/verifica_parita_export.py: parita su file uguali, diagnosi su
    file diversi, exit code 0/1.
"""

from __future__ import annotations

import gzip
import importlib.util
import os
import sys

from nivult.ats import esporta

_SPEC = importlib.util.spec_from_file_location(
    "verifica_parita_export", os.path.join(os.path.dirname(__file__), "verifica_parita_export.py")
)
parita = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault("verifica_parita_export", parita)
_SPEC.loader.exec_module(parita)


class _FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params):
        self.conn.query.append((sql, params))
        limite = params[-1]
        dopo = params[-2] if len(params) > 1 else None
        tutte = [(i, f"riga-{i}") for i in range(self.conn.totale)]
        base = [r for r in tutte if dopo is None or r[0] > dopo]
        self.conn.finestre.append((dopo, len(base[:limite])))
        self.righe = base[:limite]

    def fetchall(self):
        return self.righe


class _FakeConn:
    def __init__(self, totale):
        self.totale = totale
        self.query = []
        self.finestre = []
        self.chiusa = False

    def cursor(self):
        return _FakeCursor(self)

    def close(self):
        self.chiusa = True


def _scrivi_gzip(percorso, righe, compresslevel=1):
    with gzip.open(percorso, "wt", encoding="utf-8", compresslevel=compresslevel) as f:
        f.writelines(righe)


def _scrivi_pigz(percorso, righe):
    from nivult.ats.export_io import PigzWriter

    writer = PigzWriter(percorso)
    try:
        for riga in righe:
            writer.write(riga)
    finally:
        writer.close()


def test_pigz_contenuto_identico_a_gzip(tmp_path):
    righe = [f'{{"id": "{i}", "descr": "test àèìòù <b>{i}</b>"}}\n' for i in range(500)]
    p_std = tmp_path / "std.jsonl.gz"
    p_pigz = tmp_path / "pigz.jsonl.gz"
    _scrivi_gzip(str(p_std), righe)
    _scrivi_pigz(str(p_pigz), righe)
    with gzip.open(p_pigz, "rt", encoding="utf-8") as f:
        assert f.readlines() == righe
    with open(p_pigz, "rb") as f:
        assert f.read(2) == b"\x1f\x8b", "pigz deve produrre stream gzip valido"


def test_apri_rispetta_interruttore_pigz(tmp_path, monkeypatch):
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))
    monkeypatch.delenv("NIVULT_EXPORT_PIGZ", raising=False)
    _percorso, f = esporta._apri("offerte-attive", fast=False)
    assert type(f).__name__ == "TextIOWrapper", "default: gzip in testo come prima"
    f.write('{"a": 1}\n')
    f.close()
    monkeypatch.setenv("NIVULT_EXPORT_PIGZ", "1")
    percorso2, f2 = esporta._apri("offerte-attive", fast=False)
    assert type(f2).__name__ == "PigzWriter", "interruttore acceso: pigz"
    f2.write('{"a": 1}\n')
    f2.close()
    with gzip.open(percorso2 + ".tmp", "rt", encoding="utf-8") as f:
        assert f.read() == '{"a": 1}\n'


def test_prefetch_stessi_blocchi_stessa_sql():
    totale = 4500
    dimensione = 2000
    conn_seriale = _FakeConn(totale)
    blocchi_seriali = list(
        esporta._blocchi_keyset(
            conn_seriale, "SELECT x", "WHERE vivo", chiave="j.id", dimensione=dimensione
        )
    )
    aperte = []

    def connect():
        conn = _FakeConn(totale)
        aperte.append(conn)
        return conn

    blocchi_prefetch = list(
        esporta._blocchi_keyset_prefetch(
            connect, "SELECT x", "WHERE vivo", chiave="j.id", dimensione=dimensione
        )
    )
    assert blocchi_prefetch == blocchi_seriali
    assert [q for q in conn_seriale.query] == [q for q in aperte[0].query]
    assert aperte[0].chiusa, "la connessione del prefetch si chiude a fine"
    assert len(aperte) == 1, "una sola connessione nel thread"


def test_prefetch_chiude_all_abandoned():
    generator = esporta._blocchi_keyset_prefetch(
        lambda: _FakeConn(10), "SELECT x", "WHERE vivo", chiave="j.id", dimensione=5
    )
    aperte = []

    def connect():
        conn = _FakeConn(10)
        aperte.append(conn)
        return conn

    generator = esporta._blocchi_keyset_prefetch(
        connect, "SELECT x", "WHERE vivo", chiave="j.id", dimensione=5
    )
    next(generator)
    generator.close()
    assert aperte[0].chiusa, "connessione chiusa anche se il consumatore abbandona"


def test_prefetch_propaga_errori():
    class _Boom(Exception):
        pass

    def connect():
        raise _Boom("connessione impossibile")

    generator = esporta._blocchi_keyset_prefetch(connect, "SELECT x", "WHERE vivo", chiave="j.id")
    try:
        next(generator)
    except _Boom:
        pass
    else:
        raise AssertionError("l'errore del thread deve arrivare al consumatore")


def test_prefetch_sovrappone_fetch_al_processing():
    import threading

    elaborazione = threading.Event()
    fetch_sovrapposto = threading.Event()

    class _CursorSpiato(_FakeCursor):
        def execute(self, sql, params):
            if elaborazione.is_set():
                fetch_sovrapposto.set()
            super().execute(sql, params)

    class _ConnSpiata(_FakeConn):
        def cursor(self):
            return _CursorSpiato(self)

    blocchi = []
    for i, blocco in enumerate(esporta._blocchi_keyset_prefetch(
            lambda: _ConnSpiata(6000), "SELECT x", "WHERE vivo", chiave="j.id", dimensione=2000)):
        blocchi.append(blocco)
        if i == 0:
            elaborazione.set()
            fetch_sovrapposto.wait(timeout=1.0)
            elaborazione.clear()
    assert len(blocchi) == 3
    assert fetch_sovrapposto.is_set(), "il blocco k+1 deve essere richiesto mentre si elabora il blocco k"


def test_attive_prefetch_eredita_set_sessione(monkeypatch, tmp_path):
    monkeypatch.setenv("NIVULT_EXPORT_PREFETCH", "1")
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))
    catturato = {}

    class _Conn:
        def __init__(self):
            self.set_eseguiti = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, sql):
            self.set_eseguiti.append(sql)

    def connect(_dsn, **_kwargs):
        return _Conn()

    def fake_prefetch(connect_fn, *_args, **_kwargs):
        catturato["conn_prefetch"] = connect_fn()
        return []

    monkeypatch.setattr(esporta.psycopg, "connect", connect)
    monkeypatch.setattr(esporta, "_blocchi_keyset_prefetch", fake_prefetch)
    monkeypatch.setattr(esporta, "_benchmark", lambda _conn: {})
    monkeypatch.setattr(esporta, "sorgente_tecnologie", lambda _conn:
                        esporta.SorgenteTecnologie("tecnologie_v1", "schema JT assente"))
    monkeypatch.setattr(esporta, "carica_proiezione_sicura", lambda _conn: None)
    monkeypatch.setattr(esporta, "aggiorna_indice", lambda *_args: None)
    monkeypatch.setattr(esporta, "scrivi_indice", lambda *_args: None)

    assert esporta.attive("postgresql://test") == 0
    assert catturato["conn_prefetch"].set_eseguiti == ["SET enable_mergejoin = off"]


def test_parita_script_file_uguali(tmp_path, capsys):
    righe = [f'{{"id": {i}}}\n' for i in range(100)]
    a = tmp_path / "a.jsonl.gz"
    b = tmp_path / "b.jsonl.gz"
    _scrivi_gzip(str(a), righe)
    _scrivi_pigz(str(b), righe)
    assert parita.main([str(a), str(b), "--campione", "10"]) == 0
    out = capsys.readouterr().out
    assert "PARITÀ OK" in out
    assert "identiche byte per byte" in out


def test_parita_script_file_diversi(tmp_path):
    a = tmp_path / "a.jsonl.gz"
    b = tmp_path / "b.jsonl.gz"
    _scrivi_gzip(str(a), ['{"id": 1}\n'])
    _scrivi_gzip(str(b), ['{"id": 2}\n'])
    assert parita.main([str(a), str(b)]) == 1


def test_parita_script_diagnosi_campione(tmp_path, capsys):
    a = tmp_path / "a.jsonl.gz"
    b = tmp_path / "b.jsonl.gz"
    _scrivi_gzip(str(a), ['{"id": 1, "x": "abc"}\n', '{"id": 2}\n'])
    _scrivi_gzip(str(b), ['{"id": 1, "x": "abd"}\n', '{"id": 2}\n'])
    assert parita.main([str(a), str(b), "--campione", "5"]) == 1
    out = capsys.readouterr().out
    assert "riga 1" in out and "byte" in out


def _scrivi_righe_dict(percorso, righe):
    import json as _json

    with gzip.open(percorso, "wt", encoding="utf-8") as f:
        for riga in righe:
            f.write(_json.dumps(riga) + "\n")


def test_per_id_identici(tmp_path):
    righe = [{"id": str(i), "title": f"t{i}", "updated_at": "2026-12-11"} for i in range(50)]
    a = tmp_path / "a.jsonl.gz"
    b = tmp_path / "b.jsonl.gz"
    _scrivi_righe_dict(str(a), righe)
    _scrivi_righe_dict(str(b), righe)
    assert parita.main([str(a), str(b), "--per-id", "--campione", "0"]) == 0


def test_per_id_solo_volatili(tmp_path, capsys):
    base = [
        {
            "id": str(i),
            "title": f"t{i}",
            "updated_at": "2026-12-11T10:00",
            "last_seen": "2026-12-11",
            "applicants_count": 3,
        }
        for i in range(50)
    ]
    mutate = [
        dict(r, updated_at="2026-12-11T16:00", applicants_count=4) if r["id"] == "7" else r
        for r in base
    ]
    a = tmp_path / "a.jsonl.gz"
    b = tmp_path / "b.jsonl.gz"
    _scrivi_righe_dict(str(a), base)
    _scrivi_righe_dict(str(b), mutate)
    assert parita.main([str(a), str(b), "--per-id", "--campione", "0"]) == 0
    out = capsys.readouterr().out
    assert "SOLO nei campi volatili" in out


def test_per_id_diff_non_volatile(tmp_path, capsys):
    base = [{"id": str(i), "title": f"t{i}"} for i in range(10)]
    mutate = [dict(r, title="ALTRO") if r["id"] == "3" else r for r in base]
    a = tmp_path / "a.jsonl.gz"
    b = tmp_path / "b.jsonl.gz"
    _scrivi_righe_dict(str(a), base)
    _scrivi_righe_dict(str(b), mutate)
    assert parita.main([str(a), str(b), "--per-id", "--campione", "0"]) == 1
    out = capsys.readouterr().out
    assert "NON VOLATILI" in out and "title" in out


def test_per_id_insieme_diverso(tmp_path):
    base = [{"id": str(i)} for i in range(10)]
    a = tmp_path / "a.jsonl.gz"
    b = tmp_path / "b.jsonl.gz"
    _scrivi_righe_dict(str(a), base)
    _scrivi_righe_dict(str(b), base[:-1])
    assert parita.main([str(a), str(b), "--per-id", "--campione", "0"]) == 2
