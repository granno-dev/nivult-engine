from __future__ import annotations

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

    def connect(_dsn, **kwargs):
        seen["connect"] = kwargs
        return _Connection()

    def blocchi(*_args, **kwargs):
        seen["blocchi"] = kwargs
        return [[object()] * 500]

    monkeypatch.setattr(esporta.psycopg, "connect", connect)
    monkeypatch.setattr(esporta, "_blocchi_keyset", blocchi)
    monkeypatch.setattr(esporta, "_benchmark", lambda _conn: {})
    monkeypatch.setattr(esporta, "carica_proiezione_sicura", lambda _conn: None)
    monkeypatch.setattr(esporta, "_riga_attiva", lambda *_args: {
        "country": "IT", "ats": "greenhouse", "first_seen": None,
        "has_salary": False, "description": "", "salary_text": None,
    })
    monkeypatch.setattr(esporta, "valida_job_sample", lambda *_args: None)
    monkeypatch.setattr(esporta, "aggiorna_indice", lambda *_args: None)
    monkeypatch.setattr(esporta, "scrivi_indice", lambda *_args: None)
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))

    assert esporta.attive("postgresql://test", campione=500) == 500
    assert seen["connect"]["autocommit"] is True
    assert seen["blocchi"]["massimo"] == 2000
    assert seen["blocchi"]["chiave"] == "j.id"
