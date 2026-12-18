"""Insieme sicuro STRETTO (giro 6, 16-17/12/2026): esclusioni T/S/M/F/C/L/H/M2.

Script offline sulle righe del dry-run giro 5 (--salva-righe) ristretto
all'insieme sicuro (--solo-chiavi): applica regole deterministiche di
esclusione e scrive l'insieme stretto + meta JSON + top esempi per classe.
Sola lettura di file e dello snapshot GeoNames SQLite: NESSUN accesso a
Postgres. Le regole (rilettura manuale dei campioni 5 e 6):

- T (territori): il FEED nomina un territorio con ISO 3166-1 proprio
  (stato_raw, segmento di localita' o paese_raw: La Reunion, Guadeloupe,
  Martinique, Guyane, Mayotte, Polynesie, Nouvelle-Caledonie, Saint-Martin,
  Puerto Rico, Guam, USVI, ...) E l'esito e' il SOVRANO del territorio:
  oggi la riga diventa sovrano + regione/citta' omonima in madrepatria
  (Saint-Denis/La Reunion -> FR/Ile-de-France; San Juan/PR -> US/Texas).
  Il paese DB «finto» (VC/KY/JE...) NON basta: e' il motivo della riparazione.
- S (stato dedotto senza prova): new_state non evidenziato da feed/testo
  (nome regione o sigla admin1 assenti) E (stato_raw contraddittorio —
  nomina un unico altro paese/sigla in cui la citta' scelta NON cade, es.
  Stuttgart rc=US rs=DE -> US/Delaware; MA/Cambridge NON e' conflitto perche'
  Cambridge MA esiste — O citta' nuova ambigua nel paese feed: >=2 admin1
  candidati nello snapshot, es. Malvern rc=US -> Arkansas fra omonimi).
- M (multi-sede): localita' a lista ('A; B', 'A | B', 'N Locations'): oggi
  sceglie una citta'. Entita' HTML (&nbsp;) neutralizzate, pipe lat|lon no.
- F (feed vs DB): paese feed != paese DB, regione DB coerente (admin1 del
  paese DB), esito adotta il paese feed, NESSUNA evidenza feed per il paese
  feed (es. raw_country=TM con DB FI/Uusimaa: la scrittura azzererebbe la
  regione DB). Evidenza = stato_raw che e' admin1/sigla del paese feed o
  token della localita' che e' una citta' del paese feed nello snapshot.
- C (paese in localita'): la localita' nomina un paese (nome o alias del
  gazetteer) diverso dal paese nuovo («Australia» con feed Cuba -> CU).
  Non scatta se il nome e' una citta'/regione del paese nuovo (Lebanon US,
  Georgia US) o un indirizzo con cantone omonimo di sigla ISO (Bern BE).
- L (regione in conflitto senza prova): new_state sovrascrive una regione_db
  che e' gia' admin1 valido del paese nuovo, oppure coincide con lo stato
  omografo del codice paese DB finto (LA->Louisiana, DE->Delaware, ...),
  senza prova in localita'/feed e senza citta' univoca in quella regione.
- H (citta' omonima/derivata): new_city e' contraddetta da una regione del
  paese nuovo nominata in localita'/raw_state, oppure e' una omonima scelta
  senza che la contea GB dichiarata la confermi (Newcastle, Staffordshire
  -> Newcastle upon Tyne invece di Newcastle-under-Lyme).
- M2 (multi-sede estesa): separatori virgola, «oder», «or», «und», «and»,
  «/» con >=2 citta' distinte del gazetteer (Zurich oder Pfaffikon SZ;
  Woden ACT, Sydney NSW, Darwin NT). Non scatta su citta'+regione/paese
  (Paris, Ile-de-France) ne' su regioni/isole (Visayas and Mindanao).

Uso:
    python scripts/insieme_sicuro_stretto.py \
        --sicuro insieme-sicuro-20261216.txt.gz \
        --righe giro5-salva-righe-20261216.jsonl.gz \
        --parquet placeholder/confronto-finale.parquet \
        --snapshot /opt/nivult/wave3-snapshots/geonames.sqlite3 \
        --out insieme-sicuro-stretto-20261216.txt.gz \
        --meta insieme-sicuro-stretto-meta-20261216.json \
        --esempi fix-paese-stretto-esempi-20261216.json
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sqlite3
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nivult.ats.geonames import (
    _CONTEE_GB,
    _PAROLE_NO_STATO,
    _SUDDIVISIONI_ISO,
    _VIA_INDICATORI,
)

SOVRANO: dict[str, str] = {}
for _cc in ["RE", "GP", "MQ", "GF", "YT", "PF", "NC", "MF", "BL", "WF", "TF", "PM"]:
    SOVRANO[_cc] = "FR"
for _cc in ["PR", "GU", "VI", "AS", "MP", "UM"]:
    SOVRANO[_cc] = "US"
for _cc in ["AW", "CW", "SX", "BQ"]:
    SOVRANO[_cc] = "NL"
SOVRANO.update({"GL": "DK", "FO": "DK", "AX": "FI", "SJ": "NO", "BV": "NO",
                "CK": "NZ", "NU": "NZ", "TK": "NZ",
                "CX": "AU", "CC": "AU", "NF": "AU", "HM": "AU",
                "HK": "CN", "MO": "CN"})
for _cc in ["GI", "BM", "KY", "VG", "TC", "MS", "AI", "FK", "SH", "GS", "IO", "PN", "JE", "GG", "IM"]:
    SOVRANO[_cc] = "GB"

# Nomi normalizzati (chiave_testo) dei territori con ISO 3166-1 proprio.
NOME_A_CC = {
    "reunion": "RE", "la reunion": "RE", "guadeloupe": "GP", "martinique": "MQ",
    "guyane": "GF",
    "french guiana": "GF", "mayotte": "YT", "polynesie francaise": "PF",
    "french polynesia": "PF", "polynesia": "PF", "tahiti": "PF",
    "nouvelle caledonie": "NC", "new caledonia": "NC", "noumea": "NC",
    "saint martin": "MF", "sint maarten": "SX", "saint barthelemy": "BL",
    "st barth": "BL", "wallis et futuna": "WF", "puerto rico": "PR", "guam": "GU",
    "virgin islands": "VI", "us virgin islands": "VI", "american samoa": "AS",
    "northern mariana islands": "MP", "saipan": "MP", "aruba": "AW",
    "curacao": "CW", "bonaire": "BQ", "saba": "BQ", "sint eustatius": "BQ",
    "greenland": "GL", "gronland": "GL", "faroe islands": "FO",
    "faeroe islands": "FO", "gibraltar": "GI", "bermuda": "BM",
    "cayman islands": "KY", "turks and caicos islands": "TC", "montserrat": "MS",
    "anguilla": "AI", "falkland islands": "FK", "malvinas": "FK",
    "isle of man": "IM", "jersey": "JE", "guernsey": "GG", "hong kong": "HK",
    "macau": "MO", "macao": "MO", "svalbard": "SJ", "jan mayen": "SJ",
    "christmas island": "CX", "cocos islands": "CC", "norfolk island": "NF",
    "cook islands": "CK", "niue": "NU", "tokelau": "TK",
    "saint pierre and miquelon": "PM",
    "south georgia and the south sandwich islands": "GS", "pitcairn": "PN",
    "aland islands": "AX",
}

RE_ENTITA_HTML = re.compile(r"&[a-zA-Z][a-zA-Z0-9]*;")
RE_MULTI = re.compile(r"[;|]|(?<![\w.])\d+\s+locations?\b", re.IGNORECASE)
RE_PIPE_COORD = re.compile(r"-?\d{1,3}[.,]\d+\s*\|\s*-?\d{1,3}[.,]\d+")
RE_SOLO_CODICE = re.compile(r"[A-Za-z]{2,3}")
RE_PARENTESI_SEDI = re.compile(r"\([^()]*[/|;][^()]*\)")
RE_SPLIT_M2 = re.compile(r"[,;|/]|\s+(?:oder|or|und|and)\s+", re.IGNORECASE)
RE_CAP = re.compile(
    r"\b(?:\d{3,10}(?:-\d{3,4})?|[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z][A-Z\d])\b")

# Contee/storiche GB non in _CONTEE_GB (ceremonial/historic counties).
_CONTEE_GB_EXTRA = frozenset({
    "yorkshire", "north yorkshire", "south yorkshire", "west yorkshire",
    "east yorkshire", "lincolnshire", "county durham", "tyne and wear",
    "greater manchester", "merseyside", "west midlands", "greater london",
    "east sussex", "west sussex", "rutland", "isle of wight",
    "lanarkshire", "renfrewshire", "ayrshire", "fife", "angus", "perthshire",
    "stirlingshire", "aberdeenshire", "midlothian", "east lothian",
    "west lothian", "carmarthenshire", "pembrokeshire", "ceredigion",
    "gwynedd", "powys", "glamorgan", "monmouthshire", "flintshire",
    "denbighshire", "antrim", "armagh", "down", "fermanagh", "londonderry",
    "derry", "tyrone",
})
_CONTEE_GB_TUTTE = _CONTEE_GB | _CONTEE_GB_EXTRA

# Preposizioni/articoli interni nei nomi di citta' («Burton upon Trent»,
# «Frankfurt am Main»): tolte per verificare se la citta' e' scritta per
# esteso nella localita' o solo dedotta da un token breve («Newcastle»).
_PREP_NOMI = frozenset({
    "upon", "on", "am", "an", "in", "im", "der", "den", "di", "de", "la",
    "le", "of", "the", "and", "e", "et", "sur", "sous", "les", "das", "do",
})
_ALIAS_PAESI_EXTRA = {"uk": "GB", "usa": "US", "u s a": "US", "u k": "GB"}
RE_STOP_REMOTO = re.compile(
    r"^(?:remote|hybrid|onsite|on site|worldwide|anywhere|home based)\b[\s\-–—:]*",
    re.IGNORECASE)


def chiave_testo(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def segmenti(testo: str | None) -> list[str]:
    return [chiave_testo(x) for x in re.split(r"[,;|/]| - ", testo or "")
            if chiave_testo(x)]


class GeoIndici:
    """Indici sullo snapshot GeoNames (SQLite, sola lettura)."""

    def __init__(self, percorso_snapshot: str | None = None) -> None:
        self.admin1_per_nome: dict[str, set[tuple[str, str]]] = defaultdict(set)
        self.admin1_nome: dict[tuple[str, str], str] = {}
        self.admin1_geoid: dict[tuple[str, str], int] = {}
        self.admin1_nomi_per_cc: dict[str, set[str]] = defaultdict(set)
        self.sigla_a: dict[str, set[tuple[str, str]]] = defaultdict(set)
        self.city_admin1: dict[tuple[str, str], set[str]] = defaultdict(set)
        self.city_names_per_cc: dict[str, set[str]] = defaultdict(set)
        self.country_names: dict[str, str] = {}
        self.country_codes: set[str] = set()
        self.country_aliases: dict[str, set[str]] = defaultdict(set)
        self.admin1_alias_per_cc: dict[str, dict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set))
        self.city_alias_per_cc: dict[str, dict[str, set[tuple[str, str]]]] = defaultdict(
            lambda: defaultdict(set))
        self.city_ids: dict[tuple[str, str], set[str]] = defaultdict(set)
        self.alias_cc: dict[str, set[str]] = defaultdict(set)
        self._cache_alias_admin1: dict[tuple[str, str], set[str]] = {}
        self._conn: sqlite3.Connection | None = None
        if percorso_snapshot:
            self.carica(percorso_snapshot)

    def carica(self, percorso: str) -> None:
        conn = sqlite3.connect(f"file:{percorso}?mode=ro", uri=True)
        self._conn = conn
        geoid_info: dict[int, tuple[str, str, str | None, str | None]] = {}
        for geoid, tipo, nome, cc, codice in conn.execute(
                "SELECT geonameid, tipo, nome_chiave, country, admin1 FROM luoghi"):
            geoid_info[geoid] = (tipo, cc, codice, nome)
            if tipo == "admin1":
                self.admin1_per_nome[nome].add((cc, codice))
                self.admin1_nome[(cc, codice)] = nome
                self.admin1_geoid[(cc, codice)] = geoid
                self.admin1_nomi_per_cc[cc].add(nome)
                self.admin1_alias_per_cc[cc][nome].add(codice or "")
                if codice and RE_SOLO_CODICE.fullmatch(codice):
                    self.sigla_a[codice.upper()].add((cc, nome))
            elif tipo == "city":
                self.city_admin1[(nome, cc)].add(codice or "")
                self.city_names_per_cc[cc].add(nome)
                self.city_alias_per_cc[cc][nome].add((codice or "", nome))
                self.city_ids[(nome, cc)].add(str(geoid))
            else:
                self.country_names.setdefault(nome, cc)
                self.country_codes.add(cc)
                self.country_aliases[nome].add(cc)
        for nome, geoid in conn.execute("SELECT nome_chiave, geonameid FROM nomi"):
            info = geoid_info.get(geoid)
            if not info:
                continue
            tipo, cc, codice, canonico = info
            self.alias_cc[nome].add(cc)
            if tipo == "country":
                if len(nome) >= 3:
                    self.country_aliases[nome].add(cc)
            elif tipo == "admin1":
                self.admin1_alias_per_cc[cc][nome].add(codice or "")
            elif tipo == "city":
                self.city_alias_per_cc[cc][nome].add((codice or "", canonico))
        for k, v in _ALIAS_PAESI_EXTRA.items():
            self.country_aliases[k].add(v)

    def norm_paese(self, pr: str | None) -> str:
        """ISO 3166-1 a 2 lettere, anche se minuscolo; nomi dal gazetteer."""
        if not pr:
            return ""
        p = pr.strip()
        if len(p) == 2 and p.isalpha():
            return p.upper()
        return self.country_names.get(chiave_testo(p), "")

    def admin1_da_sigla(self, cc: str, sigla: str) -> str | None:
        """Nome admin1 di `cc` per sigla ISO/postale (snapshot + mappe ISO)."""
        for c, nome in self.sigla_a.get(sigla, set()):
            if c == cc:
                return nome
        codice = _SUDDIVISIONI_ISO.get(cc, {}).get(sigla)
        if codice is not None:
            return self.admin1_nome.get((cc, codice))
        return None

    def alias_admin1(self, cc: str, codice: str) -> set[str]:
        """Alias (nomi alternativi) di una suddivisione, se noti."""
        chiave = (cc, codice)
        if chiave in self._cache_alias_admin1:
            return self._cache_alias_admin1[chiave]
        geoid = self.admin1_geoid.get(chiave)
        if geoid is None or self._conn is None:
            return set()
        self._cache_alias_admin1[chiave] = {
            r[0] for r in self._conn.execute(
                "SELECT nome_chiave FROM nomi WHERE geonameid=?", (geoid,))}
        return self._cache_alias_admin1[chiave]


def _sr_vuoto(sr: str | None) -> bool:
    return chiave_testo(sr) in {"", "n a", "na", "none", "null"}


def _evidenza_regione(gx: GeoIndici, pr_cc: str, sr: str | None,
                      loc: str | None, nstat: str | None,
                      ncity: str | None) -> bool:
    """La regione scelta e' evidenziata da feed/localita'? (nome o sigla).

    La sigla e' prova indipendente quando compare nella LOCALITA'; quando il
    canale e' solo stato_raw vale solo se la citta' scelta cade in quella
    regione (altrimenti «Stuttgart» rc=US rs=DE risulterebbe «evidenziato» come
    Delaware dalla sigla DE, che e' proprio l'errore da escludere)."""
    nk = chiave_testo(nstat)
    if not nk:
        return False
    testo_k = chiave_testo(f"{sr or ''} , {loc or ''}")
    if nk in testo_k:
        return True
    # contee inglesi (admin2, assenti da GeoNames admin1): «Burton-on-Trent,
    # Staffordshire» -> England e' provato dal resolver stesso (_CONTEE_GB)
    if pr_cc == "GB" and nk == "england":
        if chiave_testo(sr) in _CONTEE_GB:
            return True
        if any(tok in _CONTEE_GB for tok in set(chiave_testo(loc or "").split())):
            return True
    # alias della regione nel testo (es. «Hessen» -> Hesse). Le sigle a 2
    # lettere che sono anche codice paese ISO (DE, MA, IN...) NON contano:
    # altrimenti «Stuttgart» rc=US rs=DE risulterebbe evidenziato da DE=Delaware.
    if pr_cc:
        for cc, codice in gx.admin1_per_nome.get(nk, set()):
            if cc != pr_cc:
                continue
            for alias in gx.alias_admin1(cc, codice):
                if len(alias) > 2 and alias in testo_k:
                    return True
    # Nella localita' libera una sigla a 2 lettere vale solo se MAIUSCOLA nel
    # testo grezzo: «La» di «La Crosse» non e' la sigla LA della Louisiana,
    # «In»/«Or»/«De» non sono IN/OR/DE (giro 6b, errore campione6).
    token_loc_maiuscoli = set(re.findall(r"\b[A-Z]{2,4}\b", loc or ""))
    token_sr = set(chiave_testo(sr or "").split())
    ck = chiave_testo(ncity or "")
    admin_citta = gx.city_admin1.get((ck, pr_cc), set()) if pr_cc else set()
    sigle = [s for s, coppie in gx.sigla_a.items()
             if any(cc == pr_cc and chiave_testo(nome) == nk for cc, nome in coppie)]
    sigle += [s for s in _SUDDIVISIONI_ISO.get(pr_cc, {})
              if chiave_testo(gx.admin1_nome.get(
                  (pr_cc, _SUDDIVISIONI_ISO[pr_cc][s]), "")) == nk]
    for sig in sigle:
        if sig.upper() in token_loc_maiuscoli:
            return True
        sl = sig.lower()
        if sl in token_sr:
            codice = _SUDDIVISIONI_ISO.get(pr_cc, {}).get(sig, sig)
            # senza citta' scritta la sigla del feed regge (non c'e' nulla
            # che la contraddica); con citta' scritta deve esserci coerente
            if not admin_citta or codice in admin_citta:
                return True
    return False


def _evidenza_paese(gx: GeoIndici, pr_cc: str, sr: str | None,
                    loc: str | None) -> bool:
    """Qualcosa in feed/localita' sostiene il paese feed? (stato o citta').

    La citta' puo' avere nome multi-parola: si provano n-gram (1-4) dei token
    della localita' contro i nomi citta' del paese feed (altrimenti
    «Santa Clara» con feed US non troverebbe mai evidenza)."""
    if not pr_cc:
        return False
    testo_k = chiave_testo(f"{sr or ''} {loc or ''}")
    if not testo_k:
        return False
    if sr and not _sr_vuoto(sr):
        sk = chiave_testo(sr)
        if any(cc == pr_cc for cc, _ in gx.admin1_per_nome.get(sk, set())):
            return True
        sr_up = sr.strip().upper()
        if sr_up in _PAROLE_NO_STATO:
            return False
        if gx.admin1_da_sigla(pr_cc, sr_up) is not None:
            return True
        # alias di stato: sr corrisponde a un toponimo (anche admin1) del
        # paese feed («Hessen» -> Hesse/DE, «Hlavní město Praha» -> Prague/CZ)
        if pr_cc in gx.alias_cc.get(sk, set()):
            return True
    citta_cc = gx.city_names_per_cc.get(pr_cc, set())
    admin_cc = gx.admin1_nomi_per_cc.get(pr_cc, set())
    if citta_cc or admin_cc:
        token = testo_k.split()
        for n in (1, 2, 3, 4):
            for i in range(len(token) - n + 1):
                ng = " ".join(token[i:i + n])
                if ng in citta_cc or ng in admin_cc:
                    return True
                # n-gram che e' un alias noto: evidenza lasca ma conservativa
                if ng in gx.alias_cc:
                    return True
    return False


def _territorio_da_testo(testo: str | None) -> str | None:
    if not testo:
        return None
    if testo.strip().upper() in SOVRANO:
        return testo.strip().upper()
    ct = chiave_testo(testo)
    if ct in NOME_A_CC:
        return NOME_A_CC[ct]
    for seg in segmenti(testo):
        if seg in NOME_A_CC:
            return NOME_A_CC[seg]
        if seg.upper() in SOVRANO:
            return seg.upper()
    return None


def _conflitto_s(gx: GeoIndici, pr: str, sr: str | None, ncity: str | None) -> bool:
    """stato_raw contraddittorio: nomina UN solo altro paese/sigla in cui la
    citta' scelta NON cade (Stuttgart rc=US rs=DE -> DE, no Stuttgart DE/US-DE;
    Cambridge US/MA NON e' conflitto: Cambridge MA esiste nella sigla MA)."""
    if not pr or not sr or _sr_vuoto(sr) or chiave_testo(sr) in _PAROLE_NO_STATO:
        return False
    sk = chiave_testo(sr)
    paesi_sr = {cc for cc, _ in gx.admin1_per_nome.get(sk, set())}
    if sk in gx.country_names:
        paesi_sr.add(gx.country_names[sk])
    sr_up = sr.strip().upper()
    if len(sr_up) == 2 and sr_up.isalpha() and sr_up in set(gx.country_names.values()):
        paesi_sr.add(sr_up)
    if len(paesi_sr) != 1 or pr in paesi_sr:
        return False
    if gx.admin1_da_sigla(pr, sr_up) is None:
        return True
    ck = chiave_testo(ncity or "")
    admin_citta = gx.city_admin1.get((ck, pr), set())
    if not admin_citta:
        # citta' ignota allo snapshot: la lettura-sigla del feed regge,
        # non e' prova di conflitto
        return False
    codice_iso = _SUDDIVISIONI_ISO.get(pr, {}).get(sr_up)
    if codice_iso is not None and codice_iso in admin_citta:
        return False
    return sr_up not in admin_citta


def _segmenti_grezzi(loc: str | None) -> list[str]:
    testo = RE_PARENTESI_SEDI.sub(" ", RE_ENTITA_HTML.sub(" ", loc or ""))
    testo = RE_STOP_REMOTO.sub("", testo.strip())
    return [p.strip() for p in re.split(
        r"[,;|/]|\s*[–—]\s*|(?:\s+-\s*|\s*-\s+)", testo) if p.strip()]


def _sembra_via(testo: str) -> bool:
    if any(ch.isdigit() for ch in testo):
        return True
    tok = set(chiave_testo(testo).split())
    return bool(tok & (_VIA_INDICATORI | _PAROLE_NO_STATO | {
        "via", "rue", "strasse", "str", "calle", "carrer", "corso", "piazza",
        "weg", "gasse", "ring", "allee", "avenida", "av", "dr", "ct", "sq",
        "pkwy", "parkway", "cir", "circle", "pl", "ter", "tpke", "pike", "trl",
    }))


def _codice_admin1(gx: GeoIndici, cc: str | None, nome: str | None) -> str | None:
    if not cc or not nome or _sr_vuoto(nome):
        return None
    nk = chiave_testo(nome)
    if not nk or nk in _PAROLE_NO_STATO:
        return None
    mappa = gx.admin1_alias_per_cc.get(cc, {})
    if nk in mappa:
        canon = {c for c in mappa[nk]
                 if chiave_testo(gx.admin1_nome.get((cc, c))) == nk}
        if len(canon) == 1:
            return next(iter(canon))
        if len(mappa[nk]) == 1:
            return next(iter(mappa[nk]))
    up = nome.strip().upper()
    if RE_SOLO_CODICE.fullmatch(up):
        if up in _SUDDIVISIONI_ISO.get(cc, {}):
            return _SUDDIVISIONI_ISO[cc][up]
        cand = {cod for cc2, nome_admin in gx.sigla_a.get(up, set())
                if cc2 == cc
                for c2, cod in gx.admin1_per_nome.get(nome_admin, set())
                if c2 == cc}
        if len(cand) == 1:
            return next(iter(cand))
    return None


def _classe_c(gx: GeoIndici, loc: str, pr: str, nc: str | None,
              ncity: str | None) -> bool:
    """(C) La localita' nomina un paese (nome/alias gazetteer) != paese nuovo."""
    if not nc or not loc.strip():
        return False
    intero = chiave_testo(RE_STOP_REMOTO.sub("", RE_CAP.sub(" ", loc)).strip(" ."))
    if intero in gx.country_aliases:
        ccs = gx.country_aliases[intero]
        if nc in ccs or intero in gx.admin1_alias_per_cc.get(nc, {}):
            return False
        # Nome canonico di un altro paese («Australia» con feed CU/Matanzas):
        # se il resolver non ha scelto la citta' omonima in `nc` (new_city
        # nullo o diverso, come nel bug campione6), la localita' nomina un
        # paese diverso dal paese nuovo.
        if intero in gx.country_names and gx.country_names[intero] != nc and (
                ncity is None or chiave_testo(ncity) != intero):
            return True
        # Segmento singolo omonimo di una citta' del paese nuovo («Lebanon» US):
        # e' la citta', non il paese estero.
        return intero not in gx.city_alias_per_cc.get(nc, {})
    citta_nc = gx.city_alias_per_cc.get(nc, {})
    admin_nc = gx.admin1_alias_per_cc.get(nc, {})
    segs = _segmenti_grezzi(loc)
    ha_admin_altrove = any(
        chiave_testo(RE_CAP.sub(" ", s).strip(" .")) in admin_nc for s in segs[1:])
    for i, seg in enumerate(segs):
        pulito = RE_CAP.sub(" ", seg).strip(" .")
        ck = chiave_testo(pulito)
        if not ck or ck in gx.country_aliases and nc in gx.country_aliases[ck]:
            continue
        if ck in admin_nc or (nc == "GB" and ck in _CONTEE_GB_TUTTE):
            continue
        ccs = set(gx.country_aliases.get(ck, set()))
        if re.fullmatch(r"[A-Z]{2}", pulito):
            up = pulito.upper()
            # Sigla a 2 lettere MAIUSCOLA («Los Angeles, CA»): se e' admin1
            # del paese nuovo vale come stato, non come Canada/Laos/...
            if _codice_admin1(gx, nc, up) is None and up in gx.country_codes:
                ccs.add(up)
        ccs.discard(nc)
        if not ccs:
            continue
        # Nome omonimo di una citta' del paese nuovo («Malta, NY»,
        # «VA - Norfolk», «Lebanon» con feed US): e' la citta', non il paese.
        # Vale solo nello slot citta' (iniziale, o dopo prefisso ATS «ST -»),
        # mai nello slot paese dopo la virgola («Sydney, Australia»).
        if i == 0 and len(segs) >= 2 and re.fullmatch(r"[A-Z]{2,4}", segs[1].strip()) \
                and _codice_admin1(gx, nc, segs[1].strip()) is not None:
            continue
        slot_citta = i == 0 or (
            i == 1 and len(segs) == 2 and re.fullmatch(r"[A-Z]{2,4}", segs[0].strip())
            and _codice_admin1(gx, nc, segs[0].strip()) is not None)
        if slot_citta and ck in citta_nc and (
                chiave_testo(ncity or "") == ck or pr == nc
                or ha_admin_altrove or len(segs) == 1):
            continue
        return True
    return False


def _citta_unica_in_admin1(gx: GeoIndici, nc: str, ncity: str | None,
                           loc: str, cod_regione: str | None) -> bool:
    """La citta' scelta (o il primo segmento) esiste solo in `cod_regione`."""
    if not cod_regione:
        return False
    candidati = {chiave_testo(ncity or "")}
    segs = _segmenti_grezzi(loc)
    if segs:
        candidati.add(chiave_testo(RE_CAP.sub(" ", segs[0])))
    for ck in candidati:
        if not ck:
            continue
        coppie = gx.city_alias_per_cc.get(nc, {}).get(ck)
        if coppie and {c for c, _ in coppie} == {cod_regione}:
            return True
    return False


def _prova_regione_l(gx: GeoIndici, nc: str, sr: str | None, loc: str,
                     nstat: str | None, ncity: str | None) -> bool:
    if _evidenza_regione(gx, nc, sr, loc, nstat, ncity):
        return True
    cod_new = _codice_admin1(gx, nc, nstat)
    if cod_new and ncity:
        # Sigla minuscola in coda alla localita' con citta' coerente
        # («cameron la», «Daniken so»): prova di regione nel feed di testo.
        m = re.search(r"\b([a-z]{2,4})\s*$", loc)
        if (m and _codice_admin1(gx, nc, m.group(1).upper()) == cod_new
                and cod_new in gx.city_admin1.get((chiave_testo(ncity), nc), set())):
            return True
    return _citta_unica_in_admin1(gx, nc, ncity, loc, cod_new)


def _classe_l(gx: GeoIndici, loc: str, sr: str | None, pc: str | None,
              pstat: str | None, nc: str | None, nstat: str | None,
              ncity: str | None) -> bool:
    """(L) Regione nuova in conflitto con regione_db admin1 o con lo stato
    omografo del codice paese DB finto, senza prova in localita'/feed."""
    if not nc or not nstat or _prova_regione_l(gx, nc, sr, loc, nstat, ncity):
        return False
    cod_new = _codice_admin1(gx, nc, nstat)
    if cod_new is None:
        return False
    cod_old = _codice_admin1(gx, nc, pstat)
    if cod_old is not None and cod_old != cod_new:
        return True
    if pc and pc != nc and len(pc.strip()) == 2 and pc.strip().isalpha():
        cod_hom = _codice_admin1(gx, nc, pc.strip().upper())
        if cod_hom is not None and cod_hom == cod_new:
            return True
    return False


def _admin1_menzionati(gx: GeoIndici, nc: str, sr: str | None,
                       loc: str, ncity: str | None) -> set[str]:
    trovati: set[str] = set()
    mappa = gx.admin1_alias_per_cc.get(nc, {})
    if not mappa:
        return trovati
    ck_citta = chiave_testo(ncity or "")
    if sr and not _sr_vuoto(sr):
        for parte in re.split(r"[,;|/]", sr):
            parte = parte.strip()
            if not parte or _sembra_via(parte):
                # Indirizzo con via/civico: solo l'ultimo token maiuscolo
                # (cantone/stato in coda, es. «... 3003 Bern BE») e' leggibile.
                toks = re.findall(r"\b[A-Z]{2,4}\b", parte)
                if len(toks) == 1 and len(parte.split()) >= 2:
                    cod = _codice_admin1(gx, nc, toks[0])
                    if cod:
                        trovati.add(cod)
                continue
            ck = chiave_testo(RE_CAP.sub(" ", parte))
            if ck_citta and ck.startswith(ck_citta + " "):
                ck = ck[len(ck_citta):].strip()
            if ck in mappa:
                trovati |= set(mappa[ck])
            for tok in re.findall(r"\b[A-Z]{2,4}\b", parte):
                cod = _codice_admin1(gx, nc, tok)
                if cod:
                    trovati.add(cod)
    segs = _segmenti_grezzi(loc)
    for idx, seg in enumerate(segs):
        if idx == 0:
            # Prefisso ATS «PA - Washington»: il primo token e' lo stato,
            # il secondo la citta' (non vale per «Washington - Downtown»).
            if len(segs) >= 2 and ck_citta and chiave_testo(RE_CAP.sub(" ", segs[1])) == ck_citta:
                cod0 = _codice_admin1(gx, nc, RE_CAP.sub(" ", seg).strip(" ."))
                if cod0:
                    trovati.add(cod0)
            continue
        if _sembra_via(seg):
            continue
        ck = chiave_testo(RE_CAP.sub(" ", seg))
        if ck_citta and ck == ck_citta:
            continue
        if ck_citta and ck.startswith(ck_citta + " "):
            ck = ck[len(ck_citta):].strip()
        if ck in mappa:
            if (len(ck) == 2 and ck.upper() in gx.country_codes and ck.upper() != nc
                    and not _codice_admin1(gx, nc, ck.upper())):
                continue
            trovati |= set(mappa[ck])
        for tok in re.findall(r"\b[A-Z]{2,4}\b", seg):
            cod = _codice_admin1(gx, nc, tok)
            if cod:
                trovati.add(cod)
    if len(segs) == 1 and ck_citta:
        resto = chiave_testo(RE_CAP.sub(" ", segs[0]))
        if resto.startswith(ck_citta + " "):
            resto = resto[len(ck_citta):].strip()
            if resto in mappa:
                trovati |= set(mappa[resto])
    return trovati


def _classe_h(gx: GeoIndici, loc: str, sr: str | None, pr: str,
              nc: str | None, nstat: str | None, ncity: str | None) -> bool:
    """(H) Citta' nuova contraddetta da regione admin1 del paese nuovo o da
    contea GB, oppure omonima scelta senza conferma della contea dichiarata."""
    if not nc or not ncity:
        return False
    ck_ncity = chiave_testo(ncity)
    admin_citta = gx.city_admin1.get((ck_ncity, nc), set())
    menzionati = _admin1_menzionati(gx, nc, sr, loc, ncity)
    if admin_citta and menzionati and not (menzionati & admin_citta):
        # Coppia citta'+stato dichiarata dal feed e accettata dal resolver
        # («Warrington» + US/Pennsylvania, «La Molina» + PE/Lima Province):
        # le divergenze di copertura/codifica admin1 di GeoNames non sono H.
        segs = _segmenti_grezzi(loc)
        cod_sr = _codice_admin1(gx, nc, sr)
        cod_ns = _codice_admin1(gx, nc, nstat)
        if not (pr == nc and cod_sr and cod_sr == cod_ns and menzionati == {cod_sr}
                and len(segs) == 1 and chiave_testo(RE_CAP.sub(" ", segs[0])) == ck_ncity):
            # Stesso nome di base admin1 («Lima Province» vs «Lima region»).
            nomi_m = {re.sub(r"\b(province|region|department|state|of)\b", "",
                             gx.admin1_nome.get((nc, c), "")).strip().lower()
                      for c in menzionati}
            nomi_c = {re.sub(r"\b(province|region|department|state|of)\b", "",
                             gx.admin1_nome.get((nc, c), "")).strip().lower()
                      for c in admin_citta}
            if not (nomi_m & nomi_c):
                return True
    # Contee GB (in raw_state o segmenti di coda non stradali)
    contee = set()
    for parte in ([sr] if sr and not _sembra_via(sr) else []) + [
            s for s in _segmenti_grezzi(loc)[1:] if not _sembra_via(s)]:
        ck = chiave_testo(RE_CAP.sub(" ", parte or ""))
        if ck in _CONTEE_GB_TUTTE or ck.startswith("county "):
            contee.add(ck)
    if not contee:
        return False
    if nc != "GB":
        return pr == "GB"
    dist_ncity = " ".join(t for t in ck_ncity.split() if t not in _PREP_NOMI)
    dist_loc = " ".join(t for t in chiave_testo(loc).split() if t not in _PREP_NOMI)
    if dist_ncity and f" {dist_ncity} " in f" {dist_loc} ":
        return False
    segs = _segmenti_grezzi(loc)
    primo = chiave_testo(RE_CAP.sub(" ", segs[0])) if segs else ""
    alias_gb = gx.city_alias_per_cc.get("GB", {})
    return len(alias_gb.get(primo, ())) >= 2 or len(alias_gb.get(ck_ncity, ())) >= 2


def _classe_m2(gx: GeoIndici, loc: str, nc: str | None) -> bool:
    """(M2) Multi-sede con virgole, «oder/or/und/and» o «/» e >=2 citta'
    distinte del gazetteer. «Citta', Stato/Paese» conta come 1 sola citta'."""
    if not loc.strip():
        return False
    testo = RE_PARENTESI_SEDI.sub(" ", RE_ENTITA_HTML.sub(" ", loc)).strip()
    if chiave_testo(testo) in gx.country_aliases:
        return False
    parti = [p for p in RE_SPLIT_M2.split(testo) if p and p.strip()]
    if len(parti) < 2:
        return False
    nomi_citta_distinti: set[str] = set()
    parti_con_citta = 0
    admin_nc = gx.admin1_alias_per_cc.get(nc or "", {})
    for idx, parte in enumerate(parti):
        if RE_PIPE_COORD.search(parte) or _sembra_via(parte):
            continue
        pulito = RE_CAP.sub(" ", re.sub(r"^\s*\d{2,3}\s*-\s*", "", parte)).strip(" .")
        ccs = [nc] if nc else list(gx.country_codes)
        # Togli le sigle admin1 MAIUSCOLE in coda («Pfaffikon SZ», «Sydney
        # NSW», «Baton Rouge, LA» -> LA non e' l'alias di Los Angeles).
        grezzi = pulito.split()
        tolta_sigla = False
        while grezzi and re.fullmatch(r"[A-Z]{2,4}", grezzi[-1]) and any(
                _codice_admin1(gx, cc, grezzi[-1]) is not None for cc in ccs):
            grezzi.pop()
            tolta_sigla = True
        ck_parte = chiave_testo(" ".join(grezzi))
        if not ck_parte or ck_parte in gx.country_aliases:
            continue
        # Slot regione dopo virgola («El Segundo, California, United States»,
        # «Albany, New York»): un admin1 senza sigla in coda non e' una 2a sede.
        if (idx > 0 and not tolta_sigla and ck_parte in admin_nc and nomi_citta_distinti
                and (idx == len(parti) - 1
                     or chiave_testo(parti[idx + 1]) in gx.country_aliases)):
            continue
        canon_parte: set[str] = set()
        for cc in ccs:
            if ck_parte not in gx.city_names_per_cc.get(cc, ()) and len(ck_parte) < 3:
                continue
            coppie = gx.city_alias_per_cc.get(cc, {}).get(ck_parte)
            if coppie:
                for _cod, canon in coppie:
                    canon_parte.add(canon)
        if canon_parte:
            parti_con_citta += 1
            nomi_citta_distinti |= canon_parte
    return parti_con_citta >= 2 and len(nomi_citta_distinti) >= 2


def classifica_riga(riga: dict, gx: GeoIndici, *, nuove: bool = True) -> frozenset[str]:
    """Classi T/S/M/F (+ C/L/H/M2 se ``nuove``) di una riga del dry-run."""
    loc = riga.get("location") or ""
    pr = gx.norm_paese(riga.get("paese_raw"))
    sr = riga.get("stato_raw")
    pc = riga.get("prev_country")
    pstat = riga.get("prev_state")
    nc = riga.get("new_country")
    nstat = riga.get("new_state")
    ncity = riga.get("new_city")

    classi: set[str] = set()

    # (T) territorio nel feed + esito sovrano
    terr = _territorio_da_testo(sr) or _territorio_da_testo(loc)
    if terr is None and riga.get("paese_raw") and pr in SOVRANO:
        terr = pr
    if terr is not None and nc == SOVRANO.get(terr):
        classi.add("T")

    # (M) multi-sede (entita' HTML tolte; pipe lat|lon sola non basta)
    loc_pulita = RE_ENTITA_HTML.sub(" ", loc)
    if RE_MULTI.search(loc_pulita) and not (
            RE_PIPE_COORD.search(loc_pulita)
            and not re.search(r"[;]|locations?", loc_pulita, re.IGNORECASE)):
        classi.add("M")

    # (F) paese feed in conflitto con regione DB coerente, senza evidenza feed
    if pr and pc and pr != pc and nc == pr and pstat:
        admins = {cc for cc, _ in gx.admin1_per_nome.get(chiave_testo(pstat), set())}
        if pc in admins and pr not in admins and not _evidenza_paese(gx, pr, sr, loc):
            classi.add("F")

    # (S) stato dedotto senza prova
    if nstat and not _evidenza_regione(gx, pr, sr, loc, nstat, ncity):
        conflitto = _conflitto_s(gx, pr, sr, ncity)
        # ambiguita' sui candidati citta' (nomi n-gram della localita' inclusi:
        # quando la citta' scritta e' NULL il rischio e' nel token della
        # localita', es. «Malvern» rc=US -> regione a caso fra omonimi)
        candidati = {c for c in {chiave_testo(ncity or "")} |
                     set(chiave_testo(loc or "").split()) if len(c) >= 4}
        ambigua = bool(pr and candidati and any(
            len(gx.city_admin1.get((c, pr), set())) >= 2 for c in candidati))
        if conflitto or ambigua:
            classi.add("S")

    if nuove:
        if _classe_c(gx, loc, pr, nc, ncity):
            classi.add("C")
        if _classe_l(gx, loc, sr, pc, pstat, nc, nstat, ncity):
            classi.add("L")
        if _classe_h(gx, loc, sr, pr, nc, nstat, ncity):
            classi.add("H")
        if _classe_m2(gx, loc, nc):
            classi.add("M2")

    return frozenset(classi)


def _sha256(percorso: Path) -> str:
    h = hashlib.sha256()
    with percorso.open("rb") as f:
        for blocco in iter(lambda: f.read(1 << 20), b""):
            h.update(blocco)
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    base = Path("/mnt/HC_Volume_106941692/fix-paese")
    ap.add_argument("--sicuro", default=str(base / "insieme-sicuro-20261216.txt.gz"))
    ap.add_argument("--righe", default=str(base / "giro5-salva-righe-20261216.jsonl.gz"))
    ap.add_argument("--parquet", default=str(base / "placeholder" / "confronto-finale.parquet"))
    ap.add_argument("--snapshot", default="/opt/nivult/wave3-snapshots/geonames.sqlite3")
    ap.add_argument("--out", default=str(base / "insieme-sicuro-stretto2-20261216.txt.gz"))
    ap.add_argument("--meta", default=str(base / "insieme-sicuro-stretto2-meta-20261216.json"))
    ap.add_argument("--esempi", default=str(base / "fix-paese-stretto2-esempi-20261216.json"))
    ap.add_argument("--top", type=int, default=20)
    args = ap.parse_args()

    classi_tutte = ("T", "S", "M", "F", "C", "L", "H", "M2")
    with gzip.open(args.sicuro, "rt", encoding="utf-8") as f_sicuri:
        sicuri = {r.strip() for r in f_sicuri if r.strip()}
    gx = GeoIndici(args.snapshot)
    print(f"sicuri={len(sicuri)} admin1={len(gx.admin1_per_nome)} "
          f"city={len(gx.city_admin1)} paesi={len(gx.country_names)}", flush=True)

    # n_var per chiave variante (loc, raw_country, raw_state, old_db)
    import duckdb
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=1")
    n_var_per_chiave: dict[tuple, int] = {}
    for r in con.execute(f"""
        SELECT loc, raw_country, raw_state, old_db, n_var
          FROM read_parquet('{args.parquet}') WHERE insieme_sicuro
    """).fetchall():
        n_var_per_chiave[(r[0] or "", r[1], r[2], r[3])] = int(r[4] or 0)
    con.close()

    per_classe_job: Counter = Counter()
    per_classe_chiavi: dict[str, set[tuple]] = {c: set() for c in classi_tutte}
    per_classe_righe: dict[str, list[dict]] = {c: [] for c in classi_tutte}
    chiavi_escluse: set[tuple] = set()
    job_esclusi: set[str] = set()
    job_totali = 0
    per_regola_esclusi: Counter = Counter()
    overlap: Counter = Counter()
    sottotipi: Counter = Counter()

    def aggiorna(r: dict, classi: frozenset[str]) -> None:
        chiave = (r.get("location") or "", r.get("paese_raw"),
                  r.get("stato_raw"), r.get("prev_country"))
        if classi:
            job_esclusi.add(r["job_id"])
            chiavi_escluse.add(chiave)
            per_regola_esclusi[r["regola"]] += 1
            overlap["+".join(sorted(classi))] += 1
            for c in classi:
                per_classe_job[c] += 1
                per_classe_chiavi[c].add(chiave)
                per_classe_righe[c].append({**r, "n_var": n_var_per_chiave.get(chiave, 0)})
        if "S" in classi:
            sottotipi["S_contraddittorio" if _conflitto_s(
                gx, gx.norm_paese(r.get("paese_raw")), r.get("stato_raw"),
                r.get("new_city")) else "S_ambigua"] += 1

    with gzip.open(args.righe, "rt", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r["job_id"] not in sicuri:
                continue
            job_totali += 1
            aggiorna(r, classifica_riga(r, gx))

    stretti = sicuri - job_esclusi
    out = Path(args.out)
    with gzip.open(out, "wt", encoding="utf-8") as f:
        for jid in sorted(stretti):
            f.write(jid + "\n")

    meta = {
        "data": "2026-12-17",
        "versione": "stretto2",
        "fonte": {"sicuro": args.sicuro, "righe": args.righe,
                  "parquet": args.parquet, "snapshot": args.snapshot},
        "job_sicuri": len(sicuri),
        "job_sicuri_con_riga": job_totali,
        "job_esclusi": len(job_esclusi),
        "job_stretti": len(stretti),
        "sotto_300000": len(stretti) < 300_000,
        "sha256_stretto": _sha256(out),
        "per_classe": {
            c: {
                "job": per_classe_job[c],
                "n_var_su_chiavi_toccate": sum(
                    n_var_per_chiave.get(k, 0) for k in per_classe_chiavi[c]),
            } for c in classi_tutte
        },
        "sottotipi_S": dict(sottotipi),
        "per_regola_esclusi": dict(per_regola_esclusi),
        "overlap_righe": dict(overlap),
    }
    Path(args.meta).write_text(json.dumps(meta, ensure_ascii=False, indent=2))

    esempi = {}
    for c in classi_tutte:
        per_chiave: dict[tuple, dict] = {}
        for r in per_classe_righe[c]:
            chiave = (r.get("location") or "", r.get("paese_raw"),
                      r.get("stato_raw"), r.get("prev_country"))
            if chiave not in per_chiave or r["n_var"] > per_chiave[chiave]["n_var"]:
                per_chiave[chiave] = r
        esempi[c] = sorted(per_chiave.values(), key=lambda r: -r["n_var"])[:args.top]
    Path(args.esempi).write_text(json.dumps(esempi, ensure_ascii=False, indent=1,
                                            default=str))
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
