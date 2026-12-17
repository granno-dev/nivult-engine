from __future__ import annotations

import gzip
import inspect
import json
import re
import uuid
from types import SimpleNamespace

import pytest

from nivult.ats import esporta
from nivult.ats.export_quality import InvariantError, scrivi_indice


def _colonne(*nomi: str):
    return [SimpleNamespace(name=nome) for nome in nomi]


class _ExportCursor:
    def __init__(self, conn):
        self.conn = conn
        self.righe = []
        self.description = _colonne("id")

    def __enter__(self):
        self.conn.cursor_aperti += 1
        return self

    def __exit__(self, *_args):
        self.conn.cursor_aperti -= 1

    def execute(self, sql, params):
        self.conn.queries.append((sql, params))
        limite = params[-1]
        if len(self.conn.queries) == 1:
            self.righe = [(i,) for i in range(limite)]
        elif self.conn.residui:
            self.righe = self.conn.residui.pop(0)
        else:
            self.righe = []

    def fetchall(self):
        return self.righe


class _ExportConn:
    def __init__(self, residui=None):
        self.cursor_aperti = 0
        self.queries = []
        self.residui = list(residui or [])

    def cursor(self):
        return _ExportCursor(self)


class _KeysetCursor:
    def __init__(self, conn, nomi, pagine):
        self.conn = conn
        self.description = _colonne(*nomi)
        self.pagine = pagine
        self.righe = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def execute(self, sql, params):
        self.conn.queries.append((sql, params))
        self.righe = self.pagine.pop(0) if self.pagine else []

    def fetchall(self):
        return self.righe


class _KeysetConn:
    def __init__(self, nomi, pagine):
        self.nomi = nomi
        self.pagine = list(pagine)
        self.queries = []

    def cursor(self):
        return _KeysetCursor(self, self.nomi, self.pagine)


def test_export_sample_is_one_bounded_query_and_closes_cursor():
    conn = _ExportConn()
    blocchi = list(esporta._blocchi_keyset(
        conn, "SELECT id FROM ats_jobs", "WHERE expired_at IS NULL",
        chiave="id", massimo=500))
    assert len(blocchi) == 1
    assert len(blocchi[0]) == 500
    assert len(conn.queries) == 1
    sql, params = conn.queries[0]
    assert "ORDER BY id LIMIT %s" in sql
    assert params == (500,)
    assert conn.cursor_aperti == 0


def test_export_keyset_advances_without_holding_cursor_between_blocks():
    conn = _ExportConn(residui=[[(2,)]])
    blocchi = []
    for blocco in esporta._blocchi_keyset(
            conn, "SELECT id FROM ats_jobs", "WHERE kind = %s", ("x",),
            chiave="id", dimensione=2):
        assert conn.cursor_aperti == 0
        blocchi.append(blocco)
    assert blocchi == [[(0,), (1,)], [(2,)]]
    assert conn.queries[0][1] == ("x", 2)
    assert conn.queries[1][1] == ("x", 1, 2)
    assert "AND id > %s" in conn.queries[1][0]


def test_blocchi_keyset_non_accetta_piu_indice_posizionale():
    assert "indice_id" not in inspect.signature(esporta._blocchi_keyset).parameters


@pytest.mark.parametrize("posizione_id", [0, 2, 4])
def test_blocchi_keyset_trova_chiave_per_nome_su_tre_pagine(posizione_id):
    ids = [uuid.uuid4() for _ in range(5)]
    nomi = ["paese", "nome", "extra1", "extra2"]
    nomi.insert(posizione_id, "id")
    pagine = []
    for inizio in (0, 2, 4):
        pagina = []
        for i in ids[inizio:inizio + 2]:
            riga = ["FR", "Acme", "x", "y"]
            riga.insert(posizione_id, i)
            pagina.append(tuple(riga))
        pagine.append(pagina)
    conn = _KeysetConn(nomi, pagine)

    blocchi = list(esporta._blocchi_keyset(
        conn, "SELECT ... FROM ats_companies ac", "WHERE true",
        chiave="ac.id", dimensione=2))

    assert [len(b) for b in blocchi] == [2, 2, 1]
    assert [r[posizione_id] for b in blocchi for r in b] == ids
    assert len(conn.queries) == 3
    assert "AND ac.id > %s" not in conn.queries[0][0]
    assert conn.queries[1][1] == (ids[1], 2)
    assert conn.queries[2][1] == (ids[3], 2)


def test_blocchi_keyset_alias_dedicato_chiave_vince_su_colonne_omonime():
    ids = [uuid.uuid4() for _ in range(4)]
    pagine = [
        [("FR", uuid.uuid4(), ids[0]), ("DE", uuid.uuid4(), ids[1])],
        [("IT", uuid.uuid4(), ids[2]), ("ES", uuid.uuid4(), ids[3])],
        [],
    ]
    conn = _KeysetConn(["country", "id", "_chiave"], pagine)
    list(esporta._blocchi_keyset(
        conn, "SELECT ac.country, ad.id, ac.id AS _chiave FROM ats_companies ac",
        "WHERE true", chiave="ac.id", dimensione=2))
    assert conn.queries[1][1] == (ids[1], 2)


@pytest.mark.parametrize("nomi", [
    ["country", "company_id"],
    ["id", "id"],
])
def test_blocchi_keyset_rifiuta_chiave_assente_o_ambigua(nomi):
    conn = _KeysetConn(nomi, [[tuple([uuid.uuid4()] * len(nomi))]])
    with pytest.raises(InvariantError, match="chiave keyset"):
        list(esporta._blocchi_keyset(
            conn, "SELECT ...", "WHERE true", chiave="ac.id", dimensione=2))


def _voci_select(sql: str) -> list[str]:
    select = sql.lstrip()
    assert select.upper().startswith("SELECT ")
    corpo = select[7:]
    fine = re.search(r"\bFROM\b", corpo, re.IGNORECASE).start()
    lista = corpo[:fine]
    voci, profondita, inizio, apice = [], 0, 0, None
    i = 0
    while i < len(lista):
        ch = lista[i]
        if apice:
            if ch == apice:
                if i + 1 < len(lista) and lista[i + 1] == apice:
                    i += 1
                else:
                    apice = None
        elif ch in ("'", '"'):
            apice = ch
        elif ch == "(":
            profondita += 1
        elif ch == ")":
            profondita -= 1
        elif ch == "," and profondita == 0:
            voci.append(" ".join(lista[inizio:i].split()))
            inizio = i + 1
        i += 1
    voci.append(" ".join(lista[inizio:].split()))
    return voci


def test_aziende_select_lega_indici_posizionali_e_chiave():
    voci = _voci_select(esporta.AZIENDE_SELECT.format(join_campione=""))
    assert len(voci) == esporta._N_COLONNE_AZIENDE
    attesi = {
        "_I_COUNTRY": "ac.country",
        "_I_LOGO_DOMAIN": "ac.logo_domain",
        "_I_SITE_DOMAIN": "ac.site_domain",
        "_I_SIZE_RANGE": "ad.size_range",
        "_I_SIZE_DA": "ad.size_da",
        "_I_LOCATIONS": "ad.locations",
        "_I_HQ_PAESE": "ad.hq_country",
        "_I_HQ_DA": "ad.hq_da",
        "_I_FONDATA": "ad.founded",
        "_I_FONDATA_DA": "ad.founded_da",
        "_I_PDL_SIZE": "ac.pdl_size",
        "_I_COMPANY_ID": "ac.id",
        "_I_COUNTRY_SOURCE": "ac.country_source",
        "_I_REG_COUNTRY": "reg.country AS reg_country",
    }
    for costante, espressione in attesi.items():
        assert voci[getattr(esporta, costante)] == espressione, costante
    assert voci[esporta._I_INDUSTRY].startswith("COALESCE(ac.industry_reg")
    assert voci[esporta._I_INDUSTRY_SOURCE].endswith(
        "WHEN ac.industry_mix IS NOT NULL THEN 'job_mix' END")
    assert voci[esporta._I_INDUSTRY_SENZA_PDL].endswith("AS industry_senza_pdl")
    assert voci[esporta._I_INDUSTRY_SOURCE_SENZA_PDL].endswith(
        "AS industry_source_senza_pdl")


def _nomi_output_aziende() -> list[str]:
    nomi = []
    for voce in _voci_select(esporta.AZIENDE_SELECT.format(join_campione="")):
        alias = re.search(r"\s+AS\s+([A-Za-z_][A-Za-z0-9_]*)$", voce, re.IGNORECASE)
        if alias:
            nomi.append(alias.group(1))
        elif re.fullmatch(r"[a-z_]+\.[a-z_]+", voce):
            nomi.append(voce.split(".", 1)[1])
        elif voce.upper() == "NULL":
            nomi.append("?column?")
        else:
            nomi.append(voce.split("(", 1)[0].strip().casefold())
    return nomi


def test_aziende_pagina_tre_pagine_con_descrizione_reale(monkeypatch, tmp_path):
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))
    monkeypatch.setattr(esporta, "RUN_DATE", "2026-12-15")
    monkeypatch.setattr(esporta, "RUN_ID", "0123456789ab")
    monkeypatch.setattr(esporta.CancelloPdl, "da_connessione",
                        classmethod(lambda cls, conn: None))
    blocco_originale = esporta._blocchi_keyset

    def blocco_piccolo(conn, select, where, params=(), **kwargs):
        return blocco_originale(conn, select, where, params, dimensione=2, **kwargs)

    monkeypatch.setattr(esporta, "_blocchi_keyset", blocco_piccolo)

    tenants = []
    righe_db = []
    for i in range(5):
        cid = uuid.uuid4()
        tenants.append((cid, f"acme-{i}"))
        r = [None] * esporta._N_COLONNE_AZIENDE
        r[0], r[1], r[2], r[3] = "greenhouse", f"acme-{i}", f"Acme {i}", "IT"
        r[esporta._I_COMPANY_ID] = cid
        righe_db.append(tuple(r))
    conn = _KeysetConn(
        _nomi_output_aziende(), [righe_db[0:2], righe_db[2:4], righe_db[4:5]])

    class _ConnCtx:
        def __enter__(self):
            return conn

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(esporta.psycopg, "connect", lambda *_a, **_k: _ConnCtx())
    indice = esporta.indice_nuovo()
    for i in range(5):
        esporta.aggiorna_indice(indice, {
            "ats": "greenhouse", "company_slug": f"acme-{i}",
            "company": f"Acme {i}", "country": "IT",
        })
    indice_path = str(tmp_path / "indice.json.gz")
    scrivi_indice(indice_path, indice)

    assert esporta.aziende("dsn-finto", indice_path=indice_path) == 5
    query_aziende = [q for q in conn.queries if "FROM ats_companies ac" in q[0]]
    assert len(query_aziende) == 3
    assert query_aziende[1][1] == (tenants[1][0], 2)
    assert query_aziende[2][1] == (tenants[3][0], 2)
    with gzip.open(tmp_path / "aziende-segnali-2026-12-15-0123456789ab.jsonl.gz",
                   "rt", encoding="utf-8") as f:
        righe = [json.loads(linea) for linea in f]
    assert [r["company_slug"] for r in righe] == [f"acme-{i}" for i in range(5)]


def test_attive_sample_uses_autocommit_and_sql_limit(monkeypatch, tmp_path):
    seen = {}

    class _Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, sql):
            seen["set"] = sql

    def connect(_dsn, **kwargs):
        seen["connect"] = kwargs
        return _Connection()

    def blocchi(*_args, **kwargs):
        seen["blocchi"] = kwargs
        return [[object()] * 500]

    monkeypatch.setattr(esporta.psycopg, "connect", connect)
    monkeypatch.setattr(esporta, "_blocchi_keyset", blocchi)
    monkeypatch.setattr(esporta, "_benchmark", lambda _conn: {})
    monkeypatch.setattr(esporta, "sorgente_tecnologie", lambda _conn:
                        esporta.SorgenteTecnologie("tecnologie_v1", "schema JT assente"))
    monkeypatch.setattr(esporta, "carica_proiezione_sicura", lambda _conn: None)
    monkeypatch.setattr(esporta, "_riga_attiva", lambda *_args, **_kwargs: {
        "country": "IT", "ats": "greenhouse", "first_seen": None,
        "has_salary": False, "description": "", "salary_text": None,
    })
    monkeypatch.setattr(esporta, "valida_job_sample", lambda *_args: None)
    monkeypatch.setattr(esporta, "aggiorna_indice", lambda *_args: None)
    monkeypatch.setattr(esporta, "scrivi_indice", lambda *_args: None)
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))

    assert esporta.attive("postgresql://test", campione=500) == 500
    assert seen["connect"]["autocommit"] is True
    assert seen["set"] == "SET enable_mergejoin = off"
    assert seen["blocchi"]["massimo"] == 2000
    assert seen["blocchi"]["chiave"] == "j.id"
    manifest = json.loads((tmp_path / "manifest-campione.json").read_text())
    assert manifest["technology_source"] == "tecnologie_v1"
    assert manifest["technology_fallback"] is True
    assert manifest["technology_fallback_reason"] == "schema JT assente"


def test_full_export_omits_delta_hash_join_but_delta_keeps_it():
    assert "ats_delta_hash" not in esporta._ATTIVE_SELECT
    assert "NULL AS content_hash" in esporta._ATTIVE_SELECT
    assert "ats_delta_hash h ON h.job_id = j.id" in esporta._ATTIVE_SELECT_DELTA
    assert "h.content_hash" in esporta._ATTIVE_SELECT_DELTA


def test_export_lock_skips_overlapping_run_and_preserves_lockfile(monkeypatch, tmp_path):
    lock = tmp_path / "export.lock"
    monkeypatch.setattr(esporta, "LOCK_PATH", str(lock))
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path / "exports"))
    monkeypatch.setattr(esporta, "attive", lambda *_args: 1 / 0)
    with lock.open("w") as primo:
        esporta.fcntl.flock(primo, esporta.fcntl.LOCK_EX | esporta.fcntl.LOCK_NB)
        assert esporta.main(["--attive"]) == 0
    assert lock.exists()


def test_export_lock_is_held_for_whole_run_and_released_after(monkeypatch, tmp_path):
    # incidente 17/12/2026: cambiare solo LOCK_PATH lasciava CARTELLA sul
    # default /opt/nivult/exports e _pulisce_resti_orfani cancellava la
    # staging viva. Entrambi i percorsi devono stare su tmp_path.
    lock = tmp_path / "export.lock"
    cartella = tmp_path / "exports"
    monkeypatch.setattr(esporta, "LOCK_PATH", str(lock))
    monkeypatch.setattr(esporta, "CARTELLA", str(cartella))
    visti = []

    def coppia(*_args):
        with lock.open() as altro:
            try:
                esporta.fcntl.flock(
                    altro, esporta.fcntl.LOCK_EX | esporta.fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise AssertionError("lock non esclusivo durante l'export")
        return 0, 0

    def pulizia(lock_fd):
        assert esporta._lock_tenuto_da_noi(lock_fd) is True
        visti.append(lock_fd)

    monkeypatch.setattr(esporta, "esporta_coppia", coppia)
    monkeypatch.setattr(esporta, "_pulisce_resti_orfani", pulizia)
    assert esporta.main(["--attive", "--aziende"]) == 0
    assert len(visti) == 1
    with lock.open() as altro:
        esporta.fcntl.flock(altro, esporta.fcntl.LOCK_EX | esporta.fcntl.LOCK_NB)
    assert lock.exists()
