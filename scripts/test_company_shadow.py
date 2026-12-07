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
        "aziende_dettagli, aziende_registro, organizations, aziende_pdl, bilanci, "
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
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO aziende_registro "
            "(company_id, fonte, legal_name, registro_id, country, region, city, founded, website) "
            "VALUES (%s, 'sirene', 'Registry legal', '123456789', 'FR', 'IDF', "
            "'Paris', '1998-02-03', 'example.com')",
            [(IDS[0],), (IDS[1],)],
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


def _xmin_snapshot(conn):
    snapshot = {}
    for table, key in (
        ("company_claims", "claim_id"),
        ("companies_golden", "golden_id"),
        ("company_entity_members", "member_key"),
        ("company_domain_policies", "domain"),
    ):
        snapshot[table] = conn.execute(
            f"SELECT {key},xmin::text FROM {table} ORDER BY {key}"
        ).fetchall()
    return snapshot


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
        "total": 3,
        "active": 3,
        "quarantined": 0,
        "merged": 0,
        "multi_tenant_entities": 1,
        "compression_ratio": 1.3333,
    }
    assert dry["domain_policies"]["blocked"] == 1
    assert dry["domain_policies"]["top10"][0]["domain"] == "conflict.com"
    assert dry["domain_policies"]["top10"][0]["policy"] == "holding"
    assert set(dry["coverage"]) == {
        "primary_domain", "trade_name", "legal_name", "hq_country", "industry",
        "headcount", "size_range", "founded_date", "linkedin_url", "lei", "logo_url",
    }
    assert dry["coverage"]["primary_domain"]["present"] == 3
    assert dry["coverage"]["primary_domain"]["pct"] == 100.0
    assert dry["coverage"]["primary_domain"]["winning_sources"] == {"ats": 3}
    assert dry["legacy_diff"]["ats_companies"]["linked"] == 4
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
    assert first["writes"]["golden"]["written"] == 3
    assert first["writes"]["members"]["written"] == 6
    assert first["writes"]["domain_policies"]["written"] == 2
    assert first["writes"]["claims"]["written"] > 0
    assert first == json.loads(real_report_path.read_text())
    with psycopg.connect(DSN, autocommit=True) as conn:
        first_xmin = _xmin_snapshot(conn)

    assert main(["--ats-dsn", DSN, "--pdl-parquet", str(pdl_path)]) == 0
    second = json.loads(capsys.readouterr().out)
    for stats in second["writes"].values():
        assert stats["written"] == 0
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert _new_counts(conn)["companies_golden"] == 3
        assert _xmin_snapshot(conn) == first_xmin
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


def test_dirty_csv_blob_values_end_to_end(migrated, tmp_path):
    values = [
        "ashby:theydo?embed=js\\",
        "a\\b\\xZZ",
        "trailing\\",
        'quote".example',
        "line\nbreak.example",
        "ünicode-💡.com",
    ]
    with psycopg.connect(DSN, autocommit=True) as conn:
        _clean(conn)
        conn.execute(
            "INSERT INTO ats_platforms (id, name, api_type) VALUES ('ashby', 'Ashby', 'json')"
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO ats_companies "
                "(id, platform_id, slug, company_name, site_domain, site_description, "
                "logo_url, source_type) VALUES (%s, 'ashby', %s, %s, %s, %s, %s, 'direct')",
                [
                    (
                        f"00000000-0000-4000-8000-{index:012d}", value,
                        f'Nome {index} "quoted"\nCittà 💡', value,
                        f"Descrizione {value}", f"https://cdn.example/{index}/logo-💡.png",
                    )
                    for index, value in enumerate(values, 1)
                ],
            )
    output = tmp_path / "dirty.json"
    log_file = tmp_path / "dirty-phases.jsonl"
    assert main([
        "--ats-dsn", DSN, "--dry-run", "--output", str(output),
        "--log-file", str(log_file),
    ]) == 0
    report = json.loads(output.read_text())
    assert report["input"]["ats_companies"] == len(values)
    assert report["golden"]["total"] == len(values)
    assert report["legacy_diff"]["ats_companies"]["linked"] == len(values)
    assert {
        json.loads(line)["phase"] for line in log_file.read_text().splitlines()
    } >= {"extract", "domains", "claims", "resolution", "golden", "diff", "report"}

    assert main(["--ats-dsn", DSN, "--output", str(output)]) == 0
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert conn.execute(
            "SELECT count(*) FROM companies_golden WHERE trade_name LIKE 'Nome %'"
        ).fetchone()[0] == len(values)
        assert conn.execute(
            "SELECT count(*) FROM company_claims WHERE attribute='description' "
            "AND source='site'"
        ).fetchone()[0] == len(values)
        assert conn.execute(
            "SELECT count(*) FROM company_claims WHERE value_text LIKE '%\\xZZ%'"
        ).fetchone()[0] >= 1
        _clean(conn)


def test_linked_scope_prefilters_orphan_domains(migrated, tmp_path, monkeypatch):
    import nivult.ats.company_claims as claims_module

    target_lei = "815600F25FF44EF1FA76"
    other_lei = "7LTWFZYICNSX8D621K86"
    with psycopg.connect(DSN, autocommit=True) as conn:
        _clean(conn)
        conn.execute("""
            INSERT INTO ats_companies
              (id, platform_id, slug, company_name, site_domain, lei, source_type)
            SELECT gen_random_uuid(), 'oracle', 'tenant-' || g, 'Tenant ' || g,
                   'tenant' || g || '.com',
                   CASE WHEN g=1 THEN %s END, 'direct'
              FROM generate_series(1, 50) AS g
        """, [target_lei])
        conn.execute("""
            INSERT INTO company_domains (id, domain, company_name, source)
            SELECT gen_random_uuid(), 'tenant' || g || '.com', 'Domain ' || g, 'fixture'
              FROM generate_series(1, 50) AS g
        """)
        conn.execute("""
            INSERT INTO company_domains (id, domain, company_name, source)
            SELECT gen_random_uuid(), 'orphan' || g || '.com', 'Orphan ' || g, 'fixture'
              FROM generate_series(1, 5000) AS g
        """)
        conn.execute(
            "INSERT INTO company_domains (id, domain, company_name, source, lei) VALUES "
            "(gen_random_uuid(), 'https://www.tenant1.com/path', 'Variant', 'fixture', NULL), "
            "(gen_random_uuid(), 'strong-source.com', 'Strong', 'fixture', %s), "
            "(gen_random_uuid(), 'other-strong.com', 'Other', 'fixture', %s)",
            [target_lei, other_lei],
        )
        conn.execute("""
            INSERT INTO aziende_pdl
              (dominio, pdl_id, nome, fondata, fascia, localita, regione, paese, settore, fonte)
            SELECT CASE WHEN g <= 50 THEN 'tenant' || g || '.com'
                        ELSE 'orphan-pdl' || g || '.com' END,
                   'pdl-' || g, 'PDL ' || g, 2000, '51-200', 'Milano',
                   'Lombardia', 'IT', 'Software', 'fixture'
              FROM generate_series(1, 5050) AS g
        """)

    seen = []
    original = claims_module.domain_key
    def counted(value):
        seen.append(value)
        return original(value)
    monkeypatch.setattr(claims_module, "domain_key", counted)
    output = tmp_path / "scoped.json"
    log_file = tmp_path / "scoped-phases.jsonl"
    assert main([
        "--ats-dsn", DSN, "--dry-run", "--limit-tenants", "50",
        "--output", str(output), "--log-file", str(log_file),
    ]) == 0
    assert set(seen) == {
        *(f"tenant{index}.com" for index in range(1, 51)),
        "https://www.tenant1.com/path", "strong-source.com",
    }
    assert not any("orphan" in value for value in seen)
    report = json.loads(output.read_text())
    assert report["golden"]["total"] == 50
    assert report["input"]["claims_by_source"]["company_domains"] == 105
    assert report["input"]["claims_by_source"]["pdl"] == 400
    domains_phase = next(
        json.loads(line) for line in log_file.read_text().splitlines()
        if json.loads(line)["phase"] == "domains"
    )
    assert domains_phase["rows"] == 52
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert set(_new_counts(conn).values()) == {0}
        _clean(conn)


def test_non_mergeable_domain_golden_unique_and_postgres_sync(migrated, tmp_path):
    with psycopg.connect(DSN, autocommit=True) as conn:
        _clean(conn)
        rows = [
            (IDS[0], "direct-a", "Direct", "shared-platform.com", "direct"),
            (IDS[1], "platform-a", "Platform A", "shared-platform.com", "aggregator"),
            (IDS[2], "platform-b", "Platform B", "shared-platform.com", "aggregator"),
            (IDS[3], "dirty\\", "Dirty", "ashby:theydo?embed=js\\", "direct"),
        ]
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO ats_companies "
                "(id, platform_id, slug, company_name, site_domain, country, source_type) "
                "VALUES (%s, 'oracle', %s, %s, %s, 'IT', %s)",
                rows,
            )
        conn.execute(
            "INSERT INTO company_domains (id, domain, company_name, source) "
            "VALUES (%s, 'shared-platform.com', 'Domain trade', 'fixture')",
            [DOMAIN_ID],
        )
        conn.execute(
            "INSERT INTO aziende_pdl "
            "(dominio, pdl_id, nome, fondata, fascia, localita, regione, paese, settore, fonte) "
            "VALUES ('shared-platform.com', 'pdl-shared', 'PDL trade', 2000, "
            "'51-200', 'Milano', 'Lombardia', 'IT', 'Software', 'fixture')"
        )
    output = tmp_path / "unique.json"
    assert main(["--ats-dsn", DSN, "--output", str(output)]) == 0
    report = json.loads(output.read_text())
    assert report["golden"]["total"] == 4
    assert report["writes"]["golden"]["written"] == 4
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert conn.execute(
            "SELECT count(*), count(DISTINCT golden_id) FROM companies_golden"
        ).fetchone() == (4, 4)
        rows = conn.execute("""
            SELECT canonical_key,trade_name FROM companies_golden
            WHERE canonical_key LIKE 'tenant:oracle:platform-%'
            ORDER BY canonical_key
        """).fetchall()
        assert rows == [
            ("tenant:oracle:platform-a", "Platform A"),
            ("tenant:oracle:platform-b", "Platform B"),
        ]
        assert conn.execute(
            "SELECT count(*) FROM company_entity_members WHERE linked_at IS NULL"
        ).fetchone()[0] == 0
        _clean(conn)


def test_linkedin_without_scheme_and_size_range_coverage(migrated, tmp_path):
    with psycopg.connect(DSN, autocommit=True) as conn:
        _clean(conn)
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO ats_companies "
                "(id, platform_id, slug, company_name, site_domain, pdl_linkedin_url, source_type) "
                "VALUES (%s, 'oracle', %s, %s, %s, %s, 'direct')",
                [
                    (IDS[0], "linkedin-one", "ATS One", "linkedin-one.com",
                     "linkedin.com/company/one"),
                    (IDS[1], "linkedin-two", "ATS Two", "linkedin-two.com", None),
                ],
            )
            cur.executemany(
                "INSERT INTO aziende_pdl "
                "(dominio, pdl_id, nome, fascia, linkedin_url, fonte) "
                "VALUES (%s, %s, %s, '51-200', %s, 'fixture')",
                [
                    ("linkedin-one.com", "pdl-li-one", "PDL One",
                     "https://www.linkedin.com/company/one/?trk=fixture"),
                    ("linkedin-two.com", "pdl-li-two", "PDL Two",
                     "www.linkedin.com/company/two"),
                ],
            )
    output = tmp_path / "linkedin.json"
    assert main(["--ats-dsn", DSN, "--output", str(output)]) == 0
    report = json.loads(output.read_text())
    assert report["coverage"]["linkedin_url"] == {
        "present": 2, "pct": 100.0,
        "winning_sources": {"ats": 1, "pdl": 1},
    }
    assert report["coverage"]["size_range"] == {
        "present": 2, "pct": 100.0, "winning_sources": {"pdl": 2},
    }
    with psycopg.connect(DSN, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT trade_name,linkedin_url,size_range FROM companies_golden ORDER BY trade_name"
        ).fetchall()
        assert rows == [
            ("ATS One", "https://www.linkedin.com/company/one", "51-200"),
            ("ATS Two", "https://www.linkedin.com/company/two", "51-200"),
        ]
        _clean(conn)


def test_carlsberg_lei_conflict_separates_golden_and_blocks_domain(migrated, tmp_path):
    old_lei = "5299001O0WJQYB5GYZ19"
    new_lei = "5493008YL42784DMWN61"
    with psycopg.connect(DSN, autocommit=True) as conn:
        _clean(conn)
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO ats_companies "
                "(id, platform_id, slug, company_name, lei, source_type) "
                "VALUES (%s, 'oracle', %s, %s, %s, 'direct')",
                [
                    (IDS[0], "carlsberg", "Carlsberg", old_lei),
                    (IDS[1], "carlsberg-breweries", "Carlsberg Breweries A/S", new_lei),
                ],
            )
            cur.executemany(
                "INSERT INTO bilanci "
                "(fxo_id, lei, periodo_fine, fonte, nome, paese, dominio) "
                "VALUES (%s, %s, %s, 'esef', %s, 'DK', 'carlsberggroup.com')",
                [
                    ("esef-old", old_lei, "2026-06-30", "CARLSBERG A/S"),
                    ("esef-new", new_lei, "2025-12-31", "CARLSBERG BREWERIES A/S"),
                ],
            )
        conn.execute(
            "INSERT INTO company_domains (id, domain, company_name, country, lei, source) "
            "VALUES (%s, 'carlsberggroup.com', 'Carlsberg Breweries A/S', 'DK', %s, 'wikidata')",
            [DOMAIN_ID, old_lei],
        )
    output = tmp_path / "carlsberg.json"
    assert main(["--ats-dsn", DSN, "--output", str(output)]) == 0
    report = json.loads(output.read_text())
    assert report["golden"]["total"] == 2
    assert report["golden"]["active"] == 2
    assert report["domain_policies"]["blocked"] == 1
    assert report["domain_policies"]["top10"][0] == {
        "domain": "carlsberggroup.com", "policy": "holding",
        "reason": "strong_id_conflict",
        "evidence": report["domain_policies"]["top10"][0]["evidence"],
    }
    assert set(report["domain_policies"]["top10"][0]["evidence"]["conflicts"]["lei"]) == {
        old_lei, new_lei,
    }
    with psycopg.connect(DSN, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT canonical_key,lei,legal_name FROM companies_golden ORDER BY canonical_key"
        ).fetchall()
        assert rows == [
            (f"lei:{old_lei}", old_lei, "CARLSBERG A/S"),
            (f"lei:{new_lei}", new_lei, "CARLSBERG BREWERIES A/S"),
        ]
        policy = conn.execute(
            "SELECT policy,merge_allowed,reason FROM company_domain_policies "
            "WHERE domain='carlsberggroup.com'"
        ).fetchone()
        assert policy == ("holding", False, "strong_id_conflict")
        _clean(conn)
