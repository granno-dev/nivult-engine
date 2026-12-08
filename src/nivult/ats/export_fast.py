from __future__ import annotations

import datetime as dt
import json
import time
from multiprocessing import Pool

import psycopg

from .export_io import riga_orjson
from .export_quality import aggiorna_indice
from .export_sidecar import _FETCH_SQL, CLEANER_VERSION, CONTENT_HASH_SQL, _clean_row
from .source_type import PUBLIC_BOARD_PLATFORMS, STAFFING_PLATFORMS
from .testo import pulito

_DUP_SQL = """
WITH gruppi AS MATERIALIZED (
 SELECT duplicate_key FROM ats_jobs WHERE expired_at IS NULL AND duplicate_key IS NOT NULL
 GROUP BY duplicate_key HAVING count(*)>1
), classificati AS MATERIALIZED (
 SELECT j.id,j.duplicate_key,first_value(j.id) OVER (
  PARTITION BY j.duplicate_key ORDER BY COALESCE(j.created_at,j.posted_at,j.fetched_at),j.id) winner
 FROM ats_jobs j JOIN gruppi g ON g.duplicate_key=j.duplicate_key WHERE j.expired_at IS NULL
), winners AS MATERIALIZED (SELECT id,duplicate_key FROM classificati WHERE id=winner),
losers AS MATERIALIZED (SELECT id,duplicate_key FROM classificati WHERE id<>winner),
fonti AS MATERIALIZED (
 SELECT w.id,w.duplicate_key,jsonb_agg(jsonb_build_object(
  'id',k.id,'ats',k.platform_id,'company_slug',k.slug,'url',k.url,'posted_at',k.posted_at,
  'status',CASE WHEN k.expired_at IS NULL THEN 'active' ELSE 'expired' END)
  ORDER BY k.posted_at DESC NULLS LAST,k.id) job_sources
 FROM winners w JOIN ats_jobs k ON k.duplicate_key=w.duplicate_key AND k.id<>w.id
 GROUP BY w.id,w.duplicate_key
)
SELECT 'loser',id,NULL::jsonb FROM losers
UNION ALL SELECT 'fonte',id,job_sources FROM fonti
"""
_TECH_SQL = """SELECT jt.job_id,array_agg(DISTINCT c.canonical_name ORDER BY c.canonical_name)
 FROM job_technologies jt JOIN technology_catalog c ON c.technology_id=jt.technology_id
 WHERE c.status='published' GROUP BY jt.job_id"""

_MAIN_FROM = """FROM ats_jobs j
 LEFT JOIN ats_jobs_export_clean ec ON ec.job_id=j.id
 LEFT JOIN ats_jobs_export_outbox o ON o.job_id=j.id
 LEFT JOIN offerte_dettagli d ON d.job_id=j.id
 LEFT JOIN job_classifications x ON x.job_id=j.id
 LEFT JOIN sintesi_finali sf ON sf.job_id=j.id
 WHERE j.expired_at IS NULL"""
_MAIN_SELECT = """SELECT encode(convert_to(jsonb_build_array(
 j.id,j.title,j.platform_id,j.slug,NULL,j.url,j.country,j.city,j.location,j.lang,
 j.seniority,j.remote,j.skills,j.salary_min,j.salary_max,j.salary_currency,j.posted_at,
 COALESCE(j.created_at,j.posted_at,j.fetched_at),j.fetched_at,NULL,x.family,j.employment_type,
 j.languages_required,j.external_id,j.department,j.orario,j.durata,j.salary_period,j.salary_da,
 j.posted_at_estimated,NULL,NULL,sf.da,d.management_level,d.is_decision_maker,d.shift_schedule,
 d.work_hours,d.is_urgently_hiring,d.benefits,NULL,d.valid_through,d.state,d.postal_code,
 d.latitude,d.longitude,d.geo_da,d.applicants_count,d.is_easy_apply,NULL,j.content_updated_at,
 NULL,NULL,ec.raw_company_name,ec.raw_company_fallback,ec.description,ec.salary_text,ec.summary,
 ec.job_id,ec.cleaner_version,ec.content_hash,(o.job_id IS NOT NULL),
 """ + CONTENT_HASH_SQL + ")::text,'UTF8'),'hex') " + _MAIN_FROM

_WORK_BENCH = None
_WORK_PROJECTION = None


def carica_companies(conn) -> dict:
    return {(r[0], r[1]): (pulito(r[2]), r[3], r[4]) for r in conn.execute(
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


def _data(value, date_only=False):
    if value is None:
        return None
    parsed = dt.datetime.fromisoformat(value)
    return parsed.date() if date_only else parsed


def _valid(row) -> bool:
    return (row[57] is not None and not row[60] and row[58] == CLEANER_VERSION
            and row[59] == row[61])


def _complete_row(row, misses, companies, dup_fonti, technologies):
    values = list(row)
    job_id = values[0]
    clean = _valid(values)
    miss = misses.get(job_id, (None, None, None, None, None))
    raw_name = values[52] if clean else miss[0]
    raw_fallback = values[53] if clean else miss[1]
    company = companies.get((values[2], values[3]))
    source_type = _source_type(company, values[2])
    live_name = company[0] if company else None
    values[4] = raw_name if source_type == "aggregator" else live_name or raw_name or raw_fallback
    values[19] = values[54] if clean else miss[2]
    values[39] = values[55] if clean else miss[3]
    values[31] = values[56] if clean else miss[4]
    values[30] = technologies.get(job_id, [])
    values[48] = dup_fonti.get(job_id, [])
    values[50] = source_type
    values[51] = company[2] if company else None
    for index in (16, 17, 18, 49):
        values[index] = _data(values[index])
    values[40] = _data(values[40], date_only=True)
    return values, True


def _resolve_misses(conn, rows):
    ids = [row[0] for row in rows if not _valid(row)]
    if not ids:
        return {}
    raw = conn.execute(_FETCH_SQL + " WHERE j.id=ANY(%s) ORDER BY j.id", (ids,)).fetchall()
    return {str(r[0]): r[3:7] for r in (_clean_row(row) for row in raw)}


def merge_indice(dest: dict, source: dict) -> None:
    for key, incoming in source.items():
        if key not in dest:
            dest[key] = incoming
            continue
        current = dest[key]
        current["active_jobs"] += incoming["active_jobs"]
        current["jobs_posted_30d"] += incoming["jobs_posted_30d"]
        if incoming["company"] is not None and (current["company"] is None
                                                or incoming["company"] < current["company"]):
            current["company"] = incoming["company"]
        for field in ("countries", "domains", "skills"):
            for name, count in incoming[field].items():
                current[field][name] = current[field].get(name, 0) + count
        current["languages"].update(incoming["languages"])
        for tech, value in incoming["technologies"].items():
            target = current["technologies"].setdefault(
                tech, {"jobs": 0, "first": None, "last": None})
            target["jobs"] += value["jobs"]
            if value["first"] is not None and (target["first"] is None
                                               or value["first"] < target["first"]):
                target["first"] = value["first"]
            if value["last"] is not None and (target["last"] is None
                                              or value["last"] > target["last"]):
                target["last"] = value["last"]
        if incoming["first_seen"] is not None and (current["first_seen"] is None
                                                   or incoming["first_seen"] < current["first_seen"]):
            current["first_seen"] = incoming["first_seen"]
        if incoming["last_seen"] is not None and (current["last_seen"] is None
                                                  or incoming["last_seen"] > current["last_seen"]):
            current["last_seen"] = incoming["last_seen"]


def _init_worker(bench, projection):
    global _WORK_BENCH, _WORK_PROJECTION
    _WORK_BENCH, _WORK_PROJECTION = bench, projection


def _process_chunk(rows):
    from .esporta import _riga_attiva
    indice = {}
    records = []
    output = []
    for values, precleaned in rows:
        record = _riga_attiva(values, _WORK_BENCH, _WORK_PROJECTION,
                              technology_source="job_technologies", precleaned=precleaned)
        records.append(record)
        output.append(riga_orjson(record))
        aggiorna_indice(indice, record)
    return b"".join(output), indice, records


def _copy_lines(copy):
    buffer = b""
    for data in copy:
        buffer += bytes(data)
        lines = buffer.split(b"\n")
        buffer = lines.pop()
        for line in lines:
            if line:
                yield json.loads(bytes.fromhex(line.decode()))
    if buffer:
        yield json.loads(bytes.fromhex(buffer.decode()))


def _chunks(rows, size):
    chunk = []
    for row in rows:
        chunk.append(row)
        if len(chunk) == size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk


def stream_fast(dsn: str, selection_ids, bench, projection, *, chunk_size: int = 2000,
                workers: int = 4, snapshot: str | None = None):
    started = time.monotonic()
    with psycopg.connect(dsn, autocommit=True) as conn:
        if snapshot:
            from psycopg import sql as pg_sql
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                pg_sql.Literal(snapshot)))
        with Pool(workers, initializer=_init_worker, initargs=(bench, projection)) as pool:
            companies = carica_companies(conn)
            dup_started = time.monotonic()
            dup_losers = set()
            dup_fonti = {}
            for kind, job_id, sources in conn.execute(_DUP_SQL).fetchall():
                if kind == "loser":
                    dup_losers.add(str(job_id))
                else:
                    dup_fonti[str(job_id)] = sources
            dup_seconds = time.monotonic() - dup_started
            tech_started = time.monotonic()
            technologies = {str(job_id): values for job_id, values in
                            conn.execute(_TECH_SQL).fetchall()}
            tech_seconds = time.monotonic() - tech_started
            stream_fast.stats = {"dup_seconds": round(dup_seconds, 3),
                                 "tech_seconds": round(tech_seconds, 3),
                                 "startup_seconds": round(time.monotonic() - started, 3)}
            where = " AND j.id=ANY(%s)" if selection_ids is not None else ""
            params = (selection_ids,) if selection_ids is not None else ()
            conn.execute("SET work_mem='512MB'")
            conn.execute("SET max_parallel_workers_per_gather=0")
            with psycopg.connect(dsn, autocommit=True) as miss_conn:
                if snapshot:
                    miss_conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
                    miss_conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                        pg_sql.Literal(snapshot)))
                with conn.cursor() as cur, \
                        cur.copy("COPY (" + _MAIN_SELECT + where + ") TO STDOUT", params) as copy:
                    def prepared():
                        for chunk in _chunks(_copy_lines(copy), chunk_size):
                            chunk = [row for row in chunk if row[0] not in dup_losers]
                            if not chunk:
                                continue
                            misses = _resolve_misses(miss_conn, chunk)
                            yield [_complete_row(row, misses, companies, dup_fonti,
                                                 technologies) for row in chunk]
                    pending = []
                    for chunk in prepared():
                        pending.append(pool.apply_async(_process_chunk, (chunk,)))
                        if len(pending) >= workers * 2:
                            yield pending.pop(0).get()
                    for result in pending:
                        yield result.get()
                if snapshot:
                    miss_conn.execute("COMMIT")
        if snapshot:
            conn.execute("COMMIT")
