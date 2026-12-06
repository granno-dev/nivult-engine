import argparse
import os
from dataclasses import replace

import psycopg
import pytest

from nivult import migrate
from nivult.ats.company_claims import Claim, claims_from_ats
from nivult.ats.company_golden import build_golden
from nivult.ats.company_resolution import Subject, resolve_subjects, subjects_from_ats_rows
from nivult.ats.company_sync import MergeGraphError, sync_build
from nivult.ats.company_sync import merge_companies as apply_merges

DSN = os.environ.get("NIVULT_TEST_ATS_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="richiede PostgreSQL ATS isolato esplicito")

ATS_ONE = "11111111-1111-4111-8111-111111111111"
ATS_TWO = "22222222-2222-4222-8222-222222222222"
DOMAIN_ID = "33333333-3333-4333-8333-333333333333"
NEW_INDEXES = (
    "company_claims_build_idx",
    "company_claims_identifier_idx",
    "company_claims_source_idx",
    "company_entity_members_golden_idx",
    "companies_golden_domain_idx",
    "companies_golden_lei_idx",
    "companies_golden_wikidata_idx",
    "companies_golden_registry_idx",
    "companies_golden_merged_idx",
)


@pytest.fixture(scope="module")
def migrated():
    original = migrate.ats_migrator_database_url
    migrate.ats_migrator_database_url = lambda: DSN
    try:
        for _ in range(2):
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
        "TRUNCATE ats_jobs, ats_companies, company_domains, "
        "aziende_vendibili, ats_platforms CASCADE"
    )
    conn.execute(
        "INSERT INTO ats_platforms (id, name, api_type) VALUES ('oracle', 'Oracle', 'json')"
    )


@pytest.fixture
def db(migrated):
    with psycopg.connect(DSN, autocommit=True) as conn:
        _clean(conn)
        yield conn
        _clean(conn)


def test_migrations_scope_idempotence_indexes_and_no_api_grant(db):
    versions = {
        row[0] for row in db.execute(
            "SELECT version FROM schema_migrations WHERE version IN (119, 120, 121)"
        )
    }
    assert versions == {119, 120, 121}
    migrations = {migration.version: migration for migration in migrate.discover()}
    assert migrations[119].scope == "ats"
    assert migrations[119].transactional
    assert migrations[120].scope == "ats"
    assert migrations[120].transactional
    assert migrations[121].scope == "ats"
    assert migrations[121].transactional
    for name in NEW_INDEXES:
        assert db.execute(
            "SELECT indisvalid, indisready FROM pg_index "
            "WHERE indexrelid = to_regclass(%s)",
            (f"public.{name}",),
        ).fetchone() == (True, True)
    if db.execute("SELECT 1 FROM pg_roles WHERE rolname='nivult_api_lettura'").fetchone():
        assert not db.execute(
            "SELECT has_table_privilege('nivult_api_lettura', "
            "'public.company_claims', 'SELECT')"
        ).fetchone()[0]


def test_invalid_concurrent_index_is_recovered(db):
    db.execute(
        "UPDATE pg_index SET indisvalid=false "
        "WHERE indexrelid='public.company_claims_build_idx'::regclass"
    )
    migration = next(item for item in migrate.discover() if item.version == 120)
    with db.transaction():
        db.execute(migration.sql)
    assert db.execute(
        "SELECT indisvalid, indisready FROM pg_index "
        "WHERE indexrelid='public.company_claims_build_idx'::regclass"
    ).fetchone() == (True, True)


def _seed_legacy(conn):
    conn.execute(
        "INSERT INTO company_domains (id, domain, company_name, source) "
        "VALUES (%s, 'example.com', 'Legacy domain', 'fixture')",
        (DOMAIN_ID,),
    )
    conn.execute(
        "INSERT INTO ats_companies (id, platform_id, slug, company_name, site_domain) "
        "VALUES (%s, 'oracle', 'acme-a', 'Legacy A', 'example.com'), "
        "(%s, 'oracle', 'acme-b', 'Legacy B', 'example.com')",
        (ATS_ONE, ATS_TWO),
    )
    conn.execute(
        "INSERT INTO aziende_vendibili (company_id, nome) VALUES (%s, 'Legacy A')",
        (ATS_ONE,),
    )


def _legacy_snapshot(conn):
    snapshot = {}
    for table, key in (
        ("ats_companies", "id"),
        ("company_domains", "id"),
        ("aziende_vendibili", "company_id"),
    ):
        rows = conn.execute(
            f"SELECT to_jsonb(row)::text FROM "
            f"(SELECT * FROM {table} ORDER BY {key}) AS row"
        ).fetchall()
        snapshot[table] = [row[0] for row in rows]
    return snapshot


def _ats_rows():
    return [
        {
            "company_id": ATS_ONE,
            "platform_id": "oracle",
            "slug": "acme-a",
            "company_name": "ATS A",
            "site_domain": "example.com",
            "source_type": "direct",
        },
        {
            "company_id": ATS_TWO,
            "platform_id": "oracle",
            "slug": "acme-b",
            "company_name": "ATS B",
            "site_domain": "example.com",
            "source_type": "direct",
        },
    ]


def _multi_tenant_build(con):
    rows = _ats_rows()
    subjects = subjects_from_ats_rows(rows)
    subjects.append(Subject(
        "company-domain:example.com",
        domain="example.com",
        member_key=f"domain_record:{DOMAIN_ID}",
        domain_id=DOMAIN_ID,
    ))
    resolution = resolve_subjects(subjects)
    claims = claims_from_ats(rows, snapshot="postgres-fixture")
    claims.append(Claim.create(
        entity_key="domain:example.com",
        attribute="legal_name",
        value="Golden legal",
        source="steward",
        source_record_id="ticket-shadow",
        observed_at="2026-01-01T00:00:00Z",
    ))
    return build_golden(con, claims, resolution), claims


def test_double_copy_upsert_no_rewrite_multi_tenant_and_legacy_unchanged(db):
    import duckdb

    _seed_legacy(db)
    before = _legacy_snapshot(db)
    con = duckdb.connect()
    build, claims = _multi_tenant_build(con)
    con.close()
    claim_rows = [claim.to_row() for claim in claims]

    first = sync_build(db, build, claims=claim_rows)
    assert first["golden"]["written"] == 1
    assert first["members"]["written"] == 3
    timestamps = {
        "golden": db.execute(
            "SELECT updated_at FROM companies_golden"
        ).fetchone()[0],
        "members": db.execute(
            "SELECT member_key, updated_at FROM company_entity_members ORDER BY member_key"
        ).fetchall(),
        "claims": db.execute(
            "SELECT claim_id, ingested_at FROM company_claims ORDER BY claim_id"
        ).fetchall(),
    }

    second = sync_build(db, build, claims=claim_rows)
    assert second["claims"]["written"] == 0
    assert second["golden"]["written"] == 0
    assert second["merges"]["written"] == 0
    assert second["members"]["written"] == 0
    assert second["domain_policies"]["written"] == 0
    assert db.execute("SELECT count(*) FROM company_claims").fetchone()[0] == len(claims)
    assert db.execute("SELECT count(*) FROM companies_golden").fetchone()[0] == 1
    assert db.execute(
        "SELECT count(DISTINCT golden_id) FROM company_entity_members"
    ).fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM company_entity_members").fetchone()[0] == 3
    assert db.execute("SELECT updated_at FROM companies_golden").fetchone()[0] == (
        timestamps["golden"]
    )
    assert db.execute(
        "SELECT member_key, updated_at FROM company_entity_members ORDER BY member_key"
    ).fetchall() == timestamps["members"]
    assert db.execute(
        "SELECT claim_id, ingested_at FROM company_claims ORDER BY claim_id"
    ).fetchall() == timestamps["claims"]
    assert _legacy_snapshot(db) == before


def test_merge_preserves_old_entity_and_is_idempotent(db):
    import duckdb

    con = duckdb.connect()
    first = build_golden(
        con,
        [],
        resolve_subjects([Subject("tenant:ats:first", domain="first.com")]),
    )
    second = build_golden(
        con,
        [],
        resolve_subjects([Subject("tenant:ats:second", domain="second.com")]),
    )
    con.close()
    sync_build(db, first)
    old_id = second.golden[0]["golden_id"]
    new_id = first.golden[0]["golden_id"]
    merged = replace(second, merges={old_id: new_id})

    sync_build(db, second)
    assert apply_merges(db, {old_id: new_id})["written"] == 1
    rerun = sync_build(db, merged)
    assert rerun["golden"]["written"] == 0
    assert rerun["merges"]["written"] == 0
    assert db.execute("SELECT count(*) FROM companies_golden").fetchone()[0] == 2
    assert db.execute(
        "SELECT status, merged_into::text FROM companies_golden WHERE golden_id=%s",
        (old_id,),
    ).fetchone() == ("merged", new_id)

    assert apply_merges(db, {})["written"] == 0


GRAPH_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
GRAPH_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
GRAPH_C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"


def _active_golden(conn, *golden_ids):
    for golden_id in golden_ids:
        conn.execute(
            "INSERT INTO companies_golden "
            "(golden_id, canonical_key, status, builder_version, content_hash, built_at) "
            "VALUES (%s, %s, 'active', 'test', repeat('a', 64), now())",
            (golden_id, golden_id),
        )


def test_two_node_cycle_is_blocked_without_state_corruption(db):
    _active_golden(db, GRAPH_A, GRAPH_B)
    assert apply_merges(db, {GRAPH_A: GRAPH_B})["written"] == 1
    with pytest.raises(MergeGraphError, match="ciclo merged_into"):
        apply_merges(db, {GRAPH_B: GRAPH_A})
    assert db.execute(
        "SELECT status, merged_into FROM companies_golden WHERE golden_id=%s",
        (GRAPH_B,),
    ).fetchone() == ("active", None)
    assert db.execute(
        "SELECT merged_into::text FROM companies_golden WHERE golden_id=%s",
        (GRAPH_A,),
    ).fetchone()[0] == GRAPH_B


def test_three_node_cycle_is_blocked_without_state_corruption(db):
    _active_golden(db, GRAPH_A, GRAPH_B, GRAPH_C)
    assert apply_merges(db, {GRAPH_A: GRAPH_B, GRAPH_B: GRAPH_C})["written"] == 2
    with pytest.raises(MergeGraphError, match="ciclo merged_into"):
        apply_merges(db, {GRAPH_C: GRAPH_A})
    assert db.execute(
        "SELECT status, merged_into FROM companies_golden WHERE golden_id=%s",
        (GRAPH_C,),
    ).fetchone() == ("active", None)
    assert db.execute(
        "SELECT golden_id::text, merged_into::text FROM companies_golden "
        "WHERE golden_id IN (%s, %s) ORDER BY golden_id",
        (GRAPH_A, GRAPH_B),
    ).fetchall() == [(GRAPH_A, GRAPH_C), (GRAPH_B, GRAPH_C)]


def test_merge_path_is_compressed_single_hop_and_rerun_is_noop(db):
    _active_golden(db, GRAPH_A, GRAPH_B, GRAPH_C)
    assert apply_merges(db, {GRAPH_A: GRAPH_B})["written"] == 1
    compressed = apply_merges(db, {GRAPH_B: GRAPH_C})
    assert compressed["written"] == 2
    assert db.execute(
        "SELECT golden_id::text, merged_into::text FROM companies_golden "
        "WHERE golden_id IN (%s, %s) ORDER BY golden_id",
        (GRAPH_A, GRAPH_B),
    ).fetchall() == [(GRAPH_A, GRAPH_C), (GRAPH_B, GRAPH_C)]
    assert db.execute(
        "SELECT status, merged_into FROM companies_golden WHERE golden_id=%s",
        (GRAPH_C,),
    ).fetchone() == ("active", None)
    timestamps = db.execute(
        "SELECT golden_id, updated_at FROM companies_golden "
        "WHERE golden_id IN (%s, %s) ORDER BY golden_id",
        (GRAPH_A, GRAPH_B),
    ).fetchall()

    rerun = apply_merges(db, {GRAPH_B: GRAPH_C})
    assert rerun["written"] == 0
    assert db.execute(
        "SELECT golden_id, updated_at FROM companies_golden "
        "WHERE golden_id IN (%s, %s) ORDER BY golden_id",
        (GRAPH_A, GRAPH_B),
    ).fetchall() == timestamps
    assert db.execute(
        "SELECT count(*) FROM companies_golden AS source "
        "JOIN companies_golden AS target ON source.merged_into = target.golden_id "
        "WHERE target.status = 'merged' OR target.merged_into IS NOT NULL"
    ).fetchone()[0] == 0


def test_membership_fk_cascade_preserves_golden_and_claims(db):
    import duckdb

    _seed_legacy(db)
    with duckdb.connect() as con:
        build, claims = _multi_tenant_build(con)
    sync_build(db, build, claims=[claim.to_row() for claim in claims])
    assert db.execute("SELECT count(*) FROM company_entity_members").fetchone()[0] == 3
    policies = db.execute(
        "SELECT conname, confdeltype FROM pg_constraint "
        "WHERE conname IN ('company_entity_members_ats_company_id_fkey', "
        "'company_entity_members_domain_id_fkey') ORDER BY conname"
    ).fetchall()
    assert policies == [
        ("company_entity_members_ats_company_id_fkey", "c"),
        ("company_entity_members_domain_id_fkey", "c"),
    ]

    db.execute("DELETE FROM ats_companies WHERE id=%s", (ATS_ONE,))
    assert db.execute("SELECT count(*) FROM company_entity_members").fetchone()[0] == 2
    db.execute("DELETE FROM company_domains WHERE id=%s", (DOMAIN_ID,))
    assert db.execute("SELECT count(*) FROM company_entity_members").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM companies_golden").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM company_claims").fetchone()[0] == len(claims)
