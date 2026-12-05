from __future__ import annotations

import json

from nivult.ats import esporta


class _ExportCursor:
    def __init__(self, conn):
        self.conn = conn
        self.righe = []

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
    monkeypatch.setattr(esporta, "attive", lambda *_args: 1 / 0)
    with lock.open("w") as primo:
        esporta.fcntl.flock(primo, esporta.fcntl.LOCK_EX | esporta.fcntl.LOCK_NB)
        assert esporta.main(["--attive"]) == 0
    assert lock.exists()


def test_export_lock_is_held_for_whole_run_and_released_after(monkeypatch, tmp_path):
    lock = tmp_path / "export.lock"
    monkeypatch.setattr(esporta, "LOCK_PATH", str(lock))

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

    monkeypatch.setattr(esporta, "esporta_coppia", coppia)
    assert esporta.main(["--attive", "--aziende"]) == 0
    with lock.open() as altro:
        esporta.fcntl.flock(altro, esporta.fcntl.LOCK_EX | esporta.fcntl.LOCK_NB)
    assert lock.exists()
