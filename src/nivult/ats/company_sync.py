"""Caricamento bulk idempotente del Golden Record su PostgreSQL."""
from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from .company_claims import CLAIM_COLUMNS
from .company_golden import (
    GOLDEN_COLUMNS,
    MEMBER_COLUMNS,
    POLICY_COLUMNS,
    BuildResult,
)

_CLAIM_KEY = ("entity_key", "attribute", "source", "source_record_id", "value_hash")
_MEMBER_CONFLICT = (
    "golden_id", "entity_key", "ats_company_id", "domain_id", "link_method",
    "link_status", "confidence", "evidence", "linked_at",
)


def _json_default(value: Any) -> str:
    if isinstance(value, (dt.date, dt.datetime, uuid.UUID)):
        return value.isoformat()
    return str(value)


def _canonical(row: Mapping[str, Any]) -> str:
    return json.dumps(row, sort_keys=True, default=_json_default, ensure_ascii=False)


def _dedupe(
    rows: Iterable[Mapping[str, Any]],
    key_columns: tuple[str, ...],
) -> list[dict[str, Any]]:
    selected: dict[tuple[Any, ...], dict[str, Any]] = {}
    for source in rows:
        row = dict(source)
        key = tuple(row.get(column) for column in key_columns)
        previous = selected.get(key)
        if previous is None or _canonical(row) > _canonical(previous):
            selected[key] = row
    return [selected[key] for key in sorted(selected, key=lambda item: tuple(str(v) for v in item))]


def _copy_rows(cur, target: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> str:
    temp = f"tmp_{target}_{uuid.uuid4().hex}"
    cur.execute(
        f"CREATE TEMP TABLE {temp} (LIKE {target} INCLUDING DEFAULTS) ON COMMIT DROP"
    )
    if rows:
        with cur.copy(f"COPY {temp} ({', '.join(columns)}) FROM STDIN") as copy:
            for row in rows:
                copy.write_row([row.get(column) for column in columns])
    return temp


def _stats(rows: list[dict[str, Any]], written: int) -> dict[str, int]:
    return {
        "input": len(rows),
        "written": written,
        "unchanged": len(rows) - written,
    }


def _upsert_claims_from_temp(cur, temp: str) -> int:
    assignments = """
        value_type = EXCLUDED.value_type,
        value_json = EXCLUDED.value_json,
        value_text = EXCLUDED.value_text,
        value_num = EXCLUDED.value_num,
        value_date = EXCLUDED.value_date,
        value_bool = EXCLUDED.value_bool,
        source_snapshot = EXCLUDED.source_snapshot,
        status = EXCLUDED.status,
        verification = EXCLUDED.verification,
        priority = EXCLUDED.priority,
        confidence = EXCLUDED.confidence,
        completeness = EXCLUDED.completeness,
        observed_at = GREATEST(company_claims.observed_at, EXCLUDED.observed_at),
        normalization_version = EXCLUDED.normalization_version,
        evidence = EXCLUDED.evidence
    """
    changed = """
        (company_claims.value_type, company_claims.value_json,
         company_claims.value_text, company_claims.value_num,
         company_claims.value_date, company_claims.value_bool,
         company_claims.source_snapshot, company_claims.status,
         company_claims.verification, company_claims.priority,
         company_claims.confidence, company_claims.completeness,
         company_claims.observed_at, company_claims.normalization_version,
         company_claims.evidence)
        IS DISTINCT FROM
        (EXCLUDED.value_type, EXCLUDED.value_json, EXCLUDED.value_text,
         EXCLUDED.value_num, EXCLUDED.value_date, EXCLUDED.value_bool,
         EXCLUDED.source_snapshot, EXCLUDED.status, EXCLUDED.verification,
         EXCLUDED.priority, EXCLUDED.confidence, EXCLUDED.completeness,
         GREATEST(company_claims.observed_at, EXCLUDED.observed_at),
         EXCLUDED.normalization_version, EXCLUDED.evidence)
    """
    return cur.execute(f"""
        INSERT INTO company_claims ({', '.join(CLAIM_COLUMNS)})
        SELECT {', '.join(CLAIM_COLUMNS)} FROM {temp}
        ORDER BY entity_key, attribute, source, source_record_id, value_hash
        ON CONFLICT (entity_key, attribute, source, source_record_id, value_hash)
        DO UPDATE SET {assignments}
        WHERE {changed}
    """).rowcount


def sync_claims(conn, claims: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    rows = _dedupe(claims, _CLAIM_KEY)
    with conn.transaction(), conn.cursor() as cur:
        temp = _copy_rows(cur, "company_claims", CLAIM_COLUMNS, rows)
        written = _upsert_claims_from_temp(cur, temp)
    return _stats(rows, written)


def sync_claims_csv(conn, path: str) -> dict[str, int]:
    with conn.transaction(), conn.cursor() as cur:
        temp = f"tmp_company_claims_{uuid.uuid4().hex}"
        cur.execute(
            f"CREATE TEMP TABLE {temp} "
            "(LIKE company_claims INCLUDING DEFAULTS) ON COMMIT DROP"
        )
        with open(path, "rb") as source, cur.copy(
            f"COPY {temp} ({', '.join(CLAIM_COLUMNS)}) "
            "FROM STDIN (FORMAT CSV, HEADER)"
        ) as copy:
            while block := source.read(1 << 20):
                copy.write(block)
        input_count = cur.execute(f"SELECT count(*) FROM {temp}").fetchone()[0]
        written = _upsert_claims_from_temp(cur, temp)
    return {"input": input_count, "written": written, "unchanged": input_count - written}


def sync_golden(conn, golden: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    rows = _dedupe(golden, ("golden_id",))
    with conn.transaction(), conn.cursor() as cur:
        temp = _copy_rows(cur, "companies_golden", GOLDEN_COLUMNS, rows)
        update_columns = tuple(column for column in GOLDEN_COLUMNS if column != "golden_id")
        assignments = ", ".join(f"{column} = EXCLUDED.{column}" for column in update_columns)
        assignments += ", updated_at = now()"
        changed = """
            (companies_golden.canonical_key, companies_golden.status,
             companies_golden.entity_kind, companies_golden.merged_into,
             companies_golden.builder_version, companies_golden.content_hash,
             companies_golden.built_at)
            IS DISTINCT FROM
            (EXCLUDED.canonical_key, EXCLUDED.status, EXCLUDED.entity_kind,
             EXCLUDED.merged_into, EXCLUDED.builder_version, EXCLUDED.content_hash,
             EXCLUDED.built_at)
        """
        written = cur.execute(f"""
            INSERT INTO companies_golden ({', '.join(GOLDEN_COLUMNS)})
            SELECT {', '.join(GOLDEN_COLUMNS)} FROM {temp}
            ORDER BY golden_id
            ON CONFLICT (golden_id) DO UPDATE SET {assignments}
            WHERE {changed}
        """).rowcount
    return _stats(rows, written)


class MergeGraphError(ValueError):
    pass


def _prepare_merge_graph(
    conn,
    merges: Mapping[str, str],
    golden: Iterable[Mapping[str, Any]] = (),
) -> dict[str, str]:
    requested = dict(merges)
    for old, new in requested.items():
        if old == new:
            raise MergeGraphError(f"self-merge non consentito: {old}")
    graph: dict[str, str] = {}
    status: dict[str, str] = {}
    for golden_id, current_status, merged_into in conn.execute(
        "SELECT golden_id, status, merged_into FROM companies_golden"
    ):
        node = str(golden_id)
        status[node] = current_status
        if merged_into is not None:
            graph[node] = str(merged_into)
    for row in golden:
        node = str(row["golden_id"])
        status[node] = str(row["status"])
        if row.get("merged_into") is not None:
            graph[node] = str(row["merged_into"])
        else:
            graph.pop(node, None)
    missing = [
        node
        for node in {*requested, *requested.values()}
        if node not in status
    ]
    if missing:
        raise MergeGraphError(f"entità assenti nel grafo di merge: {sorted(missing)}")
    graph.update(requested)
    for node in requested:
        status[node] = "merged"

    done: set[str] = set()
    for start in sorted({*graph, *graph.values(), *status}):
        if start in done:
            continue
        path: list[str] = []
        positions: dict[str, int] = {}
        node = start
        while node in graph and node not in done:
            if node in positions:
                cycle = [*path[positions[node]:], node]
                raise MergeGraphError("ciclo merged_into: " + " -> ".join(cycle))
            positions[node] = len(path)
            path.append(node)
            node = graph[node]
        if node in positions:
            cycle = [*path[positions[node]:], node]
            raise MergeGraphError("ciclo merged_into: " + " -> ".join(cycle))
        if status.get(node) == "merged":
            raise MergeGraphError(f"radice merged senza target attivo: {node}")
        done.update(path)

    compressed: dict[str, str] = {}
    for start in sorted(graph):
        node = start
        seen: set[str] = set()
        while node in graph:
            if node in seen:
                raise MergeGraphError(f"ciclo merged_into da {start}")
            seen.add(node)
            node = graph[node]
        if status.get(node) == "merged":
            raise MergeGraphError(f"radice merged senza target attivo: {node}")
        if start != node:
            compressed[start] = node
    return compressed


def _apply_merge_graph(conn, merges: Mapping[str, str]) -> dict[str, int]:
    rows = _dedupe(
        (
            {"old_golden_id": old, "new_golden_id": new}
            for old, new in merges.items()
        ),
        ("old_golden_id",),
    )
    columns = ("old_golden_id", "new_golden_id")
    with conn.cursor() as cur:
        temp = f"tmp_company_merges_{uuid.uuid4().hex}"
        cur.execute(f"""
            CREATE TEMP TABLE {temp} (
                old_golden_id UUID PRIMARY KEY,
                new_golden_id UUID NOT NULL
            ) ON COMMIT DROP
        """)
        if rows:
            with cur.copy(f"COPY {temp} ({', '.join(columns)}) FROM STDIN") as copy:
                for row in rows:
                    copy.write_row([row[column] for column in columns])
        written = cur.execute(f"""
            UPDATE companies_golden AS old
               SET merged_into = staging.new_golden_id,
                   status = 'merged',
                   updated_at = now()
              FROM {temp} AS staging
             WHERE old.golden_id = staging.old_golden_id
               AND EXISTS (
                   SELECT 1 FROM companies_golden AS target
                    WHERE target.golden_id = staging.new_golden_id
                      AND target.status <> 'merged'
                      AND target.merged_into IS NULL
               )
               AND (old.status, old.merged_into)
                   IS DISTINCT FROM ('merged', staging.new_golden_id)
        """).rowcount
    return _stats(rows, written)


def merge_companies(conn, merges: Mapping[str, str]) -> dict[str, int]:
    with conn.transaction():
        compressed = _prepare_merge_graph(conn, merges)
        return _apply_merge_graph(conn, compressed)


def sync_members(conn, members: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    rows = _dedupe(members, ("member_key",))
    with conn.transaction(), conn.cursor() as cur:
        temp = _copy_rows(cur, "company_entity_members", MEMBER_COLUMNS, rows)
        assignments = ", ".join(f"{column} = EXCLUDED.{column}" for column in _MEMBER_CONFLICT)
        assignments += ", updated_at = now()"
        changed = f"""
            ({', '.join('company_entity_members.' + column for column in _MEMBER_CONFLICT)})
            IS DISTINCT FROM
            ({', '.join('EXCLUDED.' + column for column in _MEMBER_CONFLICT)})
        """
        written = cur.execute(f"""
            INSERT INTO company_entity_members ({', '.join(MEMBER_COLUMNS)})
            SELECT {', '.join(MEMBER_COLUMNS)} FROM {temp}
            ORDER BY member_key
            ON CONFLICT (member_key) DO UPDATE SET {assignments}
            WHERE {changed}
        """).rowcount
    return _stats(rows, written)


def sync_domain_policies(conn, policies: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    rows = _dedupe(policies, ("domain",))
    with conn.transaction(), conn.cursor() as cur:
        temp = _copy_rows(cur, "company_domain_policies", POLICY_COLUMNS, rows)
        update_columns = tuple(column for column in POLICY_COLUMNS if column != "domain")
        assignments = ", ".join(f"{column} = EXCLUDED.{column}" for column in update_columns)
        changed = f"""
            ({', '.join('company_domain_policies.' + column for column in update_columns)})
            IS DISTINCT FROM
            ({', '.join('EXCLUDED.' + column for column in update_columns)})
        """
        written = cur.execute(f"""
            INSERT INTO company_domain_policies ({', '.join(POLICY_COLUMNS)})
            SELECT {', '.join(POLICY_COLUMNS)} FROM {temp}
            ORDER BY domain
            ON CONFLICT (domain) DO UPDATE SET {assignments}
            WHERE {changed}
        """).rowcount
    return _stats(rows, written)


def sync_build(
    conn,
    build: BuildResult,
    *,
    claims: Iterable[Mapping[str, Any]] = (),
    claims_csv: str | None = None,
) -> dict[str, dict[str, int]]:
    golden = [dict(row) for row in build.golden]
    with conn.transaction():
        compressed = _prepare_merge_graph(conn, build.merges, golden)
        for row in golden:
            old_id = str(row["golden_id"])
            if old_id in compressed:
                row["status"] = "merged"
                row["merged_into"] = compressed[old_id]
        claim_stats = sync_claims_csv(conn, claims_csv) if claims_csv else sync_claims(conn, claims)
        stats = {
            "claims": claim_stats,
            "golden": sync_golden(conn, golden),
            "merges": _apply_merge_graph(conn, compressed),
            "members": sync_members(conn, build.members),
            "domain_policies": sync_domain_policies(conn, build.domain_policies),
        }
    return stats


def _sync_csv_simple(
    conn,
    *,
    target: str,
    columns: tuple[str, ...],
    path: str,
    conflict: str,
    assignments: str,
    changed: str,
    order: str,
) -> dict[str, int]:
    with conn.transaction(), conn.cursor() as cur:
        temp = f"tmp_{target}_{uuid.uuid4().hex}"
        cur.execute(f"CREATE TEMP TABLE {temp} (LIKE {target} INCLUDING DEFAULTS) ON COMMIT DROP")
        with open(path, "rb") as source, cur.copy(
            f"COPY {temp} ({', '.join(columns)}) FROM STDIN (FORMAT CSV, HEADER)"
        ) as copy:
            while block := source.read(1 << 20):
                copy.write(block)
        input_count = cur.execute(f"SELECT count(*) FROM {temp}").fetchone()[0]
        written = cur.execute(f"""
            INSERT INTO {target} ({', '.join(columns)})
            SELECT {', '.join(columns)} FROM {temp} ORDER BY {order}
            ON CONFLICT {conflict} DO UPDATE SET {assignments}
            WHERE {changed}
        """).rowcount
    return {"input": input_count, "written": written, "unchanged": input_count - written}


def sync_build_csv(conn, exports: Mapping[str, str]) -> dict[str, dict[str, int]]:
    golden_columns = GOLDEN_COLUMNS
    golden_updates = tuple(column for column in golden_columns if column != "golden_id")
    golden_assignments = ", ".join(f"{column}=EXCLUDED.{column}" for column in golden_updates)
    golden_assignments += ", updated_at=now()"
    golden_changed = """
        (companies_golden.canonical_key,companies_golden.status,
         companies_golden.entity_kind,companies_golden.merged_into,
         companies_golden.builder_version,companies_golden.content_hash,companies_golden.built_at)
        IS DISTINCT FROM
        (EXCLUDED.canonical_key,EXCLUDED.status,EXCLUDED.entity_kind,EXCLUDED.merged_into,
         EXCLUDED.builder_version,EXCLUDED.content_hash,EXCLUDED.built_at)
    """
    member_assignments = ", ".join(f"{column}=EXCLUDED.{column}" for column in _MEMBER_CONFLICT)
    member_assignments += ", updated_at=now()"
    member_changed = f"""
        ({', '.join('company_entity_members.' + column for column in _MEMBER_CONFLICT)})
        IS DISTINCT FROM ({', '.join('EXCLUDED.' + column for column in _MEMBER_CONFLICT)})
    """
    policy_updates = tuple(column for column in POLICY_COLUMNS if column != "domain")
    policy_assignments = ", ".join(f"{column}=EXCLUDED.{column}" for column in policy_updates)
    policy_changed = f"""
        ({', '.join('company_domain_policies.' + column for column in policy_updates)})
        IS DISTINCT FROM ({', '.join('EXCLUDED.' + column for column in policy_updates)})
    """
    with conn.transaction():
        compressed = _prepare_merge_graph(conn, {})
        stats = {
            "claims": sync_claims_csv(conn, exports["claims"]),
            "golden": _sync_csv_simple(
                conn, target="companies_golden", columns=golden_columns,
                path=exports["golden"], conflict="(golden_id)",
                assignments=golden_assignments, changed=golden_changed, order="golden_id",
            ),
            "merges": _apply_merge_graph(conn, compressed),
            "members": _sync_csv_simple(
                conn, target="company_entity_members", columns=MEMBER_COLUMNS,
                path=exports["members"], conflict="(member_key)",
                assignments=member_assignments, changed=member_changed, order="member_key",
            ),
            "domain_policies": _sync_csv_simple(
                conn, target="company_domain_policies", columns=POLICY_COLUMNS,
                path=exports["domain_policies"], conflict="(domain)",
                assignments=policy_assignments, changed=policy_changed, order="domain",
            ),
        }
    return stats
