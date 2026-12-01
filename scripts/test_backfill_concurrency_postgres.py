import argparse
import os
import re
import uuid

import psycopg
import pytest

from nivult import migrate
from nivult.ats import backfill_wave3a, backfill_wave3b, backfill_wave3c
from nivult.ats.backfill_concurrency import (
    connect,
    locked_update_jsonb,
    set_lock_timeout,
)

DSN = os.environ.get("NIVULT_TEST_ATS_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="richiede PostgreSQL 17 ATS isolato")


class Capture:
    def __init__(self, conn):
        self.conn = conn
        self.sql = None

    def execute(self, sql, params=()):
        self.sql = sql
        return self.conn.execute(sql, params)


@pytest.fixture(scope="module")
def seeded_db():
    original = migrate.discover
    migrate.discover = lambda: [m for m in original() if m.version >= 101]
    migrate.migrator_database_url = lambda: DSN
    try:
        assert migrate.cmd_up(argparse.Namespace(target=109, dry_run=False)) == 0
    finally:
        migrate.discover = original
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("TRUNCATE ats_jobs, ats_companies, ats_platforms CASCADE")
        conn.execute(
            "INSERT INTO ats_platforms (id,name,api_type) VALUES ('oracle','Oracle','json')")
        conn.execute("""
            INSERT INTO ats_jobs (platform_id,slug,external_id,title,url,raw)
            SELECT 'oracle', 'concurrency', 'plan-' || g, 'Python developer ' || g,
                   'https://example.com/' || g,
                   jsonb_build_object('description',
                     'Python cloud software engineer with reliable distributed systems ' || g)
            FROM generate_series(1, 2000) g
        """)
        conn.execute("""
            INSERT INTO ats_companies (platform_id,slug,company_name)
            SELECT 'oracle', 'company-' || g, 'Company ' || g
            FROM generate_series(1, 2000) g
        """)
        conn.execute("ANALYZE ats_jobs")
        conn.execute("ANALYZE ats_companies")
        yield conn
        conn.execute("TRUNCATE ats_jobs, ats_companies, ats_platforms CASCADE")


def generic_plan(conn, sql):
    counter = 0

    def placeholder(_):
        nonlocal counter
        counter += 1
        return f"${counter}"

    prepared = re.sub(r"%s", placeholder, sql)
    rows = conn.execute(f"EXPLAIN (GENERIC_PLAN) {prepared}").fetchall()
    return "\n".join(row[0] for row in rows)


def assert_pk_after_plan(plan):
    assert re.search(r"Index Cond:.*\bid > \$\d+", plan), plan
    assert not re.search(r"Seq Scan on (?:public\.)?ats_jobs\b", plan), plan
    assert "Sort" not in plan, plan


def test_after_generici_usano_keyset_senza_null_or(seeded_db):
    conn = seeded_db
    after = str(uuid.uuid4())

    capture = Capture(conn)
    backfill_wave3a._select(conn=capture, entita="jobs", after=after,
                            batch_size=50, retry_ids=set())
    assert "%s::uuid IS NULL" not in capture.sql
    assert_pk_after_plan(generic_plan(conn, capture.sql))

    capture = Capture(conn)
    backfill_wave3a._select(conn=capture, entita="companies", after=after,
                            batch_size=50, retry_ids=set())
    assert "%s::uuid IS NULL" not in capture.sql
    plan = generic_plan(conn, capture.sql)
    assert re.search(r"Index Cond:.*\bid > \$\d+", plan), plan
    assert not re.search(r"Seq Scan on (?:public\.)?ats_companies\b", plan), plan

    capture = Capture(conn)
    backfill_wave3b._lotti(capture, 1, None, after, 50)
    assert "%s::uuid IS NULL" not in capture.sql
    assert_pk_after_plan(generic_plan(conn, capture.sql))

    capture = Capture(conn)
    backfill_wave3c._lotti(capture, after, 50)
    assert "%s::uuid IS NULL" not in capture.sql
    assert_pk_after_plan(generic_plan(conn, capture.sql))


def test_after_fts_resta_separato_e_usa_indice(seeded_db):
    capture = Capture(seeded_db)
    backfill_wave3b._lotti(capture, 1, "Python", str(uuid.uuid4()), 50)
    assert "%s::uuid IS NULL" not in capture.sql
    plan = generic_plan(seeded_db, capture.sql)
    assert not re.search(r"Seq Scan on (?:public\.)?ats_jobs\b", plan), plan
    assert "Bitmap Index Scan" in plan or "Index Scan" in plan, plan


def test_calcolo_matcher_avviene_con_connessione_senza_transazione(seeded_db):
    with connect(DSN) as writer, psycopg.connect(DSN, autocommit=True) as observer:
        pid = writer.execute("SELECT pg_backend_pid()").fetchone()["pg_backend_pid"]
        stati = []

        class Matcher:
            def extract(self, text):
                stati.append(observer.execute(
                    "SELECT xact_start FROM pg_stat_activity WHERE pid=%s", (pid,),
                ).fetchone()[0])
                return {"python"}

        row = {"id": uuid.uuid4(), "title": "Python", "description": "Python",
               "posted_at": None}
        prepared = backfill_wave3b._prepara_lotto(Matcher(), "python", [row])
        assert prepared["match_ids"] == [row["id"]]
        assert stati == [None]
        assert writer.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_skip_locked_e_pass_di_chiusura_recuperano_la_riga(seeded_db):
    job_id = seeded_db.execute(
        "SELECT id FROM ats_jobs ORDER BY id LIMIT 1").fetchone()[0]
    records = [{"id": str(job_id), "title": "Titolo aggiornato"}]
    with psycopg.connect(DSN, autocommit=True) as blocker, connect(DSN) as writer:
        set_lock_timeout(writer)
        with blocker.transaction():
            blocker.execute(
                "SELECT id FROM ats_jobs WHERE id=%s FOR NO KEY UPDATE", (job_id,))
            assert locked_update_jsonb(
                writer, table="ats_jobs", records=records, fields={"title": "text"}) == set()
        assert locked_update_jsonb(
            writer, table="ats_jobs", records=records, fields={"title": "text"}) == {str(job_id)}
        assert locked_update_jsonb(
            writer, table="ats_jobs", records=records, fields={"title": "text"}) == set()
    assert seeded_db.execute(
        "SELECT title FROM ats_jobs WHERE id=%s", (job_id,),
    ).fetchone()[0] == "Titolo aggiornato"


def test_backfill_3c_recupera_autonomamente_una_riga_saltata(seeded_db, monkeypatch):
    versione = backfill_wave3c._versione_lingua()
    seeded_db.execute("SELECT set_config('nivult.skip_content_updated', 'on', false)")
    seeded_db.execute("SELECT set_config('nivult.skip_enrichment_invalidation', 'on', false)")
    seeded_db.execute("""
        UPDATE ats_jobs SET language_detector_version=%s, salary_validated_at=now()
    """, (versione,))
    job_id = seeded_db.execute(
        "SELECT id FROM ats_jobs ORDER BY id LIMIT 1").fetchone()[0]
    seeded_db.execute("""
        UPDATE ats_jobs SET language_detector_version=NULL, salary_validated_at=NULL
        WHERE id=%s
    """, (job_id,))
    chiamate = 0

    def salta_una_volta(conn, **kwargs):
        nonlocal chiamate
        chiamate += 1
        if chiamate > 1:
            return locked_update_jsonb(conn, **kwargs)
        with psycopg.connect(DSN, autocommit=True) as blocker, blocker.transaction():
            blocker.execute(
                "SELECT id FROM ats_jobs WHERE id=%s FOR NO KEY UPDATE", (job_id,))
            assert locked_update_jsonb(conn, **kwargs) == set()
        return set()

    monkeypatch.setattr(backfill_wave3c, "locked_update_jsonb", salta_una_volta)
    stats = backfill_wave3c.esegui(
        DSN, apply=True, batch_size=1, sleep_ms=0, check_every=1, min_free_gb=0)
    assert stats["closing_passes"] == 2
    assert stats["skipped"] == 1
    assert stats["updated_jobs"] == 1
    assert stats["remaining"] == {"jobs": 0}
