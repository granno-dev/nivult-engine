import argparse
import os

import psycopg
import pytest

from nivult import migrate
from nivult.ats import backfill_wave3a, backfill_wave3b
from nivult.ats.geonames import configura_snapshot, costruisci_snapshot
from test_wave3a_geonames import scrivi_fixture

DSN = os.environ.get("NIVULT_TEST_ATS_DSN")
EMPTY_DSN = os.environ.get("NIVULT_TEST_EMPTY_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="richiede PostgreSQL 17 ATS isolato")


def _migra(dsn, target=107):
    original = migrate.discover
    migrate.discover = lambda: [m for m in original() if m.version >= 101]
    migrate.migrator_database_url = lambda: dsn
    try:
        return migrate.cmd_up(argparse.Namespace(target=target, dry_run=False))
    finally:
        migrate.discover = original


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    root = tmp_path_factory.mktemp("wave3b-pg-geo")
    path = costruisci_snapshot(scrivi_fixture(root / "raw"), root / "geo.sqlite3")
    configura_snapshot(path)
    yield path
    configura_snapshot(None)


def _technology(conn, slug, name, *aliases):
    technology_id = conn.execute(
        "INSERT INTO technology_catalog (public_slug, canonical_name, category) "
        "VALUES (%s, %s, 'software') RETURNING technology_id", (slug, name)).fetchone()[0]
    for alias in dict.fromkeys([name, *aliases]):
        conn.execute(
            "INSERT INTO technology_aliases (technology_id, alias, alias_fold, provenance) "
            "VALUES (%s, %s, lower(%s), 'fixture')", (technology_id, alias, alias))
    return technology_id


def test_catalogo_backfill_speciali_immutabilita_e_gate_3a(snapshot):
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert _migra(DSN, 107) == 0
        assert _migra(DSN, 107) == 0
        versions = {r[0] for r in conn.execute(
            "SELECT version FROM schema_migrations WHERE version BETWEEN 101 AND 107")}
        assert versions == set(range(101, 108))
        conn.execute(
            "INSERT INTO ats_platforms (id,name,api_type) VALUES ('oracle','Oracle','json') "
            "ON CONFLICT (id) DO NOTHING")
        for index, (title, description, posted, expired) in enumerate((
                ("Senior C++", "We need C++ C# .NET Node.js Python developers for our distributed cloud software engineering platform", "2024-01-01", None),
                ("Legacy C++", "We need C++ C# .NET Node.js Python developers for our distributed cloud software engineering platform", "2023-01-01", "2024-06-01"),
                ("Python", "Python only", "2025-01-01", None),
                ("Office", "Reggio Emilia", "2025-01-01", None))):
            conn.execute("""
                INSERT INTO ats_jobs (platform_id,slug,external_id,title,url,location,
                                      country,city,posted_at,expired_at,raw)
                VALUES ('oracle','acme',%s,%s,%s,'Napoli Florida','IT','Napoli Florida',
                        %s::timestamptz,%s::timestamptz,jsonb_build_object('description', %s::text))
            """, (f"job-{index}", title, f"https://example.com/{index}", posted, expired, description))

        for slug, name in (("cpp", "C++"), ("csharp", "C#"), ("dotnet", ".NET")):
            technology_id = _technology(conn, slug, name)
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute("SELECT technology_publish(%s)", (technology_id,))
            result = backfill_wave3b.esegui(
                DSN, technology_id, apply=True, batch_size=1, sleep_ms=0,
                check_every=1, min_free_gb=0)
            assert result["published"] is True
            assert result["matched"] == 2
            assert result["remaining"] == 0
            assert backfill_wave3b.esegui(
                DSN, technology_id, batch_size=1, sleep_ms=0, min_free_gb=0)["updated"] == 0
            dates = conn.execute(
                "SELECT min(first_posted_at), max(last_posted_at) FROM job_technologies "
                "WHERE technology_id=%s", (technology_id,)).fetchone()
            assert dates[0].year == 2023 and dates[1].year == 2024
            assert conn.execute(
                "SELECT count(*) FROM tecnologie_ricerca WHERE tecnologia=%s", (slug,)).fetchone()[0] == 2

        assert conn.execute(
            "SELECT job_count FROM technology_adoption WHERE technology_id=%s",
            (technology_id,)).fetchone()[0] == 2
        assert conn.execute("""
            SELECT count(DISTINCT jt.job_id) FROM job_technologies jt
            JOIN ats_jobs j ON j.id=jt.job_id
            JOIN technology_aliases a ON a.technology_id=jt.technology_id
            WHERE jt.technology_id=%s AND j.external_id='job-0'
              AND a.alias IN ('.NET', 'ASP.NET')
        """, (technology_id,)).fetchone()[0] == 1

        assert backfill_wave3b.fts_eligible("Python")
        for special in ("C++", "C#", ".NET", "Go", "and", "Node.js"):
            assert not backfill_wave3b.fts_eligible(special)

        published_id = conn.execute(
            "SELECT technology_id FROM technology_catalog WHERE public_slug='cpp'").fetchone()[0]
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE technology_catalog SET canonical_name='Altro' WHERE technology_id=%s",
                         (published_id,))
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE technology_aliases SET alias='Altro' WHERE technology_id=%s",
                         (published_id,))
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("DELETE FROM technology_catalog WHERE technology_id=%s", (published_id,))
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("DELETE FROM technology_aliases WHERE technology_id=%s", (published_id,))
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("TRUNCATE technology_catalog CASCADE")
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("TRUNCATE technology_aliases CASCADE")

        reggio_id = _technology(conn, "reggio-emilia", "Reggio Emilia")
        rejected = backfill_wave3b.esegui(
            DSN, reggio_id, apply=True, batch_size=1, sleep_ms=0, min_free_gb=0)
        assert rejected["published"] is False
        assert rejected["golden"]["passed"] is False
        assert conn.execute(
            "SELECT status FROM technology_catalog WHERE technology_id=%s", (reggio_id,)).fetchone()[0] == "pending_backfill"

        with pytest.raises(RuntimeError, match="backfill Wave 3A incompleto"):
            backfill_wave3a.applica_constraints(DSN)
        stats = backfill_wave3a.esegui(
            DSN, apply=True, batch_size=1, sleep_ms=0, check_every=1, min_free_gb=0)
        assert stats["remaining"] == {"jobs": 0, "categorie": 0, "companies": 0}
        assert backfill_wave3a.applica_constraints(DSN)["validated"] == 7
        assert conn.execute("SELECT count(*) FROM pg_index WHERE NOT indisvalid").fetchone()[0] == 0


def test_migrazioni_3b_saltano_db_vuoto(monkeypatch):
    if not EMPTY_DSN:
        pytest.skip("serve NIVULT_TEST_EMPTY_DSN")
    migrations = [m for m in migrate.discover() if 101 <= m.version <= 107]
    monkeypatch.setattr(migrate, "discover", lambda: migrations)
    monkeypatch.setattr(migrate, "migrator_database_url", lambda: EMPTY_DSN)
    assert migrate.cmd_up(argparse.Namespace(target=107, dry_run=False)) == 0
    with psycopg.connect(EMPTY_DSN) as conn:
        assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 0
