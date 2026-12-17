from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import duckdb
import httpx
import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from nivult.api_clienti import dati, demo, opensearch, v1, vivo
from nivult.ats.fonti_escluse import PIATTAFORME_ESCLUSE_PUBBLICO
from nivult.rate_limit import SlidingWindowRateLimiter


def _all_keys(value):
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in _all_keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in _all_keys(item)}
    return set()


def _parse_ts(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _os_matches(doc, clause):
    if "term" in clause:
        field, expected = next(iter(clause["term"].items()))
        value = doc.get(field)
        values = value if isinstance(value, list) else [value]
        return str(expected).casefold() in {
            str(v).casefold() for v in values if v is not None}
    if "terms" in clause:
        field, expected = next(iter(clause["terms"].items()))
        value = doc.get(field)
        values = value if isinstance(value, list) else [value]
        folded = {str(v).casefold() for v in values if v is not None}
        return bool(folded & {str(v).casefold() for v in expected})
    if "exists" in clause:
        value = doc.get(clause["exists"]["field"])
        return value is not None and value != ""
    if "range" in clause:
        field, bounds = next(iter(clause["range"].items()))
        value = _parse_ts(doc.get(field))
        if value is None:
            return False
        if "gte" in bounds and value < _parse_ts(bounds["gte"]):
            return False
        return not ("lt" in bounds and value >= _parse_ts(bounds["lt"]))
    if "match_phrase" in clause:
        field, expected = next(iter(clause["match_phrase"].items()))
        return str(expected).casefold() in str(doc.get(field) or "").casefold()
    if "multi_match" in clause:
        spec = clause["multi_match"]
        terms = str(spec["query"]).casefold().split()
        for name in spec["fields"]:
            value = doc.get(name.split("^", 1)[0])
            haystack = (" ".join(str(v) for v in value) if isinstance(value, list)
                        else str(value or ""))
            if all(term in haystack.casefold() for term in terms):
                return True
        return False
    raise AssertionError(f"unsupported fake OpenSearch clause: {clause}")


def _fake_opensearch_handler(docs, calls):
    def handler(request):
        body = json.loads(request.content)
        calls.append((request.url.path, body))
        query = body["query"]["bool"]
        matched = [
            doc for doc in docs
            if all(_os_matches(doc, c) for c in query.get("filter", []))
            and not any(_os_matches(doc, c) for c in query.get("must_not", []))
            and all(_os_matches(doc, c) for c in query.get("must", []))
        ]
        matched.sort(key=lambda d: d.get("id") or "", reverse=True)
        matched.sort(
            key=lambda d: (_parse_ts(d.get("posted_at")) is not None,
                           _parse_ts(d.get("posted_at")) or datetime.min.replace(tzinfo=UTC)),
            reverse=True)
        fields = body["_source"]
        hits = [{"_source": {k: doc[k] for k in fields if doc.get(k) is not None}}
                for doc in matched[:body["size"]]]
        return httpx.Response(200, json={"timed_out": False, "hits": {"hits": hits}})
    return handler


@pytest.fixture
def live_demo(tmp_path, monkeypatch):
    path = tmp_path / "api-clienti.duckdb"
    conn = duckdb.connect(str(path))
    conn.execute("""
        CREATE TABLE aziende (
            raw VARCHAR, company VARCHAR, ats VARCHAR, company_slug VARCHAR,
            country VARCHAR, industry VARCHAR, employees INTEGER, technologies VARCHAR[]
        );
        CREATE TABLE offerte (
            raw VARCHAR, id VARCHAR, title VARCHAR, company VARCHAR, ats VARCHAR,
            company_slug VARCHAR, country VARCHAR, city VARCHAR, category VARCHAR, seniority VARCHAR, language VARCHAR,
            remote VARCHAR, technologies VARCHAR[], posted_at TIMESTAMP
        )
    """)
    now = datetime.now(UTC).replace(microsecond=0)
    os_docs = []
    bands = [("201-500", 250), ("11-50", 25), ("1001-5000", 2500),
             ("501-1000", 750)]
    for i in range(1, 10):
        employee_band, employees = bands[(i - 1) % len(bands)]
        technologies = ["SAP", "Python"] if i % 3 == 1 else (
            ["Snowflake"] if i % 3 == 2 else ["Salesforce", "Python"])
        country = "DE" if i % 2 == 0 else "US"
        ats = "greenhouse" if i % 2 == 0 else "lever"
        company_raw = {
            "id": f"internal-company-{i}", "company": f"Acme {i:02d}",
            "company_slug": f"acme-{i}", "domain": f"acme{i}.example",
            "country": country, "ats": ats, "source_type": "direct",
            "headquarters": {"country": country, "source": "company_site"},
            "company_name_source": "company_site",
            "logo": f"/loghi/{ats}.png", "employees": employees,
            "size_range": employee_band, "size_range_source": "wikidata",
            "active_jobs": i * 10,
            "jobs_posted_30d": i,
            "technologies": [{"technology": technology, "active_jobs": i}
                             for technology in technologies],
            "description": "private full profile", "recruiter": "private@example.com",
            "contact_email": "private@example.com",
        }
        conn.execute(
            "INSERT INTO aziende VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [json.dumps(company_raw), f"Acme {i:02d}", ats, f"acme-{i}",
             country, "Software", employees, technologies])
        posted = now - timedelta(days=i)
        job_raw = {
            "id": f"internal-job-{i}", "title": f"Data Engineer {i}",
            "company": f"Acme {i:02d}", "company_slug": f"acme-{i}",
            "company_domain": f"acme{i}.example", "country": country,
            "city": "Berlin" if country == "DE" else "New York", "ats": ats,
            "source_type": "direct", "technologies": technologies,
            "posted_at": posted.isoformat(), "last_seen": (now - timedelta(hours=i)).isoformat(),
            "remote": "remote" if i % 2 == 0 else "onsite",
            "description": "private full description", "url": f"https://jobs.example/{i}",
            "recruiter": "private@example.com", "contact_email": "private@example.com",
        }
        conn.execute(
            "INSERT INTO offerte VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [json.dumps(job_raw), f"job-{i}", f"Data Engineer {i}", f"Acme {i:02d}",
             ats, f"acme-{i}", country, "Berlin" if country == "DE" else "New York",
             "Data & Analytics", "mid", "en",
             "remote" if i % 2 == 0 else "onsite", technologies,
             posted.replace(tzinfo=None)])
        os_docs.append(job_raw)
    bad_companies = [
        ("Portal", "jsonld", "portal", "jobtarget.com", 10),
        ("Government", "mycareersfuture", "government", "gov.sg", 10),
        ("Collapsed", "lever", "collapsed", "collapsed.example", 10000),
        ("No Domain", "lever", "no-domain", None, 10),
        ("MANPOWER", "lever", "manpower", "manpower.com", 50),
        ("Allied Universal", "icims", "securitycareers-aus", "aus.com", 100),
        ("Aggregated", "lever", "aggregated", "aggregated.example", 10),
        ("Job Listings at Prime Group Holdings", "icims", "prime", "goprimegroup.com", 13),
        ("Q689791", "successfactors", "iss", "issworld.com", 79),
    ]
    for company, ats, slug, domain, active in bad_companies:
        raw = {"company": company, "company_slug": slug, "domain": domain, "ats": ats,
               "source_type": "aggregator" if company == "Aggregated" else "direct",
               "size_range": "201-500", "active_jobs": active,
               "technologies": [{"technology": "SAP"}]}
        conn.execute("INSERT INTO aziende VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     [json.dumps(raw), company, ats, slug, "DE", "Software", 10000, ["SAP"]])
    showcase_rows = [
        {"company": "Walmart", "company_slug": "walmart30", "ats": "smartrecruiters",
         "domain": "walmart.com", "country": "US", "employees": 2300000,
         "size_range": "10001+", "size_range_source": "wikidata", "active_jobs": 588,
         "technologies": ["Python", "AWS", "SAP", "Azure", "Kubernetes"]},
        {"company": "Dyflexis", "company_slug": "dyflexis", "ats": "recruitee",
         "domain": "dyflexis.com", "country": "NL", "employees": 2021100,
         "size_range": "10001+", "size_range_source": "sito", "active_jobs": 14,
         "technologies": ["Dyflexis"]},
        {"company": "Avante", "company_slug": "avante", "ats": "greenhouse",
         "domain": "avante.ai", "country": "US", "employees": 385000,
         "size_range": "10001+", "size_range_source": "sito", "active_jobs": 13,
         "technologies": []},
        {"company": "Sodexo", "company_slug": "sodexo", "ats": "smartrecruiters",
         "domain": "au.sodexo.com", "country": "AU", "employees": 420000,
         "size_range": "10001+", "size_range_source": "wikidata", "active_jobs": 157,
         "technologies": ["ERP", "Power BI", "CMMS"]},
    ]
    for raw in showcase_rows:
        raw.update({
            "source_type": "direct", "logo": f"/loghi/{raw['ats']}.png",
            "headquarters": {"country": raw["country"], "source": "company_site"},
            "company_name_source": "company_site",
        })
        conn.execute("INSERT INTO aziende VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     [json.dumps(raw), raw["company"], raw["ats"], raw["company_slug"],
                      raw["country"], "Software", raw["employees"], raw["technologies"]])
    gate_rows = [
        ("LIDL", "lidl.cz", "US", "DE", "/loghi/successfactors.png"),
        ("Prosidianconsulting", "prosidian.com", "US", "US", "/loghi/successfactors.png"),
        ("Jobsforhumanity", "jobsforhumanity.com", "US", "US", "/loghi/successfactors.png"),
        ("werken voor zeeland", "werkenvoornederland.nl", "NL", "NL",
         "/loghi/successfactors.png"),
        ("Jobs for Humanity", "jobsforhumanity.org", "US", "US",
         "/loghi/successfactors.png"),
        ("Cityofnewyork", "nyc.gov", "US", "US", "/loghi/successfactors.png"),
        ("No Logo", "nologo.com", "US", "US", None),
        ("Invalid HQ", "invalidhq.com", "US", "ZZ", "/loghi/successfactors.png"),
        ("Missing Asset", "missingasset.com", "US", "US", "/loghi/missing.png"),
        ("Dead Logo", "deadlogo.com", "US", "US", "https://cdn.brandfetch.io/dead.png"),
    ]
    for company, domain, country, headquarters_country, logo in gate_rows:
        slug = company.lower().replace(" ", "-")
        raw = {
            "company": company, "company_slug": slug, "ats": "successfactors",
            "domain": domain, "country": country, "source_type": "direct",
            "headquarters": {"country": headquarters_country, "source": "company_site"},
            "company_name_source": "ats", "employees": 100000,
            "size_range": "10001+", "size_range_source": "wikidata",
            "active_jobs": 9000, "jobs_posted_30d": 100,
            "technologies": ["Python", "AWS", "SAP", "Azure", "Kubernetes"],
        }
        if logo:
            raw["logo"] = logo
        conn.execute("INSERT INTO aziende VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     [json.dumps(raw), company, "successfactors", slug, country,
                      "Software", raw["employees"], raw["technologies"]])
    bad_job = {"id": "bad-job", "title": "Bad Portal Job", "company": "Portal",
               "company_slug": "portal", "company_domain": "jobtarget.com", "ats": "jsonld",
               "source_type": "direct", "technologies": ["SAP"], "posted_at": now.isoformat()}
    conn.execute("INSERT INTO offerte VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 [json.dumps(bad_job), "bad-job", "Bad Portal Job", "Portal", "jsonld",
                  "portal", "DE", "Berlin", "Data & Analytics", "mid", "en", "onsite", ["SAP"],
                  now.replace(tzinfo=None)])
    os_docs.append(bad_job)
    for platform in sorted(PIATTAFORME_ESCLUSE_PUBBLICO):
        os_docs.append({
            "id": f"excluded-{platform}", "title": "Excluded Source Engineer",
            "company": f"Excluded {platform}", "company_slug": f"excluded-{platform}",
            "company_domain": f"{platform}.example", "country": "DE", "ats": platform,
            "source_type": "direct", "technologies": ["Python", "Snowflake"],
            "posted_at": now.isoformat(),
        })
    os_docs.append({
        "id": "staffing-postfilter", "title": "Staffing Python Engineer",
        "company": "ManpowerGroup", "company_slug": "manpowergroup",
        "company_domain": "manpowergroup-careers.example", "country": "DE", "ats": "greenhouse",
        "source_type": "direct", "technologies": ["Python", "Snowflake"],
        "posted_at": now.isoformat(),
    })
    conn.close()
    (tmp_path / "manifest-ultimo.json").write_text(json.dumps({"date": "2026-11-30"}))
    monkeypatch.setenv("EXPORT_DIR", str(tmp_path))
    monkeypatch.delenv("DEMO_WAVE3_FILTERS_ENABLED", raising=False)
    monkeypatch.setenv("NIVULT_TRUSTED_PROXY_IPS", "testclient")
    dati.apri(str(path))

    os_calls = []
    os_client = httpx.Client(
        base_url="http://fake-opensearch",
        transport=httpx.MockTransport(_fake_opensearch_handler(os_docs, os_calls)))
    opensearch.configura_client(os_client)
    demo.clear_cache()
    v1._demo_rate_limiter.clear()
    app = FastAPI()
    app.include_router(v1.router)
    client = TestClient(app)
    client.os_calls = os_calls
    try:
        yield client
    finally:
        opensearch.configura_client(None)
        os_client.close()
        client.close()
        demo.clear_cache()
        v1._demo_rate_limiter.clear()
        dati.apri(str(path))


def test_zero_click_companies_are_real_sanitized_and_capped(live_demo):
    response = live_demo.get("/v1/demo/companies")
    assert response.status_code == 200
    payload = response.json()
    assert payload["count_page"] == len(payload["data"]) == 5
    assert payload["has_more"] is True
    assert [row["company"] for row in payload["data"]] == [
        "Walmart", "Acme 09", "Acme 07", "Acme 06", "Acme 04"]
    assert payload["data"][0]["domain"] == "walmart.com"
    assert payload["data"][0]["employee_range"] == "10001+"
    assert payload["data"][0]["active_postings_count"] == 588
    assert payload["data"][0]["technologies"] == [
        "Python", "AWS", "SAP", "Azure", "Kubernetes"]
    assert payload["data"][0]["logo_url"] == "/loghi/smartrecruiters.png"
    assert payload["data"][0]["snapshot_date"] == "2026-11-30"
    assert payload["meta"]["wave3_filters_enabled"] is False
    assert payload["meta"]["source"] == "daily_snapshot"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-RateLimit-Limit"] == "20"
    assert response.headers["X-RateLimit-Remaining"] == "19"
    forbidden = {"id", "company_slug", "description", "recruiter", "contact_email",
                 "url", "next_cursor", "reveal_token", "reveal_group", "total",
                 "headquarters_country", "company_name_source", "legal_name", "raw_logo"}
    assert _all_keys(payload).isdisjoint(forbidden)
    assert "private@example.com" not in response.text
    assert live_demo.get("/v1/demo/companies?limit=1").json()["count_page"] == 1


def test_zero_click_jobs_are_live_sanitized_and_deterministic(live_demo):
    first = live_demo.get("/v1/demo/jobs")
    assert first.status_code == 200
    payload = first.json()
    assert payload["count_page"] == 5 and payload["has_more"] is True
    assert "total" not in payload
    assert [row["title"] for row in payload["data"]] == [
        "Data Engineer 1", "Data Engineer 2", "Data Engineer 3",
        "Data Engineer 4", "Data Engineer 5"]
    assert payload["data"][0]["last_seen_at"]
    assert payload["data"][0]["company_logo_url"] == "https://api.nivult.com/logo/acme-1"
    assert "work_mode" not in payload["data"][0]
    assert _all_keys(payload).isdisjoint({
        "id", "company_slug", "description", "recruiter", "contact_email",
        "url", "job_sources", "next_cursor", "reveal_token"})
    demo.clear_cache()
    assert live_demo.get("/v1/demo/jobs").json() == payload


@pytest.mark.parametrize(("dataset", "query", "expected"), [
    ("companies", "acme1.example", "Acme 01"),
    ("companies", "SAP", "Walmart"),
    ("jobs", "Data Engineer 1", "Acme 01"),
    ("jobs", "Acme 02", "Acme 02"),
    ("jobs", "acme2.example", "Acme 02"),
    ("jobs", "SAP", "Acme 01"),
    ("postings", "SAP", "Acme 01"),
])
def test_live_search_matches_company_domain_title_and_technology(live_demo, dataset, query, expected):
    response = live_demo.get(f"/v1/demo/{dataset}", params={"q": query})
    assert response.status_code == 200
    payload = response.json()
    assert payload["count_page"] > 0
    assert payload["data"][0]["company"] == expected
    assert payload["meta"]["filters"]["q"] == query


def test_search_combines_text_country_ats_and_technology_chips(live_demo):
    params = {"q": "SAP", "country": "DE", "ats": "greenhouse", "technology": "python"}
    companies = live_demo.get("/v1/demo/companies", params=params).json()
    jobs = live_demo.get("/v1/demo/jobs", params=params).json()
    assert [row["company"] for row in companies["data"]] == ["Acme 04"]
    assert [row["title"] for row in jobs["data"]] == ["Data Engineer 4"]


def test_default_demo_excludes_portals_staffing_missing_domains_and_outliers(live_demo):
    companies = live_demo.get("/v1/demo/companies").json()
    jobs = live_demo.get("/v1/demo/jobs").json()
    serialized = json.dumps({"companies": companies, "jobs": jobs})
    for forbidden in ("Portal", "Government", "Collapsed", "No Domain", "MANPOWER",
                      "Allied Universal", "Aggregated", "Job Listings at", "Q689791",
                      "jobtarget.com", "gov.sg", "jsonld", "mycareersfuture"):
        assert forbidden not in serialized
    assert all(row["ats"] in dati.DEMO_DIRECT_ATS for row in companies["data"])
    assert all(row.get("domain") for row in companies["data"])
    assert all(row["active_postings_count"] > 0 for row in companies["data"])


def test_default_companies_have_b2b_tech_root_domains_logos_and_size_mix(live_demo):
    rows = live_demo.get("/v1/demo/companies").json()["data"]
    assert len(rows) == 5
    assert all(row["source_type"] == "direct" for row in rows)
    assert all(row["logo_url"] for row in rows)
    assert all(demo._is_root_domain(row["domain"]) for row in rows)
    assert all(len(demo._company_b2b_technologies({
        "company": row["company"], "technologies": row["technologies"],
    })) >= 2 for row in rows)
    ranges = [row.get("employee_range") for row in rows]
    assert len(set(ranges)) >= 3
    assert ranges.count("10001+") <= 2
    assert not {"Dyflexis", "Avante", "Sodexo"} & {row["company"] for row in rows}


def test_zero_click_quality_gate_excludes_incoherent_or_unpolished_companies(live_demo):
    rows = live_demo.get("/v1/demo/companies?limit=5").json()["data"]
    names = {row["company"] for row in rows}
    assert not names & {
        "LIDL", "Prosidianconsulting", "Jobsforhumanity", "werken voor zeeland",
        "Jobs for Humanity", "Cityofnewyork", "No Logo", "Invalid HQ",
        "Missing Asset", "Dead Logo",
    }


def test_explicit_country_filter_keeps_original_country_and_quality_pool(live_demo):
    response = live_demo.get("/v1/demo/companies", params={"q": "lidl", "country": "US"})
    assert response.status_code == 200
    rows = response.json()["data"]
    assert [(row["company"], row["domain"], row["country"]) for row in rows] == [
        ("LIDL", "lidl.cz", "US")]


@pytest.mark.parametrize(("domain", "headquarters_country", "expected"), [
    ("acme.cz", "US", None), ("acme.de", "DE", "DE"),
    ("acme.uk", "GB", "GB"), ("acme.uk", "UK", None),
    ("acme.com", "IE", "IE"), ("acme.io", "DE", "DE"),
    ("acme.ai", "US", "US"), ("acme.co", "US", "US"),
    ("nyc.gov", "US", None), ("service.gouv.fr", "FR", None),
    ("acme.com", "ZZ", None),
])
def test_zero_click_country_requires_valid_hq_and_coherent_cctld(
        domain, headquarters_country, expected):
    row = {
        "company": "Acme", "domain": domain,
        "headquarters_country": headquarters_country,
        "company_name_source": "company_site", "raw_logo": "/loghi/lever.png",
    }
    assert demo._default_company_country(row) == expected


@pytest.mark.parametrize(("company", "source", "valid"), [
    ("Accenture", "ats", True), ("LIDL", "ats", True), ("3M", "company_site", True),
    ("werken voor zeeland", "company_site", False),
    ("Prosidianconsulting", "ats", False), ("Jobsforhumanity", "ats", False),
    ("Cityofnewyork", "ats", False), ("AbbVie", "ats", True),
    ("Jobs for Humanity", "ats", False), ("Acme", "unresolved", False),
])
def test_zero_click_company_name_and_portal_quality(company, source, valid):
    assert demo._default_company_name_ok({
        "company": company, "company_name_source": source,
    }) is valid


def test_demo_domain_blocklist_excludes_metrobyt_mobile():
    assert "metrobyt-mobile.com" in dati.DEMO_DOMAIN_BLOCKLIST


def test_zero_click_requires_real_raw_logo():
    row = {
        "company": "Acme", "domain": "acme.com", "headquarters_country": "US",
        "company_name_source": "ats", "raw_logo": None,
        "technologies": ["Python", "AWS"],
    }
    assert demo._default_company_country(row) is None
    row["raw_logo"] = "https://cdn.example/acme.png"
    assert demo._default_company_country(row) == "US"
    selected = demo._default_company_order([row])
    assert len(selected) == 1
    assert demo.company_dto(selected[0], None)["logo_url"] == row["raw_logo"]


@pytest.mark.parametrize("logo", [
    "/loghi/missing.png", "https://cdn.brandfetch.io/acme.png",
    "https://logo.clearbit.com/acme.com", "https://logo.dev/acme.com",
])
def test_zero_click_rejects_missing_or_known_invalid_logo_assets(logo):
    assert demo._default_company_logo({"raw_logo": logo}) is None


def test_zero_click_uses_hq_without_refilling_from_rejected_rows(live_demo, monkeypatch):
    original = dati.demo_snapshot

    def sparse_snapshot():
        companies, jobs, snapshot_date, loaded_key = original()
        for row in companies:
            if row["company"] == "Walmart":
                row["headquarters_country"] = "IE"
            elif row["company"] != "Acme 09":
                row["headquarters_country"] = None
        return companies, jobs, snapshot_date, loaded_key

    monkeypatch.setattr(dati, "demo_snapshot", sparse_snapshot)
    demo.clear_cache()
    rows = live_demo.get("/v1/demo/companies?limit=5").json()["data"]
    assert [row["company"] for row in rows] == ["Walmart", "Acme 09"]
    assert rows[0]["country"] == "IE"
    filtered = live_demo.get("/v1/demo/companies", params={
        "q": "Walmart", "country": "US",
    }).json()["data"]
    assert filtered[0]["country"] == "US"


def test_zero_click_returns_empty_instead_of_fallback_when_gate_is_empty(
        live_demo, monkeypatch):
    original = dati.demo_snapshot

    def no_strict_rows():
        companies, jobs, snapshot_date, loaded_key = original()
        for row in companies:
            row["headquarters_country"] = None
        return companies, jobs, snapshot_date, loaded_key

    monkeypatch.setattr(dati, "demo_snapshot", no_strict_rows)
    demo.clear_cache()
    payload = live_demo.get("/v1/demo/companies?limit=5").json()
    assert payload["data"] == []
    assert payload["count_page"] == 0
    assert payload["has_more"] is False


@pytest.mark.parametrize(("row", "expected"), [
    ({"company": "Dyflexis", "employees": 2021100, "size_range": "10001+",
      "size_range_source": "sito"}, None),
    ({"company": "Avante", "employees": 385000, "size_range": "10001+",
      "size_range_source": "sito"}, None),
    ({"company": "Walmart", "employees": 2300000, "size_range": "10001+",
      "size_range_source": "wikidata"}, "10001+"),
    ({"company": "Small", "employees": 250, "size_range": "201-500",
      "size_range_source": "sito"}, "201-500"),
    ({"company": "Mismatch", "employees": 25, "size_range": "201-500",
      "size_range_source": "wikidata"}, None),
    ({"company": "Missing", "size_range": "10001+",
      "size_range_source": "wikidata"}, None),
])
def test_employee_range_requires_coherent_count_and_trusted_large_enrichment(row, expected):
    assert demo.company_dto(row, None).get("employee_range") == expected


def test_snapshot_omits_dirty_employee_ranges_and_company_name_technology(live_demo):
    dyflexis = live_demo.get("/v1/demo/companies", params={"q": "dyflexis"}).json()["data"][0]
    avante = live_demo.get("/v1/demo/companies", params={"q": "avante"}).json()["data"][0]
    assert "employee_range" not in dyflexis
    assert "employee_range" not in avante
    assert dyflexis["technologies"] == []


def test_technology_tags_are_canonical_deduplicated_and_b2b_first():
    row = demo.company_dto({"company": "Acme", "technologies": [
        "MS Office", "MS-Office", "Microsoft Office", "Excel", "SAP", "Snowflake", "Python",
    ]}, None)
    assert row["technologies"] == ["SAP", "Snowflake", "Python", "Microsoft Office", "Excel"]
    assert demo._technologies(["Excel", "SAP S/4HANA"]) == ["SAP", "Excel"]
    assert demo._technologies(["Reggio Emilia", "CRM", "ERP", "Python"]) == ["Python"]
    self_tag = demo.company_dto({
        "company": "Dyflexis", "technologies": ["Dyflexis", "dyflexis", "SAP"],
    }, None)
    assert self_tag["technologies"] == ["SAP"]


def test_job_search_never_scans_descriptions(live_demo):
    response = live_demo.get("/v1/demo/jobs", params={"q": "private full description"})
    assert response.status_code == 200
    assert response.json()["data"] == []


def test_opensearch_demo_query_is_bounded_direct_and_source_limited(monkeypatch):
    captured = {}

    @contextmanager
    def client():
        yield object()

    def call(_client, _path, body, timeout=None):
        captured.update(body)
        captured["http_timeout"] = timeout
        return {"hits": {"hits": []}}

    monkeypatch.setattr(opensearch, "_http_client", client)
    monkeypatch.setattr(opensearch, "_chiamata", call)
    rows, has_more = opensearch.demo_jobs({"q": "python", "technologies": ["sap"]}, 5)
    assert rows == [] and has_more is False
    assert captured["size"] == 6 and captured["track_total_hits"] is False
    assert captured["timeout"] == opensearch.DEMO_SEARCH_TIMEOUT
    assert captured["http_timeout"] == opensearch.DEMO_TIMEOUT
    assert "description" not in captured["_source"]
    query = captured["query"]["bool"]
    assert {"terms": {"ats": sorted(dati.DEMO_DIRECT_ATS)}} in query["filter"]
    assert {"term": {"source_type": "direct"}} in query["filter"]
    assert {"exists": {"field": "company"}} in query["filter"]
    assert {"exists": {"field": "company_domain"}} in query["filter"]
    assert {"terms": {"ats": sorted(PIATTAFORME_ESCLUSE_PUBBLICO)}} in query["must_not"]
    assert {"match_phrase": {"company": "manpower"}} in query["must_not"]
    assert {"match_phrase": {"company": "kelly services"}} in query["must_not"]
    assert query["must"][0]["multi_match"]["fields"] == [
        "title^2", "company", "company_domain", "technologies"]
    assert len(query["must_not"]) == 2 + len(dati.DEMO_STAFFING_MARKERS)


def test_opensearch_post_filter_removes_staffing_and_generic_company_labels(monkeypatch):
    @contextmanager
    def client():
        yield object()

    def call(_client, _path, _body, timeout=None):
        return {"hits": {"hits": [
            {"_source": {"id": "1", "company": "ManpowerGroup", "company_domain": "manpower.com"}},
            {"_source": {"id": "2", "company": "Job Listings at Prime Group Holdings",
                         "company_domain": "goprimegroup.com"}},
            {"_source": {"id": "3", "company": "Q689791", "company_domain": "issworld.com"}},
            {"_source": {"id": "4", "company": "CleanCo", "company_domain": "cleanco.example"}},
        ]}}

    monkeypatch.setattr(opensearch, "_http_client", client)
    monkeypatch.setattr(opensearch, "_chiamata", call)
    rows, _ = opensearch.demo_jobs({}, 5)
    assert [row["company"] for row in rows] == ["CleanCo"]


@pytest.mark.parametrize(("company", "valid"), [
    ("3M", True), ("7-Eleven", True), ("Q Branch", True), ("Q689791", False),
    ("123456", False), ("Job Listings at Prime Group Holdings", False),
    ("Careers with Acme", False),
])
def test_demo_company_name_quality(company, valid):
    assert dati.demo_company_name_ok(company) is valid


def test_company_snapshot_deduplicates_domains():
    rows = [
        {"company": "Acme", "domain": "acme.example", "technologies": []},
        {"company": "Acme Inc.", "domain": "acme.example", "technologies": []},
        {"company": "Beta", "domain": "beta.example", "technologies": []},
    ]
    selected, has_more = demo._snapshot_select(rows, {"limit": 5}, "companies")
    assert [row["company"] for row in selected] == ["Acme", "Beta"]
    assert has_more is False


def test_wave3_demo_uses_direct_quality_and_search_fields():
    where, params = vivo._dove({"_demo_wave3": True, "q": "danone"})
    assert "j.platform_id = ANY(%(demo_direct_ats)s)" in where
    assert "demo_direct_ats" in params and "demo_blocked_domains" in params
    assert "demo_staffing" in params
    assert "j.title" in where and "co.site_domain" in where and "tecnologie_v1" in where
    assert "plainto_tsquery" not in where
    assert "description" not in where
    assert params["q_testo"] == "%danone%"


@pytest.mark.parametrize("query", [
    "limit=0", "limit=6", "limit=5.0", "limit=many", "page=1", "offset=5",
    "cursor=abc", "sort=random", "unknown=value", "technology=sap,python,snowflake",
    "country=US,DE", "country=USA", "ats=greenhouse,lever", "q=one&q=two",
    "ats=jsonld", "ats=mycareersfuture", "ats=bundesagentur",
])
def test_demo_rejects_scraping_and_invalid_parameters(live_demo, query):
    response = live_demo.get(f"/v1/demo/companies?{query}")
    assert response.status_code == 400
    assert isinstance(response.json()["detail"], str)


def test_filters_allow_two_technologies_one_country_and_one_ats(live_demo):
    response = live_demo.get(
        "/v1/demo/companies?technology=SAP,Python&country=DE&ats=greenhouse")
    assert response.status_code == 200
    payload = response.json()
    assert payload["count_page"] == 2 and payload["has_more"] is False
    assert payload["meta"]["filters"] == {
        "technology": ["sap", "python"], "country": "DE", "ats": "greenhouse"}
    assert all(row["country"] == "DE" and row["ats"] == "greenhouse"
               for row in payload["data"])


def test_recency_maps_to_posted_after(live_demo):
    response = live_demo.get("/v1/demo/jobs?recency=7d&limit=5")
    assert response.status_code == 200
    payload = response.json()
    assert payload["has_more"] is True
    assert payload["meta"]["filters"]["recency"] == "7d"
    datetime.fromisoformat(payload["meta"]["filters"]["posted_after"])
    with pytest.raises(ValueError, match="recency"):
        demo.normalize_filters("jobs", {"recency": "90d"})


def test_demo_tecnologie_uses_vectorized_sql_without_lambda_and_caches(live_demo, monkeypatch):
    statements = []
    real_conn = dati._conn

    class Result:
        def fetchall(self):
            return []

    class Connection:
        def execute(self, sql, params=None):
            statements.append(sql)
            return Result()

    monkeypatch.setattr(dati, "_conn", lambda: Connection())
    assert dati.demo_tecnologie("SAP") == {"esempi": [], "altre": False}
    assert len(statements) == 1
    sql = statements[0].lower()
    assert "lambda" not in sql and "list_filter" not in sql
    assert "count(" not in sql and "from offerte" not in sql
    assert "limit 24" in sql
    assert not hasattr(dati, "demo_jobs") and not hasattr(dati, "demo_companies")
    monkeypatch.setattr(dati, "_conn", real_conn)

    first = live_demo.get("/v1/demo/technologies?q=SAP")
    assert first.status_code == 200
    calls = []

    def counted(q):
        calls.append(q)
        return {"esempi": [{"country": "DE", "industry": "Software", "technologies": [q]}],
                "altre": True}

    monkeypatch.setattr(dati, "demo_tecnologie", counted)
    second = live_demo.get("/v1/demo/technologies?q=sap")
    third = live_demo.get("/v1/demo/technologies?q=Python")
    assert second.status_code == third.status_code == 200
    assert calls == ["Python"]


def test_demo_jobs_technology_and_q_never_touch_duckdb_and_stay_under_300ms(
        live_demo, monkeypatch):
    monkeypatch.setenv("DEMO_WAVE3_FILTERS_ENABLED", "1")
    monkeypatch.setattr(vivo, "demo_technology_adoption", lambda technologies: [])

    def forbidden(*args, **kwargs):
        raise AssertionError("DuckDB must not be used by /v1/demo/jobs")

    monkeypatch.setattr(dati, "_conn", forbidden)
    for params in ({"technology": "Python"}, {"technology": "Snowflake"},
                   {"q": "Python"}, {"q": "Data Engineer", "technology": "SAP,Python"}):
        demo.clear_cache()
        before = len(live_demo.os_calls)
        started = time.perf_counter()
        response = live_demo.get("/v1/demo/jobs", params=params)
        elapsed = (time.perf_counter() - started) * 1000
        assert response.status_code == 200, response.text
        assert len(live_demo.os_calls) == before + 1
        assert elapsed < 300, f"{params} took {elapsed:.1f} ms"
        assert all(row["title"] != "Bad Portal Job" for row in response.json()["data"])


def test_demo_jobs_field_parity_cap_and_snapshot_date(live_demo, monkeypatch):
    monkeypatch.setenv("DEMO_WAVE3_FILTERS_ENABLED", "1")
    monkeypatch.setattr(vivo, "demo_technology_adoption", lambda technologies: [{
        "technology": "Python", "job_count": 12, "mention_count": 18,
        "first_verified_at": None, "last_verified_at": None}])
    response = live_demo.get("/v1/demo/jobs?technology=Python")
    assert response.status_code == 200
    payload = response.json()
    assert payload["count_page"] == len(payload["data"]) == 5
    assert payload["has_more"] is True
    assert payload["meta"]["source"] == "opensearch_direct"
    assert payload["meta"]["snapshot_date"] == "2026-11-30"
    assert payload["meta"]["technology_adoption"][0]["job_count"] == 12
    allowed = {
        "title", "company", "company_domain", "company_logo_url", "country", "city",
        "ats", "source_type", "technologies", "posted_at", "last_seen_at",
        "work_mode", "remote_scope",
    }
    for row in payload["data"]:
        assert set(row) <= allowed
        assert {"title", "company", "technologies"} <= set(row)
        assert row["technologies"] and len(row["technologies"]) <= 5


def test_demo_jobs_excluded_sources_and_staffing_never_leak(live_demo, monkeypatch):
    monkeypatch.setenv("DEMO_WAVE3_FILTERS_ENABLED", "1")
    monkeypatch.setattr(vivo, "demo_technology_adoption", lambda technologies: [])
    payload = live_demo.get("/v1/demo/jobs?technology=Python&limit=5").json()
    names = {row["company"] for row in payload["data"]}
    assert "ManpowerGroup" not in names
    assert not any(name.startswith("Excluded ") for name in names)
    assert not any(row["ats"] in PIATTAFORME_ESCLUSE_PUBBLICO for row in payload["data"])
    assert all(row["ats"] in dati.DEMO_DIRECT_ATS for row in payload["data"])


@pytest.mark.parametrize("failure", ["connect", "timeout", "timed_out_flag", "http_503"])
def test_demo_jobs_opensearch_unavailable_fails_fast_without_duckdb(
        live_demo, monkeypatch, failure):
    monkeypatch.setenv("DEMO_WAVE3_FILTERS_ENABLED", "1")
    monkeypatch.setattr(vivo, "demo_technology_adoption", lambda technologies: [])

    def forbidden(*args, **kwargs):
        raise AssertionError("DuckDB fallback is forbidden when OpenSearch fails")

    monkeypatch.setattr(dati, "_conn", forbidden)
    if failure == "timed_out_flag":
        def handler(_request):
            return httpx.Response(200, json={"timed_out": True, "hits": {"hits": []}})
    elif failure == "http_503":
        def handler(_request):
            return httpx.Response(503, json={"error": "unavailable"})
    elif failure == "connect":
        def handler(request):
            raise httpx.ConnectError("connection refused", request=request)
    else:
        def handler(request):
            raise httpx.ReadTimeout("slow OpenSearch", request=request)

    os_client = httpx.Client(
        base_url="http://fake-opensearch", transport=httpx.MockTransport(handler))
    opensearch.configura_client(os_client)
    try:
        started = time.perf_counter()
        response = live_demo.get("/v1/demo/jobs?technology=Python")
        elapsed = (time.perf_counter() - started) * 1000
    finally:
        opensearch.configura_client(None)
        os_client.close()
    assert response.status_code == 503
    assert response.json()["detail"] in (
        "demo temporarily unavailable", "demo query timed out; narrow the filters or retry")
    assert elapsed < 300
    assert opensearch.DEMO_TIMEOUT.read <= 1.0
    assert opensearch.DEMO_TIMEOUT.connect <= 0.5


def test_demo_jobs_adoption_timeout_does_not_fail_open_search_results(live_demo, monkeypatch):
    monkeypatch.setenv("DEMO_WAVE3_FILTERS_ENABLED", "1")

    def slow_adoption(_technologies):
        raise psycopg.errors.QueryCanceled("statement timeout")

    monkeypatch.setattr(vivo, "demo_technology_adoption", slow_adoption)
    started = time.perf_counter()
    response = live_demo.get("/v1/demo/jobs?technology=Python")
    elapsed = (time.perf_counter() - started) * 1000
    assert response.status_code == 200
    assert response.json()["count_page"] == 5
    assert response.json()["meta"]["technology_adoption"] == []
    assert elapsed < 300


def test_vivo_demo_technology_adoption_query_is_correlated_and_bounded(monkeypatch):
    statements = []
    timeouts = []

    class Result:
        def fetchall(self):
            return []

    class Connection:
        def execute(self, sql, params=None):
            statements.append((sql, params))
            return Result()

    @contextmanager
    def connection(statement_timeout_ms=None):
        timeouts.append(statement_timeout_ms)
        yield Connection()

    monkeypatch.setattr(vivo, "_conn", connection)
    assert vivo.demo_technology_adoption(["Python"]) == []
    assert timeouts == [800]
    sql, params = statements[0]
    assert "LEFT JOIN LATERAL" in sql
    assert "WHERE al.technology_id = c.technology_id" in sql
    assert "GROUP BY al.technology_id" not in sql
    assert params == {"names": ["python"]}


def test_wave3_uses_existing_cursor_for_has_more_without_count(monkeypatch):
    calls = []

    def query(filters, cursor, limit):
        calls.append((filters, cursor, limit))
        return [], "only-a-local-cursor"

    monkeypatch.setattr(vivo, "offerte", query)
    assert vivo.demo_jobs({}, 5)[1] is True
    assert len(calls) == 1


def test_cache_canonicalizes_filters_expires_and_stores_only_payload(monkeypatch, live_demo):
    clock = [100.0]
    monkeypatch.setattr(demo, "_cache", demo.DemoCache(clock=lambda: clock[0]))
    calls = []
    original = dati.demo_snapshot

    def counted():
        calls.append(1)
        return original()

    monkeypatch.setattr(dati, "demo_snapshot", counted)
    first = live_demo.get("/v1/demo/companies?technology=SAP,Python")
    second = live_demo.get("/v1/demo/companies?technology=python,sap")
    assert first.json() == second.json()
    assert len(calls) == 1
    assert live_demo.get("/v1/demo/companies?technology=python,sap&country=DE").status_code == 200
    assert len(calls) == 1
    clock[0] += 601
    assert live_demo.get("/v1/demo/companies?technology=SAP,Python").status_code == 200
    assert len(calls) == 1
    cached = demo._cache.get(demo._cache_key("companies", {
        "technologies": ["sap", "python"], "limit": 5}, False))
    assert cached is not None
    assert _all_keys(cached).isdisjoint({"raw", "company_slug", "description"})


def test_cached_requests_consume_sliding_minute_quota(monkeypatch, live_demo):
    clock = [1000.0]
    monkeypatch.setattr(v1, "_demo_rate_limiter", SlidingWindowRateLimiter(clock=lambda: clock[0]))
    calls = []
    original = dati.demo_snapshot

    def counted():
        calls.append(1)
        return original()

    monkeypatch.setattr(dati, "demo_snapshot", counted)
    headers = {"CF-Connecting-IP": "203.0.113.10"}
    for expected_remaining in range(19, -1, -1):
        response = live_demo.get("/v1/demo/companies", headers=headers)
        assert response.status_code == 200
        assert response.headers["X-RateLimit-Remaining"] == str(expected_remaining)
    assert len(calls) == 1
    blocked = live_demo.get("/v1/demo/companies", headers=headers)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "60"
    assert blocked.headers["X-RateLimit-Limit"] == "20"
    assert blocked.headers["X-RateLimit-Remaining"] == "0"
    assert len(calls) == 1
    assert live_demo.get("/v1/demo/companies", headers={
        "CF-Connecting-IP": "203.0.113.11"}).status_code == 200
    clock[0] += 60
    assert live_demo.get("/v1/demo/companies", headers=headers).status_code == 200


def test_hourly_sliding_window_is_independent_from_minute():
    clock = [0.0]
    limiter = SlidingWindowRateLimiter(clock=lambda: clock[0])
    for _batch in range(10):
        for _ in range(20):
            assert limiter.allow("ip", ((20, 60), (200, 3600)))[0]
        clock[0] += 61
    allowed, headers = limiter.allow("ip", ((20, 60), (200, 3600)))
    assert not allowed
    assert headers["X-RateLimit-Limit"] == "200"
    assert int(headers["Retry-After"]) > 60


def test_wave3_is_off_by_default_and_work_mode_uses_real_remote(monkeypatch, live_demo):
    def forbidden(*args):
        raise AssertionError("PostgreSQL must not be read while Wave 3 is off")

    monkeypatch.setattr(vivo, "demo_jobs", forbidden)
    assert live_demo.get("/v1/demo/jobs?remote=remote").status_code == 400
    monkeypatch.setenv("DEMO_WAVE3_FILTERS_ENABLED", "true")
    response = live_demo.get("/v1/demo/jobs?remote=remote")
    assert response.status_code == 200
    payload = response.json()
    assert payload["meta"]["wave3_filters_enabled"] is True
    assert payload["has_more"] is False
    assert all(row["work_mode"] == "remote" for row in payload["data"])


def test_wave3_remote_scope_uses_guarded_postgres_path(monkeypatch, live_demo):
    monkeypatch.setenv("DEMO_WAVE3_FILTERS_ENABLED", "1")
    captured = {}

    def query(filters, limit):
        captured.update(filters)
        return [{"title": "Remote Engineer", "company": "Acme", "technologies": [],
                 "remote_scope": "country"}], False, None

    monkeypatch.setattr(vivo, "demo_jobs", query)
    response = live_demo.get("/v1/demo/jobs?remote_scope=country")
    assert response.status_code == 200
    assert captured["remote_scope"] == "country"
    assert response.json()["meta"]["source"] == "postgres_wave3"
    assert response.json()["data"][0]["remote_scope"] == "country"


def test_wave3_adoption_contains_real_counts_without_invented_confidence(monkeypatch, live_demo):
    monkeypatch.setenv("DEMO_WAVE3_FILTERS_ENABLED", "true")
    monkeypatch.setattr(vivo, "demo_technology_adoption", lambda technologies: [{
        "technology": "SAP", "job_count": 12, "mention_count": 18,
        "first_verified_at": None, "last_verified_at": None}])
    response = live_demo.get("/v1/demo/jobs?technology=sap")
    assert response.status_code == 200
    adoption = response.json()["meta"]["technology_adoption"]
    assert adoption[0]["job_count"] == 12 and adoption[0]["mention_count"] == 18
    assert "adoption_confidence" not in response.text


def test_remote_scope_filter_is_parametrized():
    where, params = vivo._dove({"remote_scope": "country"})
    assert "j.remote_scope = ANY(%(remote_scope)s)" in where
    assert params["remote_scope"] == ["country"]


def test_remote_scope_and_text_search_use_guarded_query(monkeypatch):
    statements = []
    timeouts = []

    class Result:
        def fetchall(self):
            return []

        def fetchone(self):
            return None, None

    class Connection:
        def execute(self, sql, params=None):
            statements.append((sql, params))
            return Result()

    @contextmanager
    def connection(statement_timeout_ms=None):
        timeouts.append(statement_timeout_ms)
        yield Connection()

    monkeypatch.setattr(vivo, "_conn", connection)
    rows, cursor = vivo.offerte({"q": "engineer", "remote_scope": "country"}, None, 5)
    assert rows == [] and cursor is None
    assert timeouts == [3000, 3000]
    assert any(
        "j.remote_scope = ANY(%(remote_scope)s)" in sql for sql, _params in statements)


def test_pool_connection_applies_local_statement_timeout(monkeypatch):
    statements = []

    class Result:
        def fetchone(self):
            return {"statement_timeout": "8s"}

        def fetchall(self):
            return []

    class Connection:
        row_factory = None

        def execute(self, sql, params=None):
            statements.append((sql, params))
            return Result()

        @contextmanager
        def transaction(self):
            yield

    class Pool:
        @contextmanager
        def connection(self):
            yield Connection()

    monkeypatch.setattr(vivo, "_pool", Pool())
    with vivo._conn(3000):
        pass
    assert statements == [(
        "SELECT set_config('statement_timeout', %(timeout)s, true)", {"timeout": "3000ms"})]
    monkeypatch.setattr(vivo, "_proiezione_cache", None)
    monkeypatch.setattr(vivo, "_proiezione_controllo", 0.0)
    monkeypatch.setattr(vivo, "carica_proiezione", lambda conn: None)
    vivo._proiezione(3000)
    monkeypatch.setattr(vivo, "_bench", None)
    vivo._ricarica_bench(0.0, 3000)
    timeout_calls = [call for call in statements if "set_config" in call[0]]
    assert len(timeout_calls) == 3
    assert all(call[1] == {"timeout": "3000ms"} for call in timeout_calls)


def _request_with_ip(peer, forwarded=None):
    headers = [(b"cf-connecting-ip", forwarded.encode())] if forwarded else []
    return v1.Request({"type": "http", "method": "GET", "path": "/v1/demo/jobs",
                       "headers": headers, "client": (peer, 12345)})


def test_cf_connecting_ip_is_accepted_only_from_trusted_proxy(monkeypatch):
    monkeypatch.setenv("NIVULT_TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    trusted = _request_with_ip("127.0.0.1", "203.0.113.10")
    untrusted = _request_with_ip("198.51.100.20", "203.0.113.10")
    invalid = _request_with_ip("127.0.0.1", "not-an-ip")
    assert v1._ip(trusted) == "203.0.113.10"
    assert v1._ip(untrusted) == "198.51.100.20"
    assert v1._ip(invalid) == "127.0.0.1"


def test_custom_trusted_proxy_supports_test_client(monkeypatch):
    monkeypatch.setenv("NIVULT_TRUSTED_PROXY_IPS", "testclient")
    request = _request_with_ip("testclient", "203.0.113.11")
    assert v1._ip(request) == "203.0.113.11"


def _warmup_request(peer="127.0.0.1", **headers):
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return v1.Request({"type": "http", "method": "GET", "path": "/v1/demo/jobs",
                       "headers": raw, "client": (peer, 12345)})


def test_local_warmup_bypasses_demo_rate_limit_without_consuming_quota(monkeypatch):
    monkeypatch.setenv("NIVULT_TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    limiter = SlidingWindowRateLimiter()
    monkeypatch.setattr(v1, "_demo_rate_limiter", limiter)
    for _ in range(20):
        assert limiter.allow("127.0.0.1", v1._DEMO_WINDOWS)[0]
    with pytest.raises(v1.HTTPException) as exc:
        v1._demo_gate(_warmup_request())
    assert exc.value.status_code == 429
    for _ in range(25):
        v1._demo_gate(_warmup_request(**{"X-Nivult-Warmup": "1"}))
    assert limiter.allow("127.0.0.1", ((1, 60),))[0] is False


@pytest.mark.parametrize(("peer", "headers"), [
    ("198.51.100.20", {"X-Nivult-Warmup": "1"}),
    ("127.0.0.1", {"X-Nivult-Warmup": "1", "CF-Connecting-IP": "203.0.113.10"}),
    ("127.0.0.1", {"X-Nivult-Warmup": "1", "CF-Ray": "9f00-FRA"}),
    ("127.0.0.1", {}),
])
def test_warmup_header_cannot_bypass_gate_from_proxy_or_outside(monkeypatch, peer, headers):
    monkeypatch.setenv("NIVULT_TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    limiter = SlidingWindowRateLimiter()
    monkeypatch.setattr(v1, "_demo_rate_limiter", limiter)
    for _ in range(20):
        assert limiter.allow(v1._ip(_warmup_request(peer, **headers)), v1._DEMO_WINDOWS)[0]
    with pytest.raises(v1.HTTPException) as exc:
        v1._demo_gate(_warmup_request(peer, **headers))
    assert exc.value.status_code == 429


def test_copertura_cached_until_published_file_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("NIVULT_COMPANY_SOURCE", "legacy")
    monkeypatch.delenv("NIVULT_COMPANY_SOURCE_FILE", raising=False)
    db_file = tmp_path / "api-clienti.duckdb"

    def _scrivi_db(descrizione: str):
        con = duckdb.connect(str(db_file))
        con.execute("CREATE OR REPLACE TABLE copertura (chiave VARCHAR, valore DOUBLE)")
        con.execute("INSERT INTO copertura VALUES ('description', 90.0), ('az:domain', 70.0)")
        con.execute("CREATE OR REPLACE TABLE meta (chiave VARCHAR, valore VARCHAR)")
        con.execute("INSERT INTO meta VALUES ('descrizione_test', ?)", [descrizione])
        con.close()

    _scrivi_db("primo")
    previous = dati._percorso
    dati.apri(str(db_file))
    chiamate = []
    originale = dati._copertura

    def _contata(*args, **kwargs):
        chiamate.append(1)
        return originale(*args, **kwargs)

    monkeypatch.setattr(dati, "_copertura", _contata)
    try:
        primo = dati.copertura()
        assert primo == {"description": 90.0, "companies": {"domain": 70.0}}
        primo["companies"]["domain"] = 0.0
        assert dati.copertura()["companies"]["domain"] == 70.0
        assert len(chiamate) == 1
        (tmp_path / "nuovo.duckdb").unlink(missing_ok=True)
        con = duckdb.connect(str(tmp_path / "nuovo.duckdb"))
        con.execute("CREATE TABLE copertura (chiave VARCHAR, valore DOUBLE)")
        con.execute("INSERT INTO copertura VALUES ('description', 96.8)")
        con.execute("CREATE TABLE meta (chiave VARCHAR, valore VARCHAR)")
        con.close()
        os.replace(tmp_path / "nuovo.duckdb", db_file)
        assert dati.copertura() == {"description": 96.8}
        assert len(chiamate) == 2
    finally:
        if dati._con is not None:
            dati._con.close()
            dati._con = None
        dati.apri(previous)


def test_zero_counts_are_not_dropped_from_company_dto():
    row = demo.company_dto({"company": "Zero", "active_jobs": 0,
                            "jobs_posted_30d": 0, "technologies": []}, None)
    assert row["active_postings_count"] == 0
    assert row["posted_30d_count"] == 0


@pytest.mark.parametrize(("value", "expected"), [
    ("/loghi/lever.png", "/loghi/lever.png"),
    ("https://cdn.example/company.svg", "https://cdn.example/company.svg"),
    ("http://cdn.example/company.svg", None),
    ("javascript:alert(1)", None),
    ("https://user:secret@example.com/logo.png", None),
    ('https://attacker.example/x"onerror="alert(document.domain)', None),
    ("https://attacker.example/x'onerror='alert(1)", None),
    ("/../secret.png", None),
    ("/loghi/../../secret.png", None),
])
def test_company_logo_url_allowlist(value, expected):
    row = demo.company_dto({"company": "Logo", "logo": value, "technologies": []}, None)
    assert row.get("logo_url") == expected


def test_company_logos_use_nivult_cached_endpoints_for_csp():
    by_slug = demo.company_dto({"company": "Acme", "company_slug": "acme",
                                "logo": "https://cdn.example/acme.png", "technologies": []}, None)
    by_domain = demo.company_dto({"company": "Acme", "domain": "acme.com",
                                  "technologies": []}, None)
    assert by_slug["logo_url"] == "https://api.nivult.com/logo/acme"
    assert by_domain["logo_url"] == "https://api.nivult.com/favicon/acme.com"
