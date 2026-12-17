# Apify Actor: ingresso dell'Actor, nient'altro che plumbing.
#
# L'utente Apify sceglie i filtri, l'Actor interroga la NOSTRA API v1
# con la chiave interna (mai esposta: sta nei segreti dell'Actor) e
# riversa le righe nel dataset. I crediti dell'utente li conta Apify
# (pay-per-result); i nostri li conta la chiave interna.
from __future__ import annotations

import json
import os

import httpx
from apify import Actor

API = os.environ.get("NIVULT_API_URL", "https://api.nivult.com")
JOB_FILTERS = ("country", "category", "ats", "seniority", "remote",
               "language", "q", "technology", "posted_after")
COMPANY_FILTERS = ("country", "industry", "q", "technology",
                   "employees_min", "employees_max")
MAX_ROWS = 10_000          # oltre, il canale giusto e' l'export giornaliero


async def main() -> None:
    async with Actor:
        inp = await Actor.get_input() or {}
        api_key = os.environ.get("NIVULT_API_KEY")
        if not api_key:
            raise RuntimeError("NIVULT_API_KEY is missing: configure it as an "
                               "Actor secret in the Apify console")
        result_type = inp.get("type", "jobs")
        endpoint = "companies" if result_type == "companies" else "jobs"
        allowed = COMPANY_FILTERS if result_type == "companies" else JOB_FILTERS
        filters = {k: v for k, v in inp.items()
                   if k in allowed and v not in (None, "")}
        # le nicchie dello store (un Actor per ATS/tecnologia): lo STESSO
        # codice con un filtro preimpostato via env. Il filtro dell'utente
        # vince se copre lo stesso campo — il preset non ingabbia mai.
        preset = json.loads(os.environ.get("NIVULT_PRESET", "{}"))
        for k, v in preset.items():
            if k in allowed and not filters.get(k):
                filters[k] = v
        limit = min(int(inp.get("limit") or 100), MAX_ROWS)
        cursor = None
        written = 0
        async with httpx.AsyncClient(timeout=60) as cli:
            while written < limit:
                params = {**filters, "limit": min(500, limit - written)}
                if cursor:
                    params["cursor"] = cursor
                r = await cli.get(f"{API}/v1/{endpoint}", params=params,
                                  headers={"X-Api-Key": api_key})
                r.raise_for_status()
                d = r.json()
                rows = d.get("data") or []
                if not rows:
                    break
                await Actor.push_data(rows)
                written += len(rows)
                cursor = d.get("next_cursor")
                if not cursor:
                    break
                Actor.log.info("… %d rows written", written)
        await Actor.set_value("SUMMARY", {"rows": written,
                                          "type": result_type,
                                          "filters": filters})
        Actor.log.info("finished: %d rows (%s)", written, result_type)


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
