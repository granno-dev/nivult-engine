from __future__ import annotations

import html as _html
import html.entities as _html_entities
import re
from urllib.parse import urlsplit

# Wikidata QID: forma decisa da Giuseppe `^Q[0-9]{4,}$` (Q42 e Q123 sono datori
# veri e restano ammessi; Q1234 no).
QID_RX = re.compile(r"^Q[0-9]{4,}$")
_QID_POSIX = "^Q[0-9]{4,}$"

# Solo titoli di portale, etichette UI e segnaposto che non sono MAI il nome
# di un datore. I fornitori ATS (Workday, Greenhouse, Ashby, UKG, ...) e i nomi
# ambigui (Current, Lavoro, Apply) stanno fuori: sono aziende vere che assumono.
_GENERICI = frozenset({
    "retail stores opportunities", "external careers", "current openings",
    "job opportunities", "careers", "employment opportunities", "opportunities",
    "jobs", "job board", "career site", "work with us", "join us",
    "job search", "search jobs",
    "job openings", "open positions", "current positions", "apply now",
    "welcome, employees", "welcome employees",
    "confidential", "confidential company", "confidential employer",
    "confidential careers", "confidential wisintl", "undisclosed", "n/a",
    "none", "null", "unknown",
    "external", "internal careers", "recruiting", "recruitment",
    "careers home", "jobs home", "job listings", "job list",
    "all jobs", "view jobs", "see jobs", "browse jobs", "find jobs", "find a job",
    "career opportunities", "oracle careers", "oracle recruiting",
    "karriere", "stellenangebote", "aktuelle stellenangebote", "offene stellen",
    "offene stellenangebote", "karriereportal", "jobbörse", "stellenbörse",
    "internationale einstiegsmöglichkeiten", "einstiegsmöglichkeiten",
    "unsere stellenangebote", "jobsuche", "stellenportal", "bewerben",
    "jetzt bewerben", "emploi", "emplois", "offres d'emploi", "offres d’emploi",
    "nos offres", "nos offres d'emploi", "recrutement", "carrières",
    "espace carrière", "portail carrière", "postuler", "lavora con noi",
    "posizioni aperte", "offerte di lavoro",
    "annunci di lavoro", "candidati", "candidatura", "portale carriere",
    "opportunità di lavoro", "empleo", "empleos", "ofertas de empleo",
    "ofertas de trabajo", "trabaja con nosotros", "carreras",
    "portal de empleo", "vacatures", "vacature", "carrière", "banen",
    "solliciteren", "oferty pracy", "práce", "jobb",
    "lediga jobb", "stillinger", "ledige stillinger", "työpaikat",
    "avoimet työpaikat", "أي وظيفة",
})

# Generici ambigui: segnaposto solo con un contesto di piattaforma (account
# ATS). Senza contesto (registri, PDL, Wikidata) «Home», «Internal», «NA»
# possono essere ragioni sociali e restano validi.
_GENERICI_AMBIGUI = frozenset({"home", "internal", "na"})
# Titoli di portale e parole nude che possono essere un marchio vero: sono
# segnaposto SOLO se l'account sta su un dominio ATS condiviso (icims, ukg,
# greenhouse, smartrecruiters, rippling, ...) e non e' l'account del vendor
# stesso. Su domini propri dei datori non si svuota nulla.
_CONTESTUALI = frozenset({
    "portal", "careers portal", "career portal", "job portal", "jobs portal",
    "icims careers portal", "candidate experience site", "candidate experience",
    "my job search", "praca", "kariera", "carriere", "trabajo", "hiring",
    "application",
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
}
_FORNITORI_COMPACT = {
    nome: (
        tuple(sorted(domini)),
        tuple(sorted(re.sub(r"[^a-z0-9]", "", s) for s in basi)),
    )
    for nome, (domini, basi) in _FORNITORI_ATS.items()
}

_DOMINI_OSPITANTI = tuple(sorted(
    {d for ds, _b in _FORNITORI_ATS.values() for d in ds} | {"myworkdayjobs.com", "myworkdaysite.com"},
    key=len, reverse=True))

_PIATT_CHIAVE: dict[str, str] = {}
for _k, (_dom, _basi) in _FORNITORI_COMPACT.items():
    _PIATT_CHIAVE[re.sub(r"[^a-z0-9]", "", _k)] = _k
    for _b in _basi:
        _PIATT_CHIAVE.setdefault(_b, _k)
_PIATTAFORME_CONDIVISE = frozenset(_PIATT_CHIAVE)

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
# Frasi/slogan da <title> che non sono mai il nome di un datore. Lo spazio e'
# gia' stato normalizzato a ' ': niente \b o \s+ (diversi fra Python e POSIX).
_TITOLO = re.compile(
    r"^(?:täglich aktuelle stellenangebote(?: |$)|"
    r"hallokarriere! recruiting(?: |$)|"
    r"c [0-9]{3,4} [0-9]{6,8} staffpostings(?: |$)|"
    r"welcome,? employees(?: |$)|"
    r"job listings$)")
_TRIM_CHARS = " \t\r\n\f\v-|–—"
_PATHS = (
    ("company", "name"), ("hiringOrganization", "name"),
    ("_jobposting", "hiringOrganization", "name"), ("employer", "name"),
    ("entreprise", "nom"), ("organization", "name"), ("account", "name"),
)


def _caratteri_rilevanti() -> frozenset[str]:
    letterali = ("".join(_GENERICI) + "".join(_TITOLI_UKG_ICIMS)
                 + "".join(_CONTESTUALI) + "".join(_FORNITORI_ATS)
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
_TRADUZIONE_SPAZI = str.maketrans({c: " " for c in _SPAZI_UNICODE})


def _normalizza(valore) -> str:
    if not isinstance(valore, str):
        return ""
    t = _RX_ENTITA.sub(lambda m: _ENTITA_VALIDITA.get(m.group(0), m.group(0)), valore) \
        if "&" in valore else valore
    t = t.translate(_TRADUZIONE_SPAZI)
    return re.sub(r" +", " ", t).strip(_TRIM_CHARS)


def e_qid(valore) -> bool:
    return isinstance(valore, str) and bool(QID_RX.fullmatch(valore.strip()))


def _senza_slug(slug: str | None) -> bool:
    return not slug or not slug.strip(" ")


def _host_slug(slug: str) -> str:
    # lower PRIMA di togliere «www.»: come `lower(btrim(...))` in SQL.
    return slug.split("/", 1)[0].strip(" ").lower().removeprefix("www.")


def _slug_di_vendor(chiave: str, slug: str) -> bool:
    """True se lo slug e' un account del vendor `chiave` (dominio suo o un
    token dell'host uguale a una sua base, con cifre finali ammesse)."""
    domini, basi = _FORNITORI_COMPACT[chiave]
    host = _host_slug(slug)
    if any(host == d or host.endswith("." + d) for d in domini):
        return True
    token = [t for t in re.split(r"[^a-z0-9]+", host) if t]
    if "".join(token) in basi:
        return True
    return any(re.fullmatch(re.escape(b) + r"[0-9]*", t) for t in token for b in basi)


def _piattaforma_condivisa(platform_id: str | None) -> bool:
    return bool(platform_id) and re.sub(
        r"[^a-z0-9]", "", platform_id.lower()) in _PIATTAFORME_CONDIVISE


def _e_tenant_fornitore(low: str, platform_id: str | None, slug: str | None) -> bool:
    if _senza_slug(slug) or low not in _FORNITORI_COMPACT:
        return True
    # Solo una piattaforma ATS condivisa puo' far diventare segnaposto il nome
    # di un fornitore: su jsonld, niceboard, francetravail, nav,
    # arbetsformedlingen, agenzie e simili (datori diversi) e' un datore vero.
    if not _piattaforma_condivisa(platform_id):
        return True
    if platform_id == "teamtailor" and low == "teamtailor" and slug.lower() == "career":
        return True
    return _slug_di_vendor(low, slug)


def _e_portale_segnaposto(low: str, platform_id: str | None, slug: str | None) -> bool:
    """Titolo di portale/parola nuda su un dominio ATS condiviso che non e'
    l'account del vendor: segnaposto. Altrove resta valido."""
    if low not in _CONTESTUALI or not platform_id or _senza_slug(slug):
        return False
    chiave = _PIATT_CHIAVE.get(re.sub(r"[^a-z0-9]", "", platform_id.lower()))
    return chiave is not None and not _slug_di_vendor(chiave, slug)


def nome_valido(valore, platform_id: str | None = None, slug: str | None = None) -> bool:
    """True se il nome e' utilizzabile come datore (non vuoto, non QID, non
    segnaposto/titolo di pagina). Non modifica il valore."""
    n = _normalizza(valore)
    if not n or e_qid(n):
        return False
    low = n.lower()
    if low in _GENERICI or _TITOLO.match(low) or _SPORCO.search(low):
        return False
    if platform_id and low in _GENERICI_AMBIGUI:
        return False
    # Una parola sola (titolo di portale o nome di fornitore) contenuta nello
    # slug dell'account e' il datore stesso: «Portal» su greenhouse/portalbiotech,
    # «Pinpoint» su lever/pinpointpharma.
    # Non per i titoli UKG/iCIMS («Career» sta in ogni «careers-acme»).
    if low not in _TITOLI_UKG_ICIMS and _nello_slug(low, slug):
        return True
    if platform_id in _PIATTAFORME_UKG_ICIMS and low in _TITOLI_UKG_ICIMS:
        return False
    if _e_portale_segnaposto(low, platform_id, slug):
        return False
    return _e_tenant_fornitore(low, platform_id, slug)


def _nello_slug(low: str, slug: str | None) -> bool:
    if _senza_slug(slug) or " " in low:
        return False
    k = re.sub(r"[^a-z0-9]", "", low)
    # Il dominio che ospita l'account (myworkdayjobs.com, greenhouse.io, ...)
    # non e' il datore: «Workday» non e' nello slug di acme.wd1.myworkdayjobs.com.
    s = slug.lower()
    for d in _DOMINI_OSPITANTI:
        s = s.replace(d, "")
    return len(k) >= 3 and k in re.sub(r"[^a-z0-9]", "", s)


def nome_sql_permissivo(valore) -> bool:
    """Specchio Python ESATTO di `sql_nome_valido(col)` senza contesto: serve
    a scegliere il candidato come fa `COMPANY_SQL` (export veloce)."""
    if not isinstance(valore, str):
        return False
    b = valore.strip(" ")
    low = b.lower()
    return bool(b) and not QID_RX.fullmatch(b) and low not in _GENERICI_SQL \
        and "http://" not in low and "https://" not in low and "jobboard" not in low


def _py_e_vendor(slug: str) -> bool:
    """Specchio di `_sql_e_vendor`."""
    host = re.sub(r"^www\.", "", slug.split("/", 1)[0].strip(" ").lower())
    basi = sorted({b for _, (_d, bs) in _FORNITORI_COMPACT.items() for b in bs})
    domini = sorted({d for _, (ds, _b) in _FORNITORI_COMPACT.items() for d in ds})
    return bool(re.search("(^|[^a-z0-9])(" + "|".join(basi) + ")[0-9]*([^a-z0-9]|$)", host)
                or re.search(r"(^|\.)(" + "|".join(re.escape(d) for d in domini) + ")$", host)
                or re.sub(r"[^a-z0-9]", "", host) in basi)


def nome_candidato(valore, platform_id: str | None, slug: str | None) -> bool:
    """Specchio Python ESATTO di `sql_nome_valido(col, platform, slug)`: la
    scelta del candidato di `COMPANY_SQL` (export classico, vivo) e
    dell'export veloce. Un segnaposto («iCIMS Careers Portal», «Internal»)
    non copre il nome valido della colonna successiva."""
    if not isinstance(valore, str):
        return False
    b = valore.strip(" ")
    low = b.lower()
    if not b or QID_RX.fullmatch(b) or (low in _GENERICI_SQL and low not in _GENERICI_AMBIGUI) \
            or "http://" in low or "https://" in low or "jobboard" in low:
        return False
    if platform_id is None:
        return True
    if low in _GENERICI_AMBIGUI:
        return False
    nello_t = slug is not None and low in slug.lower()
    if platform_id in _PIATTAFORME_UKG_ICIMS and low in _TITOLI_UKG_ICIMS and not nello_t:
        return False
    condivisa = platform_id.strip(" ").lower() in _PIATTAFORME_CONDIVISE
    if condivisa and (low in _CONTESTUALI or low in _FORNITORI_COMPACT):
        if slug is None or not slug.strip(" "):
            return True
        k = re.sub(r"[^a-z0-9]", "", low)
        if _py_e_vendor(slug) or k in re.sub(r"[^a-z0-9]", "", slug.lower()):
            return True
        return low not in _CONTESTUALI and slug.strip(" ").lower() == "career"
    return True


def nome_uscita(valore, platform_id: str | None, slug: str | None):
    """UNICA regola in uscita (export classico, export veloce, API vivo): il
    candidato scelto dal SQL passa il giudizio completo col contesto
    dell'account; se non lo passa la riga esce col nome vuoto, non sparisce."""
    return valore if nome_valido(valore, platform_id, slug) else None


# Sottoinsieme breve dei generici globali per il SQL: ogni voce e' anche in
# `_GENERICI` (Python piu' severo, SQL piu' permissivo: il SQL non nasconde mai
# un nome che Python accetta). La normalizzazione pesante vive solo in Python.
_GENERICI_SQL = (
    "careers", "jobs", "job board", "career site", "home", "external careers",
    "current openings", "job opportunities", "employment opportunities",
    "opportunities", "undisclosed", "n/a", "none", "null", "unknown",
    "confidential", "confidential company", "confidential employer",
    "confidential careers", "external",
)
for _g in _GENERICI_SQL:
    assert _g in _GENERICI | _GENERICI_AMBIGUI, _g


def _sql_lista(valori) -> str:
    return ", ".join("'" + v.replace("'", "''") + "'" for v in sorted(valori))


def _sql_e_vendor(slug_expr: str) -> str:
    """Slug con un token/dominio/base di QUALUNQUE vendor (piu' largo del
    controllo Python, che guarda il vendor specifico). Solo nei rami rari."""
    host = f"regexp_replace(lower(btrim(split_part({slug_expr}, '/', 1))), '^www\\.', '')"
    basi = sorted({b for _, (_d, bs) in _FORNITORI_COMPACT.items() for b in bs})
    domini = sorted({d for _, (ds, _b) in _FORNITORI_COMPACT.items() for d in ds})
    rx_basi = "|".join(basi)
    rx_dom = "|".join(re.escape(d) for d in domini)
    return (f"({host} ~ '(^|[^a-z0-9])({rx_basi})[0-9]*([^a-z0-9]|$)'"
            f" OR {host} ~ '(^|\\.)({rx_dom})$'"
            f" OR regexp_replace({host}, '[^a-z0-9]', '', 'g') IN ({_sql_lista(basi)}))")


def sql_nome_valido(expr: str, platform_expr: str | None = None,
                    slug_expr: str | None = None) -> str:
    """Predicato SQL leggero: QID + lista breve su `lower(btrim(...))`, piu'
    (con contesto) i soli rami rari dei titoli di portale e dei nomi di
    fornitore. SQL e' sempre PIU' PERMISSIVO di `nome_valido`: la validazione
    completa (entita', spazi Unicode, UUID, titoli) sta solo in Python."""
    b = f"btrim({expr})"
    low = f"lower({b})"
    cond = [f"{expr} IS NOT NULL", f"{b} <> ''", f"{b} !~ '{_QID_POSIX}'",
            # Con contesto «Home»/«Internal»/«NA» li decide il ramo ambiguo sotto
            # (NULL = valido): mai NULL e mai piu' severo di Python.
            f"{low} NOT IN ({_sql_lista(_GENERICI_SQL if platform_expr is None else tuple(g for g in _GENERICI_SQL if g not in _GENERICI_AMBIGUI))})",
            f"position('http://' in {low}) = 0", f"position('https://' in {low}) = 0",
            f"position('jobboard' in {low}) = 0"]
    if platform_expr is not None:
        titoli = _sql_lista(_TITOLI_UKG_ICIMS)
        piattaforme = _sql_lista(_PIATTAFORME_UKG_ICIMS)
        nello_t = ("" if slug_expr is None else
                   f" OR ({slug_expr} IS NOT NULL AND position({low} in lower({slug_expr})) > 0)")
        cond.append(f"({platform_expr} IS NULL OR {platform_expr} NOT IN ({piattaforme})"
                    f" OR {low} NOT IN ({titoli}){nello_t})")
    if platform_expr is not None:
        cond.append(f"({platform_expr} IS NULL OR {low} NOT IN ({_sql_lista(_GENERICI_AMBIGUI)}))")
    if platform_expr is not None and slug_expr is not None:
        no_slug = f"({slug_expr} IS NULL OR btrim({slug_expr}) = '')"
        nello = (f"({slug_expr} IS NOT NULL AND position(regexp_replace({low}, '[^a-z0-9]', '', 'g')"
                 f" in regexp_replace(lower({slug_expr}), '[^a-z0-9]', '', 'g')) > 0)")
        vendor = _sql_e_vendor(slug_expr)
        cond.append(
            f"(CASE WHEN {low} IN ({_sql_lista(_CONTESTUALI)})"
            f" AND lower(btrim({platform_expr})) IN ({_sql_lista(_PIATTAFORME_CONDIVISE)})"
            f" THEN ({no_slug} OR {vendor} OR {nello}) ELSE TRUE END)")
        cond.append(
            f"(CASE WHEN {low} IN ({_sql_lista(_FORNITORI_COMPACT)})"
            f" AND lower(btrim({platform_expr})) IN ({_sql_lista(_PIATTAFORME_CONDIVISE)})"
            f" THEN ({no_slug} OR {vendor} OR {nello} OR lower(btrim({slug_expr})) = 'career')"
            f" ELSE TRUE END)")
    return "(" + " AND ".join(cond) + ")"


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
