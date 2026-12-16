"""Livello HTTP dell'API clienti B2B ``/v1``.

Il contratto pubblico usa nomi di campi inglesi; le rimozioni privacy sono
deliberate. L'autenticazione e' separata dall'addebito per non consumare crediti
su errori del cliente, entitlement mancante, file assente o errori del database.
Jobs e changes costano un credito per record, companies tre. Usage, coverage,
manifest e download full-index non sono disponibili sui piani self-serve.
Il saldo limita solo gli endpoint dati a pagamento; risultati vuoti, errori e
guasti del contatore non producono dati gratuiti.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import math
import os
import re
from datetime import UTC, date, datetime
from pathlib import Path

import psycopg
import psycopg_pool
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from nivult.api_clienti import chiavi, dati, demo, opensearch, vivo
from nivult.ats.tech_projection import normalizza_filtro_tecnologie
from nivult.rate_limit import RateLimiter, SlidingWindowRateLimiter

router = APIRouter(prefix="/v1", tags=["customers"])

LIMITE_DEFAULT = 100
LIMITE_MASSIMO = 500
LIMITE_FREE = 25
TIER_FREE_MASSIMO = 1_000
RATE_FREE, BURST_FREE = 2, 5
RATE_PAGANTI, BURST_PAGANTI = 15, 30
SOGLIA_DELTA = 100_000
_rate_limiter = RateLimiter()

# Doppio nome temporaneo (16/12/2026): finche' le prove reali Apify/RapidAPI
# non sono verdi, ogni chiave rinominata in 253c607 esce con entrambi i nomi
# e lo stesso valore. Per rimuoverlo: togliere questa costante,
# _con_chiavi_italiane e le tre chiamate in coverage/demo_tecnologie/demo_stats.
CHIAVI_DOPPIE_TEMPORANEE = {
    "stats": {
        "jobs": "offerte",
        "companies": "aziende",
        "countries": "paesi",
        "platforms": "piattaforme",
        "new_24h": "nuove_24h",
        "changes_24h": "cambiamenti_24h",
        "closed_total": "chiuse_storico",
        "coverage": "copertura",
        "company_coverage": "copertura_aziende",
    },
    "coverage": {
        "companies": "aziende",
    },
    "technologies": {
        "has_more": "altre",
        "notice": "campione",
    },
}


def _con_chiavi_italiane(sezione: str, payload: dict) -> dict:
    out = dict(payload)
    for inglese, italiano in CHIAVI_DOPPIE_TEMPORANEE.get(sezione, {}).items():
        if inglese in out and italiano not in out:
            out[italiano] = out[inglese]
    return out


def _volume_mensile(cliente: dict) -> int:
    if cliente.get("via") == "rapidapi":
        return 10_000
    if "monthly_tier" in cliente:
        return int(cliente["monthly_tier"])
    try:
        volume = (chiavi.volume_per_utente(str(cliente["user_id"]))
                  if cliente.get("user_id") else int(cliente["crediti_mensili"]))
    except Exception as exc:
        raise HTTPException(503, "credit counter temporarily unavailable") from exc
    cliente["monthly_tier"] = volume
    return volume


def _e_free(cliente: dict) -> bool:
    return _volume_mensile(cliente) <= TIER_FREE_MASSIMO


def _limite_per_tier(cliente: dict, limite: int) -> int:
    return min(limite, LIMITE_FREE if _e_free(cliente) else LIMITE_MASSIMO)


def _limite_con_saldo(cliente: dict, limite: int, costo: int) -> int:
    limite = _limite_per_tier(cliente, limite)
    if cliente.get("via") == "rapidapi":
        return limite
    residui = int(cliente.get("crediti_residui") or 0)
    if residui < costo:
        raise HTTPException(429, detail={
            "error": "insufficient credits for one result",
            "remaining": residui, "credits_per_record": costo})
    return min(limite, residui // costo)


def _applica_rate_limit(request: Request, cliente: dict) -> None:
    free = _e_free(cliente)
    rate, burst = (RATE_FREE, BURST_FREE) if free else (RATE_PAGANTI, BURST_PAGANTI)
    identita = (f"rapidapi:{cliente.get('utente_rapidapi') or _ip(request) or 'unknown'}"
                if cliente.get("via") == "rapidapi" else f"key:{cliente['id']}")
    ammesso, retry = _rate_limiter.allow(identita, rate, burst)
    if not ammesso:
        raise HTTPException(
            429, f"rate limit exceeded: {rate} requests/second (burst {burst})",
            headers={"Retry-After": str(retry)})


def _cliente(request: Request) -> dict:
    """Autentica e limita il canale senza spendere crediti."""
    segreto = os.environ.get("RAPIDAPI_PROXY_SECRET")
    if segreto and request.headers.get("X-RapidAPI-Proxy-Secret") == segreto:
        cliente = {"id": "rapidapi", "user_id": None, "via": "rapidapi",
                   "utente_rapidapi": request.headers.get("X-RapidAPI-User", "")}
        request.state.rapidapi_autenticato = True
        request.state.rapidapi_credits = 0
        _applica_rate_limit(request, cliente)
        return cliente
    chiave = request.headers.get("X-Api-Key", "").strip()
    if not chiave:
        if (request.url.path == "/v1/coverage"
                and not request.headers.get("X-RapidAPI-Proxy-Secret")):
            _demo_gate(request)
            return {"id": "anonymous", "user_id": None, "via": "demo"}
        raise HTTPException(401, "missing API key: send the X-Api-Key header")
    try:
        cliente = dict(chiavi.verifica(chiave))
        _volume_mensile(cliente)
        cliente["crediti_residui"] = chiavi.saldo_per_chiave(str(cliente["id"]))
        _applica_rate_limit(request, cliente)
        return cliente
    except chiavi.ChiaveInvalida:
        raise HTTPException(401, "invalid or revoked API key")
    except chiavi.ContatoreNonDisponibile:
        raise HTTPException(503, "credit counter temporarily unavailable")
    except (psycopg.Error, psycopg_pool.PoolTimeout):
        raise HTTPException(503, "credit counter temporarily unavailable")


def _addebita(request: Request, cliente: dict, risultati: int = 1,
              costo: int = 1) -> dict:
    crediti = max(0, int(risultati)) * costo
    if cliente.get("via") == "rapidapi":
        request.state.rapidapi_credits = crediti
        return cliente
    if crediti == 0:
        request.state.api_credits_charged = 0
        return {**cliente, "addebitati": 0}
    try:
        addebito = chiavi.addebita_chiave(
            str(cliente["id"]), via="api", azione=request.url.path,
            dettaglio=str(request.url.query)[:200] or None, crediti=crediti)
        request.state.api_credits_charged = crediti
        return addebito
    except chiavi.ChiaveInvalida:
        raise HTTPException(401, "invalid or revoked API key")
    except chiavi.CreditiEsauriti as e:
        raise HTTPException(429, detail={
            "error": "monthly and purchased credits exhausted",
            "monthly_credits": e.crediti_mensili,
            "purchased_credits": e.crediti_extra,
            "usage_month": str(e.mese_uso)})
    except chiavi.ContatoreNonDisponibile:
        raise HTTPException(503, "credit counter temporarily unavailable")


def _endpoint_pagato(percorso: str) -> bool:
    return (percorso in ("/v1/jobs", "/v1/companies", "/v1/changes")
            or (percorso.startswith("/v1/companies/")
                and len(percorso.split("/")) == 5))


async def billing_rapidapi(request: Request, call_next):
    response = await call_next(request)
    rapidapi = getattr(request.state, "rapidapi_autenticato", False)
    if rapidapi:
        if response.status_code < 500:
            crediti = max(0, int(getattr(request.state, "rapidapi_credits", 0)))
            response.headers["X-RapidAPI-Billing"] = f"Credits={crediti}"
    elif _endpoint_pagato(request.url.path):
        crediti = max(0, int(getattr(request.state, "api_credits_charged", 0)))
        response.headers["X-Credits-Charged"] = str(crediti)
    return response


def _servizio(cliente: dict) -> dict:
    if cliente.get("via") == "rapidapi":
        return cliente
    try:
        return chiavi.registra_servizio_chiave(str(cliente["id"]))
    except chiavi.ChiaveInvalida:
        raise HTTPException(401, "invalid or revoked API key")
    except chiavi.ContatoreNonDisponibile:
        raise HTTPException(503, "credit counter temporarily unavailable")


def _risposta_export(percorso: str, nome_file: str) -> StreamingResponse:
    return StreamingResponse(
        dati.stream_export_senza_pii(percorso), media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="{nome_file}"'})


def _richiedi_volume(cliente: dict, minimo: int, prodotto: str) -> None:
    if cliente.get("via") == "rapidapi":
        raise HTTPException(403, f"{prodotto} is available only through direct "
                                 "Nivult plans — https://nivult.com")
    stato = cliente.get("subscription_status")
    attivo = bool(cliente.get("creem_subscription_id")) and stato in ("active", "scheduled_cancel")
    periodo = cliente.get("current_period_end")
    if attivo and stato == "scheduled_cancel" and periodo:
        if isinstance(periodo, str):
            periodo = datetime.fromisoformat(periodo)
        if periodo.tzinfo is None:
            periodo = periodo.replace(tzinfo=UTC)
        attivo = periodo > datetime.now(UTC)
    if not attivo or _volume_mensile(cliente) < minimo:
        raise HTTPException(403, f"{prodotto} requires an active subscription "
                                 f"with at least {minimo:,} credits/month")


def _pagina(funzione, filtri: dict, cursore: str | None, limite: int) -> dict:
    try:
        righe, prossimo = funzione(filtri, cursore, limite)
    except psycopg.errors.QueryCanceled as e:
        logging.getLogger(__name__).warning("query API interrotta per timeout")
        raise HTTPException(
            503, "database query timed out; narrow the filters or retry") from e
    except (psycopg.errors.LockNotAvailable, psycopg_pool.PoolTimeout) as e:
        logging.getLogger(__name__).warning("database API non disponibile: %s",
                                            type(e).__name__)
        raise HTTPException(503, "database temporarily unavailable") from e
    except (psycopg.OperationalError, psycopg.InterfaceError) as e:
        logging.getLogger(__name__).exception("database API non disponibile")
        raise HTTPException(503, "database temporarily unavailable") from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return {"data": righe, "next_cursor": prossimo, "count_page": len(righe)}


CLIENTE = Depends(_cliente)


def _normalizza_ats(valore: str | None) -> str | None:
    if valore is None:
        return None
    token = ["bundesanstellung" if v.strip().lower() == "bundesagentur"
             else v.strip() for v in valore.split(",") if v.strip()]
    return ",".join(token)


def _filtri(**coppie) -> dict:
    for campo in ("ats", "exclude_ats"):
        coppie[campo] = _normalizza_ats(coppie.get(campo))
    if "technology" in coppie:
        coppie["technology"], valida = normalizza_filtro_tecnologie(coppie["technology"])
        if not valida:
            coppie["_technology_invalid"] = True
    return {k: v for k, v in coppie.items() if v is not None}


def _motore_jobs(filtri: dict):
    testuale = any(filtri.get(campo) for campo in ("q", "q_any", "title", "company"))
    if testuale:
        if not opensearch.attivo():
            raise HTTPException(503, "text search temporarily unavailable")
        return opensearch.offerte
    if not opensearch.attivo():
        return vivo.offerte
    return opensearch.offerte


def _numero_salario(valore: str | None, campo: str) -> float | None:
    if valore is None:
        return None
    try:
        numero = float(valore)
    except ValueError:
        raise HTTPException(400, f"{campo} must be a number")
    if not math.isfinite(numero) or numero < 0:
        raise HTTPException(400, f"{campo} must be finite and non-negative")
    return numero


def _valida_employees(minimo: str | None, massimo: str | None) -> tuple[int | None, int | None]:
    valori = []
    for valore, campo in ((minimo, "employees_min"), (massimo, "employees_max")):
        if valore is None:
            valori.append(None)
            continue
        try:
            numero = int(valore)
        except ValueError:
            raise HTTPException(400, f"{campo} must be an integer")
        if numero < 0:
            raise HTTPException(400, f"{campo} must be a non-negative integer")
        valori.append(numero)
    if valori[0] is not None and valori[1] is not None and valori[0] > valori[1]:
        raise HTTPException(400, "employees_min cannot exceed employees_max")
    return valori[0], valori[1]


def _valida_jobs_v2(source_type: str | None, has_salary: str | None,
                    salary_min: str | None, salary_max: str | None) -> tuple[float | None, float | None]:
    if source_type:
        valori = [v.strip().lower() for v in source_type.split(",") if v.strip()]
        if any(v not in opensearch.SOURCE_TYPES for v in valori):
            raise HTTPException(400, "source_type must use direct, aggregator, "
                                     "staffing or public_board")
    if has_salary is not None and has_salary.strip().lower() not in ("true", "false"):
        raise HTTPException(400, "has_salary must be true or false")
    minimo = _numero_salario(salary_min, "salary_min")
    massimo = _numero_salario(salary_max, "salary_max")
    if minimo is not None and massimo is not None and minimo > massimo:
        raise HTTPException(400, "salary_min cannot exceed salary_max")
    return minimo, massimo


@router.get("/jobs")
def jobs(request: Request, country: str | None = None, category: str | None = None,
         ats: str | None = None, exclude_ats: str | None = None,
         seniority: str | None = None, remote: str | None = None,
         remote_scope: str | None = None,
         language: str | None = None, q: str | None = None, q_any: str | None = None,
         title: str | None = None, technology: str | None = None,
         source_type: str | None = None, company: str | None = None,
         company_slug: str | None = None, company_domain: str | None = None,
         city: str | None = None, state: str | None = None,
         employment_type: str | None = None, department: str | None = None,
         skills: str | None = None, salary_currency: str | None = None,
         has_salary: str | None = None, salary_min: str | None = None,
         salary_max: str | None = None, posted_after: str | None = None,
         posted_before: str | None = None, dal: str | None = None,
         limit: int = Query(LIMITE_DEFAULT, ge=1, le=LIMITE_MASSIMO),
         cursor: str | None = None, cliente=CLIENTE):
    """Search active postings. Keyword filters accept comma-separated OR values;
    ``exclude_ats`` excludes the given sources. ``q`` requires all terms,
    ``q_any`` matches at least one of up to 15 keywords, and ``title`` searches
    titles only. v2 filters cover employer, domain, location, salary and
    ``source_type``, validated before any credit is charged."""
    minimo, massimo = _valida_jobs_v2(source_type, has_salary, salary_min, salary_max)
    if remote_scope:
        if not demo.wave3_filters_enabled():
            raise HTTPException(400, "remote_scope is not enabled")
        scopes = [value.strip().lower() for value in remote_scope.split(",") if value.strip()]
        if not scopes or any(value not in {"unknown", "worldwide", "country", "state", "city"}
                             for value in scopes):
            raise HTTPException(400, "remote_scope must use unknown, worldwide, country, state or city")
        remote_scope = ",".join(scopes)
    filtri = _filtri(country=country, category=category, ats=ats, exclude_ats=exclude_ats,
                     seniority=seniority, remote=remote, remote_scope=remote_scope,
                     language=language, q=q, q_any=q_any, title=title, technology=technology,
                     source_type=source_type, company=company, company_slug=company_slug,
                     company_domain=company_domain, city=city, state=state,
                     employment_type=employment_type, department=department, skills=skills,
                     salary_currency=salary_currency,
                     has_salary=(has_salary.strip().lower() == "true"
                                 if has_salary is not None else None),
                     salary_min=minimo, salary_max=massimo,
                     dal=posted_after or dal, posted_before=posted_before)
    if filtri.pop("_technology_invalid", False):
        _addebita(request, cliente, 0, 1)
        return {"data": [], "next_cursor": None, "count_page": 0}
    risposta = _pagina(_motore_jobs(filtri), filtri, cursor,
                       _limite_con_saldo(cliente, limit, 1))
    _addebita(request, cliente, len(risposta["data"]), 1)
    return risposta


@router.get("/companies")
def companies(request: Request, country: str | None = None,
              industry: str | None = None, q: str | None = None,
              technology: str | None = None, ats: str | None = None,
              employees_min: str | None = None, employees_max: str | None = None,
              limit: int = Query(LIMITE_DEFAULT, ge=1, le=LIMITE_MASSIMO),
              cursor: str | None = None, cliente=CLIENTE):
    minimo, massimo = _valida_employees(employees_min, employees_max)
    filtri = _filtri(country=country, industry=industry, q=q, technology=technology, ats=ats,
                     employees_min=minimo, employees_max=massimo)
    if filtri.pop("_technology_invalid", False):
        _addebita(request, cliente, 0, chiavi.COSTO_COMPANY)
        return {"data": [], "next_cursor": None, "count_page": 0}
    risposta = _pagina(
        dati.aziende, filtri, cursor, _limite_con_saldo(cliente, limit, chiavi.COSTO_COMPANY))
    _addebita(request, cliente, len(risposta["data"]), chiavi.COSTO_COMPANY)
    return risposta


@router.get("/companies/{ats}/{slug}")
def company(request: Request, ats: str, slug: str, cliente=CLIENTE):
    _limite_con_saldo(cliente, 1, chiavi.COSTO_COMPANY)
    azienda = dati.azienda(ats, slug)
    if azienda is None:
        raise HTTPException(404, "company not found")
    _addebita(request, cliente, 1, chiavi.COSTO_COMPANY)
    return azienda


@router.get("/changes")
def changes(request: Request, since: str | None = None, cursor: str | None = None,
            limit: int = Query(LIMITE_DEFAULT, ge=1, le=LIMITE_MASSIMO),
            cliente=CLIENTE):
    if not since or not since.strip():
        raise HTTPException(400, "the 'since' parameter is required: an ISO 8601 date, "
                                 "e.g. 2026-09-01T00:00:00Z")
    try:
        datetime.fromisoformat(
            since.strip()[:-1] + "+00:00" if since.strip().endswith("Z")
            else since.strip())
    except ValueError:
        raise HTTPException(400, f"'since' is not a valid ISO 8601 date: {since!r}")
    _richiedi_volume(cliente, SOGLIA_DELTA, "the delta feed")
    try:
        righe, prossimo = dati.cambiamenti(
            since.strip(), cursor, _limite_con_saldo(cliente, limit, 1))
    except dati.DeltaRetentionError as e:
        raise HTTPException(400, detail=e.as_dict())
    except ValueError as e:
        raise HTTPException(400, str(e))
    _addebita(request, cliente, len(righe), 1)
    return {"data": righe, "next_cursor": prossimo, "count_page": len(righe)}


def _rifiuta_full_index_export() -> None:
    raise HTTPException(
        403, "full-index exports are unavailable on self-serve plans; "
             "use paid filtered JSONL exports")


@router.get("/exports/latest")
def export_latest(request: Request, cliente=CLIENTE):
    _rifiuta_full_index_export()


@router.get("/exports/latest/{nome}")
def export_file(request: Request, nome: str, cliente=CLIENTE):
    _rifiuta_full_index_export()


@router.get("/coverage")
def coverage(request: Request, cliente=CLIENTE):
    risposta = _con_chiavi_italiane("coverage", dati.copertura())
    if cliente.get("via") == "demo":
        response = _demo_response(request, risposta)
        response.headers["X-Credits-Charged"] = "0"
        return response
    _servizio(cliente)
    return JSONResponse(risposta, headers={} if cliente.get("via") == "rapidapi"
                        else {"X-Credits-Charged": "0"})


@router.get("/usage")
def usage(request: Request, cliente=CLIENTE):
    if cliente.get("via") == "rapidapi":
        return {"via": "rapidapi",
                "note": "usage quotas are managed by the RapidAPI plan"}
    rec = _servizio(cliente)
    mensili = int(rec["crediti_mensili"])
    usati = int(rec.get("usati", rec.get("usati_mese", 0)))
    extra = int(rec.get("crediti_extra") or 0)
    residui_mensili = max(0, mensili - usati)
    saldo = residui_mensili + extra
    periodo = cliente.get("current_period_end")
    return JSONResponse({"monthly_credits": mensili, "used": usati,
            "remaining": saldo, "usage_month": str(rec["mese_uso"]),
            "monthly_remaining": residui_mensili, "purchased_credits": extra,
            "balance": saldo, "key_credits_used": rec.get("usati_chiave", usati),
            "account_monthly_credits": mensili,
            "subscription_status": cliente.get("subscription_status"),
            "subscription_plan": cliente.get("subscription_plan"),
            "subscription_interval": cliente.get("subscription_interval"),
            "current_period_end": (periodo.isoformat()
                                   if hasattr(periodo, "isoformat") else periodo)},
            headers={"X-Credits-Charged": "0"})


_DEMO_RX = re.compile(r"^[A-Za-z0-9 .+#&()/'À-ÿ\-]{2,40}$")
_DEMO_WINDOWS = ((20, 60), (200, 3600))
_demo_rate_limiter = SlidingWindowRateLimiter()


def _ip(request: Request) -> str | None:
    peer = request.client.host if request.client else None
    trusted = {value.strip() for value in os.environ.get(
        "NIVULT_TRUSTED_PROXY_IPS", "127.0.0.1,::1").split(",") if value.strip()}
    forwarded = request.headers.get("cf-connecting-ip")
    if forwarded and peer in trusted:
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            pass
    try:
        return str(ipaddress.ip_address(peer)) if peer else None
    except ValueError:
        return None


def _demo_gate(request: Request) -> None:
    allowed, headers = _demo_rate_limiter.allow(_ip(request) or "?", _DEMO_WINDOWS)
    if not allowed:
        raise HTTPException(429, "demo rate limit exceeded", headers=headers)
    request.state.demo_rate_headers = headers


def _demo_response(request: Request, payload: dict) -> JSONResponse:
    headers = dict(getattr(request.state, "demo_rate_headers", {}))
    headers["Cache-Control"] = "no-store"
    return JSONResponse(payload, headers=headers)


def _demo_data(request: Request, kind: str) -> JSONResponse:
    _demo_gate(request)
    try:
        payload = demo.companies(request.query_params) if kind == "companies" \
            else demo.jobs(request.query_params)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except psycopg.errors.QueryCanceled as exc:
        raise HTTPException(503, "demo query timed out; narrow the filters or retry") from exc
    except (psycopg.errors.LockNotAvailable, psycopg_pool.PoolTimeout,
            psycopg.OperationalError, psycopg.InterfaceError, dati.duckdb.Error) as exc:
        logging.getLogger(__name__).warning("demo query non disponibile: %s",
                                            type(exc).__name__)
        raise HTTPException(503, "demo temporarily unavailable") from exc
    return _demo_response(request, payload)


@router.get("/demo/companies")
def demo_companies(request: Request):
    return _demo_data(request, "companies")


@router.get("/demo/jobs")
@router.get("/demo/postings")
def demo_jobs(request: Request):
    return _demo_data(request, "jobs")


@router.get("/demo/technologies")
@router.get("/demo/tecnologie", deprecated=True)
def demo_tecnologie(request: Request, q: str = Query(default="")):
    _demo_gate(request)
    q = q.strip()
    if not _DEMO_RX.fullmatch(q):
        raise HTTPException(400, "invalid characters in search query")
    d = dati.demo_tecnologie(q)
    return _demo_response(request, _con_chiavi_italiane("technologies", {
        "query": q,
        "data": d["esempi"],
        "has_more": d["altre"],
        "notice": "Anonymous public demo. Company names are available with an API key.",
    }))


@router.get("/demo/stats")
def demo_stats(request: Request):
    _demo_gate(request)
    return _demo_response(request, _con_chiavi_italiane("stats", dati.demo_stats()))


CAMPIONI_EXPORT = {
    "offerte": "/opt/nivult/exports/offerte-attive-campione-ultimo.jsonl.gz",
    "aziende": "/opt/nivult/exports/aziende-segnali-campione-ultimo.jsonl.gz",
}


def _campione_export(tipo: str) -> str | None:
    configurato = CAMPIONI_EXPORT.get(tipo)
    if not configurato:
        return None
    nome = os.path.basename(configurato)
    radice = Path(os.environ.get("EXPORT_DIR") or os.path.dirname(configurato))
    manifest_path = radice / "manifest-campione.json"
    if manifest_path.is_file():
        try:
            with manifest_path.open(encoding="utf-8") as f:
                manifest = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None
        if manifest.get("state") != "ready":
            return None
        chiave = "jobs" if tipo == "offerte" else "companies"
        nome_file = (manifest.get("files") or {}).get(chiave)
        if not nome_file or os.path.basename(nome_file) != nome_file:
            return None
        percorso = radice / nome_file
        return str(percorso) if percorso.is_file() else None
    ultimo = radice / nome
    if ultimo.is_file():
        return str(ultimo)
    prefisso = nome.split("-campione-", 1)[0]
    rx = re.compile(r"^" + re.escape(prefisso) +
                    r"-campione-(\d{4}-\d{2}-\d{2})(?:-[0-9a-f]{12})?\.jsonl\.gz$")
    candidati: list[tuple[str, str]] = []
    try:
        for percorso in radice.iterdir():
            m = rx.fullmatch(percorso.name)
            if not m:
                continue
            try:
                date.fromisoformat(m.group(1))
            except ValueError:
                continue
            if percorso.is_file():
                candidati.append((m.group(1), str(percorso)))
    except OSError:
        return None
    return max(candidati)[1] if candidati else None


@router.get("/demo/sample-export")
@router.get("/demo/export-campione")
def demo_export_campione(
    request: Request,
    tipo: str | None = Query(default=None),
    sample_type: str | None = Query(default=None, alias="type"),
):
    _demo_gate(request)
    if sample_type is not None:
        tipi = {"jobs": "offerte", "companies": "aziende"}
        if sample_type not in tipi:
            raise HTTPException(404, "unknown sample type: use jobs or companies")
        tipo = tipi[sample_type]
    else:
        tipo = tipo or "offerte"
    if tipo not in CAMPIONI_EXPORT:
        raise HTTPException(404, "unknown sample type: use jobs or companies")
    percorso = _campione_export(tipo)
    if not percorso:
        raise HTTPException(404, "sample export is not available today")
    response = _risposta_export(percorso, f"nivult-campione-{tipo}.jsonl.gz")
    response.headers.update(getattr(request.state, "demo_rate_headers", {}))
    return response
