from __future__ import annotations

import time
import uuid
from contextlib import nullcontext
from multiprocessing import Pool

import psycopg

from .fonti_escluse import escludi_sql
from .testo import pulito

CLEANER_VERSION = "pulito-v1"
RAW_COMPANY_NAME_SQL = "NULLIF(btrim(j.raw->'company'->>'name'), '')"
RAW_COMPANY_FALLBACK_SQL = """COALESCE(
    NULLIF(btrim(j.raw->'hiringOrganization'->>'name'), ''),
    NULLIF(btrim(j.raw->'_jobposting'->'hiringOrganization'->>'name'), ''),
    NULLIF(btrim(j.raw->'employer'->>'name'), ''),
    NULLIF(btrim(j.raw->'entreprise'->>'nom'), ''),
    NULLIF(btrim(j.raw->>'firma'), ''),
    NULLIF(btrim(j.raw->>'company_name'), ''),
    NULLIF(btrim(j.raw->>'Company_Name'), ''))"""
RAW_DESCRIPTION_SQL = """COALESCE((SELECT v FROM unnest(ARRAY[
    j.raw->>'description', j.raw->>'content', j.raw->>'descriptionHtml',
    j.raw->>'descriptionPlain', j.raw->>'externalDescription',
    j.raw->>'jobDescription', j.raw->>'job_description',
    j.raw->>'Job_Description', j.raw->>'body', j.raw->>'content_html',
    j.raw->>'description_html', j.raw->>'descriptionBody', j.raw->>'text',
    j.raw->'_jobposting'->>'description', j.raw->>'ShortDescriptionStr'
]) v WHERE length(v) >= 80 LIMIT 1), '')"""
CONTENT_HASH_SQL = """encode(sha256(convert_to(jsonb_build_array(
    j.platform_id, j.slug, d.salary_text, sf.sintesi)::text, 'UTF8')), 'hex')"""

_FETCH_SQL = f"""
    SELECT j.id, {CONTENT_HASH_SQL}, {RAW_COMPANY_NAME_SQL},
           {RAW_COMPANY_FALLBACK_SQL}, {RAW_DESCRIPTION_SQL},
           d.salary_text, sf.sintesi
      FROM ats_jobs j
      LEFT JOIN offerte_dettagli d ON d.job_id=j.id
      LEFT JOIN sintesi_finali sf ON sf.job_id=j.id
"""


def _clean_row(row):
    job_id, content_hash, company, fallback, description, salary_text, summary = row
    return (job_id, content_hash, CLEANER_VERSION, pulito(company), pulito(fallback),
            pulito(description), pulito(salary_text), pulito(summary))


def stratified_ids(conn, limit: int) -> list[uuid.UUID]:
    return [r[0] for r in conn.execute(f"""
        WITH ranked AS (
            SELECT j.id, row_number() OVER (PARTITION BY j.platform_id ORDER BY j.id) rn
              FROM ats_jobs j WHERE j.expired_at IS NULL
                AND {escludi_sql('j.platform_id')}
        ), bounded AS (
            SELECT id, rn, ceil(%s::numeric /
                (SELECT count(DISTINCT platform_id) FROM ats_jobs
                  WHERE expired_at IS NULL AND {escludi_sql('platform_id')})) cap
              FROM ranked
        ), selected AS (
            SELECT id FROM bounded WHERE rn <= cap
        ), completed AS (
            SELECT id, 0 priority FROM selected
            UNION ALL
            SELECT r.id, 1 FROM ranked r
            LEFT JOIN selected s ON s.id=r.id WHERE s.id IS NULL
        )
        SELECT id FROM completed ORDER BY priority,id LIMIT %s
    """, (limit, limit)).fetchall()]


def _store_batch(conn, rows, sync_started_at) -> None:
    with conn.transaction():
        conn.execute("SET LOCAL synchronous_commit=off")
        conn.execute("SET LOCAL work_mem='64MB'")
        conn.execute("SET LOCAL jit=off")
        conn.execute("CREATE TEMP TABLE _export_clean_batch "
                     "(LIKE ats_jobs_export_clean INCLUDING DEFAULTS) ON COMMIT DROP")
        with conn.cursor() as cur, cur.copy("""COPY _export_clean_batch
                (job_id,content_hash,cleaner_version,raw_company_name,
                 raw_company_fallback,description,salary_text,summary)
                FROM STDIN""") as copy:
            for row in rows:
                copy.write_row(row)
        conn.execute("""INSERT INTO ats_jobs_export_clean
                (job_id,content_hash,cleaner_version,raw_company_name,
                 raw_company_fallback,description,salary_text,summary)
            SELECT job_id,content_hash,cleaner_version,raw_company_name,
                   raw_company_fallback,description,salary_text,summary
              FROM _export_clean_batch
            ON CONFLICT (job_id) DO UPDATE SET
                content_hash=EXCLUDED.content_hash,
                cleaner_version=EXCLUDED.cleaner_version,
                raw_company_name=EXCLUDED.raw_company_name,
                raw_company_fallback=EXCLUDED.raw_company_fallback,
                description=EXCLUDED.description,
                salary_text=EXCLUDED.salary_text,
                summary=EXCLUDED.summary,
                built_at=now()""")
        conn.execute("""DELETE FROM ats_jobs_export_outbox o
            USING _export_clean_batch b
            WHERE o.job_id=b.job_id AND o.queued_at <= %s""", (sync_started_at,))


def backfill_ids(conn, ids: list[uuid.UUID], *, batch_size: int = 2000,
                 workers: int = 3) -> dict:
    started = time.monotonic()
    done = 0
    with Pool(workers) if workers > 1 else nullcontext() as pool:
        for offset in range(0, len(ids), batch_size):
            batch = ids[offset:offset + batch_size]
            sync_started_at = conn.execute("SELECT now()").fetchone()[0]
            rows = conn.execute(_FETCH_SQL + " WHERE j.id=ANY(%s) ORDER BY j.id",
                                (batch,)).fetchall()
            cleaned = pool.map(_clean_row, rows) if pool else [_clean_row(r) for r in rows]
            _store_batch(conn, cleaned, sync_started_at)
            done += len(cleaned)
    return {"rows": done, "seconds": round(time.monotonic() - started, 3),
            "rows_per_second": round(done / max(time.monotonic() - started, 0.001), 1)}


def backfill(dsn: str, *, limit: int = 0, batch_size: int = 2000,
             workers: int = 3) -> dict:
    with psycopg.connect(dsn, autocommit=True) as conn:
        if limit:
            ids = stratified_ids(conn, limit)
        else:
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM ats_jobs WHERE expired_at IS NULL ORDER BY id").fetchall()]
        return backfill_ids(conn, ids, batch_size=batch_size, workers=workers)


def _ctid_worker(args):
    dsn, ids, batch_size = args
    if not ids:
        return {"rows": 0, "seconds": 0.0, "rows_per_second": 0.0}
    with psycopg.connect(dsn, autocommit=True) as conn:
        return backfill_ids(conn, ids, batch_size=batch_size, workers=1)


def backfill_ctid(dsn: str, *, limit: int = 0, batch_size: int = 2000,
                  workers: int = 4) -> dict:
    with psycopg.connect(dsn, autocommit=True) as conn:
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM ats_jobs WHERE expired_at IS NULL LIMIT %s",
            (limit or 9223372036854775807,)).fetchall()]
    started = time.monotonic()
    size = (len(ids) + workers - 1) // workers
    chunks = [ids[offset:offset + size] for offset in range(0, len(ids), size)]
    with Pool(workers) as pool:
        results = pool.map(_ctid_worker, [(dsn, chunk, batch_size) for chunk in chunks])
    elapsed = time.monotonic() - started
    return {"rows": sum(r["rows"] for r in results), "seconds": round(elapsed, 3),
            "rows_per_second": round(len(ids) / max(elapsed, 0.001), 1),
            "workers": workers, "worker_results": results}


def sync(dsn: str, *, limit: int = 25000, batch_size: int = 2000,
         workers: int = 3) -> dict:
    with psycopg.connect(dsn, autocommit=True) as conn:
        ids = [r[0] for r in conn.execute(f"""
            SELECT j.id FROM ats_jobs j
            LEFT JOIN ats_jobs_export_clean ec ON ec.job_id=j.id
            LEFT JOIN ats_jobs_export_outbox o ON o.job_id=j.id
            LEFT JOIN offerte_dettagli d ON d.job_id=j.id
            LEFT JOIN sintesi_finali sf ON sf.job_id=j.id
            WHERE j.expired_at IS NULL AND (
                o.job_id IS NOT NULL OR ec.job_id IS NULL
                OR ec.content_hash<>{CONTENT_HASH_SQL}
                OR ec.cleaner_version<>'{CLEANER_VERSION}')
            ORDER BY j.id LIMIT %s
        """, (limit,)).fetchall()]
        result = backfill_ids(conn, ids, batch_size=batch_size, workers=workers)
        result["pruned"] = conn.execute("""DELETE FROM ats_jobs_export_clean ec
            WHERE NOT EXISTS (SELECT 1 FROM ats_jobs j
                WHERE j.id=ec.job_id AND j.expired_at IS NULL)""").rowcount
        return result


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    import os
    parser = argparse.ArgumentParser(prog="nivult.ats.export_sidecar")
    parser.add_argument("--sync", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--batch-size", type=int, default=2000)
    parser.add_argument("--workers", type=int, default=3, choices=(1, 2, 3, 4))
    parser.add_argument("--ctid", action="store_true")
    args = parser.parse_args(argv)
    dsn = os.environ["ATS_DATABASE_URL"]
    result = (sync(dsn, limit=args.limit or 25000, batch_size=args.batch_size,
                   workers=args.workers) if args.sync else
              backfill_ctid(dsn, limit=args.limit, batch_size=args.batch_size,
                            workers=args.workers) if args.ctid else
              backfill(dsn, limit=args.limit, batch_size=args.batch_size,
                       workers=args.workers))
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
