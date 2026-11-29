"""Cutover OpenSearch v2 -> v3 con replay della coda secondaria."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import psycopg

from nivult.api_clienti import opensearch_sync, vivo

ROOT = Path(__file__).resolve().parents[2]
INDEX_V2 = "nivult_jobs_v2"
INDEX_V3 = "nivult_jobs_v3"
ALIAS = "nivult_jobs_active"
OUTBOX_V3 = "ats_jobs_search_outbox_v3"
MAPPING = ROOT / "deploy/opensearch/jobs-index-v3.json"
DROP_SQL = ROOT / "deploy/opensearch/outbox-v3-drop.sql"


def create() -> None:
    body = json.loads(MAPPING.read_text())
    body["settings"]["index"]["refresh_interval"] = "-1"
    body.pop("aliases", None)
    with opensearch_sync.client() as c:
        c.put(f"/{INDEX_V3}", json=body).raise_for_status()


def backfill() -> None:
    opensearch_sync.backfill(index=INDEX_V3)


def replay() -> None:
    while opensearch_sync._sync_batch(outbox=OUTBOX_V3, index=INDEX_V3):
        pass
    with opensearch_sync.client() as c:
        c.post(f"/{INDEX_V3}/_refresh").raise_for_status()


def swap() -> None:
    with psycopg.connect(vivo._DSN) as conn:
        pending = conn.execute(f"SELECT count(*) FROM {OUTBOX_V3}").fetchone()[0]
    if pending:
        raise RuntimeError(f"replay v3 incompleto: {pending} eventi")
    with opensearch_sync.client() as c:
        c.put(f"/{INDEX_V3}/_settings",
              json={"index": {"refresh_interval": "5s"}}).raise_for_status()
        c.post(f"/{INDEX_V3}/_refresh").raise_for_status()
        c.post("/_aliases", json={"actions": [
            {"remove": {"index": INDEX_V2, "alias": ALIAS}},
            {"add": {"index": INDEX_V3, "alias": ALIAS}},
        ]}).raise_for_status()


def finish(*, drop_outbox: bool = False) -> None:
    with psycopg.connect(vivo._DSN, autocommit=True) as conn:
        conn.execute(DROP_SQL.read_text())
        if drop_outbox:
            conn.execute(f"DROP TABLE IF EXISTS {OUTBOX_V3}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("create", "backfill", "replay", "swap", "finish"))
    parser.add_argument("--drop-outbox", action="store_true")
    args = parser.parse_args(argv)
    if args.action == "create":
        create()
    elif args.action == "backfill":
        backfill()
    elif args.action == "replay":
        replay()
    elif args.action == "swap":
        swap()
    else:
        finish(drop_outbox=args.drop_outbox)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
