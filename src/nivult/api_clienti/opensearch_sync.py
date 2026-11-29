"""Producer OpenSearch dell'outbox, con la stessa proiezione dell'export."""
from __future__ import annotations

import psycopg

from nivult.ats.esporta import (
    _ATTIVE_SELECT,
    _benchmark,
    _riga_attiva,
)
from nivult.ats.tech_projection import carica_proiezione_sicura


class OpenSearchProducer:
    def __init__(self, dsn: str, client, *, index: str = "jobs"):
        self.dsn = dsn
        self.client = client
        self.index = index

    def sync(self, job_ids: list[str]) -> dict:
        if not job_ids:
            return {"indexed": 0, "deleted_from_outbox": 0}
        with psycopg.connect(self.dsn) as conn:
            bench = _benchmark(conn)
            proiezione = carica_proiezione_sicura(conn)
            rows = conn.execute(
                f"{_ATTIVE_SELECT} WHERE j.id = ANY(%s::uuid[])", (job_ids,)).fetchall()
            indexed = 0
            for row in rows:
                document = _riga_attiva(row, bench, proiezione)
                self.client.index(index=self.index, id=document["id"], document=document)
                indexed += 1
            if indexed != len(set(job_ids)):
                raise RuntimeError("outbox OpenSearch incompleto: eventi non indicizzati")
            conn.execute(
                "DELETE FROM ats_jobs_search_outbox WHERE job_id = ANY(%s::uuid[])",
                (job_ids,))
        return {"indexed": indexed, "deleted_from_outbox": indexed}

    def sync_outbox(self, *, limit: int = 1000) -> dict:
        with psycopg.connect(self.dsn) as conn:
            job_ids = [row[0] for row in conn.execute(
                "SELECT job_id FROM ats_jobs_search_outbox "
                "ORDER BY queued_at, job_id LIMIT %s", (limit,)).fetchall()]
        return self.sync(job_ids)
