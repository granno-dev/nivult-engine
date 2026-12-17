"""Claim aziendali tipizzate e connettori a snapshot locali."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .company_names import nome_valido
from .company_resolution import (
    PDL_MERGE_MARKER,
    WIKIDATA_MERGE_MARKER,
    WIKIDATA_MERGE_PREFIX,
    domain_key,
    linkedin_url,
    normalize_lei,
    normalize_linkedin_slug,
    normalize_registry_id,
    normalize_wikidata_qid,
    pdl_merge_entity_key,
    pdl_merge_entity_links,
    stable_uuid,
    wikidata_merge_entity_key,
    wikidata_merge_entity_links,
)
from .pdl_gate import (
    FONTE_PDL,
    FONTE_PDL_LEGACY,
    CancelloPdl,
    norm_dominio,
    parse_bool,
)

NORMALIZATION_VERSION = "1.2.0"
UTC = dt.UTC

SURVIVORSHIP: dict[str, tuple[str, ...]] = {
    "primary_domain": ("ats", "site", "gleif", "registry", "wikidata", "pdl"),
    "trade_name": ("ats", "site", "pdl", "wikidata", "registry"),
    "legal_name": ("gleif", "registry", "esef", "wikidata", "pdl", "ats"),
    # hq_country (13/12/2026): entra `wikidata` (P17 del item, ISO via P297)
    # dopo gleif/registry — le fonti di registro restano autoritative per la
    # sede legale — e prima di pdl/site/ats/jobs: priorita' 980, la stessa
    # fascia di founded_date, dove wikidata sta pure dopo le fonti di
    # registro. Prima il campo era SENZA wikidata: priorità 0, mai vincente
    # (prova a secco 12/12: 6 casi su 902 con hq_country vuoto che P17
    # riempirebbe). Coerente con l'export: la scheda (aziende_dettagli) non
    # usa wikidata per hq, quindi il grafo puo' vincere SOLO dove la scheda
    # non ha scritto nulla — mai una sovrascrittura di export.
    "hq_country": ("gleif", "registry", "wikidata", "pdl", "site", "ats", "jobs"),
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

# Soglia di «dato recente» per il claim headcount da Wikidata (decisione
# Giuseppe 13/12/2026): il claim P1128 si genera SOLO se l'anno P585
# (dipendenti_anno) e' > ANNO_LIMITE_WD, cioe' 2024 o piu' recente; anno
# assente o <= 2023 -> nessun claim. Stessa soglia di
# `ANNO_LIMITE_WD` in aziende_dettagli.dipendenti(), estesa ora anche al
# grafo Golden (prima il limite valeva solo per l'export legacy).
ANNO_LIMITE_WD = 2023
# Fonti (family) di hq_country che Wikidata non contraddice MAI
# (decisione Giuseppe 13/12/2026): se nel build il Golden ha gia' un claim
# hq_country attivo di questa family con valore DIVERSO (o piu' claim
# discordi fra loro), il claim `wikidata` NON si emette; se il valore
# coincide, il claim Wikidata si emette (le due fonti concordano).
# Meccanismo minimo: nessun cambio di SURVIVORSHIP (effetto globale su
# tutti i Golden), solo soppressione del claim del merge Wikidata, quindi
# fuori dai Golden del piano i cambi restano ZERO per costruzione.
HQ_COUNTRY_SOVRASCRITTURA_VIETATA = frozenset({"esef"})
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
PDL_COLUMNS = (
    "id", "nome", "fondata", "fascia", "localita", "regione", "paese",
    "paese_nome", "settore", "linkedin_url", "dominio", "observed_at",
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


def _normalize_value(attribute: str, value: Any, *,
                     platform_id: str | None = None,
                     slug: str | None = None) -> tuple[str, Any, dict[str, Any]]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return "null", None, {}
    if attribute == "founded_date":
        if isinstance(value, int) or (
            isinstance(value, str) and re.fullmatch(r"\d{4}", value.strip())
        ):
            parsed = dt.date(int(value), 1, 1)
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
    if attribute in {"trade_name", "legal_name"}:
        text = str(value).strip()
        if not nome_valido(text, platform_id, slug):
            raise ValueError(f"nome datore non valido ({attribute}): {text[:60]!r}")
        return "text", text, {"text": text}
    if attribute == "primary_domain":
        key, evidence = domain_key(value)
        if not key:
            raise ValueError(f"dominio rifiutato: {evidence}")
        domain = key.removeprefix("domain:")
        return "text", domain, {"text": domain}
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
    return ("text", text, {"text": text}) if text else ("null", None, {})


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
    def create(cls, *, entity_key: str, attribute: str, value: Any, source: str,
               source_record_id: str, source_snapshot: str | None = None,
               status: str = "active", verification: str | None = None,
               priority: int | None = None, confidence: float = 0.0,
               completeness: int = 100, observed_at: Any = None,
               ingested_at: Any = None, normalization_version: str = NORMALIZATION_VERSION,
               evidence: Mapping[str, Any] | None = None,
               platform_id: str | None = None,
               slug: str | None = None) -> Claim:
        value_type, json_value, typed = _normalize_value(
            attribute, value, platform_id=platform_id, slug=slug)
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


def _identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError(f"identificatore DuckDB non valido: {value}")
    return value


def create_claims_table(con, table: str = "company_claims", *, temporary: bool = True) -> None:
    _identifier(table)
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


def append_claims_to_duckdb(
    con, claims: Iterable[Claim | Mapping[str, Any]], table: str = "company_claims",
) -> int:
    _identifier(table)
    rows = [claim.to_row() if isinstance(claim, Claim) else dict(claim) for claim in claims]
    for row in rows:
        for column in ("observed_at", "ingested_at"):
            value = row.get(column)
            if isinstance(value, dt.datetime) and value.tzinfo is not None:
                row[column] = value.astimezone(UTC).replace(tzinfo=None)
    if rows:
        placeholders = ", ".join("?" for _ in CLAIM_COLUMNS)
        con.executemany(
            f"INSERT INTO {table} ({', '.join(CLAIM_COLUMNS)}) VALUES ({placeholders})",
            [[row.get(column) for column in CLAIM_COLUMNS] for row in rows],
        )
    return len(rows)


def claims_to_duckdb(
    con, claims: Iterable[Claim | Mapping[str, Any]], table: str = "company_claims",
    *, temporary: bool = True,
) -> int:
    create_claims_table(con, table, temporary=temporary)
    return append_claims_to_duckdb(con, claims, table)


def iter_snapshot_rows(
    con, path: str | Path, *, columns: Iterable[str] | None = None,
    domain_column: str | None = None, target_table: str | None = None,
    batch_size: int = 2000,
):
    snapshot = Path(path)
    if not snapshot.is_file():
        raise FileNotFoundError(snapshot)
    name = snapshot.name.lower()
    if name.endswith(".parquet"):
        relation = "read_parquet(?)"
    elif name.endswith((".csv", ".csv.gz", ".tsv", ".tsv.gz")):
        relation = "read_csv(?, header=true, all_varchar=true, quote='\"', escape='\"')"
    elif name.endswith((".jsonl", ".ndjson", ".jsonl.gz", ".ndjson.gz")):
        relation = "read_json(?, format='newline_delimited')"
    else:
        raise ValueError(f"formato snapshot non supportato: {snapshot}")
    projection = ", ".join(_identifier(column) for column in columns) if columns else "*"
    where = ""
    if target_table is not None:
        _identifier(target_table)
        if domain_column is None:
            raise ValueError("domain_column obbligatoria col pushdown")
        where = f" WHERE {_identifier(domain_column)} IN (SELECT domain FROM {target_table})"
    cursor = con.cursor().execute(f"SELECT {projection} FROM {relation}{where}", [str(snapshot)])
    names = [item[0] for item in cursor.description]
    while True:
        batch = cursor.fetchmany(batch_size)
        if not batch:
            break
        for row in batch:
            yield dict(zip(names, row, strict=True))


def read_snapshot_rows(con, path: str | Path) -> list[dict[str, Any]]:
    return list(iter_snapshot_rows(con, path))


def create_domain_lookup(
    con, distinct_values_sql: str, table: str = "domain_lookup", *, batch_size: int = 1000,
) -> int:
    _identifier(table)
    cursor = con.cursor().execute(
        f"SELECT DISTINCT raw_domain FROM ({distinct_values_sql}) AS values_to_check "
        "WHERE raw_domain IS NOT NULL AND trim(raw_domain) <> ''"
    )
    configured_temp = con.execute(
        "SELECT value FROM duckdb_settings() WHERE name='temp_directory'"
    ).fetchone()[0]
    with tempfile.TemporaryDirectory(
        prefix="nivult-domain-lookup-", dir=configured_temp or None
    ) as directory:
        path = Path(directory) / "domains.csv"
        count = 0
        with path.open("w", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(("raw_domain", "domain_key", "evidence"))
            while True:
                batch = cursor.fetchmany(batch_size)
                if not batch:
                    break
                for (raw,) in batch:
                    key, evidence = domain_key(raw)
                    writer.writerow((raw, key if key is not None else "\\N", _canonical_json(evidence)))
                count += len(batch)
        con.execute(f"""
            CREATE TABLE {table} AS
            SELECT * FROM read_csv(
              ?, header=true, all_varchar=true, quote='"', escape='"', nullstr='\\N'
            )
        """, [str(path)])
    return count


def _batches(rows: Iterable[Mapping[str, Any]], size: int):
    batch = []
    for row in rows:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def stream_claims_to_duckdb(
    con, rows: Iterable[Mapping[str, Any]], converter, table: str,
    *, create: bool = True, batch_size: int = 2000,
) -> int:
    if create:
        create_claims_table(con, table)
    count = 0
    for batch in _batches(rows, batch_size):
        count += append_claims_to_duckdb(con, converter(batch), table)
    return count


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


def _row_domain_key(row: Mapping[str, Any], raw: Any) -> tuple[str | None, dict[str, Any]]:
    if "_domain_key" in row or "_domain_evidence" in row:
        evidence = row.get("_domain_evidence") or "{}"
        return row.get("_domain_key"), json.loads(evidence)
    return domain_key(raw) if raw else (None, {})


def _emit(
    output: list[Claim], *, entity_key: str, source: str, record_id: str,
    snapshot: str | None, status: str, evidence: dict[str, Any],
    row: Mapping[str, Any],
    values: Iterable[tuple[str, Any, Mapping[str, Any] | None]],
) -> None:
    for attribute, value, extra in values:
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        try:
            output.append(Claim.create(
                entity_key=entity_key, attribute=attribute, value=value, source=source,
                source_record_id=record_id, source_snapshot=snapshot, status=status,
                observed_at=_observed(row), evidence={**evidence, **dict(extra or {})},
                platform_id=row.get("platform_id") if source == "ats" else None,
                slug=row.get("slug") if source == "ats" else None,
            ))
        except (TypeError, ValueError):
            continue


def claims_from_pdl(rows: Iterable[Mapping[str, Any]], snapshot: str | None = None) -> list[Claim]:
    output = []
    for row in rows:
        record_id = _record_id(row, "pdl_id", "id")
        raw_domain = row.get("dominio") or row.get("website") or row.get("sito")
        key, evidence = _row_domain_key(row, raw_domain)
        status = "active" if key else "quarantined"
        entity_key = key or f"pdl:{record_id}"
        domain = entity_key.removeprefix("domain:") if key else None
        _emit(output, entity_key=entity_key, source="pdl", record_id=record_id,
              snapshot=snapshot, status=status, evidence=evidence, row=row, values=(
                ("primary_domain", domain, None),
                ("trade_name", row.get("nome") or row.get("name"), None),
                ("founded_date", row.get("fondata") or row.get("founded"), {"precision": "year"}),
                ("size_range", row.get("fascia") or row.get("size"), {"scope": "group"}),
                ("hq_city", row.get("localita") or row.get("locality"), None),
                ("hq_region", row.get("regione") or row.get("region"), None),
                ("hq_country", row.get("paese") or row.get("country") or row.get("paese_nome"), None),
                ("industry", row.get("settore") or row.get("industry"), None),
                ("linkedin_url", row.get("linkedin_url"), None),
              ))
    return output


def _csv_relazione(path: str | Path) -> str:
    escaped = str(path).replace("'", "''")
    return (f"read_csv('{escaped}', header=true, all_varchar=true, "
            "quote='\"', escape='\"')")


def domini_con_paese_pdl_da_csv(con, aziende_pdl_path: str | Path) -> set[str]:
    """Domini eTLD+1 la cui scheda `aziende_pdl` ha gia' un paese valorizzato:
    su questi il paese canonico e' quello di `aziende_pdl` (via `pdl-merge`) e
    il vecchio specchio `ats_companies.country_source='pdl (free dataset)'`
    NON deve essere riemesso come claim `pdl` (potrebbe provenire da un dump
    PDL piu' vecchio e sopravanzare per `observed_at` il valore corrente).
    Lo specchio ATS resta ammesso solo come ripiego dove `aziende_pdl.paese`
    e' vuoto. Richiede `domain_lookup` gia' creata."""
    return {
        str(r[0]).removeprefix("domain:")
        for r in con.execute(f"""
            SELECT DISTINCT dl.domain_key
              FROM {_csv_relazione(aziende_pdl_path)} p
              JOIN domain_lookup dl ON dl.raw_domain = p.dominio
             WHERE p.paese IS NOT NULL AND trim(p.paese) <> ''
        """).fetchall()
    }


def _bool_snapshot(value: Any) -> bool:
    return parse_bool(value)


def e_specchio_pdl_company_domains(row: Mapping[str, Any]) -> tuple[bool, bool]:
    """(nome_e_pdl, paese_e_pdl) per una riga `company_domains` gia' unita a
    `aziende_pdl` sul dominio (`_pdl_nome`, `_pdl_paese`): `aziende_pdl.aggancia`
    copia nome e paese PDL nelle colonne NULL di `company_domains` senza
    lasciare una colonna di provenienza. Un valore che non coincide con la
    scheda PDL dello stesso dominio NON e' considerato specchio."""
    pdl_nome = row.get("_pdl_nome")
    pdl_paese = row.get("_pdl_paese")
    nome = row.get("company_name")
    paese = row.get("country")
    nome_pdl = bool(
        pdl_nome and nome
        and re.sub(r"\s+", " ", str(nome).strip().casefold())
        == re.sub(r"\s+", " ", str(pdl_nome).strip().casefold())
    )
    paese_pdl = bool(
        pdl_paese and paese
        and str(paese).strip().upper() == str(pdl_paese).strip().upper()
    )
    return nome_pdl, paese_pdl


def claims_from_pdl_merge(
    rows: Iterable[Mapping[str, Any]], snapshot: str | None = None,
) -> list[Claim]:
    """Claim PDL del piano guardato (`pdl_match_candidates` status='accettato'
    meno `pdl_esclusioni.json`). `entity_key = pdl-merge:<golden_id>`: il build
    la collega al Golden SOLO se attivo e ancora proprietario del dominio
    (`pdl_merge_entity_links`). Rispetta le esclusioni per-campo del piano
    (`fascia_pdl_esclusa`, `linkedin_escluso`)."""
    output: list[Claim] = []
    for row in rows:
        golden_id = str(row.get("golden_id") or "").strip()
        if not golden_id:
            continue
        dominio = norm_dominio(row.get("dominio"))
        if not dominio:
            continue
        record_id = str(row.get("pdl_id") or row.get("id") or dominio)
        fascia_esclusa = _bool_snapshot(row.get("fascia_pdl_esclusa"))
        linkedin_escluso = _bool_snapshot(row.get("linkedin_escluso"))
        base_evidence = _evidence_mapping(row.get("evidence"))
        base_evidence.update({
            "merge": str(row.get("merge") or PDL_MERGE_MARKER),
            "golden_id": golden_id,
            "dominio": dominio,
            "fonte": row.get("fonte") or FONTE_PDL,
        })
        for chiave in ("controprova_identita", "paesi_offerte", "hash_piano"):
            if row.get(chiave) not in (None, ""):
                base_evidence[chiave] = row.get(chiave)
        if fascia_esclusa:
            base_evidence["fascia_pdl_esclusa"] = True
        if linkedin_escluso:
            base_evidence["linkedin_escluso"] = True
        fascia = None if fascia_esclusa else (row.get("fascia") or row.get("size"))
        linkedin = None if linkedin_escluso else row.get("linkedin_url")
        _emit(
            output, entity_key=pdl_merge_entity_key(golden_id), source="pdl",
            record_id=record_id, snapshot=snapshot or "postgres:pdl_match_candidates",
            status="active", evidence=base_evidence, row=row,
            values=(
                ("primary_domain", dominio, None),
                ("trade_name", row.get("nome") or row.get("name"), None),
                ("founded_date", row.get("fondata") or row.get("founded"),
                 {"precision": "year"}),
                ("size_range", fascia, {"scope": "group"}),
                ("hq_city", row.get("localita") or row.get("locality"), None),
                ("hq_region", row.get("regione") or row.get("region"), None),
                ("hq_country", row.get("paese") or row.get("country")
                 or row.get("paese_nome"), None),
                ("industry", row.get("settore") or row.get("industry"), None),
                ("linkedin_url", linkedin, None),
            ),
        )
    return output


def integra_pdl_merge_nel_build(
    con, gate_path: str | Path | None, aziende_pdl_path: str | Path, entities: Iterable[Any],
    *, esclusioni: Iterable[Mapping[str, Any]] | None = None,
    snapshot: str = "postgres:pdl_match_candidates",
) -> tuple[dict[str, tuple[str, ...]], dict[str, Any]]:
    """Condiviso da company_shadow (GoldenBuilder) e company_outcore: applica
    il cancello `pdl_gate` al piano esportato e accoda in `company_claims`
    SOLO i claim PDL delle coppie accettate il cui Golden attivo conserva
    ancora il dominio. Fail-closed se `gate_path` e' None o vuoto."""
    rows = list(iter_snapshot_rows(con, gate_path)) if gate_path else []
    cancello = CancelloPdl.da_righe(rows, esclusioni=esclusioni, presente=gate_path is not None)
    stats = cancello.riepilogo()
    stats.update({
        "letti": len(rows),
        "agganciati": 0,
        "scartati": 0,
        "scarti_per_motivo": {},
        "claim_emessi": 0,
        "scarti_dettaglio": [],
    })
    if not cancello.ammessi:
        return {}, stats

    con.execute("""
        CREATE TEMP TABLE _pdl_ammessi (
          golden_id VARCHAR, dominio VARCHAR, dominio_pdl VARCHAR,
          fascia_pdl_esclusa BOOLEAN, linkedin_escluso BOOLEAN,
          controprova_identita VARCHAR, paesi_offerte VARCHAR,
          hash_piano VARCHAR, fonte VARCHAR
        )
    """)
    con.executemany(
        "INSERT INTO _pdl_ammessi VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (v["golden_id"], v["dominio"], v.get("dominio_pdl") or v["dominio"],
             v["fascia_pdl_esclusa"], v["linkedin_escluso"], v["controprova_identita"],
             v["paesi_offerte"], v["hash_piano"], v["fonte"])
            for v in cancello.ammessi.values()
        ],
    )
    rel_pdl = _csv_relazione(aziende_pdl_path)
    disponibili = {
        r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {rel_pdl} LIMIT 0").fetchall()
    }
    proiezione = []
    for col in PDL_COLUMNS:
        if col == "id":
            continue
        proiezione.append(f"p.{col}" if col in disponibili else f"NULL AS {col}")
    joined = [dict(zip([d[0] for d in cur.description], r, strict=True))
              for cur in [con.execute(f"""
                  SELECT a.golden_id, a.dominio, a.fascia_pdl_esclusa,
                         a.linkedin_escluso, a.controprova_identita,
                         a.paesi_offerte, a.hash_piano, a.fonte,
                         p.id AS pdl_id, {', '.join(proiezione)}
                    FROM _pdl_ammessi a
                    JOIN {rel_pdl} p ON p.dominio = a.dominio_pdl
              """)] for r in cur.fetchall()]
    con.execute("DROP TABLE _pdl_ammessi")

    links, scarti = pdl_merge_entity_links(entities, joined)
    ammesse_link = {key for key, _gid in links}
    tenuti = [
        row for row in joined
        if pdl_merge_entity_key(row["golden_id"]) in ammesse_link
    ]
    claims = claims_from_pdl_merge(tenuti, snapshot)
    append_claims_to_duckdb(con, claims, "company_claims")
    extra: dict[str, list[str]] = defaultdict(list)
    for entity_key, gid in links:
        extra[gid].append(entity_key)
    stats.update({
        "agganciati": len(links),
        "scartati": len(scarti),
        "scarti_per_motivo": dict(sorted(Counter(s["motivo"] for s in scarti).items())),
        "claim_emessi": len(claims),
        "scarti_dettaglio": scarti[:50],
    })
    return {gid: tuple(keys) for gid, keys in extra.items()}, stats


def claims_from_gleif(rows: Iterable[Mapping[str, Any]], snapshot: str | None = None) -> list[Claim]:
    output = []
    for row in rows:
        record_id = _record_id(row, "lei", "registro_id")
        source_record_id = f"{record_id}:{row.get('company_id') or '-'}"
        lei = normalize_lei(record_id)
        raw_domain = row.get("website") or row.get("dominio")
        d_key, evidence = _row_domain_key(row, raw_domain)
        entity_key = (f"lei:{lei}" if lei else None) or d_key or f"gleif:{record_id}"
        _emit(output, entity_key=entity_key, source="gleif", record_id=source_record_id,
              snapshot=snapshot, status="active" if lei else "quarantined",
              evidence=evidence, row=row, values=(
                ("lei", record_id, None),
                ("primary_domain", d_key.removeprefix("domain:") if d_key else None, None),
                ("legal_name", row.get("legal_name") or row.get("legalName"), None),
                ("hq_country", row.get("country") or row.get("hq_country"), None),
                ("hq_region", row.get("region") or row.get("hq_region"), None),
                ("hq_city", row.get("city") or row.get("hq_city"), None),
                ("founded_date", row.get("founded") or row.get("creationDate"), {"precision": "day"}),
              ))
    return output


def claims_from_wikidata(rows: Iterable[Mapping[str, Any]], snapshot: str | None = None) -> list[Claim]:
    output = []
    for row in rows:
        record_id = _record_id(row, "wikidata_qid", "wikidata_id", "qid")
        qid = normalize_wikidata_qid(record_id)
        raw_domain = row.get("website") or row.get("dominio")
        d_key, evidence = _row_domain_key(row, raw_domain)
        entity_key = d_key or (f"wikidata:{qid}" if qid else f"wikidata-invalid:{record_id}")
        _emit(output, entity_key=entity_key, source="wikidata", record_id=record_id,
              snapshot=snapshot, status="active" if qid else "quarantined",
              evidence=evidence, row=row, values=(
                ("wikidata_qid", record_id, None),
                ("primary_domain", d_key.removeprefix("domain:") if d_key else None, None),
                ("trade_name", row.get("name") or row.get("label"), None),
                ("industry", row.get("industry"), None),
                ("headcount", row.get("employees") or row.get("headcount"), {"scope": "group"}),
                ("hq_country", row.get("country"), None),
                ("founded_date", row.get("founded") or row.get("inception"), None),
                ("linkedin_url", row.get("linkedin_url"), None),
                ("logo_url", row.get("logo_url"), None),
              ))
    return output


def _evidence_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def claims_from_wikidata_merge(
    rows: Iterable[Mapping[str, Any]], snapshot: str | None = None,
) -> list[Claim]:
    """Claim del merge Wikidata guardato (tabella wikidata_merge_values).

    A differenza di `claims_from_wikidata` (canale `organizations`, agganciato
    per dominio), l'`entity_key` e' `wikidata-merge:<golden_id>`: il build la
    collega al Golden SOLO se quel golden_id e' ancora attivo e conserva
    l'ancora decisa dal merge (vedi `wikidata_merge_entity_links`). Non emette
    `primary_domain` (il sito P856 di un item agganciato per LEI puo' essere
    un altro dominio del gruppo) ne' `size_range` (resta quella delle fonti
    gia' presenti in SURVIVORSHIP). `hq_country` esce solo come ISO alpha-2.
    Regole per-riga (decisioni Giuseppe 13/12/2026):
    - `headcount` SOLO con `dipendenti_anno` > ANNO_LIMITE_WD (2023): dato
      recente, come in aziende_dettagli; anno assente/vecchio -> niente
      claim; `headcount_scope` e' evidence dello stesso claim;
    - `headcount` MAI sui Golden con indizi di filiale/ramo nazionale
      (evidence `filiale` dalla riga valore): mai i dipendenti di gruppo
      sul Golden della filiale;
    - `industry`: i token rimasti grezzi ^Q\\d+$ (etichetta P452 assente su
      Wikidata) si scartano; se non resta nulla, nessun claim;
    - `hq_country`: la regola P159-vs-P17 (con sede multipla ambigua gia'
      risolta in `wikidata_merge.riga_valore_da_export`: P159 in paesi diversi
      -> riga senza paese, nessun claim) e la soppressione ESEF/filiale con
      paese gia' presente vivono nella riga valore e in
      `integra_wikidata_merge_nel_build` (servono il contesto del Golden).
    """
    output: list[Claim] = []
    for row in rows:
        golden_id = str(row.get("golden_id") or "")
        record_id = str(row.get("qid") or "")
        qid = normalize_wikidata_qid(record_id)
        merge = str(row.get("merge") or WIKIDATA_MERGE_MARKER)
        base_evidence = _evidence_mapping(row.get("evidence"))
        base_evidence.update({
            "merge": merge,
            "golden_id": golden_id,
            "chiave": row.get("chiave"),
            "ancora": row.get("ancora"),
            "fonte": row.get("fonte"),
        })
        paese = str(row.get("paese") or "").strip()
        paese_iso = paese if re.fullmatch(r"[A-Z]{2}", paese) else None
        if paese and not paese_iso:
            base_evidence["paese_non_iso"] = paese
        fondata = row.get("fondata")
        fondata_testo = str(fondata).strip() if fondata is not None else ""
        precisione = "year" if re.fullmatch(r"\d{4}", fondata_testo) else "day"
        anno = row.get("dipendenti_anno")
        if anno is not None and str(anno).strip():
            anno = int(anno)
        else:
            anno = None
        filiale = base_evidence.get("filiale")
        dipendenti = row.get("dipendenti")
        if dipendenti not in (None, "") and (filiale or anno is None
                                             or anno <= ANNO_LIMITE_WD):
            # headcount soppresso (filiale o dato non recente): il perche'
            # resta nell'evidence del claim che si genera comunque per gli
            # altri campi della stessa riga.
            if filiale:
                base_evidence["headcount_omesso"] = "filiale"
            else:
                base_evidence["headcount_omesso"] = "dato_non_recente"
            dipendenti = None
        settore = row.get("settore")
        if settore:
            tenuti = [t.strip() for t in str(settore).split(";")
                      if t.strip() and not re.fullmatch(r"Q[1-9][0-9]*", t.strip())]
            if len(tenuti) != len([t for t in str(settore).split(";") if t.strip()]):
                base_evidence["industry_qid_scartati"] = settore
            settore = ";".join(tenuti) or None
        linkedin = str(row.get("linkedin") or "").strip()
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", linkedin):
            linkedin = f"https://www.linkedin.com/company/{linkedin.lower()}"
        linkedin_valido = linkedin if normalize_linkedin_slug(linkedin) else None
        if linkedin and not linkedin_valido:
            base_evidence["linkedin_non_valido"] = linkedin
        entity_key = wikidata_merge_entity_key(golden_id)
        _emit(
            output, entity_key=entity_key, source="wikidata", record_id=record_id,
            snapshot=snapshot or "postgres:wikidata_merge_values",
            status="active" if qid and merge == WIKIDATA_MERGE_MARKER else "quarantined",
            evidence=base_evidence, row=row, values=(
                ("wikidata_qid", qid, None),
                ("trade_name", row.get("nome"), None),
                ("industry", settore, None),
                ("headcount", dipendenti,
                 {"scope": "group", "dipendenti_anno": anno}),
                ("hq_country", paese_iso, {"paese_raw": paese} if paese else None),
                ("founded_date", fondata, {"precision": precisione}),
                ("description", row.get("descrizione"), None),
                ("linkedin_url", linkedin_valido, None),
            ),
        )
    return output


def _contesto_hq_country_esistente(
    con, entities,
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Famiglie e valori ESEF dei claim hq_country ATTIVI gia' presenti nel
    build per golden_id (decisione Giuseppe 13/12/2026: Wikidata non
    contraddice mai un hq_country ESEF — soppresso solo se diverge o se gli
    ESEF discordano — e sulle filiali non sovrascrive un paese gia'
    presente). Mappe golden_id -> famiglie/valori solo per entita' attive;
    se la tabella claims non esiste (test minimi) -> mappe vuote."""
    import duckdb

    chiave_a_golden = {
        str(key): str(entity.golden_id)
        for entity in entities
        if getattr(entity, "status", None) == "active"
        for key in (getattr(entity, "entity_keys", None) or ())
    }
    famiglie: dict[str, set[str]] = defaultdict(set)
    valori_esef: dict[str, set[str]] = defaultdict(set)
    try:
        righe = con.execute(
            "SELECT entity_key, source, value_text FROM company_claims "
            "WHERE attribute = 'hq_country' AND status = 'active'").fetchall()
    except duckdb.CatalogException:
        return {}, {}
    for entity_key, source, value_text in righe:
        gid = chiave_a_golden.get(str(entity_key))
        if not gid or not source:
            continue
        famiglia = source_family(str(source))
        famiglie[gid].add(famiglia)
        if famiglia in HQ_COUNTRY_SOVRASCRITTURA_VIETATA:
            valori_esef[gid].add(str(value_text or "").strip().upper())
    return famiglie, valori_esef


def integra_wikidata_merge_nel_build(
    con, path: str | Path, entities: Iterable[Any],
    snapshot: str = "postgres:wikidata_merge_values",
) -> tuple[dict[str, tuple[str, ...]], dict[str, Any]]:
    """Condiviso da company_shadow (GoldenBuilder) e company_outcore: emette i
    claim in `company_claims` e restituisce le entity_key extra per golden_id,
    solo per i Golden attivi che conservano ancora l'ancora del merge.
    Soppressioni contestuali sul claim hq_country (decisioni Giuseppe
    13/12/2026), calcolate PRIMA di accodare i claim Wikidata:
    - il Golden ha gia' un hq_country di family ESEF: se i valori ESEF
      discordano fra loro o divergono dal valore Wikidata, il claim Wikidata
      NON si emette (Wikidata non contraddice mai ESEF); se invece coincide
      con l'unico valore ESEF, il claim si emette (fonti concordi);
    - la riga valore e' marcata filiale con `filiale_blocca_hq_country` e il
      Golden ha gia' QUALUNQUE hq_country attivo -> il claim NON si emette
      (il paese locale dichiarato non viene sostituito col paese del gruppo).
    """
    rows = list(iter_snapshot_rows(con, path))
    claims = claims_from_wikidata_merge(rows, snapshot)
    famiglie_paese, valori_esef_paese = _contesto_hq_country_esistente(con, list(entities))
    tenuti: list[Claim] = []
    soppressi_esef = 0
    soppressi_esef_discordi = 0
    concordi_esef = 0
    soppressi_filiale = 0
    for claim in claims:
        if claim.attribute != "hq_country":
            tenuti.append(claim)
            continue
        gid = claim.entity_key.removeprefix(WIKIDATA_MERGE_PREFIX)
        famiglie = famiglie_paese.get(gid) or set()
        if famiglie & HQ_COUNTRY_SOVRASCRITTURA_VIETATA:
            esef = valori_esef_paese.get(gid) or set()
            if len(esef) != 1 or claim.value_text not in esef:
                soppressi_esef += 1
                if len(esef) > 1:
                    soppressi_esef_discordi += 1
                continue
            concordi_esef += 1
        evidenza = json.loads(claim.evidence or "{}")
        if evidenza.get("filiale_blocca_hq_country") and famiglie:
            soppressi_filiale += 1
            continue
        tenuti.append(claim)
    append_claims_to_duckdb(con, tenuti, "company_claims")
    links, scarti = wikidata_merge_entity_links(entities, rows)
    extra: dict[str, list[str]] = defaultdict(list)
    for entity_key, gid in links:
        extra[gid].append(entity_key)
    motivi = Counter(s["motivo"] for s in scarti)
    stats = {
        "letti": len(rows),
        "agganciati": len(links),
        "claim_emessi": len(claims),
        "claim_scritti": len(tenuti),
        "hq_country_soppressi_esef": soppressi_esef,
        "hq_country_soppressi_esef_discordi": soppressi_esef_discordi,
        "hq_country_concordi_esef": concordi_esef,
        "hq_country_soppressi_filiale": soppressi_filiale,
        "scartati": len(scarti),
        "scarti_per_motivo": dict(sorted(motivi.items())),
        "paese_non_iso": sum(
            1 for r in rows
            if r.get("paese") and not re.fullmatch(r"[A-Z]{2}", str(r["paese"]).strip())
        ),
        "scarti_dettaglio": scarti[:50],
    }
    return {gid: tuple(keys) for gid, keys in extra.items()}, stats


def claims_from_registry(rows: Iterable[Mapping[str, Any]], snapshot: str | None = None) -> list[Claim]:
    output = []
    for row in rows:
        source = str(row.get("source") or row.get("fonte") or "registry")
        normalized = normalize_registry_id(
            row.get("country") or row.get("registry_country"),
            row.get("registro_id") or row.get("registry_id"),
        )
        raw_domain = row.get("website") or row.get("dominio")
        d_key, evidence = _row_domain_key(row, raw_domain)
        registry_key = f"registry:{normalized[0]}:{normalized[1]}" if normalized else None
        fallback = registry_key or f"registry-invalid:{_record_id(row, 'registro_id', 'registry_id')}"
        record_id = (
            f"{source}:{_record_id(row, 'registro_id', 'registry_id')}"
            f":{row.get('company_id') or '-'}"
        )
        _emit(output, entity_key=fallback if normalized else d_key or fallback, source=source, record_id=record_id,
              snapshot=snapshot, status="active" if normalized else "quarantined",
              evidence=evidence, row=row, values=(
                ("registry_key", f"{normalized[0]}:{normalized[1]}" if normalized else None, None),
                ("primary_domain", d_key.removeprefix("domain:") if d_key else None, None),
                ("legal_name", row.get("legal_name"), None),
                ("hq_country", row.get("country") or row.get("hq_country"), None),
                ("hq_region", row.get("region") or row.get("hq_region"), None),
                ("hq_city", row.get("city") or row.get("hq_city"), None),
                ("industry", row.get("industry") or row.get("settore"), None),
                ("headcount", row.get("employees") or row.get("employees_reg"), {"scope": "legal_entity"}),
                ("size_range", row.get("size_range") or row.get("employees_reg_band"), {"scope": "legal_entity"}),
                ("founded_date", row.get("founded"), {"precision": "day"}),
              ))
    return output


FONTI_DOMINIO_DEBOLI = frozenset({"logo_domain", "brandfetch", "nome-generato"})

# Interruttore ESPICITO, SPENTO di default: acceso, un dominio la cui unica
# prova e' una fonte debole (logo_domain, brandfetch, nome-generato) NON
# emette piu' il claim primary_domain. Brandfetch e' vietata come fonte
# unica (peggior tasso di errore misurato, audit domini 16/12/2026, con gli
# omonimi); logo_domain e nome-generato da soli non bastano. Cambia i
# Golden: l'accensione e' una decisione successiva, dopo la misura — i
# claim emessi oggi restano identici con l'interruttore spento.
SOLO_FONTI_DOMINIO_FORTI = os.environ.get("SOLO_FONTI_DOMINIO_FORTI", "") == "1"


def claims_from_ats(
    rows: Iterable[Mapping[str, Any]], snapshot: str | None = None,
    *, cancello: CancelloPdl | None = None,
) -> list[Claim]:
    output = []
    domini_ammessi = cancello.domini_ammessi if cancello is not None else None
    for row in rows:
        company_id = _record_id(row, "company_id", "id")
        platform = str(row.get("platform_id") or "ats")
        slug = str(row.get("slug") or company_id)
        raw_domain = row.get("site_domain") or row.get("logo_domain")
        d_key, evidence = _row_domain_key(row, raw_domain)
        fonte_dom = str(row.get("site_domain_source") or "").strip()
        # la provenienza del dominio viaggia nell'evidence di ogni claim:
        # prima il claim 'ats' la portava solo nel valore, non nella
        # giustificazione — impossibile pesare la fonte nel merge
        evidence = {**evidence, "site_domain_source": fonte_dom or None}
        dominio_da_solo_debole = (
            not row.get("site_domain")              # prova: solo logo_domain
            or fonte_dom in FONTI_DOMINIO_DEBOLI
        )
        lei = normalize_lei(row.get("lei")) if row.get("lei") else None
        entity_key = (f"lei:{lei}" if lei else None) or d_key or f"tenant:{platform}:{slug}"
        domain = d_key.removeprefix("domain:") if d_key else None
        # interruttore spento: identico a prima; acceso: le fonti deboli
        # sole non bastano per primary_domain
        if SOLO_FONTI_DOMINIO_FORTI and dominio_da_solo_debole:
            domain = None
        common = {"entity_key": entity_key, "record_id": company_id,
                  "snapshot": snapshot, "status": "active", "evidence": evidence, "row": row}
        paese = row.get("country")
        linkedin = row.get("linkedin_url")
        if domini_ammessi is not None:
            if "pdl_linkedin_url" in row and linkedin is not None \
                    and linkedin == row.get("pdl_linkedin_url"):
                linkedin = None
            specchio_paese = (
                str(row.get("country_source") or "").strip().casefold() == FONTE_PDL_LEGACY
                or (row.get("pdl_country") and paese == row.get("pdl_country"))
            )
            if specchio_paese:
                paese = None
                dom = norm_dominio(domain or raw_domain)
                if (dom and dom in domini_ammessi
                        and dom not in cancello.domini_con_paese_pdl and row.get("country")):
                    _emit(output, source="pdl", **{**common, "evidence": {
                        **evidence, "merge": PDL_MERGE_MARKER,
                        "specchio_di": "ats", "dominio": dom, "fonte": FONTE_PDL,
                        "country_source": row.get("country_source"),
                    }}, values=(("hq_country", row.get("country"), None),))
        _emit(output, source="ats", **common, values=(
            ("primary_domain", domain, None),
            ("trade_name", row.get("company_name"), None),
            ("hq_country", paese, None),
            ("lei", row.get("lei"), None),
            ("wikidata_qid", row.get("wikidata_qid"), None),
            ("linkedin_url", linkedin, None),
            ("logo_url", row.get("logo_url"), None),
        ))
        _emit(output, source="site", **common, values=(
            ("industry", row.get("industry_site"), None),
            ("headcount", row.get("employees_site"), {"scope": "group"}),
            ("description", row.get("site_description"), None),
        ))
    return output


def claims_from_bilanci(rows: Iterable[Mapping[str, Any]], snapshot: str | None = None) -> list[Claim]:
    output = []
    for row in rows:
        record_id = (
            f"{_record_id(row, 'fxo_id', 'lei')}:{row.get('periodo_fine') or '-'}"
            f":{row.get('fonte') or '-'}"
        )
        lei = normalize_lei(row.get("lei"))
        raw_domain = row.get("dominio")
        d_key, evidence = _row_domain_key(row, raw_domain)
        entity_key = (f"lei:{lei}" if lei else None) or d_key or f"esef:{record_id}"
        _emit(output, entity_key=entity_key, source="esef", record_id=record_id,
              snapshot=snapshot, status="active" if lei else "quarantined",
              evidence={**evidence, "periodo_fine": str(row.get("periodo_fine") or "")},
              row=row, values=(
                ("lei", row.get("lei"), None),
                ("primary_domain", d_key.removeprefix("domain:") if d_key else None, None),
                ("legal_name", row.get("nome"), None),
                ("hq_country", row.get("paese"), None),
                ("headcount", row.get("dipendenti"), {"scope": "group"}),
              ))
    return output


def load_pdl_parquet(
    con, path: str | Path, snapshot: str | None = None,
    *, target_domains: Iterable[str] | None = None,
    target_domains_table: str | None = None,
    output_table: str | None = None,
    create_output: bool = True,
    cancello: CancelloPdl | None = None,
):
    target_table = target_domains_table
    if cancello is not None:
        golden_per_dom = {dom: gid for gid, dom in cancello.ammessi}
        target_table = "pdl_target_domains"
        con.execute("CREATE TEMP TABLE pdl_target_domains (domain VARCHAR)")
        con.executemany(
            "INSERT INTO pdl_target_domains VALUES (?)",
            [(domain,) for domain in sorted(golden_per_dom)],
        )
    elif target_domains is not None:
        target_table = "pdl_target_domains"
        con.execute("CREATE TEMP TABLE pdl_target_domains (domain VARCHAR)")
        con.executemany(
            "INSERT INTO pdl_target_domains VALUES (?)",
            [(domain,) for domain in sorted(set(target_domains))],
        )
    available = {
        row[0] for row in con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?) LIMIT 0", [str(path)]
        ).fetchall()
    }
    columns = [column for column in PDL_COLUMNS if column in available]
    rows = iter_snapshot_rows(
        con, path, columns=columns,
        domain_column="dominio" if target_table else None,
        target_table=target_table,
    )
    if cancello is not None:
        def converti(batch):
            unite = []
            for row in batch:
                dom = norm_dominio(row.get("dominio"))
                gid = golden_per_dom.get(dom)
                if gid and (gid, dom) in cancello.ammessi:
                    unite.append({**row, **cancello.ammessi[(gid, dom)], "dominio": dom})
            return claims_from_pdl_merge(unite, snapshot or "postgres:pdl_parquet")
    else:
        def converti(batch):
            return claims_from_pdl(batch, snapshot)
    if output_table:
        return stream_claims_to_duckdb(
            con, rows, converti, output_table,
            create=create_output,
        )
    return converti(rows)


def load_gleif_snapshot(con, path: str | Path, snapshot: str | None = None) -> list[Claim]:
    return claims_from_gleif(read_snapshot_rows(con, path), snapshot)


def load_wikidata_snapshot(con, path: str | Path, snapshot: str | None = None) -> list[Claim]:
    return claims_from_wikidata(read_snapshot_rows(con, path), snapshot)


def load_registry_snapshot(con, path: str | Path, snapshot: str | None = None) -> list[Claim]:
    return claims_from_registry(read_snapshot_rows(con, path), snapshot)


def load_ats_snapshot(con, path: str | Path, snapshot: str | None = None) -> list[Claim]:
    return claims_from_ats(read_snapshot_rows(con, path), snapshot)
