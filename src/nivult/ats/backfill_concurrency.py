"""Primitive condivise per backfill keyset e scritture live non bloccanti."""
from __future__ import annotations

import re
import time

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ALLOWED_TYPES = frozenset({"uuid", "text", "bigint", "integer", "numeric", "real", "boolean"})
_RETRY_CODES = ("40P01", "55P03")


def connect(dsn: str):
    return psycopg.connect(
        dsn, autocommit=True, prepare_threshold=None, row_factory=dict_row)


def set_lock_timeout(conn, seconds: int = 2) -> None:
    if seconds not in (2, 3):
        raise ValueError("lock_timeout backfill deve essere 2s o 3s")
    conn.execute("SELECT set_config('lock_timeout', %s, false)", (f"{seconds}s",))


def keyset_rows(conn, *, first_sql: str, after_sql: str, after, first_params=(), after_params=()):
    """Esegue due statement stabili, mai una variante NULL OR cursore."""
    if after is None:
        return conn.execute(first_sql, first_params).fetchall()
    return conn.execute(after_sql, after_params).fetchall()


def next_after(rows):
    return str(max(row["id"] for row in rows)) if rows else None


def write_with_retry(conn, callback, stats: dict, *, max_attempts: int = 5):
    for attempt in range(max_attempts):
        try:
            with conn.transaction():
                return callback()
        except (psycopg.errors.DeadlockDetected, psycopg.errors.LockNotAvailable) as exc:
            conn.rollback()
            code = exc.sqlstate
            key = "retry_40P01" if code == "40P01" else "retry_55P03"
            stats[key] = stats.get(key, 0) + 1
            if attempt + 1 == max_attempts:
                raise
            time.sleep(min(0.1 * 2**attempt, 2.0))
    raise AssertionError("retry esaurito senza eccezione")


def locked_update_jsonb(
        conn, *, table: str, records: list[dict], fields: dict[str, str],
        pk: str = "id", extra_sets: dict[str, str] | None = None) -> set[str]:
    """Blocca solo righe realmente diverse, in ordine PK, senza trattenere Python."""
    if not records:
        return set()
    for name in (table, pk, *fields):
        if not _IDENT.fullmatch(name):
            raise ValueError(f"identificatore SQL non valido: {name}")
    for tipo in fields.values():
        if tipo not in _ALLOWED_TYPES:
            raise ValueError(f"tipo incoming non consentito: {tipo}")
    columns = list(fields)
    declarations = ", ".join([f"{pk} uuid", *(f"{name} {fields[name]}" for name in columns)])
    guard = " OR ".join(f"t.{name} IS DISTINCT FROM i.{name}" for name in columns)
    assignments = {name: f"i.{name}" for name in columns}
    assignments.update(extra_sets or {})
    for expression in assignments.values():
        if not re.fullmatch(r"i\.[a-z_][a-z0-9_]*|now\(\)", expression):
            raise ValueError(f"assignment non consentito: {expression}")
    set_sql = ", ".join(f"{name}={value}" for name, value in assignments.items())
    sql = f"""
        WITH incoming AS (
          SELECT * FROM jsonb_to_recordset(%s::jsonb) AS x({declarations})
        ), locked AS MATERIALIZED (
          SELECT t.{pk} FROM {table} t JOIN incoming i ON i.{pk}=t.{pk}
          WHERE {guard}
          ORDER BY t.{pk}
          FOR NO KEY UPDATE OF t SKIP LOCKED
        )
        UPDATE {table} t SET {set_sql}
        FROM locked l JOIN incoming i ON i.{pk}=l.{pk}
        WHERE t.{pk}=l.{pk}
        RETURNING t.{pk}
    """
    rows = conn.execute(sql, (Jsonb(records),)).fetchall()
    return {str(row[pk] if isinstance(row, dict) else row[0]) for row in rows}


def skipped_ids(incoming_ids, updated_ids) -> set[str]:
    return set(incoming_ids) - set(updated_ids)
