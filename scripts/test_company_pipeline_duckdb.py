import json
import socket

import duckdb
import pytest

from nivult.ats.company_claims import (
    Claim,
    claims_to_duckdb,
    load_ats_snapshot,
    load_gleif_snapshot,
    load_pdl_parquet,
    load_registry_snapshot,
    load_wikidata_snapshot,
)
from nivult.ats.company_golden import build_golden
from nivult.ats.company_outcore import _dedupe_claims
from nivult.ats.company_resolution import resolve_subjects, subjects_from_ats_rows
from nivult.ats.company_shadow import DuckDBConfig, configure_duckdb

LEI = "815600F25FF44EF1FA76"
ATS_ONE = "11111111-1111-4111-8111-111111111111"
ATS_TWO = "22222222-2222-4222-8222-222222222222"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


def write_parquet(con, path, columns, rows):
    values = ",".join(
        "(" + ",".join("?" for _ in columns) + ")" for _ in rows
    )
    parameters = [value for row in rows for value in row]
    escaped = str(path).replace("'", "''")
    con.execute(
        f"COPY (SELECT * FROM (VALUES {values}) AS t({', '.join(columns)})) "
        f"TO '{escaped}' (FORMAT PARQUET)",
        parameters,
    )


@pytest.fixture
def snapshots(tmp_path):
    con = duckdb.connect()
    paths = {name: tmp_path / f"{name}.parquet" for name in (
        "pdl", "gleif", "wikidata", "registry", "ats",
    )}
    write_parquet(
        con, paths["pdl"],
        ("id", "dominio", "nome", "fondata", "fascia", "localita", "regione",
         "paese", "settore", "linkedin_url", "observed_at"),
        [("pdl-1", "example.com", "PDL trade", 2005, "51-200", "Milano",
          "Lombardia", "IT", "PDL industry",
          "https://www.linkedin.com/company/acme", "2026-01-01T00:00:00Z")],
    )
    write_parquet(
        con, paths["gleif"],
        ("lei", "website", "legal_name", "country", "region", "city", "founded",
         "observed_at"),
        [(LEI, "example.com", "GLEIF legal", "IT", "Lombardia", "Milano",
          "2000-01-02", "2026-01-02T00:00:00Z")],
    )
    write_parquet(
        con, paths["wikidata"],
        ("wikidata_qid", "website", "name", "industry", "employees", "country",
         "linkedin_url", "logo_url", "observed_at"),
        [("Q42", "example.com", "Wikidata trade", "Wikidata industry", 150, "IT",
          "https://www.linkedin.com/company/acme", "https://cdn.example/wd.png",
          "2026-01-03T00:00:00Z")],
    )
    write_parquet(
        con, paths["registry"],
        ("source", "country", "registro_id", "website", "legal_name", "region",
         "city", "industry", "employees", "founded", "observed_at"),
        [("sirene", "FR", "123456789", "example.com", "Registry legal", "IDF",
          "Paris", "Registry industry", 20, "1998-02-03", "2026-01-04T00:00:00Z")],
    )
    ats_columns = (
        "company_id", "platform_id", "slug", "company_name", "site_domain", "country",
        "lei", "wikidata_qid", "registry_country", "registry_id", "linkedin_url",
        "logo_url", "employees_site", "industry_site", "site_description",
        "source_type", "observed_at",
    )
    common = (
        "greenhouse", "acme", "ATS trade", "example.com", "IT", LEI, "Q42", "FR",
        "123456789", "https://www.linkedin.com/company/acme",
        "https://cdn.example/ats.png", 140, "Site industry", "Site description",
        "direct", "2026-01-05T00:00:00Z",
    )
    write_parquet(
        con, paths["ats"], ats_columns,
        [(ATS_ONE, *common), (ATS_TWO, *common)],
    )
    yield con, paths
    con.close()


def test_snapshot_pipeline_full_incremental_and_lineage(snapshots):
    con, paths = snapshots
    configure_duckdb(con, DuckDBConfig(
        temp_dir=str(paths["pdl"].parent / "duckdb-spill"),
    ))
    ats_rows = con.execute(
        f"SELECT * FROM read_parquet('{paths['ats']}')"
    ).fetchall()
    ats_columns = [item[0] for item in con.description]
    subjects = subjects_from_ats_rows(
        dict(zip(ats_columns, row, strict=True)) for row in ats_rows
    )
    resolution = resolve_subjects(subjects)
    assert len(resolution.entities) == 1
    assert len(resolution.members) == 2

    claims = []
    for loader, name in (
        (load_pdl_parquet, "pdl"),
        (load_gleif_snapshot, "gleif"),
        (load_wikidata_snapshot, "wikidata"),
        (load_registry_snapshot, "registry"),
        (load_ats_snapshot, "ats"),
    ):
        claims.extend(loader(con, paths[name], snapshot=f"fixture-{name}-v1"))
    full = build_golden(con, claims, resolution)
    assert len(full.golden) == 1
    row = full.golden[0]
    assert row["trade_name"] == "ATS trade"
    assert row["legal_name"] == "GLEIF legal"
    assert row["industry"] == "Registry industry"
    assert row["headcount"] == 150
    assert row["headcount_scope"] == "group"
    assert row["size_range"] == "51-200"
    assert row["founded_date"] == "1998-02-03"
    assert row["founded_precision"] == "day"
    assert row["description"] == "Site description"
    assert row["logo_url"] == "https://cdn.example/ats.png"
    lineage = json.loads(row["lineage"])
    assert lineage["legal_name"]["source"] == "gleif"
    assert lineage["industry"]["source"] == "sirene"
    assert lineage["headcount"]["source"] == "wikidata"
    claim_ids = {claim.claim_id for claim in claims}
    assert all(item["claim_id"] in claim_ids for item in lineage.values())

    permuted = build_golden(con, reversed(claims), resolution)
    assert permuted.golden[0]["content_hash"] == row["content_hash"]

    changed = Claim.create(
        entity_key="domain:example.com",
        attribute="trade_name",
        value="ATS new trade",
        source="ats",
        source_record_id="new-ats-observation",
        observed_at="2027-01-01T00:00:00Z",
    )
    updated_claims = [*claims, changed]
    expected = build_golden(con, updated_claims, resolution)
    incremental = build_golden(
        con,
        updated_claims,
        resolution,
        changed_entity_keys={"domain:example.com"},
    )
    assert incremental.golden == expected.golden
    assert incremental.members == expected.members
    assert incremental.domain_policies == expected.domain_policies
    assert incremental.golden[0]["trade_name"] == "ATS new trade"
    assert len(incremental.members) == 2

    empty = build_golden(
        con,
        updated_claims,
        resolution,
        changed_entity_keys={"domain:unknown.example"},
    )
    assert empty.golden == ()
    assert empty.members == ()


def test_claim_natural_key_dedupe_is_deterministic():
    common = {
        "entity_key": "registry:FR:123456789", "attribute": "legal_name",
        "value": "Registry legal", "source": "sirene",
        "source_record_id": "sirene:123456789:tenant-a",
    }
    low = Claim.create(
        **common, confidence=0.1, observed_at="2020-01-01T00:00:00Z",
        evidence={"winner": "low"},
    )
    high = Claim.create(
        **common, confidence=0.9, observed_at="2027-01-01T00:00:00Z",
        evidence={"winner": "high"},
    )
    for claims in ([low, high], [high, low]):
        with duckdb.connect() as con:
            claims_to_duckdb(con, claims)
            assert _dedupe_claims(con) == 1
            row = con.execute(
                "SELECT confidence,evidence,observed_at FROM company_claims"
            ).fetchone()
            assert row[0] == pytest.approx(0.9)
            assert json.loads(row[1]) == {"winner": "high"}
            assert row[2].year == 2027
