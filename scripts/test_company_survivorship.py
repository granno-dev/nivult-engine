import json

import duckdb
import pytest

from nivult.ats.company_claims import Claim
from nivult.ats.company_golden import build_golden
from nivult.ats.company_resolution import Subject, resolve_subjects

LEI_ONE = "815600F25FF44EF1FA76"
LEI_TWO = "ABCDEFGHIJKLMNOPQR30"


@pytest.fixture
def con():
    connection = duckdb.connect()
    yield connection
    connection.close()


@pytest.fixture
def resolution():
    return resolve_subjects([Subject("tenant:ats:acme", domain="example.com")])


def claim(attribute, value, source, record, observed="2026-01-01T00:00:00Z", **kwargs):
    return Claim.create(
        entity_key="domain:example.com",
        attribute=attribute,
        value=value,
        source=source,
        source_record_id=record,
        observed_at=observed,
        **kwargs,
    )


def test_complete_attribute_matrix_and_lineage(con, resolution):
    claims = [
        claim("primary_domain", "example.com", "pdl", "pdl-domain"),
        claim("primary_domain", "https://www.example.com", "ats", "ats-domain"),
        claim("trade_name", "PDL trade", "pdl", "pdl-name"),
        claim("trade_name", "ATS trade", "ats", "ats-name"),
        claim("legal_name", "Registry legal", "sirene", "reg-legal"),
        claim("legal_name", "GLEIF legal", "gleif", "gleif-legal"),
        claim("hq_country", "FR", "sirene", "reg-country"),
        claim("hq_country", "IT", "gleif", "gleif-country"),
        claim("hq_region", "IDF", "sirene", "reg-region"),
        claim("hq_region", "Lombardia", "gleif", "gleif-region"),
        claim("hq_city", "Paris", "sirene", "reg-city"),
        claim("hq_city", "Milano", "gleif", "gleif-city"),
        claim("industry", "Wikidata industry", "wikidata", "Q42-industry"),
        claim("industry", "Registry industry", "sirene", "reg-industry"),
        claim("headcount", 20, "sirene", "reg-employees", evidence={"scope": "legal_entity"}),
        claim("headcount", 150, "wikidata", "Q42-employees", evidence={"scope": "group"}),
        claim("size_range", "20-49", "sirene", "reg-band"),
        claim("size_range", "51-200", "pdl", "pdl-size"),
        claim("founded_date", 2005, "pdl", "pdl-founded", evidence={"precision": "year"}),
        claim("founded_date", "1999-02-03", "sirene", "reg-founded"),
        claim("description", "Job description", "jobs", "jobs-description"),
        claim("description", "ATS description", "ats", "ats-description"),
        claim("linkedin_url", "https://www.linkedin.com/company/pdl", "pdl", "pdl-li"),
        claim("linkedin_url", "https://www.linkedin.com/company/acme", "site", "site-li"),
        claim("lei", LEI_TWO, "ats", "ats-lei"),
        claim("lei", LEI_ONE, "gleif", "gleif-lei"),
        claim("logo_url", "https://commons.example/logo.png", "wikidata", "Q42-logo"),
        claim("logo_url", "https://cdn.example/ats.png", "ats", "ats-logo"),
        claim("wikidata_qid", "Q42", "wikidata", "Q42-id"),
        claim("registry_key", "FR:123456789", "sirene", "reg-id"),
    ]
    build = build_golden(con, claims, resolution)
    row = build.golden[0]
    expected = {
        "primary_domain": "example.com",
        "trade_name": "ATS trade",
        "legal_name": "GLEIF legal",
        "hq_country": "IT",
        "hq_region": "Lombardia",
        "hq_city": "Milano",
        "industry": "Registry industry",
        "headcount": 150,
        "headcount_scope": "group",
        "size_range": "51-200",
        "founded_date": "1999-02-03",
        "founded_precision": "day",
        "description": "ATS description",
        "linkedin_url": "https://www.linkedin.com/company/acme",
        "lei": LEI_ONE,
        "logo_url": "https://cdn.example/ats.png",
        "wikidata_qid": "Q42",
        "registry_country": "FR",
        "registry_id": "123456789",
    }
    assert {key: row[key] for key in expected} == expected
    lineage = json.loads(row["lineage"])
    assert lineage["trade_name"]["source"] == "ats"
    assert lineage["legal_name"]["source"] == "gleif"
    assert lineage["industry"]["source"] == "sirene"
    assert lineage["headcount"]["source"] == "wikidata"
    assert lineage["size_range"]["source"] == "pdl"
    assert lineage["founded_date"]["source"] == "sirene"
    assert lineage["linkedin_url"]["source"] == "site"
    assert lineage["lei"]["source"] == "gleif"
    assert build_golden(con, reversed(claims), resolution).golden[0]["content_hash"] == row["content_hash"]


def test_recent_null_and_empty_string_never_overwrite_valid_value(con, resolution):
    claims = [
        claim("trade_name", "Valid name", "pdl", "valid", "2025-01-01T00:00:00Z"),
        claim("trade_name", None, "ats", "null", "2027-01-01T00:00:00Z"),
        claim("trade_name", "   ", "site", "empty", "2026-06-01T00:00:00Z"),
    ]
    row = build_golden(con, claims, resolution).golden[0]
    assert row["trade_name"] == "Valid name"
    assert json.loads(row["lineage"])["trade_name"]["source_record_id"] == "valid"


def test_tie_break_is_deterministic(con, resolution):
    claims = [
        claim("trade_name", "B name", "ats", "b"),
        claim("trade_name", "A name", "ats", "a"),
    ]
    first = build_golden(con, claims, resolution).golden[0]
    second = build_golden(con, reversed(claims), resolution).golden[0]
    assert first["trade_name"] == "A name"
    assert first["content_hash"] == second["content_hash"]


def test_verification_and_completeness_precede_recency(con, resolution):
    claims = [
        claim(
            "legal_name",
            "Unverified newer",
            "gleif",
            "a",
            "2027-01-01T00:00:00Z",
            verification="unverified",
        ),
        claim(
            "legal_name",
            "Verified older",
            "gleif",
            "b",
            "2025-01-01T00:00:00Z",
            verification="registry_verified",
        ),
        claim("description", "Complete", "site", "c", completeness=90),
        claim(
            "description",
            "Recent incomplete",
            "site",
            "d",
            "2027-01-01T00:00:00Z",
            completeness=10,
        ),
    ]
    row = build_golden(con, claims, resolution).golden[0]
    assert row["legal_name"] == "Verified older"
    assert row["description"] == "Complete"


def test_headcount_scope_and_founded_precision(con, resolution):
    claims = [
        claim("headcount", 20, "sirene", "reg", evidence={"scope": "legal_entity"}),
        claim("founded_date", 2005, "pdl", "pdl", evidence={"precision": "year"}),
    ]
    row = build_golden(con, claims, resolution).golden[0]
    assert row["headcount_scope"] == "legal_entity"
    assert row["founded_date"] == "2005-01-01"
    assert row["founded_precision"] == "year"


def test_steward_active_wins_and_revoked_is_ignored(con, resolution):
    automatic = claim("legal_name", "GLEIF legal", "gleif", "gleif", "2027-01-01T00:00:00Z")
    steward = claim(
        "legal_name",
        "Steward legal",
        "steward",
        "ticket-42",
        "2024-01-01T00:00:00Z",
        completeness=1,
    )
    row = build_golden(con, [automatic, steward], resolution).golden[0]
    assert row["legal_name"] == "Steward legal"
    assert json.loads(row["lineage"])["legal_name"]["priority"] == 32767

    revoked = Claim.create(
        entity_key="domain:example.com",
        attribute="legal_name",
        value="Revoked steward",
        source="steward",
        source_record_id="ticket-43",
        status="revoked",
        observed_at="2028-01-01T00:00:00Z",
    )
    row = build_golden(con, [automatic, revoked], resolution).golden[0]
    assert row["legal_name"] == "GLEIF legal"


def test_quarantined_and_rejected_claims_are_excluded(con, resolution):
    valid = claim("trade_name", "Valid", "pdl", "valid")
    quarantined = claim("trade_name", "Bad", "ats", "quarantined", status="quarantined")
    rejected = claim(
        "trade_name", "Rejected", "site", "rejected", verification="rejected",
    )
    row = build_golden(con, [valid, quarantined, rejected], resolution).golden[0]
    assert row["trade_name"] == "Valid"


def test_claim_and_golden_ids_are_uuid5_and_stable(con, resolution):
    first = claim("trade_name", "Acme", "ats", "acme")
    second = claim("trade_name", "Acme", "ats", "acme")
    assert first.claim_id == second.claim_id
    assert first.value_hash == second.value_hash
    assert build_golden(con, [first], resolution).golden[0]["golden_id"] == (
        build_golden(con, [second], resolution).golden[0]["golden_id"]
    )
