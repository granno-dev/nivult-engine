import argparse
import json
import os
from contextlib import nullcontext

import psycopg
import pytest

from nivult import migrate
from nivult.api_clienti import opensearch_sync, vivo
from nivult.ats import backfill_wave3c

DSN = os.environ.get("NIVULT_TEST_ATS_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="richiede PostgreSQL 17 ATS isolato")


def _migra(dsn, target=109):
    original = migrate.discover
    migrate.discover = lambda: [m for m in original() if m.version >= 101]
    migrate.migrator_database_url = lambda: dsn
    try:
        return migrate.cmd_up(argparse.Namespace(target=target, dry_run=False))
    finally:
        migrate.discover = original


def _job(conn, index, company, amount=50000, currency="USD", title="Senior Software Engineer"):
    description = (
        "We are looking for a senior software engineer who builds reliable cloud platforms, "
        "writes maintainable Python services and mentors developers across distributed teams."
    )
    raw = {
        "description": description,
        "baseSalary": {
            "currency": currency,
            "value": {"minValue": amount, "maxValue": amount, "unitText": "YEAR"},
        },
    }
    job_id = conn.execute("""
        INSERT INTO ats_jobs (platform_id,slug,external_id,title,url,country,city,raw,
                              salary_min,salary_max,salary_currency,salary_period)
        VALUES ('oracle',%s,%s,%s,%s,'US','New York',%s,%s,%s,%s,'year') RETURNING id
    """, (company, f"job-{company}-{index}", title, f"https://example.com/{company}/{index}",
          psycopg.types.json.Jsonb(raw), amount, amount, currency)).fetchone()[0]
    conn.execute(
        "INSERT INTO job_classifications (job_id,family,model) VALUES (%s,'Software','fixture')",
        (job_id,))
    return job_id


def test_backfill_benchmark_e_opensearch(monkeypatch):
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert _migra(DSN, 109) == 0
        assert _migra(DSN, 109) == 0
        conn.execute("TRUNCATE ats_platforms CASCADE")
        conn.execute("DELETE FROM stipendi_benchmark")
        conn.execute(
            "INSERT INTO ats_platforms (id,name,api_type) VALUES ('oracle','Oracle','json') "
            "ON CONFLICT (id) DO NOTHING")
        for i in range(20):
            company = f"company-{i % 5}"
            _job(conn, i, company, title="Senior Software Engineer" if i else "C$ Developer")
        first = _job(conn, 100, "company-0", title="C$ Developer")
        first_result = backfill_wave3c.esegui(
            DSN, apply=True, batch_size=5, sleep_ms=0, check_every=1, min_free_gb=0)
        assert first_result["updated_jobs"] == 21
        assert first_result["golden"]["passed"] is True
        assert first_result["benchmark"]["celle"] >= 1
        second = backfill_wave3c.esegui(
            DSN, apply=True, batch_size=5, sleep_ms=0, min_free_gb=0)
        assert second["updated_jobs"] == 0

        assert conn.execute(
            "SELECT lang FROM ats_jobs WHERE id=%s", (first,)).fetchone()[0] == "en"
        assert conn.execute(
            "SELECT salary_valid, salary_currency FROM ats_jobs WHERE id=%s",
            (first,)).fetchone() == (True, "USD")
        cell = conn.execute("""
            SELECT currency, n, companies, p25, p50, p75 FROM stipendi_benchmark
            WHERE country='US' AND currency='USD' AND family='Software' AND seniority=''
        """).fetchone()
        assert cell is not None
        assert cell[0] == "USD"
        assert cell[1] >= 20 and cell[2] >= 5
        assert conn.execute(
            "SELECT count(*) FROM stipendi_benchmark WHERE currency NOT IN ('USD','EUR')").fetchone()[0] == 0

        conn.execute("DELETE FROM ats_jobs_search_outbox")
        conn.execute(
            "INSERT INTO ats_jobs_search_outbox (job_id,op) VALUES (%s,'upsert')", (first,))

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"errors": False}

        class Client:
            def __init__(self):
                self.actions = []
                self.paths = []

            def post(self, path, *, content, headers):
                self.paths.append(path)
                lines = content.decode().splitlines()
                for index in range(0, len(lines), 2):
                    operation, meta = next(iter(json.loads(lines[index]).items()))
                    document = json.loads(lines[index + 1]) if operation == "index" else None
                    self.actions.append((operation, meta["_index"], meta["_id"], document))
                return Response()

        client = Client()
        monkeypatch.setattr(opensearch_sync, "client", lambda: nullcontext(client))
        monkeypatch.setattr(vivo, "_DSN", DSN)
        monkeypatch.setattr(vivo, "_pool", None)
        monkeypatch.setattr(vivo, "_con", None)
        result = opensearch_sync._sync_batch()
        assert result == 1
        assert client.paths == ["/_bulk"]
        operation, target, job_id, document = client.actions[0]
        assert (operation, target, job_id) == ("index", "nivult_jobs_active", str(first))
        assert document["language"] == "en"
        assert document["salary_currency"] == "USD"
        assert "Reggio Emilia" not in document.get("technologies", [])
        assert conn.execute(
            "SELECT count(*) FROM ats_jobs_search_outbox WHERE job_id=%s", (first,)).fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM pg_index WHERE NOT indisvalid").fetchone()[0] == 0
