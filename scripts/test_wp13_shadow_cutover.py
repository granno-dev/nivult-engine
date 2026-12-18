import gzip
import json
import os
from pathlib import Path

import duckdb

from nivult.api_clienti import dati
from nivult.api_clienti.aggiorna import costruisci
from nivult.ats.shadow_export import build_shadow_projection

GOLDEN = "aaaaaaaa-aaaa-5aaa-8aaa-aaaaaaaaaaaa"
MERGED = "bbbbbbbb-bbbb-5bbb-8bbb-bbbbbbbbbbbb"
QUARANTINED = "cccccccc-cccc-5ccc-8ccc-cccccccccccc"
HOLDING_GOLDEN = "dddddddd-dddd-5ddd-8ddd-dddddddddddd"


def _write_jsonl(path: Path, rows):
    with gzip.open(path, "wt", encoding="utf-8") as output:
        for row in rows:
            output.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def _legacy_rows():
    rows = []
    for ats, slug, name, jobs in (
        ("workday", "acme-a", "Acme A", 2),
        ("greenhouse", "acme-b", "Acme B", 1),
        ("workday", "acme-old", "Acme old", 1),
        ("workday", "quarantine-a", "Quarantine A", 1),
        ("workday", "quarantine-b", "Quarantine B", 1),
        ("workday", "legacy-only", "Legacy only", 1),
    ):
        rows.append({
            "ats": ats, "company_slug": slug, "company": name, "country": "IT",
            "industry": "software", "employees": 100, "active_jobs": jobs,
            "open_jobs_count": jobs,
            "technologies": [], "size_range": "51-200", "legal_name": name,
            "domain": slug + ".com", "website": slug + ".com", "logo": name + ".png",
        })
    return rows


def _job(index, tenant):
    return {
        "id": f"job-{index}", "ats": tenant["ats"], "company_slug": tenant["company_slug"],
        "company": tenant["company"], "country": "IT", "title": "Engineer",
        "url": f"https://example.com/{index}", "posted_at": "2026-11-20T00:00:00+00:00",
        "description": "A real description", "technologies": [], "active_jobs": 1,
    }


class _DuckConn:
    def __init__(self, con, present=True):
        self.con = con
        self.present = present

    def execute(self, sql, params=None):
        if "to_regclass(" in sql:
            value = "'companies_golden','company_entity_members'" if self.present else "NULL,NULL"
            return self.con.execute("SELECT " + value)
        if "SELECT count(*) FROM companies_golden" in sql:
            return self.con.execute("SELECT 3")
        return self.con.execute(sql, params) if params is not None else self.con.execute(sql)


def _projection(legacy_path, holding=False):
    with duckdb.connect() as con:
        con.execute("CREATE TABLE ats_companies(id VARCHAR,platform_id VARCHAR,slug VARCHAR,company_name VARCHAR)")
        con.execute("CREATE TABLE company_entity_members(ats_company_id VARCHAR,golden_id VARCHAR,link_status VARCHAR)")
        con.execute("""
            CREATE TABLE companies_golden(
              golden_id VARCHAR,status VARCHAR,merged_into VARCHAR,primary_domain VARCHAR,
              trade_name VARCHAR,legal_name VARCHAR,hq_country VARCHAR,industry VARCHAR,
              headcount BIGINT,size_range VARCHAR,founded_date DATE,description VARCHAR,
              linkedin_url VARCHAR,lei VARCHAR,logo_url VARCHAR,content_hash VARCHAR,
              lineage VARCHAR)
        """)
        legacy = _legacy_rows()
        by_slug = {row["company_slug"]: row for row in legacy}
        for slug, row in by_slug.items():
            con.execute(
                "INSERT INTO ats_companies VALUES (?,?,?,?)",
                [slug, row["ats"], slug, row["company"]],
            )
        con.execute("INSERT INTO companies_golden VALUES (?, 'active', NULL, 'acme.com','Acme Golden','Acme Legal','IT','software',4,'1-10',NULL,'Description','https://www.linkedin.com/company/acme','LEI','logo.png','hash',NULL)", [GOLDEN])
        con.execute("INSERT INTO companies_golden VALUES (?, 'merged', ?, NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'merged-hash',NULL)", [MERGED, GOLDEN])
        con.execute("INSERT INTO companies_golden VALUES (?, 'quarantined', NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'quarantined-hash',NULL)", [QUARANTINED])
        for slug, golden, original, link in (
            ("acme-a", GOLDEN, GOLDEN, "active"),
            ("acme-b", GOLDEN, GOLDEN, "active"),
            ("acme-old", MERGED, MERGED, "active"),
            ("quarantine-a", QUARANTINED, QUARANTINED, "quarantined"),
            ("quarantine-b", QUARANTINED, QUARANTINED, "quarantined"),
        ):
            con.execute("INSERT INTO company_entity_members VALUES (?,?,?)", [slug, golden, link])
        con.execute("CREATE TABLE ats_jobs(id VARCHAR,platform_id VARCHAR,slug VARCHAR,duplicate_key VARCHAR,expired_at VARCHAR)")
        con.executemany("INSERT INTO ats_jobs VALUES (?,?,?,?,NULL)", [
            ("a-1", "workday", "acme-a", None),
            ("a-2", "workday", "acme-a", None),
            ("a-shared", "workday", "acme-a", "shared-job"),
            ("b-shared", "greenhouse", "acme-b", "shared-job"),
            ("m-1", "workday", "acme-old", None),
        ])
        if holding:
            con.execute(
                "INSERT INTO companies_golden VALUES (?, 'active', NULL, 'carlsberggroup.com', "
                "'Carlsberg Breweries A/S', 'Carlsberg Legal', 'DK', 'beer', 1000, "
                "'1001-5000', NULL, NULL, NULL, NULL, NULL, 'other-hash', NULL)",
                [HOLDING_GOLDEN],
            )
            con.execute(
                "INSERT INTO ats_companies VALUES ('carlsberg-breweries', 'workday', "
                "'carlsberg-breweries', 'Carlsberg Breweries A/S')"
            )
            con.execute(
                "INSERT INTO company_entity_members VALUES ('carlsberg-breweries', ?, 'active')",
                [HOLDING_GOLDEN],
            )
            con.execute(
                "INSERT INTO ats_jobs VALUES ('brew-shared', 'workday', "
                "'carlsberg-breweries', 'shared-job', NULL)"
            )
        return build_shadow_projection(_DuckConn(con), str(legacy_path))


def _build_api_db(tmp_path, projection, extra_manifest=None):
    legacy = _legacy_rows()
    jobs = []
    for tenant in legacy:
        for index in range(tenant["active_jobs"]):
            jobs.append(_job(f"{tenant['company_slug']}-{index}", tenant))
    _write_jsonl(tmp_path / "offerte-attive-2026-11-28.jsonl.gz", jobs)
    _write_jsonl(tmp_path / "aziende-segnali-2026-11-28.jsonl.gz", legacy)
    files = {
        "jobs": "offerte-attive-2026-11-28.jsonl.gz",
        "companies": "aziende-segnali-2026-11-28.jsonl.gz",
    }
    if projection:
        _write_jsonl(tmp_path / "golden.jsonl.gz", projection["golden"])
        _write_jsonl(tmp_path / "aliases.jsonl.gz", projection["aliases"])
        files.update({"golden_companies": "golden.jsonl.gz", "aliases": "aliases.jsonl.gz"})
    manifest = {
        "state": "ready", "rows": len(jobs), "companies_rows": len(legacy),
        "coverage": {"country": 100.0, "description": 80.0,
                     "salary_observed": 25.0, "recruiter": 10.0},
        "coverage_aziende": {"country": 100.0},
        "coverage_shadow": projection["coverage_shadow"] if projection else {},
        "third_party_attributions": [{"name": "Test Source", "license": "CC BY 4.0"}],
        "technology_source": "tecnologie_v1", "files": files,
    }
    manifest.update(extra_manifest or {})
    (tmp_path / "manifest-ultimo.json").write_text(json.dumps(manifest))
    db = tmp_path / "api.duckdb"
    costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    return db


def test_projection_multi_tenant_merged_quarantined_and_unmapped(tmp_path):
    legacy_path = tmp_path / "legacy.jsonl.gz"
    _write_jsonl(legacy_path, _legacy_rows())
    projection = _projection(legacy_path)
    golden = next(row for row in projection["golden"] if row.get("golden_id") == GOLDEN)
    assert golden["company_slug"] == "acme-a"
    assert golden["open_jobs_count"] == 4
    assert golden["active_jobs"] == 4
    aliases = {(row["ats"], row["company_slug"]): row for row in projection["aliases"]}
    for slug in ("acme-a", "acme-b", "acme-old"):
        assert aliases[("workday" if slug != "acme-b" else "greenhouse", slug)]["golden_id"] == GOLDEN
    assert aliases[("workday", "acme-old")]["target_company_slug"] == "acme-a"
    quarantined = [row for row in projection["golden"] if row["company_slug"].startswith("quarantine-")]
    assert len(quarantined) == 2
    assert all(row["golden_id"] is None for row in quarantined)
    assert projection["summary"]["multi_tenant"] == 1
    assert projection["summary"]["quarantined"] == 1
    assert projection["summary"]["open_jobs_delta"] == 0
    assert projection["summary"]["unmapped_legacy"] == 1


def test_sql_counts_are_identical_with_holding_and_shared_duplicate(tmp_path):
    legacy_path = tmp_path / "legacy.jsonl.gz"
    _write_jsonl(legacy_path, _legacy_rows())
    projection = _projection(legacy_path, holding=True)
    by_id = {row.get("golden_id"): row for row in projection["golden"]}
    assert by_id[GOLDEN]["open_jobs_count"] == 4
    assert by_id[HOLDING_GOLDEN]["open_jobs_count"] == 1
    assert by_id[GOLDEN]["primary_domain"] != by_id[HOLDING_GOLDEN]["primary_domain"]
    assert by_id[HOLDING_GOLDEN]["primary_domain"] == "carlsberggroup.com"
    quarantined = [row for row in projection["golden"] if row["company_slug"].startswith("quarantine-")]
    assert all(row["golden_id"] is None for row in quarantined)
    unmapped = next(row for row in projection["golden"] if row["company_slug"] == "legacy-only")
    assert unmapped["open_jobs_count"] == 1


def test_switch_aliases_rollback_compare_and_missing_shadow(tmp_path, monkeypatch):
    legacy_path = tmp_path / "legacy.jsonl.gz"
    _write_jsonl(legacy_path, _legacy_rows())
    projection = _projection(legacy_path)
    db = _build_api_db(tmp_path, projection)
    dati.apri(str(db))
    override = tmp_path / "source.txt"
    monkeypatch.setenv("NIVULT_COMPANY_SOURCE", "legacy")
    monkeypatch.setenv("NIVULT_COMPANY_SOURCE_FILE", str(override))
    monkeypatch.setenv("NIVULT_COMPANY_COMPARE_SAMPLE", "1.0")
    try:
        override.write_text("legacy")
        legacy = dati.azienda("greenhouse", "acme-b")
        legacy_list = dati.aziende({}, None, 50)
        legacy_coverage = dati.copertura()
        assert legacy_coverage["description"] == 80.0
        assert legacy_coverage["companies"] == {"country": 100.0}
        assert "recruiter" not in legacy_coverage
        assert legacy_coverage["third_party_attributions"] == [
            {"name": "Test Source", "license": "CC BY 4.0"}]
        legacy_export_count = dati.stima_export_aziende({"min_active_jobs": 2})
        assert legacy["company"] == "Acme B"
        assert legacy["open_jobs_count"] == legacy["active_jobs"] == 1
        assert legacy.get("golden_id") is None
        override.write_text("shadow")
        shadow = dati.azienda("greenhouse", "acme-b")
        assert shadow["golden_id"] == GOLDEN
        assert shadow["open_jobs_count"] == shadow["active_jobs"] == 4
        assert shadow["trade_name"] == "Acme Golden"
        assert shadow["legal_name"] == "Acme Legal"
        assert shadow["primary_domain"] == "acme.com"
        assert shadow["hq_country"] == "IT"
        assert shadow["size_range"] == "1-10"
        assert shadow["linkedin_url"] == "https://www.linkedin.com/company/acme"
        assert shadow["lei"] == "LEI"
        assert shadow["logo_url"] == "logo.png"
        assert shadow["company"] == "Acme A"
        assert shadow["domain"] == "acme-a.com"
        assert shadow["logo"] == "Acme A.png"
        assert dati.azienda("workday", "acme-old")["golden_id"] == GOLDEN
        assert dati.azienda("workday", "quarantine-a")["company"] == "Quarantine A"
        assert dati.azienda("workday", "quarantine-b")["company"] == "Quarantine B"
        shadow_coverage = dati.copertura()
        assert shadow_coverage["companies"]["golden_id"] == 25.0
        assert shadow_coverage["description"] == 80.0
        assert shadow_coverage["salary_observed"] == 25.0
        assert "recruiter" not in shadow_coverage
        assert shadow_coverage["third_party_attributions"] == [
            {"name": "Test Source", "license": "CC BY 4.0"}]
        assert dati.stima_export_aziende({"min_active_jobs": 4}) == 1
        export_path = tmp_path / "shadow-export.jsonl.gz"
        assert dati.scrivi_export_aziende({"min_active_jobs": 4}, str(export_path)) == 1
        with gzip.open(export_path, "rt", encoding="utf-8") as source:
            assert json.loads(source.readline())["open_jobs_count"] == 4

        replacement = tmp_path / "source-new.txt"
        replacement.write_text("compare")
        os.replace(replacement, override)
        monkeypatch.setattr(dati, "_azienda_shadow", lambda *args: (_ for _ in ()).throw(RuntimeError("compare")))
        assert dati.azienda("greenhouse", "acme-b") == legacy
        assert dati.aziende({}, None, 50) == legacy_list
        assert dati.copertura() == legacy_coverage
        override.write_text("legacy")
        assert dati.azienda("greenhouse", "acme-b") == legacy
        assert dati.aziende({}, None, 50) == legacy_list
        assert dati.copertura() == legacy_coverage
        assert dati.stima_export_aziende({"min_active_jobs": 2}) == legacy_export_count
    finally:
        if dati._con is not None:
            dati._con.close()
        dati._con = None
        dati._con_mtime = None


def test_shadow_absent_or_empty_is_safe(tmp_path, monkeypatch):
    legacy_path = tmp_path / "legacy.jsonl.gz"
    _write_jsonl(legacy_path, _legacy_rows())
    with duckdb.connect() as con:
        assert build_shadow_projection(_DuckConn(con, present=False), str(legacy_path)) is None
    db = _build_api_db(tmp_path, None)
    dati.apri(str(db))
    monkeypatch.setenv("NIVULT_COMPANY_SOURCE", "shadow")
    monkeypatch.delenv("NIVULT_COMPANY_SOURCE_FILE", raising=False)
    try:
        assert dati.azienda("greenhouse", "acme-b")["company"] == "Acme B"
        assert dati.copertura()["companies"]["country"] == 100.0
        assert dati.stima_export_aziende({"min_active_jobs": 1}) == 6
    finally:
        dati._con.close()
        dati._con = None
        dati._con_mtime = None


def test_openapi_31_matches_runtime_additive_payloads(tmp_path, monkeypatch):
    openapi = json.loads((Path(__file__).parents[1] / "vetrina" / "openapi.json").read_text())
    assert openapi["openapi"] == "3.1.0"
    properties = openapi["components"]["schemas"]["Company"]["properties"]
    additive = {
        "golden_id", "open_jobs_count", "trade_name", "legal_name", "primary_domain",
        "hq_country", "size_range", "linkedin_url", "lei", "logo_url",
    }
    assert additive <= set(properties)
    for field in additive:
        assert "nullable" not in properties[field]
        assert isinstance(properties[field]["type"], list)
        assert "null" in properties[field]["type"]

    legacy_path = tmp_path / "legacy.jsonl.gz"
    _write_jsonl(legacy_path, _legacy_rows())
    projection = _projection(legacy_path)
    db = _build_api_db(tmp_path, projection)
    dati.apri(str(db))
    monkeypatch.setenv("NIVULT_COMPANY_SOURCE", "shadow")
    monkeypatch.delenv("NIVULT_COMPANY_SOURCE_FILE", raising=False)
    try:
        payloads = [
            dati.azienda("greenhouse", "acme-b"),
            dati.azienda("workday", "acme-old"),
            dati.azienda("workday", "quarantine-a"),
        ]
        for payload in payloads:
            assert payload is not None
            assert isinstance(payload["open_jobs_count"], int)
            assert payload["open_jobs_count"] == payload["active_jobs"]
            for field, value in payload.items():
                if field in properties and value is not None:
                    expected = set(properties[field]["type"])
                    if "string" in expected:
                        assert isinstance(value, str), field
                    if "integer" in expected:
                        assert isinstance(value, int), field
    finally:
        dati._con.close()
        dati._con = None
        dati._con_mtime = None


def test_nightly_shadow_is_ordered_and_non_fatal():
    script = (Path(__file__).parents[1] / "deploy" / "ats-nightly.sh").read_text()
    ponte = script.index("/opt/nivult/engine/deploy/ponte-ats.sh")
    shadow = script.index("nivult.ats.company_shadow")
    assert ponte < shadow
    assert "nice -n 15 ionice -c3" in script
    block = script[shadow:]
    assert "AVVISO: company shadow non riuscito" in block
    assert "systemd-run" not in block
    # 13/12/2026: report-prev (confronto volumi fra build riusciti) e stato
    # del tentativo (errore fermo) scritti attorno al build, per la
    # sentinella — senza cambiare il comportamento del build
    sezione = script[script.index("── company shadow"):]
    assert "company-shadow-report-prev.json" in sezione
    assert "company-shadow-stato.json" in sezione


def test_coverage_endpoint_shadow_con_db_del_vecchio_builder(tmp_path, monkeypatch):
    """Regressione 17/12/2026: il vecchio builder scriveva in copertura_shadow
    SOLO chiavi az:*, e /v1/coverage in shadow restituiva solo companies,
    aziende e third_party_attributions. Il reader deve rimettere i campi
    offerta da `copertura` anche senza ricostruire il DuckDB."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from nivult.api_clienti import v1

    db = tmp_path / "vecchio-builder.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE TABLE copertura(chiave VARCHAR, valore DOUBLE)")
        con.executemany("INSERT INTO copertura VALUES (?, ?)", [
            ("country", 90.0), ("description", 96.4), ("salary_observed", 22.7),
            ("recruiter", 5.0), ("az:country", 100.0),
        ])
        con.execute("CREATE TABLE copertura_shadow(chiave VARCHAR, valore DOUBLE)")
        con.executemany("INSERT INTO copertura_shadow VALUES (?, ?)", [
            ("az:country", 100.0), ("az:golden_id", 25.0),
        ])
        con.execute("CREATE TABLE meta(chiave VARCHAR, valore VARCHAR)")
        con.execute("INSERT INTO meta VALUES ('third_party_attributions', ?)",
                    [json.dumps([{"name": "Test Source"}])])

    dati.apri(str(db))
    monkeypatch.setenv("NIVULT_COMPANY_SOURCE", "shadow")
    monkeypatch.delenv("NIVULT_COMPANY_SOURCE_FILE", raising=False)
    app = FastAPI()
    app.include_router(v1.router)
    try:
        r = TestClient(app).get("/v1/coverage")
        assert r.status_code == 200
        assert r.headers["X-Credits-Charged"] == "0"
        body = r.json()
        assert body["country"] == 90.0
        assert body["description"] == 96.4
        assert body["salary_observed"] == 22.7
        assert "recruiter" not in body
        assert body["companies"] == {"country": 100.0, "golden_id": 25.0}
        assert "aziende" not in body
        assert body["third_party_attributions"] == [{"name": "Test Source"}]
    finally:
        if dati._con is not None:
            dati._con.close()
        dati._con = None
        dati._con_mtime = None


def test_carica_copertura_popola_shadow_completa_e_ripiego_aziende():
    from nivult.api_clienti.aggiorna import _carica_copertura

    with duckdb.connect() as con:
        con.execute("CREATE TABLE copertura(chiave VARCHAR, valore DOUBLE)")
        con.execute("CREATE TABLE copertura_shadow(chiave VARCHAR, valore DOUBLE)")
        _carica_copertura(con, {
            "coverage": {"description": 96.4},
            "coverage_aziende": {"country": 99.0},
            "coverage_shadow": {"golden_id": 25.0},
        })
        righe = dict(con.execute("SELECT chiave, valore FROM copertura_shadow").fetchall())
        assert righe == {"description": 96.4, "az:golden_id": 25.0}

        con.execute("DELETE FROM copertura_shadow")
        _carica_copertura(con, {
            "coverage": {"description": 96.4},
            "coverage_aziende": {"country": 99.0},
        })
        righe = dict(con.execute("SELECT chiave, valore FROM copertura_shadow").fetchall())
        assert righe == {"description": 96.4, "az:country": 99.0}


def test_costruisci_e_api_con_chiavi_hiring_del_manifest(tmp_path, monkeypatch):
    from nivult.ats.shadow_export import coverage_hiring
    legacy_path = tmp_path / "legacy.jsonl.gz"
    _write_jsonl(legacy_path, _legacy_rows())
    projection = _projection(legacy_path)
    h = coverage_hiring(projection["golden"])
    db = _build_api_db(tmp_path, projection, {
        "companies_total": h["companies_total"],
        "companies_hiring": h["companies_hiring"],
        "coverage_shadow_hiring": h["coverage_shadow_hiring"]})
    monkeypatch.setenv("NIVULT_COMPANY_SOURCE", "shadow")
    monkeypatch.delenv("NIVULT_COMPANY_SOURCE_FILE", raising=False)
    dati.apri(str(db))
    try:
        c = dati.copertura()
        assert c["companies_total"] == h["companies_total"] == len(projection["golden"])
        assert c["companies_hiring"] == h["companies_hiring"]
        assert c["companies_coverage_base"] == "companies_with_open_jobs"
        assert c["companies_with_open_jobs"] == h["coverage_shadow_hiring"]
        assert c["companies"] == projection["coverage_shadow"]
        assert c["description"] == 80.0
    finally:
        if dati._con is not None:
            dati._con.close()
        dati._con = None
        dati._con_mtime = None
