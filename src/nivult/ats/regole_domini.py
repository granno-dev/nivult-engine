"""Regole di coerenza dominio↔tenant S1 e S2, una funzione condivisa.

Nate dalla rilettura del campione Z1 (17/12/2026, audit domini): due modi
in cui un dominio «verificato» resta sbagliato, che i segnali meccanici
(L/V/R) non vedono.

S1 — slug incoerente riconducibile a un'altra azienda: lo slug del tenant
non somiglia né al nome Golden né al dominio, ma il sito è di un'altra
azienda nota (caso CXense: golden CXense, tenant piano.bamboohr.com, sito
cxense.com che ora è Piano) oppure lo slug È l'altro nome (Stoxx Limited
con tenant issgovernance = ISS). Uno slug siglato riconducibile all'azienda
STESSA non scatta: biibhr per Biogen (ticker BIIB), vfc per VF Corporation,
lbwl per Lansing Board of Water & Light.

S2 — portale di annunci: il dominio (o il titolo del sito) è da portale di
annunci — emploi, stellen-, karriere, vacatures, «offres d'emploi»… — e il
nome dell'azienda non c'è: il dominio non dice l'azienda, dice il mestiere
(caso VO RH con emploi-chauffeur.fr). Un dominio che porta il nome resta
dentro: careers-mgocpa → mgocpa.com.

La funzione ritorna il codice della regola scattata o None se il candidato
è ammesso. Chi la chiama decide la conseguenza (Zona 2, segnalazione
source_type, scarto): qui c'è solo il giudizio, non la pena.
"""
from __future__ import annotations

import difflib
import re

# Slug di tenant che sono NOMI DI UN'ALTRA AZIENDA, letti a mano negli audit
# (slug → azienda a cui riconducono). Aggiungere solo con un caso verificato.
SLUG_ALTRA_AZIENDA: dict[str, str] = {
    "piano": "Piano Software (ex CXense)",
    "issgovernance": "ISS",
}

# Stems che in un'etichetta di dominio gridano «portale di annunci».
_STEM_PORTALE = (
    "emploi", "stellen", "karriere", "vacature", "vacanc", "hiring",
    "annunci", "lavoro", "career", "job",
)

# Titoli da bacheca: offerte di PIU' datori, non della società del dominio.
_RX_TITOLO_PORTALE = re.compile(
    r"\b(offres? d\s?'?\s?emploi|offerte di lavoro|stellenangebote|"
    r"stellenanzeigen|vacatures?|job board|bacheca (di )?annunci)\b",
    re.IGNORECASE)


def _nudo(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _etichette(dominio: str | None) -> list[str]:
    """Le etichette alfanumeriche dell'host, TLD e prefissi carriera esclusi."""
    d = (dominio or "").lower().removeprefix("www.")
    parti = [p for p in d.split(".") if p]
    if len(parti) >= 2:
        parti = parti[:-1]                       # via il TLD
        if parti and parti[0] in (
                "careers", "career", "jobs", "job", "karriere", "stellen",
                "work", "talent", "join", "recruiting", "hr", "empleo",
                "emploi", "lavoro", "vacatures", "vacancies", "bewerbung"):
            parti = parti[1:]                    # careers.axpo.com -> axpo
    return [re.sub(r"[^a-z0-9]", "", p) for p in parti if p]


def _somiglia(a: str, b: str) -> bool:
    """Due forme nude si riconducono l'una all'altra? Contenimento o quasi."""
    if not a or not b or len(a) < 3:
        return False
    if a in b or b in a:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.80


def _slug_coerente(slug: str, nome: str, dominio: str) -> bool:
    """Lo slug si riconduce al nome Golden o al dominio (o a entrambi)?"""
    if not slug:
        return True                        # senza slug non si giudica S1
    for altra in [_nudo(nome), *_etichette(dominio), _nudo(dominio)]:
        if _somiglia(slug, altra):
            return True
    return False


def regole_s1_s2(nome: str | None, slug: str | None, dominio: str | None,
                 titolo: str | None = None) -> str | None:
    """Ritorna 'slug_altro' (S1), 'portale_annunci' (S2) o None (ammesso)."""
    slug_n, nome_n = _nudo(slug), _nudo(nome)
    etichette = _etichette(dominio)

    # S1 — slug incoerente riconducibile a un'altra azienda
    if slug_n and not _slug_coerente(slug_n, nome or "", dominio or ""):
        if slug_n in SLUG_ALTRA_AZIENDA:
            return "slug_altro"
        # il sito si presenta con il nome dello slug, non con quello golden
        titolo_n = _nudo(titolo)
        if titolo_n and len(slug_n) >= 4 \
                and slug_n in titolo_n and nome_n not in titolo_n:
            return "slug_altro"

    # S2 — dominio/titolo da portale di annunci, senza il nome dell'azienda
    if etichette and nome_n \
            and any(e.startswith(st) for e in etichette for st in _STEM_PORTALE) \
            and all(not _somiglia(nome_n, e) for e in etichette):
        return "portale_annunci"
    if titolo and _RX_TITOLO_PORTALE.search(titolo) \
            and (not nome_n or nome_n not in _nudo(titolo)):
        return "portale_annunci"
    return None
