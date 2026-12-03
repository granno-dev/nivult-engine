import argparse
import os
from typing import ClassVar

import psycopg
import pytest

from nivult import migrate
from nivult.ats import runner
from nivult.ats.adapters import AtsJob
from nivult.ats.geonames import configura_snapshot, costruisci_snapshot
from test_wave3a_geonames import scrivi_fixture

DSN = os.environ.get("NIVULT_TEST_ATS_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="richiede PostgreSQL 17 ATS isolato")


class FakeAdapter:
    jobs_list: ClassVar[list] = []
    ultima_pagina = None
    lettura_parziale = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def jobs(self, slug):
        return self.jobs_list


def _migra():
    original = migrate.discover
    migrate.discover = lambda: [m for m in original() if m.version >= 101]
    migrate.migrator_database_url = lambda: DSN
    try:
        assert migrate.cmd_up(argparse.Namespace(target=114, dry_run=False)) == 0
    finally:
        migrate.discover = original


def _job(slug, external_id):
    return AtsJob(
        "oracle", slug, external_id, "Python Engineer",
        f"https://example.com/{external_id}", location="Naples, FL",
        country="US", raw={"description": "Python cloud engineer"},
    )


def _scrape(slug, count):
    FakeAdapter.jobs_list = [_job(slug, str(index)) for index in range(count)]
    runner.scrape(DSN, tenant=[("oracle", slug)], thread=1)


def test_dq_version_none_auto_prepare_e_timestamp(monkeypatch, tmp_path):
    _migra()
    monkeypatch.setattr(runner, "ADAPTERS", {"oracle": FakeAdapter})
    monkeypatch.setattr(runner, "_piattaforme_in_pausa", lambda: set())
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("TRUNCATE ats_jobs, ats_companies, ats_platforms CASCADE")
        conn.execute(
            "INSERT INTO ats_platforms (id,name,api_type) VALUES ('oracle','Oracle','json')")
        for slug in ("null-version", "valued-version"):
            conn.execute(
                "INSERT INTO ats_companies (platform_id,slug,company_name,job_count) "
                "VALUES ('oracle',%s,'Fixture',7)", (slug,))
        configura_snapshot(None)
        _scrape("null-version", 7)
        rows = conn.execute(
            "SELECT dq_version,dq_normalized_at FROM ats_jobs WHERE slug='null-version'"
        ).fetchall()
        assert len(rows) == 7
        assert all(row == (None, None) for row in rows)

        snapshot = costruisci_snapshot(
            scrivi_fixture(tmp_path / "raw"), tmp_path / "geo.sqlite3")
        configura_snapshot(snapshot)
        _scrape("valued-version", 1)
        first = conn.execute(
            "SELECT dq_version,dq_normalized_at FROM ats_jobs WHERE slug='valued-version'"
        ).fetchone()
        assert first[0] == "3A.1"
        assert first[1] is not None
        _scrape("valued-version", 1)
        second = conn.execute(
            "SELECT dq_normalized_at FROM ats_jobs WHERE slug='valued-version'"
        ).fetchone()[0]
        assert second == first[1]
        assert conn.execute(
            "SELECT count(*) FROM pg_index WHERE NOT indisvalid").fetchone()[0] == 0
        configura_snapshot(None)
