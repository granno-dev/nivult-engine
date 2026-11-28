"""Il testo dell'annuncio, DOVUNQUE l'adapter l'abbia messo.

Ogni ATS chiama la descrizione a modo suo e gli adapter l'hanno conservata
con il nome della fonte: Greenhouse `content`, Ashby `descriptionHtml` /
`descriptionPlain`, Zoho `Job_Description`, Workday `jobDescription`,
Teamtailor `body`. Il 08/09/2026 il demone di v1 e l'estrattore del
dataset leggevano solo `description`: 162.000 offerte Greenhouse e
64.000 Ashby risultavano «senza testo» e restavano fuori da tutto, mentre
il testo c'era. Da qui in poi il testo si legge SOLO passando da qui.
"""
from __future__ import annotations

import re

# ── il JSON-LD JobPosting dalla pagina: UN estrattore solo ────────────
# Fino al 22/09/2026 ce n'erano due divergenti (arricchisci._estrai_jsonld
# e descrizioni._jobposting): quello di arricchisci non apriva le LISTE
# [{...}] e eploy e' rimasta senza testo per settimane. Chi cerca un
# JobPosting passa da qui.
_LD_RX = re.compile(r'<script[^>]*ld\+json[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)


def jobposting_da_html(pagina: str) -> dict | None:
    """Il primo blocco ld+json di tipo JobPosting, o None. Apre anche le
    liste ([{...}]) e i blocchi malformati non fermano la ricerca."""
    import json as _json
    for m in _LD_RX.finditer(pagina or ""):
        try:
            d = _json.loads(m.group(1).strip())
        except _json.JSONDecodeError:
            continue
        if isinstance(d, list):
            d = next((x for x in d if isinstance(x, dict)
                      and x.get("@type") == "JobPosting"), None)
        if isinstance(d, dict) and d.get("@type") == "JobPosting":
            return d
    return None


CHIAVI = ('description', 'content', 'descriptionHtml', 'descriptionPlain', 'externalDescription', 'jobDescription', 'job_description', 'Job_Description', 'body', 'content_html', 'description_html', 'descriptionBody', 'text')

# per le query SQL: il PRIMO campo con almeno 80 caratteri. Non COALESCE:
# COALESCE si ferma su una stringa vuota (Zoho ha description='' e il testo
# in Job_Description), e 11.774 offerte con il testo risultavano senza.
SQL_TESTO = "(SELECT v FROM unnest(ARRAY[raw->>'description', raw->>'content', raw->>'descriptionHtml', raw->>'descriptionPlain', raw->>'externalDescription', raw->>'jobDescription', raw->>'job_description', raw->>'Job_Description', raw->>'body', raw->>'content_html', raw->>'description_html', raw->>'descriptionBody', raw->>'text', raw->'_jobposting'->>'description', raw->>'ShortDescriptionStr']) v WHERE length(v) >= 80 LIMIT 1)"
SQL_HA_TESTO = f"({SQL_TESTO}) IS NOT NULL"


def descrizione(raw: dict | None, massimo: int = 30000) -> str:
    """Il primo campo di testo non vuoto, con i tag HTML tolti."""
    if not isinstance(raw, dict):
        return ""
    candidati = [raw.get(k) for k in CHIAVI] + [(raw.get("_jobposting") or {}).get("description") if isinstance(raw.get("_jobposting"), dict) else None,
                                               raw.get("ShortDescriptionStr")]
    for v in candidati:
        if isinstance(v, str) and len(v) >= 80:
            return re.sub(r"<[^>]+>", " ", v)[:massimo]
    return ""


# ── testo PULITO, per chi lo vende ──────────────────────────────────
# Misurato il 21/09/2026 su un campione dell'1% delle attive: TUTTE le
# 200k offerte Greenhouse hanno il testo con le entita' HTML codificate
# («&lt;div class=&quot;...»; 35k codificate due volte), e SmartRecruiters,
# Workday, iCIMS, Workable, Lever, Ashby lo hanno con i tag dentro. Il
# compratore vuole testo, non markup: da qui passa la descrizione esportata.
_BLOCCHI_RX = re.compile(r"<(script|style|noscript)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_A_CAPO_RX = re.compile(r"<\s*(/?)(p|div|br|li|ul|ol|h[1-6]|tr|table|section|article|header|footer|blockquote|pre)\b[^>]*>", re.IGNORECASE)
_TAG_RX = re.compile(r"</?[a-z][^>]*>", re.IGNORECASE)
_TAG_ESACAPATI = r"p|div|br|ul|ol|li|span|strong|b|em|i|h[1-6]|a|table|tr|td|script|style"
_ESCAPED_TAG_RX = re.compile(
    rf"&(?:amp;)?lt;\s*/?\s*(?:{_TAG_ESACAPATI})(?=[\s/]|&(?:amp;)?gt;)",
    re.IGNORECASE,
)
_LT_TESTO_RX = re.compile(
    r"(&lt;(?!\s*/?\s*[a-z][a-z0-9]*(?=[\s/]|&gt;)))",
    re.IGNORECASE,
)
_ASCII_PURO_RX = re.compile(r"^[\x20-\x7e\n\t]*$")
_LI_RX = re.compile(r"<\s*li\b[^>]*>", re.IGNORECASE)
_LI_FINE_RX = re.compile(r"<\s*/li\s*>", re.IGNORECASE)


def _senza_html(t: str) -> str:
    t = _BLOCCHI_RX.sub(" ", t)
    t = _LI_RX.sub("\n- ", t)
    t = _LI_FINE_RX.sub("", t)
    t = _A_CAPO_RX.sub("\n", t)
    return _TAG_RX.sub(" ", t)


def _fuori_lt_testo(t: str, funzione) -> str:
    pezzi = _LT_TESTO_RX.split(t)
    return "".join(pezzo if i % 2 else funzione(pezzo) for i, pezzo in enumerate(pezzi))


def pulito(v, massimo: int | None = None) -> str:
    """HTML (anche codificato una o due volte) -> testo piano con gli a capo
    dei blocchi. Nessun taglio se `massimo` e' None: la regola della casa e'
    che l'annuncio non si accorcia."""
    import html as _html
    import unicodedata as _unicode

    if not isinstance(v, str) or not v:
        return ""
    t = v
    for _ in range(2):
        if not _ESCAPED_TAG_RX.search(t):
            break
        t = _fuori_lt_testo(t, _html.unescape)
    t = _senza_html(t)
    if "&" in t or not _ASCII_PURO_RX.fullmatch(t):
        from ftfy import fix_text

        t = _fuori_lt_testo(
            t,
            lambda pezzo: fix_text(
                pezzo,
                unescape_html=True,
                normalization="NFC",
                fix_character_width=False,
            ),
        )
        t = _senza_html(t)
    t = "".join(
        c if c in "\n\t" or _unicode.category(c) not in {"Cc", "Cf", "Cs"} else ""
        for c in t
    ).replace("\xa0", " ")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    from .pii import redact_pii
    t = redact_pii(t)
    return t[:massimo] if massimo else t


# ── la prova lessicale dello stage ──────────────────────────────────
# Misurato il 21/09/2026: 72k offerte attive con contratto «internship», 30k
# senza NESSUNA parola da stage nel titolo, e fra loro «Senior Alliance
# Manager», «Head of Global Product Quality», «Psychiater». Un annuncio di
# stage lo dice, in qualunque lingua: se non lo dice, l'etichetta non e'
# una lettura, e' un'invenzione del modello. Usata dal demone v1 (prima di
# scrivere) e dalla riparazione del 22/09.
_STAGE_RX = re.compile(
    r"(?<![a-zÀ-ɏ])(intern|interns|internship|internships|stagiaire|stagiaires|stagista|stagisti|stageurs?|"
    r"tirocin\w*|praktik\w*|werkstudent\w*|working student|trainee|traineeship|est[aá]gio|estagi[aá]ri[oa]|"
    r"pr[aá]cticas|becari[oa]|beca|pasant[ií]a|pasante|alternance|alternant[es]?|apprenti[es]?|apprentissage|"
    r"apprentice|apprenticeship|apprendist\w*|azubi|ausbildung|auszubildende[rn]?|lehrling|lehrstelle|"
    r"leerling|stageplaats|stagiaire?|harjoittelija|harjoittelu|praktikplats|l[æe]rling|"
    r"graduate program(me)?|summer analyst|co-op|thesis|tesi di laurea|tfg|tfm|duales? studium|dual student)"
    r"(?![a-zÀ-ɏ])", re.IGNORECASE)
# «stage» vuol dire stage solo dove la lingua lo dice (fr, nl, it): in
# inglese e' «early stage», «stage 2», «backstage»
_STAGE_LINGUA_RX = re.compile(r"(?<![a-z])stages?(?![a-z])", re.IGNORECASE)
_STAGE_CJK_RX = re.compile(r"实习|インターン|인턴")


def evidenza_stage(titolo: str | None, testo: str | None, lang: str | None = None) -> bool:
    """C'e' una parola che dica stage/tirocinio/apprendistato? Nel titolo ne
    basta una; nel testo ne servono due, perche' «we also offer internships»
    in un annuncio da senior non fa di quell'annuncio uno stage."""
    def conta(pezzo: str) -> int:
        n = len(_STAGE_RX.findall(pezzo)) + len(_STAGE_CJK_RX.findall(pezzo))
        if (lang or "") in ("fr", "nl", "it"):
            n += len(_STAGE_LINGUA_RX.findall(pezzo))
        return n
    if titolo and conta(titolo) >= 1:
        return True
    return bool(testo) and conta(testo) >= 2
