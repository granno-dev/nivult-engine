"""Contratto di docs/rapidapi-openapi.json contro le rotte e le risposte reali /v1."""
from __future__ import annotations

import json
import re
from pathlib import Path

from nivult.api_clienti import v1

ROOT = Path(__file__).parents[1]
SPEC = json.loads((ROOT / "docs" / "rapidapi-openapi.json").read_text())
SCHEMAS = SPEC["components"]["schemas"]

ITALIAN_OBJECT_KEYS = {
    "tipo", "limite", "piattaforma", "aziende", "offerte", "paesi", "piattaforme",
    "nuove_24h", "cambiamenti_24h", "chiuse_storico", "copertura", "copertura_aziende",
    "altre", "campione", "righe", "flusso", "esempi", "famiglie", "tecnologie",
}


def resolve(ref: str) -> dict:
    assert ref.startswith("#/")
    node = SPEC
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def validate(value, schema: dict, path: str = "$") -> list[str]:
    """Validatore minimo JSON Schema 2020-12 per i costrutti usati dalla spec."""
    if "$ref" in schema:
        return validate(value, resolve(schema["$ref"]), path)
    errors: list[str] = []
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']!r}")
    types = schema.get("type")
    if types is not None:
        if value is None and schema.get("nullable") is True:
            return errors
        allowed = [types] if isinstance(types, str) else types
        checks = {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
            "null": lambda v: v is None,
        }
        if not any(checks[t](value) for t in allowed):
            errors.append(f"{path}: type {type(value).__name__} not in {allowed}")
            return errors
    if isinstance(value, dict):
        for req in schema.get("required", []):
            if req not in value:
                errors.append(f"{path}: missing required key {req!r}")
        props = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                errors.extend(validate(item, props[key], f"{path}.{key}"))
            elif isinstance(additional, dict):
                errors.extend(validate(item, additional, f"{path}.{key}"))
            elif additional is False:
                errors.append(f"{path}: unexpected additional property {key!r}")
    if isinstance(value, list) and "items" in schema:
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        for index, item in enumerate(value):
            errors.extend(validate(item, schema["items"], f"{path}[{index}]"))
    if (isinstance(value, str) and "pattern" in schema
            and not re.search(schema["pattern"], value)):
        errors.append(f"{path}: {value!r} fails pattern {schema['pattern']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")
    return errors


def test_every_reference_resolves_and_paths_match_real_router():
    route_paths = {route.path for route in v1.router.routes}
    operation_ids = set()
    for path, item in SPEC["paths"].items():
        assert path in route_paths, f"{path} non esiste nel router /v1 reale"
        op = item["get"]
        assert op["operationId"] not in operation_ids
        operation_ids.add(op["operationId"])
        declared = {p["name"] for p in op.get("parameters", []) if p.get("in") == "path"}
        in_template = set(re.findall(r"\{([^}]+)\}", path))
        assert declared == in_template, (path, declared, in_template)
        for response in op["responses"].values():
            resolved = resolve(response["$ref"]) if "$ref" in response else response
            assert "description" in resolved
            content = resolved.get("content", {}).get("application/json")
            if content and "example" in content:
                assert validate(content["example"], content["schema"]) == []

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                resolve(node["$ref"])
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(SPEC)


def test_spec_declares_english_keys_only():
    found = []

    def walk(node, trail="$"):
        if isinstance(node, dict):
            for key, child in node.items():
                if key in ITALIAN_OBJECT_KEYS:
                    found.append(f"{trail}.{key}")
                walk(child, f"{trail}.{key}")
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f"{trail}[{index}]")
        elif isinstance(node, str):
            for stale in ("bundesagentur", "bundesanstellung"):
                if stale in node:
                    found.append(f"{trail}: {stale}")

    walk(SPEC)
    assert found == []
    assert "ExportManifest" not in SCHEMAS


def test_job_and_company_schemas_match_export_and_live_shapes():
    job = {
        "id": "9c0f6b6e-1111-2222-3333-444455556666",
        "title": "Data Engineer", "ats": "greenhouse", "company_slug": "example-gmbh",
        "company": "Example GmbH", "url": "https://boards.greenhouse.io/example/jobs/123",
        "source_type": "direct", "company_domain": "example.de", "country": "DE",
        "city": "Berlin", "location": "Berlin, Germany", "state": "Berlin",
        "postal_code": "10115", "language": "en", "seniority": "mid", "remote": "hybrid",
        "remote_scope": "country", "category": "Data & Analytics",
        "employment_type": "full_time", "department": "Engineering",
        "description": "Build pipelines", "summary": "Data role", "summary_source": "llm",
        "external_id": "123", "hours_type": "full_time", "duration_type": "permanent",
        "management_level": "individual_contributor", "shift_schedule": "day",
        "work_hours": "40", "skills": ["Python"], "technologies": ["Snowflake", "Python"],
        "languages_required": ["en"], "benefits": ["remote_work"],
        "has_salary": False, "salary_min": 60000.0, "salary_max": 80000.0,
        "salary_currency": "EUR", "salary_period": "year", "salary_source": "declared",
        "salary_text": "60.000 - 80.000 EUR", "salary_is_estimate": True,
        "salary_estimate_min": 55000, "salary_estimate_median": 68000,
        "salary_estimate_max": 82000, "salary_estimate_currency": "EUR",
        "salary_estimate_basis": "Nivult benchmark", "posted_at": "2026-12-01T00:00:00+00:00",
        "first_seen": "2026-12-01T00:00:00+00:00", "last_seen": "2026-12-16T00:00:00+00:00",
        "updated_at": "2026-12-15T00:00:00+00:00", "valid_through": "2027-01-01",
        "posted_at_estimated": True, "is_decision_maker": False, "is_urgently_hiring": True,
        "is_easy_apply": False, "applicants_count": 12,
        "geo": {"latitude": 52.52, "longitude": 13.405, "source": "geonames"},
        "job_sources": [{"id": "9c0f6b6e", "ats": "greenhouse", "company_slug": "example-gmbh",
                         "url": "https://example.com", "posted_at": None, "status": "active"}],
    }
    minimal_job = {"id": "1", "source_type": "direct", "has_salary": False}
    company = {
        "ats": "greenhouse", "company_slug": "fed-group.fr", "company": "Fed Group",
        "country": "FR", "domain": "fed-group.fr", "website": "fed-group.fr",
        "logo": "https://example.com/logo.png", "description": "Recruitment",
        "description_source": "company_site", "active_jobs": 92, "open_jobs_count": 92,
        "employees": 120, "employees_scope": "group", "employees_source": "wikidata",
        "industry": "Staffing", "industry_source": "wikidata", "industry_mix_share": 0.4,
        "legal_name": "FED GROUP", "legal_form": "SAS", "legal_form_code": "5710",
        "registration_id": "123456789", "lei": "969500XXXXXXXXXXXXXX",
        "founded": "2016-05-31", "founded_source": "registry",
        "size_range": "51-200", "size_range_source": "pdl (free dataset)",
        "company_name_source": "ats", "jobs_posted_30d": 14, "n_locations": 2,
        "languages": ["fr", "en"], "external_urls": ["https://fed-group.fr"],
        "top_skills": [{"skill": "recruitment", "jobs": 10}],
        # Chiavi legacy annidate ancora emesse dall'export aziende: tipizzate come oggetti opachi
        "keywords": {"famiglie": ["Human Resources"], "tecnologie": ["SAP"]},
        "locations": [{"city": "Lyon", "state": None, "country": "FR",
                       "offerte": 70, "is_primary": False}],
        "headquarters": {"country": "FR", "state": "(75) Paris", "city": "Paris",
                         "street": None, "zipcode": None, "full_address": None,
                         "latitude": None, "longitude": None, "source": "offerte"},
        "technologies": [{"technology": "SAP", "active_jobs": 5, "jobs": 8,
                          "first_verified_at": "2026-10-01", "last_verified_at": "2026-12-01"}],
    }
    golden_company = {"ats": "workday", "company_slug": "acme", "company": None,
                      "golden_id": "9c0f6b6e-1111-2222-3333-444455556666",
                      "open_jobs_count": 3}
    assert validate({"data": [job, minimal_job], "next_cursor": None, "count_page": 2},
                    SCHEMAS["JobPage"]) == []
    assert validate({"data": [company, golden_company], "next_cursor": "abc", "count_page": 2},
                    SCHEMAS["CompanyPage"]) == []
    assert validate(company, SCHEMAS["Company"]) == []


def test_coverage_schema_accepts_post_3efc0d2_shadow_payload():
    # Dopo 3efc0d2 in modalita' shadow /v1/coverage ha di nuovo i fill-rate offerta,
    # piu' companies e third_party_attributions (lista di oggetti, non numeri).
    shadow_payload = {
        "salary_observed": 22.7, "salary_estimate": 31.4, "description": 96.4,
        "country": 89.4, "seniority": 56.7,
        "companies": {"country": 100.0, "golden_id": 25.0, "trade_name": 97.3},
        "third_party_attributions": [
            {"source": "People Data Labs — Free Company Dataset",
             "url": "https://www.peopledatalabs.com/free-company-dataset",
             "license": "CC BY 4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/",
             "changes": "filtered, normalized, and combined with other sources",
             "disclaimer": "provided without warranty of any kind, express or implied",
             "dataset": {"file": "free_company_dataset.json.gz", "size_bytes": 2646672434}},
            {"source": "Wikidata", "url": "https://www.wikidata.org/", "license": "CC0 1.0",
             "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
             "changes": "filtered, normalized, and combined with other sources",
             "disclaimer": "provided without warranty of any kind, express or implied"},
        ],
    }
    assert validate(shadow_payload, SCHEMAS["Coverage"]) == []
    # Una percentuale fuori intervallo o companies non numerica deve fallire.
    assert validate({"country": 120.0}, SCHEMAS["Coverage"]) != []
    assert validate({"companies": {"country": "high"}}, SCHEMAS["Coverage"]) != []
    assert validate({"aziende": {"country": 90.0}}, SCHEMAS["Coverage"]) != []


def test_rapidapi_usage_and_error_schemas():
    assert validate({"via": "rapidapi",
                     "note": "usage quotas are managed by the RapidAPI plan"},
                    SCHEMAS["RapidApiUsage"]) == []
    assert validate({"detail": "rate limit exceeded"}, SCHEMAS["ErrorResponse"]) == []
    assert validate({"detail": [{"loc": ["query", "limit"], "msg": "too small"}]},
                    SCHEMAS["ValidationErrorResponse"]) == []


def test_published_spec_shape_for_rapidapi():
    # La copia pubblicata su RapidAPI e' OpenAPI 3.0.3 senza security scheme
    # (il gateway gestisce l'auth) e senza esempi precompilati nei parametri,
    # perche' RapidAPI li usa come valori di test.
    assert SPEC["openapi"] == "3.0.3"
    assert "security" not in SPEC
    assert "securitySchemes" not in SPEC.get("components", {})

    def walk(node, path="$"):
        if isinstance(node, dict):
            if "in" in node and "name" in node:
                assert "example" not in node, \
                    f"{path}: esempio precompilato nel parametro {node['name']!r}"
            for key, child in node.items():
                assert not (key == "type" and isinstance(child, list)), \
                    f"{path}: type a lista (OpenAPI 3.0.3 usa nullable: true)"
                walk(child, f"{path}.{key}")
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f"{path}[{index}]")
        elif isinstance(node, str):
            assert "DEMO_" not in node, f"{path}: DEMO_ nei testi"
            assert "FastAPI" not in node, f"{path}: FastAPI nei testi"

    walk(SPEC)


def test_listing_has_no_framework_or_internal_env_mentions():
    listing = (ROOT / "docs" / "rapidapi-listing.md").read_text(encoding="utf-8")
    assert "FastAPI" not in listing
    assert "DEMO_" not in listing
