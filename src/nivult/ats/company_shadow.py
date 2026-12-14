"""Shadow build locale da snapshot ATS/PDL con report di riconciliazione."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import tempfile
import time
import traceback
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import duckdb
import psycopg

from nivult.domain_guard import normalize_company_domain

from .company_claims import (
    CLAIM_COLUMNS,
    Claim,
    append_claims_to_duckdb,
    claims_from_ats,
    claims_from_bilanci,
    claims_from_gleif,
    claims_from_registry,
    claims_from_wikidata,
    create_domain_lookup,
    domini_con_paese_pdl_da_csv,
    e_specchio_pdl_company_domains,
    integra_pdl_merge_nel_build,
    integra_wikidata_merge_nel_build,
    iter_snapshot_rows,
    load_pdl_parquet,
    stream_claims_to_duckdb,
)
from .company_golden import GoldenBuilder
from .company_resolution import (
    Subject,
    domain_key,
    resolve_subjects,
    scheda_gleif_bulk,
    subjects_from_ats_rows,
)
from .company_sync import sync_build
from .pdl_gate import QUERY_CANDIDATI, CancelloPdl, norm_dominio

COVERAGE_FIELDS = (
    "primary_domain", "trade_name", "legal_name", "hq_country", "industry",
    "headcount", "size_range", "founded_date", "linkedin_url", "lei", "logo_url",
)
_EMPTY_WRITES = {
    name: {"input": 0, "written": 0, "unchanged": 0}
    for name in ("claims", "golden", "merges", "members", "domain_policies")
}
EXPORT_QUERIES = {
    "ats_companies": """
        SELECT id AS company_id, platform_id, slug, company_name, site_domain,
               logo_domain, country, country_source, industry, employees_wd, pdl_founded,
               pdl_linkedin_url AS linkedin_url, pdl_linkedin_url, pdl_country,
               logo_url, lei, employees_site,
               industry_site, site_description, source_type,
               COALESCE(dettagli_at, last_fetch_at, created_at) AS observed_at
          FROM ats_companies
    """,
    "company_domains": """
        SELECT id AS domain_id, domain, company_name, country, lei, source,
               checked_at, created_at FROM company_domains
    """,
    "aziende_pdl": """
        SELECT pdl_id AS id, dominio, nome, fondata, fascia, localita, regione,
               paese, NULL AS paese_nome, settore, linkedin_url, aggiornato AS observed_at
          FROM aziende_pdl
    """,
    "aziende_registro": """
        SELECT company_id, fonte AS source, country, registro_id, website,
               legal_name, region, city, founded, fetched_at AS observed_at,
               evidence::text AS evidence
          FROM aziende_registro
    """,
    "aziende_dettagli": """
        SELECT company_id, legal_name, hq_country, hq_city, founded, description
          FROM aziende_dettagli
    """,
    "organizations": """
        SELECT name, wikidata_id AS wikidata_qid, website, industry, employees,
               country, logo_url, enriched_at AS observed_at FROM organizations
    """,
    "bilanci": """
        SELECT lei, periodo_fine, fonte, nome, paese, dipendenti, dominio,
               fxo_id, aggiornato AS observed_at FROM bilanci
    """,
    "aziende_vendibili": """
        SELECT company_id, nome, dominio, paese, settore, dipendenti, lei
          FROM aziende_vendibili
    """,
}

WIKIDATA_MERGE_EXPORT_QUERY = """
    SELECT golden_id::text AS golden_id, qid, chiave, ancora, nome, paese,
           fondata, dipendenti, dipendenti_anno, settore, isin, linkedin,
           capogruppo, sede, descrizione, sito, p31, n_candidati, fonte,
           merge, evidence::text AS evidence, aggiornato
      FROM wikidata_merge_values
     WHERE merge = 'wikidata:merge'
"""


@dataclass(frozen=True, slots=True)
class DuckDBConfig:
    memory_limit: str = "2GB"
    threads: int = 4
    temp_dir: str = ""
    max_temp_size: str = "10GB"


def _safe_stream_write(stream, text: str) -> None:
    try:
        stream.write(text)
        stream.flush()
    except (BrokenPipeError, ValueError):
        try:
            null_fd = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null_fd, stream.fileno())
            os.close(null_fd)
        except (OSError, ValueError):
            pass


class PhaseLogger:
    def __init__(self, path: str | None = None):
        self.previous = time.monotonic()
        self.path = path

    def log(self, phase: str, rows: int | None = None) -> None:
        now = time.monotonic()
        record = {
            "timestamp": dt.datetime.now(dt.UTC).isoformat(),
            "phase": phase,
            "elapsed_s": round(now - self.previous, 3),
            "rows": rows,
        }
        self.previous = now
        rendered = json.dumps(record, ensure_ascii=False) + "\n"
        _safe_stream_write(sys.stderr, rendered)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as output:
                output.write(rendered)
                output.flush()

    def close(self) -> None:
        pass


def _size(value: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]*(?:B|KB|MB|GB|TB)", value):
        raise ValueError(f"limite DuckDB non valido: {value}")
    return value


def configure_duckdb(con, config: DuckDBConfig) -> dict[str, Any]:
    if config.threads < 1:
        raise ValueError("duckdb_threads deve essere positivo")
    memory_limit = _size(config.memory_limit)
    max_temp_size = _size(config.max_temp_size)
    temp_dir = Path(config.temp_dir)
    temp_dir.mkdir(parents=True, exist_ok=True)
    escaped = str(temp_dir).replace("'", "''")
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute(f"SET threads={config.threads}")
    con.execute(f"SET temp_directory='{escaped}'")
    con.execute(f"SET max_temp_directory_size='{max_temp_size}'")
    con.execute("SET preserve_insertion_order=false")
    return {
        "memory_limit": memory_limit,
        "threads": config.threads,
        "temp_dir": str(temp_dir),
        "max_temp_size": max_temp_size,
        "preserve_insertion_order": False,
    }


def _csv(path: str | Path) -> str:
    escaped = str(path).replace("'", "''")
    return f"read_csv('{escaped}', header=true, all_varchar=true, quote='\"', escape='\"')"


def _copy_query(cur, query: str, path: Path) -> None:
    with path.open("wb") as output, cur.copy(
        f"COPY ({query}) TO STDOUT (FORMAT CSV, HEADER)"
    ) as copy:
        for block in copy:
            output.write(block)


def extract_postgres_to_disk(
    ats_dsn: str,
    directory: str | Path,
    limit_tenants: int | None = None,
) -> dict[str, str]:
    if limit_tenants is not None and limit_tenants < 1:
        raise ValueError("limit_tenants deve essere positivo")
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    paths = {}
    with psycopg.connect(ats_dsn, options="-c default_transaction_read_only=on") as conn, \
            conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.wikidata_merge_values')")
        has_wikidata_merge = cur.fetchone()[0] is not None
        cur.execute("SELECT to_regclass('public.pdl_match_candidates')")
        has_pdl_merge = cur.fetchone()[0] is not None
        queries = dict(EXPORT_QUERIES)
        if has_wikidata_merge:
            queries["wikidata_merge_values"] = WIKIDATA_MERGE_EXPORT_QUERY
        if has_pdl_merge:
            queries["pdl_match_candidates"] = QUERY_CANDIDATI
        for name, query in queries.items():
            if name == "ats_companies" and limit_tenants is not None:
                query = f"{query} ORDER BY id LIMIT {limit_tenants}"
            path = target / f"{name}.csv"
            _copy_query(cur, query, path)
            paths[name] = str(path)
        conn.rollback()
    return paths


def _joined_rows(con, path: str, domain_sql: str, *, where: str = "",
                 extra_select: str = "", extra_join: str = ""):
    sql = f"""
        SELECT source.*, lookup.domain_key AS _domain_key,
               lookup.evidence AS _domain_evidence{extra_select}
          FROM {_csv(path)} AS source
          LEFT JOIN domain_lookup AS lookup ON lookup.raw_domain = {domain_sql}
          {extra_join}
          {where}
    """
    cursor = con.cursor().execute(sql)
    names = [item[0] for item in cursor.description]
    while True:
        batch = cursor.fetchmany(2000)
        if not batch:
            break
        for row in batch:
            yield dict(zip(names, row, strict=True))


def _company_domain_inputs(rows, *, cancello: CancelloPdl | None = None):
    subjects = []
    claims = []
    for row in rows:
        domain_id = str(row["domain_id"])
        if "_domain_key" in row:
            key = row["_domain_key"]
            evidence = json.loads(row.get("_domain_evidence") or "{}")
        else:
            key, evidence = domain_key(row["domain"])
        entity_key = key or f"company-domain:{domain_id}"
        subjects.append(Subject(
            subject_key=f"company-domain:{domain_id}",
            domain=row["domain"], lei=row.get("lei"),
            member_key=f"domain_record:{domain_id}", domain_id=domain_id,
            domain_policy="normal" if key else "platform",
            merge_allowed=bool(key), entity_kind="company" if key else "platform",
            evidence={"source": row.get("source"), **evidence},
        ))
        nome_pdl, paese_pdl = (
            e_specchio_pdl_company_domains(row) if cancello is not None else (False, False)
        )
        if paese_pdl and cancello is not None:
            # lo specchio paese si sopprime SOLO quando la coppia PDL e'
            # accettata (il paese arriva dal claim 'pdl'): con una scheda
            # scartata si perderebbe un paese vero di company_domains
            # (certificati/indeed_radar/wikidata: bristol.ac.uk, afflelou.com)
            paese_pdl = norm_dominio(row.get("domain")) in cancello.domini_ammessi
        for attribute, value in (
            ("primary_domain", key.removeprefix("domain:") if key else None),
            ("trade_name", None if nome_pdl else row.get("company_name")),
            ("hq_country", None if paese_pdl else row.get("country")),
            ("lei", row.get("lei")),
        ):
            if value is None:
                continue
            try:
                claims.append(Claim.create(
                    entity_key=entity_key, attribute=attribute, value=value,
                    source="company_domains", source_record_id=domain_id,
                    source_snapshot="postgres:company_domains",
                    status="active" if key else "quarantined",
                    observed_at=row.get("checked_at") or row.get("created_at"),
                    evidence=evidence,
                ))
            except ValueError:
                continue
    return subjects, claims


def _source_subjects(scope: str, sources: dict[str, Iterable[dict[str, Any]]]):
    if scope == "ats-linked":
        return []
    subjects = []
    for name, rows in sources.items():
        for row in rows:
            if name == "pdl":
                record = str(row.get("id") or row.get("dominio"))
                subjects.append(Subject(
                    subject_key=f"pdl:{record}", domain=row.get("dominio"),
                    linkedin=row.get("linkedin_url"), member_key=f"pdl:{record}",
                ))
            elif name == "wikidata":
                qid = str(row.get("wikidata_qid"))
                subjects.append(Subject(
                    subject_key=f"wikidata:{qid}", domain=row.get("website"),
                    wikidata_qid=qid, linkedin=row.get("linkedin_url"),
                    member_key=f"wikidata:{qid}",
                ))
            elif name in {"registry", "gleif"}:
                source = str(row.get("source") or "gleif")
                registry = str(row.get("registro_id") or row.get("lei"))
                key = f"{source}:{row.get('country')}:{registry}"
                registries = ((str(row.get("country")), registry),) if row.get("country") else ()
                if scheda_gleif_bulk(source, row.get("evidence")):
                    registries = ()
                subjects.append(Subject(
                    subject_key=f"registry:{key}", domain=row.get("website"),
                    lei=registry if name == "gleif" else None,
                    registries=registries, member_key=f"registry:{key}",
                ))
            elif name == "bilanci":
                key = f"{row.get('lei')}:{row.get('periodo_fine')}:{row.get('fonte')}"
                subjects.append(Subject(
                    subject_key=f"esef:{key}", domain=row.get("dominio"),
                    lei=row.get("lei"), member_key=f"esef:{key}",
                ))
    return subjects


def _build_data(con, paths: dict[str, str], scope: str, pdl_parquet: str | None):
    union_domains = f"""
        SELECT COALESCE(site_domain, logo_domain) AS raw_domain
          FROM {_csv(paths['ats_companies'])}
        UNION ALL SELECT domain FROM {_csv(paths['company_domains'])}
        UNION ALL SELECT dominio FROM {_csv(paths['aziende_pdl'])}
        UNION ALL SELECT website FROM {_csv(paths['aziende_registro'])}
        UNION ALL SELECT website FROM {_csv(paths['organizations'])}
        UNION ALL SELECT dominio FROM {_csv(paths['bilanci'])}
    """
    create_domain_lookup(con, union_domains)
    con.execute(f"""
        CREATE VIEW ats_norm AS
        SELECT a.*, l.domain_key AS _domain_key, l.evidence AS _domain_evidence
          FROM {_csv(paths['ats_companies'])} a
          LEFT JOIN domain_lookup l
            ON l.raw_domain = COALESCE(a.site_domain, a.logo_domain)
    """)
    con.execute("""
        CREATE TABLE target_domains AS
        SELECT DISTINCT replace(_domain_key, 'domain:', '') AS domain
          FROM ats_norm WHERE _domain_key IS NOT NULL
    """)

    registries_by_company: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for row in iter_snapshot_rows(con, paths["aziende_registro"]):
        if row.get("company_id") and row.get("country") and row.get("registro_id"):
            # la scheda gleif:bulk ha registro_id = LEI: chiave forte 'lei:'
            # sola, mai 'registry:<cc>:<id>' (scheda_gleif_bulk)
            if scheda_gleif_bulk(row.get("source"), row.get("evidence")):
                continue
            registries_by_company[str(row["company_id"])].append((
                str(row["country"]), str(row["registro_id"]),
            ))
    subjects = []
    for row in iter_snapshot_rows(con, paths["ats_companies"]):
        subject = subjects_from_ats_rows([row])[0]
        subjects.append(replace(
            subject, registries=tuple(registries_by_company.get(str(row["company_id"]), ())),
        ))

    gate_path = paths.get("pdl_match_candidates")
    cancello = CancelloPdl.da_righe(
        list(iter_snapshot_rows(con, gate_path)) if gate_path else [],
        presente=gate_path is not None,
        domini_con_paese_pdl=domini_con_paese_pdl_da_csv(con, paths["aziende_pdl"]),
    )
    linked_domain = "lookup.domain_key IN (SELECT 'domain:' || domain FROM target_domains)"
    linked_lei = "source.lei IN (SELECT lei FROM ats_norm WHERE lei IS NOT NULL)"
    domain_where = f"WHERE ({linked_domain}) OR ({linked_lei})" if scope == "ats-linked" else ""
    domain_rows = _joined_rows(
        con, paths["company_domains"], "source.domain", where=domain_where,
        extra_select=", pdl.nome AS _pdl_nome, pdl.paese AS _pdl_paese",
        extra_join=(
            f"LEFT JOIN (SELECT dl.domain_key, p.* FROM {_csv(paths['aziende_pdl'])} p "
            "JOIN domain_lookup dl ON dl.raw_domain = p.dominio) pdl "
            "ON pdl.domain_key = lookup.domain_key"
        ),
    )
    domain_subjects, domain_claims = _company_domain_inputs(domain_rows, cancello=cancello)
    subjects.extend(domain_subjects)

    ats_rows = _joined_rows(
        con, paths["ats_companies"], "COALESCE(source.site_domain, source.logo_domain)",
    )
    claims_count = stream_claims_to_duckdb(
        con, ats_rows,
        lambda batch: claims_from_ats(batch, "postgres:ats_companies", cancello=cancello),
        "company_claims",
    )
    claims_count += append_claims_to_duckdb(con, domain_claims, "company_claims")

    registry_stream = _joined_rows(con, paths["aziende_registro"], "source.website")
    claims_count += stream_claims_to_duckdb(
        con, (row for row in registry_stream if row.get("source") != "gleif"),
        lambda batch: claims_from_registry(batch, "postgres:aziende_registro"),
        "company_claims", create=False,
    )
    registry_stream = _joined_rows(con, paths["aziende_registro"], "source.website")
    claims_count += stream_claims_to_duckdb(
        con, (row for row in registry_stream if row.get("source") == "gleif"),
        lambda batch: claims_from_gleif(batch, "postgres:gleif"),
        "company_claims", create=False,
    )
    wikidata_where = f"WHERE {linked_domain}" if scope == "ats-linked" else ""
    wikidata_rows = _joined_rows(
        con, paths["organizations"], "source.website", where=wikidata_where,
    )
    claims_count += stream_claims_to_duckdb(
        con, wikidata_rows,
        lambda batch: claims_from_wikidata(batch, "postgres:organizations"),
        "company_claims", create=False,
    )
    bilanci_where = (
        f"WHERE ({linked_domain}) OR ({linked_lei})" if scope == "ats-linked" else ""
    )
    bilanci_rows = _joined_rows(
        con, paths["bilanci"], "source.dominio", where=bilanci_where,
    )
    claims_count += stream_claims_to_duckdb(
        con, bilanci_rows,
        lambda batch: claims_from_bilanci(batch, "postgres:bilanci"),
        "company_claims", create=False,
    )
    if pdl_parquet:
        claims_count += load_pdl_parquet(
            con, pdl_parquet, snapshot=pdl_parquet,
            target_domains_table="target_domains" if scope == "ats-linked" else None,
            output_table="company_claims", create_output=False,
            cancello=cancello,
        )

    pdl_where = f"WHERE {linked_domain}" if scope == "ats-linked" else ""
    extra_sources = {
        "pdl": (
            row for row in _joined_rows(con, paths["aziende_pdl"], "source.dominio", where=pdl_where)
            if cancello is not None and row.get("dominio") in cancello.domini_ammessi
        ),
        "wikidata": _joined_rows(
            con, paths["organizations"], "source.website", where=wikidata_where,
        ),
        "registry": _joined_rows(con, paths["aziende_registro"], "source.website"),
        "bilanci": _joined_rows(con, paths["bilanci"], "source.dominio", where=bilanci_where),
    }
    subjects.extend(_source_subjects(scope, extra_sources))
    source_counts = con.execute(
        "SELECT source, count(*) FROM company_claims GROUP BY source ORDER BY source"
    ).fetchall()
    return {
        "subjects": subjects,
        "claims_count": claims_count,
        "source_claims": dict(source_counts),
        "tenant_count": con.execute("SELECT count(*) FROM ats_norm").fetchone()[0],
        "ats_iter": lambda: iter_snapshot_rows(con, paths["ats_companies"]),
        "vendibili_iter": lambda: iter_snapshot_rows(con, paths["aziende_vendibili"]),
        "dettagli_iter": lambda: iter_snapshot_rows(con, paths["aziende_dettagli"]),
        "paths": paths,
        "pdl_gate": cancello.riepilogo(),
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
    return str(value)[:200]


def _diff(rows, projection: str, field_map: dict[str, str], members, golden):
    by_ats = {
        str(member["ats_company_id"]): member["golden_id"]
        for member in members
        if member.get("ats_company_id") and member.get("link_status") == "active"
    }
    golden_by_id = {str(row["golden_id"]): row for row in golden}
    fields = {
        field: {"compared": 0, "matches": 0, "different": 0,
                "missing_legacy": 0, "missing_shadow": 0}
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
                        "legacy": _safe(before), "shadow": _safe(after),
                    })
    return {"linked": linked, "fields": fields, "top_differences": differences}


def make_report(build, data, *, dry_run: bool, writes, pdl_parquet: str | None,
                scope: str, duckdb_settings: dict[str, Any],
                wikidata_merge: dict[str, Any] | None = None,
                pdl_merge: dict[str, Any] | None = None):
    golden = list(build.golden)
    active = [row for row in golden if row["status"] == "active"]
    quarantined = [row for row in golden if row["status"] == "quarantined"]
    golden_total = len(active) + len(quarantined)
    tenants = data["tenant_count"]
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
    ingresso = {
        "ats_companies": tenants, "claims": data["claims_count"],
        "claims_by_source": data["source_claims"],
        "pdl_parquet": pdl_parquet, "scope": scope,
    }
    if data.get("pdl_gate") is not None:
        ingresso["pdl_gate"] = data["pdl_gate"]
    if pdl_merge is not None:
        ingresso["pdl_merge"] = pdl_merge
    if wikidata_merge is not None:
        ingresso["wikidata_merge"] = wikidata_merge
    return {
        "report_version": "1.2.0",
        "dry_run": dry_run,
        "input": ingresso,
        "golden": {
            "total": golden_total, "active": len(active), "quarantined": len(quarantined),
            "merged": sum(row["status"] == "merged" for row in golden),
            "multi_tenant_entities": sum(count > 1 for count in ats_memberships.values()),
            "compression_ratio": round(tenants / golden_total, 4) if golden_total else 0.0,
        },
        "domain_policies": {
            "blocked": len(blocked),
            "top10": [
                {"domain": policy["domain"], "policy": policy["policy"],
                 "reason": policy["reason"], "evidence": json.loads(policy["evidence"])}
                for policy in blocked[:10]
            ],
        },
        "coverage": coverage,
        "legacy_diff": {
            "ats_companies": _diff(data["ats_iter"](), "ats_companies", {
                "primary_domain": "site_domain", "trade_name": "company_name",
                "hq_country": "country", "industry": "industry",
                "headcount": "employees_wd", "founded_date": "pdl_founded",
                "linkedin_url": "linkedin_url", "lei": "lei", "logo_url": "logo_url",
            }, build.members, golden),
            "aziende_vendibili": _diff(data["vendibili_iter"](), "aziende_vendibili", {
                "primary_domain": "dominio", "trade_name": "nome",
                "hq_country": "paese", "industry": "settore",
                "headcount": "dipendenti", "lei": "lei",
            }, build.members, golden),
            "aziende_dettagli": _diff(data["dettagli_iter"](), "aziende_dettagli", {
                "legal_name": "legal_name", "hq_country": "hq_country",
                "hq_city": "hq_city", "founded_date": "founded",
                "description": "description",
            }, build.members, golden),
        },
        "duckdb": duckdb_settings,
        "writes": writes,
    }


def _export_claims_csv(con, path: Path) -> str:
    escaped = str(path).replace("'", "''")
    con.execute(f"""
        COPY (
          SELECT {', '.join(CLAIM_COLUMNS)} FROM company_claims
          QUALIFY row_number() OVER (
            PARTITION BY entity_key, attribute, source, source_record_id, value_hash
            ORDER BY observed_at DESC NULLS LAST, claim_id
          ) = 1
          ORDER BY entity_key, attribute, source, source_record_id, value_hash
        ) TO '{escaped}' (FORMAT CSV, HEADER)
    """)
    return str(path)


def run_shadow_python(
    ats_dsn: str, *, pdl_parquet: str | None = None, dry_run: bool = False,
    scope: str = "ats-linked", duckdb_memory_limit: str = "2GB",
    duckdb_threads: int = 4, duckdb_temp_dir: str | None = None,
    duckdb_max_temp_size: str = "10GB",
) -> dict[str, Any]:
    if scope not in {"ats-linked", "all"}:
        raise ValueError("scope deve essere ats-linked o all")
    with tempfile.TemporaryDirectory(prefix="nivult-wp12-", dir=duckdb_temp_dir) as work:
        root = Path(work)
        paths = extract_postgres_to_disk(ats_dsn, root / "snapshots")
        config = DuckDBConfig(
            memory_limit=duckdb_memory_limit, threads=duckdb_threads,
            temp_dir=str(root / "duckdb-temp"), max_temp_size=duckdb_max_temp_size,
        )
        with duckdb.connect(str(root / "shadow.duckdb")) as con:
            settings = configure_duckdb(con, config)
            data = _build_data(con, paths, scope, pdl_parquet)
            resolution = resolve_subjects(data["subjects"])
            wikidata_merge_stats = None
            pdl_merge_stats = None
            extra_keys: dict[str, tuple[str, ...]] = {}
            if "wikidata_merge_values" in paths:
                wd_keys, wikidata_merge_stats = integra_wikidata_merge_nel_build(
                    con, paths["wikidata_merge_values"], resolution.entities,
                )
                for gid, keys in wd_keys.items():
                    extra_keys[gid] = extra_keys.get(gid, ()) + keys
            pdl_keys, pdl_merge_stats = integra_pdl_merge_nel_build(
                con, paths.get("pdl_match_candidates"), paths["aziende_pdl"],
                resolution.entities,
            )
            for gid, keys in pdl_keys.items():
                extra_keys[gid] = extra_keys.get(gid, ()) + keys
            if extra_keys:
                resolution = replace(
                    resolution,
                    entities=tuple(
                        replace(
                            e,
                            entity_keys=e.entity_keys + extra_keys[str(e.golden_id)],
                        )
                        if str(e.golden_id) in extra_keys else e
                        for e in resolution.entities
                    ),
                )
            data["claims_count"] = con.execute(
                "SELECT count(*) FROM company_claims"
            ).fetchone()[0]
            data["source_claims"] = dict(con.execute(
                "SELECT source, count(*) FROM company_claims "
                "GROUP BY source ORDER BY source"
            ).fetchall())
            build = GoldenBuilder(con).build(
                [], resolution, claims_table="company_claims",
            )
            claims_csv = _export_claims_csv(con, root / "claims.csv")
            report = make_report(
                build, data, dry_run=dry_run, writes=_EMPTY_WRITES,
                pdl_parquet=pdl_parquet, scope=scope, duckdb_settings=settings,
                wikidata_merge=wikidata_merge_stats, pdl_merge=pdl_merge_stats,
            )
        writes = _EMPTY_WRITES
        if not dry_run:
            with psycopg.connect(ats_dsn, autocommit=True) as conn:
                writes = sync_build(conn, build, claims_csv=claims_csv)
        report["writes"] = writes
        return report


def run_shadow(
    ats_dsn: str, *, pdl_parquet: str | None = None, dry_run: bool = False,
    scope: str = "ats-linked", duckdb_memory_limit: str = "2GB",
    duckdb_threads: int = 4, duckdb_temp_dir: str | None = None,
    duckdb_max_temp_size: str = "10GB", golden_batch_size: int = 50000,
    limit_tenants: int | None = None, log_file: str | None = None,
) -> dict[str, Any]:
    from .company_outcore import run_outcore

    if scope not in {"ats-linked", "all"}:
        raise ValueError("scope deve essere ats-linked o all")
    if duckdb_temp_dir:
        Path(duckdb_temp_dir).mkdir(parents=True, exist_ok=True)
    logger = PhaseLogger(log_file)
    try:
        with tempfile.TemporaryDirectory(prefix="nivult-wp12-", dir=duckdb_temp_dir) as work:
            root = Path(work)
            logger.log("extract", limit_tenants)
            paths = extract_postgres_to_disk(
                ats_dsn, root / "snapshots", limit_tenants=limit_tenants,
            )
            logger.log("extract", limit_tenants)
            config = DuckDBConfig(
                memory_limit=duckdb_memory_limit, threads=duckdb_threads,
                temp_dir=str(root / "duckdb-temp"), max_temp_size=duckdb_max_temp_size,
            )
            report = run_outcore(
                ats_dsn, paths=paths, work=root, pdl_parquet=pdl_parquet,
                dry_run=dry_run, scope=scope, config=config,
                golden_batch_size=golden_batch_size, limit_tenants=limit_tenants,
                log=logger.log,
            )
            logger.log("write", report["input"]["claims"])
            return report
    finally:
        logger.close()


def _json_safe(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (dt.date, dt.datetime, UUID, Path)):
        return value.isoformat() if hasattr(value, "isoformat") else str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _render_report(report: Mapping[str, Any]) -> str:
    return json.dumps(
        _json_safe(report), ensure_ascii=False, sort_keys=True, indent=2,
        allow_nan=False,
    )


def _write_report_atomic(path: str | Path, report: Mapping[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        dir=target.parent, prefix=target.name + ".", suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(_render_report(report) + "\n")
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ats-dsn", default=os.environ.get("ATS_DATABASE_URL"))
    parser.add_argument("--pdl-parquet")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report-json", "--output", dest="output")
    parser.add_argument("--scope", choices=("ats-linked", "all"), default="ats-linked")
    parser.add_argument("--duckdb-memory-limit", default="2GB")
    parser.add_argument("--duckdb-threads", type=int, default=4)
    parser.add_argument("--duckdb-temp-dir")
    parser.add_argument("--duckdb-max-temp-size", default="10GB")
    parser.add_argument("--golden-batch-size", type=int, default=50000)
    parser.add_argument("--limit-tenants", type=int)
    parser.add_argument("--log-file")
    args = parser.parse_args(argv)
    if not args.ats_dsn:
        parser.error("serve --ats-dsn oppure ATS_DATABASE_URL")
    try:
        report = run_shadow(
            args.ats_dsn, pdl_parquet=args.pdl_parquet, dry_run=args.dry_run,
            scope=args.scope, duckdb_memory_limit=args.duckdb_memory_limit,
            duckdb_threads=args.duckdb_threads, duckdb_temp_dir=args.duckdb_temp_dir,
            duckdb_max_temp_size=args.duckdb_max_temp_size,
            golden_batch_size=args.golden_batch_size,
            limit_tenants=args.limit_tenants, log_file=args.log_file,
        )
        rendered = _render_report(report)
        if args.output:
            _write_report_atomic(args.output, report)
            _safe_stream_write(
                sys.stdout,
                f"Shadow {'dry-run' if args.dry_run else 'run'} completato: "
                f"{report['input']['ats_companies']} tenant, "
                f"{report['input']['claims']} claims, report={args.output}\n",
            )
        else:
            _safe_stream_write(sys.stdout, rendered + "\n")
        return 0
    except Exception:  # noqa: BLE001 -- la CLI deve sempre emettere il traceback completo
        _safe_stream_write(sys.stderr, traceback.format_exc() + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
