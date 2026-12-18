"""Il mantenimento del database ATS: expira, normalizza, deduplica.

    python -m nivult.ats.mantenimento --expira
    python -m nivult.ats.mantenimento --normalizza --limite 5000
    python -m nivult.ats.mantenimento --dedup
    python -m nivult.ats.mantenimento --stats

Tre lavori che chiudono i gap di qualità verso Fantastic Jobs:

1. EXPIRA — un'offerta che lo scraper non rivede per GIORNI_SCADENZA
   giorni è scaduta: l'azienda l'ha ritirata. La si marca, non si
   cancella (lo storico serve).

2. NORMALIZZA — il JSON grezzo (raw) che conserviamo da ogni
   piattaforma contiene stipendio e contratto in forme diverse:
   qui si estraggono nei campi comuni. Per piattaforma, il suo
   formato.

3. DEDUP — la stessa posizione esiste spesso su due ATS (vetrina
   Radancy che rimanda a Workday). Chiave: titolo+azienda+luogo
   normalizzati in minuscolo; la prima che resta viva vince, le
   altre restano ma marcate come duplicati.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import unicodedata
from datetime import UTC, datetime

import psycopg
from psycopg.rows import dict_row

from .contratto import da_raw as contratto_da_raw
from .contratto import normalizza as normalizza_contratto
from .paesi_alias import iso_da_nome_intero

log = logging.getLogger("nivult.ats.mantenimento")

ATS_DSN = os.environ.get(
    "ATS_DATABASE_URL",
    "postgresql://giusepperanno@127.0.0.1:5432/nivult_ats")

# Sugli ATS diretti bastano tre giorni e due snapshot completi consecutivi.
# Le pagine JSON-LD restano a sette giorni e richiedono sempre una prova HTTP.
GIORNI_SCADENZA = 3
GIORNI_SCADENZA_JSONLD = 7


# ── 1. EXPIRA ─────────────────────────────────────────────────────

_CHIUSO = re.compile(
    r"position (?:is )?(?:closed|filled)|no longer available|"
    r"job (?:not found|has expired)|offerta non (?:piu' )?disponibile|"
    r"annuncio non disponibile|nicht mehr verf[uü]gbar|oferta ya no",
    re.IGNORECASE,
)
_SPA_VUOTA = re.compile(
    r"<(?:div|main)[^>]+id=[\"'](?:root|app|__next)[\"'][^>]*>\s*</",
    re.IGNORECASE,
)


def _redirect_a_elenco(url: str, originale: str) -> bool:
    from urllib.parse import urlparse
    finale = urlparse(url).path.rstrip("/") or "/"
    partenza = urlparse(originale).path.rstrip("/") or "/"
    if finale == partenza:
        return False
    return bool(re.fullmatch(
        r"/|/(?:jobs?|careers?|vacancies|offerte|stellen)|"
        r"/(?:jobs?|careers?|vacancies)/(?:category|tag|categoria)/[^/]+",
        finale,
        re.IGNORECASE,
    ))


def _valid_through_scaduto(jobposting: dict) -> bool:
    valore = jobposting.get("validThrough") or jobposting.get("valid_through")
    if not valore:
        return False
    try:
        testo = str(valore)
        if len(testo) == 10:
            return datetime.strptime(testo, "%Y-%m-%d").date() < datetime.now(UTC).date()
        parsed = datetime.fromisoformat(testo)
        return (parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed) < datetime.now(UTC)
    except ValueError:
        return False


def _esito_pagina(status: int, url: str, originale: str, testo: str) -> bool | None:
    from .jobposting import _estrai_ld
    if status in (404, 410):
        return False
    if status != 200:
        return None
    if _redirect_a_elenco(url, originale) or _CHIUSO.search(testo):
        return False
    try:
        jobposting = _estrai_ld(testo)
    except Exception:  # noqa: BLE001
        return None
    if jobposting:
        return not _valid_through_scaduto(jobposting)
    if _SPA_VUOTA.search(testo):
        return None
    visibile = re.sub(r"<[^>]+>", " ", re.sub(r"<(?:script|style)\b.*?</(?:script|style)>",
                                               " ", testo, flags=re.IGNORECASE | re.DOTALL))
    return False if len(re.sub(r"\s+", " ", visibile).strip()) >= 500 else None


def _prova_vita_jsonld_stats(dsn: str, giorni: int = GIORNI_SCADENZA_JSONLD,
                             limite: int = 2000,
                             solo_parziali_direct: bool = False) -> dict[str, int]:
    """Prova ogni candidato; nessuna scadenza per sola assenza o errore di rete."""
    import time
    from concurrent.futures import ThreadPoolExecutor

    import httpx

    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn, \
            httpx.Client(timeout=8, follow_redirects=True,
                         headers={"User-Agent": "nivult-ats/0.1"},
                         limits=httpx.Limits(max_connections=4)) as cl:
        cand = conn.execute("""
            WITH candidati AS (
                SELECT j.id, j.slug, j.url, j.fetched_at,
                       COALESCE(c.source_type, 'direct') AS source_type,
                       c.lettura_parziale
                  FROM ats_jobs j
                  JOIN ats_companies c ON c.platform_id=j.platform_id AND c.slug=j.slug
                 WHERE j.platform_id='jsonld' AND j.expired_at IS NULL
                   AND j.fetched_at < now() - make_interval(days => %s)
                   AND ((NOT c.lettura_parziale AND j.absent_since < now() - make_interval(days => %s)
                         AND j.absence_count >= 2 AND c.last_ok_at > j.fetched_at)
                        OR (c.lettura_parziale
                            AND (NOT %s::boolean OR COALESCE(c.source_type, 'direct')='direct')))
            ), per_dominio AS (
                SELECT *, row_number() OVER (PARTITION BY slug ORDER BY fetched_at, id) AS rn
                  FROM candidati
            )
            SELECT id, slug, url FROM per_dominio WHERE rn <= 20
             ORDER BY CASE source_type WHEN 'direct' THEN 0 WHEN 'aggregator' THEN 1 ELSE 2 END,
                      fetched_at ASC LIMIT %s""", (giorni, giorni, solo_parziali_direct, limite)).fetchall()
        stats = {"candidati": len(cand), "vivi": 0, "scaduti": 0, "inconclusivi": 0}
        if not cand:
            return stats

        def sonda(r):
            try:
                p = cl.get(r["url"])
                return r["id"], _esito_pagina(p.status_code, str(p.url), r["url"], p.text)
            except (httpx.HTTPError, ValueError):
                return r["id"], None

        gruppi = {}
        for riga in cand:
            gruppi.setdefault(riga["slug"], []).append(riga)

        def dominio(righe):
            esiti = []
            for i, riga in enumerate(righe):
                if i:
                    time.sleep(0.5)
                esiti.append(sonda(riga))
            return esiti

        esiti_per_id = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            for esiti in pool.map(dominio, gruppi.values()):
                esiti_per_id.update(esiti)
        for esito in esiti_per_id.values():
            stats["vivi" if esito is True else
                  "scaduti" if esito is False else "inconclusivi"] += 1
        vivi = [jid for jid, esito in esiti_per_id.items() if esito is True]
        morti = [jid for jid, esito in esiti_per_id.items() if esito is False]
        for i in range(0, len(vivi), 1000):
            conn.execute("""UPDATE ats_jobs SET fetched_at=now(), absent_since=NULL,
                            absence_count=0 WHERE id=ANY(%s::uuid[])""",
                         (vivi[i:i + 1000],))
        scaduti = 0
        for i in range(0, len(morti), 1000):
            scaduti += conn.execute("""UPDATE ats_jobs SET expired_at=now(), closure_reason='jsonld_prova_vita'
                            WHERE id=ANY(%s::uuid[]) AND expired_at IS NULL""",
                         (morti[i:i + 1000],)).rowcount
        stats["scaduti"] = scaduti
        return stats


def _prova_vita_jsonld(dsn: str, giorni: int = GIORNI_SCADENZA_JSONLD,
                       limite: int = 2000) -> tuple[int, int]:
    stats = _prova_vita_jsonld_stats(dsn, giorni, limite)
    return stats["scaduti"], stats["vivi"]


def expira(
    dsn: str,
    giorni: int = GIORNI_SCADENZA,
    *,
    giorni_zombie: int = 365,
    dry_run: bool = False,
) -> int:
    """Chiude assenze confermate e offerte attive ininterrottamente da oltre un anno."""
    from .adapters import ADAPTERS
    from .qualita_dati import RIFIUTO_TENANT_MINIMO, RIFIUTO_TENANT_QUOTA

    con_adapter = [p for p in sorted(ADAPTERS) if p != "jsonld"]
    cte = """
        WITH cand AS MATERIALIZED (
            SELECT j.id, j.platform_id, j.slug, j.active_since, j.fetched_at,
                   CASE WHEN j.active_since < now() - make_interval(days => %s)
                        THEN 'zombie_365d' ELSE 'last_seen_3d' END AS motivo
              FROM ats_jobs j
             WHERE j.expired_at IS NULL
               AND j.active_since IS NOT NULL
               AND (j.active_since < now() - make_interval(days => %s)
                    OR (j.platform_id = ANY(%s)
                        AND j.fetched_at < now() - make_interval(days => %s)
                        AND j.absent_since < now() - make_interval(days => %s)
                        AND j.absence_count >= 2
                        AND EXISTS (SELECT 1 FROM ats_companies c
                                     WHERE c.platform_id = j.platform_id
                                       AND c.slug = j.slug
                                       AND c.last_ok_at > j.fetched_at
                                       AND c.lettura_parziale = false
                                       AND COALESCE(c.source_type, CASE
                                           WHEN j.platform_id IN ('francetravail','bundesanstellung',
                                               'arbetsformedlingen','eures','nav','mycareersfuture',
                                               'epraca','nva') THEN 'public_board'
                                           WHEN j.platform_id='agenzie' THEN 'staffing'
                                           ELSE 'direct' END) = 'direct')))),
        att_tenant AS (
            SELECT platform_id, slug, count(*) AS tot FROM ats_jobs
             WHERE expired_at IS NULL GROUP BY 1, 2),
        rifiuto_tenant AS (
            SELECT c.platform_id, c.slug, count(*) AS n, a.tot
              FROM cand c JOIN att_tenant a USING (platform_id, slug)
             WHERE c.motivo = 'last_seen_3d'
             GROUP BY c.platform_id, c.slug, a.tot
            HAVING count(*) >= %s AND count(*) > a.tot * %s),
        att_platform AS (
            SELECT platform_id, count(*) AS tot FROM ats_jobs
             WHERE expired_at IS NULL GROUP BY 1),
        rifiuto_platform AS (
            SELECT c.platform_id, count(*) AS n, a.tot
              FROM cand c JOIN att_platform a USING (platform_id)
             WHERE c.motivo = 'last_seen_3d'
             GROUP BY c.platform_id, a.tot
            HAVING count(*) >= %s AND count(*) > a.tot * %s),
        idonei AS (
            SELECT c.* FROM cand c
             WHERE c.motivo = 'zombie_365d'
                OR (NOT EXISTS (SELECT 1 FROM rifiuto_tenant r
                                 WHERE r.platform_id = c.platform_id
                                   AND r.slug = c.slug)
                    AND NOT EXISTS (SELECT 1 FROM rifiuto_platform r
                                     WHERE r.platform_id = c.platform_id))),
        scelte AS (
            SELECT id, platform_id, slug, active_since, fetched_at, motivo
              FROM idonei WHERE motivo = 'last_seen_3d'
            UNION ALL
            SELECT id, platform_id, slug, active_since, fetched_at, motivo FROM (
                SELECT i.*, row_number() OVER (
                           PARTITION BY i.platform_id, i.slug
                           ORDER BY i.active_since, i.id) AS rn
                  FROM idonei i
                 WHERE i.motivo = 'zombie_365d'
                   AND NOT EXISTS (SELECT 1 FROM ats_jobs z
                                    WHERE z.closure_reason = 'zombie_365d'
                                      AND z.expired_at > now() - interval '1 day')
                 ORDER BY i.active_since, i.id) z
             WHERE rn <= %s LIMIT %s)
    """
    params = (
        giorni_zombie, giorni_zombie, con_adapter, giorni, giorni,
        RIFIUTO_TENANT_MINIMO, RIFIUTO_TENANT_QUOTA,
        RIFIUTO_MINIMO, RIFIUTO_QUOTA,
        ZOMBIE_LIMITE_TENANT_GIORNALIERO, ZOMBIE_LIMITE_GIORNALIERO,
    )
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                cte + """
                SELECT COALESCE((SELECT json_agg(r) FROM (
                           SELECT platform_id || '/' || slug AS piattaforma,
                                  n AS scadrebbero, tot AS attive FROM rifiuto_tenant
                           UNION ALL
                           SELECT platform_id AS piattaforma,
                                  n AS scadrebbero, tot AS attive FROM rifiuto_platform
                         ) r), '[]'::json), (SELECT count(*) FROM scelte)
                """,
                params,
            )
            report, candidati = cur.fetchone()
            rifiutate = [(r["piattaforma"], r["scadrebbero"], r["attive"]) for r in report]
            n = candidati
            if not dry_run:
                cur.execute(
                    cte + """
                    UPDATE ats_jobs j SET expired_at = now(), closure_reason = s.motivo
                      FROM scelte s
                     WHERE j.id = s.id AND j.expired_at IS NULL
                       AND j.fetched_at = s.fetched_at
                       AND j.active_since = s.active_since
                    RETURNING j.id
                    """,
                    params,
                )
                n = cur.rowcount
        if not dry_run:
            conn.commit()
    n_j = vivi_j = 0
    if not dry_run:
        n_j, vivi_j = _prova_vita_jsonld(dsn, GIORNI_SCADENZA_JSONLD)
        n += n_j
        _segna_rifiuto(rifiutate)
    if n_j or vivi_j:
        log.info("expira jsonld con prova di vita: %d scadute, %d riviste vive", n_j, vivi_j)
    log.info("expira%s: %d offerte candidate/chiuse", " dry-run" if dry_run else "", n)
    for pid, k, tot in rifiutate:
        log.warning("expira: RIFIUTATA scadenza di massa su %s: %d di %d attive (%.0f%%)",
                    pid, k, tot, 100.0 * k / max(tot, 1))
    return n


RIFIUTO_QUOTA = 0.30
RIFIUTO_MINIMO = 500
ZOMBIE_LIMITE_TENANT_GIORNALIERO = 100
ZOMBIE_LIMITE_GIORNALIERO = 1000
RIFIUTO_FILE = "/opt/nivult/expira-rifiutata.json"


def _segna_rifiuto(rifiutate: list) -> None:
    """Il rifiuto lascia una traccia con l'ora: la sentinella apre un
    incidente finche' la traccia e' recente (il volano ripete expira
    ogni 10 minuti, quindi «recente» = il guasto e' ancora li')."""
    import json
    import os
    import time
    try:
        if rifiutate:
            with open(RIFIUTO_FILE, "w") as f:
                json.dump({"at": time.time(),
                           "piattaforme": [{"piattaforma": p, "scadrebbero": k, "attive": t}
                                           for p, k, t in rifiutate]}, f)
        elif os.path.exists(RIFIUTO_FILE):
            os.remove(RIFIUTO_FILE)
    except OSError:
        pass


# ── 2. NORMALIZZA ─────────────────────────────────────────────────

def _estrai_stipendio(raw: dict, piattaforma: str) -> tuple:
    """(min, max, valuta, contratto) dal raw, per piattaforma."""
    if not isinstance(raw, dict):
        return None, None, None, None

    def num(x):
        try:
            return float(str(x).replace(",", ".").replace(" ", ""))
        except (ValueError, TypeError):
            return None

    if piattaforma == "workday":
        # workday: raw ha postedOn, locationPath, titleText...
        # lo stipendio non c'è quasi mai nell'elenco
        return None, None, None, raw.get("timeType") or raw.get("postedOn")
    if piattaforma == "smartrecruiters":
        # smartrecruiters: compensation, typeOfEmployment
        comp = (raw or {}).get("customField") or []
        comp_d = {}
        for c in comp if isinstance(comp, list) else []:
            if isinstance(c, dict) and c.get("fieldId") in (
                    "compensation", "typeOfEmployment", "department"):
                comp_d[c["fieldId"]] = c.get("valueLabel")
        return None, None, None, comp_d.get("typeOfEmployment")
    if piattaforma == "workable":
        # workable: salary_min/salary_max/salary_currency/employment_type
        return (num(raw.get("salary_min")), num(raw.get("salary_max")),
                raw.get("salary_currency"), raw.get("employment_type"))
    if piattaforma == "bamboohr":
        return None, None, None, raw.get("employmentStatusLabel")
    if piattaforma == "softgarden":
        return None, None, None, None
    if piattaforma == "varbi":
        return None, None, None, None
    if piattaforma == "oracle":
        return None, None, None, raw.get("ContractType") or raw.get("JobSchedule")
    if piattaforma == "phenom":
        return None, None, None, None
    if piattaforma == "join":
        # join: salaryAmountFrom/To con salaryFrequency
        return (num(raw.get("salaryAmountFrom")), num(raw.get("salaryAmountTo")),
                "EUR", raw.get("employmentType", {}).get("name")
                if isinstance(raw.get("employmentType"), dict) else None)
    if piattaforma == "radancy":
        return None, None, None, None
    if piattaforma == "adp":
        return None, None, None, (raw.get("workLevelCode") or {}).get("shortName")
    # ripiego generico: campi con nomi comuni
    return (num(raw.get("salary_min") or raw.get("salaryMin")),
            num(raw.get("salary_max") or raw.get("salaryMax")),
            raw.get("salary_currency") or raw.get("salaryCurrency"),
            raw.get("employment_type") or raw.get("employmentType"))


def normalizza(dsn: str, limite: int = 5000) -> int:
    """Estrae stipendio e contratto dal raw nelle colonne comuni."""
    fatti = 0
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, platform_id, raw FROM ats_jobs
                 WHERE normalized_at IS NULL AND raw IS NOT NULL
                   AND raw::text != '{}'
                 ORDER BY platform_id
                 LIMIT %s
            """, (limite,))
            righe = cur.fetchall()
        for jid, pid, raw in righe:
            smin, smax, valuta, contratto = _estrai_stipendio(raw, pid)
            # I raw di 62 piattaforme portano forme arbitrarie: quando un
            # campo che dovrebbe essere piatto arriva come dict, meglio
            # NULL a database che il giro morto. Successo il 2026-08-31:
            # un contratto arrivato dict ha ucciso la normalizza con
            # «cannot adapt type dict», e ogni notte moriva sulla stessa
            # riga avvelenata senza committare niente.
            smin = smin if isinstance(smin, (int, float)) else None
            smax = smax if isinstance(smax, (int, float)) else None
            valuta = (valuta.strip()[:8] or None) if isinstance(valuta, str) else None
            from .salari import _risultato_salario
            salario = _risultato_salario(smin, smax, valuta, None)
            if salario is None:
                smin = smax = valuta = None
            else:
                smin, smax, valuta, _ = salario
            # nel NOSTRO vocabolario, mai il grezzo della piattaforma
            # («FullTime», «Tempo pieno»): un valore che nessun filtro
            # trova e' peggio di un NULL
            contratto = normalizza_contratto(contratto) if isinstance(contratto, (str, dict)) else None
            if contratto is None:
                # la piattaforma non ha una regola sua, o il campo era vuoto:
                # si provano le chiavi note (misurato 06/09: 140k offerte
                # con il contratto scritto nel grezzo e NULL in colonna)
                contratto = contratto_da_raw(raw)
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE ats_jobs SET salary_min = %s, salary_max = %s,
                      salary_currency = %s, employment_type = %s,
                      normalized_at = now()
                    WHERE id = %s
                """, (smin, smax, valuta, contratto, jid))
            fatti += 1
        conn.commit()
    log.info("normalizza: %d offerte elaborate", fatti)
    return fatti



# ── 2b. ARRICCHISCI (backfill) ────────────────────────────────────

def _paese_dal_raw(raw: dict, piattaforma: str):
    """Il paese sepolto nel raw, per piattaforma."""
    if not isinstance(raw, dict):
        return None
    if piattaforma == "lever":
        c = raw.get("country")
        return c.strip().upper() if isinstance(c, str) and len(c) == 2 else None
    if piattaforma == "softgarden":
        # jobLocation.address.addressCountry = "Deutschland"
        jl = (raw.get("item") or raw).get("jobLocation") or raw.get("jobLocation")
        if isinstance(jl, dict):
            addr = jl.get("address") or {}
            paese = addr.get("addressCountry")
            if paese:
                return _iso_da_nome(paese)
    if piattaforma == "oracle":
        p = raw.get("PrimaryLocation")
        if isinstance(p, str) and "," not in p:
            return _iso_da_nome(p)
    if piattaforma == "cornerstone":
        locs = raw.get("locations") or []
        if locs and isinstance(locs[0], dict):
            c = locs[0].get("country")
            if c and len(c) == 2:
                return c.upper()
            if c:
                return _iso_da_nome(c)
    if piattaforma == "greenhouse":
        loc = raw.get("location") or {}
        nome = loc.get("name") or ""
        # "Austin, TX; Toronto, Canada" → prova ogni segmento
        for pezzo in reversed(nome.replace(";", ",").split(",")):
            pezzo = pezzo.strip()
            if pezzo:
                iso = _iso_da_nome(pezzo)
                if iso:
                    return iso
    return None


_NOMI_PAESI = {
    "ITALY": "IT", "FRANCE": "FR", "GERMANY": "DE", "DEUTSCHLAND": "DE",
    "SPAIN": "ES", "ESPANA": "ES", "UNITED KINGDOM": "GB", "NETHERLANDS": "NL",
    "BELGIUM": "BE", "SWEDEN": "SE", "SWITZERLAND": "CH", "AUSTRIA": "AT",
    "POLAND": "PL", "PORTUGAL": "PT", "DENMARK": "DK", "IRELAND": "IE",
    "NORWAY": "NO", "FINLAND": "FI", "UNITED STATES": "US", "USA": "US",
    "CANADA": "CA", "CHINA": "CN", "INDIA": "IN", "AUSTRALIA": "AU",
    "JAPAN": "JP", "BRAZIL": "BR", "MEXICO": "MX", "SINGAPORE": "SG",
}


def _iso_da_nome(nome: str) -> str | None:
    n = nome.strip().upper()
    if len(n) == 2 and n.isalpha():
        return n
    return _NOMI_PAESI.get(n) or iso_da_nome_intero(nome)


def _data_dal_raw(raw: dict, piattaforma: str):
    """La data di pubblicazione sepolta nel raw."""
    if not isinstance(raw, dict):
        return None
    if piattaforma == "cornerstone":
        d = raw.get("postingEffectiveDate")
        if d and d != "-":
            for fmt in ("%m/%d/%Y", "%d.%m.%Y"):
                try:
                    return datetime.strptime(d, fmt).replace(tzinfo=UTC)
                except ValueError:
                    continue
    if piattaforma == "jibe":
        icims = ((raw.get("meta_data") or {}).get("icims") or {})
        d = ((icims.get("primary_posted_site_object") or {}).get("datePosted"))
        if d:
            try:
                return datetime.fromisoformat(d)
            except ValueError:
                pass
    return None


def arricchisci(dsn: str, limite: int = 100000) -> dict:
    """Backfill: paese e data dal raw, per le piattaforme che li hanno."""
    stats = {"paesi": 0, "date": 0, "visti": 0}
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, platform_id, raw FROM ats_jobs
                 WHERE (country IS NULL OR posted_at IS NULL)
                   AND raw IS NOT NULL AND raw::text != '{}'
                   AND platform_id IN ('lever', 'softgarden', 'oracle',
                        'cornerstone', 'greenhouse', 'jibe')
                 LIMIT %s
            """, (limite,))
            righe = cur.fetchall()
        for jid, pid, raw in righe:
            if not isinstance(raw, dict):
                continue
            stats["visti"] += 1
            paese = _paese_dal_raw(raw, pid)
            data = _data_dal_raw(raw, pid)
            if paese or data:
                with conn.cursor() as cur:
                    cur.execute("""
                        UPDATE ats_jobs
                           SET country = COALESCE(country, %s),
                               posted_at = COALESCE(posted_at, %s)
                         WHERE id = %s
                    """, (paese, data, jid))
                stats["paesi"] += 1 if paese else 0
                stats["date"] += 1 if data else 0
        conn.commit()
    log.info("arricchisci: %s", stats)
    return stats


# ── 3. DEDUP ──────────────────────────────────────────────────────

def _chiave(titolo: str, slug: str, citta: str | None) -> str | None:
    """La chiave di dedup: titolo+azienda+luogo, appiattita."""
    def pulisci(s):
        s = unicodedata.normalize("NFKD", s or "")
        s = s.lower()
        s = re.sub(r"[^a-z0-9 ]", " ", s)
        s = re.sub(r"\s+", " ", s).strip()
        return s
    t = pulisci(titolo)
    a = pulisci(slug)
    if not t or not a:
        return None
    localita = pulisci(citta)[:24] if citta else ""
    return f"{t[:60]}|{a}|{localita}"


def dedup(dsn: str, limite: int = 50000) -> int:
    """Calcola la duplicate_key e marca i duplicati."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, title, slug, city FROM ats_jobs
                 WHERE duplicate_key IS NULL
                 ORDER BY id
                 LIMIT %s
            """, (limite,))
            righe = cur.fetchall()

        def _scrivi(lotto: list) -> None:
            # in ordine di id e a lotti corti: i demoni toccano le stesse
            # righe, e 50k UPDATE sparsi in un'unica transazione erano un
            # calamita-deadlock (FALLITO in manutenzione). Un tentativo
            # di riserva per gli incroci residui.
            for _ in range(2):
                try:
                    with conn.cursor() as cur:
                        cur.executemany(
                            "UPDATE ats_jobs SET duplicate_key = %s "
                            "WHERE id = %s", lotto)
                    return
                except psycopg.errors.DeadlockDetected:
                    pass
            raise RuntimeError("dedup: lotto bloccato due volte")

        lotto: list = []
        for jid, titolo, slug, citta in righe:
            lotto.append((_chiave(titolo, slug, citta), jid))
            if len(lotto) >= 300:
                _scrivi(lotto)
                lotto = []
        if lotto:
            _scrivi(lotto)
    # statistiche: quante chiavi condivise
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT count(*) FROM (
                SELECT duplicate_key FROM ats_jobs
                 WHERE expired_at IS NULL AND duplicate_key IS NOT NULL
                 GROUP BY duplicate_key HAVING count(*) > 1) s
        """)
        n = cur.fetchone()[0]
    log.info("dedup: %d chiavi con più offerte vive", n)
    return n


# ── statistiche ────────────────────────────────────────────────────

def stats(dsn: str) -> None:
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM ats_jobs")
        tot = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM ats_jobs WHERE expired_at IS NOT NULL")
        scad = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM ats_jobs WHERE salary_min IS NOT NULL")
        stip = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM ats_jobs WHERE employment_type IS NOT NULL")
        contr = cur.fetchone()[0]
        cur.execute("""
            SELECT count(*) FROM (
                SELECT duplicate_key FROM ats_jobs
                 WHERE expired_at IS NULL AND duplicate_key IS NOT NULL
                 GROUP BY duplicate_key HAVING count(*) > 1) s
        """)
        dup = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM ats_jobs WHERE expired_at IS NULL")
        vive = cur.fetchone()[0]
    print(f"\nofferte totali:       {tot}")
    print(f"vive (non scadute):   {vive}")
    print(f"scadute:              {scad}")
    print(f"con stipendio:        {stip}")
    print(f"con tipo contratto:   {contr}")
    print(f"chiavi duplicate:     {dup}")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)-8s %(message)s")
    ap = argparse.ArgumentParser(prog="nivult.ats.mantenimento",
                                 description=__doc__)
    ap.add_argument("--expira", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="per --expira: mostra il piano senza scritture o probe HTTP")
    ap.add_argument("--normalizza", action="store_true")
    ap.add_argument("--dedup", action="store_true")
    ap.add_argument("--arricchisci", action="store_true",
                    help="backfill paese/data dal raw (lever, softgarden, oracle…)")
    ap.add_argument("--prova-vita-jsonld-parziali", action="store_true")
    ap.add_argument("--limite", type=int, default=5000)
    ap.add_argument("--stats", action="store_true")
    args = ap.parse_args(argv)

    if args.expira:
        expira(ATS_DSN, dry_run=args.dry_run)
    if args.normalizza:
        normalizza(ATS_DSN, args.limite)
    if args.dedup:
        dedup(ATS_DSN, args.limite * 10)
    if args.arricchisci:
        arricchisci(ATS_DSN, args.limite)
    if args.prova_vita_jsonld_parziali:
        log.info("prova vita parziali direct: %s", _prova_vita_jsonld_stats(
            ATS_DSN, limite=args.limite, solo_parziali_direct=True))
    if args.stats:
        stats(ATS_DSN)
    if not (args.expira or args.normalizza or args.dedup
            or args.arricchisci or args.prova_vita_jsonld_parziali or args.stats):
        ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
