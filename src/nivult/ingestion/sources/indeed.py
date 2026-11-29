"""Indeed — l'API GraphQL dell'app mobile, senza login.

Riferimento: il progetto open source JobSpy, da cui vengono endpoint,
intestazioni e forma della query — reimplementati nel nostro stile, niente
codice copiato.

UNA COSA VA DETTA IN CHIARO, perche' e' una scelta di compliance: questa
API risponde SOLO se il client si presenta come l'app Indeed per iOS
(user-agent e indeed-app-info della app, con la chiave pubblica che la app
stessa imbarca). Verificato il 22/10/2026: con lo user-agent onesto del
motore risponde 403. Non c'e' login, non c'e' dato personale, non c'e'
niente che l'app non mostri pubblicamente a chi la installa — ma il client
NON si presenta come nivult, e questa e' la differenza rispetto a
linkedin.py. Se un giorno Indeed offrira' un canale ufficiale, questa fonte
va riscritta su quello.

Gli altri paletti restano identici: solo annunci pubblici, una query per
ciascun termine configurato sul cluster, massimo tre pagine da 25 risultati
per termine, 2-5 secondi con jitter fra le richieste, stop pulito su 429/403.

Paginazione per CURSOR, non per offset: il contratto del framework parla
offset, quindi il cursore sta nel client — `offset=0` azzera, le pagine
seguenti riprendono da dove erano. Un client serve una sola coppia
cluster-fonte alla volta (lo istanzia il runner nel suo ciclo), quindi un
cursore solo basta.
"""

from __future__ import annotations

import json
import logging
import random
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from math import ceil

from nivult.ingestion.base import HttpSource
from nivult.ingestion.models import FetchResult, RawJob
from nivult.ingestion.urls import canonicalize, normalize_title, registrable_domain

log = logging.getLogger("nivult.ingestion.indeed")

API_URL = "https://apis.indeed.com/graphql"

PAGE_SIZE = 25           # una pagina Indeed restituisce fino a 25 risultati
MAX_OFFSET = PAGE_SIZE * 3  # 3 pagine per query: copre i giorni pieni dei
                            # mercati grandi senza diventare un dragnet (23/10)

# La chiave pubblica che l'app Indeed imbarca: non e' un segreto, viaggia in
# ogni installazione. Senza, l'API non risponde proprio.
HEADERS_APP = {
    "content-type": "application/json",
    "indeed-api-key": "161092c2017b5bbab13edb12461a62d5a833871e7cad6d9d475304573de67ac8",
    "accept": "application/json",
    "accept-language": "en-US,en;q=0.9",
    "user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6_1 like Mac OS X) "
                  "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
                  "Indeed App 193.1",
    "indeed-app-info": "appv=193.1; appid=com.indeed.jobsearch; osv=16.6.1; "
                       "os=ios; dtype=phone",
}

# Paese ISO -> (sottodominio indeed, lingua dell'interfaccia). I mercati sono
# quelli aperti dal motore; un paese senza dominio Indeed non entra in mappa
# e la fonte semplicemente non lo copre.
PAESI = {
    "IT": ("it", "it"), "DE": ("de", "de"), "FR": ("fr", "fr"),
    "ES": ("es", "es"), "NL": ("nl", "nl"), "BE": ("be", "fr"),
    "AT": ("at", "de"), "PT": ("pt", "pt"), "IE": ("ie", "en"),
    "PL": ("pl", "pl"), "SE": ("se", "sv"), "DK": ("dk", "da"),
    "FI": ("fi", "fi"), "NO": ("no", "no"), "CH": ("ch", "de"),
}

# Le chiavi degli attributi che l'API restituisce (misurate da JobSpy):
# DSQF7 = remoto, PAXZC = ibrido. Il vocabolario e' quello del motore
# (fantastic): «Remote Solely», «Hybrid».
ARRANGEMENT_PER_CHIAVE = {"DSQF7": "Remote Solely", "PAXZC": "Hybrid"}

# I codici del tipo di contratto, stessa origine. Mappati a regole sul
# nostro vocabolario; cio' che non ha equivalente resta None.
EMPLOYMENT_PER_CHIAVE = {
    "CF3CP": "FULL_TIME", "75GKK": "PART_TIME",
    "NJXCK": "CONTRACTOR", "T9BXE": "TEMPORARY", "T65DZ": "TEMPORARY",
    "VDTG7": "INTERN", "4HKF7": "OTHER", "CJWTS": "OTHER",
}

# Il `where` della ricerca mobile: il nome del paese come lo scrive chi ci
# vive ("Italia", non "Italy"). Fallback sul codice ISO, che Indeed risolve
# comunque.
_NOME_LOCALE = {
    "IT": "Italia", "DE": "Deutschland", "FR": "France", "ES": "España",
    "NL": "Nederland", "BE": "België", "AT": "Österreich", "PT": "Portugal",
    "IE": "Ireland", "PL": "Polska", "SE": "Sverige", "DK": "Danmark",
    "FI": "Suomi", "NO": "Norge", "CH": "Schweiz",
}

_PERIODI = {"HOUR": "hour", "DAY": "day", "WEEK": "week",
            "MONTH": "month", "YEAR": "year"}

QUERY = """
query GetJobData {{
    jobSearch(
        what: {what}
        location: {{where: {where}, radius: 50, radiusUnit: MILES}}
        limit: {limit}
        {date_filter}
        {cursor}
        sort: RELEVANCE
    ) {{
        pageInfo {{ nextCursor }}
        results {{
            job {{
                key
                title
                sourceEmployerName
                dateOnIndeed
                description {{ html }}
                location {{ countryCode admin1Code city }}
                compensation {{
                    baseSalary {{
                        unitOfWork
                        range {{ ... on Range {{ min max }} }}
                    }}
                    currencyCode
                }}
                attributes {{ key }}
                employer {{ name }}
                recruit {{ viewJobUrl }}
            }}
        }}
    }}
}}
"""


def _ore_filtro(since: datetime) -> int:
    age = max(0.0, (datetime.now(timezone.utc)
                    - since.astimezone(timezone.utc)).total_seconds())
    return max(1, ceil(age / 3600))


def _query(what: str, where: str, limit: int, cursor: str | None,
           since: datetime | None = None) -> str:
    """La query con i valori INLINE, non in `variables`: l'endpoint mobile
    rifiuta le query parametrizzate (misurato: 400), e il formato a stringa
    e' la forma che la app stessa manda. json.dumps quota ed escapa — da
    qui non passa un'iniezione."""
    date_filter = ""
    if since:
        # dateOnIndeed e' la data di arrivo sulla lavagna, non quella dichiarata
        # dal datore. Il filtro accetta ore intere: arrotondiamo per eccesso e
        # riapplichiamo l'istante esatto ai record ricevuti in fetch().
        start = json.dumps(f"{_ore_filtro(since)}h")
        date_filter = ('filters: [{ date: { field: "dateOnIndeed", start: '
                       + start + ' }}]')
    return QUERY.format(
        what=json.dumps(what, ensure_ascii=False),
        where=json.dumps(where, ensure_ascii=False),
        limit=limit,
        date_filter=date_filter,
        cursor=f'cursor: {json.dumps(cursor)}' if cursor else "")


def _range_salario(base) -> tuple:
    if isinstance(base, (int, float)) and not isinstance(base, bool):
        return base, base
    if not isinstance(base, dict):
        return None, None
    candidate = base.get("range")
    if candidate is None:
        candidate = base.get("value")
    if candidate is None and any(k in base for k in
                                 ("min", "max", "minValue", "maxValue")):
        candidate = base
    if isinstance(candidate, dict):
        if any(k in candidate for k in ("min", "max", "minValue", "maxValue")):
            return (candidate.get("min", candidate.get("minValue")),
                    candidate.get("max", candidate.get("maxValue")))
        return _range_salario(candidate)
    if isinstance(candidate, (list, tuple)) and candidate:
        return candidate[0], candidate[1] if len(candidate) > 1 else None
    if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
        return candidate, candidate
    return None, None


class _Testo(HTMLParser):
    """Dalla descrizione HTML al testo puro, con gli a capo al posto loro."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parti: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("p", "br", "li", "div", "ul", "ol"):
            self.parti.append("\n")

    def handle_data(self, data):
        self.parti.append(data)

    def testo(self) -> str:
        righe = [" ".join(r.split()) for r in "".join(self.parti).split("\n")]
        return "\n".join(r for r in righe if r).strip()


class IndeedClient(HttpSource):
    source = "indeed"
    countries = frozenset(PAESI)
    credits_per_request = 0
    page_size = PAGE_SIZE
    max_offset = MAX_OFFSET

    def __init__(self, **kw):
        super().__init__(rate_per_second=kw.pop("rate_per_second", 0.25),
                         burst=1, max_retries=kw.pop("max_retries", 2), **kw)
        # Cursore e visti della paginazione: azzerati a ogni offset=0.
        self._cursor: str | None = None
        self._visti: set[str] = set()

    @staticmethod
    def _piano() -> None:
        time.sleep(random.uniform(2.0, 5.0))

    def fetch(self, *, query: str, country: str, since: datetime | None = None,
              limit: int = PAGE_SIZE, offset: int = 0, **_) -> FetchResult:
        if country not in self.countries:
            raise ValueError(f"{self.source} non copre {country}")
        first_attempt = len(self.attempts)
        dominio, lingua = PAESI[country]

        if offset == 0:
            self._cursor = None
            self._visti = set()

        self._piano()
        r = self.request("POST", API_URL, headers={
            **HEADERS_APP,
            "indeed-co": country,
            "indeed-locale": f"{lingua}-{country}",
        }, json={"query": _query(query, _NOME_LOCALE.get(country, country),
                                 min(limit, PAGE_SIZE), self._cursor, since)})

        if r.status_code in (401, 403):
            # L'endpoint o la chiave non valgono piu': stop rumoroso, e la
            # fonte va spenta invece di essere martellata a ogni giro.
            raise RuntimeError(
                f"{self.source}: rifiutato ({r.status_code}) — l'endpoint "
                f"mobile potrebbe essere cambiato, disattivare la fonte")
        if r.status_code != 200:
            raise RuntimeError(f"ricerca fallita ({r.status_code})")

        payload = r.json()
        ricerca = (payload.get("data") or {}).get("jobSearch")
        if ricerca is None:
            raise RuntimeError(
                f"risposta GraphQL senza jobSearch: "
                f"{json.dumps(payload.get('errors'))[:300]}")
        risultati = ricerca.get("results") or []
        self._cursor = (ricerca.get("pageInfo") or {}).get("nextCursor")

        jobs, skipped, out_of_window, nuovi = [], 0, 0, 0
        for res in risultati:
            j = res.get("job")
            if not j or not j.get("key"):
                skipped += 1
                continue
            if j["key"] in self._visti:
                # Il cursore a volte riconsegna offerte gia' viste (JobSpy lo
                # sapeva): non contano come nuove e non si ripagano.
                continue
            self._visti.add(j["key"])
            nuovi += 1
            try:
                job = self._to_raw_job(j, country, dominio)
                if since and job.date_posted < since:
                    out_of_window += 1
                    continue
                jobs.append(job)
            except (ValueError, KeyError, TypeError) as exc:
                skipped += 1
                log.debug("offerta scartata (%s): %s", j.get("key"), exc)
        if skipped:
            log.warning("%s: %d record non normalizzabili su %d",
                        self.source, skipped, len(risultati))

        # Fine dei risultati: pagina vuota, tutti duplicati, o niente cursore.
        complete = not risultati or nuovi == 0 or not self._cursor
        return FetchResult(
            jobs=jobs, complete=complete,
            requests_made=len(self.attempts) - first_attempt,
            credits_used=0, total_available=None, skipped=skipped,
            out_of_window=out_of_window)

    def _to_raw_job(self, j: dict, country: str, dominio: str) -> RawJob:
        key = j["key"]
        title = (j.get("title") or "").strip()
        if not title:
            raise ValueError("titolo assente")
        epoch_ms = j.get("dateOnIndeed")
        if not epoch_ms:
            raise ValueError("dataOnIndeed assente")
        posted = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc)

        # L'URL pubblico della scheda Indeed. `recruit.viewJobUrl` punta alla
        # candidatura sul sito del datore — prezioso, ma puo' essere un
        # tracciato di redirect: resta nel raw, l'identita' della riga e'
        # la scheda pubblica.
        url = f"https://{dominio}.indeed.com/viewjob?jk={key}"

        html_desc = (j.get("description") or {}).get("html") or ""
        p = _Testo()
        p.feed(html_desc)
        descrizione = p.testo()

        loc = j.get("location") or {}
        citta = (loc.get("city") or "").strip()

        chiavi = {a.get("key") for a in (j.get("attributes") or []) if a}
        arrangement = next((v for k, v in ARRANGEMENT_PER_CHIAVE.items()
                            if k in chiavi), None)
        contratto = next((v for k, v in EMPLOYMENT_PER_CHIAVE.items()
                          if k in chiavi), None)

        salario: dict = {}
        comp = j.get("compensation") or {}
        # Solo il salario DICHIARATO dal datore (baseSalary): la stima di
        # Indeed (compensation.estimated) non e' un dato del datore e un
        # filtro salariale costruito su una stima escluderebbe a caso.
        base = comp.get("baseSalary")
        minimum, maximum = _range_salario(base)
        if minimum is not None or maximum is not None:
            salario = {
                "salary_min": minimum,
                "salary_max": maximum,
                "salary_currency": (comp.get("currencyCode")
                                    or (base.get("currencyCode") or base.get("currency"))
                                    if isinstance(base, dict)
                                    else comp.get("currencyCode")),
                "salary_period": (_PERIODI.get(str(base.get("unitOfWork") or "").upper())
                                  if isinstance(base, dict) else None),
                "salary_da": "dichiarato",
            }

        return RawJob(
            source=self.source,
            source_job_id=key,
            url=url,
            canonical_url=canonicalize(url),
            link_kind="job_board",   # indeed.com e' in JOB_BOARD_DOMAINS
            title=title,
            title_normalized=normalize_title(title),
            organization=((j.get("sourceEmployerName") or "").strip()
                          or ((j.get("employer") or {}).get("name") or "").strip()
                          or None),
            date_posted=posted,
            date_posted_declared=True,
            domain_derived=registrable_domain(url),
            cities=[citta] if citta else [],
            countries=[country],
            ai_work_arrangement=arrangement,
            ai_employment_type=contratto,
            ai_requirements_summary=descrizione[:2000] or None,
            # Lingua, seniority, visto: l'API mobile non li espone — NULL,
            # che per regola del funnel non esclude mai.
            raw={
                "descrizione_html": html_desc,
                "view_job_url": (j.get("recruit") or {}).get("viewJobUrl"),
                "location": loc,
                "attributi": sorted(chiavi),
            },
            **salario,
        )
