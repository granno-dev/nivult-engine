"""Le pagine SEO programmatiche della vetrina: ATS, job board e soluzioni B2B.

L'idea è quella di fantastic.jobs (/ats/{slug}, /job-board/{slug}): una
pagina per fonte, coi numeri VIVI del nostro indice. Ogni pagina nasce da
due metà che non si mescolano:

  · i dati editoriali in dati/seo/, scritti a mano una volta (lo stato reale
    dell'API pubblica di quell'ATS, un esempio di codice vero, le FAQ
    specifiche) — è la parte che rende la pagina unica e non un clone;
  · le misure dal database ATS, ricalcolate a ogni giro sul perimetro attivo
    deduplicato dell'API. Solo le pagine ATS hanno un lastmod dinamico;
    job board, soluzioni e pagine sito usano date editoriali esplicite.

**Quality gate.** Una pagina ATS si pubblica solo se: esiste la voce
editoriale, la piattaforma è attiva, e ha almeno --min-attive offerte vive
(default 500). Gli HTML ATS che non superano il giro vengono rimossi.

**Idempotente e fuori dal repo.** Il modulo non tocca il DB in scrittura
(sole SELECT) e non scrive più in `vetrina/` del repo: genera in
`/mnt/HC_Volume_106941692/vetrina-seo` (`--vetrina` o `NIVULT_VETRINA_SEO_DIR`),
leggendo le pagine statiche da `--vetrina-base` (default `vetrina/` del repo,
sola lettura). La generazione avviene in una directory di staging sorella e
viene pubblicata con uno scambio atomico solo a giro riuscito: se fallisce,
la generazione precedente resta intatta e `/opt/nivult/engine/vetrina` non
si sporca. --dry-run stampa senza scrivere. --offline non apre database,
conserva i dati ATS già presenti e rigenera soltanto contenuti editoriali,
wrapper HTML e sitemap statiche. --solo-stats aggiorna solo `index.html` e
`llms.txt` nella `--vetrina` indicata (usato da `pubblica-vetrina.sh` sul
checkout fresco di `origin/main`, così le modifiche manuali su `main` non
vengono mai sovrascritte da una copia stantia).

    .venv/bin/python -m nivult.ats.pagine_seo --dry-run
    .venv/bin/python -m nivult.ats.pagine_seo
    .venv/bin/python -m nivult.ats.pagine_seo --solo workday
    .venv/bin/python -m nivult.ats.pagine_seo --offline
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

from nivult.ats.esporta import _skills_pulite
from nivult.ats.fonti_escluse import PIATTAFORME_ESCLUSE_PUBBLICO, SLUG_PUBBLICI_ESCLUSI
from nivult.ats.profilo import ha_rest_tecnico
from nivult.ponte_ats import ats_database_url

log = logging.getLogger("nivult.ats.pagine_seo")

SITO = "https://nivult.com"
RADICE = Path(__file__).resolve().parents[3]
TRUTH_TABLE_PATH = RADICE / "dati" / "seo" / "truth_table.json"
VETRINA_SEO_DEFAULT = Path(os.environ.get(
    "NIVULT_VETRINA_SEO_DIR", "/mnt/HC_Volume_106941692/vetrina-seo"))
_GENERAZIONE_FILE = ".generazione.json"
_IGNORE_STAGING = (".vetrina-seo.build-*", ".vetrina-seo.old-*",
                   ".build-*", ".old-*", _GENERAZIONE_FILE)


def carica_truth_table(percorso: Path | None = None) -> dict:
    file = (percorso or TRUTH_TABLE_PATH)
    if not file.exists():
        return {}
    return json.loads(file.read_text(encoding="utf-8"))


def _valore_truth(chiave: str, default):
    fatto = (carica_truth_table().get("facts") or {}).get(chiave) or {}
    valore = fatto.get("value")
    return default if valore is None else valore


TRIAL_CREDITS = int(_valore_truth("free_trial_credits", 500))
OG_IMAGE = f"{SITO}/spotlight/spotlight-1.png"
SOLUTIONS_LASTMOD = "2026-12-02"
STATIC_LASTMOD = {
    "/": "2026-12-16",
    "/privacy": "2026-12-16",
    "/terms": "2026-12-16",
    "/docs/": "2026-12-02",
    "/solutions/": SOLUTIONS_LASTMOD,
    "/solutions/technographics/": SOLUTIONS_LASTMOD,
    "/solutions/b2b-lead-generation/": SOLUTIONS_LASTMOD,
    "/solutions/recruiting-intelligence/": SOLUTIONS_LASTMOD,
    "/solutions/job-market-data-api/": SOLUTIONS_LASTMOD,
}
STATIC_SITEMAP_PATHS = (
    ("index.html", "/"),
    ("privacy.html", "/privacy"),
    ("terms.html", "/terms"),
    ("docs/index.html", "/docs/"),
    ("solutions/index.html", "/solutions/"),
    ("solutions/technographics/index.html", "/solutions/technographics/"),
    ("solutions/b2b-lead-generation/index.html", "/solutions/b2b-lead-generation/"),
    ("solutions/recruiting-intelligence/index.html", "/solutions/recruiting-intelligence/"),
    ("solutions/job-market-data-api/index.html", "/solutions/job-market-data-api/"),
)

# Actor dedicati su Apify: solo questi due hanno una pagina loro, gli altri
# puntano all'indice globale.
ACTOR_DEDICATI = {
    "workday": "https://apify.com/nivult/workday-jobs-dataset",
    "greenhouse": "https://apify.com/nivult/greenhouse-jobs-dataset",
}
ACTOR_GLOBALE = "https://apify.com/nivult/global-job-postings"

# %b dipende dal locale del server: i mesi li scriviamo noi, così la pagina
# è identica ovunque giri.
MESI = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

STATI_API = {"public-json", "public-feed", "official-partner",
             "none-public", "unknown"}

_DESCR_CAMPI = (
    "raw->>'description'", "raw->>'content'", "raw->>'descriptionHtml'",
    "raw->>'descriptionPlain'", "raw->>'externalDescription'",
    "raw->>'jobDescription'", "raw->>'job_description'",
    "raw->>'Job_Description'", "raw->>'body'", "raw->>'content_html'",
    "raw->>'description_html'", "raw->>'descriptionBody'", "raw->>'text'",
    "raw->'_jobposting'->>'description'", "raw->>'ShortDescriptionStr'",
)
_DESCR = ("CASE " + " ".join(
    f"WHEN length({campo}) >= 80 THEN {campo}" for campo in _DESCR_CAMPI
) + " ELSE '' END")
_DOVE_ATTIVE = (
    "j.expired_at IS NULL "
    "AND (j.posted_at IS NULL OR j.posted_at <= now()) "
    "AND NOT EXISTS (SELECT 1 FROM ats_jobs d"
    "  WHERE d.duplicate_key = j.duplicate_key"
    "    AND j.duplicate_key IS NOT NULL"
    "    AND d.expired_at IS NULL"
    "    AND (COALESCE(d.created_at, d.posted_at, d.fetched_at), d.id)"
    "        < (COALESCE(j.created_at, j.posted_at, j.fetched_at), j.id))"
)


def _data(dt: datetime | None) -> str:
    """«11 Oct 2026», oppure una dicitura onesta se il fetch manca."""
    if dt is None:
        return "no fetch recorded yet"
    return f"{dt.day} {MESI[dt.month - 1]} {dt.year}"


def _n(n: int) -> str:
    return f"{n:,}"


def _arrotonda(n: int, passo: int = 500) -> str:
    if n >= 1_000_000:
        valore = (n // 100_000) * 100_000
        cifre = f"{valore / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{cifre}M+"
    if n >= 100_000:
        return f"{((n // 5_000) * 5_000) // 1_000}K+"
    if n >= 10_000:
        return f"{n // 1_000}K+"
    if 0 < n < passo:
        return f"{_n(n)}+"
    return f"{_n((n // passo) * passo)}+"


def _testo_pulito(valore: object) -> str:
    testo = html.unescape(str(valore or ""))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", testo)).strip()


def _chiave_nome(valore: str) -> str:
    return re.sub(r"[^a-z0-9]", "", valore.casefold())


_NOMI_AZIENDE = {
    "cvshealth": "CVS Health",
    "trinityhealth": "Trinity Health",
    "globalhr": "Global HR",
    "nvidia": "NVIDIA",
    "citi": "Citi",
    "thermofisher": "Thermo Fisher",
    "petco": "Petco",
    "babilou": "Babilou",
}

_PAESI_FINALI = {
    "argentina", "australia", "austria", "belgium", "brazil", "bulgaria",
    "canada", "chile", "china", "colombia", "costa rica", "croatia",
    "czech republic", "czechia", "denmark", "estonia", "finland", "france",
    "germany", "greece", "hong kong", "hungary", "iceland", "india",
    "indonesia", "ireland", "israel", "italy", "japan", "latvia",
    "lithuania", "luxembourg", "malaysia", "mexico", "morocco",
    "netherlands", "the netherlands", "new zealand", "norway", "peru",
    "philippines", "poland", "portugal", "romania", "saudi arabia",
    "singapore", "slovakia", "slovenia", "south africa", "south korea",
    "spain", "sweden", "switzerland", "taiwan", "thailand", "turkey",
    "ukraine", "united arab emirates", "united kingdom", "uk",
    "united states", "united states of america", "usa", "vietnam",
}


_PORTALI_PUBBLICI = frozenset({
    "francetravail", "arbetsformedlingen",
})
_SUFFISSO_PAGINA_AZIENDA = re.compile(
    r"\s+(?:careers?|jobs?|employment)(?:\s+(?:page|site|portal|board))+\s*$",
    re.IGNORECASE,
)


def _senza_paese_finale(nome: str) -> str:
    match = re.search(r"\s*\(([^()]+)\)\s*$", nome)
    if match and match.group(1).casefold() in _PAESI_FINALI:
        return nome[:match.start()].strip()
    return nome


def _accorcia_titolo_ats(titolo: str) -> str:
    """Title entro 60 caratteri: prima toglie il paese fra parentesi, poi accorcia il badge."""
    if len(titolo) <= 60:
        return titolo
    match = re.fullmatch(
        r"(.+?) Jobs API & Dataset(?: \(([^()]+) Live Postings\))? \| Nivult", titolo)
    if not match:
        return titolo
    nome, vol = match.group(1), match.group(2)
    breve = _senza_paese_finale(nome)
    candidati = []
    if vol:
        candidati.append(f"{breve} Jobs API & Dataset ({vol} Live) | Nivult")
    candidati.append(f"{breve} Jobs API & Dataset | Nivult")
    for candidato in candidati:
        if len(candidato) <= 60:
            return candidato
    return f"{breve[:29].rstrip()} Jobs API | Nivult"


def _titolo_ats(nome: str, attive: int) -> str:
    return _accorcia_titolo_ats(
        f"{nome} Jobs API & Dataset ({_arrotonda(attive)} Live Postings) | Nivult")


def _etichetta_datori(slug: str, numero: int) -> str:
    if slug in _PORTALI_PUBBLICI and numero == 1:
        return "1 public portal"
    return f"{_n(numero)} {'company' if numero == 1 else 'companies'}"


def _nome_azienda(nome: str | None, slug: str) -> str | None:
    nome = _testo_pulito(nome)
    if not nome:
        return None
    verificato = (_NOMI_AZIENDE.get(nome.casefold())
                  or _NOMI_AZIENDE.get(_chiave_nome(nome))
                  or _NOMI_AZIENDE.get(slug.casefold()))
    if verificato:
        return _senza_paese_finale(verificato)
    ripulito = _SUFFISSO_PAGINA_AZIENDA.sub("", nome).strip(" -–—|:,")
    suffisso_rimosso = ripulito != nome
    nome = ripulito
    if re.match(r"(?:Careers|Field|Jobs|Internal)\s", nome, re.IGNORECASE):
        return None
    if re.fullmatch(r"Q\d+", nome, re.IGNORECASE):
        return None
    if not suffisso_rimosso and _chiave_nome(nome) == _chiave_nome(slug):
        return None
    return _senza_paese_finale(nome) or None


def _url_valido(url: object) -> bool:
    testo = str(url or "")
    if re.search(r"\s", testo):
        return False
    try:
        parti = urlsplit(testo)
        return parti.scheme == "https" and bool(parti.netloc)
    except ValueError:
        return False


_LOCALITA_PLACEHOLDER = re.compile(
    r"(?:\d+\s+locations?|multiple locations|various locations|several locations)",
    re.IGNORECASE,
)


# ── misure dal database ATS ────────────────────────────────────────────────

@dataclass(slots=True)
class Misure:
    """Tutto ciò che una pagina ATS mostra, misurato in un colpo solo."""
    attive: int = 0
    aziende: int = 0
    ultimo_fetch: datetime | None = None
    ultimo: datetime | None = None
    top_aziende: list[tuple[str, int]] = field(default_factory=list)
    esempi: list[dict] = field(default_factory=list)
    paesi: list[tuple[str, int]] = field(default_factory=list)
    quota_salario: float = 0.0
    fill_rate: dict[str, float] = field(default_factory=dict)


_CHIAVI_ESEMPIO = [
    "id", "external_id", "company_slug", "title", "company",
    "source_company", "country", "city", "location", "url", "posted_at",
    "created_at", "fetched_at", "remote", "seniority", "skills",
    "salary_min", "salary_max", "salary_currency",
]
_SOURCE_COMPANY_SQL = """COALESCE(
    j.raw->'company'->>'name', j.raw->'employer'->>'name',
    j.raw->'entreprise'->>'nom', j.raw->>'firma',
    j.raw->'hiringOrganization'->>'name', j.raw->>'company_name',
    j.raw->>'organization'
)"""


def _campioni(cur: psycopg.Cursor, platform_id: str) -> list[dict]:
    scelti: list[dict] = []
    aziende: set[str] = set()
    for campo in ("city", "location"):
        cur.execute(f"""
            SELECT * FROM (
              SELECT DISTINCT ON (COALESCE(c.company_name,
                                           {_SOURCE_COMPANY_SQL}, j.slug))
                     j.id, j.external_id, j.slug AS company_slug,
                     j.title, c.company_name AS company,
                     CASE WHEN c.company_name IS NULL
                          THEN ({_SOURCE_COMPANY_SQL}) ELSE NULL END AS source_company,
                     j.country, j.city, j.location, j.url, j.posted_at,
                     j.created_at, j.fetched_at, j.remote, j.seniority,
                     j.skills, j.salary_min, j.salary_max, j.salary_currency
                FROM ats_jobs j
                LEFT JOIN ats_companies c
                       ON c.platform_id = j.platform_id AND c.slug = j.slug
               WHERE j.platform_id = %s AND {_DOVE_ATTIVE}
                 AND j.posted_at IS NOT NULL
                 AND NULLIF(btrim(j.{campo}), '') IS NOT NULL
                 AND EXISTS (SELECT 1 FROM iso_paesi p
                              WHERE p.code = j.country)
               ORDER BY COALESCE(c.company_name, {_SOURCE_COMPANY_SQL}, j.slug),
                        j.posted_at DESC, j.id
            ) t ORDER BY posted_at DESC, id DESC""", (platform_id,))
        for valori in cur.fetchall():
            e = dict(zip(_CHIAVI_ESEMPIO, valori))
            e["title"] = _testo_pulito(e["title"])
            e["company"] = (_nome_azienda(e["company"], e["company_slug"])
                            or _nome_azienda(e["source_company"],
                                             e["company_slug"]))
            e["city"] = _testo_pulito(e["city"])
            e["location"] = _testo_pulito(e["location"])
            for chiave in ("city", "location"):
                if _LOCALITA_PLACEHOLDER.fullmatch(e[chiave]):
                    e[chiave] = ""
            if not all((e["title"], e["company"], e[campo], e["country"])):
                continue
            if not _url_valido(e["url"]):
                continue
            azienda = e["company"].casefold()
            if azienda in aziende:
                continue
            scelti.append(e)
            aziende.add(azienda)
            if len(scelti) == 3:
                return scelti
    return scelti


_FILL_CAMPI = ("description", "location", "country", "salary_observed",
               "date_posted")


def fill_rate_export() -> dict[str, dict[str, float]]:
    """Fill rate per ATS dal daily export deduplicato, in una sola passata."""
    import duckdb

    from nivult.api_clienti.dati import PERCORSO

    with duckdb.connect(PERCORSO, read_only=True) as conn:
        conn.execute("SET memory_limit = '2GB'")
        conn.execute("SET preserve_insertion_order = false")
        conn.execute("SET threads = 1")
        tmp = Path(PERCORSO).resolve().parent / "duckdb-tmp"
        if tmp.is_dir():
            conn.execute("SET temp_directory = '" + str(tmp).replace("'", "''") + "'")
        righe = conn.execute("""
            SELECT ats, count(*),
                   count(*) FILTER (WHERE length(raw->>'description') >= 80),
                   count(*) FILTER (WHERE NULLIF(trim(raw->>'location'), '') IS NOT NULL),
                   count(*) FILTER (WHERE NULLIF(trim(raw->>'country'), '') IS NOT NULL),
                   count(*) FILTER (WHERE raw->>'salary_min' IS NOT NULL),
                   count(*) FILTER (WHERE raw->>'posted_at' IS NOT NULL)
              FROM offerte GROUP BY ats
        """).fetchall()
    return {
        slug: {campo: 100.0 * n / totale if totale else 0.0
               for campo, n in zip(_FILL_CAMPI, valori)}
        for slug, totale, *valori in righe
    }


def misura(conn: psycopg.Connection, platform_id: str,
           fill_rate: dict[str, float] | None = None) -> Misure:
    m = Misure()
    with conn.cursor() as cur:
        cur.execute(f"""
            SELECT count(*), count(DISTINCT j.slug), max(j.fetched_at),
                   max(COALESCE(j.content_updated_at, j.fetched_at))
              FROM ats_jobs j
             WHERE j.platform_id = %s AND {_DOVE_ATTIVE}""", (platform_id,))
        m.attive, m.aziende, m.ultimo_fetch, m.ultimo = cur.fetchone()

        if fill_rate is None:
            cur.execute(f"""
                SELECT count(*),
                       count(*) FILTER (WHERE length({_DESCR}) >= 80),
                       count(*) FILTER (WHERE NULLIF(btrim(j.location), '') IS NOT NULL),
                       count(*) FILTER (WHERE NULLIF(btrim(j.country), '') IS NOT NULL),
                       count(*) FILTER (WHERE j.salary_min IS NOT NULL),
                       count(*) FILTER (WHERE j.posted_at IS NOT NULL)
                  FROM ats_jobs j
                 WHERE j.platform_id = %s AND j.expired_at IS NULL
                   AND (j.posted_at IS NULL OR j.posted_at <= now())""",
                        (platform_id,))
            valori = cur.fetchone()
            m.fill_rate = {
                campo: (100.0 * n / valori[0] if valori[0] else 0.0)
                for campo, n in zip(_FILL_CAMPI, valori[1:])
            }
        else:
            m.fill_rate = fill_rate
        m.quota_salario = m.fill_rate["salary_observed"]

        cur.execute(f"""
            SELECT c.company_name,
                   CASE WHEN c.company_name IS NULL
                        THEN ({_SOURCE_COMPANY_SQL}) ELSE NULL END,
                   j.slug, count(*)
              FROM ats_jobs j
              LEFT JOIN ats_companies c
                     ON c.platform_id = j.platform_id AND c.slug = j.slug
             WHERE j.platform_id = %s AND {_DOVE_ATTIVE}
             GROUP BY 1, 2, 3 ORDER BY 4 DESC, 3 LIMIT 100""", (platform_id,))
        aggregate: dict[str, tuple[str, int]] = {}
        for nome, fonte, slug, n in cur.fetchall():
            pulito = (_nome_azienda(nome, slug)
                      or _nome_azienda(fonte, slug))
            if not pulito:
                continue
            chiave = pulito.casefold()
            if chiave in aggregate:
                aggregate[chiave] = (aggregate[chiave][0],
                                     aggregate[chiave][1] + n)
            else:
                aggregate[chiave] = (pulito, n)
        m.top_aziende = sorted(aggregate.values(),
                               key=lambda r: (-r[1], r[0].casefold()))[:15]

        m.esempi = _campioni(cur, platform_id)

        cur.execute(f"""
            SELECT j.country, count(*)
              FROM ats_jobs j
             WHERE j.platform_id = %s AND {_DOVE_ATTIVE}
               AND EXISTS (SELECT 1 FROM iso_paesi p WHERE p.code = j.country)
             GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 6""", (platform_id,))
        m.paesi = [(p, n) for p, n in cur.fetchall()]
    return m


def piattaforme(conn: psycopg.Connection) -> list[dict]:
    """Le piattaforme attive col nome, senza le fonti escluse il 16/12/2026."""
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM ats_platforms WHERE is_active "
                    "AND NOT (id = ANY(%s)) ORDER BY id",
                    (sorted(PIATTAFORME_ESCLUSE_PUBBLICO),))
        return [{"slug": s, "name": n} for s, n in cur.fetchall()]


def _fonti_plus(n: int) -> str:
    """Conteggio fonti pubblico: arrotondato per difetto alla decina con «+»."""
    n = int(n or 0)
    return f"{(n // 10) * 10}+" if n >= 10 else f"{n}+"


def _manifest_export_path() -> Path:
    radice = Path(os.environ.get("NIVULT_EXPORT_DIR", "/opt/nivult/exports"))
    return radice / "manifest-ultimo.json"


def leggi_manifest_export(percorso: Path | None = None) -> dict:
    file = percorso or _manifest_export_path()
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def sincronizza_truth_da_manifest(manifest: dict,
                                  percorso: Path | None = None,
                                  scrivi: bool = False) -> dict | None:
    """Fonde truth_table.json col manifest dell'export (stessa fonte di /v1/demo/stats).

    Pura in memoria di default: il cron non sporca dati/seo/truth_table.json.
    Cosi' homepage, /ats/, llms.txt e meta/JSON-LD raccontano tutti lo stesso
    export deduplicato: al primo export senza le tre fonti escluse i numeri
    scendono da soli al valore reale arrotondato per difetto.
    """
    v = (manifest or {}).get("vetrina") or {}
    if not v.get("offerte") or not v.get("piattaforme"):
        return None
    file = percorso or TRUTH_TABLE_PATH
    truth = carica_truth_table(file)
    if not truth:
        return None
    truth = json.loads(json.dumps(truth))
    facts = truth.setdefault("facts", {})
    data_export = manifest.get("date") or truth.get("last_updated")
    fonti = int(v["piattaforme"])
    offerte = int(v["offerte"])
    aziende = v.get("aziende") or manifest.get("companies_rows")
    paesi = v.get("paesi")

    facts["ats_sources_live"] = {
        "value": fonti,
        "display": _fonti_plus(fonti),
        "meaning": ("Distinct source platforms carrying live deduplicated rows in the "
                    "daily JSONL export, excluding compliance-excluded sources; public "
                    "copy shows the count floored to the nearest ten with '+'."),
        "source": ("/opt/nivult/exports/manifest-ultimo.json:vetrina.piattaforme "
                   "(written by src/nivult/ats/esporta.py) and GET /v1/demo/stats"),
        "as_of": data_export,
    }
    for chiave, valore, passo in (
            ("active_job_postings", offerte, 500),
            ("companies_count", aziende, 1_000),
            ("countries_count", paesi, 10)):
        if valore:
            n = int(valore)
            if 0 < n < passo:
                arrotondato = f"{n:,}+"
            elif chiave == "companies_count":
                arrotondato = f"{(n // 1_000) * 1_000:,}+"
            else:
                arrotondato = _arrotonda(n, passo)
            facts[chiave] = {
                "value": int(valore),
                "rounded": arrotondato,
                "source": (f"/opt/nivult/exports/manifest-ultimo.json (rows={offerte}) "
                           "and GET /v1/demo/stats"),
                "as_of": data_export,
            }
    for chiave, valore in (
            ("new_postings_24h", v.get("nuove_24h")),
            ("closed_postings_24h", v.get("chiuse_24h")),
            ("closed_postings_total", v.get("chiuse_storico"))):
        if valore is not None:
            facts[chiave] = {
                "value": int(valore),
                "source": "/opt/nivult/exports/manifest-ultimo.json:vetrina",
                "as_of": data_export,
            }
    truth["last_updated"] = max(truth.get("last_updated", data_export), data_export)
    if scrivi and (not file.exists()
                   or json.loads(file.read_text(encoding="utf-8")) != truth):
        file.write_text(json.dumps(truth, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    return truth


def _sostituisci_stats_html(testo: str, truth: dict) -> str:
    facts = truth.get("facts") or {}
    valori = {
        "jobs": (facts.get("active_job_postings") or {}).get("rounded"),
        "companies": (facts.get("companies_count") or {}).get("rounded"),
        "countries": (facts.get("countries_count") or {}).get("rounded"),
        "platforms": (facts.get("ats_sources_live") or {}).get("display"),
    }
    for chiave, valore in valori.items():
        if not valore or valore == "0+":
            continue
        testo = re.sub(
            rf'(<b\b[^>]*\bdata-stat="{chiave}"[^>]*>)[^<]*(</b>)',
            lambda m, v=valore: m.group(1) + v + m.group(2), testo)
        testo = re.sub(
            rf'(<span\b[^>]*\bdata-stat="{chiave}"[^>]*>)[^<]*(</span>)',
            lambda m, v=valore: m.group(1) + v + m.group(2), testo)
    fonti = valori.get("platforms")
    if fonti and fonti != "0+":
        testo = re.sub(r"\b\d+\+ ATS platforms\b", f"{fonti} ATS platforms", testo)
    return testo


def blocco_llms_stats(truth: dict) -> str:
    facts = truth.get("facts") or {}
    job = facts.get("active_job_postings") or {}
    az = facts.get("companies_count") or {}
    pa = facts.get("countries_count") or {}
    pi = facts.get("ats_sources_live") or {}
    data = job.get("as_of", "2026-12-16")
    return (
        f"> Nivult is a B2B-only job postings and company intelligence platform with no "
        f"candidate profiles. As of the {data} daily export, the index holds "
        f"{job.get('rounded')} active job postings ({_n(job.get('value', 0))}) and "
        f"{az.get('rounded')} company records ({_n(az.get('value', 0))}) across "
        f"{pa.get('rounded')} countries and territories ({_n(pa.get('value', 0))}), drawn "
        f"from {pi.get('display')} active ATS, public employment and third-party job "
        f"portal sources ({_n(pi.get('value', 0))} sources carried live rows in that "
        f"export; each posting carries source_type: direct, aggregator, staffing or "
        f"public_board). The index is refreshed daily; closed reflects a source check "
        f"after complete snapshots and a grace period, and postings active for over a "
        f"year without confirmation are retired. API and exports are metered in credits "
        f"(1 credit per job posting, 3 per company record, 0 on empty queries), with "
        f"{facts.get('free_trial_credits', {}).get('value', 500)} one-time free trial "
        f"credits and no credit card required."
    )


def aggiorna_homepage_e_llms(vetrina: Path, truth: dict,
                             dry_run: bool = False) -> None:
    home = vetrina / "index.html"
    if home.is_file():
        vecchio = home.read_text(encoding="utf-8")
        nuovo = _sostituisci_stats_html(vecchio, truth)
        if nuovo != vecchio:
            _scrivi(home, nuovo, dry_run)
    llms = vetrina / "llms.txt"
    if llms.is_file():
        vecchio = llms.read_text(encoding="utf-8")
        nuovo = re.sub(r"^> .*$", lambda _: blocco_llms_stats(truth),
                       vecchio, count=1, flags=re.MULTILINE)
        fonti = _fonti_plus((truth.get("facts", {}).get("ats_sources_live") or {})
                            .get("value", 0))
        nuovo = re.sub(r"\b\d+\+ employer and public sources\b",
                       f"{fonti} employer, public and third-party sources", nuovo)
        if nuovo != vecchio:
            _scrivi(llms, nuovo, dry_run)


# ── dati editoriali ────────────────────────────────────────────────────────

def carica_editoriali(cartella: Path, nome: str) -> dict[str, dict]:
    percorso = cartella / nome
    dati = json.loads(percorso.read_text(encoding="utf-8"))
    voci = {v["slug"]: v for v in dati["voci"]}
    for slug, v in voci.items():
        stato = v.get("api_status")
        if nome == "ats.json" and stato not in STATI_API:
            raise ValueError(f"{nome}: {slug} ha api_status «{stato}» "
                             f"fuori vocabolario {sorted(STATI_API)}")
    return voci


# ── scheletro condiviso con la vetrina ─────────────────────────────────────
# Nav e footer di vetrina/index.html, ma con TUTTI i path assoluti: queste
# pagine stanno in sottodirectory e i relativi si romperebbero.

_NAV = """
<nav aria-label="Primary navigation" class="fixed top-0 inset-x-0 z-50 border-b border-slate-900/5 bg-paper/70 backdrop-blur-xl">
  <div class="max-w-7xl mx-auto px-4 sm:px-6 h-16 flex items-center gap-3 lg:gap-8">
    <a href="/"><img src="/brand/nivult.svg" alt="Nivult" width="1684" height="512" class="h-6 w-auto"></a>
    <div class="hidden lg:flex items-center gap-6">
      <a href="/#data" class="text-sm font-semibold text-slate-500 hover:text-slate-900 transition">Data</a>
      <a href="/#changes" class="text-sm font-semibold text-slate-500 hover:text-slate-900 transition">Changes</a>
      <a href="/#coverage" class="text-sm font-semibold text-slate-500 hover:text-slate-900 transition">Coverage</a>
      <a href="/#api" class="text-sm font-semibold text-slate-500 hover:text-slate-900 transition">API</a>
      <a href="/#pricing" class="text-sm font-semibold text-slate-500 hover:text-slate-900 transition">Pricing</a>
      <a href="/ats/" class="text-sm font-semibold __ATS_CLASS__ transition">ATS coverage</a>
      <a href="/solutions/" class="text-sm font-semibold __SOLUTIONS_CLASS__ transition">Solutions</a>
    </div>
    <div class="flex-1"></div>
    <a href="/#query-widget" class="lg:hidden rounded-lg bg-brand-500 px-3 py-2 text-[12px] font-bold text-white">Try live</a>
    <details class="lg:hidden relative">
      <summary class="cursor-pointer list-none rounded-lg border border-slate-900/10 bg-white px-3 py-2 text-[12px] font-bold text-slate-600">Menu</summary>
      <div class="absolute right-0 top-11 w-52 rounded-xl border border-slate-900/10 bg-white p-3 shadow-xl">
        <a href="/#data" class="block rounded-lg px-3 py-2 text-sm font-semibold text-slate-600 hover:bg-brand-50">Data & coverage</a>
        <a href="/#api" class="block rounded-lg px-3 py-2 text-sm font-semibold text-slate-600 hover:bg-brand-50">API</a>
        <a href="/#pricing" class="block rounded-lg px-3 py-2 text-sm font-semibold text-slate-600 hover:bg-brand-50">Pricing</a>
        <a href="/docs/" class="block rounded-lg px-3 py-2 text-sm font-semibold text-slate-600 hover:bg-brand-50">API docs</a>
        <a href="/ats/" class="block rounded-lg px-3 py-2 text-sm font-semibold text-slate-600 hover:bg-brand-50">ATS coverage</a>
        <a href="/solutions/" class="block rounded-lg px-3 py-2 text-sm font-semibold text-slate-600 hover:bg-brand-50">Solutions</a>
        <a href="/account" class="block rounded-lg px-3 py-2 text-sm font-semibold text-brand-600 hover:bg-brand-50">Sign in / trial key</a>
      </div>
    </details>
    <a href="/#query-widget" class="hidden lg:inline-block rounded-xl border border-brand-500/30 bg-brand-50 px-4 py-2 text-sm font-bold text-brand-600 hover:bg-brand-100 transition">Try live query</a>
    <a href="/account" class="hidden lg:inline-block text-sm font-semibold text-slate-500 hover:text-slate-900 transition">Sign in</a>
    <a href="/account" class="hidden lg:inline-block rounded-xl bg-brand-500 hover:bg-brand-600 transition px-4 py-2 text-sm font-bold text-white shadow-lg shadow-brand-500/25">Get a trial key</a>
  </div>
</nav>
"""


def _nav(canonical: str) -> str:
    solutions = canonical.startswith(f"{SITO}/solutions/")
    ats = canonical.startswith(f"{SITO}/ats/")
    attivo = "text-brand-600 hover:text-brand-700"
    inattivo = "text-slate-500 hover:text-slate-900"
    return (_NAV.replace("__ATS_CLASS__", attivo if ats else inattivo)
            .replace("__SOLUTIONS_CLASS__", attivo if solutions else inattivo))

_FOOTER = """
</main>
<footer class="relative overflow-hidden bg-slate-950 text-slate-400">
  <div class="absolute inset-x-0 top-0 h-px bg-gradient-to-r from-brand-500 via-violet-500 to-mint-500"></div>
  <div class="pointer-events-none absolute -top-32 -right-24 h-[380px] w-[380px] rounded-full bg-brand-500/10 blur-[100px]"></div>
  <div class="pointer-events-none absolute -bottom-40 -left-24 h-[380px] w-[380px] rounded-full bg-mint-500/10 blur-[100px]"></div>
  <div class="relative max-w-7xl mx-auto px-6 py-12 lg:py-14">
    <div class="grid gap-10 lg:grid-cols-[1.5fr_1fr_1fr_1fr_1fr]">
      <div class="lg:pr-8">
        <img src="/brand/nivult.svg" alt="Nivult" class="h-6 w-auto" style="filter:brightness(0) invert(1)">
        <p class="mt-5 max-w-xs text-sm leading-relaxed text-slate-400">Auditable job postings and company data with daily updates, published field coverage, and source provenance.</p>
        <p class="mt-4 text-xs text-slate-400">B2B data only · No candidate profiles · GDPR-aligned</p>
      </div>
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-8 lg:contents">
        <div>
          <p class="text-[11px] font-bold uppercase tracking-[0.16em] text-slate-300">Product</p>
          <ul class="mt-5 space-y-3 text-sm text-slate-400">
            <li><a href="/#data" class="hover:text-white transition">Datasets</a></li>
            <li><a href="/#changes" class="hover:text-white transition">Delta feed</a></li>
            <li><a href="/#coverage" class="hover:text-white transition">Field coverage</a></li>
            <li><a href="/#pricing" class="hover:text-white transition">Pricing</a></li>
          </ul>
        </div>
        <div>
          <p class="text-[11px] font-bold uppercase tracking-[0.16em] text-slate-300">Solutions</p>
          <ul class="mt-5 space-y-3 text-sm text-slate-400">
            <li><a href="/solutions/" class="hover:text-white transition">B2B solutions</a></li>
            <li><a href="/ats/" class="hover:text-white transition">ATS coverage</a></li>
            <li><a href="/job-board/" class="hover:text-white transition">Job board software</a></li>
            <li><a href="/#use-cases" class="hover:text-white transition">Use cases</a></li>
          </ul>
        </div>
        <div>
          <p class="text-[11px] font-bold uppercase tracking-[0.16em] text-slate-300">Developers</p>
          <ul class="mt-5 space-y-3 text-sm text-slate-400">
            <li><a href="/docs/" class="hover:text-white transition">API documentation</a></li>
            <li><a href="https://api.nivult.com/v1/demo/sample-export?type=jobs" class="hover:text-white transition">Free sample (JSONL)</a></li>
            <li><a href="https://apify.com/nivult/global-job-postings" target="_blank" rel="noopener noreferrer" class="hover:text-white transition">Apify</a></li>
            <li><a href="https://rapidapi.com/nivult-nivult-default/api/nivult-job-postings-company-data" target="_blank" rel="noopener noreferrer" class="hover:text-white transition">RapidAPI</a></li>
          </ul>
        </div>
        <div>
          <p class="text-[11px] font-bold uppercase tracking-[0.16em] text-slate-300">Company</p>
          <ul class="mt-5 space-y-3 text-sm text-slate-400">
            <li><a href="/account" class="hover:text-white transition">Your account</a></li>
            <li><a href="/booking" class="hover:text-white transition">Book a call</a></li>
            <li><a href="/#faq" class="hover:text-white transition">FAQ</a></li>
            <li><a href="mailto:hello@nivult.com" class="hover:text-white transition">hello@nivult.com</a></li>
          </ul>
        </div>
      </div>
    </div>
    <div class="border-t border-white/10 mt-12 pt-6 flex flex-wrap items-center justify-between gap-4">
      <div class="flex flex-wrap items-center gap-x-4 gap-y-2 text-[13px] text-slate-400">
        <span>© 2026 Nivult</span>
        <a href="/terms" class="hover:text-white transition">Terms of service</a>
        <a href="/privacy" class="hover:text-white transition">Privacy policy</a>
        <a href="mailto:hello@nivult.com?subject=Data%20processing%20agreement" class="hover:text-white transition">DPA on request</a>
      </div>
      <span class="inline-flex items-center gap-2 rounded-full border border-white/10 bg-white/5 px-3.5 py-1.5 text-[13px] font-semibold text-slate-300"><span class="live-dot h-2 w-2 rounded-full bg-mint-400"></span>Live index · updated daily</span>
    </div>
  </div>
</footer>
"""


def _meta_social(title: str, description: str, canonical: str) -> str:
    titolo = html.escape(title)
    descrizione = html.escape(description)
    return f"""<meta property="og:title" content="{titolo}">
<meta property="og:description" content="{descrizione}">
<meta property="og:type" content="website">
<meta property="og:url" content="{canonical}">
<meta property="og:site_name" content="Nivult">
<meta property="og:image" content="{OG_IMAGE}">
<meta property="og:image:width" content="1600">
<meta property="og:image:height" content="800">
<meta property="og:image:alt" content="Nivult: hiring and company data direct from employers">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{titolo}">
<meta name="twitter:description" content="{descrizione}">
<meta name="twitter:image" content="{OG_IMAGE}">
<meta name="twitter:image:alt" content="Nivult: hiring and company data direct from employers">"""


def _testa(title: str, description: str, canonical: str,
           json_ld: list[dict]) -> str:
    blocchi = "\n".join(
        f'<script type="application/ld+json">\n'
        f'{json.dumps(b if "@context" in b else {"@context": "https://schema.org", **b}, ensure_ascii=False, indent=1)}\n</script>'
        for b in json_ld)
    social = _meta_social(title, description, canonical)
    nav = _nav(canonical)
    return f"""<!doctype html>
<html lang="en" class="scroll-smooth">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<meta name="description" content="{html.escape(description)}">
<meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">
<link rel="canonical" href="{canonical}">
<link rel="icon" href="/brand/nivult-n.svg" type="image/svg+xml">
{social}
<script src="/vendor/tailwind.js"></script>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800;900&family=JetBrains+Mono:wght@400;600&display=swap" rel="stylesheet">
<script>
tailwind.config = {{
  theme: {{ extend: {{
    fontFamily: {{ sans: ['Inter','system-ui','sans-serif'], mono: ['JetBrains Mono','monospace'] }},
    colors: {{
      brand: {{50:'#eef4ff',100:'#dfeaff',400:'#5e8bff',500:'#3b6ef6',600:'#2f5de0',700:'#2549b8'}},
      mint: {{400:'#2fe0b6',500:'#0fbf9a',600:'#0aa588'}},
      paper: '#f5f4ef'
    }}
  }}}}
}}
</script>
<style>
@keyframes pulse-dot {{ 0%,100% {{ box-shadow: 0 0 0 0 rgba(15,191,154,.5);}} 50% {{ box-shadow: 0 0 0 8px rgba(15,191,154,0);}} }}
.live-dot {{ animation: pulse-dot 2.2s infinite; }}
.codebox {{ min-width: 0; }}
.codebox::-webkit-scrollbar {{ height: 8px; width: 8px; }}
.codebox::-webkit-scrollbar-track {{ background: transparent; }}
.codebox::-webkit-scrollbar-thumb {{ background: #33415c; border-radius: 99px; }}
.k{{color:#8ab8ff}}.s{{color:#7ee8c3}}.n{{color:#ffc078}}
summary::-webkit-details-marker {{ display:none; }}
@media (prefers-reduced-motion: reduce) {{ .live-dot {{ animation: none !important; }} }}
</style>
{blocchi}
</head>
<body class="bg-paper text-slate-900 font-sans antialiased">
<a href="#main-content" class="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-[100] focus:rounded-lg focus:bg-white focus:px-4 focus:py-3 focus:font-bold focus:text-brand-600 focus:shadow-lg">Skip to main content</a>
{nav}
<main id="main-content">"""


def _codebox(etichetta: str, contenuto: str) -> str:
    """Il blocco scuro della vetrina, col codice in chiaro."""
    return f"""<div class="relative rounded-xl bg-slate-950 border border-slate-900/10 overflow-hidden shadow-lg shadow-slate-900/10 min-w-0">
  <div class="flex items-center gap-2 px-4 py-2.5 border-b border-white/10">
    <div class="flex gap-1.5"><i class="h-2.5 w-2.5 rounded-full bg-[#ff6159] block"></i><i class="h-2.5 w-2.5 rounded-full bg-[#ffbd2e] block"></i><i class="h-2.5 w-2.5 rounded-full bg-[#28c840] block"></i></div>
    <span class="ml-2 font-mono text-[11.5px] text-slate-500">{html.escape(etichetta)}</span>
  </div>
  <pre class="codebox p-5 overflow-auto text-[12.5px] leading-relaxed font-mono text-slate-200">{html.escape(contenuto)}</pre>
</div>"""


def _pre_json(obj: dict, etichetta: str) -> str:
    """Codebox con il JSON colorato come sulla homepage (chiavi/valori)."""
    testo = html.escape(json.dumps(obj, ensure_ascii=False, indent=1))
    import re as _re
    testo = _re.sub(r'&quot;([^&]+?)&quot;:',
                    r'<span class="k">"\1"</span>:', testo)
    testo = _re.sub(r': &quot;(.*?)&quot;',
                    r': <span class="s">"\1"</span>', testo)
    testo = _re.sub(r': (-?\d[\d.]*)', r': <span class="n">\1</span>', testo)
    return f"""<div class="relative rounded-xl bg-slate-950 border border-slate-900/10 overflow-hidden shadow-lg shadow-slate-900/10 min-w-0">
  <div class="flex items-center gap-2 px-4 py-2.5 border-b border-white/10">
    <div class="flex gap-1.5"><i class="h-2.5 w-2.5 rounded-full bg-[#ff6159] block"></i><i class="h-2.5 w-2.5 rounded-full bg-[#ffbd2e] block"></i><i class="h-2.5 w-2.5 rounded-full bg-[#28c840] block"></i></div>
    <span class="ml-2 font-mono text-[11.5px] text-slate-500">{html.escape(etichetta)}</span>
  </div>
  <pre class="codebox p-5 overflow-auto text-[12.5px] leading-relaxed font-mono text-slate-200">{testo}</pre>
</div>"""


# ── JSON-LD ────────────────────────────────────────────────────────────────

def _ld_breadcrumb(voci: list[tuple[str, str]], identifier: str | None = None) -> dict:
    data = {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1,
             "name": nome, "item": url}
            for i, (nome, url) in enumerate(voci)
        ],
    }
    if identifier:
        data["@id"] = identifier
    return data


def _ld_entita_base() -> list[dict]:
    organization = f"{SITO}/#organization"
    return [
        {"@type": "Organization", "@id": organization, "name": "Nivult", "url": SITO,
         "logo": f"{SITO}/brand/nivult-n.svg"},
        {"@type": "WebSite", "@id": f"{SITO}/#website", "name": "Nivult",
         "url": f"{SITO}/", "publisher": {"@id": organization}},
    ]


def _ld_faq(faq: list[dict]) -> dict:
    return {
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": f["q"],
             "acceptedAnswer": {"@type": "Answer", "text": f["a"]}}
            for f in faq
        ],
    }


def _ld_dataset(nome: str, descrizione: str, canonical: str,
                ultimo: datetime | None, slug: str | None = None) -> dict:
    """Il Dataset schema.org. MAI JobPosting: sulle pagine lista è vietato."""
    dato = {
        "@type": "Dataset",
        "name": nome,
        "description": descrizione,
        "url": canonical,
        "creator": {"@type": "Organization", "name": "Nivult", "url": SITO},
        "measurementTechnique": (
            "Daily reading of employer career systems; a posting counts as "
            "active while it appears on the employer's own board, and is "
            "marked closed only when it leaves the source."),
    }
    if slug:
        if ultimo:
            dato["dateModified"] = ultimo.isoformat()
        dato["isPartOf"] = {
            "@type": "CollectionPage",
            "@id": f"{SITO}/ats/",
            "name": "Nivult ATS Jobs API & Coverage",
            "url": f"{SITO}/ats/",
        }
        dato["distribution"] = [
            {"@type": "DataDownload", "encodingFormat": "application/json",
             "contentUrl": f"https://api.nivult.com/v1/jobs?ats={slug}&limit=25"},
        ]
        dato["variableMeasured"] = [
            "job title", "company", "location", "salary", "posted date",
            "closing date", "full description",
        ]
    return dato


# ── FAQ generate dai dati ──────────────────────────────────────────────────

def _faq_ats(nome: str, edit: dict, m: Misure, fonti: int, slug: str) -> list[dict]:
    stato = edit["api_status"]
    datori = _etichetta_datori(slug, m.aziende)
    if stato == "public-json":
        r_api = (f"Yes. {nome} serves public job board data as JSON with no "
                 f"API key. The exact endpoint and a working request are in "
                 f"the «The official route» section above. What no single "
                 f"endpoint gives you is the whole market: you still need to "
                 f"know every company board, fetch each one, and notice "
                 f"yourself when a posting disappears.")
    elif stato == "public-feed":
        r_api = (f"Yes, as a public feed: every {nome} career site exposes "
                 f"its open positions as a document you can fetch without a "
                 f"key. Details and a working request are in «The official "
                 f"route» above. The feed answers one company at a time; "
                 f"nothing on their side enumerates all {nome} companies.")
    elif stato == "official-partner":
        r_api = (f"Only through an official partner program. {nome} does not "
                 f"offer a self-serve public API for job board data.")
    elif stato == "none-public":
        r_api = (f"No. {nome} does not publish a public job board API: "
                 f"postings live behind JavaScript portals or internal "
                 f"endpoints that are neither documented nor supported. "
                 f"Reading them reliably at scale is a maintained "
                 f"integration, which is the part we already run daily.")
    else:
        r_api = (f"There is no documented public job board API for {nome} "
                 f"that we could verify. Our index reads the public career "
                 f"pages directly, the same pages candidates see.")

    faq = [
        {"q": f"Does {nome} have a public API?", "a": r_api},
        {"q": f"How many {nome} job postings are live right now?",
         "a": (f"As of the last refresh ({_data(m.ultimo_fetch)}), our index "
               f"holds {_n(m.attive)} active {nome} postings across "
               f"{datori}. A posting counts as active only "
               f"while it appears on the employer's own board; when it "
               f"leaves the source after complete snapshots we mark it closed; "
               f"postings active for over a year without confirmation are retired.")},
        {"q": f"How do I get all {nome} jobs in one feed?",
         "a": (f"Through the Nivult index: {nome} postings arrive already "
               f"unified with {_fonti_plus(fonti)} employer, public and third-party sources in one schema, "
               f"enriched with seniority, workplace, language, skills and a "
               f"salary signal. Get a free Nivult API key and sample from "
               f"your account, or book a call for the full daily export.")},
    ]
    faq.extend(edit.get("faq_extra") or [])
    return faq


# ── pagina ATS ─────────────────────────────────────────────────────────────

def _riga_feed(slug: str, e: dict) -> dict:
    """Un sottoinsieme del contratto API/export, senza campi inventati."""
    skills = _skills_pulite(e.get("skills"))
    if not ha_rest_tecnico(e["title"]):
        skills = [s for s in skills if s.casefold() != "rest"]
    riga: dict = {
        "title": e["title"],
        "company": e["company"],
        "company_slug": e["company_slug"],
        "ats": slug,
        "country": e["country"],
        "city": e["city"],
        "location": e["location"],
        "url": e["url"],
        "remote": e.get("remote"),
        "seniority": e.get("seniority"),
        "skills": skills[:6],
        "salary_min": (float(e["salary_min"])
                       if e.get("salary_min") is not None else None),
        "salary_max": (float(e["salary_max"])
                       if e.get("salary_max") is not None else None),
        "salary_currency": e.get("salary_currency"),
        "posted_at": e["posted_at"].isoformat(),
        "first_seen": (e["created_at"].isoformat()
                       if e.get("created_at") else None),
        "last_seen": (e["fetched_at"].isoformat()
                      if e.get("fetched_at") else None),
    }
    for campo in ("id", "external_id"):
        if e.get(campo) is not None:
            riga[campo] = str(e[campo])
    return {k: v for k, v in riga.items() if v not in (None, "", [])}


def pagina_ats(plat: dict, m: Misure, edit: dict,
               altri: list[dict], fonti: int) -> str:
    slug, nome = plat["slug"], plat["name"]
    public_slug = plat.get("public_slug", slug)
    canonical = f"{SITO}/ats/{public_slug}/"
    datori = _etichetta_datori(slug, m.aziende)
    title = _titolo_ats(nome, m.attive)
    description = (f"{_n(m.attive)} live {nome} job postings from "
                   f"{datori}. Access the Nivult API and "
                   f"daily dataset, refreshed across {_fonti_plus(fonti)} ATS sources.")

    faq = _faq_ats(nome, edit, m, fonti, slug)
    ld = [{
        "@context": "https://schema.org",
        "@graph": [
            _ld_breadcrumb([("Home", f"{SITO}/"),
                            ("ATS coverage", f"{SITO}/ats/"),
                            (nome, canonical)]),
            _ld_dataset(
                f"{nome} Job Postings Dataset",
                f"{_n(m.attive)} live postings from {datori} "
                f"on {nome}; latest content update {_data(m.ultimo)}.",
                canonical, m.ultimo, public_slug),
            _ld_faq(faq),
        ],
    }]

    parti = [_testa(title, description, canonical, ld)]

    # ── breadcrumb visivo + H1 + badge numeri vivi
    parti.append(f"""
<header class="pt-28 pb-12 relative overflow-hidden">
  <div class="pointer-events-none absolute -top-40 -left-40 h-[480px] w-[480px] rounded-full bg-gradient-to-br from-brand-400/20 to-violet-400/10 blur-[100px]"></div>
  <div class="pointer-events-none absolute -top-20 right-[-100px] h-[420px] w-[420px] rounded-full bg-gradient-to-bl from-mint-400/20 to-amber-300/10 blur-[100px]"></div>
  <div class="max-w-5xl mx-auto px-6 relative">
    <nav class="text-[13px] font-semibold text-slate-400 mb-6" aria-label="Breadcrumb">
      <a href="/" class="hover:text-brand-600 transition">Home</a>
      <span class="mx-2 text-slate-300">/</span>
      <a href="/ats/" class="hover:text-brand-600 transition">ATS coverage</a>
      <span class="mx-2 text-slate-300">/</span>
      <span class="text-slate-600">{html.escape(nome)}</span>
    </nav>
    <span class="inline-flex items-center gap-2.5 rounded-full border border-slate-900/10 bg-white/70 backdrop-blur px-4 py-1.5 text-[13px] font-semibold text-slate-600 shadow-sm">
      <span class="live-dot h-2 w-2 rounded-full bg-mint-500"></span>
      Live ATS index
    </span>
    <h1 class="mt-6 text-4xl sm:text-5xl font-black leading-[1.05] tracking-tight">{html.escape(nome)} Job Postings API &amp; Dataset</h1>
    <p class="mt-3 text-xl font-bold text-brand-600">{_n(m.attive)} live postings right now</p>
    <p class="mt-5 text-lg text-slate-600 max-w-2xl leading-relaxed">{html.escape(edit["headline_angle"])}</p>
    <div class="mt-8 grid grid-cols-2 lg:grid-cols-4 gap-4">
      <div class="rounded-2xl border border-slate-900/5 bg-white p-5 shadow-sm">
        <b class="block text-2xl font-black tracking-tight tabular-nums text-brand-600">{_n(m.attive)}</b>
        <span class="text-[12.5px] text-slate-500">active postings</span>
      </div>
      <div class="rounded-2xl border border-slate-900/5 bg-white p-5 shadow-sm">
        <b class="block text-2xl font-black tracking-tight tabular-nums text-brand-600">{_n(m.aziende)}</b>
        <span class="text-[12.5px] text-slate-500">{"public portal" if datori == "1 public portal" else "companies hiring"}</span>
      </div>
      <div class="rounded-2xl border border-slate-900/5 bg-white p-5 shadow-sm">
        <b class="block text-2xl font-black tracking-tight tabular-nums text-brand-600">{m.quota_salario:.0f}%</b>
        <span class="text-[12.5px] text-slate-500">with employer-declared salary</span>
      </div>
      <div class="rounded-2xl border border-slate-900/5 bg-white p-5 shadow-sm">
        <b class="block text-2xl font-black tracking-tight tabular-nums text-mint-600">{_data(m.ultimo_fetch)}</b>
        <span class="text-[12.5px] text-slate-500">last refresh · daily cycle</span>
      </div>
    </div>""")

    # distribuzione paesi, top 6
    if m.paesi:
        chips = "".join(
            f'<span class="rounded-lg bg-brand-50 text-brand-700 px-3 py-1.5 text-[12.5px] font-bold">{html.escape(p)} · {_n(n)}</span>'
            for p, n in m.paesi)
        parti.append(f"""
    <div class="mt-6 flex flex-wrap items-center gap-2">
      <span class="text-[12px] font-bold uppercase tracking-[0.12em] text-slate-400 mr-2">Top countries</span>
      {chips}
    </div>""")
    parti.append("\n  </div>\n</header>\n")

    # ── The official route
    blocco_codice = ""
    if edit.get("code_example"):
        blocco_codice = f'\n      <div class="mt-6">{_codebox("the official route, verbatim", edit["code_example"])}</div>'
    docs = ""
    if edit.get("api_docs_url"):
        docs = (f'\n      <p class="mt-4 text-[13.5px] font-semibold"><a class="text-brand-600 hover:text-brand-700 underline underline-offset-4" href="{html.escape(edit["api_docs_url"])}" rel="noopener nofollow">Official documentation ↗</a></p>')
    parti.append(f"""
<section class="py-14 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">The official route</p>
    <h2 class="text-3xl font-black tracking-tight">What {html.escape(nome)} gives you directly</h2>
    <p class="mt-4 text-[16px] text-slate-600 leading-relaxed max-w-3xl">{html.escape(edit["official_api_explainer"])}</p>{blocco_codice}{docs}
  </div>
</section>""")

    # ── The Nivult route
    apify = ACTOR_DEDICATI.get(slug, ACTOR_GLOBALE)
    parti.append(f"""
<section class="py-14 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-mint-600 mb-3">The Nivult route</p>
    <h2 class="text-3xl font-black tracking-tight">One schema across {_fonti_plus(fonti)} sources, closures included</h2>
    <p class="mt-4 text-[16px] text-slate-600 leading-relaxed max-w-3xl">
      Reading {html.escape(nome)} yourself buys you one source and a maintenance burden. The Nivult index already reads {html.escape(nome)} within {_fonti_plus(fonti)} employer, public and third-party sources, every day, in one schema: seniority, workplace, language, skills and a salary signal added by our own measured models. Closed reflects a source check after complete snapshots; postings active for over a year without confirmation are retired.
    </p>
    <div class="mt-7 flex flex-wrap gap-3.5">
      <a href="/#query-widget" class="rounded-xl border border-brand-500/30 bg-brand-50 px-6 py-3 font-bold text-brand-600 hover:bg-brand-100 transition">Try live query on Nivult →</a>
      <a href="/account" class="rounded-xl bg-brand-500 hover:bg-brand-600 transition px-6 py-3 font-bold text-white shadow-lg shadow-brand-500/25">Get a free API key →</a>
      <a href="{SITO}/booking" class="rounded-xl border border-slate-900/15 px-6 py-3 font-bold text-slate-700 hover:border-brand-500/60 hover:bg-white/60 transition">Book a call</a>
    </div>
    <p class="mt-3 text-[13px] text-slate-400 font-medium">{TRIAL_CREDITS} free trial credits · no credit card required · <a href="https://api.nivult.com/v1/demo/sample-export?type=jobs" class="text-brand-600 font-semibold hover:underline">Download free sample</a></p>
    <p class="mt-5 text-[12px] text-slate-400"><a href="{apify}" rel="noopener nofollow" class="hover:text-slate-600 hover:underline">Also available on Apify</a></p>
  </div>
</section>""")

    # ── top aziende
    if m.top_aziende:
        righe = "".join(
            f'<tr class="hover:bg-slate-50/70 transition"><td class="px-6 py-3 text-slate-400 tabular-nums">{i + 1}</td>'
            f'<td class="px-6 py-3 font-semibold">{html.escape(nome_az)}</td>'
            f'<td class="px-6 py-3 text-right tabular-nums font-bold text-brand-600">{_n(n)}</td></tr>'
            for i, (nome_az, n) in enumerate(m.top_aziende))
        parti.append(f"""
<section class="py-14 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">Live right now</p>
    <h2 class="text-3xl font-black tracking-tight">Top companies hiring via {html.escape(nome)} right now</h2>
    <p class="mt-3 text-[15px] text-slate-500">Counted on active postings in our index, {_data(m.ultimo)}. Only resolved, normalized company names are shown; unresolved board slugs stay out.</p>
    <div class="mt-7 rounded-2xl border border-slate-900/5 bg-white overflow-hidden shadow-sm">
      <table class="w-full text-[14.5px]">
        <thead><tr class="bg-slate-50 text-left text-[11px] font-bold uppercase tracking-[0.1em] text-slate-500">
          <th class="px-6 py-3.5 w-12">#</th><th class="px-6 py-3.5">Company</th><th class="px-6 py-3.5 text-right">Active postings</th></tr></thead>
        <tbody class="divide-y divide-slate-100">{righe}</tbody>
      </table>
    </div>
  </div>
</section>""")

    # ── offerte di esempio
    if m.esempi:
        carte = ""
        for e in m.esempi:
            localita = e["city"] or e["location"]
            dove = " · ".join(p for p in (localita, e["country"]) if p)
            quando = e["posted_at"].date().isoformat()
            carte += f"""
      <a href="{html.escape(e["url"])}" rel="noopener nofollow" class="lift block rounded-2xl border border-slate-900/5 bg-white p-6 hover:border-brand-500/40 hover:shadow-xl transition">
        <b class="block text-[15.5px] font-bold leading-snug">{html.escape(e["title"])}</b>
        <span class="mt-1.5 block text-[13px] text-slate-500">{html.escape(e["company"])} · {html.escape(dove)} · {quando}</span>
        <span class="mt-3 inline-block text-[12px] font-bold text-brand-600">View at the source ↗</span>
      </a>"""
        titolo_esempi = ("Three postings we read today" if len(m.esempi) == 3
                         else "Recent postings with complete source fields")
        parti.append(f"""
<section class="py-14 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">Real rows, real links</p>
    <h2 class="text-3xl font-black tracking-tight">{titolo_esempi}</h2>
    <p class="mt-3 text-[15px] text-slate-500">The most recent live {html.escape(nome)} postings with resolved companies and real locations. Links go to the employer's own page.</p>
    <div class="mt-7 grid md:grid-cols-3 gap-4">{carte}
    </div>
  </div>
</section>""")

    # ── blocco developer: API, record reale e copertura specifica dell'ATS
    curl = (f'curl -H "X-Api-Key: $NIVULT_API_KEY" \\\n'
            f'  "https://api.nivult.com/v1/jobs?ats={public_slug}&limit=25"')
    righe_fill = "".join(
        f'<tr><td class="px-5 py-3 font-mono text-[12px] text-slate-600">{campo}</td>'
        f'<td class="px-5 py-3 text-right font-bold tabular-nums text-brand-600">'
        f'{m.fill_rate.get(campo, 0.0):.1f}%</td></tr>'
        for campo in ("description", "location", "country",
                      "salary_observed", "date_posted"))
    record = (_pre_json(_riga_feed(slug, m.esempi[0]),
                        "API record · selected fields from a real posting")
              if m.esempi else
              '<p class="text-sm text-slate-500">No example row is shown: no posting currently passes every company, location and source-quality check.</p>')
    testo_record = ("The JSON below is a real posting from this ATS, reduced "
                    "to selected non-personal fields." if m.esempi else
                    "The example row stays hidden when no posting passes "
                    "every source-quality check.")
    parti.append(f"""
<section class="py-14 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-mint-600 mb-3">For developers</p>
    <h2 class="text-3xl font-black tracking-tight">Query {html.escape(nome)} through the Nivult API</h2>
    <p class="mt-3 text-[15px] text-slate-500 max-w-3xl">Use your trial key or an existing key. {testo_record}</p>
    <div class="mt-7">{_codebox("GET /v1/jobs", curl)}</div>
    <div class="mt-6 grid lg:grid-cols-[1.4fr_1fr] gap-5 items-start">
      {record}
      <div class="rounded-2xl border border-slate-900/5 bg-white overflow-hidden shadow-sm">
        <p class="px-5 pt-5 font-bold text-slate-900">Field fill rate for {html.escape(nome)}</p>
        <p class="px-5 pt-1 pb-3 text-[12px] text-slate-500">Measured for this ATS on the latest deduplicated daily export.</p>
        <table class="w-full text-[13px]"><tbody class="divide-y divide-slate-100">{righe_fill}</tbody></table>
      </div>
    </div>
  </div>
</section>""")

    # ── FAQ
    # 11/10/2026: con un numero dispari di domande l'ultima card restava
    # orfana a meta' riga (il "buco" segnalato da Giuseppe sulle pagine ATS).
    # Se il numero e' dispari, l'ultima occupa tutta la riga.
    dispari = len(faq) % 2 == 1
    voci_faq = "".join(f"""
      <div class="rounded-2xl border border-slate-900/5 bg-white p-7{' md:col-span-2' if dispari and i == len(faq) - 1 else ''}">
        <h3 class="font-bold text-[16px] tracking-tight">{html.escape(f["q"])}</h3>
        <p class="mt-2.5 text-[14.5px] text-slate-600 leading-relaxed">{html.escape(f["a"])}</p>
      </div>""" for i, f in enumerate(faq))
    parti.append(f"""
<section class="py-14 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">Before you ask</p>
    <h2 class="text-3xl font-black tracking-tight mb-8">Questions buyers actually ask about {html.escape(nome)} data</h2>
    <div class="grid md:grid-cols-2 gap-5">{voci_faq}
    </div>
  </div>
</section>""")

    # ── cross-link e nota metodologica
    link_altri = "".join(
        f'<a href="/ats/{a.get("public_slug", a["slug"])}/" class="rounded-xl border border-slate-900/10 bg-white px-4 py-2.5 text-[13.5px] font-bold text-slate-600 hover:border-brand-500/50 hover:text-brand-600 transition">{html.escape(a["name"])}</a>'
        for a in altri)
    parti.append(f"""
<section class="py-14 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-5xl mx-auto px-6">
    <h2 class="text-2xl font-black tracking-tight">We also read</h2>
    <div class="mt-5 flex flex-wrap gap-2.5">{link_altri}
      <a href="/ats/" class="rounded-xl border border-brand-500/30 bg-brand-50 px-4 py-2.5 text-[13.5px] font-bold text-brand-600 hover:bg-brand-100 transition">All {_fonti_plus(fonti)} sources →</a>
    </div>
  </div>
</section>

<section class="py-10 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[13px] text-slate-400 leading-relaxed max-w-3xl">
      Numbers on this page are measured from our own deduplicated index of employer career systems, refreshed daily. «Last refresh» records the latest source read; structured data and sitemap dates use the latest real content change, never the page build time.
      <a href="/#coverage" class="text-brand-600 font-semibold hover:underline">How we collect data</a> ·
      <a href="/ats/" class="text-brand-600 font-semibold hover:underline">All ATS sources</a>
    </p>
  </div>
</section>
""")

    parti.append(_FOOTER)
    parti.append("\n</body>\n</html>\n")
    return "".join(parti)


# ── hub ATS ────────────────────────────────────────────────────────────────

def pagina_hub_ats(pubblicate: list[dict], fonti: int, totale_reale: int) -> str:
    canonical = f"{SITO}/ats/"
    # 11/10/2026: il numero in testa e' l'indice INTERO, non la somma delle
    # pagine pubblicate — 2,5M contro 4,03M reali, segnalato da Giuseppe.
    # Le piattaforme senza pagina esistono lo stesso, e si dicono.
    title = (f"ATS Jobs API & Coverage: {_fonti_plus(fonti)} Sources, "
             f"{_arrotonda(totale_reale)} Live Postings | Nivult")
    description = (f"Access {_n(totale_reale)} live postings across {_fonti_plus(fonti)} "
                   f"employer, public and third-party sources through one API and dataset. "
                   f"Explore dedicated coverage pages for {len(pubblicate)} "
                   f"major sources, with exact counts and real sample rows.")
    ld = [{
        "@context": "https://schema.org",
        "@graph": [
            _ld_breadcrumb([("Home", f"{SITO}/"),
                            ("ATS coverage", canonical)]),
            {"@type": "CollectionPage", "name": title,
             "description": description, "url": canonical,
             "mainEntity": {
                 "@type": "ItemList", "numberOfItems": len(pubblicate),
                 "itemListElement": [
                     {"@type": "ListItem", "position": i + 1,
                      "name": p["name"],
                      "url": f"{SITO}/ats/{p.get('public_slug', p['slug'])}/"}
                     for i, p in enumerate(pubblicate)
                 ]}},
        ],
    }]

    carte = ""
    for p in pubblicate:
        m = p["misure"]
        public_slug = p.get("public_slug", p["slug"])
        aziende = _etichetta_datori(p["slug"], m.aziende)
        carte += f"""
      <a href="/ats/{public_slug}/" class="lift rounded-2xl border border-slate-900/5 bg-white p-6 hover:border-brand-500/40 hover:shadow-xl transition block">
        <div class="flex items-baseline justify-between gap-3">
          <b class="text-[16.5px] font-bold tracking-tight">{html.escape(p["name"])}</b>
          <span class="rounded-md bg-mint-500/10 text-mint-600 px-2 py-0.5 text-[11px] font-black shrink-0">{_n(m.attive)} live</span>
        </div>
        <p class="mt-2 text-[13px] text-slate-500">{aziende} · last refresh {_data(m.ultimo_fetch)}</p>
        <p class="mt-2.5 text-[13px] text-slate-500 leading-relaxed">{html.escape(p["editoriale"]["headline_angle"])}</p>
      </a>"""

    return (_testa(title, description, canonical, ld) + f"""
<header class="pt-28 pb-12 relative overflow-hidden">
  <div class="pointer-events-none absolute -top-40 -left-40 h-[480px] w-[480px] rounded-full bg-gradient-to-br from-brand-400/20 to-violet-400/10 blur-[100px]"></div>
  <div class="max-w-6xl mx-auto px-6 relative">
    <h1 class="text-4xl sm:text-5xl font-black tracking-tight leading-[1.05]">
      ATS Jobs API &amp; Coverage, <span class="bg-gradient-to-r from-brand-500 via-violet-500 to-mint-500 bg-clip-text text-transparent">measured live</span>
    </h1>
    <p class="mt-5 text-lg text-slate-600 max-w-2xl leading-relaxed">
      {_n(totale_reale)} active postings across {_fonti_plus(fonti)} employer, public and third-party sources in the Nivult index. The {len(pubblicate)} major sources below have dedicated detail pages; every source is available through the same API and daily dataset.
    </p>
  </div>
</header>
<section class="pb-16">
  <div class="max-w-6xl mx-auto px-6 grid md:grid-cols-2 lg:grid-cols-3 gap-4">{carte}
  </div>
</section>
<section class="py-10 border-t border-slate-900/5">
  <div class="max-w-6xl mx-auto px-6">
    <p class="text-[13px] text-slate-400 leading-relaxed max-w-3xl">
      Counts are measured from our own index of employer career systems, refreshed daily. A platform appears here only when it carries enough live postings for the numbers to mean something.
      <a href="/#coverage" class="text-brand-600 font-semibold hover:underline">How we collect data</a> ·
      <a href="/job-board/" class="text-brand-600 font-semibold hover:underline">Job board software feeds</a>
    </p>
  </div>
</section>
""" + _FOOTER + "\n</body>\n</html>\n")


# ── pagine job board ───────────────────────────────────────────────────────

def _faq_jobboard(nome: str, edit: dict) -> list[dict]:
    faq = [
        {"q": f"How do I import a job feed into {nome}?",
         "a": ("Routes: "
               + (", ".join(edit["feed_formats"]) if edit["feed_formats"]
                  else "none public")
               + ". Verify updates and closures; Nivult supplies data, not the importer.")},
    ]
    faq.extend(edit.get("faq_extra") or [])
    return faq


def _record_jobboard(edit: dict) -> dict:
    return {
        "id": "01JABC123",
        "title": edit["example_title"],
        "company": "Example Corp",
        "ats": edit["example_ats"],
        "country": edit["example_country"],
        "city": edit["example_city"],
        "remote": "hybrid",
        "seniority": "mid",
        "technologies": edit["example_technologies"],
        "posted_at": "2026-11-20T00:00:00+00:00",
        "url": "https://jobs.example.com/example-corp/123",
        "source_type": "direct",
    }


def pagina_jobboard(edit: dict, altri: list[dict], fonti: int) -> str:
    slug, nome = edit["slug"], edit["name"]
    canonical = f"{SITO}/job-board/{slug}/"
    title = f"{nome} job backfill: real employer postings, daily | Nivult"
    description = (f"Backfill your {nome} board with verified employer job "
                   f"postings: refreshed daily, closures included, one "
                   f"schema across {_fonti_plus(fonti)} ATS sources. Free sample export.")

    faq = _faq_jobboard(nome, edit)
    ld = [
        _ld_dataset(f"{nome} job feed planning dataset (Nivult index)",
                    f"{edit['angle']} Direct employer postings formatted for "
                    f"an explicitly tested {nome} import workflow.",
                    canonical, None),
        _ld_faq(faq),
        _ld_breadcrumb([("Home", f"{SITO}/"),
                        ("Job board software", f"{SITO}/job-board/"),
                        (nome, canonical)]),
    ]
    aggiornato = edit["updated_at"]
    ld[0]["dateModified"] = aggiornato
    data_editoriale = _data(datetime.fromisoformat(aggiornato))

    formati = " · ".join(edit["feed_formats"]) if edit["feed_formats"] \
        else "none documented publicly"
    campi = (
        ("Identity & source", "ID, title, company, domain, ATS, source_type, URL"),
        ("Location", "country, state, city, original location, remote"),
        ("Classification", "category, seniority, employment_type, skills, technologies"),
        ("Compensation", "observed amounts, currency, period, salary_source"),
        ("Freshness", "posted_at, first_seen, last_seen, valid_through"),
    )
    tabella_campi = "".join(
        f'<tr><th class="px-5 py-3 text-left font-semibold text-slate-700">{nome_campo}</th>'
        f'<td class="px-5 py-3 text-slate-500">{html.escape(valori)}</td></tr>'
        for nome_campo, valori in campi)
    record = _pre_json(_record_jobboard(edit), "Illustrative OpenAPI record")
    link_altri = "".join(
        f'<a href="/job-board/{a["slug"]}/" class="rounded-xl border border-slate-900/10 bg-white px-4 py-2.5 text-[13.5px] font-bold text-slate-600 hover:border-brand-500/50 hover:text-brand-600 transition">{html.escape(a["name"])}</a>'
        for a in altri)
    dispari = len(faq) % 2 == 1
    faq_html = "".join(f"""
      <div class="rounded-2xl border border-slate-900/5 bg-white p-7{' md:col-span-2' if dispari and i == len(faq) - 1 else ''}">
        <h3 class="font-bold text-[16px] tracking-tight">{html.escape(f["q"])}</h3>
        <p class="mt-2.5 text-[14.5px] text-slate-600 leading-relaxed">{html.escape(f["a"])}</p>
      </div>""" for i, f in enumerate(faq))

    return (_testa(title, description, canonical, ld) + f"""
<header class="pt-28 pb-12 relative overflow-hidden">
  <div class="pointer-events-none absolute -top-40 -left-40 h-[480px] w-[480px] rounded-full bg-gradient-to-br from-brand-400/20 to-violet-400/10 blur-[100px]"></div>
  <div class="max-w-5xl mx-auto px-6 relative">
    <nav class="text-[13px] font-semibold text-slate-400 mb-6" aria-label="Breadcrumb">
      <a href="/" class="hover:text-brand-600 transition">Home</a>
      <span class="mx-2 text-slate-300">/</span>
      <a href="/job-board/" class="hover:text-brand-600 transition">Job board software</a>
      <span class="mx-2 text-slate-300">/</span>
      <span class="text-slate-600">{html.escape(nome)}</span>
    </nav>
    <h1 class="text-4xl sm:text-5xl font-black leading-[1.05] tracking-tight">
      {html.escape(nome)} backfill,
      <span class="bg-gradient-to-r from-brand-500 via-violet-500 to-mint-500 bg-clip-text text-transparent">with postings that close when the source closes</span>
    </h1>
    <p class="mt-5 text-lg text-slate-600 max-w-2xl leading-relaxed">{html.escape(edit["angle"])}</p>
    <div class="mt-7 flex flex-wrap gap-3.5">
      <a href="/#query-widget" class="rounded-xl bg-brand-500 hover:bg-brand-600 transition px-6 py-3 font-bold text-white shadow-lg shadow-brand-500/25">Try live query on Nivult →</a>
      <a href="/account" class="rounded-xl border border-brand-500/30 bg-white px-6 py-3 font-bold text-brand-600 hover:bg-brand-50 transition">Get a free API key</a>
    </div>
  </div>
</header>

<section class="py-14 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">The native option</p>
    <h2 class="text-3xl font-black tracking-tight">What {html.escape(nome)} ships out of the box</h2>
    <p class="mt-4 text-[16px] text-slate-600 leading-relaxed max-w-3xl">{html.escape(edit["native_backfill"])}</p>
    <p class="mt-4 text-[14px] text-slate-500"><span class="font-bold text-slate-600">Documented intake formats:</span> {html.escape(formati)}</p>
    <div class="mt-7 rounded-2xl border border-brand-500/10 bg-brand-50/60 p-6">
      <h3 class="font-bold text-slate-900">Where {html.escape(nome)} fits a feed strategy</h3>
      <p class="mt-2.5 text-[15px] text-slate-600 leading-relaxed">{html.escape(edit["market_fit"])}</p>
    </div>
  </div>
</section>

<section class="py-14 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-mint-600 mb-3">The Nivult route</p>
    <h2 class="text-3xl font-black tracking-tight">Direct employer data for a catalogue you control</h2>
    <p class="mt-4 text-[16px] text-slate-600 leading-relaxed max-w-3xl">
      Nivult normalizes supported employer postings and tracks closures. Filter the API or transform JSONL for {html.escape(nome)} with explicit source and field choices.
    </p>
    <div class="mt-7 flex flex-wrap gap-3.5">
      <a href="/#query-widget" class="rounded-xl bg-brand-500 hover:bg-brand-600 transition px-6 py-3 font-bold text-white shadow-lg shadow-brand-500/25">Try live query on Nivult →</a>
      <a href="/account" class="rounded-xl border border-brand-500/30 bg-brand-50 px-6 py-3 font-bold text-brand-600 hover:bg-brand-100 transition">Get a free API key</a>
      <a href="/docs/" class="rounded-xl border border-slate-900/15 px-6 py-3 font-bold text-slate-700 hover:border-brand-500/60 hover:bg-white/60 transition">Read the API docs</a>
    </div>
    <p class="mt-3 text-[13px] text-slate-400 font-medium">{TRIAL_CREDITS} free credits · no card · <a href="https://api.nivult.com/v1/demo/sample-export?type=jobs" class="text-brand-600 font-semibold hover:underline">Download free sample</a></p>
    <p class="mt-4 text-[12px] text-slate-400">Secondary delivery option: <a href="{ACTOR_GLOBALE}" rel="noopener nofollow" class="hover:text-slate-600 hover:underline">Nivult global actor on Apify</a>.</p>
  </div>
</section>

<section class="py-14 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-5xl mx-auto px-6 grid md:grid-cols-2 gap-6">
    <article class="rounded-2xl border border-slate-900/5 bg-white p-7">
      <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">Integration reality</p>
      <h2 class="text-2xl font-black tracking-tight">Mapping and lifecycle</h2>
      <p class="mt-3 text-[15px] text-slate-600 leading-relaxed">{html.escape(edit["integration_notes"])}</p>
    </article>
    <article class="rounded-2xl border border-slate-900/5 bg-white p-7">
      <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-mint-600 mb-3">Coverage, stated honestly</p>
      <h2 class="text-2xl font-black tracking-tight">Where direct ATS data stops</h2>
      <p class="mt-3 text-[15px] text-slate-600 leading-relaxed">{html.escape(edit["coverage_notes"])}</p>
    </article>
  </div>
</section>

<section class="py-14 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">Normalized API fields</p>
    <h2 class="text-3xl font-black tracking-tight">What your {html.escape(nome)} mapping receives</h2>
    <p class="mt-4 text-[15px] text-slate-600 leading-relaxed max-w-3xl">{html.escape(edit["normalization_notes"])}</p>
    <div class="mt-7 grid lg:grid-cols-[1fr_1.15fr] gap-5 items-start">
      <div class="rounded-2xl border border-slate-900/5 bg-white overflow-hidden">
        <table class="w-full text-[13px]"><tbody class="divide-y divide-slate-100">{tabella_campi}</tbody></table>
      </div>
      {record}
    </div>
  </div>
</section>

<section class="py-14 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-5xl mx-auto px-6">
    <h2 class="text-2xl font-black tracking-tight mb-8">Before you ask</h2>
    <div class="grid md:grid-cols-2 gap-5">{faq_html}
    </div>
  </div>
</section>

<section class="py-14 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <h2 class="text-2xl font-black tracking-tight">Feeding a different board?</h2>
    <div class="mt-5 flex flex-wrap gap-2.5">{link_altri}
      <a href="/job-board/" class="rounded-xl border border-brand-500/30 bg-brand-50 px-4 py-2.5 text-[13.5px] font-bold text-brand-600 hover:bg-brand-100 transition">All job board software →</a>
    </div>
  </div>
</section>

<section class="py-10 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[13px] text-slate-400 leading-relaxed max-w-3xl">
      Reviewed {data_editoriale}. Verify vendor terms. JSON is illustrative.
      <a href="/#coverage" class="text-brand-600 font-semibold hover:underline">How we collect data</a>
    </p>
  </div>
</section>
""" + _FOOTER + "\n</body>\n</html>\n")


def pagina_hub_jobboard(voci: list[dict]) -> str:
    canonical = f"{SITO}/job-board/"
    title = f"Job board software feeds: {len(voci)} platforms covered | Nivult"
    description = ("Backfill any job board with verified employer postings: "
                   "per-platform notes on native backfill, import formats "
                   "and the honest trade-offs.")
    ld = [_ld_breadcrumb([("Home", f"{SITO}/"),
                          ("Job board software", canonical)])]
    carte = "".join(f"""
      <a href="/job-board/{v["slug"]}/" class="lift rounded-2xl border border-slate-900/5 bg-white p-6 hover:border-brand-500/40 hover:shadow-xl transition block">
        <b class="text-[16.5px] font-bold tracking-tight">{html.escape(v["name"])}</b>
        <p class="mt-2.5 text-[13px] text-slate-500 leading-relaxed">{html.escape(v["angle"])}</p>
      </a>""" for v in voci)
    return (_testa(title, description, canonical, ld) + f"""
<header class="pt-28 pb-12 relative overflow-hidden">
  <div class="pointer-events-none absolute -top-40 -left-40 h-[480px] w-[480px] rounded-full bg-gradient-to-br from-brand-400/20 to-violet-400/10 blur-[100px]"></div>
  <div class="max-w-6xl mx-auto px-6 relative">
    <h1 class="text-4xl sm:text-5xl font-black tracking-tight leading-[1.05]">
      Job board software, <span class="bg-gradient-to-r from-brand-500 via-violet-500 to-mint-500 bg-clip-text text-transparent">fed properly</span>
    </h1>
    <p class="mt-5 text-lg text-slate-600 max-w-2xl leading-relaxed">
      Every platform below can take an external job feed. For each one: what the native backfill really does, which import formats exist, and where Nivult's verified postings fit.
    </p>
  </div>
</header>
<section class="pb-16">
  <div class="max-w-6xl mx-auto px-6 grid md:grid-cols-2 lg:grid-cols-3 gap-4">{carte}
  </div>
</section>
<section class="py-10 border-t border-slate-900/5">
  <div class="max-w-6xl mx-auto px-6">
    <p class="text-[13px] text-slate-400 leading-relaxed max-w-3xl">
      Platform notes are editorial, written from public documentation and marked conservative where we could not verify. Our side of the page is measured.
      <a href="/ats/" class="text-brand-600 font-semibold hover:underline">The ATS sources we read</a>
    </p>
  </div>
</section>
""" + _FOOTER + "\n</body>\n</html>\n")


# ── landing solutions B2B, interamente editoriali ─────────────────────────

def _codebox_copy(etichetta: str, contenuto: str, target: str) -> str:
    return f"""<div class="relative rounded-xl bg-slate-950 border border-slate-900/10 overflow-hidden shadow-lg min-w-0">
  <div class="flex items-center gap-2 px-4 py-2.5 border-b border-white/10">
    <div class="flex gap-1.5 shrink-0"><i class="h-2.5 w-2.5 rounded-full bg-[#ff6159] block"></i><i class="h-2.5 w-2.5 rounded-full bg-[#ffbd2e] block"></i><i class="h-2.5 w-2.5 rounded-full bg-[#28c840] block"></i></div>
    <span class="font-mono text-[11.5px] text-slate-500">{html.escape(etichetta)}</span>
    <button type="button" data-copy-target="{target}" class="ml-auto rounded-md bg-white/10 px-2.5 py-1 text-[11px] font-bold text-slate-300 hover:bg-white/20 transition">Copy</button>
  </div>
  <pre id="{target}" class="codebox p-5 overflow-auto text-[12.5px] leading-relaxed font-mono text-slate-200">{html.escape(contenuto)}</pre>
</div>"""


_SOLUTIONS_CTA = f"""
<section class="pb-16">
  <div class="max-w-5xl mx-auto px-6">
    <div class="rounded-3xl bg-slate-950 p-8 sm:p-10 text-white shadow-xl">
      <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-mint-400">Build your first workflow</p>
      <h2 class="mt-3 text-3xl font-black tracking-tight">See the data on your target market</h2>
      <p class="mt-3 max-w-2xl text-[15px] text-slate-300 leading-relaxed">Run a live query, validate the API with trial credits or review your use case with the Nivult team.</p>
      <div class="mt-7 flex flex-col sm:flex-row flex-wrap gap-3.5">
        <a href="/#query-widget" class="rounded-xl bg-brand-500 hover:bg-brand-600 px-6 py-3 text-center font-bold text-white transition">Try live query</a>
        <a href="/account" class="rounded-xl bg-white px-6 py-3 text-center font-bold text-slate-900 hover:bg-brand-50 transition">Start with {TRIAL_CREDITS} free credits</a>
        <a href="/booking" class="rounded-xl border border-white/20 px-6 py-3 text-center font-bold text-white hover:bg-white/10 transition">Book a 15-min walk-through</a>
      </div>
    </div>
  </div>
</section>
"""


def pagina_soluzione(edit: dict, altre: list[dict]) -> str:
    slug, nome = edit["slug"], edit["name"]
    canonical = f"{SITO}/solutions/{slug}/"
    ld = [{
        "@context": "https://schema.org",
        "@graph": [
            *_ld_entita_base(),
            {"@type": "WebPage", "@id": f"{canonical}#webpage",
             "name": edit["title"], "description": edit["description"], "url": canonical,
             "datePublished": edit["updated_at"], "dateModified": edit["updated_at"],
             "isPartOf": {"@id": f"{SITO}/#website"},
             "mainEntity": {"@id": f"{canonical}#service"},
             "breadcrumb": {"@id": f"{canonical}#breadcrumb"}},
            {"@type": "Service", "@id": f"{canonical}#service", "name": nome,
             "description": edit["description"], "url": canonical,
             "serviceType": edit["short_name"],
             "provider": {"@id": f"{SITO}/#organization"}},
            _ld_breadcrumb([("Home", f"{SITO}/"),
                            ("B2B solutions", f"{SITO}/solutions/"),
                            (nome, canonical)], f"{canonical}#breadcrumb"),
        ],
    }]
    scenari = "".join(f"""
      <article class="rounded-2xl border border-slate-900/5 bg-white p-7 shadow-sm">
        <span class="font-mono text-[12px] font-bold text-brand-600">0{i + 1}</span>
        <h3 class="mt-3 text-xl font-black tracking-tight">{html.escape(s["title"])}</h3>
        <p class="mt-3 text-[15px] text-slate-600 leading-relaxed">{html.escape(s["text"])}</p>
      </article>""" for i, s in enumerate(edit["scenarios"]))
    workflow = "".join(
        f'<p class="mt-4 text-[16px] text-slate-600 leading-relaxed">{html.escape(p)}</p>'
        for p in edit["workflow"])
    righe = "".join(
        f'<tr><th scope="row" class="whitespace-nowrap px-5 py-3.5 text-left font-mono text-[12px] font-semibold text-brand-700">{html.escape(f["field"])}</th>'
        f'<td class="px-5 py-3.5 text-[14px] text-slate-600">{html.escape(f["use"])}</td></tr>'
        for f in edit["filters"])
    fonti = "".join(
        f'<a href="/ats/{f["slug"]}/" class="rounded-xl border border-slate-900/10 bg-white px-4 py-2.5 text-[13.5px] font-bold text-slate-600 hover:border-brand-500/50 hover:text-brand-600 transition">{html.escape(f["name"])}</a>'
        for f in edit["ats_links"])
    correlate = "".join(
        f'<a href="/solutions/{a["slug"]}/" class="text-brand-600 font-semibold hover:underline">{html.escape(a["short_name"])}</a>'
        for a in altre)
    faq_html = "".join(f"""
      <article class="rounded-2xl border border-slate-900/5 bg-white p-6">
        <h3 class="font-bold text-[16px] tracking-tight">{html.escape(f["q"])}</h3>
        <p class="mt-2.5 text-[14.5px] text-slate-600 leading-relaxed">{html.escape(f["a"])}</p>
      </article>""" for f in edit["faqs"])
    curl_box = _codebox_copy(edit["snippet_title"], edit["snippet"], f"curl-{slug}")
    response_box = _codebox_copy("Example JSON response", edit["response_example"],
                                 f"response-{slug}")
    return (_testa(edit["title"], edit["description"], canonical, ld) + f"""
<header class="pt-28 pb-14 relative overflow-hidden">
  <div class="pointer-events-none absolute -top-40 -left-40 h-[480px] w-[480px] rounded-full bg-gradient-to-br from-brand-400/20 to-violet-400/10 blur-[100px]"></div>
  <div class="pointer-events-none absolute -top-20 right-[-100px] h-[420px] w-[420px] rounded-full bg-gradient-to-bl from-mint-400/20 to-amber-300/10 blur-[100px]"></div>
  <div class="max-w-6xl mx-auto px-6 relative">
    <nav class="text-[13px] font-semibold text-slate-400 mb-6" aria-label="Breadcrumb">
      <a href="/" class="hover:text-brand-600 transition">Home</a><span class="mx-2 text-slate-300">/</span>
      <a href="/solutions/" class="hover:text-brand-600 transition">B2B solutions</a><span class="mx-2 text-slate-300">/</span>
      <span class="text-slate-600">{html.escape(edit["short_name"])}</span>
    </nav>
    <p class="text-[12px] font-bold uppercase tracking-[0.16em] text-brand-600">{html.escape(edit["eyebrow"])}</p>
    <h1 class="mt-5 max-w-4xl text-4xl sm:text-5xl lg:text-6xl font-black leading-[1.04] tracking-tight">{html.escape(nome)}</h1>
    <p class="mt-6 max-w-3xl text-lg text-slate-600 leading-relaxed">{html.escape(edit["hero"])}</p>
    <div class="mt-8 flex flex-wrap gap-3.5">
      <a href="/#query-widget" class="rounded-xl bg-brand-500 hover:bg-brand-600 transition px-6 py-3 font-bold text-white shadow-lg shadow-brand-500/25">Try live query on Nivult →</a>
      <a href="/account" class="rounded-xl border border-brand-500/30 bg-white px-6 py-3 font-bold text-brand-600 hover:bg-brand-50 transition">Start with {TRIAL_CREDITS} free credits</a>
    </div>
  </div>
</header>

<section class="py-16 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-6xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">Buyer workflows</p>
    <h2 class="text-3xl font-black tracking-tight">Three concrete ways to use the signal</h2>
    <div class="mt-8 grid md:grid-cols-3 gap-5">{scenari}</div>
  </div>
</section>

<section class="py-16 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-mint-600 mb-3">Operating model</p>
    <h2 class="text-3xl font-black tracking-tight">{html.escape(edit["workflow_title"])}</h2>
    {workflow}
  </div>
</section>

<section class="py-16 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-6xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">Real API contract</p>
    <h2 class="text-3xl font-black tracking-tight">Query, inspect and reconcile</h2>
    <div class="mt-8 grid lg:grid-cols-2 gap-6 items-start">
      <div class="space-y-4">{curl_box}{response_box}
        <p class="text-[13px] text-slate-500">Authentication, pagination and the full response schema are in the <a href="/docs/" class="text-brand-600 font-semibold hover:underline">Nivult API documentation</a>.</p>
      </div>
      <div class="rounded-2xl border border-slate-900/5 bg-white overflow-hidden">
        <div class="overflow-x-auto">
          <table class="w-full min-w-[480px]">
            <thead class="bg-slate-50 text-left text-[11px] font-bold uppercase tracking-[0.1em] text-slate-500">
              <tr><th scope="col" class="px-5 py-3">Field</th><th scope="col" class="px-5 py-3">Role in workflow</th></tr>
            </thead>
            <tbody class="divide-y divide-slate-100">{righe}</tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</section>

<section class="py-16 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <h2 class="text-2xl font-black tracking-tight">Inspect the source coverage behind the workflow</h2>
    <div class="mt-5 flex flex-wrap gap-2.5">{fonti}<a href="/ats/" class="rounded-xl border border-brand-500/30 bg-brand-50 px-4 py-2.5 text-[13.5px] font-bold text-brand-600">All ATS sources →</a></div>
  </div>
</section>

<section class="py-16 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-6xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">Buyer questions</p>
    <h2 class="text-3xl font-black tracking-tight">Evaluate the workflow with your team</h2>
    <div class="mt-8 grid md:grid-cols-2 gap-5">{faq_html}</div>
  </div>
</section>

<section class="py-12 border-t border-slate-900/5">
  <div class="max-w-5xl mx-auto px-6">
    <h2 class="text-xl font-black tracking-tight">Related B2B workflows</h2>
    <div class="mt-4 flex flex-wrap gap-x-5 gap-y-3 text-[14px]">{correlate}<a href="/solutions/" class="text-brand-600 font-semibold hover:underline">All solutions</a></div>
  </div>
</section>

<section class="pb-12">
  <div class="max-w-5xl mx-auto px-6">
    <div class="rounded-2xl border border-mint-500/20 bg-mint-500/5 p-7">
      <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-mint-600">Provenance &amp; data methodology</p>
      <h2 class="mt-3 text-2xl font-black tracking-tight">Evidence your team can inspect</h2>
      <p class="mt-3 text-[15px] text-slate-600 leading-relaxed">{html.escape(edit["coverage_note"])}</p>
    </div>
  </div>
</section>

{_SOLUTIONS_CTA}
<script>
document.querySelectorAll('[data-copy-target]').forEach(button => {{
  button.addEventListener('click', async () => {{
    const code = document.getElementById(button.dataset.copyTarget).textContent;
    try {{
      await navigator.clipboard.writeText(code);
      button.textContent = 'Copied';
      setTimeout(() => {{ button.textContent = 'Copy'; }}, 1600);
    }} catch {{ button.textContent = 'Copy unavailable'; }}
  }});
}});
</script>
""" + _FOOTER + "\n</body>\n</html>\n")


def pagina_hub_soluzioni(voci: list[dict]) -> str:
    canonical = f"{SITO}/solutions/"
    title = "B2B Hiring & Company Data Solutions | Nivult"
    description = ("Explore technographics, B2B account signals, recruiting "
                   "intelligence and structured job market data workflows.")
    ld = [{"@context": "https://schema.org", "@graph": [
        *_ld_entita_base(),
        {"@type": "CollectionPage", "@id": f"{canonical}#webpage",
         "name": title, "description": description, "url": canonical,
         "datePublished": SOLUTIONS_LASTMOD, "dateModified": SOLUTIONS_LASTMOD,
         "isPartOf": {"@id": f"{SITO}/#website"},
         "mainEntity": {"@id": f"{canonical}#solutions"},
         "breadcrumb": {"@id": f"{canonical}#breadcrumb"}},
        {"@type": "ItemList", "@id": f"{canonical}#solutions",
         "numberOfItems": len(voci),
         "itemListElement": [
             {"@type": "ListItem", "position": i + 1, "name": v["name"],
              "url": f"{SITO}/solutions/{v['slug']}/"}
             for i, v in enumerate(voci)]},
        _ld_breadcrumb([("Home", f"{SITO}/"), ("B2B solutions", canonical)],
                       f"{canonical}#breadcrumb"),
    ]}]
    carte = "".join(f"""
      <a href="/solutions/{v["slug"]}/" class="rounded-2xl border border-slate-900/5 bg-white p-7 shadow-sm hover:border-brand-500/40 transition block">
        <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600">{html.escape(v["eyebrow"])}</p>
        <h2 class="mt-3 text-2xl font-black tracking-tight">{html.escape(v["name"])}</h2>
        <p class="mt-3 text-[15px] text-slate-600 leading-relaxed">{html.escape(v["description"])}</p>
        <span class="mt-5 inline-block text-[14px] font-bold text-brand-600">Explore workflow →</span>
      </a>""" for v in voci)
    return (_testa(title, description, canonical, ld) + f"""
<header class="pt-28 pb-14">
  <div class="max-w-6xl mx-auto px-6">
    <nav class="text-[13px] font-semibold text-slate-400 mb-6" aria-label="Breadcrumb">
      <a href="/" class="hover:text-brand-600 transition">Home</a><span class="mx-2 text-slate-300">/</span>
      <span class="text-slate-600">B2B solutions</span>
    </nav>
    <h1 class="max-w-4xl text-4xl sm:text-5xl font-black leading-tight tracking-tight">B2B decisions need <span class="text-brand-600">evidence behind the signal.</span></h1>
    <p class="mt-5 max-w-3xl text-lg text-slate-600 leading-relaxed">Four practical workflows built on normalized hiring and company records, with direct employer sources, documented API filters and inspectable methodology.</p>
    <div class="mt-8 flex flex-wrap gap-3.5"><a href="/#query-widget" class="rounded-xl bg-brand-500 px-6 py-3 font-bold text-white">Try live query →</a><a href="/account" class="rounded-xl border border-brand-500/30 bg-white px-6 py-3 font-bold text-brand-600">Get a trial key</a></div>
  </div>
</header>
<section class="pb-16"><div class="max-w-6xl mx-auto px-6 grid md:grid-cols-2 gap-5">{carte}</div></section>
<section class="py-16 border-t border-slate-900/5 bg-white/60">
  <div class="max-w-6xl mx-auto px-6">
    <p class="text-[12px] font-bold uppercase tracking-[0.14em] text-brand-600 mb-3">Delivery options</p>
    <h2 class="text-3xl font-black tracking-tight">Choose the format that fits your workflow</h2>
    <div class="mt-8 grid md:grid-cols-3 gap-5">
      <article class="rounded-2xl border border-slate-900/5 bg-white p-7">
        <h3 class="text-xl font-black">REST API</h3>
        <p class="mt-3 text-[15px] text-slate-600 leading-relaxed">Run live filtered searches, enrich CRM accounts and power applications with cursor-paginated job and company responses.</p>
      </article>
      <article class="rounded-2xl border border-slate-900/5 bg-white p-7">
        <h3 class="text-xl font-black">Filtered JSONL Exports</h3>
        <p class="mt-3 text-[15px] text-slate-600 leading-relaxed">Deliver scheduled bulk slices to warehouses, market-mapping projects and internal data pipelines using the same normalized schema.</p>
      </article>
      <article class="rounded-2xl border border-slate-900/5 bg-white p-7">
        <h3 class="text-xl font-black">Daily Delta Feed</h3>
        <p class="mt-3 text-[15px] text-slate-600 leading-relaxed">Synchronize new, updated and closed postings after an initial delivery so downstream datasets follow the source lifecycle.</p>
      </article>
    </div>
    <p class="mt-6 text-[14px]"><a href="/docs/" class="text-brand-600 font-semibold hover:underline">Compare endpoints and response fields in the API documentation →</a></p>
  </div>
</section>
{_SOLUTIONS_CTA}
""" + _FOOTER + "\n</body>\n</html>\n")


# ── sitemap e robots ───────────────────────────────────────────────────────

def _scrivi(percorso: Path, contenuto: str, dry_run: bool) -> None:
    if dry_run:
        return
    percorso.parent.mkdir(parents=True, exist_ok=True)
    percorso.write_text(contenuto, encoding="utf-8")


def sitemap_urlset(urls: list[tuple[str, str | None]]) -> str:
    righe = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, lastmod in urls:
        righe.append("  <url>")
        righe.append(f"    <loc>{html.escape(loc)}</loc>")
        if lastmod:
            righe.append(f"    <lastmod>{lastmod}</lastmod>")
        righe.append("  </url>")
    righe.append("</urlset>")
    return "\n".join(righe) + "\n"


def sitemap_index(voci: list[tuple[str, str | None]]) -> str:
    righe = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, lastmod in voci:
        righe.append("  <sitemap>")
        righe.append(f"    <loc>{loc}</loc>")
        if lastmod:
            righe.append(f"    <lastmod>{lastmod}</lastmod>")
        righe.append("  </sitemap>")
    righe.append("</sitemapindex>")
    return "\n".join(righe) + "\n"


# ── generazione, pulizia e modalità offline ────────────────────────────────

def urls_jobboard(voci: list[dict]) -> list[tuple[str, str | None]]:
    ultimo = max(v["updated_at"] for v in voci)
    return [(f"{SITO}/job-board/", ultimo)] + [
        (f"{SITO}/job-board/{v['slug']}/", v["updated_at"]) for v in voci]


def urls_sito(vetrina: Path) -> list[tuple[str, str | None]]:
    urls = []
    for pagina, url in STATIC_SITEMAP_PATHS:
        file = vetrina / pagina
        if not file.exists():
            continue
        meta = file.read_text(encoding="utf-8").lower()
        if re.search(r'<meta\s+name=["\']robots["\']\s+content=["\'][^"\']*noindex', meta):
            continue
        urls.append((f"{SITO}{url}", STATIC_LASTMOD[url]))
    return urls


def _lastmod_ats_esistente(vetrina: Path) -> str | None:
    percorso = vetrina / "sitemap-ats.xml"
    if not percorso.exists():
        return None
    root = ET.parse(percorso).getroot()
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    return max((n.text for n in root.findall("s:url/s:lastmod", ns) if n.text),
               default=None)


def _scrivi_indice_sitemap(vetrina: Path, lastmod_dati: str | None,
                           lastmod_jb: str | None, lastmod_sito: str | None,
                           dry_run: bool) -> None:
    principale = vetrina / "sitemap.xml"
    voci_index = []
    if principale.exists():
        vecchio = principale.read_text(encoding="utf-8")
        if "<urlset" in vecchio:
            _scrivi(vetrina / "sitemap-main.xml", vecchio, dry_run)
            voci_index.append((f"{SITO}/sitemap-main.xml", lastmod_sito))
            log.info("sitemap.xml era un urlset: spostato in sitemap-main.xml")
    voci_index += [(f"{SITO}/sitemap-sito.xml", lastmod_sito),
                   (f"{SITO}/sitemap-ats.xml", lastmod_dati),
                   (f"{SITO}/sitemap-jobboard.xml", lastmod_jb)]
    _scrivi(principale, sitemap_index(voci_index), dry_run)


def pulisci_orfani_ats(vetrina: Path, pubblicati: list[dict],
                       dry_run: bool = False) -> list[str]:
    radice = vetrina / "ats"
    conserva = {p.get("public_slug", p["slug"]) for p in pubblicati}
    rimossi = []
    if not radice.is_dir():
        return rimossi
    for directory in sorted(p for p in radice.iterdir() if p.is_dir()):
        if directory.name in conserva:
            continue
        rimossi.append(directory.name)
        if not dry_run:
            shutil.rmtree(directory)
    return rimossi


def _aggiorna_copy_ats(testo: str, fonti: int | None = None) -> str:
    for slug in sorted(SLUG_PUBBLICI_ESCLUSI):
        testo = re.sub(rf'<a href="/ats/{re.escape(slug)}/"[^>]*>.*?</a>',
                       "", testo, flags=re.DOTALL)
    testo = testo.replace(
        "A posting is marked closed only when it leaves the employer's page, "
        "never because it grew old.",
        "Closed reflects a source check after complete snapshots; postings "
        "active for over a year without confirmation are retired.")
    testo = testo.replace(
        "when it leaves the source we mark it closed, we never let it age out silently.",
        "when it leaves the source after complete snapshots we mark it closed; "
        "postings active for over a year without confirmation are retired.")
    if fonti:
        plus = _fonti_plus(fonti)
        testo = re.sub(r"\b\d+\+ ATS sources\b", f"{plus} ATS sources", testo)
        testo = re.sub(r"\b\d+\+ employer and public sources\b",
                       f"{plus} employer, public and third-party sources", testo)
        testo = re.sub(r"\b\d+\+ sources\b", f"{plus} sources", testo)
        testo = re.sub(r"\b\d+\+ Sources\b", f"{plus} Sources", testo)
    return testo


def _rinfresca_ats_statico(testo: str, fonti: int | None = None) -> str:
    testo = _aggiorna_copy_ats(testo, fonti)
    titolo = _accorcia_titolo_ats(html.unescape(
        re.search(r"<title>(.*?)</title>", testo, re.DOTALL).group(1)))
    testo = re.sub(r"<title>.*?</title>",
                   lambda _: f"<title>{html.escape(titolo)}</title>",
                   testo, count=1, flags=re.DOTALL)
    descrizione = html.unescape(re.search(
        r'<meta name="description" content="(.*?)">', testo, re.DOTALL).group(1))
    canonical = re.search(r'<link rel="canonical" href="(.*?)">', testo).group(1)
    if '<meta name="robots"' not in testo:
        testo = re.sub(r'(<meta name="description" content="[^"]*">)',
                       r'\1\n<meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">',
                       testo, count=1)
    if '<link rel="icon"' not in testo:
        testo = testo.replace(
            f'<link rel="canonical" href="{canonical}">',
            f'<link rel="canonical" href="{canonical}">\n'
            '<link rel="icon" href="/brand/nivult-n.svg" type="image/svg+xml">', 1)
    if "Skip to main content" not in testo:
        testo = re.sub(r'(<body\b[^>]*>)',
                       r'\1\n<a href="#main-content" class="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-[100] focus:rounded-lg focus:bg-white focus:px-4 focus:py-3 focus:font-bold focus:text-brand-600 focus:shadow-lg">Skip to main content</a>',
                       testo, count=1)
    inizio = testo.index('<meta property="og:title"')
    fine = testo.index('<script src="/vendor/tailwind.js"></script>', inizio)
    testo = (testo[:inizio] + _meta_social(titolo, descrizione, canonical)
             + "\n" + testo[fine:])
    testo, n = re.subn(r'<nav\b[^>]*class="fixed top-0.*?</nav>',
                       lambda _: _nav(canonical).strip(), testo, count=1, flags=re.DOTALL)
    if n != 1:
        raise ValueError("navigation ATS non trovata")
    if '<main id="main-content">' not in testo:
        testo = testo.replace('</nav>', '</nav>\n<main id="main-content">', 1)
    testo, n = re.subn(r'(?:</main>\s*)?<footer class="relative overflow-hidden bg-slate-950.*?</footer>',
                       lambda _: _FOOTER.strip(), testo, count=1, flags=re.DOTALL)
    if n != 1:
        raise ValueError("footer ATS non trovato")
    blocco = re.search(
        r'<script type="application/ld\+json">\s*(.*?)\s*</script>', testo, re.DOTALL)
    if not blocco:
        raise ValueError("JSON-LD ATS non trovato")
    data = json.loads(blocco.group(1))
    for node in data.get("@graph", []):
        items = (node.get("mainEntity") or {}).get("itemListElement") \
            if isinstance(node.get("mainEntity"), dict) else None
        if node.get("@type") == "CollectionPage" and isinstance(items, list):
            kept = [el for el in items if not any(
                f"/ats/{s}/" in str(el.get("url", "")) for s in SLUG_PUBBLICI_ESCLUSI)]
            node["mainEntity"]["itemListElement"] = kept
            node["mainEntity"]["numberOfItems"] = len(kept)
    dataset = next((x for x in data["@graph"] if x.get("@type") == "Dataset"), None)
    if dataset is not None:
        dataset["isPartOf"] = {
            "@type": "CollectionPage", "@id": f"{SITO}/ats/",
            "name": "Nivult ATS Jobs API & Coverage", "url": f"{SITO}/ats/",
        }
    nuovo = ('<script type="application/ld+json">\n'
             + json.dumps(data, ensure_ascii=False, indent=1) + "\n</script>")
    return testo[:blocco.start()] + nuovo + testo[blocco.end():]


def rinfresca_ats_statici(vetrina: Path, dry_run: bool = False,
                          fonti: int | None = None) -> int:
    aggiornati = 0
    files = sorted((vetrina / "ats").glob("*/index.html"))
    files.append(vetrina / "ats" / "index.html")
    for file in files:
        vecchio = file.read_text(encoding="utf-8")
        nuovo = _rinfresca_ats_statico(vecchio, fonti=fonti)
        if nuovo != vecchio:
            aggiornati += 1
            _scrivi(file, nuovo, dry_run)
    return aggiornati


def genera_editoriali(vetrina: Path, editoriali_jb: dict[str, dict],
                      soluzioni: dict[str, dict], fonti: int,
                      dry_run: bool = False) -> None:
    voci_jb = list(editoriali_jb.values())
    for i, v in enumerate(voci_jb):
        altri = [voci_jb[(i + 1 + k) % len(voci_jb)]
                 for k in range(min(8, len(voci_jb) - 1))] \
            if len(voci_jb) > 1 else []
        _scrivi(vetrina / "job-board" / v["slug"] / "index.html",
                pagina_jobboard(v, altri, fonti), dry_run)
    _scrivi(vetrina / "job-board" / "index.html",
            pagina_hub_jobboard(voci_jb), dry_run)
    voci_soluzioni = list(soluzioni.values())
    for v in voci_soluzioni:
        altre = [x for x in voci_soluzioni if x["slug"] != v["slug"]]
        _scrivi(vetrina / "solutions" / v["slug"] / "index.html",
                pagina_soluzione(v, altre), dry_run)
    _scrivi(vetrina / "solutions" / "index.html",
            pagina_hub_soluzioni(voci_soluzioni), dry_run)


def genera_sitemap_editoriali(vetrina: Path, voci_jb: list[dict],
                              lastmod_dati: str | None,
                              dry_run: bool = False) -> None:
    urls_jb = urls_jobboard(voci_jb)
    _scrivi(vetrina / "sitemap-jobboard.xml", sitemap_urlset(urls_jb), dry_run)
    sito = urls_sito(vetrina)
    _scrivi(vetrina / "sitemap-sito.xml", sitemap_urlset(sito), dry_run)
    _scrivi_indice_sitemap(
        vetrina, lastmod_dati,
        max((lm for _, lm in urls_jb if lm), default=None),
        max((lm for _, lm in sito if lm), default=None), dry_run)


def _semina_vetrina(base: Path, target: Path, staging: Path, *,
                    preserva_generate: bool) -> None:
    if base.resolve() == target.resolve() or staging.resolve().is_relative_to(base.resolve()):
        raise ValueError("--vetrina deve essere fuori da --vetrina-base (che resta in sola lettura)")
    if preserva_generate and (target / "ats").is_dir():
        shutil.copytree(target, staging, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*_IGNORE_STAGING))
        ignore = shutil.ignore_patterns(
            *_IGNORE_STAGING, "ats", "job-board", "solutions", "sitemap*.xml")
    elif preserva_generate:
        ignore = shutil.ignore_patterns(*_IGNORE_STAGING)
    else:
        ignore = shutil.ignore_patterns(
            *_IGNORE_STAGING, "ats", "job-board", "solutions", "sitemap*.xml")
    shutil.copytree(base, staging, dirs_exist_ok=True, ignore=ignore)


def _scambia_vetrina(staging: Path, target: Path) -> None:
    vecchia = target.with_name(f".{target.name}.old-{os.getpid()}")
    if vecchia.exists():
        shutil.rmtree(vecchia)
    spostata = False
    if target.exists():
        os.replace(target, vecchia)
        spostata = True
    try:
        os.replace(staging, target)
    except BaseException:
        if spostata and not target.exists():
            os.replace(vecchia, target)
        raise
    if spostata:
        shutil.rmtree(vecchia, ignore_errors=True)


def _genera(args, target: Path) -> int:
    editoriali_jb = carica_editoriali(args.dati, "jobboards.json")
    soluzioni = carica_editoriali(args.dati, "solutions.json")

    manifest = leggi_manifest_export()
    if args.offline:
        config_jb = json.loads((args.dati / "jobboards.json").read_text(encoding="utf-8"))
        truth_path = args.dati / "truth_table.json"
        truth = (sincronizza_truth_da_manifest(manifest, truth_path)
                 or carica_truth_table(truth_path))
        fonti_truth = ((truth.get("facts") or {}).get("ats_sources_live") or {}).get("value")
        fonti_effettive = int(fonti_truth or config_jb["source_count"])
        genera_editoriali(target, editoriali_jb, soluzioni,
                          fonti_effettive, args.dry_run)
        aggiornati = rinfresca_ats_statici(target, args.dry_run,
                                           fonti=fonti_effettive)
        aggiorna_homepage_e_llms(target, truth, args.dry_run)
        genera_sitemap_editoriali(target, list(editoriali_jb.values()),
                                  _lastmod_ats_esistente(target), args.dry_run)
        print(f"\n{'DRY-RUN: ' if args.dry_run else ''}offline — "
              f"{len(editoriali_jb)} job board, {len(soluzioni)} soluzioni, "
              f"{aggiornati} wrapper ATS aggiornati; dati ATS invariati")
        return 0

    editoriali_ats = carica_editoriali(args.dati, "ats.json")
    truth = (sincronizza_truth_da_manifest(manifest, args.dati / "truth_table.json")
             or carica_truth_table(args.dati / "truth_table.json"))
    try:
        fill_rates = fill_rate_export()
    except Exception as e:  # noqa: BLE001
        log.warning("export fill rate non disponibile (%s): fallback Postgres", e)
        fill_rates = {}

    vetrina_manifest = manifest.get("vetrina") or {}
    conn = psycopg.connect(ats_database_url())
    try:
        tutte = piattaforme(conn)
        fonti = int(vetrina_manifest.get("piattaforme") or len(tutte))
        totale_db, ultimo_globale = conn.execute(f"""
            SELECT count(*), max(COALESCE(j.content_updated_at, j.fetched_at))
              FROM ats_jobs j WHERE {_DOVE_ATTIVE}
              AND NOT (j.platform_id = ANY(%s))
        """, (sorted(PIATTAFORME_ESCLUSE_PUBBLICO),)).fetchone()
        totale_reale = int(vetrina_manifest.get("offerte") or totale_db)
        pubblicate: list[dict] = []
        saltate: list[tuple[str, str]] = []
        for plat in tutte:
            slug = plat["slug"]
            if args.solo and slug != args.solo:
                continue
            edit = editoriali_ats.get(slug)
            if edit is None:
                saltate.append((slug, "voce editoriale mancante in dati/seo/ats.json"))
                continue
            m = misura(conn, slug, fill_rates.get(slug))
            if m.attive < args.min_attive:
                saltate.append((slug, f"sotto soglia: {m.attive} attive < {args.min_attive}"))
                continue
            pubblicate.append({**plat,
                               "name": edit.get("display_name") or plat["name"],
                               "public_slug": edit.get("public_slug") or slug,
                               "editoriale": edit, "misure": m})
    finally:
        conn.close()

    if args.solo and not pubblicate and not any(s == args.solo for s, _ in saltate):
        log.error("--solo %s: piattaforma sconosciuta o non attiva", args.solo)
        return 1
    lastmod_dati = (ultimo_globale.date().isoformat() if ultimo_globale else None)

    for i, p in enumerate(pubblicate):
        altri = [pubblicate[(i + 1 + k) % len(pubblicate)]
                 for k in range(min(8, len(pubblicate) - 1))] \
            if len(pubblicate) > 1 else []
        _scrivi(target / "ats" / p.get("public_slug", p["slug"]) / "index.html",
                pagina_ats(p, p["misure"], p["editoriale"], altri, fonti), args.dry_run)

    if not args.solo:
        _scrivi(target / "ats" / "index.html",
                pagina_hub_ats(pubblicate, fonti, totale_reale), args.dry_run)
        rimossi = pulisci_orfani_ats(target, pubblicate, args.dry_run)
        for slug in rimossi:
            log.info("rimosso ATS orfano: %s", slug)
        genera_editoriali(target, editoriali_jb, soluzioni, fonti, args.dry_run)
        aggiorna_homepage_e_llms(target, truth, args.dry_run)
        urls_ats = [(f"{SITO}/ats/", lastmod_dati)]
        for p in pubblicate:
            m = p["misure"]
            urls_ats.append((f"{SITO}/ats/{p.get('public_slug', p['slug'])}/",
                             m.ultimo.date().isoformat() if m.ultimo else None))
        _scrivi(target / "sitemap-ats.xml", sitemap_urlset(urls_ats), args.dry_run)
        genera_sitemap_editoriali(target, list(editoriali_jb.values()),
                                  lastmod_dati, args.dry_run)
        robots = target / "robots.txt"
        if not robots.exists():
            _scrivi(robots, "User-agent: *\nAllow: /\n\n"
                    f"Sitemap: {SITO}/sitemap.xml\n", args.dry_run)

    if not args.dry_run and not args.solo:
        adesso = datetime.now(UTC)
        (target / _GENERAZIONE_FILE).write_text(json.dumps({
            "date": adesso.date().isoformat(),
            "generated_at": adesso.isoformat(),
            "ats_pages": len(pubblicate),
            "job_boards": len(editoriali_jb),
            "solutions": len(soluzioni),
        }, indent=1) + "\n", encoding="utf-8")

    print(f"\n{'DRY-RUN: ' if args.dry_run else ''}pagine SEO — "
          f"{len(pubblicate)} ATS pubblicate, {len(editoriali_jb)} job board, "
          f"{len(soluzioni)} soluzioni")
    for p in pubblicate:
        print(f"  ✓ /ats/{p['slug']}/  {_n(p['misure'].attive)} attive, "
              f"{_n(p['misure'].aziende)} aziende")
    for slug, motivo in saltate:
        print(f"  ✗ {slug}: {motivo}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m nivult.ats.pagine_seo",
        description="Genera le pagine SEO fuori dal repo con dati live oppure offline.")
    ap.add_argument("--min-attive", type=int, default=500,
                    help="soglia minima di offerte attive per pubblicare una pagina ATS")
    ap.add_argument("--vetrina", type=Path, default=VETRINA_SEO_DEFAULT,
                    help="cartella di output (default: /mnt/HC_Volume_106941692/vetrina-seo "
                         "o NIVULT_VETRINA_SEO_DIR)")
    ap.add_argument("--vetrina-base", type=Path, default=RADICE / "vetrina",
                    help="vetrina statica di base in sola lettura (default: vetrina/ del repo)")
    ap.add_argument("--dati", type=Path, default=RADICE / "dati" / "seo",
                    help="cartella dei file editoriali (default: dati/seo/)")
    ap.add_argument("--solo", metavar="SLUG",
                    help="genera solo questa piattaforma ATS (debug, niente pulizia orfani)")
    ap.add_argument("--solo-stats", action="store_true",
                    help="aggiorna solo index.html e llms.txt in --vetrina dal manifest export")
    ap.add_argument("--offline", action="store_true",
                    help="nessun DB: rigenera editoriali e conserva i dati ATS esistenti")
    ap.add_argument("--dry-run", action="store_true",
                    help="stampa il riepilogo senza scrivere file")
    args = ap.parse_args(argv)
    if args.offline and args.solo:
        ap.error("--offline e --solo sono incompatibili")
    if args.solo_stats and (args.offline or args.solo):
        ap.error("--solo-stats non si combina con --offline o --solo")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.solo_stats:
        manifest = leggi_manifest_export()
        truth = (sincronizza_truth_da_manifest(manifest, args.dati / "truth_table.json")
                 or carica_truth_table(args.dati / "truth_table.json"))
        if not truth:
            log.error("truth_table.json mancante in %s", args.dati)
            return 1
        aggiorna_homepage_e_llms(args.vetrina, truth, args.dry_run)
        return 0

    if args.dry_run:
        return _genera(args, args.vetrina)

    target = args.vetrina.resolve()
    base = args.vetrina_base.resolve()
    if target == base or target.is_relative_to(base):
        log.error("--vetrina (%s) deve stare fuori da --vetrina-base (%s), che resta intatta",
                  target, base)
        return 2
    if not base.is_dir():
        log.error("--vetrina-base %s non esiste", base)
        return 2
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.build-", dir=target.parent))
    try:
        _semina_vetrina(base, target, staging,
                        preserva_generate=bool(args.offline or args.solo))
        rc = _genera(args, staging)
        if rc != 0:
            return rc
        _scambia_vetrina(staging, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    print(f"vetrina SEO aggiornata in {target} (base statica invariata: {base})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
