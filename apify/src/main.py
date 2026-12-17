# Apify Actor: ingresso dell'Actor, nient'altro che plumbing.
#
# L'utente Apify sceglie i filtri, l'Actor interroga la NOSTRA API v1
# con la chiave interna (mai esposta: sta nei segreti dell'Actor) e
# riversa le righe nel dataset. I crediti dell'utente li conta Apify
# (pay-per-result); i nostri li conta la chiave interna.
from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
from apify import Actor

API = os.environ.get("NIVULT_API_URL", "https://api.nivult.com")
JOB_FILTERS = ("country", "category", "ats", "seniority", "remote",
               "language", "q", "technology", "posted_after")
COMPANY_FILTERS = ("country", "industry", "q", "technology",
                   "employees_min", "employees_max")
MAX_ROWS = 5_000          # oltre, il canale giusto e' l'export giornaliero

# Compat NON documentata per i nomi italiani rinominati in 16206df: run
# salvati, task pianificati e integrazioni li mandano ancora. La piattaforma
# Apify inietta i default dello schema quando il campo e' omesso (specifica
# input schema: "the platform automatically passes the Actor this default
# value") e la console persiste i prefill nello input salvato: il nome nuovo
# vince solo se valorizzato in modo esplicito, cioe' diverso da default e
# prefill dello schema; con default/prefill iniettati vince il vecchio.
# Da rimuovere in una release futura, dopo il periodo di deprecazione.
ALIAS_VECCHI = {"tipo": "type", "limite": "limit", "dal": "posted_after"}


def _default_e_prefill_schema():
    """(default, prefill) dei nomi nuovi, letti da `.actor/input_schema.json`.

    Il Dockerfile copia tutte le sorgenti nell'immagine (COPY . ./), quindi
    lo schema e' leggibile a runtime e codice e schema restano allineati.
    Senza schema leggibile si ripiega sui default gia' noti.
    """
    try:
        schema = json.loads((Path(__file__).resolve().parents[1] / ".actor"
                             / "input_schema.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"type": "jobs", "limit": 100}, {}
    default, prefill = {}, {}
    for nuovo in ALIAS_VECCHI.values():
        prop = schema.get("properties", {}).get(nuovo) or {}
        if "default" in prop:
            default[nuovo] = prop["default"]
        if "prefill" in prop:
            prefill[nuovo] = prop["prefill"]
    return default, prefill


DEFAULT_NUOVO, PREFILL_NUOVO = _default_e_prefill_schema()


def valore_input(inp, nuovo):
    """Valore effettivo di un campo input, con l'alias deprecato se usato.

    Ritorna (valore o None, alias usato o None) e logga la deprecazione in
    inglese. Il nome nuovo vince solo se presente, non vuoto e diverso da
    default e prefill dello schema: Apify inietta i default anche quando il
    chiamante li omette e la console persiste i prefill nello input salvato,
    quindi nuovo == default/prefill non dimostra una scelta esplicita.
    """
    vecchio = next((v for v, n in ALIAS_VECCHI.items() if n == nuovo), None)
    nuovo_val = inp.get(nuovo)
    nuovo_esplicito = (nuovo_val not in (None, "")
                       and nuovo_val != DEFAULT_NUOVO.get(nuovo)
                       and nuovo_val != PREFILL_NUOVO.get(nuovo))
    vecchio_val = inp.get(vecchio) if vecchio else None
    if vecchio is not None and vecchio_val not in (None, ""):
        if nuovo_esplicito:
            Actor.log.warning(
                "input key '%s' is deprecated and was ignored, use '%s' instead",
                vecchio, nuovo)
            return nuovo_val, None
        Actor.log.warning("input key '%s' is deprecated, use '%s' instead",
                          vecchio, nuovo)
        return vecchio_val, vecchio
    return (nuovo_val if nuovo_val not in (None, "") else None), None


async def main() -> None:
    async with Actor:
        inp = await Actor.get_input() or {}
        api_key = os.environ.get("NIVULT_API_KEY")
        if not api_key:
            raise RuntimeError("NIVULT_API_KEY is missing: configure it as an "
                               "Actor secret in the Apify console")
        result_type, _ = valore_input(inp, "type")
        result_type = result_type or "jobs"
        endpoint = "companies" if result_type == "companies" else "jobs"
        allowed = COMPANY_FILTERS if result_type == "companies" else JOB_FILTERS
        filters = {k: v for k, v in inp.items()
                   if k in allowed and v not in (None, "")}
        # `dal` copre `posted_after` solo quando questo non e' valorizzato
        # in modo esplicito (non ha default nello schema). Il filtro data
        # vale solo per le offerte: in modalita' companies `dal`/
        # `posted_after` restano fuori da `filters`, quindi fuori dalla
        # richiesta e dal SUMMARY.
        dal, _ = valore_input(inp, "posted_after")
        if dal and "posted_after" in allowed:
            filters["posted_after"] = dal
        # le nicchie dello store (un Actor per ATS/tecnologia): lo STESSO
        # codice con un filtro preimpostato via env. Il filtro dell'utente
        # vince se copre lo stesso campo — il preset non ingabbia mai.
        preset = json.loads(os.environ.get("NIVULT_PRESET", "{}"))
        for k, v in preset.items():
            if k in allowed and not filters.get(k):
                filters[k] = v
        limite, _ = valore_input(inp, "limit")
        try:
            limit = min(int(limite or 100), MAX_ROWS)
        except (TypeError, ValueError):
            # `limite` non e' nello schema: nessuna validazione di piattaforma
            Actor.log.warning("invalid %r for input key 'limit', using 100",
                              limite)
            limit = 100
        event = "company-result" if result_type == "companies" else "job-result"
        pricing = Actor.get_charging_manager().get_pricing_info()
        custom_event = event if event in pricing.per_event_prices else None
        cursor = None
        written = 0
        budget_reached = False
        async with httpx.AsyncClient(timeout=60) as cli:
            while written < limit and not budget_reached:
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
                if custom_event:
                    for row in rows:
                        charge_result = await Actor.push_data(
                            row, charged_event_name=custom_event)
                        written += charge_result.charged_count
                        if charge_result.event_charge_limit_reached:
                            budget_reached = True
                            break
                else:
                    await Actor.push_data(rows)
                    written += len(rows)
                if budget_reached:
                    Actor.log.info("user budget reached: stopping cleanly at %d rows",
                                   written)
                    break
                cursor = d.get("next_cursor")
                if not cursor:
                    break
                Actor.log.info("… %d rows written", written)
        summary = {"rows": written, "type": result_type, "filters": filters}
        await Actor.set_value("SUMMARY", summary)
        # Compat per lettori legacy del KV pre-16206df: stesso contenuto con
        # le chiavi italiane, con nota di rimozione futura nel record.
        await Actor.set_value("RIEPILOGO", {
            "righe": written, "tipo": result_type, "filtri": filters,
            "deprecation": "RIEPILOGO is deprecated and will be removed in a "
                           "future release; read SUMMARY instead."})
        Actor.log.info("finished: %d rows (%s)", written, result_type)


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
