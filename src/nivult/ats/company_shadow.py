"""Shadow build locale da snapshot ATS/PDL con report di riconciliazione."""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

import duckdb
import psycopg
from psycopg.rows import dict_row

from nivult.domain_guard import normalize_company_domain

from .company_claims import (
    Claim,
    claims_from_ats,
    claims_from_gleif,
    claims_from_pdl,
    claims_from_registry,
    claims_from_wikidata,
    load_pdl_parquet,
)
from .company_golden import build_golden
from .company_resolution import Subject, domain_key, resolve_subjects, subjects_from_ats_rows
from .company_sync import sync_build

COVERAGE_FIELDS = (
    "primary_domain", "trade_name", "legal_name", "hq_country", "industry",
    "headcount", "founded_date", "linkedin_url", "lei", "logo_url",
)
_EMPTY_WRITES = {
    name: {"input": 0, "written": 0, "unchanged": 0}
    for name in ("claims", "golden", "merges", "members", "domain_policies")
}


def _rows(conn, sql: str) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql).fetchall()]


def _company_domain_inputs(rows):
    subjects = []
    claims = []
    for row in rows:
        domain_id = str(row["domain_id"])
        key, evidence = domain_key(row["domain"])
        entity_key = key or f"company-domain:{domain_id}"
        subjects.append(Subject(
            subject_key=f"company-domain:{domain_id}",
            domain=row["domain"],
            lei=row.get("lei"),
            member_key=f"domain_record:{domain_id}",
            domain_id=domain_id,
            domain_policy="normal" if key else "platform",
            merge_allowed=bool(key),
            entity_kind="company" if key else "platform",
            evidence={"source": row.get("source"), **evidence},
        ))
        for attribute, value in (
            ("primary_domain", key.removeprefix("domain:") if key else None),
            ("trade_name", row.get("company_name")),
            ("hq_country", row.get("country")),
            ("lei", row.get("lei")),
        ):
            if value is None:
                continue
            try:
                claims.append(Claim.create(
                    entity_key=entity_key,
                    attribute=attribute,
                    value=value,
                    source="company_domains",
                    source_record_id=domain_id,
                    source_snapshot="postgres:company_domains",
                    status="active" if key else "quarantined",
                    observed_at=row.get("checked_at") or row.get("created_at"),
                    evidence=evidence,
                ))
            except ValueError:
                continue
    return subjects, claims


def _extract(conn, con, pdl_parquet: str | None) -> dict[str, Any]:
    ats_rows = _rows(conn, """
        SELECT id AS company_id, platform_id, slug, company_name, site_domain,
               logo_domain, country, industry, employees_wd, pdl_founded,
               pdl_linkedin_url AS linkedin_url, logo_url, lei, employees_site,
               industry_site, site_description, source_type,
               COALESCE(dettagli_at, last_fetch_at, created_at) AS observed_at
          FROM ats_companies ORDER BY id
    """)
    registry_rows = _rows(conn, """
        SELECT company_id, fonte AS source, country, registro_id, website,
               legal_name, region, city, founded, fetched_at AS observed_at
          FROM aziende_registro WHERE fonte <> 'gleif'
        ORDER BY company_id, fonte
    """)
    gleif_rows = _rows(conn, """
        SELECT company_id, registro_id AS lei, website, legal_name, country,
               region, city, founded, fetched_at AS observed_at
          FROM aziende_registro WHERE fonte = 'gleif'
        ORDER BY company_id
    """)
    wikidata_rows = _rows(conn, """
        SELECT name, wikidata_id AS wikidata_qid, website, industry, employees,
               country, logo_url, enriched_at AS observed_at
          FROM organizations ORDER BY name
    """)
    domain_rows = _rows(conn, """
        SELECT id AS domain_id, domain, company_name, country, lei, source,
               checked_at, created_at FROM company_domains ORDER BY id
    """)
    vendibili = _rows(conn, """
        SELECT company_id, nome, dominio, paese, settore, dipendenti, lei
          FROM aziende_vendibili ORDER BY company_id
    """)
    dettagli = _rows(conn, """
        SELECT company_id, legal_name, hq_country, hq_city, founded, description
          FROM aziende_dettagli ORDER BY company_id
    """)

    registries_by_company: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for row in [*registry_rows, *gleif_rows]:
        if row.get("company_id") and row.get("country") and (
            row.get("registro_id") or row.get("lei")
        ):
            registries_by_company[str(row["company_id"])].append((
                str(row["country"]), str(row.get("registro_id") or row.get("lei")),
            ))
    subjects = []
    for row, subject in zip(ats_rows, subjects_from_ats_rows(ats_rows), strict=True):
        subjects.append(replace(
            subject,
            registries=tuple(registries_by_company.get(str(row["company_id"]), ())),
        ))
    domain_subjects, domain_claims = _company_domain_inputs(domain_rows)
    subjects.extend(domain_subjects)

    claims = claims_from_ats(ats_rows, snapshot="postgres:ats_companies")
    claims.extend(claims_from_registry(registry_rows, snapshot="postgres:aziende_registro"))
    claims.extend(claims_from_gleif(gleif_rows, snapshot="postgres:gleif"))
    claims.extend(claims_from_wikidata(wikidata_rows, snapshot="postgres:organizations"))
    claims.extend(domain_claims)
    if pdl_parquet:
        claims.extend(load_pdl_parquet(con, pdl_parquet, snapshot=pdl_parquet))
    else:
        pdl_rows = _rows(conn, """
            SELECT pdl_id AS id, dominio, nome, fondata, fascia, localita, regione,
                   paese, settore, linkedin_url, aggiornato AS observed_at
              FROM aziende_pdl ORDER BY dominio
        """)
        claims.extend(claims_from_pdl(pdl_rows, snapshot="postgres:aziende_pdl"))
    return {
        "subjects": subjects,
        "claims": claims,
        "ats_rows": ats_rows,
        "vendibili": vendibili,
        "dettagli": dettagli,
        "source_claims": dict(sorted(Counter(claim.source for claim in claims).items())),
    }


def _normalized(field: str, value: Any) -> Any:
    if value is None:
        return None
    if field == "primary_domain":
        return normalize_company_domain(value)
    if field == "founded_date":
        if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
            return f"{int(value):04d}-01-01"
        return str(value)[:10]
    if field == "headcount":
        try:
            return int(value)
        except (TypeError, ValueError):
            return str(value).strip() or None
    if field == "linkedin_url":
        from .company_resolution import linkedin_url, normalize_linkedin_slug

        slug = normalize_linkedin_slug(value)
        return linkedin_url(slug) if slug else str(value).strip() or None
    text = str(value).strip()
    return text or None


def _safe(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)[:200]
    text = str(value)
    return text[:200]


def _diff(build, rows, projection: str, field_map: dict[str, str], members, golden):
    by_ats = {
        str(member["ats_company_id"]): member["golden_id"]
        for member in members
        if member.get("ats_company_id") and member.get("link_status") == "active"
    }
    golden_by_id = {str(row["golden_id"]): row for row in golden}
    fields = {
        field: {
            "compared": 0, "matches": 0, "different": 0,
            "missing_legacy": 0, "missing_shadow": 0,
        }
        for field in field_map
    }
    linked = 0
    differences = []
    for legacy in rows:
        golden_id = by_ats.get(str(legacy["company_id"]))
        if not golden_id or golden_id not in golden_by_id:
            continue
        linked += 1
        shadow = golden_by_id[golden_id]
        for field, legacy_column in field_map.items():
            before = _normalized(field, legacy.get(legacy_column))
            after = _normalized(field, shadow.get(field))
            stats = fields[field]
            if before is None:
                stats["missing_legacy"] += 1
            if after is None:
                stats["missing_shadow"] += 1
            if before is None or after is None:
                continue
            stats["compared"] += 1
            if before == after:
                stats["matches"] += 1
            else:
                stats["different"] += 1
                if len(differences) < 10:
                    differences.append({
                        "projection": projection,
                        "company_id": str(legacy["company_id"]),
                        "field": field,
                        "legacy": _safe(before),
                        "shadow": _safe(after),
                    })
    return {"linked": linked, "fields": fields, "top_differences": differences}


def make_report(build, data, *, dry_run: bool, writes, pdl_parquet: str | None) -> dict[str, Any]:
    golden = list(build.golden)
    active = [row for row in golden if row["status"] == "active"]
    quarantined = [row for row in golden if row["status"] == "quarantined"]
    golden_total = len(active) + len(quarantined)
    tenants = len(data["ats_rows"])
    ats_memberships = Counter(
        member["golden_id"] for member in build.members if member.get("ats_company_id")
    )
    blocked = [
        policy for policy in build.domain_policies
        if not policy["merge_allowed"] and policy["policy"] in {"holding", "shared"}
    ]
    coverage = {}
    for field in COVERAGE_FIELDS:
        present = sum(row.get(field) not in (None, "") for row in active)
        sources = Counter()
        for row in active:
            lineage = json.loads(row["lineage"])
            if field in lineage:
                sources[lineage[field]["source"]] += 1
        coverage[field] = {
            "present": present,
            "pct": round(100 * present / len(active), 2) if active else 0.0,
            "winning_sources": dict(sorted(sources.items())),
        }
    return {
        "report_version": "1.2.0",
        "dry_run": dry_run,
        "input": {
            "ats_companies": tenants,
            "claims": len(data["claims"]),
            "claims_by_source": data["source_claims"],
            "pdl_parquet": pdl_parquet,
        },
        "golden": {
            "total": golden_total,
            "active": len(active),
            "quarantined": len(quarantined),
            "merged": sum(row["status"] == "merged" for row in golden),
            "multi_tenant_entities": sum(count > 1 for count in ats_memberships.values()),
            "compression_ratio": round(tenants / golden_total, 4) if golden_total else 0.0,
        },
        "domain_policies": {
            "blocked": len(blocked),
            "top10": [
                {
                    "domain": policy["domain"],
                    "policy": policy["policy"],
                    "reason": policy["reason"],
                    "evidence": json.loads(policy["evidence"]),
                }
                for policy in blocked[:10]
            ],
        },
        "coverage": coverage,
        "legacy_diff": {
            "ats_companies": _diff(
                build, data["ats_rows"], "ats_companies", {
                    "primary_domain": "site_domain",
                    "trade_name": "company_name",
                    "hq_country": "country",
                    "industry": "industry",
                    "headcount": "employees_wd",
                    "founded_date": "pdl_founded",
                    "linkedin_url": "linkedin_url",
                    "lei": "lei",
                    "logo_url": "logo_url",
                }, build.members, golden,
            ),
            "aziende_vendibili": _diff(
                build, data["vendibili"], "aziende_vendibili", {
                    "primary_domain": "dominio",
                    "trade_name": "nome",
                    "hq_country": "paese",
                    "industry": "settore",
                    "headcount": "dipendenti",
                    "lei": "lei",
                }, build.members, golden,
            ),
            "aziende_dettagli": _diff(
                build, data["dettagli"], "aziende_dettagli", {
                    "legal_name": "legal_name",
                    "hq_country": "hq_country",
                    "hq_city": "hq_city",
                    "founded_date": "founded",
                    "description": "description",
                }, build.members, golden,
            ),
        },
        "writes": writes,
    }


def run_shadow(
    ats_dsn: str,
    *,
    pdl_parquet: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    with duckdb.connect() as con:
        with psycopg.connect(ats_dsn, row_factory=dict_row) as conn:
            data = _extract(conn, con, pdl_parquet)
        resolution = resolve_subjects(data["subjects"])
        build = build_golden(con, data["claims"], resolution)
    writes = _EMPTY_WRITES
    if not dry_run:
        with psycopg.connect(ats_dsn, autocommit=True) as conn:
            writes = sync_build(
                conn, build, claims=[claim.to_row() for claim in data["claims"]],
            )
    return make_report(
        build, data, dry_run=dry_run, writes=writes, pdl_parquet=pdl_parquet,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ats-dsn", default=os.environ.get("ATS_DATABASE_URL"))
    parser.add_argument("--pdl-parquet")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report-json", help="scrive il report JSON anche in questo file")
    args = parser.parse_args(argv)
    if not args.ats_dsn:
        parser.error("serve --ats-dsn oppure ATS_DATABASE_URL")
    report = run_shadow(
        args.ats_dsn,
        pdl_parquet=args.pdl_parquet,
        dry_run=args.dry_run,
    )
    rendered = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2)
    if args.report_json:
        path = Path(args.report_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
