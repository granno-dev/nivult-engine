import argparse
import json
import os

import duckdb
import psycopg
import pytest

from nivult import migrate
from nivult.ats.company_shadow import DuckDBConfig, configure_duckdb, main

DSN = os.environ.get("NIVULT_TEST_ATS_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="richiede PostgreSQL ATS isolato esplicito")

IDS = [
    "11111111-1111-4111-8111-111111111111",
    "22222222-2222-4222-8222-222222222222",
    "44444444-4444-4444-8444-444444444444",
    "55555555-5555-4555-8555-555555555555",
]
DOMAIN_ID = "33333333-3333-4333-8333-333333333333"


@pytest.fixture(scope="module")
def migrated():
    original = migrate.ats_migrator_database_url
    migrate.ats_migrator_database_url = lambda: DSN
    try:
        assert migrate.cmd_up(argparse.Namespace(
            scope="ats", target=121, dry_run=False,
        )) == 0
    finally:
        migrate.ats_migrator_database_url = original


def _clean(conn):
    conn.execute(
        "TRUNCATE company_entity_members, company_domain_policies, "
        "companies_golden, company_claims CASCADE"
    )
    conn.execute(
        "TRUNCATE ats_companies, company_domains, aziende_vendibili, "
        "aziende_dettagli, aziende_registro, organizations, aziende_pdl, "
        "ats_platforms CASCADE"
    )
    conn.execute(
        "INSERT INTO ats_platforms (id, name, api_type) VALUES ('oracle', 'Oracle', 'json')"
    )


def _seed(conn):
    conn.execute(
        "INSERT INTO company_domains (id, domain, company_name, source) "
        "VALUES (%s, 'example.com', 'Domain trade', 'fixture')",
        (DOMAIN_ID,),
    )
    rows = [
        (IDS[0], "acme-a", "ATS A", "example.com", None),
        (IDS[1], "acme-b", "ATS B", "example.com", None),
        (IDS[2], "conflict-a", "Conflict A", "conflict.com", "7LTWFZYICNSX8D621K86"),
        (IDS[3], "conflict-b", "Conflict B", "conflict.com", "ABCDEFGHIJKLMNOPQR30"),
    ]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO ats_companies "
            "(id, platform_id, slug, company_name, site_domain, country, lei, source_type) "
            "VALUES (%s, 'oracle', %s, %s, %s, 'IT', %s, 'direct')",
            rows,
        )
        cur.executemany(
            "INSERT INTO aziende_vendibili "
            "(company_id, nome, dominio, paese, settore, dipendenti) "
            "VALUES (%s, %s, 'example.com', 'IT', 'Legacy industry', '150')",
            [(IDS[0], "Legacy A"), (IDS[1], "ATS B")],
        )
    conn.execute(
        "INSERT INTO aziende_dettagli "
        "(company_id, legal_name, hq_country, hq_city, founded, description) "
        "VALUES (%s, 'Legacy legal', 'IT', 'Milano', '1998-02-03', 'Legacy description')",
        (IDS[0],),
    )
    conn.execute(
        "INSERT INTO aziende_registro "
        "(company_id, fonte, legal_name, registro_id, country, region, city, founded, website) "
        "VALUES (%s, 'sirene', 'Registry legal', '123456789', 'FR', 'IDF', "
        "'Paris', '1998-02-03', 'example.com')",
        (IDS[0],),
    )
    conn.execute(
        "INSERT INTO organizations "
        "(name, wikidata_id, employees, industry, website, country, logo_url) "
        "VALUES ('Wikidata trade', 'Q42', 150, 'Wikidata industry', "
        "'example.com', 'IT', 'https://cdn.example/wd.png')"
    )


def _legacy_snapshot(conn):
    snapshot = {}
    for table, key in (
        ("ats_companies", "id"),
        ("aziende_vendibili", "company_id"),
        ("aziende_dettagli", "company_id"),
    ):
        snapshot[table] = conn.execute(
            f"SELECT to_jsonb(payload)::text FROM "
            f"(SELECT * FROM {table} ORDER BY {key}) AS payload"
        ).fetchall()
    return snapshot


def _pdl(con, path):
    con.execute(
        "COPY (SELECT * FROM (VALUES "
        "('pdl-1', 'example.com', 'PDL trade', 2005, '51-200', 'Milano', "
        "'Lombardia', 'IT', 'PDL industry', "
        "'https://www.linkedin.com/company/acme', '2026-01-01T00:00:00Z'), "
        "('pdl-2', 'other.com', 'Other trade', 2020, '1-10', 'Roma', "
        "'Lazio', 'IT', 'Other industry', "
        "'https://www.linkedin.com/company/other', '2026-01-01T00:00:00Z')) "
        "AS t(id, dominio, nome, fondata, fascia, localita, regione, paese, "
        "settore, linkedin_url, observed_at)) TO ? (FORMAT PARQUET)",
        [str(path)],
    )


def _new_counts(conn):
    return {
        table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in (
            "company_claims", "companies_golden", "company_entity_members",
            "company_domain_policies",
        )
    }


def test_cli_dry_run_real_idempotent_and_report(migrated, tmp_path, capsys):
    pdl_path = tmp_path / "pdl.parquet"
    with duckdb.connect() as con:
        _pdl(con, pdl_path)
    with psycopg.connect(DSN, autocommit=True) as conn:
        _clean(conn)
        _seed(conn)
        before = _legacy_snapshot(conn)

    dry_report_path = tmp_path / "dry-report.json"
    duckdb_parent = tmp_path / "duckdb-parent"
    duckdb_parent.mkdir()
    assert main([
        "--ats-dsn", DSN,
        "--pdl-parquet", str(pdl_path),
        "--dry-run",
        "--report-json", str(dry_report_path),
        "--duckdb-memory-limit", "512MB",
        "--duckdb-threads", "2",
        "--duckdb-temp-dir", str(duckdb_parent),
        "--duckdb-max-temp-size", "1GB",
    ]) == 0
    dry = json.loads(dry_report_path.read_text())
    assert "Shadow dry-run completato" in capsys.readouterr().out
    assert dry == json.loads(dry_report_path.read_text())
    assert dry["dry_run"] is True
    assert dry["input"]["ats_companies"] == 4
    assert dry["input"]["pdl_parquet"] == str(pdl_path)
    assert dry["input"]["claims_by_source"]["pdl"] == 9
    assert dry["duckdb"]["memory_limit"] == "512MB"
    assert dry["duckdb"]["threads"] == 2
    assert dry["duckdb"]["max_temp_size"] == "1GB"
    assert dry["duckdb"]["preserve_insertion_order"] is False
    assert dry["duckdb"]["temp_dir"].startswith(str(duckdb_parent))
    assert not os.path.exists(dry["duckdb"]["temp_dir"])
    assert dry["golden"] == {
        "total": 2,
        "active": 1,
        "quarantined": 1,
        "merged": 0,
        "multi_tenant_entities": 2,
        "compression_ratio": 2.0,
    }
    assert dry["domain_policies"]["blocked"] == 1
    assert dry["domain_policies"]["top10"][0]["domain"] == "conflict.com"
    assert dry["domain_policies"]["top10"][0]["policy"] == "holding"
    assert set(dry["coverage"]) == {
        "primary_domain", "trade_name", "legal_name", "hq_country", "industry",
        "headcount", "founded_date", "linkedin_url", "lei", "logo_url",
    }
    assert dry["coverage"]["primary_domain"]["present"] == 1
    assert dry["coverage"]["primary_domain"]["pct"] == 100.0
    assert dry["coverage"]["primary_domain"]["winning_sources"] == {"ats": 1}
    assert dry["legacy_diff"]["ats_companies"]["linked"] == 2
    assert dry["legacy_diff"]["aziende_vendibili"]["linked"] == 2
    assert dry["legacy_diff"]["aziende_dettagli"]["linked"] == 1
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert _new_counts(conn) == {
            "company_claims": 0,
            "companies_golden": 0,
            "company_entity_members": 0,
            "company_domain_policies": 0,
        }

    real_report_path = tmp_path / "real-report.json"
    assert main([
        "--ats-dsn", DSN,
        "--pdl-parquet", str(pdl_path),
        "--report-json", str(real_report_path),
    ]) == 0
    first = json.loads(real_report_path.read_text())
    assert "Shadow run completato" in capsys.readouterr().out
    assert first["writes"]["golden"]["written"] == 2
    assert first["writes"]["members"]["written"] == 5
    assert first["writes"]["domain_policies"]["written"] == 2
    assert first["writes"]["claims"]["written"] > 0
    assert first == json.loads(real_report_path.read_text())

    assert main(["--ats-dsn", DSN, "--pdl-parquet", str(pdl_path)]) == 0
    second = json.loads(capsys.readouterr().out)
    for stats in second["writes"].values():
        assert stats["written"] == 0
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert _new_counts(conn)["companies_golden"] == 2
        assert _legacy_snapshot(conn) == before
        _clean(conn)


def test_duckdb_settings_applied_to_connection(tmp_path):
    with duckdb.connect() as con:
        settings = configure_duckdb(con, DuckDBConfig(
            memory_limit="512MB", threads=2, temp_dir=str(tmp_path / "spill"),
            max_temp_size="1GB",
        ))
        assert settings["memory_limit"] == "512MB"
        assert con.execute("SELECT current_setting('threads')").fetchone()[0] == 2
        assert con.execute(
            "SELECT current_setting('temp_directory')"
        ).fetchone()[0] == str(tmp_path / "spill")
        assert con.execute(
            "SELECT current_setting('preserve_insertion_order')"
        ).fetchone()[0] is False
        assert "MiB" in con.execute(
            "SELECT current_setting('memory_limit')"
        ).fetchone()[0]
        assert "MiB" in con.execute(
            "SELECT current_setting('max_temp_directory_size')"
        ).fetchone()[0]


def test_atomic_output_limit_tenants_and_phase_logs(migrated, tmp_path, capsys):
    with psycopg.connect(DSN, autocommit=True) as conn:
        _clean(conn)
        _seed(conn)
    output = tmp_path / "report.json"
    log_file = tmp_path / "phases.jsonl"
    assert main([
        "--ats-dsn", DSN, "--dry-run", "--output", str(output),
        "--limit-tenants", "1", "--golden-batch-size", "0",
        "--log-file", str(log_file),
    ]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("Shadow dry-run completato:")
    assert not captured.out.lstrip().startswith("{")
    report = json.loads(output.read_text())
    assert report["input"]["ats_companies"] == 1
    assert report["input"]["limit_tenants"] == 1
    assert report["golden"]["total"] == 1
    assert not list(tmp_path.glob("report.json.*.tmp"))
    phases = {
        json.loads(line)["phase"]
        for line in log_file.read_text().splitlines()
    }
    assert {"extract", "domains", "claims", "resolution", "golden", "diff", "report", "write"} <= phases
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert set(_new_counts(conn).values()) == {0}
        _clean(conn)
