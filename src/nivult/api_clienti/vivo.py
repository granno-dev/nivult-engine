"""Il vivo: le letture OLTP dell'API clienti servite da Postgres.

Nato il 03/10/2026 dalla misura, non da un'idea: la stessa pagina da 101
offerte costava 47,8 secondi sul DuckDB dei clienti (la colonna raw da
20 GB sul volume di rete si rilegge INTERA a ogni query che la tocca)
e 0,5 secondi senza raw. Le liste paginate per chiave sono lavoro OLTP:
l'indice `ats_jobs_attive_posted_idx` le serve in millisecondi.

La regola «l'API non tocca il Postgres di produzione» si evolve, non si
abroga: nasceva contro le scansioni non indicizzate. Qui entra SOLO il
ruolo `nivult_api_lettura` (SELECT su sette tabelle, statement_timeout
8s, connection limit 12; pool API massimo 4), tutte le query sono per
chiave o per indice, e i valori viaggiano parametrizzati. DuckDB continua a fare il suo:
export bulk, copertura, flusso — il colonnare vince li'.

La risposta e' IDENTICA alla riga dell'export: stessa forma, stessi
nomi, stesse guardie (doppioni, date dal futuro). Cambia il motore,
non il contratto.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from contextlib import contextmanager

import psycopg
import psycopg_pool
from psycopg.rows import dict_row

from nivult.ats.company_names import nome_uscita
from nivult.ats.esporta import (
    SorgenteTecnologie,
    _skills_pulite,
    select_tecnologie,
    sorgente_tecnologie,
)
from nivult.ats.fonti_escluse import escludi_sql
from nivult.ats.fx import valuta_benchmark
from nivult.ats.normalizzazione import (
    categoria_canonica,
    geografia_pubblica,
    normalizza_dominio,
    normalizza_employment,
    normalizza_seniority,
    normalizza_source_type,
    remote_da_localita,
    titolo_pubblico,
)
from nivult.ats.source_type import COMPANY_SQL, SOURCE_TYPE_SQL
from nivult.ats.tech_projection import carica_proiezione, filtra_tecnologie
from nivult.ats.testo import pulito
from nivult.ats.titoli import pulisci as pulisci_titolo

from .dati import (
    DEMO_COMPANY_ID_RE,
    DEMO_COMPANY_LABEL_RE,
    DEMO_DIRECT_ATS,
    DEMO_DOMAIN_BLOCKLIST,
    DEMO_STAFFING_MARKERS,
    _cursore,
    _iso,
    _leggi_cursore,
    _like,
    _norm_ts,
)

log = logging.getLogger("nivult.api_clienti.vivo")

_DSN = os.environ.get("API_LETTURA_DSN", "")

_con: psycopg.Connection | None = None
_pool: psycopg_pool.ConnectionPool | None = None
# RLock, MAI Lock: _bench_stipendi tiene il lock e chiama _conn() che lo
# ripende — con un Lock semplice il primo stipendio stimato inchiodava
# l'API per sempre (03/10/2026, trovato in banco live).
_lock = threading.RLock()
_bench: dict | None = None
_bench_firma: tuple | None = None
_bench_controllo = 0.0
_BENCH_TTL_SECONDI = max(
    0.0, float(os.environ.get("API_BENCH_TTL_SECONDI", "300")))
_proiezione_cache = None
_proiezione_controllo = 0.0
_sorgente_cache: SorgenteTecnologie | None = None


def configura_pool(pool: psycopg_pool.ConnectionPool | None) -> None:
    global _pool, _sorgente_cache
    _pool = pool
    _sorgente_cache = None


def _sorgente(statement_timeout_ms: int | None = None) -> SorgenteTecnologie:
    global _sorgente_cache
    with _lock:
        if _sorgente_cache is None:
            with _conn(statement_timeout_ms) as conn:
                _sorgente_cache = sorgente_tecnologie(conn)
        return _sorgente_cache


def _proiezione(statement_timeout_ms: int | None = None):
    global _proiezione_cache, _proiezione_controllo
    with _lock:
        adesso = time.monotonic()
        if _proiezione_cache is not None and adesso - _proiezione_controllo < 300:
            return _proiezione_cache
        try:
            with _conn(statement_timeout_ms) as conn:
                _proiezione_cache = carica_proiezione(conn)
        except Exception as exc:  # noqa: BLE001
            log.warning("proiezione tecnologie DB non disponibile: %s", exc)
            _proiezione_cache = False
        _proiezione_controllo = adesso
        return _proiezione_cache or None


@contextmanager
def _conn(statement_timeout_ms: int | None = None):
    global _con
    if _pool is not None:
        with _pool.connection() as conn, conn.transaction():
            conn.row_factory = dict_row
            if statement_timeout_ms is not None:
                conn.execute("SELECT set_config('statement_timeout', %(timeout)s, true)",
                             {"timeout": f"{int(statement_timeout_ms)}ms"})
            yield conn
        return
    with _lock:
        if _con is None or _con.closed:
            _con = psycopg.connect(_DSN, autocommit=True,
                                   row_factory=dict_row)
        if statement_timeout_ms is None:
            yield _con
            return
        previous = _con.execute("SHOW statement_timeout").fetchone()["statement_timeout"]
        _con.execute("SELECT set_config('statement_timeout', %(timeout)s, false)",
                     {"timeout": f"{int(statement_timeout_ms)}ms"})
        try:
            yield _con
        finally:
            _con.execute("SELECT set_config('statement_timeout', %(timeout)s, false)",
                         {"timeout": previous})


def _invalida_bench_stipendi() -> None:
    global _bench, _bench_firma, _bench_controllo
    with _lock:
        _bench = None
        _bench_firma = None
        _bench_controllo = 0.0


def _ricarica_bench(adesso: float, statement_timeout_ms: int | None = None) -> None:
    global _bench, _bench_firma, _bench_controllo
    b = {}
    aggiornato = None
    righe = 0
    with _conn(statement_timeout_ms) as conn:
        righe_bench = conn.execute(
            "SELECT country, currency, family, seniority,"
            " p25, p50, p75, n, aggiornato FROM stipendi_benchmark").fetchall()
    for r in righe_bench:
        b[(r["country"], r["currency"], r["family"], r["seniority"])] = (
            r["currency"], r["p25"], r["p50"], r["p75"], r["n"])
        if r["aggiornato"] is not None and (
                aggiornato is None or r["aggiornato"] > aggiornato):
            aggiornato = r["aggiornato"]
        righe += 1
    _bench = b
    _bench_firma = (aggiornato, righe)
    _bench_controllo = adesso


def _bench_stipendi(statement_timeout_ms: int | None = None) -> dict:
    """Il benchmark in cache, rivalidato al TTL e ricaricato se cambia."""
    global _bench_controllo
    with _lock:
        adesso = time.monotonic()
        if _bench is None:
            _ricarica_bench(adesso, statement_timeout_ms)
            return _bench
        if adesso - _bench_controllo >= _BENCH_TTL_SECONDI:
            try:
                with _conn(statement_timeout_ms) as conn:
                    r = conn.execute(
                        "SELECT max(aggiornato) AS aggiornato,"
                        " count(*) AS righe FROM stipendi_benchmark").fetchone()
                firma = (r["aggiornato"], r["righe"])
                if firma != _bench_firma:
                    _ricarica_bench(adesso, statement_timeout_ms)
                else:
                    _bench_controllo = adesso
            except Exception as e:                   # noqa: BLE001
                _bench_controllo = adesso
                log.warning("benchmark salari: uso la cache dopo errore: %s", e)
        return _bench


# la stessa estrazione della descrizione dell'export (esporta._DESCR),
# valutata SOLO sulle righe della pagina
_DESCR = ("coalesce((SELECT v FROM unnest(ARRAY[raw->>'description', "
          "raw->>'content', raw->>'descriptionHtml', raw->>'descriptionPlain', "
          "raw->>'externalDescription', raw->>'jobDescription', "
          "raw->>'job_description', raw->>'Job_Description', raw->>'body', "
          "raw->>'content_html', raw->>'description_html', "
          "raw->>'descriptionBody', raw->>'text', "
          "raw->'_jobposting'->>'description', raw->>'ShortDescriptionStr']) v "
          "WHERE length(v) >= 80 LIMIT 1), '')")
_SEARCH_DOC = ("to_tsvector('simple', j.title || ' ' || "
               "COALESCE(NULLIF(j.raw->>'description', ''), "
               "NULLIF(j.raw->>'content', ''), NULLIF(j.raw->>'descriptionHtml', ''), "
               "NULLIF(j.raw->>'descriptionPlain', ''), NULLIF(j.raw->>'externalDescription', ''), "
               "NULLIF(j.raw->>'jobDescription', ''), NULLIF(j.raw->>'job_description', ''), "
               "NULLIF(j.raw->>'Job_Description', ''), NULLIF(j.raw->>'body', ''), "
               "NULLIF(j.raw->>'content_html', ''), NULLIF(j.raw->>'description_html', ''), "
               "NULLIF(j.raw->>'descriptionBody', ''), NULLIF(j.raw->>'text', ''), "
               "NULLIF(j.raw->'_jobposting'->>'description', ''), "
               "NULLIF(j.raw->>'ShortDescriptionStr', ''), ''))")


def _token(valore, trasforma=None) -> list[str]:
    token = [v.strip() for v in str(valore).split(",") if v.strip()]
    return [trasforma(v) if trasforma else v for v in token]


def _keyword_sql(dove: list[str], par: dict, campo: str, colonna: str,
                 valore, trasforma=None) -> None:
    valori = _token(valore, trasforma)
    if not valori:
        dove.append("FALSE")
        return
    dove.append(f"{colonna} = ANY(%({campo})s)")
    par[campo] = valori


def _alias_ats(valore: str) -> str:
    slug = valore.lower()
    return "bundesanstellung" if slug == "bundesagentur" else slug


def _dominio(valore: str) -> str:
    return normalizza_dominio(valore) or ""


def _ricerca_tecnologie(technology_source: str) -> str:
    if technology_source == "job_technologies":
        return ("EXISTS (SELECT 1 FROM job_technologies tq "
                "JOIN technology_catalog cq ON cq.technology_id = tq.technology_id "
                "WHERE tq.job_id = j.id AND cq.status = 'published' "
                "AND (cq.canonical_name ILIKE %(q_testo)s ESCAPE '\\' "
                "OR cq.public_slug ILIKE %(q_testo)s ESCAPE '\\'))")
    return ("EXISTS (SELECT 1 FROM tecnologie_v1 tq WHERE tq.job_id = j.id "
            "AND tq.tecnologie::text ILIKE %(q_testo)s ESCAPE '\\')")


def _valida_ricerca_testuale(filtri: dict, portale: bool) -> None:
    testuale = any(filtri.get(campo) for campo in ("q", "q_any", "title", "company"))
    if testuale and not (filtri.get("_demo_wave3") or filtri.get("remote_scope")):
        raise psycopg.OperationalError("OpenSearch is required for text search")


def _dove(filtri: dict, portale: bool = False, *,
          technology_source: str = "tecnologie_v1") -> tuple[str, dict]:
    """Filtri OpenSearch equivalenti; ogni valore resta parametrizzato."""
    _valida_ricerca_testuale(filtri, portale)
    dove = ["j.expired_at IS NULL",
            escludi_sql("j.platform_id"),
            "(j.posted_at IS NULL OR j.posted_at <= now())",
            # un annuncio per chiave di dedup: il piu' vecchio del gruppo,
            # la stessa regola dell'export
            ("NOT EXISTS (SELECT 1 FROM ats_jobs d"
             "  WHERE d.duplicate_key = j.duplicate_key"
             "    AND j.duplicate_key IS NOT NULL"
             "    AND d.expired_at IS NULL"
             "    AND (COALESCE(d.created_at, d.posted_at, d.fetched_at), d.id)"
             "        < (COALESCE(j.created_at, j.posted_at, j.fetched_at),"
             "           j.id))")]
    if filtri.get("_demo_wave3"):
        dove.append("NULLIF(btrim((" + COMPANY_SQL + "), ''), '') IS NOT NULL")
        dove.extend([
            f"{SOURCE_TYPE_SQL} = 'direct'",
            "j.platform_id = ANY(%(demo_direct_ats)s)",
            ("lower(btrim(coalesce(co.site_domain, ''))) "
             "~ '^[a-z0-9][a-z0-9.-]*\\.[a-z]{2,}$'"),
            ("lower(btrim(coalesce(co.site_domain, ''))) "
             "NOT IN (SELECT unnest(%(demo_blocked_domains)s::text[]))"),
            "coalesce((" + COMPANY_SQL + "), '') NOT ILIKE ANY(%(demo_staffing)s)",
            "lower(btrim((" + COMPANY_SQL + "))) !~ %(demo_company_label_re)s",
            "lower(btrim((" + COMPANY_SQL + "))) !~ %(demo_company_id_re)s",
        ])
    par: dict = {}
    if filtri.get("_demo_wave3"):
        par.update({
            "demo_direct_ats": sorted(DEMO_DIRECT_ATS),
            "demo_blocked_domains": sorted(DEMO_DOMAIN_BLOCKLIST),
            "demo_staffing": [f"%{marker}%" for marker in DEMO_STAFFING_MARKERS],
            "demo_company_label_re": DEMO_COMPANY_LABEL_RE,
            "demo_company_id_re": DEMO_COMPANY_ID_RE,
        })
    for campo, colonna, trasforma in (
            ("country", "j.country", str.upper), ("category", "x.family", None),
            ("ats", "j.platform_id", _alias_ats),
            ("seniority", "j.seniority", str.lower),
            ("language", "j.lang", str.lower)):
        if filtri.get(campo) is not None:
            _keyword_sql(dove, par, campo, colonna, filtri[campo], trasforma)
    if filtri.get("remote") is not None:
        valore = filtri["remote"]
        if isinstance(valore, bool):
            valore = "remote" if valore else "onsite"
        _keyword_sql(dove, par, "remote", "j.remote", valore, str.lower)
    if filtri.get("remote_scope") is not None:
        _keyword_sql(dove, par, "remote_scope", "j.remote_scope",
                     filtri["remote_scope"], str.lower)
    for campo, colonna, trasforma in (
            ("company_slug", "j.slug", str.lower),
            ("city", "j.city", None),
            ("employment_type", "j.employment_type", str.lower),
            ("department", "j.department", None),
            ("salary_currency", "j.salary_currency", str.upper)):
        if filtri.get(campo) is not None:
            _keyword_sql(dove, par, campo, colonna, filtri[campo], trasforma)
    if filtri.get("source_type") is not None:
        _keyword_sql(dove, par, "source_type", SOURCE_TYPE_SQL,
                     filtri["source_type"], str.lower)
    if filtri.get("company_domain") is not None:
        valori = [v for v in _token(filtri["company_domain"], _dominio) if v]
        if valori:
            dove.append("NULLIF(ltrim(co.site_domain, ''), '') = ANY(%(company_domain)s)")
            par["company_domain"] = valori
    if filtri.get("state") is not None:
        valori = _token(filtri["state"])
        dove.append("EXISTS (SELECT 1 FROM offerte_dettagli filtro_stato "
                    "WHERE filtro_stato.job_id = j.id "
                    "AND filtro_stato.state = ANY(%(state)s))" if valori else "FALSE")
        if valori:
            par["state"] = valori
    if filtri.get("skills") is not None:
        valori = _token(filtri["skills"])
        dove.append("EXISTS (SELECT 1 FROM unnest(j.skills) AS filtro_skill(skill) "
                    "WHERE filtro_skill.skill = ANY(%(skills)s))" if valori else "FALSE")
        if valori:
            par["skills"] = valori
    if filtri.get("exclude_ats"):
        valori = _token(filtri["exclude_ats"], _alias_ats)
        if valori:
            dove.append("(j.platform_id IS NULL OR NOT j.platform_id = ANY(%(exclude_ats)s))")
            par["exclude_ats"] = valori
    if filtri.get("company"):
        dove.append("to_tsvector('simple', coalesce((" + COMPANY_SQL + "), '')) "
                    "@@ plainto_tsquery('simple', %(company)s)")
        par["company"] = str(filtri["company"])
    if filtri.get("has_salary") is not None:
        condizione = "(j.salary_min IS NOT NULL OR j.salary_max IS NOT NULL)"
        dove.append(condizione if filtri["has_salary"] else f"NOT {condizione}")
    if filtri.get("salary_min") is not None:
        dove.append("j.salary_min >= %(salary_min)s")
        par["salary_min"] = float(filtri["salary_min"])
    if filtri.get("salary_max") is not None:
        dove.append("j.salary_max <= %(salary_max)s")
        par["salary_max"] = float(filtri["salary_max"])
    if filtri.get("q"):
        if portale:
            titolo_sicuro = ("CASE WHEN NULLIF(btrim((" + COMPANY_SQL + ")), '') IS NULL "
                             "THEN '' ELSE "
                             "replace(lower(coalesce(j.title, '')), lower((" + COMPANY_SQL
                             + ")), 'hidden company') END")
            dove.append("to_tsvector('simple', " + titolo_sicuro
                        + ") @@ plainto_tsquery('simple', %(q)s)")
            dove.append("((" + COMPANY_SQL + ") IS NULL OR (" + COMPANY_SQL
                        + ") NOT ILIKE %(q_company)s ESCAPE '\\')")
            par["q_company"] = _like(str(filtri["q"]))
            q_normalizzato = "".join(c for c in str(filtri["q"]).lower()
                                     if c.isascii() and c.isalnum())
            if len(q_normalizzato) >= 3:
                dove.append("((" + COMPANY_SQL + ") IS NULL OR regexp_replace(lower(("
                            + COMPANY_SQL + ")), '[^a-z0-9]+', '', 'g') "
                            "NOT ILIKE %(q_brand)s ESCAPE '\\')")
                dove.append("(co.site_domain IS NULL OR regexp_replace("
                            "lower(co.site_domain), '[^a-z0-9]+', '', 'g') "
                            "NOT ILIKE %(q_brand)s ESCAPE '\\')")
                par["q_brand"] = _like(q_normalizzato)
        elif filtri.get("_demo_wave3"):
            dove.append("(coalesce(j.title, '') ILIKE %(q_testo)s ESCAPE '\\'"
                        " OR (" + COMPANY_SQL + ") ILIKE %(q_testo)s ESCAPE '\\'"
                        " OR coalesce(co.site_domain, '') ILIKE %(q_testo)s ESCAPE '\\'"
                        " OR " + _ricerca_tecnologie(technology_source) + ")")
            par["q_testo"] = _like(str(filtri["q"]))
        else:
            dove.append(f"({_SEARCH_DOC} @@ plainto_tsquery('simple', %(q)s)"
                        " OR (" + COMPANY_SQL + ") ILIKE %(q_testo)s ESCAPE '\\'"
                        " OR coalesce(co.site_domain, '') ILIKE %(q_testo)s ESCAPE '\\'"
                        " OR " + _ricerca_tecnologie(technology_source) + ")")
            par["q_testo"] = _like(str(filtri["q"]))
        par["q"] = str(filtri["q"])
    if filtri.get("title"):
        dove.append("to_tsvector('simple', coalesce(j.title, '')) "
                    "@@ plainto_tsquery('simple', %(title)s)")
        par["title"] = str(filtri["title"])
    if filtri.get("q_any"):
        keywords = _token(filtri["q_any"])
        if len(keywords) > 15:
            raise ValueError("q_any accepts at most 15 comma-separated keywords")
        alternative = []
        for i, keyword in enumerate(keywords):
            nome = f"q_any_{i}"
            alternative.append(f"{_SEARCH_DOC} @@ plainto_tsquery('simple', %({nome})s)")
            par[nome] = keyword
        if alternative:
            dove.append("(" + " OR ".join(alternative) + ")")
    if filtri.get("technology"):
        valori = _token(filtri["technology"], str.lower)
        if technology_source == "job_technologies":
            dove.append(
                "EXISTS (SELECT 1 FROM job_technologies tf "
                "JOIN technology_catalog cf ON cf.technology_id = tf.technology_id "
                "WHERE tf.job_id = j.id AND cf.status = 'published' "
                "AND (lower(cf.public_slug) = ANY(%(technology)s) "
                "OR lower(cf.canonical_name) = ANY(%(technology)s)))"
                if valori else "FALSE")
            par["technology"] = valori
        else:
            _keyword_sql(dove, par, "technology", "tr.tecnologia",
                         valori and ",".join(valori))
    if filtri.get("dal"):
        dove.append("j.posted_at >= %(dal)s::timestamptz")
        par["dal"] = _norm_ts(filtri["dal"])
    if filtri.get("posted_before"):
        dove.append("j.posted_at < %(posted_before)s::timestamptz")
        par["posted_before"] = _norm_ts(filtri["posted_before"])
    return " AND ".join(dove), par


def completa_titoli_portale(righe: list[dict]) -> list[dict]:
    from nivult.ats.titoli import numerico
    title_ids = [str(r["id"]) for r in righe
                 if r.get("id") and numerico(r.get("title"))]
    scoped_ids = [str(r["id"]) for r in righe
                  if r.get("id") and ("ats" in r or "company_slug" in r)]
    ids = list(dict.fromkeys([*title_ids, *scoped_ids]))
    enriched: dict[str, dict] = {}
    if ids:
        try:
            with _conn() as conn:
                rows = conn.execute(
                    "SELECT j.id, j.url, COALESCE(co.source_type, 'direct') AS source_type "
                    "FROM ats_jobs j LEFT JOIN ats_companies co "
                    "ON co.platform_id = j.platform_id AND co.slug = j.slug "
                    "WHERE j.id = ANY(%(ids)s::uuid[])",
                    {"ids": ids}).fetchall()
            enriched = {str(r["id"]): r for r in rows}
        except Exception as exc:  # noqa: BLE001
            log.warning("recupero titoli e fonti dagli URL non disponibile: %s", exc)
    for riga in righe:
        data = enriched.get(str(riga.get("id"))) or {}
        if "source_type" in data:
            riga["source_type"] = data["source_type"] or "direct"
        riga["title"] = pulisci_titolo(riga.get("title"), data.get("url"))
    return righe


def cerca_portale(filtri: dict, cursore: str | None,
                  limite: int = 20) -> tuple[list[dict], str | None, int | None]:
    """Ricerca OpenSearch nel titolo, con redazione del nome aziendale."""
    from . import opensearch

    if not opensearch.attivo():
        raise psycopg.OperationalError("OpenSearch is required for portal text search")
    filtri = dict(filtri or {})
    q = str(filtri.pop("q"))
    filtri["title"] = q
    limite = max(1, min(int(limite or 20), 20))
    righe, prossimo = opensearch.offerte(filtri, cursore, limite)
    q_fold = q.casefold()
    q_normalizzato = "".join(c for c in q_fold if c.isascii() and c.isalnum())
    termini = [parte for parte in re.split(r"\W+", q_fold) if parte]
    out = []
    for r in righe:
        company = str(r.get("company") or "").strip()
        domain = str(r.get("company_domain") or "").strip()
        if company and q_fold in company.casefold():
            continue
        if len(q_normalizzato) >= 3:
            company_normalizzato = "".join(c for c in company.casefold() if c.isalnum())
            domain_normalizzato = "".join(c for c in domain.casefold() if c.isalnum())
            if (q_normalizzato in company_normalizzato
                    or q_normalizzato in domain_normalizzato):
                continue
        title = str(r.get("title") or "")
        if company:
            title = re.sub(re.escape(company), "hidden company", title, flags=re.IGNORECASE)
        if termini and not all(termine in title.casefold() for termine in termini):
            continue
        out.append({"id": r["id"], "title": title, "country": r.get("country"),
                    "city": r.get("city"), "seniority": r.get("seniority"),
                    "remote": r.get("remote"), "category": r.get("category"),
                    "posted_at": r.get("posted_at"),
                    "employment_type": r.get("employment_type"),
                    "language": r.get("language"),
                    "languages_required": list(r.get("languages_required") or []),
                    "technologies": list(r.get("technologies") or []),
                    "ats": r.get("ats"), "company": r.get("company"),
                    "company_slug": r.get("company_slug"), "source_type": r.get("source_type"),
                    "company_domain": r.get("company_domain")})
    return out, prossimo, None


def _riga_export(j: dict, statement_timeout_ms: int | None = None) -> dict:
    """La riga JSON dell'export, ricostruita identica dalle colonne."""
    stima: dict = {}
    if j["salary_min"] is None and j["salary_max"] is None and j.get("country") and j.get("category"):
        bench = (_bench_stipendi(statement_timeout_ms) if statement_timeout_ms is not None
                 else _bench_stipendi())
        valuta = valuta_benchmark(j["country"], j["salary_currency"])
        cella = bench.get((j["country"], valuta, j["category"], j["seniority"] or ""))
        livello = f"{j['country']} x {valuta} x {j['category']} x {j['seniority']}"
        if not cella:
            cella = bench.get((j["country"], valuta, j["category"], ""))
            livello = f"{j['country']} x {valuta} x {j['category']}, all seniorities"
        if cella:
            val, p25, p50, p75, camp = cella
            stima = {"salary_is_estimate": True, "salary_estimate_min": p25,
                     "salary_estimate_median": p50,
                     "salary_estimate_max": p75,
                     "salary_estimate_currency": val,
                     "salary_estimate_basis":
                         f"Nivult benchmark: {camp} observed postings, "
                         f"{livello}"}
    luogo = geografia_pubblica(j["location"], j["country"], j["state"], j["city"])
    lat = j["latitude"] if j.get("latitude") is not None else luogo["latitude"]
    lon = j["longitude"] if j.get("longitude") is not None else luogo["longitude"]
    geo_da = j["geo_da"] if j.get("latitude") is not None else "geonames"
    geo = {"latitude": lat, "longitude": lon, "source": geo_da} if lat is not None else None
    proiezione = (_proiezione(statement_timeout_ms) if statement_timeout_ms is not None
                  else _proiezione())
    tecnologie_export = (list(j["tecnologie"] or [])
                         if j.get("technology_source") == "job_technologies"
                         else filtra_tecnologie(j["tecnologie"], proiezione))
    riga = {
        "id": str(j["id"]), "title": titolo_pubblico(j["title"], j["url"]),
        "ats": j["platform_id"],
        "company_slug": j["slug"], "company": pulito(nome_uscita(j["company"], j["platform_id"], j["slug"])), "url": j["url"],
        "source_type": normalizza_source_type(j.get("source_type")) or "direct",
        "company_domain": normalizza_dominio(j.get("company_domain")),
        "country": luogo["country"], "city": luogo["city"], "location": j["location"],
        "language": j["lang"], "seniority": normalizza_seniority(j["seniority"]),
        "remote": remote_da_localita(j["location"], j["remote"]),
        "remote_scope": j.get("remote_scope"),
        "skills": _skills_pulite(j["skills"], proiezione),
        "has_salary": j["salary_min"] is not None or j["salary_max"] is not None,
        "salary_min": (float(j["salary_min"])
                       if j["salary_min"] is not None else None),
        "salary_max": (float(j["salary_max"])
                       if j["salary_max"] is not None else None),
        "salary_currency": j["salary_currency"],
        "posted_at": _iso(j["posted_at"]),
        "first_seen": _iso(j["first_seen"]), "last_seen": _iso(j["last_seen"]),
        "description": pulito(j["description"]),
        "category": categoria_canonica(j["category"]),
        "employment_type": normalizza_employment(j["employment_type"]),
        "languages_required": list(j["languages_required"] or []), **stima,
        "external_id": j["external_id"], "department": j["department"],
        "hours_type": j["orario"], "duration_type": j["durata"],
        "salary_period": j["salary_period"], "salary_source": j["salary_da"],
        "salary_text": pulito(j["salary_text"]),
        "posted_at_estimated": True if j["posted_at_estimated"] else None,
        "technologies": tecnologie_export,
        "summary": pulito(j["sintesi"]), "summary_source": j["sintesi_da"],
        "management_level": j["management_level"],
        "is_decision_maker": True if j["is_decision_maker"] else None,
        "shift_schedule": j["shift_schedule"], "work_hours": j["work_hours"],
        "is_urgently_hiring": True if j["is_urgently_hiring"] else None,
        "benefits": list(j["benefits"] or []),
        "valid_through": j["valid_through"], "state": luogo["state"],
        "postal_code": j["postal_code"], "geo": geo,
        "applicants_count": j["applicants_count"],
        "is_easy_apply": True if j["is_easy_apply"] else None,
        "job_sources": list(j["job_sources"] or []),
        "updated_at": _iso(j.get("content_updated_at")),
    }
    from nivult.ats.qualita_dati import campi_esportati
    return campi_esportati(riga)


_COLONNE_BASE = f"""
    j.id, j.title, j.platform_id, j.slug,
    {COMPANY_SQL} AS company,
    {SOURCE_TYPE_SQL} AS source_type,
    NULLIF(ltrim(co.site_domain, ''''), '') AS company_domain,
    j.url, j.country, j.city, j.location, j.lang, j.seniority, j.remote, j.remote_scope,
    j.skills, j.salary_min, j.salary_max, j.salary_currency, j.posted_at,
    COALESCE(j.created_at, j.posted_at, j.fetched_at) AS first_seen,
    j.fetched_at AS last_seen, {_DESCR} AS description, x.family AS category,
    j.employment_type, j.languages_required, j.external_id,
    j.department, j.orario, j.durata, j.salary_period, j.salary_da,
    j.posted_at_estimated, t.tecnologie, sf.sintesi, sf.da AS sintesi_da,
    d.management_level, d.is_decision_maker, d.shift_schedule, d.work_hours,
    d.is_urgently_hiring, d.benefits, d.salary_text, d.valid_through,
    d.state, d.postal_code, d.latitude, d.longitude, d.geo_da,
    d.applicants_count, d.is_easy_apply, NULL AS job_sources,
    j.content_updated_at
  FROM ats_jobs j
  LEFT JOIN ats_companies co ON co.platform_id = j.platform_id
                            AND co.slug = j.slug
  LEFT JOIN job_classifications x ON x.job_id = j.id
      LEFT JOIN tecnologie_v1 t ON t.job_id = j.id
  LEFT JOIN sintesi_finali sf ON sf.job_id = j.id
  LEFT JOIN offerte_dettagli d ON d.job_id = j.id"""


def _colonne(sorgente: SorgenteTecnologie) -> str:
    colonne = select_tecnologie(_COLONNE_BASE, sorgente)
    return colonne.replace(
        "    j.content_updated_at\n  FROM",
        f"    j.content_updated_at, '{sorgente.nome}' AS technology_source\n  FROM")


def __getattr__(nome: str):
    """Risoluzione lazy condivisa anche con il producer OpenSearch."""
    if nome == "_COLONNE":
        return _colonne(_sorgente())
    raise AttributeError(nome)


def _fonti_per_righe(ids: list[str], statement_timeout_ms: int | None = None) -> dict[str, list]:
    if not ids:
        return {}
    with _conn(statement_timeout_ms) as conn:
        righe = conn.execute("""
            WITH selezionate AS (
              SELECT id, duplicate_key FROM ats_jobs
               WHERE id = ANY(%(ids)s::uuid[]) AND duplicate_key IS NOT NULL
            )
            SELECT s.id AS selected_id,
                   jsonb_agg(jsonb_build_object(
                     'id', k.id, 'ats', k.platform_id, 'company_slug', k.slug,
                     'url', k.url, 'posted_at', k.posted_at,
                     'status', CASE WHEN k.expired_at IS NULL
                                    THEN 'active' ELSE 'expired' END)
                     ORDER BY k.posted_at DESC NULLS LAST) AS job_sources
              FROM selezionate s
              LEFT JOIN ats_jobs k ON k.duplicate_key = s.duplicate_key
                                   AND k.id <> s.id
             GROUP BY s.id
        """, {"ids": ids}).fetchall()
    return {str(r["selected_id"]): r["job_sources"] for r in righe}


def offerte(filtri: dict, cursore: str | None,
            limite: int, portale: bool = False) -> tuple[list[dict], str | None]:
    """La pagina di offerte VIVE, per chiave: prima gli id via indice,
    poi le righe piene per quegli id — mai una scansione."""
    limite = max(1, min(int(limite or 50), 500))
    statement_timeout_ms = (3000 if filtri.get("remote_scope")
                            or filtri.get("_demo_wave3") else None)
    _valida_ricerca_testuale(filtri, portale)
    cursore_letto = _leggi_cursore(cursore) if cursore else None
    source = _sorgente(statement_timeout_ms)
    con_tecnologia = bool(filtri.get("technology")) and not source.job_technologies
    data_pubblicazione = "tr.posted_at" if con_tecnologia else "j.posted_at"
    from_jobs = ("tecnologie_ricerca tr JOIN ats_jobs j ON j.id = tr.job_id"
                 if con_tecnologia else "ats_jobs j")
    dove, par = _dove(filtri, portale, technology_source=source.nome)
    if cursore:
        ts, pid = cursore_letto
        par["pid"] = pid
        if ts is None:
            dove += f" AND {data_pubblicazione} IS NULL AND j.id > %(pid)s::uuid"
        else:
            dove += (f" AND ({data_pubblicazione} IS NULL"
                     f"  OR {data_pubblicazione} < %(pts)s::timestamptz"
                     f"  OR ({data_pubblicazione} = %(pts)s::timestamptz"
                     "      AND j.id > %(pid)s::uuid))")
            par["pts"] = _norm_ts(ts)
    # Il vecchio indice normalizzato serve solo il ramo legacy; JT usa EXISTS.
    serve_azienda = portale or filtri.get("_demo_wave3") or any(
        filtri.get(campo) is not None for campo in (
            "source_type", "company", "company_domain", "q"))
    join_azienda = ("LEFT JOIN ats_companies co ON co.platform_id = j.platform_id "
                    "AND co.slug = j.slug" if serve_azienda else "")
    distinta = "DISTINCT " if con_tecnologia else ""
    selezione = f"""SELECT {distinta}j.id, {data_pubblicazione} AS posted_at
                      FROM {from_jobs}
                      LEFT JOIN job_classifications x ON x.job_id = j.id
                      {join_azienda}
                     WHERE {dove}"""
    if filtri.get("q"):
        selezione = f"""WITH matched AS MATERIALIZED ({selezione})
                        SELECT id, posted_at FROM matched"""
    with _conn(statement_timeout_ms) as conn:
        chiavi = conn.execute(
            f"""{selezione}
                 ORDER BY posted_at DESC NULLS LAST, id
                 LIMIT {limite + 1}""", par).fetchall()
    prossimo = None
    if len(chiavi) > limite:
        chiavi = chiavi[:limite]
        prossimo = _cursore([_iso(chiavi[-1]["posted_at"]),
                             str(chiavi[-1]["id"])])
    if not chiavi:
        return [], prossimo
    # passo 2: le righe piene, per chiave primaria
    ids = [str(c["id"]) for c in chiavi]
    with _conn(statement_timeout_ms) as conn:
        righe = conn.execute(
            f"SELECT {_colonne(source)} WHERE j.id = ANY(%(ids)s::uuid[])",
            {"ids": ids}).fetchall()
    fonti = _fonti_per_righe(ids, statement_timeout_ms)
    for r in righe:
        r["job_sources"] = fonti.get(str(r["id"]))
    per_id = {str(r["id"]): r for r in righe}
    return ([_riga_export(per_id[str(c["id"])], statement_timeout_ms) for c in chiavi
             if str(c["id"]) in per_id], prossimo)


def _demo_filters(filtri: dict) -> tuple[dict, bool]:
    mapped = {
        "q": filtri.get("q"),
        "country": filtri.get("country"),
        "ats": filtri.get("ats"),
        "technology": ",".join(filtri.get("technologies") or []) or None,
        "remote": filtri.get("remote"),
        "dal": filtri.get("posted_after"),
        "remote_scope": filtri.get("remote_scope"),
        "_demo_wave3": True,
    }
    geoname_id = filtri.get("geoname_id")
    if not geoname_id:
        return mapped, True
    with _conn(3000) as conn:
        geo = conn.execute("""
            SELECT country, state, city FROM ats_geo_registry
             WHERE geonameid = %(geoname_id)s""",
             {"geoname_id": geoname_id}).fetchone()
    if geo is None:
        return mapped, False
    for field in ("country", "state", "city"):
        if geo[field] and mapped.get(field) and mapped[field] != geo[field]:
            return mapped, False
        if geo[field]:
            mapped[field] = geo[field]
    return mapped, True


def demo_jobs(filtri: dict, limite: int = 5) -> tuple[list[dict], bool, None]:
    mapped, found = _demo_filters(filtri)
    if not found:
        return [], False, None
    limite = max(1, min(int(limite or 5), 5))
    rows, next_cursor = offerte(mapped, None, limite)
    return rows[:limite], next_cursor is not None, None


def demo_technology_adoption(technologies: list[str]) -> list[dict]:
    names = [str(value).strip().lower() for value in technologies if str(value).strip()]
    if not names:
        return []
    with _conn(800) as conn:
        rows = conn.execute("""
            SELECT c.canonical_name AS technology,
                   COALESCE(a.job_count, 0) AS job_count,
                   a.first_verified_at, a.last_verified_at,
                   COALESCE(m.mention_count, 0) AS mention_count
              FROM technology_catalog c
              LEFT JOIN LATERAL (
                SELECT ad.job_count, ad.first_verified_at, ad.last_verified_at
                  FROM technology_adoption ad
                 WHERE ad.technology_id = c.technology_id
              ) a ON true
              LEFT JOIN LATERAL (
                SELECT count(*) AS mention_count
                  FROM technology_aliases al
                  JOIN technology_mentions tm ON lower(tm.mention) = al.alias_fold
                 WHERE al.technology_id = c.technology_id
              ) m ON true
             WHERE c.status = 'published'
               AND (lower(c.public_slug) = ANY(%(names)s)
                    OR lower(c.canonical_name) = ANY(%(names)s))
             ORDER BY lower(c.canonical_name)""", {"names": names}).fetchall()
    return [{
        "technology": row["technology"],
        "job_count": int(row["job_count"] or 0),
        "mention_count": int(row["mention_count"] or 0),
        "first_verified_at": _iso(row["first_verified_at"]),
        "last_verified_at": _iso(row["last_verified_at"]),
    } for row in rows]


def rivela_offerta(offerta_id: str) -> dict | None:
    """Il dettaglio, per chiave primaria: millisecondi, non 50 secondi."""
    source = _sorgente()
    try:
        with _conn() as conn:
            riga = conn.execute(
                f"SELECT {_colonne(source)} WHERE j.id = %(id)s::uuid",
                {"id": offerta_id}).fetchone()
    except Exception:                                # noqa: BLE001
        return None                                  # id malformato = 404
    if riga:
        riga["job_sources"] = _fonti_per_righe([offerta_id]).get(offerta_id)
    return _riga_export(riga) if riga else None
