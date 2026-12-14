from contextlib import nullcontext

import psycopg
import pytest

from nivult.ats import backfill_concurrency as bc


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self):
        self.calls = []
        self.rollback_count = 0

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return _Rows([])

    def rollback(self):
        self.rollback_count += 1


def test_prepare_threshold_disabilitato_e_lock_timeout():
    catturati = {}

    def connect(dsn, **kwargs):
        catturati.update(kwargs)

    original = bc.psycopg.connect
    bc.psycopg.connect = connect
    try:
        assert bc.connect("postgresql://test") is None
    finally:
        bc.psycopg.connect = original
    assert catturati["prepare_threshold"] is None
    assert catturati["autocommit"] is True
    conn = _Conn()
    bc.set_lock_timeout(conn, 2)
    assert "lock_timeout" in conn.calls[0][0]
    assert conn.calls[0][1] == ("2s",)


def test_first_after_sono_statement_distinti_e_max_cursore():
    conn = _Conn()
    bc.keyset_rows(conn, first_sql="FIRST", after_sql="AFTER", after=None)
    bc.keyset_rows(conn, first_sql="FIRST", after_sql="AFTER", after="uuid-1")
    assert [call[0] for call in conn.calls] == ["FIRST", "AFTER"]
    assert bc.next_after([{"id": "b"}, {"id": "a"}]) == "b"
    assert bc.next_after([]) is None


def test_retry_40p01_e_55p03_rollback_e_contatori(monkeypatch):
    monkeypatch.setattr(bc.time, "sleep", lambda _: None)
    for cls, code, key in (
            (psycopg.errors.DeadlockDetected, "40P01", "retry_40P01"),
            (psycopg.errors.LockNotAvailable, "55P03", "retry_55P03")):
        conn = _Conn()
        conn.transaction = nullcontext
        stats = {}
        tentativi = 0

        def callback(cls=cls, code=code):
            nonlocal tentativi
            tentativi += 1
            if tentativi == 1:
                errore = cls("lock")
                errore.sqlstate = code
                raise errore
            return "ok"

        assert bc.write_with_retry(conn, callback, stats) == "ok"
        assert conn.rollback_count == 1
        assert stats[key] == 1


def test_statement_timeout_non_viene_mascherato():
    conn = _Conn()
    conn.transaction = nullcontext
    with pytest.raises(psycopg.errors.QueryCanceled):
        bc.write_with_retry(conn, lambda: (_ for _ in ()).throw(
            psycopg.errors.QueryCanceled("57014")), {})
    assert conn.rollback_count == 0


def test_locked_update_usa_target_skip_locked_e_idempotenza():
    class Conn(_Conn):
        def execute(self, sql, params=()):
            self.calls.append((sql, params))
            return _Rows([("id-1",)])

    conn = Conn()
    result = bc.locked_update_jsonb(
        conn, table="ats_jobs", records=[{"id": "id-1", "title": "Nuovo"}],
        fields={"title": "text"})
    assert result == {"id-1"}
    sql = conn.calls[0][0]
    assert "FOR NO KEY UPDATE OF t SKIP LOCKED" in sql
    assert "ORDER BY t.id" in sql
    assert "t.title IS DISTINCT FROM i.title" in sql
    assert "GROUP BY" not in sql
    assert "SELECT DISTINCT" not in sql
    assert bc.skipped_ids(["a", "b"], ["a"]) == {"b"}


def test_3a_categoria_sporca_non_rende_il_job_pulito_uno_skipped(monkeypatch):
    from nivult.ats import backfill_wave3a as wave3a

    monkeypatch.setattr(wave3a, "geografia_pubblica", lambda *_args, **_kwargs: {
        "country": "IT", "city": None, "remote_scope": None,
        "geoname_id": None, "geo_status": "unresolved",
    })
    row = {
        "id": "job-1", "location": "Milano", "country": "IT", "city": None,
        "state": None, "seniority": None, "remote": None, "employment_type": None,
        "remote_scope": None, "geoname_id": None, "geo_snapshot_version": "snapshot",
        "geo_status": "unresolved", "dq_version": wave3a.VERSIONE,
        "classification_job_id": "job-1", "family": "Not a family",
        "detail_job_id": None,
    }
    prepared = wave3a._prepara_lavori([row], "snapshot")
    assert prepared["jobs"] == []
    assert prepared["categories"] == [{"job_id": "job-1", "family": None}]
    assert bc.skipped_ids(
        (record["id"] for record in prepared["jobs"]), set()) == set()
