from __future__ import annotations

import html as _html
import re
from urllib.parse import urlsplit

# Wikidata QID (5+ cifre: tutti i QID aziendali del censimento; «Q42» e' un
# datore olandese vero e resta ammesso).
QID_RX = re.compile(r"^Q[1-9][0-9]{4,}$")

_GENERICI = frozenset({
    "retail stores opportunities", "external careers", "current openings",
    "job opportunities", "careers", "employment opportunities", "opportunities",
    "jobs", "job board", "career site", "work with us", "join us", "home",
    "career", "job", "portal", "careers portal", "career portal", "job portal",
    "jobs portal", "icims careers portal", "candidate experience site",
    "candidate experience", "my job search", "job search", "search jobs",
    "job openings", "open positions", "current positions", "apply", "apply now",
    "application", "welcome, employees", "welcome employees", "current",
    "confidential", "confidential company", "confidential employer",
    "confidential careers", "confidential wisintl", "undisclosed", "n/a", "na", "none", "null", "unknown",
    "internal", "external", "internal careers", "recruiting", "recruitment",
    "hiring", "careers home", "jobs home", "job listings", "job list",
    "all jobs", "view jobs", "see jobs", "browse jobs", "find jobs", "find a job",
    "career opportunities", "workday", "successfactors", "taleo", "ultipro",
    "ukg", "oracle careers", "oracle recruiting", "greenhouse", "lever",
    "ashby", "smartrecruiters", "personio", "softgarden", "teamtailor",
    "bamboohr", "cornerstone", "csod", "phenom", "avature", "brassring",
    "jobvite", "eploy", "traffit", "pinpoint", "vincere", "werecruit",
    "hr4you", "inhire", "recruitee", "workable", "jazzhr", "breezy",
    "rippling", "freshteam", "zoho recruit", "applicantstack", "jobscore",
    "hiringthing", "catsone", "crelate", "radancy", "eightfold", "paradox",
    "beamery", "comeet", "manatal", "homerun", "vidcruiter", "hirevue",
    "karriere", "stellenangebote", "aktuelle stellenangebote", "offene stellen",
    "offene stellenangebote", "karriereportal", "jobbörse", "stellenbörse",
    "internationale einstiegsmöglichkeiten", "einstiegsmöglichkeiten",
    "unsere stellenangebote", "jobsuche", "stellenportal", "bewerben",
    "jetzt bewerben", "emploi", "emplois", "offres d'emploi", "offres d’emploi",
    "nos offres", "nos offres d'emploi", "recrutement", "carrières",
    "espace carrière", "portail carrière", "postuler", "lavora con noi",
    "lavoro", "carriere", "posizioni aperte", "offerte di lavoro",
    "annunci di lavoro", "candidati", "candidatura", "portale carriere",
    "opportunità di lavoro", "empleo", "empleos", "ofertas de empleo",
    "ofertas de trabajo", "trabaja con nosotros", "trabajo", "carreras",
    "portal de empleo", "vacatures", "vacature", "carrière", "banen",
    "solliciteren", "praca", "oferty pracy", "kariera", "práce", "jobb",
    "lediga jobb", "stillinger", "ledige stillinger", "työpaikat",
    "avoimet työpaikat", "أي وظيفة",
})
_PREFIX = re.compile(
    r"^(?:opportunities with|careers at|jobs at|careers with|"
    r"employment opportunities at|job opportunities at|job listings at|"
    r"current openings at|career opportunities at|vacancies at|"
    r"open positions at|stellenangebote bei|jobs bei|karriere bei|"
    r"offres d'emploi chez|emplois chez|posizioni aperte presso|"
    r"vacatures bij|werken bij)\s+", re.IGNORECASE)
_SUFFIX = re.compile(
    r"\s+(?:employment opportunities|job opportunities|career opportunities|"
    r"opportunities|careers portal|career portal|job portal|candidate experience site|"
    r"job listings|careers|jobs|job board|career site)$", re.IGNORECASE)
_SPORCO = re.compile(
    r"https?://|jobboard|^[A-Z]{2,4}[0-9]{3,4}|"
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE)
# Frasi/slogan da <title> che non sono mai il nome di un datore.
_TITOLO = re.compile(
    r"^(?:täglich aktuelle stellenangebote\b|hallokarriere!\s+recruiting\b|"
    r"c\s+[0-9]{3,4}\s+[0-9]{6,8}\s+staffpostings\b|"
    r"welcome,?\s+employees\b|job listings\s*$)",
    re.IGNORECASE)
# Stesse regole in forma POSIX per Postgres (niente \d ne' (?:...)).
_TITOLO_POSIX = (
    "^(täglich aktuelle stellenangebote|hallokarriere! recruiting|"
    "c [0-9]{3,4} [0-9]{6,8} staffpostings|welcome,? employees).*$"
)
_PATHS = (
    ("company", "name"), ("hiringOrganization", "name"),
    ("_jobposting", "hiringOrganization", "name"), ("employer", "name"),
    ("entreprise", "nom"), ("organization", "name"), ("account", "name"),
)


def e_qid(valore) -> bool:
    return isinstance(valore, str) and bool(QID_RX.fullmatch(valore.strip()))


def nome_valido(valore) -> bool:
    """True se il nome e' utilizzabile come datore (non vuoto, non QID, non
    segnaposto/titolo di pagina). Non modifica il valore."""
    if not isinstance(valore, str):
        return False
    n = _html.unescape(re.sub(r"\s+", " ", valore).strip(" \t\r\n-|–—"))
    return bool(n) and not e_qid(n) and n.casefold() not in _GENERICI \
        and not _TITOLO.search(n) and not _SPORCO.search(n)


def sql_nome_valido(expr: str) -> str:
    """Predicato SQL Postgres equivalente a `nome_valido(expr)` per la parita'
    fra scrittura, export SQL e percorso Python."""
    val = f"btrim({expr})"
    low = f"lower({val})"
    generici = ", ".join("'" + g.replace("'", "''") + "'" for g in sorted(_GENERICI))
    return (f"({expr} IS NOT NULL AND {val} <> '' "
            f"AND NOT ({val} ~ '^Q[1-9][0-9]{{4,}}$') "
            f"AND {low} NOT IN ({generici}) "
            f"AND NOT ({low} ~ '{_TITOLO_POSIX}'))")


def pulisci(nome) -> str | None:
    if not isinstance(nome, str):
        return None
    n = _html.unescape(re.sub(r"\s+", " ", nome).strip(" \t\r\n-|–—"))
    if not nome_valido(n):
        return None
    n = _PREFIX.sub("", n)
    n = _SUFFIX.sub("", n).strip()
    if not nome_valido(n):
        return None
    return n


def nomi_da_raw(raw) -> list[str]:
    if not isinstance(raw, dict):
        return []
    valori = [raw.get("firma"), raw.get("company_name"), raw.get("Company_Name"),
              raw.get("companyName"), raw.get("tenantName"), raw.get("accountName")]
    for percorso in _PATHS:
        corrente = raw
        for chiave in percorso:
            corrente = corrente.get(chiave) if isinstance(corrente, dict) else None
        valori.append(corrente)
    for chiave in ("company", "employer", "organization"):
        if isinstance(raw.get(chiave), str):
            valori.append(raw[chiave])
    puliti = [pulisci(v) for v in valori]
    return list(dict.fromkeys(n for n in puliti if n))


def nome_unico(raws) -> str | None:
    nomi = {n.casefold(): n for raw in raws for n in nomi_da_raw(raw)}
    return next(iter(nomi.values())) if len(nomi) == 1 else None


def board_url(platform_id: str, slug: str) -> str | None:
    if platform_id == "icims":
        return f"https://{slug}.icims.com"
    if platform_id == "successfactors" and "." in slug:
        return f"https://{slug}"
    if platform_id == "lever":
        return f"https://jobs.lever.co/{slug}"
    if platform_id == "ashby":
        return f"https://jobs.ashbyhq.com/{slug}"
    if platform_id == "workable":
        return f"https://apply.workable.com/{slug}"
    if platform_id == "bamboohr":
        return f"https://{slug}.bamboohr.com/careers"
    if platform_id == "teamtailor":
        return f"https://{slug}.teamtailor.com"
    if platform_id == "rippling":
        return f"https://ats.rippling.com/{slug}/jobs"
    if platform_id == "personio":
        return f"https://{slug}.jobs.personio.com"
    return None


def dominio(url: str | None) -> str | None:
    if not url:
        return None
    try:
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None
    return host or None


def nome_da_url(url: str | None) -> str | None:
    host = dominio(url)
    if not host:
        return None
    labels = host.split(".")
    generic = {"careers", "jobs", "job", "career", "workday", "recruiting", "ats"}
    label = next((part for part in labels[:-1] if part and part not in generic), "")
    if not label:
        return None
    nome = re.sub(r"[-_]+", " ", label).strip().title() or None
    return nome if nome_valido(nome) else None


def nome_da_html(html: str) -> str | None:
    for tag in re.findall(r"<meta[^>]+og:site_name[^>]*>", html, re.IGNORECASE):
        contenuto = re.search(r"content\s*=\s*\"([^\"]+)\"", tag, re.IGNORECASE)
        if not contenuto:
            contenuto = re.search(r"content\s*=\s*'([^']+)'", tag, re.IGNORECASE)
        if contenuto:
            nome = pulisci(contenuto.group(1))
            if nome:
                return nome
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if not title:
        return None
    testo = _html.unescape(re.sub(r"<[^>]+>", " ", title.group(1)))
    for candidato in re.split(r"\s+[|–—]\s+|\s+-\s+", testo):
        nome = pulisci(candidato)
        if nome:
            return nome
    return None
