import argparse
import os

import psycopg
import pytest

from nivult import migrate

DSN = os.environ.get("NIVULT_TEST_ATS_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="richiede PostgreSQL 17 ATS isolato")

OGGETTI = (
    "ats_geo_registry",
    "technology_catalog", "technology_aliases", "technology_context_rules",
    "technology_candidates", "technology_mentions", "technology_backfill",
    "job_technologies", "technology_publication_gate",
    "skill_catalog", "skill_aliases", "job_skills", "technology_adoption",
)


def _migra():
    original = migrate.discover
    migrate.discover = lambda: [m for m in original() if m.version >= 101]
    migrate.migrator_database_url = lambda: DSN
    try:
        assert migrate.cmd_up(argparse.Namespace(target=110, dry_run=False)) == 0
        assert migrate.cmd_up(argparse.Namespace(target=110, dry_run=False)) == 0
    finally:
        migrate.discover = original


def test_grant_select_api_lettura_idempotent():
    _migra()
    with psycopg.connect(DSN) as conn:
        assert conn.execute(
            "SELECT count(*) FROM schema_migrations WHERE version=110").fetchone()[0] == 1
        for oggetto in OGGETTI:
            assert conn.execute(
                "SELECT has_table_privilege('nivult_api_lettura', %s, 'SELECT')",
                (f"public.{oggetto}",),
            ).fetchone()[0] is True
        assert conn.execute(
            "SELECT count(*) FROM pg_index WHERE NOT indisvalid").fetchone()[0] == 0
