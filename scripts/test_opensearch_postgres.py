import argparse
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

import psycopg
import pytest

from nivult import migrate
from nivult.api_clienti import opensearch_sync, vivo
from nivult.ats import backfill_wave3a, backfill_wave3c
from nivult.ats.geonames import configura_snapshot, costruisci_snapshot
from test_wave3a_geonames import scrivi_fixture

DSN = os.environ.get("NIVULT_TEST_LIVE_DSN") or os.environ.get("NIVULT_TEST_ATS_DSN")
VIRGIN_DSN = os.environ.get("NIVULT_TEST_VIRGIN_DSN")
ROOT = Path(__file__).resolve().parents[1]


def _migra(dsn, target):
    original = migrate.discover
    migrate.discover = lambda: [m for m in original() if m.version >= 101]
    migrate.migrator_database_url = lambda: dsn
    try:
        return migrate.cmd_up(argparse.Namespace(target=target, dry_run=False))
    finally:
        migrate.discover = original


def _platform(conn):
    conn.execute(
        "INSERT INTO ats_platforms (id,name,api_type) VALUES ('oracle','Oracle','json') "
        "ON CONFLICT (id) DO NOTHING")


def _job(conn, external_id, *, title="Legacy", location="Napoli Florida"):
    description = (
        "We are looking for a senior software engineer who builds reliable cloud platforms, "
        "writes maintainable Python services and mentors developers across distributed teams."
    )
    raw = {
        "description": description,
        "baseSalary": {
            "currency": "USD",
            "value": {"minValue": 50000, "maxValue": 50000, "unitText": "YEAR"},
        },
    }
    return conn.execute("""
        INSERT INTO ats_jobs
          (platform_id,slug,external_id,title,url,location,country,city,lang,
           seniority,remote,employment_type,raw,salary_min,salary_max,
           salary_currency,salary_period,profiled_at,tec_v1_at)
        VALUES ('oracle','acme',%s,%s,%s,%s,'IT',%s,'en','bogus','bogus','bogus',
                %s,50000,50000,'USD','year',now(),now()) RETURNING id
    """, (external_id, title, f"https://example.com/{external_id}", location, location,
          psycopg.types.json.Jsonb(raw))).fetchone()[0]


class _Response:
    def raise_for_status(self):
        pass

    def json(self):
        return {"errors": False}


class BulkClient:
    def __init__(self):
        self.actions = []
        self.lock = threading.Lock()

    def post(self, path, *, content, headers):
        assert path == "/_bulk"
        assert "refresh" not in path
        lines = content.decode().splitlines()
        with self.lock:
            index = 0
            while index < len(lines):
                operation, meta = next(iter(json.loads(lines[index]).items()))
                document = None
                if operation == "index":
                    index += 1
                    document = json.loads(lines[index])
                self.actions.append((operation, meta["_index"], meta["_id"], document))
                index += 1
        return _Response()


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    root = tmp_path_factory.mktemp("opensearch-pg-geo")
    path = costruisci_snapshot(scrivi_fixture(root / "raw"), root / "geo.sqlite3")
    configura_snapshot(path)
    yield path
    configura_snapshot(None)


@pytest.mark.skipif(not VIRGIN_DSN, reason="richiede PostgreSQL 17 vergine senza outbox")
def test_0103_su_schema_vergine_senza_outbox():
    with psycopg.connect(VIRGIN_DSN, autocommit=True) as conn:
        conn.execute("TRUNCATE ats_jobs, ats_companies, ats_platforms CASCADE")
        _platform(conn)
        job_id = _job(conn, "virgin-before-0103")
        assert _migra(VIRGIN_DSN, 103) == 0
        assert _migra(VIRGIN_DSN, 103) == 0
        conn.execute("UPDATE ats_jobs SET title='Dopo 0103' WHERE id=%s", (job_id,))
        assert conn.execute(
            "SELECT title FROM ats_jobs WHERE id=%s", (job_id,),
        ).fetchone()[0] == "Dopo 0103"
        assert conn.execute(
            "SELECT count(*) FROM pg_proc WHERE proname='ats_jobs_search_cambia'",
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT to_regclass('public.ats_jobs_search_outbox')") .fetchone()[0] is None


@pytest.mark.skipif(not DSN, reason="richiede PostgreSQL 17 ATS isolato")
def test_trigger_backfill_outbox_mirror_e_consumer(snapshot, monkeypatch):
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("TRUNCATE ats_jobs, ats_companies, ats_platforms CASCADE")
        conn.execute((ROOT / "deploy/opensearch/outbox.sql").read_text())
        _platform(conn)
        job_id = _job(conn, "live-before-0103")
        conn.execute(
            "INSERT INTO ats_companies (platform_id,slug,company_name,source_type) "
            "VALUES ('oracle','acme','Acme','bogus')")
        conn.execute("TRUNCATE ats_jobs_search_outbox")

        assert _migra(DSN, 103) == 0
        conn.execute("UPDATE ats_jobs SET title='Update fra 0103 e 0104' WHERE id=%s", (job_id,))
        assert conn.execute(
            "SELECT op FROM ats_jobs_search_outbox WHERE job_id=%s", (job_id,),
        ).fetchone()[0] == "upsert"

        assert _migra(DSN, 109) == 0
        assert _migra(DSN, 109) == 0
        conn.execute((ROOT / "deploy/opensearch/outbox-v3.sql").read_text())
        conn.execute(
            "INSERT INTO job_classifications (job_id,family,model) "
            "VALUES (%s,'Not a family','fixture')", (job_id,))
        conn.execute(
            "INSERT INTO offerte_dettagli (job_id,state,latitude,longitude,geo_da) "
            "VALUES (%s,'Campania',40.0,14.0,'geonames')", (job_id,))
        conn.execute("TRUNCATE ats_jobs_search_outbox, ats_jobs_search_outbox_v3")

        first_a = backfill_wave3a.esegui(
            DSN, apply=True, batch_size=1, sleep_ms=0, check_every=1, min_free_gb=0)
        first_c = backfill_wave3c.esegui(
            DSN, apply=True, batch_size=1, sleep_ms=0, check_every=1, min_free_gb=0)
        assert first_a["remaining"] == {"jobs": 0, "categorie": 0, "companies": 0}
        assert first_c["remaining"] == {"jobs": 0}
        assert conn.execute(
            "SELECT count(*) FROM ats_jobs_search_outbox").fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM ats_jobs_search_outbox_v3").fetchone()[0] == 0

        conn.execute("UPDATE ats_jobs SET title='Vero update live' WHERE id=%s", (job_id,))
        assert conn.execute(
            "SELECT job_id,op FROM ats_jobs_search_outbox").fetchone() == (job_id, "upsert")
        conn.execute("UPDATE ats_jobs SET expired_at=now() WHERE id=%s", (job_id,))
        conn.execute("DELETE FROM ats_jobs WHERE id=%s", (job_id,))
        assert conn.execute(
            "SELECT job_id,op FROM ats_jobs_search_outbox").fetchone() == (job_id, "delete")
        assert conn.execute(
            "SELECT job_id,op FROM ats_jobs_search_outbox_v3").fetchone() == (job_id, "delete")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO ats_jobs_search_outbox (job_id,op) VALUES (%s,'invalid')",
                         (job_id,))

        second_id = _job(conn, "consumer-upsert", title="Python Engineer", location="Napoli Florida")
        conn.execute("""
            INSERT INTO ats_jobs_search_outbox (job_id,op) VALUES (%s,'delete')
            ON CONFLICT (job_id) DO UPDATE SET op=EXCLUDED.op, queued_at=now()
        """, (second_id,))
        assert conn.execute(
            "SELECT op FROM ats_jobs_search_outbox_v3 WHERE job_id=%s", (second_id,),
        ).fetchone()[0] == "delete"
        conn.execute("""
            INSERT INTO ats_jobs_search_outbox (job_id,op) VALUES (%s,'upsert')
            ON CONFLICT (job_id) DO UPDATE SET op=EXCLUDED.op, queued_at=now()
        """, (second_id,))
        queued = conn.execute(
            "SELECT queued_at FROM ats_jobs_search_outbox WHERE job_id=%s", (second_id,),
        ).fetchone()[0]
        assert conn.execute(
            "SELECT op,queued_at FROM ats_jobs_search_outbox_v3 WHERE job_id=%s", (second_id,),
        ).fetchone() == ("upsert", queued)
        conn.execute("DELETE FROM ats_jobs_search_outbox WHERE job_id=%s", (second_id,))
        assert conn.execute(
            "SELECT op FROM ats_jobs_search_outbox_v3 WHERE job_id=%s", (second_id,),
        ).fetchone()[0] == "upsert"
        assert conn.execute(
            "SELECT count(*) FROM pg_index WHERE NOT indisvalid").fetchone()[0] == 0

        client = BulkClient()
        monkeypatch.setattr(opensearch_sync, "client", lambda: nullcontext(client))
        monkeypatch.setattr(vivo, "_DSN", DSN)
        monkeypatch.setattr(vivo, "_pool", None)
        monkeypatch.setattr(vivo, "_con", None)
        assert opensearch_sync._sync_batch(
            outbox="ats_jobs_search_outbox_v3", index="nivult_jobs_v3") >= 1
        assert any(action[0] == "delete" and action[1] == "nivult_jobs_v3"
                   and action[2] == str(job_id) for action in client.actions)

        conn.execute("TRUNCATE ats_jobs_search_outbox, ats_jobs_search_outbox_v3")
        deleted_id = conn.execute("SELECT gen_random_uuid()").fetchone()[0]
        conn.execute("INSERT INTO ats_jobs_search_outbox (job_id,op) VALUES (%s,'upsert')",
                     (second_id,))
        conn.execute("INSERT INTO ats_jobs_search_outbox (job_id,op) VALUES (%s,'delete')",
                     (deleted_id,))
        client.actions.clear()
        configura_snapshot(None)
        monkeypatch.setattr(opensearch_sync, "BATCH", 1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: opensearch_sync._sync_batch(), range(2)))
        assert results == [1, 1]
        assert len({action[2] for action in client.actions}) == 2
        assert {action[0] for action in client.actions} == {"index", "delete"}
        assert conn.execute(
            "SELECT count(*) FROM ats_jobs_search_outbox").fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM ats_jobs_search_outbox_v3").fetchone()[0] == 2

        indexed = next(action for action in client.actions if action[0] == "index")
        row = opensearch_sync._righe(ids=[str(second_id)])[0]
        row["job_sources"] = vivo._fonti_per_righe([str(second_id)]).get(str(second_id))
        expected = json.loads(json.dumps(vivo._riga_export(row), default=vivo._iso))
        assert indexed[3] == expected
