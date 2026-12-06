"""Claim aziendali tipizzate e connettori a snapshot locali."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .company_resolution import (
    domain_key,
    linkedin_url,
    normalize_lei,
    normalize_linkedin_slug,
    normalize_registry_id,
    normalize_wikidata_qid,
    stable_uuid,
)

NORMALIZATION_VERSION = "1.2.0"
UTC = dt.UTC

SURVIVORSHIP: dict[str, tuple[str, ...]] = {
    "primary_domain": ("ats", "site", "gleif", "registry", "wikidata", "pdl"),
    "trade_name": ("ats", "site", "pdl", "wikidata", "registry"),
    "legal_name": ("gleif", "registry", "esef", "wikidata", "pdl", "ats"),
    "hq_country": ("gleif", "registry", "pdl", "site", "ats", "jobs"),
    "hq_region": ("gleif", "registry", "pdl", "site", "ats", "jobs"),
    "hq_city": ("gleif", "registry", "pdl", "site", "ats", "jobs"),
    "industry": ("registry", "wikidata", "site", "pdl", "jobs"),
    "headcount": ("esef", "wikidata", "site", "pdl", "registry", "ats", "jobs"),
    "size_range": ("esef", "wikidata", "site", "pdl", "registry", "ats", "jobs"),
    "founded_date": ("registry", "gleif", "wikidata", "pdl", "site", "ats"),
    "description": ("ats", "site", "wikidata", "jobs"),
    "linkedin_url": ("site", "ats", "pdl", "wikidata"),
    "lei": ("gleif", "esef", "registry", "wikidata", "ats"),
    "logo_url": ("ats", "site", "wikidata", "brandfetch", "favicon"),
    "wikidata_qid": ("wikidata", "ats"),
    "registry_key": ("registry", "gleif", "ats"),
}
VERIFICATION_RANK = {
    "rejected": -1,
    "unverified": 10,
    "source_verified": 60,
    "domain_verified": 70,
    "registry_verified": 80,
    "steward": 100,
}
_REGISTRY_SOURCES = {
    "registry", "sirene", "brreg", "prh", "cvr", "companies_house", "ares",
    "rpo", "kbo", "corporations_canada", "abn_lookup", "borme_openmercantil",
    "finapu", "edgar",
}
CLAIM_COLUMNS = (
    "claim_id", "entity_key", "attribute", "value_type", "value_json",
    "value_text", "value_num", "value_date", "value_bool", "source",
    "source_record_id", "source_snapshot", "status", "verification", "priority",
    "confidence", "completeness", "observed_at", "ingested_at",
    "normalization_version", "value_hash", "evidence",
)


def source_family(source: str) -> str:
    normalized = source.strip().lower()
    if normalized in _REGISTRY_SOURCES:
        return "registry"
    if normalized in {"bilanci", "xbrl"}:
        return "esef"
    if normalized in {"company_site", "scheda_sito"}:
        return "site"
    if normalized in {"job_mix", "annunci", "offerte"}:
        return "jobs"
    if normalized.startswith("ats") or normalized in {
        "greenhouse", "smartrecruiters", "lever", "ashby", "workday", "recruitee",
    }:
        return "ats"
    return normalized


def priority_for(attribute: str, source: str) -> int:
    family = source_family(source)
    if family == "steward":
        return 32767
    try:
        return 1000 - SURVIVORSHIP[attribute].index(family) * 10
    except (KeyError, ValueError):
        return 0


def default_verification(source: str) -> str:
    family = source_family(source)
    if family == "steward":
        return "steward"
    if family in {"gleif", "registry"}:
        return "registry_verified"
    if family in {"site", "ats"}:
        return "domain_verified"
    return "source_verified"


def _utc(value: Any) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        result = value
    elif isinstance(value, dt.date):
        result = dt.datetime.combine(value, dt.time())
    elif isinstance(value, str):
        result = dt.datetime.fromisoformat(value)
    else:
        raise TypeError(f"observed_at non valido: {value!r}")
    return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _normalize_value(attribute: str, value: Any) -> tuple[str, Any, dict[str, Any]]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return "null", None, {}
    if attribute == "founded_date":
        if isinstance(value, int) or (isinstance(value, str) and re.fullmatch(r"\d{4}", value.strip())):
            year = int(value)
            parsed = dt.date(year, 1, 1)
        elif isinstance(value, dt.datetime):
            parsed = value.date()
        elif isinstance(value, dt.date):
            parsed = value
        elif isinstance(value, str):
            parsed = dt.date.fromisoformat(value.strip()[:10])
        else:
            raise TypeError(f"founded_date non valida: {value!r}")
        return "date", parsed.isoformat(), {"date": parsed}
    if attribute == "headcount":
        if isinstance(value, bool):
            raise TypeError("headcount booleano")
        number = int(value)
        if number < 0:
            raise ValueError("headcount negativo")
        return "number", number, {"number": number}
    if attribute == "primary_domain":
        key, evidence = domain_key(value)
        if not key:
            raise ValueError(f"dominio rifiutato: {evidence}")
        return "text", key.removeprefix("domain:"), {"text": key.removeprefix("domain:")}
    if attribute == "lei":
        lei = normalize_lei(value)
        if not lei:
            raise ValueError("LEI non valido")
        return "text", lei, {"text": lei}
    if attribute == "wikidata_qid":
        qid = normalize_wikidata_qid(value)
        if not qid:
            raise ValueError("QID non valido")
        return "text", qid, {"text": qid}
    if attribute == "linkedin_url":
        slug = normalize_linkedin_slug(value)
        if not slug:
            raise ValueError("LinkedIn company URL non valido")
        normalized = linkedin_url(slug)
        return "text", normalized, {"text": normalized}
    if isinstance(value, bool):
        return "boolean", value, {"boolean": value}
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return "number", value, {"number": value}
    if isinstance(value, dt.datetime):
        return "date", value.date().isoformat(), {"date": value.date()}
    if isinstance(value, dt.date):
        return "date", value.isoformat(), {"date": value}
    if isinstance(value, (dict, list)):
        return "json", value, {"json": value}
    text = str(value).strip()
    if not text:
        return "null", None, {}
    return "text", text, {"text": text}


@dataclass(frozen=True, slots=True)
class Claim:
    claim_id: str
    entity_key: str
    attribute: str
    value_type: str
    value_json: str | None
    value_text: str | None
    value_num: Any
    value_date: dt.date | None
    value_bool: bool | None
    source: str
    source_record_id: str
    source_snapshot: str | None
    status: str
    verification: str
    priority: int
    confidence: float
    completeness: int
    observed_at: dt.datetime | None
    ingested_at: dt.datetime
    normalization_version: str
    value_hash: str
    evidence: str

    @classmethod
    def create(
        cls,
        *,
        entity_key: str,
        attribute: str,
        value: Any,
        source: str,
        source_record_id: str,
        source_snapshot: str | None = None,
        status: str = "active",
        verification: str | None = None,
        priority: int | None = None,
        confidence: float = 0.0,
        completeness: int = 100,
        observed_at: Any = None,
        ingested_at: Any = None,
        normalization_version: str = NORMALIZATION_VERSION,
        evidence: Mapping[str, Any] | None = None,
    ) -> Claim:
        value_type, json_value, typed = _normalize_value(attribute, value)
        value_hash = hashlib.sha256(
            _canonical_json({"type": value_type, "value": json_value}).encode()
        ).hexdigest()
        return cls(
            claim_id=stable_uuid(
                "claim", entity_key, attribute, source, source_record_id, value_hash,
            ),
            entity_key=entity_key,
            attribute=attribute,
            value_type=value_type,
            value_json=None if value_type == "null" else _canonical_json(json_value),
            value_text=typed.get("text"),
            value_num=typed.get("number"),
            value_date=typed.get("date"),
            value_bool=typed.get("boolean"),
            source=source,
            source_record_id=source_record_id,
            source_snapshot=source_snapshot,
            status=status,
            verification=verification or default_verification(source),
            priority=priority_for(attribute, source) if priority is None else priority,
            confidence=confidence,
            completeness=completeness,
            observed_at=_utc(observed_at),
            ingested_at=_utc(ingested_at) or dt.datetime.now(UTC),
            normalization_version=normalization_version,
            value_hash=value_hash,
            evidence=_canonical_json(dict(evidence or {})),
        )

    def to_row(self) -> dict[str, Any]:
        return {column: getattr(self, column) for column in CLAIM_COLUMNS}


def claims_to_duckdb(
    con,
    claims: Iterable[Claim | Mapping[str, Any]],
    table: str = "company_claims",
    *,
    temporary: bool = True,
) -> int:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        raise ValueError("nome tabella DuckDB non valido")
    rows = [claim.to_row() if isinstance(claim, Claim) else dict(claim) for claim in claims]
    for row in rows:
        for column in ("observed_at", "ingested_at"):
            value = row.get(column)
            if isinstance(value, dt.datetime) and value.tzinfo is not None:
                row[column] = value.astimezone(UTC).replace(tzinfo=None)
    con.execute(f"""
        CREATE {'TEMP' if temporary else ''} TABLE {table} (
            claim_id UUID, entity_key VARCHAR, attribute VARCHAR, value_type VARCHAR,
            value_json JSON, value_text VARCHAR, value_num DOUBLE, value_date DATE,
            value_bool BOOLEAN, source VARCHAR, source_record_id VARCHAR,
            source_snapshot VARCHAR, status VARCHAR, verification VARCHAR,
            priority SMALLINT, confidence REAL, completeness SMALLINT,
            observed_at TIMESTAMP, ingested_at TIMESTAMP,
            normalization_version VARCHAR, value_hash VARCHAR, evidence JSON
        )
    """)
    if rows:
        placeholders = ", ".join("?" for _ in CLAIM_COLUMNS)
        con.executemany(
            f"INSERT INTO {table} ({', '.join(CLAIM_COLUMNS)}) VALUES ({placeholders})",
            [[row.get(column) for column in CLAIM_COLUMNS] for row in rows],
        )
    return len(rows)


def read_snapshot_rows(con, path: str | Path) -> list[dict[str, Any]]:
    snapshot = Path(path)
    if not snapshot.is_file():
        raise FileNotFoundError(snapshot)
    name = snapshot.name.lower()
    if name.endswith(".parquet"):
        relation = "read_parquet(?)"
    elif name.endswith((".csv", ".csv.gz", ".tsv", ".tsv.gz")):
        relation = "read_csv(?, header=true)"
    elif name.endswith((".jsonl", ".ndjson", ".jsonl.gz", ".ndjson.gz")):
        relation = "read_json(?, format='newline_delimited')"
    else:
        raise ValueError(f"formato snapshot non supportato: {snapshot}")
    cursor = con.execute(f"SELECT * FROM {relation}", [str(snapshot)])
    columns = [item[0] for item in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def _observed(row: Mapping[str, Any]) -> Any:
    for key in ("observed_at", "fetched_at", "aggiornato", "updated_at", "checked_at"):
        if row.get(key) is not None:
            return row[key]
    return None


def _record_id(row: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        if row.get(key) not in (None, ""):
            return str(row[key])
    canonical = _canonical_json({key: str(value) for key, value in sorted(row.items())})
    return stable_uuid("source-record", canonical)


def _emit(
    output: list[Claim],
    *,
    entity_key: str,
    source: str,
    record_id: str,
    snapshot: str | None,
    status: str,
    evidence: dict[str, Any],
    row: Mapping[str, Any],
    values: Iterable[tuple[str, Any, Mapping[str, Any] | None]],
) -> None:
    for attribute, value, extra in values:
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        try:
            output.append(Claim.create(
                entity_key=entity_key,
                attribute=attribute,
                value=value,
                source=source,
                source_record_id=record_id,
                source_snapshot=snapshot,
                status=status,
                observed_at=_observed(row),
                evidence={**evidence, **dict(extra or {})},
            ))
        except (TypeError, ValueError):
            continue


def claims_from_pdl(
    rows: Iterable[Mapping[str, Any]], snapshot: str | None = None,
) -> list[Claim]:
    output = []
    for row in rows:
        record_id = _record_id(row, "pdl_id", "id")
        raw_domain = row.get("dominio") or row.get("website") or row.get("sito")
        key, evidence = domain_key(raw_domain)
        status = "active" if key else "quarantined"
        entity_key = key or f"pdl:{record_id}"
        domain = entity_key.removeprefix("domain:") if key else None
        _emit(
            output,
            entity_key=entity_key,
            source="pdl",
            record_id=record_id,
            snapshot=snapshot,
            status=status,
            evidence=evidence,
            row=row,
            values=(
                ("primary_domain", domain, None),
                ("trade_name", row.get("nome") or row.get("name"), None),
                ("founded_date", row.get("fondata") or row.get("founded"), {"precision": "year"}),
                ("size_range", row.get("fascia") or row.get("size"), {"scope": "group"}),
                ("hq_city", row.get("localita") or row.get("locality"), None),
                ("hq_region", row.get("regione") or row.get("region"), None),
                ("hq_country", row.get("paese") or row.get("country") or row.get("paese_nome"), None),
                ("industry", row.get("settore") or row.get("industry"), None),
                ("linkedin_url", row.get("linkedin_url"), None),
            ),
        )
    return output


def claims_from_gleif(
    rows: Iterable[Mapping[str, Any]], snapshot: str | None = None,
) -> list[Claim]:
    output = []
    for row in rows:
        record_id = _record_id(row, "lei", "registro_id")
        lei = normalize_lei(record_id)
        raw_domain = row.get("website") or row.get("dominio")
        d_key, domain_evidence = domain_key(raw_domain) if raw_domain else (None, {})
        entity_key = d_key or (f"lei:{lei}" if lei else f"gleif:{record_id}")
        domain = d_key.removeprefix("domain:") if d_key else None
        _emit(
            output,
            entity_key=entity_key,
            source="gleif",
            record_id=record_id,
            snapshot=snapshot,
            status="active" if lei else "quarantined",
            evidence=domain_evidence,
            row=row,
            values=(
                ("lei", record_id, None),
                ("primary_domain", domain, None),
                ("legal_name", row.get("legal_name") or row.get("legalName"), None),
                ("hq_country", row.get("country") or row.get("hq_country"), None),
                ("hq_region", row.get("region") or row.get("hq_region"), None),
                ("hq_city", row.get("city") or row.get("hq_city"), None),
                ("founded_date", row.get("founded") or row.get("creationDate"), {"precision": "day"}),
            ),
        )
    return output


def claims_from_wikidata(
    rows: Iterable[Mapping[str, Any]], snapshot: str | None = None,
) -> list[Claim]:
    output = []
    for row in rows:
        record_id = _record_id(row, "wikidata_qid", "wikidata_id", "qid")
        qid = normalize_wikidata_qid(record_id)
        raw_domain = row.get("website") or row.get("dominio")
        d_key, domain_evidence = domain_key(raw_domain) if raw_domain else (None, {})
        entity_key = d_key or (f"wikidata:{qid}" if qid else f"wikidata-invalid:{record_id}")
        domain = d_key.removeprefix("domain:") if d_key else None
        _emit(
            output,
            entity_key=entity_key,
            source="wikidata",
            record_id=record_id,
            snapshot=snapshot,
            status="active" if qid else "quarantined",
            evidence=domain_evidence,
            row=row,
            values=(
                ("wikidata_qid", record_id, None),
                ("primary_domain", domain, None),
                ("trade_name", row.get("name") or row.get("label"), None),
                ("industry", row.get("industry"), None),
                ("headcount", row.get("employees") or row.get("headcount"), {"scope": "group"}),
                ("hq_country", row.get("country"), None),
                ("founded_date", row.get("founded") or row.get("inception"), None),
                ("linkedin_url", row.get("linkedin_url"), None),
                ("logo_url", row.get("logo_url"), None),
            ),
        )
    return output


def claims_from_registry(
    rows: Iterable[Mapping[str, Any]], snapshot: str | None = None,
) -> list[Claim]:
    output = []
    for row in rows:
        source = str(row.get("source") or row.get("fonte") or "registry")
        normalized = normalize_registry_id(row.get("country") or row.get("registry_country"), row.get("registro_id") or row.get("registry_id"))
        raw_domain = row.get("website") or row.get("dominio")
        d_key, domain_evidence = domain_key(raw_domain) if raw_domain else (None, {})
        registry_key = (
            f"registry:{normalized[0]}:{normalized[1]}" if normalized else None
        )
        fallback = registry_key or f"registry-invalid:{_record_id(row, 'registro_id', 'registry_id')}"
        entity_key = d_key or fallback
        registry_value = f"{normalized[0]}:{normalized[1]}" if normalized else None
        record_id = f"{source}:{_record_id(row, 'registro_id', 'registry_id')}"
        _emit(
            output,
            entity_key=entity_key,
            source=source,
            record_id=record_id,
            snapshot=snapshot,
            status="active" if normalized else "quarantined",
            evidence=domain_evidence,
            row=row,
            values=(
                ("registry_key", registry_value, None),
                ("primary_domain", d_key.removeprefix("domain:") if d_key else None, None),
                ("legal_name", row.get("legal_name"), None),
                ("hq_country", row.get("country") or row.get("hq_country"), None),
                ("hq_region", row.get("region") or row.get("hq_region"), None),
                ("hq_city", row.get("city") or row.get("hq_city"), None),
                ("industry", row.get("industry") or row.get("settore"), None),
                ("headcount", row.get("employees") or row.get("employees_reg"), {"scope": "legal_entity"}),
                ("size_range", row.get("size_range") or row.get("employees_reg_band"), {"scope": "legal_entity"}),
                ("founded_date", row.get("founded"), {"precision": "day"}),
            ),
        )
    return output


def claims_from_ats(
    rows: Iterable[Mapping[str, Any]], snapshot: str | None = None,
) -> list[Claim]:
    output = []
    for row in rows:
        company_id = _record_id(row, "company_id", "id")
        platform = str(row.get("platform_id") or "ats")
        slug = str(row.get("slug") or company_id)
        raw_domain = row.get("site_domain") or row.get("logo_domain")
        d_key, domain_evidence = domain_key(raw_domain) if raw_domain else (None, {})
        lei = normalize_lei(row.get("lei")) if row.get("lei") else None
        entity_key = d_key or (f"lei:{lei}" if lei else f"tenant:{platform}:{slug}")
        domain = d_key.removeprefix("domain:") if d_key else None
        common = {
            "entity_key": entity_key,
            "record_id": company_id,
            "snapshot": snapshot,
            "status": "active",
            "evidence": domain_evidence,
            "row": row,
        }
        _emit(
            output,
            source="ats",
            **common,
            values=(
                ("primary_domain", domain, None),
                ("trade_name", row.get("company_name"), None),
                ("hq_country", row.get("country"), None),
                ("lei", row.get("lei"), None),
                ("wikidata_qid", row.get("wikidata_qid"), None),
                ("linkedin_url", row.get("linkedin_url"), None),
                ("logo_url", row.get("logo_url"), None),
            ),
        )
        _emit(
            output,
            source="site",
            **common,
            values=(
                ("industry", row.get("industry_site"), None),
                ("headcount", row.get("employees_site"), {"scope": "group"}),
                ("description", row.get("site_description"), None),
            ),
        )
    return output


def load_pdl_parquet(con, path: str | Path, snapshot: str | None = None) -> list[Claim]:
    return claims_from_pdl(read_snapshot_rows(con, path), snapshot)


def load_gleif_snapshot(con, path: str | Path, snapshot: str | None = None) -> list[Claim]:
    return claims_from_gleif(read_snapshot_rows(con, path), snapshot)


def load_wikidata_snapshot(con, path: str | Path, snapshot: str | None = None) -> list[Claim]:
    return claims_from_wikidata(read_snapshot_rows(con, path), snapshot)


def load_registry_snapshot(con, path: str | Path, snapshot: str | None = None) -> list[Claim]:
    return claims_from_registry(read_snapshot_rows(con, path), snapshot)


def load_ats_snapshot(con, path: str | Path, snapshot: str | None = None) -> list[Claim]:
    return claims_from_ats(read_snapshot_rows(con, path), snapshot)
