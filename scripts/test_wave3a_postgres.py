import argparse
import os
from datetime import UTC, datetime

import psycopg
import pytest

from nivult import migrate
from nivult.ats import backfill_wave3a
from nivult.ats.esporta import flusso
from nivult.ats.geonames import configura_snapshot, costruisci_snapshot
from test_wave3a_geonames import scrivi_fixture

DSN = os.environ.get("NIVULT_TEST_ATS_DSN")
EMPTY_DSN = os.environ.get("NIVULT_TEST_EMPTY_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="richiede PostgreSQL 17 ATS isolato")


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    root = tmp_path_factory.mktemp("wave3a-pg-geo")
    path = costruisci_snapshot(scrivi_fixture(root / "raw"), root / "geo.sqlite3")
    configura_snapshot(path)
    yield path
    configura_snapshot(None)


@pytest.fixture
def db(snapshot):
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE ats_jobs, ats_companies, ats_platforms, ats_delta_hash, "
            "ats_delta_state, ats_geo_registry, ats_jobs_search_outbox CASCADE")
        conn.execute(
            "INSERT INTO ats_platforms (id, name, api_type) "
            "VALUES ('oracle', 'Oracle', 'json')")
        yield conn
        conn.execute(
            "TRUNCATE ats_jobs, ats_companies, ats_platforms, ats_delta_hash, "
            "ats_delta_state, ats_geo_registry, ats_jobs_search_outbox CASCADE")


def _migra(dsn, target):
    original = migrate.discover
    migrate.discover = lambda: [m for m in original() if m.version >= 101]
    migrate.migrator_database_url = lambda: dsn
    try:
        return migrate.cmd_up(argparse.Namespace(target=target, dry_run=False))
    finally:
        migrate.discover = original


def test_backfill_idempotente_delta_trigger_e_check_post_backfill(db, tmp_path, monkeypatch):
    company_id = db.execute("""
        INSERT INTO ats_companies
          (platform_id, slug, company_name, source_type, site_domain, logo_domain,
           employees_self, employees_self_n, employees_wd)
        VALUES ('oracle', 'acme', 'Acme', 'bogus', 'https://jobs.lever.co/acme',
                'https://www.adp.com', 500, 3, -5)
        RETURNING id
    """).fetchone()[0]
    assert company_id
    expected = datetime(2026, 1, 1, tzinfo=UTC)
    job_id = db.execute("""
        INSERT INTO ats_jobs
          (platform_id, slug, external_id, title, url, location, country, city,
           seniority, remote, employment_type, raw, profiled_at, tec_v1_at,
           content_updated_at, created_at, active_since)
        VALUES ('oracle', 'acme', 'legacy-1', 'Legacy', 'https://example.com/1',
                'Napoli Florida', 'IT', 'Napoli Florida', 'bogus', 'bogus', 'bogus',
                '{"description":"same", "other":1}'::jsonb, now(), now(), %s,
                '2025-12-01T00:00:00+00:00', '2025-12-01T00:00:00+00:00')
        RETURNING id
    """, (expected,)).fetchone()[0]
    db.execute(
        "INSERT INTO job_classifications (job_id, family, model) VALUES (%s, 'Not a family', 'fixture')",
        (job_id,))
    db.execute(
        "INSERT INTO offerte_dettagli (job_id, state, latitude, longitude, geo_da) "
        "VALUES (%s, 'Campania', 40.0, 14.0, 'geonames')", (job_id,))
    db.execute(
        "INSERT INTO ats_delta_hash (job_id, content_hash) VALUES (%s, 'baseline')",
        (job_id,))
    db.execute("UPDATE ats_jobs SET fetched_at=now() WHERE id=%s", (job_id,))
    assert db.execute(
        "SELECT profiled_at IS NOT NULL AND tec_v1_at IS NOT NULL FROM ats_jobs WHERE id=%s",
        (job_id,)).fetchone()[0]
    db.execute(
        "UPDATE ats_jobs SET raw='{\"description\":\"same\", \"other\":2}'::jsonb WHERE id=%s",
        (job_id,))
    assert db.execute(
        "SELECT profiled_at IS NOT NULL AND tec_v1_at IS NOT NULL FROM ats_jobs WHERE id=%s",
        (job_id,)).fetchone()[0]
    expected = db.execute(
        "SELECT content_updated_at FROM ats_jobs WHERE id=%s", (job_id,)).fetchone()[0]
    db.execute("INSERT INTO ats_delta_state (chiave, valore) VALUES ('flusso', now())")
    db.execute("TRUNCATE ats_jobs_search_outbox")

    dry = backfill_wave3a.esegui(DSN, min_free_gb=0)
    assert dry["dry_run"] is True
    assert dry["remaining"] == {"jobs": 1, "categorie": 1, "companies": 1}
    with pytest.raises(RuntimeError, match="backfill Wave 3A incompleto"):
        backfill_wave3a.applica_constraints(DSN)
    assert db.execute(
        "SELECT count(*) FROM pg_constraint WHERE conname LIKE '%wave3a%'").fetchone()[0] == 0

    stats = backfill_wave3a.esegui(
        DSN, apply=True, batch_size=1, sleep_ms=0, check_every=1, min_free_gb=0)
    assert stats["updated_jobs"] == 1
    assert stats["updated_companies"] == 1
    assert stats["remaining"] == {"jobs": 0, "categorie": 0, "companies": 0}
    second = backfill_wave3a.esegui(
        DSN, apply=True, batch_size=1, sleep_ms=0, check_every=1, min_free_gb=0)
    assert second["updated_jobs"] == 0
    assert second["updated_companies"] == 0

    row = db.execute("""
        SELECT country, city, remote_scope, geoname_id, geo_status, seniority, remote,
               employment_type, dq_version, profiled_at IS NOT NULL, tec_v1_at IS NOT NULL,
               content_updated_at
        FROM ats_jobs WHERE id=%s
    """, (job_id,)).fetchone()
    assert row[:5] == ("US", "Naples", None, 1001, "resolved")
    assert row[5:9] == (None, None, None, "3A.1")
    assert row[9:11] == (True, True)
    assert row[11] == expected
    assert db.execute(
        "SELECT state, latitude, longitude FROM offerte_dettagli WHERE job_id=%s",
        (job_id,)).fetchone() == ("Florida", 26.14, -81.79)
    assert db.execute(
        "SELECT family FROM job_classifications WHERE job_id=%s", (job_id,)).fetchone()[0] is None
    assert db.execute(
        "SELECT source_type, site_domain, logo_domain, employees_self, employees_self_n, employees_wd "
        "FROM ats_companies WHERE id=%s", (company_id,)).fetchone() == (
            "direct", None, "adp.com", 500, 3, None)
    assert db.execute("SELECT count(*) FROM ats_jobs_search_outbox").fetchone()[0] == 0
    monkeypatch.setattr("nivult.ats.esporta.CARTELLA", str(tmp_path / "exports"))
    assert flusso(DSN)["aggiornate"] == 0

    assert backfill_wave3a.applica_constraints(DSN)["validated"] == 7
    constraints = db.execute("""
        SELECT conname, convalidated FROM pg_constraint
        WHERE conname LIKE '%wave3a%' ORDER BY conname
    """).fetchall()
    assert len(constraints) == 7
    assert all(row[1] for row in constraints)
    assert backfill_wave3a.applica_constraints(DSN)["validated"] == 7
    assert backfill_wave3a.main(["--dsn", DSN, "--apply-constraints"]) == 0

    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE ats_jobs SET seniority='bogus' WHERE id=%s", (job_id,))
    db.execute("UPDATE ats_jobs SET title='Nuovo titolo' WHERE id=%s", (job_id,))
    invalidated = db.execute(
        "SELECT profiled_at, tec_v1_at, content_updated_at FROM ats_jobs WHERE id=%s",
        (job_id,)).fetchone()
    assert invalidated[0] is None and invalidated[1] is None
    assert invalidated[2] > expected

    before_company = invalidated[2]
    db.execute("UPDATE ats_companies SET site_domain='example.com' WHERE id=%s", (company_id,))
    assert db.execute(
        "SELECT content_updated_at > %s FROM ats_jobs WHERE id=%s",
        (before_company, job_id)).fetchone()[0]
    assert db.execute("SELECT count(*) FROM ats_jobs_search_outbox").fetchone()[0] == 1
    db.execute("UPDATE ats_companies SET source_type='aggregator' WHERE id=%s", (company_id,))
    assert db.execute("SELECT op FROM ats_jobs_search_outbox WHERE job_id=%s", (job_id,)).fetchone()[0] == "upsert"

    with pytest.raises(psycopg.errors.RaiseException):
        db.execute("UPDATE ats_geo_registry SET city='Altro' WHERE geonameid=1001")
    assert db.execute("SELECT count(*) FROM pg_index WHERE NOT indisvalid").fetchone()[0] == 0
    assert db.execute(
        "SELECT reloptions FROM pg_class WHERE relname='ats_jobs'").fetchone()[0] == [
            "autovacuum_vacuum_threshold=1000", "autovacuum_vacuum_scale_factor=0.02"]


def test_migrazioni_saltano_db_vuoto_senza_registrarsi(monkeypatch):
    if not EMPTY_DSN:
        pytest.skip("serve NIVULT_TEST_EMPTY_DSN")
    migrations = [m for m in migrate.discover() if 101 <= m.version <= 105]
    monkeypatch.setattr(migrate, "discover", lambda: migrations)
    monkeypatch.setattr(migrate, "migrator_database_url", lambda: EMPTY_DSN)
    assert migrate.cmd_up(argparse.Namespace(target=105, dry_run=False)) == 0
    with psycopg.connect(EMPTY_DSN) as conn:
        assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 0
        assert conn.execute("SELECT to_regclass('public.ats_jobs')").fetchone()[0] is None
