"""Estrazione dei salari: da 0% a feature da grande player.

Migliaia di offerte portano il salario nel `raw` (breezy come stringa
«$20 – $22 / hour», lever come `salaryRange` strutturato) ma le colonne
salary_min/max/currency non venivano mai popolate. Qui le riempiamo:
prima le forme strutturate, poi il parser di stringhe (valute, range,
suffisso k, separatori EU/US, periodo). Regola d'onesta': il periodo si
salva SOLO se dichiarato; niente numeri inventati, e le forme ambigue si
scartano — meglio un salario mancante che uno sbagliato.
"""
from __future__ import annotations

import html
import logging
import os
import re

import psycopg

from nivult.ats.fx import ISO4217, converti_o_none, normalizza_valuta, valuta_per_simbolo

log = logging.getLogger("nivult.ats.salari")

_PREFISSI_VALUTA = ("HK$", "NZ$", "MX$", "US$", "C$", "A$", "R$", "S$")
_RX_VALUTA = re.compile(
    rf"(?<![\w$])(?:{'|'.join(re.escape(x) for x in _PREFISSI_VALUTA)})"
    rf"|(?<!\w)(?:{'|'.join(sorted(ISO4217))})(?!\w)"
    r"|[€£₹¥]|zł|\$",
    re.IGNORECASE,
)
_PERIODI = [
    (r"hour|/\s*hr\b|hourly|all'ora|ora\b|heure|stunde", "hour"),
    (r"\bday\b|daily|giorno|jour|tag\b", "day"),
    (r"week|settiman|semaine|woche", "week"),
    (r"month|mese|mois|monat|mensil", "month"),
    (r"year|/\s*yr\b|annum|annual|anno|an\b|jahr|annuo", "year"),
]
_NUM = re.compile(r"(\d[\d.,  ]*\d|\d)\s*([kK])?")
_PLAUSIBILE_EUR = {"hour": (4, 400), "day": (30, 3000), "week": (150, 20000),
                   "month": (400, 60000), "year": (8000, 1000000)}


def _numero(txt: str, kappa: str | None) -> float | None:
    """'40,000' -> 40000; '40.000' -> 40000; '40.5' -> 40.5; '40'+'k' -> 40000."""
    t = txt.replace(" ", "").replace(" ", "")
    # separatore seguito da esattamente 3 cifre = migliaia; altrimenti decimale
    t = re.sub(r"[.,](?=\d{3}(\D|$))", "", t)
    t = t.replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    if kappa:
        v *= 1000
    return v


def _valuta_stringa(s: str, country: str | None) -> str | None:
    markers = [m.group(0) for m in _RX_VALUTA.finditer(s)]
    explicit = {
        code for marker in markers if marker != "$"
        if (code := valuta_per_simbolo(marker, country)) is not None
    }
    if len(explicit) > 1:
        return None
    if explicit:
        return explicit.pop()
    if "$" in markers:
        return valuta_per_simbolo("$", country)
    return None


def _plausibile_valuta_periodo(mn: float, mx: float, valuta: str, periodo: str) -> bool:
    """Controlla in EUR senza modificare gli importi originali restituiti."""
    mn_eur = converti_o_none(mn, valuta, "EUR")
    mx_eur = converti_o_none(mx, valuta, "EUR")
    if mn_eur is None or mx_eur is None:
        return False
    lo, hi = _PLAUSIBILE_EUR[periodo]
    return lo <= mn_eur <= hi and lo <= mx_eur <= hi and mx_eur / mn_eur <= 20


def _risultato_salario(mn, mx, valuta, periodo):
    if (mn is None and mx is None) or not valuta:
        return None
    mn, mx = (mn if mn is not None else mx), (mx if mx is not None else mn)
    if mn > mx:
        return None
    if mx > 0 and mn / mx < 0.01:
        return None
    if periodo and not _plausibile_valuta_periodo(mn, mx, valuta, periodo):
        return None
    return mn, mx, valuta, periodo


def parse_stringa(s: str, country: str | None = None):
    """Importi e valuta originali; «$» senza paese resta ambiguo."""
    if not s or len(s) > 200:
        return None
    basso = s.lower()
    valuta = _valuta_stringa(s, country)
    periodo = None
    for rx, p in _PERIODI:
        if re.search(rx, basso):
            periodo = p
            break
    numeri = []
    for m in _NUM.finditer(s):
        v = _numero(m.group(1), m.group(2))
        if v is not None and 0 < v < 10_000_000:
            numeri.append(v)
    if not numeri or not valuta:
        return None
    mn = numeri[0]
    mx = numeri[1] if len(numeri) > 1 else mn
    return _risultato_salario(mn, mx, valuta, periodo)


def _sano(v) -> float | None:
    """Un importo credibile, dentro i limiti della colonna numeric(12,2)."""
    if not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if 0 < v < 10_000_000 else None


# ── schema.org `baseSalary`: 94.465 offerte jsonld + 35.915 agenzie ──
# Forma: {"@type":"MonetaryAmount","value":{"minValue":N,"maxValue":N,
#         "unitText":"YEAR"},"currency":"EUR"}
# Misurato il 11/09/2026 su 4.000: 39% ha importi numerici, 32% ha una
# stringa libera («£48.226- £51.356 per annum», che sa leggere
# `parse_stringa`), il resto e' vuoto.
#
# Due trappole:
#  - l'unita' e' multilingue: YEAR, Annuale, Annui, mensile, HOUR;
#  - la valuta a volte dichiara USD su importi in sterline. Quando
#    contraddice il paese, si rinuncia alla riga invece di inventare: erano
#    ~l'1% del campione.
_UNITA_SCHEMA = {
    "year": "year", "annual": "year", "annually": "year", "annuale": "year",
    "annui": "year", "annuo": "year", "yearly": "year", "anno": "year",
    "an": "year", "yr": "year", "per-year-salary": "year",
    "month": "month", "mensile": "month", "mese": "month", "monthly": "month",
    "week": "week", "settimanale": "week", "weekly": "week", "wk": "week",
    "day": "day", "giornaliero": "day", "daily": "day",
    "hour": "hour", "oraria": "hour", "orario": "hour", "hourly": "hour",
    "ora": "hour", "hr": "hour", "per-hour-wage": "hour",
}
# la valuta che ci si aspetta in un paese: serve solo a smascherare le
# contraddizioni, non a riempire da sola
_ATTESA = {"US": "USD", "GB": "GBP", "CA": "CAD", "AU": "AUD", "NZ": "NZD",
           "MX": "MXN", "BR": "BRL", "SG": "SGD", "HK": "HKD",
           "CH": "CHF", "SE": "SEK", "NO": "NOK", "DK": "DKK", "PL": "PLN",
           "CZ": "CZK", "HU": "HUF", "RO": "RON", "IN": "INR", "AE": "AED",
           "IT": "EUR", "FR": "EUR", "DE": "EUR", "ES": "EUR", "NL": "EUR",
           "BE": "EUR", "PT": "EUR", "IE": "EUR", "AT": "EUR", "FI": "EUR"}


def _valuta_schema(cur, paese: str | None = None):
    """La valuta di un MonetaryAmount: stringa, simbolo, entita' HTML o oggetto."""
    if isinstance(cur, dict):
        cur = next((v for v in cur.values()
                    if isinstance(v, str) and len(v) <= 8), "")
    if not isinstance(cur, str):
        return None
    cur = html.unescape(html.unescape(cur)).strip()
    if cur.casefold() == "kr":
        return {"SE": "SEK", "NO": "NOK", "DK": "DKK"}.get((paese or "").upper())
    return normalizza_valuta(cur) or valuta_per_simbolo(cur, paese)


def _num_schema(v) -> float | None:
    """Un importo che schema.org scrive tanto come numero quanto come stringa."""
    if isinstance(v, str):
        v = v.strip().replace(" ", "").replace(" ", "")
        if not v:
            return None
        # «22.000» all'italiana vale ventiduemila, non ventidue: il punto e'
        # un separatore di migliaia quando lo seguono esattamente tre cifre
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", v):
            v = v.replace(".", "")
        elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{1,2}", v):
            v = v.replace(".", "").replace(",", ".")
        else:
            v = v.replace(",", "")
        try:
            v = float(v)
        except ValueError:
            return None
    return _sano(v)


def da_base_salary(bs, paese: str | None):
    """(min, max, valuta, periodo) da uno schema.org MonetaryAmount, o None."""
    if not isinstance(bs, dict):
        return None
    raw_cur = bs.get("currency")
    cur = _valuta_schema(raw_cur, paese)
    if raw_cur not in (None, "") and cur is None:
        return None
    attesa = _ATTESA.get((paese or "").upper())
    if cur and attesa and cur != attesa:
        return None
    cur = cur or attesa
    # gli importi stanno dentro `value`, ma un quarto delle fonti li mette
    # direttamente sul MonetaryAmount: si guarda in entrambi i posti
    val = bs.get("value")
    dentro = val if isinstance(val, dict) else bs
    per = _UNITA_SCHEMA.get(
        str(dentro.get("unitText") or bs.get("unitText") or "").strip().lower())
    mn = _num_schema(dentro.get("minValue"))
    mx = _num_schema(dentro.get("maxValue"))
    if (mn or mx) and cur:
        return _risultato_salario(mn, mx, cur, per)
    se = dentro.get("value") if isinstance(val, dict) else val
    if isinstance(se, list) and cur:
        nn = [x for x in (_num_schema(x) for x in se) if x]
        if nn:
            return _risultato_salario(min(nn), max(nn), cur, per)
        return None
    v = _num_schema(se)
    if v and cur:
        return _risultato_salario(v, v, cur, per)
    if isinstance(se, str) and se.strip():
        r = parse_stringa(se, paese)
        if r and (cur is None or r[2] == cur):
            return _risultato_salario(r[0], r[1], r[2], r[3] or per)
    return None


def estrai(raw: dict, paese: str | None = None):
    """Dal raw di un'offerta ritorna (min, max, valuta, periodo) o None."""
    if not isinstance(raw, dict):
        return None
    # 1) lever e simili: salaryRange strutturato
    sr = raw.get("salaryRange") or raw.get("salary_range")
    if isinstance(sr, dict):
        mn, mx = sr.get("min"), sr.get("max")
        if isinstance(mn, (int, float)) or isinstance(mx, (int, float)):
            raw_cur = sr.get("currency")
            cur = normalizza_valuta(raw_cur) or valuta_per_simbolo(raw_cur, paese)
            per = str(sr.get("interval") or "").lower()
            per = _UNITA_SCHEMA.get(per)
            mn, mx = _sano(mn), _sano(mx)
            if cur and (mn or mx):
                return _risultato_salario(mn, mx, cur, per)
    # 2) salary come oggetto {min,max,currency}
    sal = raw.get("salary")
    if isinstance(sal, dict):
        mn, mx = sal.get("min"), sal.get("max")
        if isinstance(mn, (int, float)) or isinstance(mx, (int, float)):
            raw_cur = sal.get("currency")
            cur = normalizza_valuta(raw_cur) or valuta_per_simbolo(raw_cur, paese)
            mn, mx = _sano(mn), _sano(mx)
            if cur and (mn or mx):
                return _risultato_salario(mn, mx, cur, None)
    # 3) salary come stringa (breezy: «$20 – $22 / hour»)
    if isinstance(sal, str):
        return parse_stringa(sal, paese)
    # 4) compensation stringa (varie)
    comp = raw.get("compensation")
    if isinstance(comp, str):
        return parse_stringa(comp, paese)
    # 5) schema.org baseSalary (jsonld, agenzie)
    return da_base_salary(raw.get("baseSalary"), paese)


# ── Il salario scritto NEL TESTO dell'annuncio ──────────────────────
# Misurato il 09/09/2026: 85.401 offerte hanno il campo strutturato
# (4,5%), ma 1.056.044 nominano il salario nel testo (56%) e su un
# campione il 46% porta una cifra: ~480.000 offerte, cinque volte.
#
# PRIMA VERSIONE, BOCCIATA A 67% di precisione. Cercava una parola-
# salario e poi qualunque numero nella finestra: leggeva «36 hours,
# 7a-7p» come 7-36 all'ora, e prendeva il periodo da una parola
# qualsiasi vicina («risposo settimanale» -> a settimana).
#
# Questa versione pretende un IMPORTO COMPLETO attaccato: valuta e
# cifra insieme, e il periodo entro pochi caratteri dall'importo, non
# in un raggio di trecento. Piu' tre difese:
#   - la valuta ambigua la scioglie il PAESE ($ e' USD in US, AUD in
#     AU, CAD in CA; kr e' SEK in SE, NOK in NO, DKK in DK);
#   - le finestre che parlano di orari di lavoro o di bonus si buttano;
#   - l'importo dev'essere plausibile per il suo periodo.
# In dubbio si scarta: meglio un salario mancante che uno inventato.

_VAL_PAESE = {
    "kr": {"SE": "SEK", "NO": "NOK", "DK": "DKK", "IS": "ISK"},
    "£": {"GB": "GBP", "IE": "EUR"},
}
_SIMBOLO = (
    rf"(?:{'|'.join(re.escape(x) for x in _PREFISSI_VALUTA)}"
    rf"|€|£|₹|¥|kr|zł|{'|'.join(sorted(ISO4217))}|\$)"
)
# la «k» di «45k» va presa solo se sta da sola: senza la guardia si
# mangiava la k di «35 000 kr per manad» e la corona spariva
_IMPORTO = r"\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d{1,2})?(?:\s*[kK](?![A-Za-z]))?"
# valuta prima o dopo la cifra, ed eventuale secondo estremo del range
_RX_SOLDI = re.compile(
    rf"(?P<pre>{_SIMBOLO})?\s*(?(pre)(?:{_SIMBOLO}\s*)?)"
    rf"(?P<a>{_IMPORTO})\s*(?P<post>{_SIMBOLO})?"
    # «USD $16.10 - USD $19.25»: il secondo estremo puo' portare DUE
    # marcatori di valuta, il codice e il simbolo. Ammettendone uno solo
    # il range si spezzava e restava il massimo, cioe' il numero sbagliato.
    # il «e» del range cambia lingua: und, en, tot, och, og, til, y.
    # Senza il tedesco e l'olandese il range si spezzava e restava il
    # secondo estremo, cioe' sempre il numero piu' alto.
    rf"(?:\s*(?:-|–|—|/|\bto\b|\band\b|\bbis\b|\bund\b|\ben\b|\btot\b|\boch\b|"
    rf"\bog\b|\btil\b|\bet\b|\ba\b|\bà\b|\be\b|\by\b)\s*"
    rf"(?:{_SIMBOLO})?\s*(?:{_SIMBOLO})?\s*"
    rf"(?P<b>{_IMPORTO})\s*(?:{_SIMBOLO})?)?",
    re.IGNORECASE)
_RX_PERIODO = re.compile(
    # fra la cifra e il periodo l'annuncio infila spesso una parola:
    # «12,02 € brut de l'heure», «45.000 € lordi all'anno», «$60k gross
    # per year». Senza questo pezzo quelle offerte non venivano lette
    # affatto, e al loro posto vinceva un'altra cifra piu' avanti nel
    # testo — il premio (misurato il 09/09/2026).
    r"^[^\w]{0,4}(?:(?:brut\w*|net\w*|lord[oi]|gross|brutto|netto|circa|about)\s+)?"
    r"(?:per\s+|/\s*|al\s+|all'|alla\s+|au\s+|aux\s+|a\s+|pro\s+|par\s+|the\s+|"
    r"de\s+l['’]|de\s+la\s+|dell['’]|di\s+|l['’])?"
    r"(hourly|hour|hr\b|ora\b|ore\b|orari[ea]|heure|stunde|st[uü]ndlich|time\b|"
    r"daily|day|giorno|giornalier\w*|jour|tag\b|t[aä]glich|dag\b|"
    r"weekly|week|settiman\w*|semaine|hebdomadaire|woche|w[oö]chentlich|vecka|uke|"
    r"monthly|month|mensil\w*|mese|mesi|mois|mensuel\w*|monat\w*|monatlich|"
    r"m[åa]nad\w*|maand\w*|"
    r"yearly|year|yr\b|annum|annual\w*|annuel\w*|anno|annui?|an\b|jahr\w*|"
    r"j[aä]hrlich|[åa]r\b|jaar\w*)", re.IGNORECASE)
_PER_NORM = {"hour": "hour", "hr": "hour", "ora": "hour", "ore": "hour", "heure": "hour",
             "stunde": "hour", "time": "hour",
             "day": "day", "giorno": "day", "jour": "day", "tag": "day", "dag": "day",
             "week": "week", "semaine": "week", "woche": "week", "vecka": "week", "uke": "week",
             "month": "month", "mese": "month", "mesi": "month", "mois": "month",
             "monat": "month", "maand": "month",
             "year": "year", "yr": "year", "annum": "year", "anno": "year", "annui": "year",
             "annuo": "year", "an": "year", "jahr": "year", "jaar": "year"}
# Il regex cattura le declinazioni («annually», «monatlich»), il dizionario
# no: «$80,000 CAD annually» si perdeva qui, con la cifra letta bene e il
# periodo buttato. La radice e' piu' robusta dell'elenco.
_PER_RADICI = (
    ("hour", "hour"), ("hr", "hour"), ("orari", "hour"), ("ora", "hour"),
    ("ore", "hour"), ("heure", "hour"), ("stund", "hour"), ("stünd", "hour"),
    ("time", "hour"),
    ("dai", "day"), ("day", "day"), ("giorn", "day"), ("jour", "day"),
    ("tag", "day"), ("tägl", "day"), ("dag", "day"),
    ("week", "week"), ("settiman", "week"), ("semaine", "week"),
    ("hebdo", "week"), ("woch", "week"), ("wöch", "week"), ("veck", "week"),
    ("uke", "week"),
    ("month", "month"), ("mens", "month"), ("mese", "month"), ("mesi", "month"),
    ("mois", "month"), ("monat", "month"), ("månad", "month"),
    ("manad", "month"), ("maand", "month"),
    ("year", "year"), ("yr", "year"), ("annu", "year"), ("anno", "year"),
    ("jahr", "year"), ("jähr", "year"), ("jaar", "year"), ("år", "year"),
    ("ar", "year"), ("an", "year"),
)


def _periodo(parola: str) -> str | None:
    p = parola.lower().rstrip(".")
    if p in _PER_NORM:
        return _PER_NORM[p]
    for radice, val in _PER_RADICI:
        if p.startswith(radice):
            return val
    return None


_RX_PAROLA_SAL = re.compile(
    r"\b(salar\w+|stipendi\w+|retribuzion\w+|remunerazion\w+|compenso|RAL\b|"
    r"gehalt\w*|verg[uü]tung|lohn\b|salaire\w*|r[ée]mun[ée]ration\w*|"
    r"l[oö]n\b|lønn\w*|sueldo\w*|salario\w*|sal[aá]rio\w*|"
    r"wage\w*|pay\b|pay range|compensation|base pay|CCNL)\b", re.IGNORECASE)
_RX_NON_SALARIO = re.compile(
    r"\b(bonus|premio|fatturat\w+|revenue|turnover|budget|investiment\w+|"
    r"clienti|customers|dipendenti|employees|founded|fondat\w+|"
    r"hours?\s+(?:per|a|/)\s*(?:week|settimana)|ore\s+settimanal\w+|"
    r"shift|turn[oi]\b|orario di lavoro|working hours|schedule)\b", re.IGNORECASE)
# Il rialzo: l'annuncio dice la base e POI quanto si arriva a fare con
# premi, commissioni o ferie incluse. E' l'errore piu' frequente del
# lettore (120 su 165 disaccordi, misurato il 09/09/2026 su 6.152
# offerte): «12,02 € brut de l'heure ... soit jusqu'a 16 €» diventava 16.
# Quello che va nel digest e' la base, che e' anche cio' che la fonte
# scrive nel campo strutturato.
_RX_RIALZO = re.compile(
    r"(jusqu'?\s*[àa]|up\s+to|fino\s+a|bis\s+zu|hasta|soit\b|"
    r"prime\w*|premi\w*|bonus|commission\w*|OTE\b|on[- ]target|"
    r"incl\w*\s+(?:holiday|ferie|urlaub)|including\s+holiday|"
    r"umbrella|inclusive\s+of|potential\w*|earn\s+up|can\s+earn)", re.IGNORECASE)


def _valuta(sym: str | None, paese: str | None) -> str | None:
    if not sym:
        return None
    s = sym.lower().strip()
    if s in _VAL_PAESE:
        m = _VAL_PAESE[s]
        return m.get((paese or "").upper()) or m.get("SE")
    return normalizza_valuta(s) or valuta_per_simbolo(s, paese)


def _soldi_vicino(t: str, ancore: list[int], raggio: int = 150):
    """Gli importi che stanno vicino a una parola-salario, in ordine di testo.

    Le finestre che si toccano si fondono, cosi' un importo a cavallo di
    due non viene letto due volte e nessuno viene spezzato a meta'."""
    fusi: list[list[int]] = []
    for p in ancore:
        ini, fin = max(0, p - raggio), min(len(t), p + raggio)
        if fusi and ini <= fusi[-1][1]:
            fusi[-1][1] = max(fusi[-1][1], fin)
        else:
            fusi.append([ini, fin])
    for ini, fin in fusi:
        yield from _RX_SOLDI.finditer(t, ini, fin)


def parse_testo(testo: str, paese: str | None = None):
    """Il salario dichiarato nel testo, o None.

    Ritorna (min, max, valuta, periodo, frase): la frase e' la prova,
    da mostrare quando si vuole controllare a occhio cosa ha letto."""
    if not testo:
        return None
    t = re.sub(r"<[^>]+>", " ", testo)
    t = re.sub(r"&[a-z]+;|&#x?\w+;", " ", t)
    t = " ".join(t.split())
    # le posizioni delle parole-salario: il candidato buono e' quello
    # ATTACCATO a una di esse, non il primo numero che capita nel testo
    # (a 72% di precisione l'errore tipico era «12,02 € brut de l'heure»
    # letto come 16, perche' 16 compariva prima in un'altra frase).
    ancore = [x.start() for x in _RX_PAROLA_SAL.finditer(t)]
    if not ancore:
        return None
    candidati = []
    periodi_visti = set()
    # Si guarda SOLO attorno alle ancore, non tutto l'annuncio.
    #
    # Nasceva per il costo — `_RX_SOLDI` ha quasi tutti i gruppi
    # opzionali, quindi tenta un aggancio a ogni posizione, e su 12.000
    # caratteri erano ~24 ms a offerta — ma ha cambiato anche il
    # risultato, in meglio: `finditer` non restituisce agganci
    # sovrapposti, quindi un numero qualunque incontrato prima (un
    # telefono, un codice) si mangiava il pezzo di testo in cui stava il
    # salario e lo rendeva invisibile. Ripartendo da ogni finestra quel
    # mascheramento sparisce. Misurato sullo stesso campione fisso:
    # trovate 1.830 -> 3.234, e precisione 92,6% -> 96,4%.
    for m in _soldi_vicino(t, ancore):
        sym = m.group("pre") or m.group("post")
        if not sym:
            continue                     # senza valuta e' troppo ambiguo
        coda = t[m.end(): m.end() + 32]
        mp = _RX_PERIODO.match(coda)
        if not mp:
            continue                     # senza periodo attaccato non si sa cosa sia
        per = _periodo(mp.group(1))
        if not per:
            continue
        fin = t[max(0, m.start() - 130): m.end() + 60]
        if _RX_NON_SALARIO.search(fin):
            continue                     # parla d'orari o di bonus, non di paga
        if not _RX_PAROLA_SAL.search(fin):
            continue                     # nessuna parola-salario intorno
        a_txt = m.group("a")
        b_txt = m.group("b")
        a = _numero(a_txt.rstrip("kK"), "k" if a_txt.rstrip()[-1:] in "kK" else None)
        b = (_numero(b_txt.rstrip("kK"), "k" if b_txt.rstrip()[-1:] in "kK" else None)
             if b_txt else None)
        if a is None or (b is not None and b < a):
            continue
        val = _valuta(sym, paese)
        if not val:
            continue
        mn, mx = (a, b) if b is not None else (a, a)
        if not _plausibile_valuta_periodo(mn, mx, val, per):
            # «$50.000 and 3 years of experience»: il connettore ha unito
            # due numeri che non c'entrano. Prima di buttare via tutto si
            # riprova con la sola prima cifra, che spesso e' buona.
            if b is not None and _plausibile_valuta_periodo(a, a, val, per):
                mn = mx = a
            else:
                continue
        periodi_visti.add(per)
        dist = min(abs(m.start() - x) for x in ancore)
        if dist > 110:
            continue
        # bonus a chi dice esplicitamente «lordo»: e' il salario vero
        lordo = 1 if re.search(r"\b(brut\w*|lord[oi]|gross|brutto)\b", fin, re.IGNORECASE) else 0
        # e malus a chi e' introdotto da una formula di rialzo, in una
        # finestra STRETTA: larga, «bonus» in fondo all'annuncio bocciava
        # anche la base
        vicino = t[max(0, m.start() - 45): m.end() + 25]
        rialzo = 1 if _RX_RIALZO.search(vicino) else 0
        candidati.append((dist - 40 * lordo + 200 * rialzo, mn, mx, val, per, fin[:170]))
    if not candidati:
        return None
    _, mn, mx, val, per, fin = min(candidati)
    # Fissati valuta e periodo dal candidato migliore, fra TUTTI quelli che
    # parlano della stessa valuta e dello stesso periodo vince l'importo
    # piu' basso: due cifre nello stesso annuncio sono quasi sempre la base
    # e la base piu' i premi, e la base e' quella che la fonte dichiara.
    stessi = [c for c in candidati if c[3] == val and c[4] == per]
    if stessi:
        _, mn, mx, val, per, fin = min(stessi, key=lambda c: (c[1], c[0]))
    # Se l'annuncio dichiara la paga su DUE periodi diversi — «$20/ora» e
    # «$75.000 l'anno», o l'oraria e il totale settimanale del camionista —
    # non si sceglie: si tace. Qui un errore si vede nel digest, una
    # casella vuota no, e il rapporto fra i due sbagli non e' alla pari.
    # Misurato: allargare il sospetto a TUTTE le cifre del testo, anche
    # lontane da una parola-salario, non guadagna precisione (92,3 contro
    # 92,8) e perde copertura. Si guarda solo fra i candidati veri.
    if len({c[4] for c in candidati}) > 1:
        return None
    return mn, mx, val, per, fin


def arricchisci_salari(dsn: str, limite: int = 50000) -> dict:
    stats = {"esaminate": 0, "riempite": 0}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, raw, country FROM ats_jobs
             WHERE salary_min IS NULL AND expired_at IS NULL
               AND salary_checked_at IS NULL
               AND (raw ? 'salary' OR raw ? 'salaryRange'
                    OR raw ? 'salary_range' OR raw ? 'compensation'
                    OR raw ? 'baseSalary')
             LIMIT %s""", (limite,)).fetchall()
        for jid, raw, paese in righe:
            stats["esaminate"] += 1
            r = estrai(raw, paese)
            if not r:
                # imparsabile («competitive salary»): si MARCA comunque,
                # o ogni ciclo lo ri-esaminava per niente (spreco noto).
                c.execute("UPDATE ats_jobs SET salary_checked_at=now() "
                          "WHERE id=%s", (jid,))
                continue
            mn, mx, cur, per = r
            c.execute("""UPDATE ats_jobs SET salary_min=%s, salary_max=%s,
                         salary_currency=%s, salary_period=%s,
                         salary_da='dichiarato',
                         salary_checked_at=now() WHERE id=%s""",
                      (mn, mx, cur, per, jid))
            stats["riempite"] += 1
    return stats


def arricchisci_dal_testo(dsn: str, limite: int = 200000, lotto: int = 1000,
                          dry: bool = False) -> dict:
    """Il salario letto NEL TESTO, dove la fonte non l'ha dichiarato.

    Precisione misurata il 10/09/2026 su 11.858 offerte che hanno
    entrambe le cose — il campo strutturato fa da verita' gratis, senza
    etichette a mano: **92,8% severa**, 94,7% contando come giuste le
    letture che dicono la stessa paga in un'altra unita' e quelle dove a
    sbagliare la valuta e' la fonte. La provenienza finisce in
    `salary_da`, perche' un salario letto dal testo e uno dichiarato non
    valgono uguale e chi li usera' dopo deve poterli distinguere.

    Ogni offerta si guarda UNA volta: `salary_testo_at` la marca anche
    quando non si trova niente, o ogni giro ripasserebbe il milione di
    annunci che parlano di stipendio senza scrivere una cifra."""
    from nivult.ats.testo import SQL_HA_TESTO, SQL_TESTO
    st = {"esaminate": 0, "scritte": 0}
    with psycopg.connect(dsn) as c:
        if c.info.transaction_status:
            raise RuntimeError("connessione con una transazione gia' aperta")
        while st["esaminate"] < limite:
            righe = c.execute(f"""
                SELECT id, country, left({SQL_TESTO}, 12000)
                  FROM ats_jobs
                 WHERE expired_at IS NULL AND salary_min IS NULL
                   AND salary_testo_at IS NULL AND {SQL_HA_TESTO}
                 LIMIT %s""", (min(lotto, limite - st["esaminate"]),)).fetchall()
            if not righe:
                break
            scritte, viste = [], []
            for jid, paese, testo in righe:
                st["esaminate"] += 1
                viste.append(jid)
                r = parse_testo(testo, paese)
                if r:
                    mn, mx, cur, per, _ = r
                    scritte.append((jid, mn, mx, cur, per))
            if not dry:
                if scritte:
                    c.execute("""
                        UPDATE ats_jobs j
                           SET salary_min = v.mn, salary_max = v.mx,
                               salary_currency = v.cur, salary_period = v.per,
                               salary_da = 'testo', salary_testo_at = now()
                          FROM unnest(%s::uuid[], %s::numeric[], %s::numeric[],
                                      %s::text[], %s::text[]) AS v(id, mn, mx, cur, per)
                         WHERE j.id = v.id AND j.salary_min IS NULL""",
                        ([r[0] for r in scritte], [r[1] for r in scritte],
                         [r[2] for r in scritte], [r[3] for r in scritte],
                         [r[4] for r in scritte]))
                c.execute("UPDATE ats_jobs SET salary_testo_at = now() "
                          "WHERE id = ANY(%s::uuid[]) AND salary_testo_at IS NULL",
                          (viste,))
                c.commit()
            st["scritte"] += len(scritte)
            log.info("%s esaminate, %s con salario (%.1f%%)", st["esaminate"],
                     st["scritte"], 100 * st["scritte"] / max(st["esaminate"], 1))
            if dry:
                break
    return st


def main(argv: list[str] | None = None) -> int:
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="nivult.ats.salari")
    ap.add_argument("--limite", type=int, default=50000)
    ap.add_argument("--testo", action="store_true",
                    help="legge il salario dal testo dove la fonte non lo dichiara")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    dsn = os.environ.get(
        "ATS_DATABASE_URL",
        "postgresql://giusepperanno@127.0.0.1:5432/nivult_ats")
    if args.testo:
        print(arricchisci_dal_testo(dsn, args.limite, dry=args.dry_run))
    else:
        print(arricchisci_salari(dsn, args.limite))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
