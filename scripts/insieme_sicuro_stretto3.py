"""Insieme sicuro STRETTO3 (giro 8, 17/12/2026): esclusioni D/G1/G2/G3/G4/G5.

Parte dallo stretto2 DB-verificato (227.028 job) e toglie i domini nominati
dalla diagnosi 17/12 (feed hardcoded .be->NL, errori R1-R4, non decidibili,
segnali deboli non letti a mano) piu' cinque classi generali:

- D (domini/segnali deboli): korianjobs.be, werkenbijgamma.be,
  americanveterinarygroup, schillingconsulting.ch, norman, wzzaif.com,
  foxjobsgcc.com, syntony.co.uk, stage.nl, airswift.com (CAP interni sporchi);
  jobtarget.com solo sulla convenzione PR (new_country=PR, o prev=PR con CAP
  006/007/009); accorhotel solo QA->ID.
- G1 (feed vs TLD+CAP): il sito ha TLD nazionale X, il feed/paese nuovo
  dichiara Y != X (e Y non e' un territorio sovrano di X), e il CAP e' nel
  formato di X e NON in quello di Y (es. .be + CAP 4 cifre + feed NL).
- G2 (sigla cantone/stato letta come paese in R1-R4): new_country e' anche
  sigla admin1 di X != new_country (SH->CH, CO->US, IL/PA->US...) e la riga
  ha prova indipendente di X (TLD+DB, stato_raw, prev_state, CAP), senza
  conferma di new_country in CAP/TLD/localita'.
- G3 (omonimo smentito dal CAP in R1-R4): il CAP e' valido, contraddice
  new_country ed e' corroborato per X (TLD, stato_raw/prev_state, prev_country);
  la citta' (o regione) scritta in localita' esiste in X (La Haye+50250->FR
  non NL; Freiburg+79100->DE non CH; Scotland+G2 1BP->GB non US/PA).
- G4 (token remoto letto come toponimo in R1-R4, senza feed paese):
  «Fully remote»->Fully/CH, «Remote (UK)»->Uk/RU, «Remote (EU)»->Eu/FR o TO,
  «Remote, <sigla stato US>»->paese omonimo (PA/VA/MA/MN/GH...),
  «Remote - No clearance»->FO.
- G5 (prev coerente confermato dalla localita' in R1-R4): prev_country+
  prev_state+prev_city coerenti e localita' «<sigla prev_state>, <prev_city>»
  (es. «RI, Warwick») o «<prev_city> (Remote)» (es. «Rivers (Remote)»), ma
  new_country contraddice prev_country.

Sola lettura di file (parquet/jsonl.gz/GeoNames SQLite): NESSUN accesso a
Postgres. Uso:
    python scripts/insieme_sicuro_stretto3.py
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from insieme_sicuro_stretto import (
    RE_CAP,
    SOVRANO,
    GeoIndici,
    _sembra_via,
    chiave_testo,
)
from nivult.ats.geonames import _SUDDIVISIONI_ISO, configura_snapshot, resolver_globale

BASE = Path("/mnt/HC_Volume_106941692/fix-paese")
DIAG = BASE / "diagnosi-paese-20261217"
SHA256_STRETTO2 = "697cd294dfbfb9c5e33ea6281213b1cfc19ebc34c37f7435e8cdb93c108ef60a"

SOSPETTE_44 = frozenset({
    "CO", "CA", "IN", "DE", "PA", "AL", "GA", "MD", "ID", "IL", "LA", "MA",
    "ME", "MT", "NE", "SC", "SD", "TN", "MX", "JE", "BZ", "LB", "ST", "FO",
    "GN", "TK", "NF", "IM", "JM", "VC", "GD", "MS", "MQ", "GP", "RE", "SK",
    "TO", "NI", "OM", "KE", "BY", "AF", "GR", "RU",
})
MICRO_ISO = SOSPETTE_44 | {
    "SH", "KY", "NC", "GG", "GI", "MT", "CY", "MC", "SM", "VA", "AD", "LI",
    "BL", "PM", "WF", "TF", "BV", "SJ", "UM", "AS", "GU", "VI", "MP", "PW",
    "MH", "FM", "TV", "NR", "NU", "CK", "PN", "CX", "CC", "HM", "GS", "IO",
    "VG", "TC", "AI", "FK", "AW", "CW", "SX", "BQ", "GL", "AX", "XK",
}
DOMINI_INTERI = frozenset({
    "korianjobs.be", "werkenbijgamma.be", "americanveterinarygroup",
    "schillingconsulting.ch", "norman", "wzzaif.com", "foxjobsgcc.com",
    "syntony.co.uk", "stage.nl", "airswift.com",
})
PLATFORM_HOSTS = frozenset({
    "personio.de", "personio.com", "softgarden.de", "softgarden.io",
    "teamtailor.com", "workable.com", "greenhouse.io", "lever.co",
    "ashbyhq.com", "recruitee.com", "werecruit.io", "bamboohr.com",
    "smartrecruiters.com", "myworkdayjobs.com", "icims.com", "jobvite.com",
    "jazzhr.com", "breezy.hr", "careers-page.com", "applitrack.com",
    "varbi.com", "talent.com", "indeed.com", "linkedin.com",
    "successfactors.com", "oraclecloud.com", "taleo.net",
    "cornerstoneondemand.com", "eploy.com", "vincere.io", "hiringthing.com",
    "traffit.com", "pinpointhq.com", "comeet.com", "recruiterbox.com",
    "jibe.com", "phenompeople.com", "eightfold.ai", "avature.net",
    "gr8people.com", "gem.com", "hirevue.com", "modernhire.com",
})
TLD_CC = {
    "be": "BE", "nl": "NL", "de": "DE", "at": "AT", "ch": "CH", "fr": "FR",
    "uk": "GB", "gb": "GB", "ie": "IE", "ca": "CA", "au": "AU", "nz": "NZ",
    "it": "IT", "es": "ES", "pt": "PT", "pl": "PL", "cz": "CZ", "sk": "SK",
    "hu": "HU", "ro": "RO", "gr": "GR", "se": "SE", "no": "NO", "dk": "DK",
    "fi": "FI", "lu": "LU", "us": "US", "jp": "JP", "cn": "CN", "in": "IN",
    "br": "BR", "ar": "AR", "mx": "MX", "cl": "CL", "co": "CO", "za": "ZA",
    "ma": "MA", "sa": "SA", "ae": "AE", "il": "IL", "kr": "KR", "sg": "SG",
    "my": "MY", "th": "TH", "vn": "VN", "id": "ID", "ph": "PH", "eg": "EG",
    "ng": "NG", "ke": "KE", "ru": "RU", "tr": "TR", "ua": "UA", "bg": "BG",
    "hr": "HR", "rs": "RS", "si": "SI", "ee": "EE", "lv": "LV", "lt": "LT",
    "is": "IS", "mt": "MT", "cy": "CY", "li": "LI", "mc": "MC", "ad": "AD",
    "sm": "SM", "va": "VA", "by": "BY", "kz": "KZ", "qa": "QA", "bh": "BH",
    "kw": "KW", "om": "OM", "jo": "JO", "lb": "LB", "pk": "PK", "bd": "BD",
    "lk": "LK", "np": "NP", "gh": "GH", "tz": "TZ", "ug": "UG", "et": "ET",
    "dz": "DZ", "tn": "TN", "ly": "LY", "sd": "SD", "sn": "SN", "ci": "CI",
    "cm": "CM", "rw": "RW", "zm": "ZM", "zw": "ZW", "bw": "BW", "na": "NA",
    "mu": "MU", "cr": "CR", "pa": "PA", "pe": "PE", "uy": "UY", "py": "PY",
    "bo": "BO", "ec": "EC", "ve": "VE", "gt": "GT", "hn": "HN", "sv": "SV",
    "ni": "NI", "cu": "CU", "do": "DO", "pr": "PR", "jm": "JM", "tt": "TT",
    "bs": "BS",
}
TLD_GENERIC = frozenset({
    "com", "net", "org", "io", "ai", "co", "me", "tv", "cv", "jobs", "dev",
    "app", "info", "biz", "xyz", "tech", "online", "site", "cloud", "digital",
    "world", "work", "careers", "network", "software", "engineering",
    "systems", "solutions", "group", "agency", "today", "zone", "link",
    "live", "hub", "space", "team", "email", "tools", "data", "codes", "eu",
})
SECONDI_LIVELLI = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au",
    "co.nz", "co.jp", "co.kr", "com.cn", "com.hk", "com.tw", "com.sg",
    "com.my", "co.th", "co.id", "com.vn", "co.in", "co.za", "com.br",
    "com.mx", "com.ar", "com.co", "com.cl", "com.pe", "com.tr", "co.il",
    "co.ma", "co.ke", "com.ng", "com.eg", "com.sa", "com.ae", "co.cr",
    "com.pa", "com.gt", "com.hn", "com.ni", "com.sv", "com.do", "com.pr",
    "com.ve", "com.ec", "com.uy", "com.py", "com.bo", "co.tz", "co.ug",
    "com.gh", "co.zw", "co.zm", "co.mz", "co.ao", "co.mg", "co.mu",
    "co.bw", "co.ls", "co.sz", "com.fj", "co.pg",
})
CAP_5_PAESI = frozenset({
    "US", "PR", "DO", "MX", "FR", "ES", "IT", "DE", "FI", "PE", "TH", "MA",
    "TR", "EG", "ID", "KR", "TW", "KZ", "UA", "BY", "RS", "BA", "ME", "GT",
    "HN", "SV", "NI", "CR", "UY", "DZ", "TN", "NG", "KE", "ZM", "GR",
})
PLACEHOLDER_CAP = frozenset({
    "00000", "99999", "0000", "9999", "000", "1", "-", "n/a", "na", "none",
    "null", "tbc",
})
RE_CAP_4 = re.compile(r"^\d{4}$")
RE_CAP_5 = re.compile(r"^\d{5}$")
RE_STATE_REMOTE_1 = re.compile(r"^\s*(?:state\s+of\s+)?([A-Z]{2})\s*[-–—,]?\s*remote\b")
RE_STATE_REMOTE_2 = re.compile(r"^\s*remote\s*,\s*([A-Z]{2})(?:\s*,\s*([A-Z]{2}))?\s*$", re.IGNORECASE)
RE_STATE_REMOTE_3 = re.compile(r"^\s*remote\s*\(\s*([A-Z]{2})\s*\)\s*$")
PROV_NL = frozenset({"zld", "ov", "ge", "li", "nb", "nh", "zh", "ut", "gr", "dr"})


def sha256_file(percorso: Path) -> str:
    h = hashlib.sha256()
    with percorso.open("rb") as f:
        for blocco in iter(lambda: f.read(1 << 20), b""):
            h.update(blocco)
    return h.hexdigest()


def scrivi_gz_deterministico(percorso: Path, righe: list[str]) -> None:
    with percorso.open("wb") as raw, gzip.GzipFile(
            filename="", mode="wb", fileobj=raw, mtime=0) as gz:
        for r in righe:
            gz.write((r + "\n").encode("utf-8"))


def tld_nazionale(url: str | None, slug: str | None) -> str | None:
    host = (urlparse(url or "").hostname or "").lower()
    host = host.removeprefix("www.")
    dom = host
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in SECONDI_LIVELLI:
        dom = ".".join(parts[-3:])
    elif len(parts) >= 2:
        dom = ".".join(parts[-2:])
    if dom in PLATFORM_HOSTS or not dom:
        dom = (slug or "").strip().lower() if slug and "." in slug else ""
        if dom in PLATFORM_HOSTS:
            return None
    if "." not in dom:
        return None
    tld = dom.rsplit(".", 1)[-1]
    if tld in TLD_GENERIC:
        return None
    return TLD_CC.get(tld)


def cap_paesi(cap: str | None) -> set[str]:
    if not cap:
        return set()
    c = cap.strip()
    if not c or c.lower() in PLACEHOLDER_CAP or re.fullmatch(r"0+", c):
        return set()
    out: set[str] = set()
    if re.match(r"^\d{4}\s?[A-Z]{2}$", c, re.IGNORECASE):
        out.add("NL")
    if re.match(r"^[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}$", c, re.IGNORECASE):
        out.add("GB")
    if re.match(r"^[A-Z]\d[A-Z]\s?\d[A-Z]\d$", c, re.IGNORECASE):
        out.add("CA")
    if re.match(r"^[AC-FHKNPRTV-Y]\d{2}\s?[0-9AC-FHKNPRTV-Y]{4}$", c, re.IGNORECASE):
        out.add("IE")
    if re.match(r"^\d{5}-?\d{3}$", c):
        out.add("BR")
    if re.match(r"^\d{2}-\d{3}$", c):
        out.add("PL")
    if re.match(r"^\d{3}[ -]?\d{2}$", c):
        out.update({"CZ", "SK", "SE", "GR"})
    if re.match(r"^\d{3}-\d{4}$", c):
        out.add("JP")
    if re.match(r"^\d{4}-\d{3}$", c):
        out.add("PT")
    if RE_CAP_5.match(c):
        out.update(CAP_5_PAESI)
        n = int(c)
        if 1000 <= n <= 52999:
            out.add("ES")
        if 10000 <= n <= 99999:
            dom = {"971": "GP", "972": "MQ", "973": "GF", "974": "RE",
                   "976": "YT", "978": "MF"}.get(c[:3])
            if dom:
                out.add(dom)
            if c.startswith("97133"):
                out.add("BL")
            if c.startswith("975"):
                out.add("PM")
            if c.startswith("987"):
                out.add("PF")
            if c.startswith("988"):
                out.add("NC")
    if RE_CAP_4.match(c):
        n = int(c)
        if 1000 <= n <= 9999:
            out.update({"BE", "CH", "AT", "LU", "DK", "NO", "AL", "MK",
                        "AR", "PA", "VE", "BO", "PY", "MZ", "AO", "IS", "HT", "FJ"})
        if n >= 2000:
            out.update({"AU", "NZ"})
        out.add("ZA")
        if 9485 <= n <= 9498:
            out.add("LI")
    return out


def _e_admin1_di(gx: GeoIndici, x: str, valore: str | None) -> bool:
    if not valore:
        return False
    v = valore.strip()
    if not v or chiave_testo(v) in {"state", "region", "province", "n a", "na",
                                    "none", "null", "other non us"}:
        return False
    if gx.admin1_da_sigla(x, v.upper()) is not None:
        return True
    vk = chiave_testo(v)
    if any(c == x for c, _ in gx.admin1_per_nome.get(vk, set())):
        return True
    mappa = gx.admin1_alias_per_cc.get(x, {})
    return vk in mappa and len(vk) > 2


def _segmenti_puliti(loc: str) -> list[str]:
    testo = re.sub(r"\([^()]*\)", " ", loc or "")
    parti = re.split(r"[,;|/]|\s+-\s+|\s*[–—]\s*", testo)
    out = []
    for p in parti:
        if not p or not p.strip() or _sembra_via(p):
            continue
        pulito = chiave_testo(RE_CAP.sub(" ", p))
        if pulito:
            out.append(pulito)
    return out


def _citta_in_paese(gx: GeoIndici, x: str, loc: str, ncy: str | None) -> str | None:
    segs = _segmenti_puliti(loc)
    candidati = ([chiave_testo(ncy)] if ncy else []) + segs
    for cand in candidati:
        if cand and cand in gx.city_alias_per_cc.get(x, {}):
            return cand
    if segs:
        primo = segs[0]
        pref = [c for c in gx.city_names_per_cc.get(x, set())
                if c.startswith((primo + " ", primo + "-"))]
        if pref:
            return f"{primo}~{min(pref)}"
    return None


def _indice_sigle_admin1(gx: GeoIndici) -> dict[str, set[str]]:
    code_to_countries: dict[str, set[str]] = defaultdict(set)
    for sig, coppie in gx.sigla_a.items():
        if len(sig) == 2:
            for cc, _nome in coppie:
                code_to_countries[sig].add(cc)
    for cc, m in _SUDDIVISIONI_ISO.items():
        for sig in m:
            if len(sig) == 2:
                code_to_countries[sig].add(cc)
    return dict(code_to_countries)


def classifica_stretto3(r: dict, gx: GeoIndici, code_to_countries: dict[str, set[str]],
                        resolver=None) -> dict[str, str]:
    """Ritorna {classe: motivo} per le classi D/G1/G2/G3/G4/G5 attive sulla riga."""
    loc = r.get("location") or ""
    loc_k = chiave_testo(loc)
    pr = r.get("paese_raw")
    sr = r.get("stato_raw")
    pc = r.get("prev_country")
    ps = r.get("prev_state")
    pcy = r.get("prev_city")
    nc = r.get("new_country")
    ncy = r.get("new_city")
    slug = (r.get("slug_dominio") or r.get("slug") or "").strip().lower()
    url = r.get("url")
    cap = r.get("postal_code")
    tcc = tld_nazionale(url, slug)
    fcc = gx.norm_paese(pr) or (nc if not pr else "")
    cap_s = (cap or "").strip()
    cap_valido = bool(cap_s) and len(cap_s) > 2 and chiave_testo(cap_s) not in {loc_k, chiave_testo(ncy)}
    cev = cap_paesi(cap_s) if cap_valido else set()
    out: dict[str, str] = {}

    # D — domini nominati e segnali deboli
    if slug in DOMINI_INTERI:
        out["D"] = f"dominio:{slug}"
    elif slug == "jobtarget.com" and (nc == "PR" or (pc == "PR" and cap_s.startswith(("006", "007", "009")))):
        out["D"] = "dominio:jobtarget.com(convenzione PR)"
    elif slug in {"accorhotel", "accorhotel.com"} and pc == "QA" and nc == "ID":
        out["D"] = "debole:accorhotel(QA->ID)"

    # G1 — feed/paese nuovo != TLD nazionale, CAP nel formato del TLD e non dichiarato
    if (tcc and nc and tcc != nc and SOVRANO.get(nc) != tcc
            and (not fcc or (fcc != tcc and SOVRANO.get(fcc) != tcc))
            and tcc in cev and nc not in cev and (not fcc or fcc not in cev)
            and not (nc == "NL" and set(loc_k.split()) & PROV_NL)):
        out["G1"] = f"tld={tcc},feed={fcc}->{nc},cap={cap_s}"

    if r.get("regola") != "R1_R2_R3_R4_localita_esplicita" or not nc:
        return out

    # G3 — citta'/regione con omonimo in X quando il CAP contraddice new_country
    if cap_valido and cev and nc not in cev:
        for x in sorted(cev):
            if x == nc or SOVRANO.get(nc) == x:
                continue
            corroborato = (
                tcc == x
                or _e_admin1_di(gx, x, sr)
                or _e_admin1_di(gx, x, ps)
                or (ps and len(ps.strip()) == 2 and ps.strip().upper() == x)
                or (pc == x and tcc in (None, x))
            )
            if not corroborato:
                continue
            omonimo = _citta_in_paese(gx, x, loc, ncy)
            if omonimo is None:
                for s in _segmenti_puliti(loc):
                    if _e_admin1_di(gx, x, s):
                        omonimo = f"admin1:{s}"
                        break
            if omonimo:
                out["G3"] = f"cap={cap_s}->{x},omonimo={omonimo}"
                break

    # G2 — sigla cantone/stato letta come paese in R1-R4
    if nc in MICRO_ISO and "G3" not in out and nc not in cev and tcc != nc:
        e_micro = nc not in SOSPETTE_44 or nc in {"JE", "BZ", "IM", "FO", "NF", "TK", "NC", "JM", "SH"}
        for x in sorted(code_to_countries.get(nc, set()) - {nc}):
            prova = None
            if tcc == x and (pc == x or _e_admin1_di(gx, x, sr) or _e_admin1_di(gx, x, ps)):
                prova = f"tld=.{x.lower()}+db={x}"
            elif _e_admin1_di(gx, x, sr):
                prova = f"sr={sr}"
            elif _e_admin1_di(gx, x, ps):
                prova = f"ps={ps}"
            elif x in cev and nc not in cev:
                prova = f"cap={cap_s}"
            if not prova:
                continue
            if not e_micro:
                raw_segs = [s.strip() for s in re.split(r"[,;|/()]|\s+-\s+", loc) if s.strip()]
                if any(_e_admin1_di(gx, nc, s) for s in raw_segs[1:]):
                    continue
                if re.match(rf"^{re.escape(nc)}-[A-Z]{{2}}-", loc.upper()):
                    continue
                if _citta_in_paese(gx, nc, loc, ncy) is not None:
                    continue
            else:
                if _citta_in_paese(gx, nc, loc, ncy) is not None:
                    continue
            omonimo = _citta_in_paese(gx, x, loc, ncy)
            if omonimo:
                out["G2"] = f"new={nc} e' sigla admin1 di {x} ({prova}, loc_citta={omonimo})"
                break

    # G4 — token remoto/macro-area letto come toponimo in R1-R4 (senza feed paese)
    pr_vuoto_o_eu = not pr or pr.strip().upper() in {"EU", "EUROPEAN UNION"}
    if pr_vuoto_o_eu and resolver is not None:
        motivo_g4 = None
        if re.search(r"\bfully[- ]remote\b", loc, re.IGNORECASE) and nc == "CH":
            motivo_g4 = "fully-remote->Fully/CH"
        elif re.search(r"\bremote\s*\(\s*uk\s*\)", loc, re.IGNORECASE) and nc == "RU":
            motivo_g4 = "remote(uk)->Uk/RU"
        elif (re.search(r"\bremote\b", loc, re.IGNORECASE) and re.search(r"\beu\b", loc, re.IGNORECASE)
              and (nc == "TO" or (nc == "FR" and (ncy or "").lower() == "eu"))):
            motivo_g4 = f"remote-eu->{nc}/{ncy}"
        elif re.search(r"\bremote\s*-\s*no\s+clearance\b", loc, re.IGNORECASE) and nc == "FO":
            motivo_g4 = "remote-no-clearance->FO"
        elif not sr:
            m = RE_STATE_REMOTE_1.match(loc) or RE_STATE_REMOTE_2.match(loc) or RE_STATE_REMOTE_3.match(loc)
            if m:
                sigle = [g.upper() for g in m.groups() if g]
                if (len(sigle) == 1 and resolver._suddivisioni_da_codice(sigle[0], "US")
                        and nc != "US" and pc in (None, "US", "PA")):
                    motivo_g4 = f"remote-{sigle[0]}->{nc}/{ncy}"
        if motivo_g4:
            out["G4"] = motivo_g4

    # G5 — prev coerente confermato dalla localita' in R1-R4, contraddetto da new_country
    if pc and ps and pc != nc and resolver is not None:
        ps_pulito = re.sub(r"\s+state$", "", ps.strip(), flags=re.IGNORECASE)
        st = resolver._stato(ps_pulito, pc)
        if st is not None:
            m = re.match(r"^\s*([A-Z]{2})\s*[,–—-]\s*([^,;|/]+)$", loc)
            if m and resolver._suddivisioni_da_codice(m.group(1), pc):
                if pcy and m.group(2).strip().casefold() == pcy.strip().casefold():
                    out["G5"] = f"loc={loc!r} conferma {pc}/{ps}/{pcy} -> {nc}"
            elif pcy and re.match(r"^\s*" + re.escape(pcy) + r"\s*\(remote\)\s*$", loc, re.IGNORECASE):
                out["G5"] = f"loc={loc!r} conferma {pc}/{ps}/{pcy} -> {nc}"
    return out


def gruppo_prev(prev: str | None) -> str:
    if prev is None:
        return "vuoto"
    return "finto" if prev in SOSPETTE_44 else "verosimile"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stretto2", default=str(BASE / "insieme-sicuro-stretto2-20261216.txt.gz"))
    ap.add_argument("--riparazioni", default=str(DIAG / "riparazioni.parquet"))
    ap.add_argument("--dettagli", default=str(DIAG / "dettagli.parquet"))
    ap.add_argument("--snapshot", default="/opt/nivult/wave3-snapshots/geonames.sqlite3")
    ap.add_argument("--out", default=str(BASE / "insieme-sicuro-stretto3-20261217.txt.gz"))
    ap.add_argument("--meta", default=str(BASE / "insieme-sicuro-stretto3-meta-20261217.json"))
    ap.add_argument("--esempi", default=str(BASE / "fix-paese-stretto3-esempi-20261217.json"))
    args = ap.parse_args()

    sha2 = sha256_file(Path(args.stretto2))
    if sha2 != SHA256_STRETTO2:
        raise SystemExit(f"sha256 stretto2 inatteso: {sha2}")

    configura_snapshot(args.snapshot)
    resolver = resolver_globale()
    gx = GeoIndici(args.snapshot)
    c2c = _indice_sigle_admin1(gx)

    import duckdb
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=1")
    with gzip.open(args.stretto2, "rt", encoding="utf-8") as f:
        stretto2_ids = sorted({r.strip() for r in f if r.strip()})
    con.execute("CREATE TABLE s2 (job_id VARCHAR PRIMARY KEY)")
    con.executemany("INSERT INTO s2 VALUES (?)", [(j,) for j in stretto2_ids])
    rows = con.execute(f"""
        SELECT r.job_id, r.regola, r.location, r.paese_raw, r.stato_raw,
               r.prev_country, r.prev_state, r.prev_city, r.new_country,
               r.new_state, r.new_city,
               d.slug_dominio, d.url, d.postal_code, d.title
          FROM read_parquet('{args.riparazioni}') r
          JOIN s2 USING (job_id)
          LEFT JOIN read_parquet('{args.dettagli}') d USING (job_id)
    """).fetchall()
    con.close()
    if len(rows) != len(stretto2_ids):
        raise SystemExit(f"righe riparazioni ({len(rows)}) != stretto2 ({len(stretto2_ids)})")

    priorita = ("D", "G1", "G2", "G3", "G4", "G5")
    esclusi: dict[str, dict] = {}
    overlap: Counter = Counter()
    per_classe_raw: Counter = Counter()
    esempi: dict[str, dict[tuple, dict]] = {c: {} for c in priorita}

    for t in rows:
        r = dict(zip(
            ["job_id", "regola", "location", "paese_raw", "stato_raw",
             "prev_country", "prev_state", "prev_city", "new_country",
             "new_state", "new_city", "slug_dominio", "url", "postal_code", "title"], t))
        r["job_id"] = str(r["job_id"])
        classi = classifica_stretto3(r, gx, c2c, resolver)
        if not classi:
            continue
        overlap["+".join(sorted(classi))] += 1
        for c in classi:
            per_classe_raw[c] += 1
            dom = r["slug_dominio"] or ""
            k = (dom, r["prev_country"], r["new_country"], classi[c].split(",")[0])
            if k not in esempi[c]:
                esempi[c][k] = {**r, "motivo": classi[c]}
        prima = next(c for c in priorita if c in classi)
        esclusi[r["job_id"]] = {"classe": prima, "tutte": sorted(classi),
                                "motivo": classi[prima], "riga": r}

    stretto3_ids = [j for j in stretto2_ids if j not in esclusi]
    out = Path(args.out)
    scrivi_gz_deterministico(out, stretto3_ids)

    per_classe: dict[str, dict] = {}
    for c in priorita:
        righe_c = [v["riga"] for v in esclusi.values() if v["classe"] == c]
        per_classe[c] = {
            "job_esclusivi": len(righe_c),
            "job_totali_con_classe": per_classe_raw[c],
            "per_gruppo_prev": dict(Counter(gruppo_prev(x["prev_country"]) for x in righe_c)),
            "top_domini": Counter(x["slug_dominio"] for x in righe_c).most_common(15),
        }

    rimasti = [dict(zip(
        ["job_id", "regola", "location", "paese_raw", "stato_raw",
         "prev_country", "prev_state", "prev_city", "new_country",
         "new_state", "new_city", "slug_dominio", "url", "postal_code", "title"], t))
        for t in rows if str(t[0]) not in esclusi]
    perdite = {}
    for lbl, pcol, ncol in [("regioni", "prev_state", "new_state"),
                            ("citta", "prev_city", "new_city")]:
        perse2 = [x for x in rows if x[6 if pcol == "prev_state" else 7] is not None
                  and x[9 if pcol == "prev_state" else 10] is None]
        perse3 = [x for x in rimasti if x[pcol] is not None and x[ncol] is None]
        perdite[lbl] = {
            "stretto2_azzerate": len(perse2),
            "stretto3_azzerate_senza_conservazione": len(perse3),
            "stretto3_top100_valori_persi": Counter(
                x[pcol] for x in perse3).most_common(100),
        }

    meta = {
        "data": "2026-12-17",
        "versione": "stretto3",
        "fonte": {
            "stretto2": args.stretto2,
            "sha256_stretto2": sha2,
            "riparazioni": args.riparazioni,
            "dettagli": args.dettagli,
            "snapshot": args.snapshot,
        },
        "job_stretto2": len(stretto2_ids),
        "job_esclusi": len(esclusi),
        "job_stretto3": len(stretto3_ids),
        "sha256_stretto3": sha256_file(out),
        "per_classe_esclusiva": per_classe,
        "overlap_classi": dict(overlap),
        "per_regola_esclusi": dict(Counter(v["riga"]["regola"] for v in esclusi.values())),
        "per_regola_rimasti": dict(Counter(x["regola"] for x in rimasti)),
        "per_gruppo_prev_rimasti": dict(Counter(gruppo_prev(x["prev_country"]) for x in rimasti)),
        "per_gruppo_prev_esclusi": dict(Counter(gruppo_prev(v["riga"]["prev_country"]) for v in esclusi.values())),
        "dettagli_presenti_rimasti": sum(1 for x in rimasti if x["slug_dominio"] is not None),
        "perdite_regioni_citta": perdite,
        "nota_conservazione": (
            "Le esclusioni non dipendono dalla conservazione. Con la modifica "
            "proposta in ripara_paese_stati.py, le regioni/citta' attuali "
            "coerenti col paese nuovo NON verrebbero azzerate (vedi report)."),
    }
    Path(args.meta).write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str))
    Path(args.esempi).write_text(json.dumps(
        {c: sorted(esempi[c].values(), key=lambda x: (str(x["slug_dominio"]), str(x["prev_country"])))
         for c in priorita}, ensure_ascii=False, indent=1, default=str))
    print(json.dumps({k: meta[k] for k in (
        "job_stretto2", "job_esclusi", "job_stretto3", "sha256_stretto3",
        "per_regola_esclusi", "per_gruppo_prev_rimasti", "perdite_regioni_citta")},
        ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
