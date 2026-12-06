"""Backfill e pubblicazione anti-picchi delle tecnologie Wave 3B."""
from __future__ import annotations

import argparse
import json
import os
import time

from .backfill_concurrency import connect as connect_backfill
from .backfill_concurrency import (
    keyset_rows,
    next_after,
    set_lock_timeout,
    write_with_retry,
)
from .backfill_wave3a import GuardiaRisorse
from .golden_gate import GoldenRegressionGate
from .tech_matcher import CATALOGO, TechMatcher, Technology

_STOPWORDS = frozenset({
    "and", "or", "the", "for", "with", "from", "into", "cloud", "data",
    "software", "developer", "engineer", "manager", "senior", "junior",
})
_SEARCH_DOC = """to_tsvector('simple', j.title || ' ' ||
    COALESCE(NULLIF(j.raw->>'description', ''), NULLIF(j.raw->>'content', ''),
             NULLIF(j.raw->>'descriptionHtml', ''), NULLIF(j.raw->>'descriptionPlain', ''),
             NULLIF(j.raw->>'externalDescription', ''), NULLIF(j.raw->>'jobDescription', ''),
             NULLIF(j.raw->>'job_description', ''), NULLIF(j.raw->>'Job_Description', ''),
             NULLIF(j.raw->>'body', ''), NULLIF(j.raw->>'content_html', ''),
             NULLIF(j.raw->>'description_html', ''), NULLIF(j.raw->>'descriptionBody', ''),
             NULLIF(j.raw->>'text', ''), NULLIF(j.raw->'_jobposting'->>'description', ''),
             NULLIF(j.raw->>'ShortDescriptionStr', '')))"""


def fts_eligible(alias: str) -> bool:
    return (
        len(alias) >= 3
        and all(parte.isalnum() for parte in alias.split())
        and all(parte.casefold() not in _STOPWORDS for parte in alias.split())
        and all(parte.isascii() for parte in alias)
    )


def _tecnologia(conn, technology_id: int) -> Technology:
    row = conn.execute("""
        SELECT public_slug, canonical_name FROM technology_catalog WHERE technology_id=%s
    """, (technology_id,)).fetchone()
    if row is None:
        raise ValueError(f"tecnologia {technology_id} inesistente")
    aliases = [r["alias"] for r in conn.execute(
        "SELECT alias FROM technology_aliases WHERE technology_id=%s ORDER BY alias_id",
        (technology_id,)).fetchall()]
    rule_row = conn.execute(
        "SELECT rule_name FROM technology_context_rules WHERE technology_id=%s "
        "ORDER BY rule_id LIMIT 1", (technology_id,)).fetchone()
    base = next((t for t in CATALOGO if t.slug == row["public_slug"]), None)
    return Technology(
        row["public_slug"], row["canonical_name"],
        tuple(dict.fromkeys([*aliases, *(base.aliases if base else [])])),
        published=True,
        rule=rule_row["rule_name"] if rule_row else (base.rule if base else None),
    )


def _matcher(conn, technology_id: int) -> TechMatcher:
    nuova = _tecnologia(conn, technology_id)
    per_slug = {voce.slug: voce for voce in CATALOGO}
    for row in conn.execute(
            "SELECT technology_id FROM technology_catalog WHERE status='published'"):
        if row["technology_id"] != technology_id:
            voce = _tecnologia(conn, row["technology_id"])
            per_slug[voce.slug] = voce
    per_slug[nuova.slug] = nuova
    return TechMatcher(per_slug.values())


def _alias(conn, technology_id: int) -> list[str]:
    voce = _tecnologia(conn, technology_id)
    return list(dict.fromkeys(voce.patterns))


def _lotti(conn, technology_id: int, alias: str | None, after: str | None, batch_size: int):
    select = """
        SELECT j.id, j.title, j.posted_at,
               COALESCE((SELECT v FROM unnest(ARRAY[
                 j.raw->>'description', j.raw->>'content', j.raw->>'descriptionHtml',
                 j.raw->>'descriptionPlain', j.raw->>'externalDescription',
                 j.raw->>'jobDescription', j.raw->>'job_description',
                 j.raw->>'Job_Description', j.raw->>'body', j.raw->>'content_html',
                 j.raw->>'description_html', j.raw->>'descriptionBody', j.raw->>'text',
                 j.raw->'_jobposting'->>'description', j.raw->>'ShortDescriptionStr']) v
                 WHERE length(v) >= 80 LIMIT 1), '') AS description
        FROM ats_jobs j
    """
    predicate = f"WHERE {_SEARCH_DOC} @@ plainto_tsquery('simple', %s)" if alias else ""
    first_sql = f"{select} {predicate} ORDER BY j.id LIMIT %s"
    after_predicate = f"{predicate} AND j.id > %s" if predicate else "WHERE j.id > %s"
    after_sql = f"{select} {after_predicate} ORDER BY j.id LIMIT %s"
    return keyset_rows(
        conn, first_sql=first_sql, after_sql=after_sql, after=after,
        first_params=((alias, batch_size) if alias else (batch_size,)),
        after_params=((alias, after, batch_size) if alias else (after, batch_size)),
    )


def _prepara_lotto(matcher: TechMatcher, slug: str, righe) -> dict:
    match_ids = []
    valori = []
    completati = []
    for row in righe:
        matches = matcher.extract(f"{row['title']}\n{row['description']}")
        if slug in matches:
            match_ids.append(row["id"])
            valori.append((row["id"], row["posted_at"], row["posted_at"]))
        completati.append(row["id"])
    return {"match_ids": match_ids, "values": valori, "completed": completati}


def _scrive_lotto(
        conn, technology_id: int, prepared: dict, *, alias: str, after: str,
        persist_cursor: bool = True) -> list:
    completati = prepared["completed"]
    valori = prepared["values"]
    match_ids = set(prepared["match_ids"])
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('nivult.skip_content_updated', 'on', true)")
        cur.execute("SELECT set_config('nivult.skip_enrichment_invalidation', 'on', true)")
        cur.executemany("""
            INSERT INTO technology_backfill (technology_id, job_id, status)
            VALUES (%s, %s, 'pending') ON CONFLICT (technology_id, job_id) DO NOTHING
        """, [(technology_id, job_id) for job_id in completati])
        if valori:
            cur.executemany("""
                INSERT INTO job_technologies
                  (job_id, technology_id, first_posted_at, last_posted_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (job_id, technology_id) DO UPDATE SET
                  first_posted_at=LEAST(job_technologies.first_posted_at, EXCLUDED.first_posted_at),
                  last_posted_at=GREATEST(job_technologies.last_posted_at, EXCLUDED.last_posted_at)
                WHERE ROW(job_technologies.first_posted_at, job_technologies.last_posted_at)
                  IS DISTINCT FROM ROW(
                    LEAST(job_technologies.first_posted_at, EXCLUDED.first_posted_at),
                    GREATEST(job_technologies.last_posted_at, EXCLUDED.last_posted_at))
            """, [(job_id, technology_id, first, last) for job_id, first, last in valori])
        cur.executemany("""
            UPDATE technology_backfill
            SET status='done',
                matched_at=CASE WHEN %s THEN COALESCE(matched_at, now()) ELSE NULL END
            WHERE technology_id=%s AND job_id=%s
        """, [
            (job_id in match_ids, technology_id, job_id)
            for job_id in completati
        ])
        if persist_cursor:
            cur.execute("""
                INSERT INTO technology_backfill_cursor
                  (technology_id, alias, after_job_id, updated_at)
                VALUES (%s, %s, %s, now())
                ON CONFLICT (technology_id, alias) DO UPDATE SET
                  after_job_id=EXCLUDED.after_job_id, updated_at=now()
            """, (technology_id, alias, after))
    return prepared["match_ids"]


def _golden(matcher: TechMatcher, nuovo_slug: str, match_count: int):
    casi = {
        "Reggio Emilia": (),
        "Spark joy": (),
        "Rust prevention": (),
        "Chef de Partie": (),
        "Snowflake SQL": ("snowflake",),
        "Oracle Database": ("oracle",),
    }
    hard = []
    for testo, attesi in casi.items():
        ottenuti = set(matcher.extract(testo))
        if testo == "Reggio Emilia" and ottenuti:
            hard.append(f"Reggio Emilia esposta come tecnologia: {ottenuti}")
        for slug in attesi:
            if slug not in ottenuti:
                hard.append(f"omonimo curato perso: {testo} -> {slug}")
        if testo == "Reggio Emilia" and nuovo_slug in ottenuti:
            hard.append("candidato geografico nel matcher")
    if match_count < 1:
        hard.append("nessun match reale nel backfill")
    baseline = {"technology": {slug: 20 for slug in ("python", "snowflake", "oracle")}}
    candidate = {"technology": dict(baseline["technology"])}
    candidate["technology"][nuovo_slug] = candidate["technology"].get(nuovo_slug, 0) + 1
    gate = GoldenRegressionGate(supporto_minimo=1)
    return gate.evaluate(
        baseline, candidate, hard_errors=tuple(hard),
        allowed_additions={"technology": frozenset({nuovo_slug})})


def _pulizia_gin(conn) -> None:
    for name in ("ats_jobs_search_covering_idx", "ats_jobs_search_us_v3_idx"):
        row = conn.execute(
            "SELECT reloptions FROM pg_class WHERE relname=%s", (name,)).fetchone()
        if row is None:
            continue
        options = row["reloptions"] or []
        if "fastupdate=off" not in options and "fastupdate=false" not in options:
            conn.execute("SELECT gin_clean_pending_list(%s::regclass)", (f"public.{name}",))


def esegui(
        dsn: str, technology_id: int, *, apply: bool = False,
        batch_size: int = 1000, sleep_ms: int = 50, check_every: int = 10,
        min_free_gb: float = 10, dead_tup_limit: int = 100_000,
        disk_path: str = "/", vacuum: bool = True) -> dict:
    stats = {
        "technology_id": technology_id, "dry_run": not apply,
        "selected": 0, "matched": 0, "updated": 0, "published": False,
    }
    with connect_backfill(dsn) as conn:
        set_lock_timeout(conn)
        stato = conn.execute(
            "SELECT status FROM technology_catalog WHERE technology_id=%s",
            (technology_id,)).fetchone()
        if stato is None:
            raise ValueError(f"tecnologia {technology_id} inesistente")
        if stato["status"] == "published":
            stats["published"] = True
            return stats
        if stato["status"] != "pending_backfill":
            raise RuntimeError(f"stato tecnologia non pubblicabile: {stato['status']}")
        matcher = _matcher(conn, technology_id)
        slug = _tecnologia(conn, technology_id).slug
        guardia = GuardiaRisorse(
            conn, min_free_gb=min_free_gb, dead_tup_limit=dead_tup_limit,
            long_xact_seconds=300, disk_path=disk_path, vacuum=vacuum)
        if apply:
            guardia.check()
        cursor_supported = conn.execute(
            "SELECT to_regclass('public.technology_backfill_cursor')",
        ).fetchone()["to_regclass"] is not None
        matched_ids = set()
        for alias in _alias(conn, technology_id):
            alias_fts = alias if fts_eligible(alias) else None
            cursore = conn.execute("""
                SELECT after_job_id FROM technology_backfill_cursor
                WHERE technology_id=%s AND alias=%s
            """, (technology_id, alias)).fetchone() if cursor_supported else None
            after = str(cursore["after_job_id"]) if cursore else None
            lotti = 0
            while True:
                righe = _lotti(conn, technology_id, alias_fts, after, batch_size)
                if not righe:
                    break
                after = next_after(righe)
                stats["selected"] += len(righe)
                prepared = _prepara_lotto(matcher, slug, righe)
                if apply:
                    matched_ids.update(write_with_retry(
                        conn,
                        lambda prepared=prepared, alias=alias, after=after: _scrive_lotto(
                            conn, technology_id, prepared, alias=alias, after=after,
                            persist_cursor=cursor_supported),
                        stats,
                    ))
                else:
                    matched_ids.update(prepared["match_ids"])
                stats["matched"] = len(matched_ids)
                stats["updated"] = len(matched_ids) if apply else 0
                lotti += 1
                if len(righe) < batch_size:
                    break
                if apply and lotti % check_every == 0:
                    guardia.check()
                if sleep_ms:
                    time.sleep(sleep_ms / 1000)
        if not apply:
            return stats
        _pulizia_gin(conn)
        stats["matched"] = conn.execute(
            "SELECT count(*) FROM job_technologies WHERE technology_id=%s",
            (technology_id,),
        ).fetchone()["count"]
        golden = _golden(matcher, slug, stats["matched"])
        conn.execute("""
            INSERT INTO technology_publication_gate (technology_id, passed, report)
            VALUES (%s, %s, %s::jsonb)
            ON CONFLICT (technology_id) DO UPDATE SET passed=EXCLUDED.passed, report=EXCLUDED.report
        """, (technology_id, golden.passed, json.dumps(golden.to_dict())))
        if not golden.passed:
            stats["golden"] = golden.to_dict()
            return stats
        conn.execute("SELECT technology_publish(%s)", (technology_id,))
        from .tech_sync import _drena_pubblicazioni
        stats.update(_drena_pubblicazioni(
            conn, batch_size=batch_size, sleep_ms=sleep_ms,
            check_every=check_every, guardia=guardia, stats=stats))
        stats["published"] = True
        stats["golden"] = golden.to_dict()
        stats["remaining"] = residui(conn, technology_id)
    return stats


def residui(conn, technology_id: int) -> int:
    return conn.execute(
        "SELECT count(*) FROM technology_backfill WHERE technology_id=%s AND status<>'done'",
        (technology_id,)).fetchone()["count"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nivult.ats.backfill_wave3b")
    parser.add_argument("technology_id", type=int)
    parser.add_argument("--dsn", default=os.environ.get("ATS_DATABASE_URL"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--sleep-ms", type=int, default=50)
    parser.add_argument("--check-every", type=int, default=10)
    parser.add_argument("--min-free-gb", type=float, default=10)
    parser.add_argument("--dead-tup-limit", type=int, default=100_000)
    parser.add_argument("--disk-path", default="/")
    parser.add_argument("--no-vacuum", action="store_true")
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("serve --dsn oppure ATS_DATABASE_URL")
    result = esegui(
        args.dsn, args.technology_id, apply=args.apply, batch_size=args.batch_size,
        sleep_ms=args.sleep_ms, check_every=args.check_every,
        min_free_gb=args.min_free_gb, dead_tup_limit=args.dead_tup_limit,
        disk_path=args.disk_path, vacuum=not args.no_vacuum)
    print(result)
    return 0 if result.get("published") or args.dry_run else 1


if __name__ == "__main__":
    raise SystemExit(main())
