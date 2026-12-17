from __future__ import annotations

import html as _html
import html.entities as _html_entities
import re
from urllib.parse import urlsplit

# Wikidata QID (5+ cifre: tutti i QID aziendali del censimento; «Q42» e' un
# datore olandese vero e resta ammesso).
QID_RX = re.compile(r"^Q[1-9][0-9]{4,}$")
_QID_POSIX = "^Q[1-9][0-9]{4,}$"

# Solo titoli di portale, etichette UI e segnaposto che non sono MAI il nome
# di un datore. I fornitori ATS (Workday, Greenhouse, Ashby, UKG, ...) e i nomi
# ambigui (Current, Lavoro, Apply) stanno fuori: sono aziende vere che assumono.
_GENERICI = frozenset({
    "retail stores opportunities", "external careers", "current openings",
    "job opportunities", "careers", "employment opportunities", "opportunities",
    "jobs", "job board", "career site", "work with us", "join us", "home",
    "portal", "careers portal", "career portal", "job portal",
    "jobs portal", "icims careers portal", "candidate experience site",
    "candidate experience", "my job search", "job search", "search jobs",
    "job openings", "open positions", "current positions", "apply now",
    "application", "welcome, employees", "welcome employees",
    "confidential", "confidential company", "confidential employer",
    "confidential careers", "confidential wisintl", "undisclosed", "n/a", "na",
    "none", "null", "unknown",
    "internal", "external", "internal careers", "recruiting", "recruitment",
    "hiring", "careers home", "jobs home", "job listings", "job list",
    "all jobs", "view jobs", "see jobs", "browse jobs", "find jobs", "find a job",
    "career opportunities", "oracle careers", "oracle recruiting",
    "karriere", "stellenangebote", "aktuelle stellenangebote", "offene stellen",
    "offene stellenangebote", "karriereportal", "jobbörse", "stellenbörse",
    "internationale einstiegsmöglichkeiten", "einstiegsmöglichkeiten",
    "unsere stellenangebote", "jobsuche", "stellenportal", "bewerben",
    "jetzt bewerben", "emploi", "emplois", "offres d'emploi", "offres d’emploi",
    "nos offres", "nos offres d'emploi", "recrutement", "carrières",
    "espace carrière", "portail carrière", "postuler", "lavora con noi",
    "carriere", "posizioni aperte", "offerte di lavoro",
    "annunci di lavoro", "candidati", "candidatura", "portale carriere",
    "opportunità di lavoro", "empleo", "empleos", "ofertas de empleo",
    "ofertas de trabajo", "trabaja con nosotros", "trabajo", "carreras",
    "portal de empleo", "vacatures", "vacature", "carrière", "banen",
    "solliciteren", "praca", "oferty pracy", "kariera", "práce", "jobb",
    "lediga jobb", "stillinger", "ledige stillinger", "työpaikat",
    "avoimet työpaikat", "أي وظيفة",
})

# Titoli delle bacheche UltiPro/UKG e iCIMS: su altre piattaforme (es.
# Greenhouse) «Current» e' un datore reale (fintech current.com, agenzia
# currentagency.com), quindi non vanno respinti globalmente.
_TITOLI_UKG_ICIMS = frozenset({"current", "job", "career"})
_PIATTAFORME_UKG_ICIMS = frozenset({"ukg", "ultipro", "icims"})

# Fornitori ATS che assumono sul proprio tenant (o su altre piattaforme):
# nome -> (domini del fornitore, basi slug proprie). Un nome di fornitore e'
# segnaposto SOLO se il tenant non e' quello del fornitore stesso; senza
# contesto tenant (registri, PDL, Wikidata, company_domains) resta valido.
_FORNITORI_ATS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "workday": (frozenset({"workday.com"}), frozenset({"workday"})),
    "successfactors": (frozenset({"successfactors.com"}), frozenset({"successfactors"})),
    "taleo": (frozenset({"taleo.net"}), frozenset({"taleo"})),
    "ultipro": (frozenset({"ultipro.com", "ukg.com", "ukg.net"}), frozenset({"ultipro"})),
    "ukg": (frozenset({"ukg.com", "ukg.net", "ultipro.com"}), frozenset({"ukg"})),
    "greenhouse": (frozenset({"greenhouse.com", "greenhouse.io"}), frozenset({"greenhouse"})),
    "lever": (frozenset({"lever.co"}), frozenset({"lever"})),
    "ashby": (frozenset({"ashbyhq.com"}), frozenset({"ashby"})),
    "smartrecruiters": (frozenset({"smartrecruiters.com"}), frozenset({"smartrecruiters"})),
    "personio": (frozenset({"personio.com", "personio.de"}), frozenset({"personio"})),
    "softgarden": (frozenset({"softgarden.io", "softgarden.de"}), frozenset({"softgarden"})),
    "teamtailor": (frozenset({"teamtailor.com"}), frozenset({"teamtailor"})),
    "bamboohr": (frozenset({"bamboohr.com"}), frozenset({"bamboohr"})),
    "cornerstone": (frozenset({"cornerstone.com", "csod.com"}), frozenset({"cornerstone", "csod"})),
    "csod": (frozenset({"csod.com", "cornerstone.com"}), frozenset({"csod", "cornerstone"})),
    "phenom": (frozenset({"phenom.com", "phenompeople.com"}), frozenset({"phenom", "phenompeople"})),
    "avature": (frozenset({"avature.net", "avature.com"}), frozenset({"avature"})),
    "brassring": (frozenset({"brassring.com", "kenexa.com"}), frozenset({"brassring"})),
    "jobvite": (frozenset({"jobvite.com"}), frozenset({"jobvite"})),
    "eploy": (frozenset({"eploy.net", "eploy.com"}), frozenset({"eploy"})),
    "traffit": (frozenset({"traffit.com"}), frozenset({"traffit"})),
    "pinpoint": (frozenset({"pinpointhq.com", "pinpoint.com"}), frozenset({"pinpoint", "pinpointhq"})),
    "vincere": (frozenset({"vincere.io"}), frozenset({"vincere"})),
    "werecruit": (frozenset({"werecruit.com", "werecruit.io"}), frozenset({"werecruit"})),
    "hr4you": (frozenset({"hr4you.de", "hr4you.com"}), frozenset({"hr4you"})),
    "inhire": (frozenset({"inhire.io", "inhire.com"}), frozenset({"inhire"})),
    "recruitee": (frozenset({"recruitee.com"}), frozenset({"recruitee"})),
    "workable": (frozenset({"workable.com"}), frozenset({"workable"})),
    "jazzhr": (frozenset({"jazzhr.com", "applytojob.com"}), frozenset({"jazzhr"})),
    "breezy": (frozenset({"breezy.hr"}), frozenset({"breezy"})),
    "rippling": (frozenset({"rippling.com"}), frozenset({"rippling"})),
    "freshteam": (frozenset({"freshteam.com", "freshworks.com"}), frozenset({"freshteam"})),
    "zoho recruit": (frozenset({"zoho.com", "zohorecruit.com", "zohorecruit.eu", "zohorecruit.in"}),
                     frozenset({"zohorecruit", "zoho"})),
    "applicantstack": (frozenset({"applicantstack.com"}), frozenset({"applicantstack"})),
    "jobscore": (frozenset({"jobscore.com"}), frozenset({"jobscore"})),
    "hiringthing": (frozenset({"hiringthing.com"}), frozenset({"hiringthing"})),
    "catsone": (frozenset({"catsone.com"}), frozenset({"catsone"})),
    "crelate": (frozenset({"crelate.com"}), frozenset({"crelate"})),
    "radancy": (frozenset({"radancy.com"}), frozenset({"radancy"})),
    "eightfold": (frozenset({"eightfold.ai", "eightfold.com"}), frozenset({"eightfold"})),
    "paradox": (frozenset({"paradox.ai", "paradox.com", "paradox.nl"}), frozenset({"paradox"})),
    "beamery": (frozenset({"beamery.com"}), frozenset({"beamery"})),
    "comeet": (frozenset({"comeet.com"}), frozenset({"comeet"})),
    "manatal": (frozenset({"manatal.com"}), frozenset({"manatal"})),
    "homerun": (frozenset({"homerun.co", "homerun.com"}), frozenset({"homerun"})),
    "vidcruiter": (frozenset({"vidcruiter.com"}), frozenset({"vidcruiter"})),
    "hirevue": (frozenset({"hirevue.com"}), frozenset({"hirevue"})),
    "icims": (frozenset({"icims.com"}), frozenset({"icims"})),
    "apply": (frozenset({"applydigital.com"}), frozenset({"applydigital"})),
}
_FORNITORI_COMPACT = {
    nome: (
        tuple(sorted(domini)),
        tuple(sorted(re.sub(r"[^a-z0-9]", "", s) for s in basi)),
    )
    for nome, (domini, basi) in _FORNITORI_ATS.items()
}

_PREFIX = re.compile(
    r"^(?:opportunities with|careers at|jobs at|careers with|"
    r"employment opportunities at|job opportunities at|job listings at|"
    r"current openings at|career opportunities at|vacancies at|"
    r"open positions at|stellenangebote bei|jobs bei|karriere bei|"
    r"offres d'emploi chez|emplois chez|posizioni aperte presso|"
    r"vacatures bij|werken bij) +", re.IGNORECASE)
_SUFFIX = re.compile(
    r" +(?:employment opportunities|job opportunities|career opportunities|"
    r"opportunities|careers portal|career portal|job portal|candidate experience site|"
    r"job listings|careers|jobs|job board|career site)$", re.IGNORECASE)
# Niente ^[A-Z]{2,4}[0-9]{3,4}: con IGNORECASE respingeva aziende vere
# (bet365, Life360, WORD360, LRE4762 ApS, Real1884, TV4, IBEW520, ...).
_SPORCO = re.compile(
    r"https?://|/jobboard/|jobboard|"
    r"^tbd[0-9]{4,}|^(?:test|xyz|none)[0-9]|"
    r"(?<![0-9a-zA-Z_])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9a-zA-Z_])")
_SPORCO_POSIX = (
    ".*(https?://|/jobboard/|jobboard).*|"
    "^tbd[0-9]{4,}.*|^(test|xyz|none)[0-9].*|"
    ".*(^|[^0-9a-zA-Z_])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}([^0-9a-zA-Z_]|$).*"
)
# Frasi/slogan da <title> che non sono mai il nome di un datore. Lo spazio e'
# gia' stato normalizzato a ' ': niente \b o \s+ (diversi fra Python e POSIX).
_TITOLO = re.compile(
    r"^(?:täglich aktuelle stellenangebote(?: |$)|"
    r"hallokarriere! recruiting(?: |$)|"
    r"c [0-9]{3,4} [0-9]{6,8} staffpostings(?: |$)|"
    r"welcome,? employees(?: |$)|"
    r"job listings$)")
_TITOLO_POSIX = (
    "^(täglich aktuelle stellenangebote|hallokarriere! recruiting|"
    "c [0-9]{3,4} [0-9]{6,8} staffpostings|welcome,? employees)( |$).*|"
    "^job listings$"
)
_TRIM_CHARS = " \t\r\n\f\v-|–—"
_PATHS = (
    ("company", "name"), ("hiringOrganization", "name"),
    ("_jobposting", "hiringOrganization", "name"), ("employer", "name"),
    ("entreprise", "nom"), ("organization", "name"), ("account", "name"),
)


def _caratteri_rilevanti() -> frozenset[str]:
    letterali = ("".join(_GENERICI) + "".join(_TITOLI_UKG_ICIMS)
                 + "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789täglichaktuelleStellenangebote/f-:jobboardhtps")
    spazi = {c for c in map(chr, range(0x110000)) if c.isspace()}
    return frozenset(letterali) | spazi | frozenset(_TRIM_CHARS)


def _tabella_entita() -> dict[str, str]:
    """Entita' HTML (con ';') che possono cambiare l'esito di `nome_valido`.

    Decodificare solo queste (e mai `&amp;`, irrilevante per la validita')
    garantisce che nessuna sostituzione introduca una nuova `&...`: la singola
    passata regex Python e la catena `replace()` SQL sono identiche per ogni
    input possibile."""
    chars = _caratteri_rilevanti()
    tab = {
        "&" + k: v for k, v in _html_entities.html5.items()
        if k.endswith(";") and all(c in chars for c in v)
    }
    for c in sorted(chars - {"&"}):
        cp = ord(c)
        for tok in (f"&#{cp};", f"&#x{cp:x};", f"&#x{cp:X};",
                    f"&#X{cp:x};", f"&#X{cp:X};"):
            tab[tok] = c
    return tab


_ENTITA_VALIDITA = _tabella_entita()
_RX_ENTITA = re.compile(r"&#(?:[0-9]+|[xX][0-9a-fA-F]+);|&[A-Za-z][A-Za-z0-9]+;")
# Tutti gli spazi Unicode (c.isspace()) diventano ' ': in Postgres \s non
# include gli spazi Unicode, quindi translate() li mappa uno a uno.
_SPAZI_UNICODE = tuple(sorted({c for c in map(chr, range(0x110000)) if c.isspace()}))
# Differenze misurate fra lower() di Postgres (glibc en_US.utf8) e Python 3.12
# sull'intero piano BMP: le allineiamo prima di lower() cosi' coincidono sempre.
_ALIGNA_LOWER = {
    "İ": "i", "Ᲊ": "ᲊ", "\ua7cb": "ɤ", "Ꟍ": "ꟍ", "Ꟛ": "ꟛ", "Ƛ": "ƛ",
}
_TRADUZIONE_SPAZI = str.maketrans({c: " " for c in _SPAZI_UNICODE} | _ALIGNA_LOWER)
_SPAZI_PG = "".join(c for c in _SPAZI_UNICODE if ord(c) > 127)
_DA_LOWER_PG = "".join(_ALIGNA_LOWER)
_A_LOWER_PG = "".join(_ALIGNA_LOWER.values())


def _normalizza(valore) -> str:
    if not isinstance(valore, str):
        return ""
    t = _RX_ENTITA.sub(lambda m: _ENTITA_VALIDITA.get(m.group(0), m.group(0)), valore) \
        if "&" in valore else valore
    t = t.translate(_TRADUZIONE_SPAZI)
    return re.sub(r" +", " ", t).strip(_TRIM_CHARS)


def sql_normalizza_nome(expr: str) -> str:
    """Stessa normalizzazione di `_normalizza` in SQL Postgres puro (nessuna
    funzione custom richiesta sul DB)."""
    unesc = expr
    for tok, val in sorted(_ENTITA_VALIDITA.items(), key=lambda kv: (-len(kv[0]), kv[0])):
        t_sql = tok.replace("'", "''")
        v_sql = " " if val.isspace() else val.replace("'", "''")
        unesc = f"replace({unesc}, '{t_sql}', '{v_sql}')"
    unesc = f"(CASE WHEN strpos({expr}, '&') > 0 THEN {unesc} ELSE {expr} END)"
    if _SPAZI_PG:
        unesc = f"translate({unesc}, '{_SPAZI_PG}', '{' ' * len(_SPAZI_PG)}')"
    unesc = f"translate({unesc}, '{_DA_LOWER_PG}', '{_A_LOWER_PG}')"
    unesc = f"regexp_replace({unesc}, ' +', ' ', 'g')"
    return f"btrim({unesc}, '{_TRIM_CHARS}')"


def e_qid(valore) -> bool:
    return isinstance(valore, str) and bool(QID_RX.fullmatch(valore.strip()))


def _slug_compatto(slug: str | None) -> tuple[str, str, str]:
    if not slug:
        return "", "", ""
    host = slug.split("/", 1)[0].strip().lower().removeprefix("www.")
    primo = re.split(r"[^a-z0-9]+", host, maxsplit=1)[0] if host else ""
    compatto = re.sub(r"[^a-z0-9]", "", slug.lower())
    return host, primo, compatto


def _e_tenant_fornitore(low: str, platform_id: str | None, slug: str | None) -> bool:
    if not slug:
        return True
    info = _FORNITORI_COMPACT.get(low)
    if info is None:
        return True
    if platform_id == "teamtailor" and low == "teamtailor" and slug.lower() == "career":
        return True
    domini, basi = info
    host, primo, compatto = _slug_compatto(slug)
    if any(host == d or host.endswith("." + d) for d in domini):
        return True
    return any(primo == b or compatto == b or re.fullmatch(re.escape(b) + r"[0-9]+", primo)
               for b in basi)


def nome_valido(valore, platform_id: str | None = None, slug: str | None = None) -> bool:
    """True se il nome e' utilizzabile come datore (non vuoto, non QID, non
    segnaposto/titolo di pagina). Non modifica il valore."""
    n = _normalizza(valore)
    if not n or e_qid(n):
        return False
    low = n.lower()
    if low in _GENERICI or _TITOLO.match(low) or _SPORCO.search(low):
        return False
    if platform_id in _PIATTAFORME_UKG_ICIMS and low in _TITOLI_UKG_ICIMS:
        return False
    return _e_tenant_fornitore(low, platform_id, slug)


def _sql_e_tenant_fornitore(low: str, platform_expr: str | None, slug_expr: str | None) -> str:
    if slug_expr is None:
        return "TRUE"
    no_slug = f"({slug_expr} IS NULL OR btrim({slug_expr}) = '')"
    rami = []
    host = f"lower(regexp_replace(split_part({slug_expr}, '/', 1), '^www\\.', ''))"
    primo = f"split_part({host}, '.', 1)"
    compatto = f"regexp_replace(lower({slug_expr}), '[^a-z0-9]', '', 'g')"
    for nome, (domini, basi) in sorted(_FORNITORI_COMPACT.items()):
        cond_dom = " OR ".join(
            f"({host} = '{d}' OR right({host}, {len(d) + 1}) = '.{d}')" for d in domini)
        cond_slug = " OR ".join(
            f"({primo} = '{b}' OR {compatto} = '{b}' OR {primo} ~ '^{b}[0-9]+$')"
            for b in basi if b)
        extra = ""
        if nome == "teamtailor" and platform_expr:
            extra = (f" OR ({platform_expr} IS NOT DISTINCT FROM 'teamtailor'"
                     f" AND lower({slug_expr}) = 'career')")
        rami.append(f"WHEN {low} = '{nome}' THEN ({cond_dom} OR {cond_slug}{extra})")
    return f"({no_slug} OR (CASE {' '.join(rami)} ELSE TRUE END))"


def sql_nome_valido(expr: str, platform_expr: str | None = None,
                    slug_expr: str | None = None) -> str:
    """Predicato SQL Postgres equivalente a `nome_valido(expr, platform_id, slug)`
    per la parita' fra scrittura, export SQL e percorso Python.
    `_norm` valuta la normalizzazione una sola volta per candidato."""
    norm = sql_normalizza_nome(expr)
    generici = ", ".join("'" + g.replace("'", "''") + "'" for g in sorted(_GENERICI))
    cond = (f"({expr} IS NOT NULL AND _n.n <> '' "
            f"AND _n.n !~ '{_QID_POSIX}' "
            f"AND lower(_n.n) NOT IN ({generici}) "
            f"AND lower(_n.n) !~ '{_TITOLO_POSIX}' "
            f"AND lower(_n.n) !~ '{_SPORCO_POSIX}'")
    if platform_expr is not None:
        titoli = ", ".join(f"'{t}'" for t in sorted(_TITOLI_UKG_ICIMS))
        piattaforme = ", ".join(f"'{p}'" for p in sorted(_PIATTAFORME_UKG_ICIMS))
        cond += (f" AND ({platform_expr} IS NULL OR {platform_expr} NOT IN ({piattaforme})"
                 f" OR lower(_n.n) NOT IN ({titoli}))")
    cond += f" AND {_sql_e_tenant_fornitore('lower(_n.n)', platform_expr, slug_expr)})"
    return f"(EXISTS (SELECT 1 FROM (SELECT {norm} AS n OFFSET 0) AS _n WHERE {cond}))"


def pulisci(nome, platform_id: str | None = None, slug: str | None = None) -> str | None:
    if not isinstance(nome, str):
        return None
    n = _html.unescape(_normalizza(nome)).translate(_TRADUZIONE_SPAZI)
    n = re.sub(r" +", " ", n).strip(_TRIM_CHARS)
    if not nome_valido(n, platform_id, slug):
        return None
    n = _PREFIX.sub("", n)
    n = _SUFFIX.sub("", n).strip()
    if not nome_valido(n, platform_id, slug):
        return None
    return n


def nomi_da_raw(raw, platform_id: str | None = None, slug: str | None = None) -> list[str]:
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
    puliti = [pulisci(v, platform_id, slug) for v in valori]
    return list(dict.fromkeys(n for n in puliti if n))


def nome_unico(raws, platform_id: str | None = None, slug: str | None = None) -> str | None:
    nomi = {n.casefold(): n for raw in raws for n in nomi_da_raw(raw, platform_id, slug)}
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


def nome_da_html(html: str, platform_id: str | None = None,
                 slug: str | None = None) -> str | None:
    for tag in re.findall(r"<meta[^>]+og:site_name[^>]*>", html, re.IGNORECASE):
        contenuto = re.search(r"content\s*=\s*\"([^\"]+)\"", tag, re.IGNORECASE)
        if not contenuto:
            contenuto = re.search(r"content\s*=\s*'([^']+)'", tag, re.IGNORECASE)
        if contenuto:
            nome = pulisci(contenuto.group(1), platform_id, slug)
            if nome:
                return nome
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if not title:
        return None
    testo = _html.unescape(re.sub(r"<[^>]+>", " ", title.group(1)))
    for candidato in re.split(r"\s+[|–—]\s+|\s+-\s+", testo):
        nome = pulisci(candidato, platform_id, slug)
        if nome:
            return nome
    return None
