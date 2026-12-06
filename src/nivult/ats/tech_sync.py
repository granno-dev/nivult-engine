"""Sincronizzazione massiva e incrementale del catalogo tecnologie Wave 3B."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from dataclasses import dataclass

from .backfill_concurrency import connect as connect_backfill
from .backfill_concurrency import keyset_rows, set_lock_timeout, write_with_retry
from .backfill_wave3a import GuardiaRisorse
from .backfill_wave3b import _golden
from .tech_matcher import TechMatcher, Technology

_LOCK_KEY = 0x4E49565654454342
_STATE_FIELDS = """
    singleton, catalog_hash, backfill_after, backfill_watermark, backfill_completed_at,
    incremental_watermark, incremental_target, incremental_cursor_at, incremental_cursor_id,
    updated_at
"""
_JOB_SELECT = """
    SELECT j.id, j.title, j.posted_at, j.content_updated_at, j.expired_at,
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
UPSERT_JOB_TECHNOLOGIES = """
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
"""
DELETE_JOB_TECHNOLOGIES = """
    DELETE FROM job_technologies
    WHERE job_id=%s AND technology_id=ANY(%s::bigint[])
      AND NOT (technology_id=ANY(%s::bigint[]))
"""


@dataclass(frozen=True, slots=True)
class Catalogo:
    matcher: TechMatcher
    catalog_hash: str
    id_per_slug: dict[str, int]
    pending: tuple[tuple[int, str], ...]
    managed_ids: tuple[int, ...]


def hash_definizioni(definizioni: list[dict]) -> str:
    payload = json.dumps(
        definizioni, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _leggi_catalogo(conn, *, published_only: bool = False) -> Catalogo:
    rows = conn.execute("""
        SELECT c.technology_id, c.public_slug, c.canonical_name, c.status,
               COALESCE((SELECT jsonb_agg(a.alias ORDER BY a.alias_id)
                         FROM technology_aliases a WHERE a.technology_id=c.technology_id),
                        '[]'::jsonb) AS aliases,
               (SELECT r.rule_name FROM technology_context_rules r
                WHERE r.technology_id=c.technology_id ORDER BY r.rule_id LIMIT 1) AS rule_name
        FROM technology_catalog c
        WHERE c.status IN ('pending_backfill', 'published')
        ORDER BY c.technology_id
    """).fetchall()
    definizioni = []
    voci = []
    id_per_slug = {}
    pending = []
    for row in rows:
        aliases = tuple(row["aliases"] or ())
        definizioni.append({
            "technology_id": row["technology_id"],
            "public_slug": row["public_slug"],
            "canonical_name": row["canonical_name"],
            "aliases": list(aliases),
            "rule_name": row["rule_name"],
        })
        if published_only and row["status"] != "published":
            continue
        voci.append(Technology(
            row["public_slug"], row["canonical_name"], aliases,
            published=True, rule=row["rule_name"],
        ))
        id_per_slug[row["public_slug"]] = row["technology_id"]
        if row["status"] == "pending_backfill":
            pending.append((row["technology_id"], row["public_slug"]))
    return Catalogo(
        TechMatcher(voci), hash_definizioni(definizioni), id_per_slug,
        tuple(pending), tuple(sorted(id_per_slug.values())),
    )


def _stato(conn):
    return conn.execute(
        f"SELECT {_STATE_FIELDS} FROM technology_sync_state WHERE singleton=true",
    ).fetchone()


def _upper_sicuro(conn):
    row = conn.execute("""
        SELECT min(limite) AS upper FROM (
          SELECT now() AS limite
          UNION ALL
          SELECT a.xact_start FROM pg_stat_activity a
          WHERE a.datname=current_database() AND a.pid<>pg_backend_pid()
            AND a.xact_start IS NOT NULL
          UNION ALL
          SELECT p.prepared FROM pg_prepared_xacts p
          WHERE p.database=current_database()
        ) limiti
    """).fetchone()
    if row is None or row["upper"] is None:
        raise RuntimeError("upper incrementale non disponibile")
    return row["upper"]


def _stato_backfill(conn, catalogo: Catalogo, *, apply: bool, stats: dict):
    corrente = _stato(conn)
    if corrente is not None and corrente["catalog_hash"] == catalogo.catalog_hash:
        return corrente
    upper = _upper_sicuro(conn)
    row = conn.execute(
        "SELECT id AS watermark FROM ats_jobs WHERE expired_at IS NULL "
        "ORDER BY id DESC LIMIT 1",
    ).fetchone()
    watermark = row["watermark"] if row else None
    if not apply:
        return {
            "singleton": True, "catalog_hash": catalogo.catalog_hash,
            "backfill_after": None, "backfill_watermark": watermark,
            "backfill_completed_at": None, "incremental_watermark": upper,
            "incremental_target": None, "incremental_cursor_at": None,
            "incremental_cursor_id": None,
        }

    def inizializza():
        conn.execute("""
            INSERT INTO technology_sync_state (
              singleton, catalog_hash, backfill_after, backfill_watermark,
              backfill_completed_at, incremental_watermark, incremental_target,
              incremental_cursor_at, incremental_cursor_id, updated_at)
            VALUES (true, %s, NULL, %s, NULL, %s, NULL, NULL, NULL, now())
            ON CONFLICT (singleton) DO UPDATE SET
              catalog_hash=EXCLUDED.catalog_hash,
              backfill_after=NULL,
              backfill_watermark=EXCLUDED.backfill_watermark,
              backfill_completed_at=NULL,
              incremental_watermark=EXCLUDED.incremental_watermark,
              incremental_target=NULL,
              incremental_cursor_at=NULL,
              incremental_cursor_id=NULL,
              updated_at=now()
            WHERE technology_sync_state.catalog_hash
              IS DISTINCT FROM EXCLUDED.catalog_hash
        """, (catalogo.catalog_hash, watermark, upper))
        return _stato(conn)

    return write_with_retry(conn, inizializza, stats)


def _lotti_backfill(conn, stato: dict, batch_size: int):
    watermark = stato["backfill_watermark"]
    if watermark is None:
        return []
    after = stato["backfill_after"]
    predicate = "WHERE j.expired_at IS NULL AND j.id <= %s::uuid"
    first_sql = f"{_JOB_SELECT} {predicate} ORDER BY j.id LIMIT %s"
    after_sql = f"{_JOB_SELECT} {predicate} AND j.id > %s::uuid ORDER BY j.id LIMIT %s"
    return keyset_rows(
        conn, first_sql=first_sql, after_sql=after_sql, after=after,
        first_params=(watermark, batch_size),
        after_params=(watermark, after, batch_size),
    )


def _prepara_righe(righe, matcher: TechMatcher, catalogo: Catalogo) -> dict:
    valori = []
    jobs = []
    per_tecnologia: dict[int, int] = {}
    for row in righe:
        testo = f"{row['title']}\n{row['description']}"
        if row["expired_at"] is None:
            slugs = matcher.extract(testo)
            desired = sorted({catalogo.id_per_slug[slug] for slug in slugs})
        else:
            desired = []
        job_id = str(row["id"])
        for technology_id in desired:
            valori.append((job_id, technology_id, row["posted_at"], row["posted_at"]))
            per_tecnologia[technology_id] = per_tecnologia.get(technology_id, 0) + 1
        jobs.append((job_id, list(catalogo.managed_ids), desired))
    return {"values": valori, "jobs": jobs, "per_technology": per_tecnologia}


def _scrivi_job_technologies(cur, prepared: dict, *, suppress: bool) -> dict[str, int]:
    if suppress:
        cur.execute("SELECT set_config('nivult.skip_content_updated', 'on', true)")
        cur.execute("SELECT set_config('nivult.skip_enrichment_invalidation', 'on', true)")
    updated = 0
    deleted = 0
    if prepared["values"]:
        cur.executemany(UPSERT_JOB_TECHNOLOGIES, prepared["values"])
        updated = max(cur.rowcount, 0)
    if not suppress and prepared["jobs"] and prepared["jobs"][0][1]:
        cur.executemany(DELETE_JOB_TECHNOLOGIES, prepared["jobs"])
        deleted = max(cur.rowcount, 0)
    return {"updated": updated, "deleted": deleted}


def _scrivi_lotto_backfill(conn, prepared: dict, after: str, catalog_hash: str) -> dict:
    with conn.cursor() as cur:
        risultato = _scrivi_job_technologies(cur, prepared, suppress=True)
        cur.execute("""
            UPDATE technology_sync_state SET backfill_after=%s, updated_at=now()
            WHERE singleton=true AND catalog_hash=%s AND backfill_completed_at IS NULL
        """, (after, catalog_hash))
        if cur.rowcount != 1:
            raise RuntimeError("stato backfill cambiato durante il checkpoint")
        return risultato


def _completa_backfill(conn, catalog_hash: str, stats: dict) -> None:
    def completa():
        cur = conn.execute("""
            UPDATE technology_sync_state SET backfill_completed_at=now(), updated_at=now()
            WHERE singleton=true AND catalog_hash=%s AND backfill_completed_at IS NULL
        """, (catalog_hash,))
        if cur.rowcount != 1:
            raise RuntimeError("stato backfill cambiato durante il completamento")

    write_with_retry(conn, completa, stats)


def _conteggi_pending(conn, pending: tuple[tuple[int, str], ...]) -> dict[int, int]:
    if not pending:
        return {}
    ids = [technology_id for technology_id, _ in pending]
    rows = conn.execute("""
        SELECT c.technology_id, count(jt.job_id) AS matched
        FROM technology_catalog c
        LEFT JOIN job_technologies jt ON jt.technology_id=c.technology_id
        WHERE c.technology_id=ANY(%s::bigint[])
        GROUP BY c.technology_id
    """, (ids,)).fetchall()
    return {row["technology_id"]: row["matched"] for row in rows}


def _valuta_gate(catalogo: Catalogo, conteggi: dict[int, int]) -> dict[int, dict]:
    risultati = {}
    for technology_id, slug in catalogo.pending:
        golden = _golden(catalogo.matcher, slug, conteggi.get(technology_id, 0))
        report = golden.to_dict()
        report["catalog_hash"] = catalogo.catalog_hash
        risultati[technology_id] = report
    return risultati


def _registra_gate_e_pubblica(
        conn, catalogo: Catalogo, reports: dict[int, dict], *, publish: bool,
        stats: dict) -> dict:
    def atomico():
        with conn.cursor() as cur:
            cur.execute(
                "LOCK TABLE technology_catalog, technology_aliases, "
                "technology_context_rules IN SHARE MODE",
            )
        corrente = _leggi_catalogo(conn)
        stato = _stato(conn)
        if (corrente.catalog_hash != catalogo.catalog_hash or stato is None
                or stato["catalog_hash"] != catalogo.catalog_hash
                or stato["backfill_completed_at"] is None):
            return {"registered": False, "published": [], "hash_current": False}
        pending_ids = {technology_id for technology_id, _ in corrente.pending}
        if set(reports) != pending_ids:
            return {"registered": False, "published": [], "hash_current": True}
        with conn.cursor() as cur:
            for technology_id, report in reports.items():
                cur.execute("""
                    INSERT INTO technology_publication_gate (technology_id, passed, report)
                    VALUES (%s, %s, %s::jsonb)
                    ON CONFLICT (technology_id) DO UPDATE SET
                      passed=EXCLUDED.passed, report=EXCLUDED.report, created_at=now()
                """, (technology_id, report["passed"], json.dumps(report)))
            published = []
            if publish and all(report["passed"] for report in reports.values()):
                for technology_id, _ in corrente.pending:
                    cur.execute("SELECT technology_publish(%s)", (technology_id,))
                    published.append(technology_id)
            return {"registered": True, "published": published, "hash_current": True}

    return write_with_retry(conn, atomico, stats)


def _drena_lotto_pubblicazioni(conn, batch_size: int) -> list:
    with conn.cursor() as cur:
        rows = cur.execute("""
            SELECT job_id FROM technology_publication_pending
            ORDER BY queued_at, job_id
            LIMIT %s
            FOR UPDATE SKIP LOCKED
        """, (batch_size,)).fetchall()
        if not rows:
            return []
        job_ids = [row["job_id"] for row in rows]
        for job_id in job_ids:
            cur.execute("SELECT job_technologies_ripubblica_job(%s)", (job_id,))
        cur.execute("""
            DELETE FROM technology_publication_pending
            WHERE job_id=ANY(%s::uuid[])
        """, (job_ids,))
        if cur.rowcount != len(job_ids):
            raise RuntimeError("coda pubblicazioni cambiata durante il drain")
        return job_ids


def _drena_pubblicazioni(
        conn, *, batch_size: int, sleep_ms: int, check_every: int,
        guardia: GuardiaRisorse, stats: dict) -> dict:
    propagated = 0
    batches = 0
    while True:
        job_ids = write_with_retry(
            conn, lambda: _drena_lotto_pubblicazioni(conn, batch_size), stats)
        if not job_ids:
            break
        propagated += len(job_ids)
        batches += 1
        if batches % check_every == 0:
            guardia.check()
        if len(job_ids) < batch_size:
            break
        if sleep_ms:
            time.sleep(sleep_ms / 1000)
    remaining = conn.execute(
        "SELECT count(*) AS remaining FROM technology_publication_pending",
    ).fetchone()["remaining"]
    return {"propagated": propagated, "propagation_remaining": remaining}


def _backfill(
        conn, *, apply: bool, publish_catalog: bool, batch_size: int, sleep_ms: int,
        check_every: int, guardia: GuardiaRisorse) -> dict:
    catalogo = _leggi_catalogo(conn)
    stats = {
        "mode": "backfill", "dry_run": not apply, "catalog_hash": catalogo.catalog_hash,
        "selected": 0, "matched": 0, "updated": 0, "deleted": 0, "batches": 0,
        "published": [], "gates": {}, "propagated": 0, "propagation_remaining": None,
    }
    stato = _stato_backfill(conn, catalogo, apply=apply, stats=stats)
    while stato["backfill_completed_at"] is None:
        righe = _lotti_backfill(conn, stato, batch_size)
        if not righe:
            break
        after = str(righe[-1]["id"])
        prepared = _prepara_righe(righe, catalogo.matcher, catalogo)
        stats["selected"] += len(righe)
        stats["matched"] += len(prepared["values"])
        stats["batches"] += 1
        for technology_id, count in prepared["per_technology"].items():
            stats.setdefault("matches_by_technology", {})
            stats["matches_by_technology"][technology_id] = (
                stats["matches_by_technology"].get(technology_id, 0) + count)
        if apply:
            scritto = write_with_retry(
                conn,
                lambda prepared=prepared, after=after: _scrivi_lotto_backfill(
                    conn, prepared, after, catalogo.catalog_hash),
                stats,
            )
            stats["updated"] += scritto["updated"]
            stats["deleted"] += scritto["deleted"]
        stato["backfill_after"] = after
        if stats["batches"] % check_every == 0 and apply:
            guardia.check()
        if len(righe) < batch_size:
            break
        if sleep_ms:
            time.sleep(sleep_ms / 1000)
    if apply:
        if stato["backfill_completed_at"] is None:
            _completa_backfill(conn, catalogo.catalog_hash, stats)
            stato = _stato(conn)
        conn.execute("ANALYZE public.job_technologies")
    stats["backfill_completed"] = stato["backfill_completed_at"] is not None
    if not apply:
        stats["would_complete"] = True
    corrente = _leggi_catalogo(conn)
    stats["hash_current"] = corrente.catalog_hash == catalogo.catalog_hash
    if stats["hash_current"] and (not apply or stats["backfill_completed"]):
        conteggi = (
            _conteggi_pending(conn, catalogo.pending)
            if apply or stato["backfill_completed_at"] is not None
            else stats.get("matches_by_technology", {})
        )
        reports = _valuta_gate(catalogo, conteggi)
        stats["gates"] = {str(key): value for key, value in reports.items()}
        if apply:
            pubblicazione = _registra_gate_e_pubblica(
                conn, catalogo, reports, publish=publish_catalog, stats=stats)
            stats.update({
                "published": pubblicazione["published"],
                "hash_current": pubblicazione["hash_current"],
            })
    if apply:
        stats.update(_drena_pubblicazioni(
            conn, batch_size=batch_size, sleep_ms=sleep_ms,
            check_every=check_every, guardia=guardia, stats=stats))
    return stats


def _stato_incrementale(conn, catalogo: Catalogo, *, apply: bool, stats: dict):
    stato = _stato(conn)
    if (stato is None or stato["catalog_hash"] != catalogo.catalog_hash
            or stato["backfill_completed_at"] is None):
        raise RuntimeError("incrementale richiede backfill completo con hash catalogo corrente")
    if stato["incremental_target"] is not None:
        return stato
    lower = stato["incremental_watermark"]
    if lower is None:
        raise RuntimeError("watermark incrementale iniziale assente")
    upper = _upper_sicuro(conn)
    if upper <= lower:
        return stato
    if not apply:
        nuovo = dict(stato)
        nuovo["incremental_target"] = upper
        return nuovo

    def fissa_target():
        cur = conn.execute("""
            UPDATE technology_sync_state
            SET incremental_target=%s, incremental_cursor_at=NULL,
                incremental_cursor_id=NULL, updated_at=now()
            WHERE singleton=true AND catalog_hash=%s AND incremental_target IS NULL
              AND incremental_watermark=%s
        """, (upper, catalogo.catalog_hash, lower))
        if cur.rowcount != 1:
            raise RuntimeError("target incrementale cambiato concorrentemente")
        return _stato(conn)

    return write_with_retry(conn, fissa_target, stats)


def _lotti_incrementali(conn, stato: dict, batch_size: int):
    lower = stato["incremental_watermark"]
    target = stato["incremental_target"]
    cursor_at = stato["incremental_cursor_at"]
    cursor_id = stato["incremental_cursor_id"]
    predicate = (
        "WHERE j.content_updated_at >= %s::timestamptz "
        "AND j.content_updated_at < %s::timestamptz"
    )
    after_predicate = (
        f"{predicate} AND (j.content_updated_at, j.id) > "
        "(%s::timestamptz, %s::uuid)"
    )
    first_sql = (
        f"{_JOB_SELECT} {predicate} ORDER BY j.content_updated_at, j.id LIMIT %s"
    )
    after_sql = (
        f"{_JOB_SELECT} {after_predicate} "
        "ORDER BY j.content_updated_at, j.id LIMIT %s"
    )
    return keyset_rows(
        conn, first_sql=first_sql, after_sql=after_sql, after=cursor_at,
        first_params=(lower, target, batch_size),
        after_params=(lower, target, cursor_at, cursor_id, batch_size),
    )


def _scrivi_lotto_incrementale(
        conn, prepared: dict, cursor_at, cursor_id: str, catalog_hash: str) -> dict:
    with conn.cursor() as cur:
        risultato = _scrivi_job_technologies(cur, prepared, suppress=False)
        cur.execute("""
            UPDATE technology_sync_state
            SET incremental_cursor_at=%s, incremental_cursor_id=%s, updated_at=now()
            WHERE singleton=true AND catalog_hash=%s AND incremental_target IS NOT NULL
        """, (cursor_at, cursor_id, catalog_hash))
        if cur.rowcount != 1:
            raise RuntimeError("stato incrementale cambiato durante il checkpoint")
        return risultato


def _completa_incrementale(conn, stato: dict, catalog_hash: str, stats: dict) -> None:
    target = stato["incremental_target"]

    def completa():
        cur = conn.execute("""
            UPDATE technology_sync_state
            SET incremental_watermark=incremental_target, incremental_target=NULL,
                incremental_cursor_at=NULL, incremental_cursor_id=NULL, updated_at=now()
            WHERE singleton=true AND catalog_hash=%s AND incremental_target=%s
        """, (catalog_hash, target))
        if cur.rowcount != 1:
            raise RuntimeError("target incrementale cambiato durante il completamento")

    write_with_retry(conn, completa, stats)


def _incrementale(
        conn, *, apply: bool, batch_size: int, sleep_ms: int, check_every: int,
        guardia: GuardiaRisorse) -> dict:
    catalogo = _leggi_catalogo(conn, published_only=True)
    stats = {
        "mode": "incremental", "dry_run": not apply, "catalog_hash": catalogo.catalog_hash,
        "selected": 0, "matched": 0, "expired": 0, "updated": 0, "deleted": 0,
        "batches": 0, "completed": False,
    }
    stato = _stato_incrementale(conn, catalogo, apply=apply, stats=stats)
    target = stato["incremental_target"]
    stats["target"] = target
    if target is None or target <= stato["incremental_watermark"]:
        stats["waiting_for_safe_upper"] = True
        return stats
    while True:
        righe = _lotti_incrementali(conn, stato, batch_size)
        if not righe:
            break
        cursor_at = righe[-1]["content_updated_at"]
        cursor_id = str(righe[-1]["id"])
        prepared = _prepara_righe(righe, catalogo.matcher, catalogo)
        stats["selected"] += len(righe)
        stats["matched"] += len(prepared["values"])
        stats["expired"] += sum(row["expired_at"] is not None for row in righe)
        stats["batches"] += 1
        if apply:
            scritto = write_with_retry(
                conn,
                lambda prepared=prepared, cursor_at=cursor_at, cursor_id=cursor_id:
                    _scrivi_lotto_incrementale(
                        conn, prepared, cursor_at, cursor_id, catalogo.catalog_hash),
                stats,
            )
            stats["updated"] += scritto["updated"]
            stats["deleted"] += scritto["deleted"]
        stato["incremental_cursor_at"] = cursor_at
        stato["incremental_cursor_id"] = cursor_id
        if stats["batches"] % check_every == 0 and apply:
            guardia.check()
        if len(righe) < batch_size:
            break
        if sleep_ms:
            time.sleep(sleep_ms / 1000)
    stats["would_complete"] = not apply
    if apply:
        _completa_incrementale(conn, stato, catalogo.catalog_hash, stats)
        stato = _stato(conn)
        stats["completed"] = stato["incremental_target"] is None
        stats["watermark"] = stato["incremental_watermark"]
    return stats


def esegui(
        dsn: str, *, mode: str, apply: bool = False, publish_catalog: bool = False,
        batch_size: int = 1000, sleep_ms: int = 50, check_every: int = 10,
        min_free_gb: float = 10, dead_tup_limit: int = 100_000,
        disk_path: str = "/", vacuum: bool = True) -> dict:
    if mode not in {"backfill", "incremental"}:
        raise ValueError("mode deve essere backfill o incremental")
    if not 1 <= batch_size <= 10_000:
        raise ValueError("batch_size deve essere fra 1 e 10000")
    if sleep_ms < 0 or check_every < 1:
        raise ValueError("sleep_ms non negativo e check_every positivo")
    if publish_catalog and mode != "backfill":
        raise ValueError("publish-catalog disponibile solo in backfill")
    with connect_backfill(dsn) as conn:
        set_lock_timeout(conn)
        locked = conn.execute(
            "SELECT pg_try_advisory_lock(%s)", (_LOCK_KEY,),
        ).fetchone()
        if not locked["pg_try_advisory_lock"]:
            raise RuntimeError("un altro tech_sync detiene l'advisory lock")
        try:
            guardia = GuardiaRisorse(
                conn, min_free_gb=min_free_gb, dead_tup_limit=dead_tup_limit,
                long_xact_seconds=300, disk_path=disk_path, vacuum=vacuum)
            if apply:
                guardia.check()
            if mode == "backfill":
                return _backfill(
                    conn, apply=apply, publish_catalog=publish_catalog,
                    batch_size=batch_size, sleep_ms=sleep_ms, check_every=check_every,
                    guardia=guardia)
            return _incrementale(
                conn, apply=apply, batch_size=batch_size, sleep_ms=sleep_ms,
                check_every=check_every, guardia=guardia)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_KEY,))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nivult.ats.tech_sync")
    parser.add_argument("--mode", choices=("backfill", "incremental"), required=True)
    parser.add_argument("--dsn", default=os.environ.get("ATS_DATABASE_URL"))
    azione = parser.add_mutually_exclusive_group()
    azione.add_argument("--apply", action="store_true")
    azione.add_argument("--dry-run", action="store_true")
    parser.add_argument("--publish-catalog", action="store_true")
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
    try:
        result = esegui(
            args.dsn, mode=args.mode, apply=args.apply,
            publish_catalog=args.publish_catalog, batch_size=args.batch_size,
            sleep_ms=args.sleep_ms, check_every=args.check_every,
            min_free_gb=args.min_free_gb, dead_tup_limit=args.dead_tup_limit,
            disk_path=args.disk_path, vacuum=not args.no_vacuum)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, default=str))
    if args.publish_catalog and args.apply:
        pending = set(result["gates"])
        published = {str(value) for value in result["published"]}
        return 0 if pending == published and result["propagation_remaining"] == 0 else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
