from __future__ import annotations

from .export_sidecar import (
    CLEANER_VERSION,
    CONTENT_HASH_SQL,
    RAW_COMPANY_FALLBACK_SQL,
    RAW_COMPANY_NAME_SQL,
    RAW_DESCRIPTION_SQL,
)
from .source_type import PUBLIC_BOARD_PLATFORMS, STAFFING_PLATFORMS
from .testo import pulito

_PAGE_SQL = f"""
WITH pagina AS MATERIALIZED (
    SELECT j.id,j.duplicate_key FROM ats_jobs j
    {{where}} {{seguito}}
    ORDER BY j.id LIMIT %s
), tec AS MATERIALIZED (
    SELECT jt.job_id,array_agg(DISTINCT c.canonical_name ORDER BY c.canonical_name) tecnologie
      FROM pagina p
      JOIN job_technologies jt ON jt.job_id=p.id
      JOIN technology_catalog c ON c.technology_id=jt.technology_id
     WHERE c.status='published' GROUP BY jt.job_id
), fonti AS MATERIALIZED (
    SELECT p.id job_id,jsonb_agg(jsonb_build_object(
        'id',k.id,'ats',k.platform_id,'company_slug',k.slug,'url',k.url,
        'posted_at',k.posted_at,'status',CASE WHEN k.expired_at IS NULL
            THEN 'active' ELSE 'expired' END)
        ORDER BY k.posted_at DESC NULLS LAST,k.id) job_sources
      FROM pagina p
      JOIN ats_jobs k ON k.duplicate_key=p.duplicate_key AND k.id<>p.id
     WHERE p.duplicate_key IS NOT NULL GROUP BY p.id
)
SELECT j.id,j.title,j.platform_id,j.slug,{RAW_COMPANY_NAME_SQL},
       j.url,j.country,j.city,j.location,j.lang,j.seniority,j.remote,j.skills,
       j.salary_min,j.salary_max,j.salary_currency,j.posted_at,
       COALESCE(j.created_at,j.posted_at,j.fetched_at),j.fetched_at,
       {RAW_DESCRIPTION_SQL},x.family,j.employment_type,j.languages_required,
       j.external_id,j.department,j.orario,j.durata,j.salary_period,j.salary_da,
       j.posted_at_estimated,t.tecnologie,sf.sintesi,sf.da,
       d.management_level,d.is_decision_maker,d.shift_schedule,d.work_hours,
       d.is_urgently_hiring,d.benefits,d.salary_text,d.valid_through,d.state,
       d.postal_code,d.latitude,d.longitude,d.geo_da,d.applicants_count,d.is_easy_apply,
       fo.job_sources,j.content_updated_at,NULL,NULL,
       {RAW_COMPANY_NAME_SQL},{RAW_COMPANY_FALLBACK_SQL},
       ec.raw_company_name,ec.raw_company_fallback,ec.description,
       ec.salary_text,ec.summary,(ec.job_id IS NOT NULL AND o.job_id IS NULL)
  FROM pagina p
  JOIN ats_jobs j ON j.id=p.id
  LEFT JOIN job_classifications x ON x.job_id=j.id
  LEFT JOIN sintesi_finali sf ON sf.job_id=j.id
  LEFT JOIN offerte_dettagli d ON d.job_id=j.id
  LEFT JOIN ats_jobs_export_clean ec ON ec.job_id=j.id
   AND ec.content_hash={CONTENT_HASH_SQL} AND ec.cleaner_version='{CLEANER_VERSION}'
  LEFT JOIN ats_jobs_export_outbox o ON o.job_id=j.id
  LEFT JOIN tec t ON t.job_id=j.id
  LEFT JOIN fonti fo ON fo.job_id=j.id
 ORDER BY j.id
"""


def carica_companies(conn) -> dict:
    return {(r[0], r[1]): (r[2], r[3], r[4]) for r in conn.execute(
        "SELECT platform_id,slug,company_name,source_type,site_domain FROM ats_companies"
    ).fetchall()}


def _source_type(company, platform_id: str) -> str:
    if company and company[1]:
        return company[1]
    if platform_id in PUBLIC_BOARD_PLATFORMS:
        return "public_board"
    if platform_id in STAFFING_PLATFORMS:
        return "staffing"
    return "direct"


def _complete_row(row, companies):
    values = list(row)
    company = companies.get((values[2], values[3]))
    source_type = _source_type(company, values[2])
    clean = values[59]
    raw_name = values[54] if clean else values[52]
    raw_fallback = values[55] if clean else values[53]
    if source_type == "aggregator":
        values[4] = raw_name
    else:
        live_name = pulito(company[0]) if clean and company and company[0] else (
            company[0] if company else None)
        values[4] = live_name or raw_name or raw_fallback
    if clean:
        values[19] = values[56]
        values[39] = values[57]
        values[31] = values[58]
    values[50] = source_type
    values[51] = company[2] if company else None
    return values, bool(clean)


def blocchi_fast(conn, where: str, companies: dict, params=(), *,
                 page_size: int = 10000, massimo: int | None = None):
    dopo = None
    while True:
        limite = min(page_size, massimo) if massimo is not None else page_size
        seguito = "AND j.id > %s" if dopo is not None else ""
        values = (*params, *((dopo,) if dopo is not None else ()), limite)
        sql = _PAGE_SQL.format(where=where, seguito=seguito)
        rows = conn.execute(sql, values).fetchall()
        if not rows:
            break
        yield [_complete_row(row, companies) for row in rows]
        if len(rows) < limite or massimo is not None:
            break
        dopo = rows[-1][0]
