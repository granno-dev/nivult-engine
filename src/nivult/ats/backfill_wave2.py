"""Backfill online dell'Ondata 2; dry-run di default, --apply per scrivere."""

from __future__ import annotations

import argparse
import os
import time

import psycopg

INDICI = (
    "ats_jobs_assenze_idx",
    "ats_jobs_zombie_idx",
    "ats_jobs_content_updated_idx",
)
CONSTRAINTS = ("ats_jobs_posted_at_minima_check", "ats_jobs_absence_count_check")


def _count(conn, sql: str) -> int:
    return conn.execute(sql).fetchone()[0]


def _residui(conn) -> tuple[int, int]:
    active = _count(
        conn,
        "SELECT count(*) FROM ats_jobs WHERE active_since IS NULL AND expired_at IS NULL",
    )
    date = _count(
        conn,
        "SELECT count(*) FROM ats_jobs WHERE posted_at IS NOT NULL "
        "AND (posted_at < TIMESTAMPTZ '2020-01-01 00:00:00+00' "
        "OR posted_at > now() + interval '2 days')",
    )
    return active, date


def _indici_pronti(conn) -> list[str]:
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 102"
    ).fetchone()
    if not applied:
        raise RuntimeError("0102 non risulta applicata")
    problemi = []
    for name in INDICI:
        row = conn.execute(
            "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)",
            (f"public.{name}",),
        ).fetchone()
        if not row or row[0] is not True:
            problemi.append(name)
    return problemi


_BATCH_A_FIRST_SQL = """
WITH batch AS MATERIALIZED (
    SELECT id
    FROM ats_jobs
    WHERE active_since IS NULL
      AND expired_at IS NULL
      AND (posted_at IS NULL OR (
          posted_at >= TIMESTAMPTZ '2020-01-01 00:00:00+00'
          AND posted_at <= now() + interval '2 days'
      ))
    ORDER BY id
    LIMIT %s
    FOR NO KEY UPDATE SKIP LOCKED
)
UPDATE ats_jobs AS j
SET active_since = COALESCE(j.created_at, j.fetched_at, now())
FROM batch
WHERE j.id = batch.id
RETURNING j.id
"""

_BATCH_A_AFTER_SQL = """
WITH batch AS MATERIALIZED (
    SELECT id
    FROM ats_jobs
    WHERE id > %s AND
          active_since IS NULL
      AND expired_at IS NULL
      AND (posted_at IS NULL OR (
          posted_at >= TIMESTAMPTZ '2020-01-01 00:00:00+00'
          AND posted_at <= now() + interval '2 days'
      ))
    ORDER BY id
    LIMIT %s
    FOR NO KEY UPDATE SKIP LOCKED
)
UPDATE ats_jobs AS j
SET active_since = COALESCE(j.created_at, j.fetched_at, now())
FROM batch
WHERE j.id = batch.id
RETURNING j.id
"""

_BACKOFF = (0.3, 0.6, 1.2, 2.0, 3.0)


def _batch(
    conn, step: str, batch_size: int, after: str | None
) -> tuple[int, str | None, bool]:
    if step == "A":
        if after is None:
            rows = conn.execute(_BATCH_A_FIRST_SQL, (batch_size,)).fetchall()
        else:
            rows = conn.execute(_BATCH_A_AFTER_SQL, (after, batch_size)).fetchall()
        if not rows:
            return 0, None, True
        next_after = str(max(row[0] for row in rows))
        return len(rows), next_after, len(rows) < batch_size

    condition = (
        "posted_at IS NOT NULL AND "
        "(posted_at < TIMESTAMPTZ '2020-01-01 00:00:00+00' "
        "OR posted_at > now() + interval '2 days')"
    )
    keyset = "AND id > %s" if after else ""
    params = ([after] if after else []) + [batch_size]
    rows = conn.execute(
        f"SELECT id FROM ats_jobs WHERE {condition} {keyset} ORDER BY id LIMIT %s",
        params,
    ).fetchall()
    if not rows:
        return 0, None, True
    ids = [row[0] for row in rows]
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('nivult.skip_content_updated', 'on', true)")
        result = cur.execute(
            "UPDATE ats_jobs SET posted_at = greatest("
            "TIMESTAMPTZ '2020-01-01 00:00:00+00', "
            "least(now(), COALESCE(created_at, fetched_at, now()))), "
            "posted_at_estimated = true WHERE id = ANY(%s::uuid[]) "
            f"AND {condition} RETURNING id",
            (ids,),
        )
        updated = result.rowcount
    return updated, str(rows[-1][0]), len(rows) < batch_size


def esegui(
    dsn: str,
    *,
    batch_size: int = 5000,
    sleep_ms: int = 50,
    apply: bool = False,
    steps: str = "ABC",
) -> dict:
    if not 1 <= batch_size <= 10_000:
        raise ValueError("batch_size deve essere fra 1 e 10000")
    stats = {
        "dry_run": not apply,
        "updated": {"A": 0, "B": 0},
        "batches": {"A": 0, "B": 0},
        "passes": {"A": 0, "B": 0},
        "retries": {
            "A": {"40P01": 0, "55P03": 0},
            "B": {"40P01": 0, "55P03": 0},
        },
        "validated": [],
    }
    with psycopg.connect(dsn) as conn:
        if not apply:
            stats["remaining_a"], stats["remaining_b"] = _residui(conn)
            if "C" in steps:
                try:
                    stats["indexes_invalid_or_missing"] = _indici_pronti(conn)
                except RuntimeError as exc:
                    stats["indexes_invalid_or_missing"] = [str(exc)]
            print(stats)
            return stats

        for step in "BA":
            if step not in steps:
                continue
            after = None
            pass_number = 0
            while True:
                pass_number += 1
                stats["passes"][step] = pass_number
                while True:
                    for attempt in range(len(_BACKOFF) + 1):
                        try:
                            updated, next_after, pass_done = _batch(
                                conn, step, batch_size, after
                            )
                        except (
                            psycopg.errors.DeadlockDetected,
                            psycopg.errors.LockNotAvailable,
                        ) as exc:
                            conn.rollback()
                            if attempt == len(_BACKOFF):
                                raise
                            delay = _BACKOFF[attempt]
                            stats["retries"][step][exc.sqlstate] += 1
                            print(
                                f"backfill retry step={step} sqlstate={exc.sqlstate} "
                                f"retry={attempt + 1} after={after} sleep={delay}",
                                flush=True,
                            )
                            time.sleep(delay)
                            continue
                        conn.commit()
                        break

                    if updated:
                        stats["updated"][step] += updated
                        stats["batches"][step] += 1
                        print(
                            f"backfill batch step={step} pass={pass_number} "
                            f"batch={stats['batches'][step]} updated={updated} "
                            f"total={stats['updated'][step]} after={next_after}",
                            flush=True,
                        )
                    if pass_done:
                        break
                    after = next_after
                    if sleep_ms:
                        time.sleep(sleep_ms / 1000)

                if step != "A":
                    break
                remaining = _count(
                    conn,
                    "SELECT count(*) FROM ats_jobs "
                    "WHERE active_since IS NULL AND expired_at IS NULL",
                )
                print(
                    f"backfill pass step=A pass={pass_number} remaining={remaining}",
                    flush=True,
                )
                if not remaining:
                    break
                if pass_number > 5:
                    raise RuntimeError(
                        f"backfill A incompleto dopo 5 pass di chiusura: {remaining}"
                    )
                time.sleep(1)
                after = None

        stats["remaining_a"], stats["remaining_b"] = _residui(conn)
        if "C" in steps:
            if stats["remaining_a"] or stats["remaining_b"]:
                raise RuntimeError(f"backfill incompleto: {stats}")
            problemi = _indici_pronti(conn)
            if problemi:
                raise RuntimeError(f"indici mancanti o invalidi: {problemi}")
            for constraint in CONSTRAINTS:
                with conn.transaction():
                    conn.execute(f"ALTER TABLE ats_jobs VALIDATE CONSTRAINT {constraint}")
                stats["validated"].append(constraint)
        conn.commit()
    print(stats)
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nivult.ats.backfill_wave2")
    parser.add_argument("--dsn", default=os.environ.get("ATS_DATABASE_URL"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="esegui i backfill; default dry-run")
    mode.add_argument("--dry-run", action="store_true", help="solo conteggi, nessuna scrittura")
    parser.add_argument("--batch-size", type=int, default=5000)
    parser.add_argument("--sleep-ms", type=int, default=50)
    parser.add_argument("--steps", choices=("A", "B", "C", "AB", "ABC"), default="ABC")
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("serve --dsn oppure ATS_DATABASE_URL")
    esegui(
        args.dsn,
        batch_size=args.batch_size,
        sleep_ms=args.sleep_ms,
        apply=args.apply,
        steps=args.steps,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
