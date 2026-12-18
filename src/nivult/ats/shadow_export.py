from __future__ import annotations

import gzip
import json
from collections import defaultdict
from copy import deepcopy
from typing import Any

from .fonti_escluse import PIATTAFORME_ESCLUSE_PUBBLICO, escludi_sql

_GOLDEN_FIELDS = (
    "primary_domain", "trade_name", "legal_name", "hq_country", "industry",
    "headcount", "size_range", "founded_date", "description", "linkedin_url",
    "lei", "logo_url", "content_hash", "lineage",
)

# Campi copiati dal Golden nella riga export (shadow). Valore e fonte
# vengono scritti nello STESSO passo da `applica_campi_golden` (decisione 4,
# 13/12/2026): prima il loop copiava i valori senza toccare le etichette
# *_source, etichettando come 'pdl' valori Wikidata e viceversa.
_CAMPI_COPIATI = (
    "trade_name", "legal_name", "primary_domain", "hq_country",
    "size_range", "linkedin_url", "lei", "logo_url",
)
# Il formato riga export ha uno slot di provenienza solo per alcuni campi:
# trade_name -> company_name_source, size_range -> size_range_source,
# linkedin_url -> linkedin_url_source, hq_country -> hq_country_source
# (CHIAVI NUOVE, additive: nell'API i campi si aggiungono, non si tolgono
# ne' si rinominano).
_SLOT_FONTE = {
    "trade_name": "company_name_source",
    "size_range": "size_range_source",
    "linkedin_url": "linkedin_url_source",
    "hq_country": "hq_country_source",
}
_FONTI_TERZE = ("pdl", "wikidata", "gleif")


def fonte_label(fonte: Any) -> str | None:
    """L'etichetta di export per una fonte del lineage Golden: 'pdl' diventa
    'pdl (free dataset)' (la dicitura delle etichette legacy), le altre
    restano il nome della fonte."""
    if fonte is None or not str(fonte).strip():
        return None
    fonte = str(fonte).strip()
    return "pdl (free dataset)" if fonte == "pdl" else fonte


def campo_golden_con_fonte(golden: dict[str, Any], lineage: dict[str, Any],
                           field: str) -> tuple[Any, str | None]:
    """La coppia (valore, fonte) di un campo copiato dal Golden, letta in
    un solo posto: valore ed etichetta non possono disallinearsi."""
    voce = (lineage or {}).get(field)
    fonte = fonte_label(voce.get("source")) if isinstance(voce, dict) else None
    return golden.get(field), fonte


def applica_campi_golden(row: dict[str, Any], golden: dict[str, Any],
                         lineage: dict[str, Any]) -> list[str]:
    """Copia i campi del Golden nella riga export; per ogni campo con uno
    slot di provenienza nel formato riga scrive anche l'etichetta, nello
    stesso passo (azzerrandola se il valore Golden e' NULL, cosi' un campo
    svuotato dal cancello non conserva un'etichetta PDL stantia). Ritorna le
    etichette scritte (alimentano il calcolo delle attribuzioni di terzi
    anche sulle righe shadow)."""
    scritte = []
    for field in _CAMPI_COPIATI:
        valore, fonte = campo_golden_con_fonte(golden, lineage, field)
        row[field] = valore
        slot = _SLOT_FONTE.get(field)
        if slot and (fonte is not None or valore is None):
            row[slot] = fonte
            if fonte is not None:
                scritte.append(fonte)
    return scritte


def provenienze_terze_parti(*fonti) -> set[str]:
    """Le fonti aperte di terzi presenti in etichette di provenienza: si
    guardano le etichette *_source, mai i valori dei campi."""
    testo = " ".join(str(f).casefold() for f in fonti if f)
    return {k for k in _FONTI_TERZE if k in testo}


def provenienze_da_riga(row: dict[str, Any]) -> set[str]:
    """Le fonti di terzi dichiarate da una riga export: tutte le etichette
    che terminano in '_source' (company_name_source, size_range_source,
    industry_source, founded_source, employees_source, linkedin_url_source,
    ...)."""
    return provenienze_terze_parti(
        *(v for k, v in row.items() if str(k).endswith("_source")))


def _legacy_rows(path: str) -> dict[tuple[str, str], dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as source:
        rows = [json.loads(line) for line in source]
    return {(row["ats"], row["company_slug"]): row for row in rows
            if row["ats"] not in PIATTAFORME_ESCLUSE_PUBBLICO}


def _lineage(golden: dict[str, Any]) -> dict[str, Any]:
    """Il lineage Golden (jsonb) come dizionario; {} se assente o malformato."""
    grezzo = golden.get("lineage")
    if isinstance(grezzo, dict):
        return grezzo
    try:
        return json.loads(grezzo or "{}")
    except (TypeError, ValueError):
        return {}


def _minimal_row(tenant: dict[str, Any], golden: dict[str, Any]) -> dict[str, Any]:
    return {
        "ats": tenant["ats"], "company_slug": tenant["company_slug"],
        "company": golden.get("trade_name") or tenant["company_name"],
        "country": golden.get("hq_country"), "industry": golden.get("industry"),
        "employees": golden.get("headcount"), "active_jobs": 0,
        "open_jobs_count": 0,
    }


def _coverage(rows: list[dict[str, Any]]) -> dict[str, float]:
    fields = (
        "country", "domain", "website", "industry", "size_range", "employees",
        "legal_name", "legal_form", "registration_id", "founded", "headquarters",
        "description", "technologies", "top_skills", "locations", "external_urls",
        "lei", "languages", "linkedin_url", "hq_country", "logo_url",
        "primary_domain", "trade_name", "golden_id",
    )
    return {
        field: round(100 * sum(bool(row.get(field)) for row in rows) / max(len(rows), 1), 1)
        for field in fields
    }


def coverage_hiring(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Copertura sui soli record con offerte aperte (`open_jobs_count` > 0).

    Il denominatore e' `companies_hiring`, dichiarato accanto a
    `companies_total` (tutti i record golden): chiavi NUOVE del manifest,
    `coverage_shadow` resta calcolata su tutti i record."""
    hiring = [row for row in rows if int(row.get("open_jobs_count") or 0) > 0]
    return {"companies_total": len(rows), "companies_hiring": len(hiring),
            "coverage_shadow_hiring": _coverage(hiring)}


def build_shadow_projection(conn, legacy_path: str) -> dict[str, Any] | None:
    present = conn.execute(
        "SELECT to_regclass('companies_golden'),to_regclass('company_entity_members')"
    ).fetchone()
    if not all(present):
        return None
    if conn.execute("SELECT count(*) FROM companies_golden").fetchone()[0] == 0:
        return None
    colonne_golden = ", ".join(
        "g.lineage::text AS lineage" if field == "lineage" else f"g.{field}"
        for field in _GOLDEN_FIELDS)
    rows = conn.execute(f"""
        SELECT a.id::text AS ats_company_id,a.platform_id AS ats,a.slug AS company_slug,
               a.company_name,m.link_status,o.status AS original_status,
               o.golden_id AS original_golden_id,g.golden_id AS golden_id,
               {colonne_golden}
          FROM company_entity_members m
          JOIN ats_companies a ON a.id=m.ats_company_id
          JOIN companies_golden o ON o.golden_id=m.golden_id
          JOIN companies_golden g ON g.golden_id=COALESCE(o.merged_into,o.golden_id)
         WHERE m.link_status IN ('active','quarantined')
           AND {escludi_sql('a.platform_id')}
           AND (o.status='quarantined'
                OR (o.status='active' AND g.status='active')
                OR (o.status='merged' AND g.status='active'))
         ORDER BY a.platform_id,a.slug
    """).fetchall()
    if not rows:
        return None
    legacy = _legacy_rows(legacy_path)
    golden_job_counts = dict(conn.execute(f"""
        SELECT COALESCE(o.merged_into,o.golden_id)::text AS golden_id,
               COUNT(DISTINCT COALESCE(j.duplicate_key,j.id::text))
          FROM company_entity_members m
          JOIN companies_golden o ON o.golden_id=m.golden_id
          JOIN companies_golden g ON g.golden_id=COALESCE(o.merged_into,o.golden_id)
          JOIN ats_companies a ON a.id=m.ats_company_id
          JOIN ats_jobs j ON j.platform_id=a.platform_id AND j.slug=a.slug
         WHERE j.expired_at IS NULL
           AND {escludi_sql('j.platform_id')}
           AND ((o.status='active' AND g.status='active')
                OR (o.status='merged' AND g.status='active'))
         GROUP BY COALESCE(o.merged_into,o.golden_id)::text
    """).fetchall())
    tenant_job_counts = dict(conn.execute(f"""
        SELECT a.id::text AS tenant_id,COUNT(DISTINCT COALESCE(j.duplicate_key,j.id::text))
          FROM company_entity_members m
          JOIN companies_golden o ON o.golden_id=m.golden_id
          JOIN companies_golden g ON g.golden_id=COALESCE(o.merged_into,o.golden_id)
          JOIN ats_companies a ON a.id=m.ats_company_id
          JOIN ats_jobs j ON j.platform_id=a.platform_id AND j.slug=a.slug
         WHERE j.expired_at IS NULL
           AND {escludi_sql('j.platform_id')}
           AND ((o.status='active' AND g.status='active')
                OR (o.status='merged' AND g.status='active'))
         GROUP BY a.id::text
    """).fetchall())
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    quarantined = []
    for values in rows:
        tenant = {
            "ats_company_id": values[0], "ats": values[1], "company_slug": values[2],
            "company_name": values[3], "link_status": values[4],
            "original_status": values[5], "original_golden_id": str(values[6]),
            "golden_id": str(values[7]),
        }
        golden = dict(zip(_GOLDEN_FIELDS, values[8:], strict=True))
        tenant["golden"] = golden
        tenant["legacy"] = legacy.get((tenant["ats"], tenant["company_slug"]))
        if tenant["original_status"] == "quarantined":
            quarantined.append(tenant)
        else:
            groups[tenant["golden_id"]].append(tenant)
    del rows

    golden_rows = []
    aliases = []
    covered = set()
    multi_tenant = 0
    for golden_id, members in groups.items():
        if len(members) > 1:
            multi_tenant += 1
        for member in members:
            member["jobs"] = int(tenant_job_counts.get(member["ats_company_id"], 0))
        primary = min(
            members, key=lambda member: (-member["jobs"], member["ats"], member["company_slug"])
        )
        row = deepcopy(primary["legacy"]) if primary["legacy"] else _minimal_row(primary, primary["golden"])
        row["golden_id"] = golden_id
        row["open_jobs_count"] = int(golden_job_counts.get(golden_id, 0))
        row["active_jobs"] = row["open_jobs_count"]
        golden = primary["golden"]
        applica_campi_golden(row, golden, _lineage(golden))
        golden_rows.append(row)
        for member in members:
            covered.add((member["ats"], member["company_slug"]))
            aliases.append({
                "ats": member["ats"], "company_slug": member["company_slug"],
                "target_ats": primary["ats"], "target_company_slug": primary["company_slug"],
                "golden_id": golden_id,
            })
    for tenant in quarantined:
        key = (tenant["ats"], tenant["company_slug"])
        covered.add(key)
        row = deepcopy(tenant["legacy"]) if tenant["legacy"] else _minimal_row(tenant, tenant["golden"])
        row["golden_id"] = None
        row["open_jobs_count"] = int(row.get("active_jobs") or 0)
        golden_rows.append(row)
        aliases.append({
            "ats": tenant["ats"], "company_slug": tenant["company_slug"],
            "target_ats": tenant["ats"], "target_company_slug": tenant["company_slug"],
            "golden_id": None,
        })
    unmapped = 0
    for key, legacy_row in legacy.items():
        if key in covered:
            continue
        unmapped += 1
        row = deepcopy(legacy_row)
        row["golden_id"] = None
        row["open_jobs_count"] = int(row.get("active_jobs") or 0)
        golden_rows.append(row)
        aliases.append({
            "ats": key[0], "company_slug": key[1], "target_ats": key[0],
            "target_company_slug": key[1], "golden_id": None,
        })
    legacy_rows_list = list(legacy.values())
    legacy_coverage = _coverage(legacy_rows_list)
    shadow_coverage = _coverage(golden_rows)
    provenienze_tp: set[str] = set()
    for riga in golden_rows:
        provenienze_tp |= provenienze_da_riga(riga)
    summary = {
        "rows_legacy": len(legacy_rows_list), "rows_shadow": len(golden_rows),
        "multi_tenant": multi_tenant,
        "quarantined": len({tenant["original_golden_id"] for tenant in quarantined}),
        "open_jobs_delta": sum(int(row.get("open_jobs_count") or 0) for row in golden_rows)
                           - sum(int(row.get("active_jobs") or 0) for row in legacy_rows_list),
        "coverage_delta": {
            field: round(shadow_coverage[field] - legacy_coverage[field], 1)
            for field in legacy_coverage
        },
        "unmapped_legacy": unmapped,
        "aliases": len(aliases),
        # estratto da esporta.py nelle chiavi top-level del manifest
        "hiring": coverage_hiring(golden_rows),
    }
    return {
        "golden": golden_rows, "aliases": aliases, "summary": summary,
        "coverage_shadow": shadow_coverage,
        "provenienze_tp": provenienze_tp,
    }
