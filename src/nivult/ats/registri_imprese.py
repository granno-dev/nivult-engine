"""Settore e dipendenti dai REGISTRI PUBBLICI delle imprese.

Wikidata copre le aziende famose; i registri nazionali coprono TUTTE
quelle del loro paese, gratis e con licenza aperta:

  FR  recherche-entreprises.api.gouv.fr  NAF + fascia dipendenti, no chiave
  NO  data.brreg.no (Enhetsregisteret)   NACE + dipendenti esatti, no chiave
  FI  avoindata.prh.fi (YTJ)             linea di business, no chiave
  DK  cvrapi.dk                          settore + dipendenti (uso educato)
  US  SEC EDGAR                          SIC (solo quotate), no chiave

Il match e' per nome col nocciolo normalizzato (stessa filosofia
anti-omonimi di wikidata_ditte): un nome che non combacia NON entra —
meglio NULL di un settore di un'altra azienda. Ogni valore porta la
fonte in reg_source: il compratore del dataset sa da dove viene.

I codici NAF/NACE dei registri europei condividono le prime due cifre
(divisioni NACE Rev.2): un'unica mappa li traduce tutti in etichette
inglesi leggibili.

Il marcatore reg_checked_at si scrive anche sui buchi: un'azienda gia'
cercata e non trovata non si ricerca a ogni giro.
"""
from __future__ import annotations

import json
import logging
import re
import time

import httpx
import psycopg

from nivult.domain_guard import normalize_company_domain

log = logging.getLogger("nivult.ats.registri")

_UA = "nivult-ats/1.0 (firmographics da registri pubblici; contact: ops@nivult.com)"


def _tabella_ce(c, tabella: str) -> bool:
    return c.execute("SELECT to_regclass(%s)",
                     (tabella,)).fetchone()[0] is not None


# ── nomi: nocciolo e guardia anti-omonimi ───────────────────────────
def _norm(s: str) -> str:
    s = re.sub(r"\b(srl|spa|s\.p\.a\.|gmbh|ag|bv|b\.v\.|inc|llc|ltd|limited|llp|sa|"
               r"s\.a\.|sas|sasu|oy|oyj|ab|as|asa|aps|a/s|plc|co|corp|"
               r"s\.r\.o\.|a\.s\.|spol|"
               r"group|groupe|holding)\b\.?", " ", s.lower())
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _combacia(nome: str, candidati: list[str],
              stretto: bool = False) -> bool:
    """SOLO uguaglianza esatta del nocciolo normalizzato (17/12/2026).
    La sottostringa bidirezionale pubblicava numeri di registro sbagliati:
    nel campione UK/FR letto a mano l'11% dei numeri erano falsi
    (Vitality->agenzia staffing, Marsh McLennan->ditta IT 2023,
    Vinci->studio legale): «core in cn» li accettava tutti. Da oggi
    «VITALITY STAFFING LIMITED» NON combacia con «Vitality»: il numero
    entra solo col nome esatto piu' una prova indipendente gestita dai
    percorsi stock (staging UK/FR) o dall'adattatore (ex-ragione sociale,
    sede gia' nota). Il parametro `stretto` resta solo per compatibilita'
    delle chiamate: stretto e' l'unico comportamento rimasto."""
    del stretto  # 17/12/2026: la soglia morbida e' stata rimossa
    core = _norm(re.sub(r"^(careers?|jobs)\s+", "", nome,
                        flags=re.IGNORECASE))
    if len(core) < 4:
        return False
    for cand in candidati:
        cn = _norm(cand or "")
        if cn and cn == core:
            return True
    return False


def _scegli_unico(coppie: list[tuple[str, object]]) -> object | None:
    """Guardia anti-omonimi (17/12/2026, seconda stretta): se la ricerca
    dell'adapter restituisce piu' di UN candidato attivo col nocciolo esatto,
    niente match (Joko, Horace, Field, Renault). Il nome esatto da solo non
    distingue due societa' attive omonime. Deduplica per identificativo di
    registro (lo stesso ente puo' comparire due volte nella risposta)."""
    unici = {}
    for ident, val in coppie:
        if ident:
            unici.setdefault(str(ident), val)
    if len(unici) != 1:
        return None
    return next(iter(unici.values()))


# ── NACE Rev.2, divisioni (prime 2 cifre) -> etichetta inglese ──────
_NACE = {
 "01": "Agriculture", "02": "Forestry", "03": "Fishing",
 "05": "Coal mining", "06": "Oil & gas extraction", "07": "Metal ores mining",
 "08": "Other mining", "09": "Mining support services",
 "10": "Food products", "11": "Beverages", "12": "Tobacco",
 "13": "Textiles", "14": "Wearing apparel", "15": "Leather",
 "16": "Wood products", "17": "Paper products", "18": "Printing",
 "19": "Refined petroleum", "20": "Chemicals", "21": "Pharmaceuticals",
 "22": "Rubber & plastic", "23": "Non-metallic minerals",
 "24": "Basic metals", "25": "Fabricated metal products",
 "26": "Electronics & optical products", "27": "Electrical equipment",
 "28": "Machinery & equipment", "29": "Motor vehicles",
 "30": "Other transport equipment", "31": "Furniture",
 "32": "Other manufacturing", "33": "Machinery repair & installation",
 "35": "Energy & utilities", "36": "Water supply", "37": "Sewerage",
 "38": "Waste management", "39": "Environmental remediation",
 "41": "Building construction", "42": "Civil engineering",
 "43": "Specialised construction",
 "45": "Vehicle trade & repair", "46": "Wholesale trade",
 "47": "Retail trade",
 "49": "Land transport", "50": "Water transport", "51": "Air transport",
 "52": "Warehousing & logistics", "53": "Postal & courier",
 "55": "Accommodation", "56": "Food & beverage service",
 "58": "Publishing", "59": "Film, TV & music", "60": "Broadcasting",
 "61": "Telecommunications", "62": "IT services & software",
 "63": "Information services",
 "64": "Financial services", "65": "Insurance",
 "66": "Auxiliary financial services",
 "68": "Real estate", "69": "Legal & accounting",
 "70": "Management consultancy", "71": "Architecture & engineering",
 "72": "Scientific R&D", "73": "Advertising & market research",
 "74": "Other professional services", "75": "Veterinary",
 "77": "Rental & leasing", "78": "Employment & staffing",
 "79": "Travel agencies", "80": "Security & investigation",
 "81": "Facility services & landscaping", "82": "Office & business support",
 "84": "Public administration", "85": "Education",
 "86": "Human health", "87": "Residential care", "88": "Social work",
 "90": "Arts & entertainment", "91": "Libraries & museums",
 "92": "Gambling", "93": "Sports & recreation",
 "94": "Membership organisations", "95": "Repair of personal goods",
 "96": "Other personal services", "97": "Household employers",
 "99": "Extraterritorial organisations",
}


def _nace(codice: str | None) -> str | None:
    if not codice:
        return None
    return _NACE.get(re.sub(r"[^0-9]", "", codice)[:2])


# ── INSEE: codice fascia -> (etichetta, punto medio) ────────────────
# La fascia e' il dato VERO; il punto medio e' la traduzione numerica
# per i filtri, e reg_source dice che viene da una fascia.
_TRANCHE = {
 "00": ("0", 0),        "01": ("1-2", 1),      "02": ("3-5", 4),
 "03": ("6-9", 7),      "11": ("10-19", 14),   "12": ("20-49", 34),
 "21": ("50-99", 74),   "22": ("100-199", 149), "31": ("200-249", 224),
 "32": ("250-499", 374), "41": ("500-999", 749),
 "42": ("1000-1999", 1499), "51": ("2000-4999", 3499),
 "52": ("5000-9999", 7499), "53": ("10000+", 15000),
}


# ── la SCHEDA di registro (21/09/2026) ──────────────────────────────
# Oltre a settore e dipendenti i registri danno indirizzo della sede,
# forma giuridica, data di fondazione e (Francia) la categoria INSEE
# dell'impresa: PME / ETI / GE. Quest'ultima e' la cura al difetto visto il
# 21/09: la fascia SIRENE conta l'UNITA' LEGALE (Veolia Environnement SA:
# 1.000-1.999; Renault: 3-5) mentre il compratore vuole il gruppo. GE vuol
# dire 5.000+ dipendenti a livello d'impresa, ETI 250-4.999.
# Codici «nature juridique» INSEE piu' comuni -> etichetta leggibile
_NATURE_FR = {
    "1000": "Entrepreneur individuel", "5202": "SNC", "5410": "SARL", "5498": "SARL unipersonnelle (EURL)",
    "5499": "SARL", "5505": "SA à directoire", "5510": "SA", "5599": "SA à conseil d'administration",
    "5710": "SAS", "5720": "SASU", "5800": "Société européenne (SE)", "6220": "GIE",
    "6540": "SCI", "9210": "Association non déclarée", "9220": "Association déclarée",
    "3120": "Société commerciale étrangère immatriculée au RCS", "7210": "Commune",
    "4110": "EPIC", "5306": "SCS", "5370": "Société de participation financière de profession libérale",
}


def _scheda(**kv) -> dict:
    return {k: v for k, v in kv.items() if v not in (None, "", [])}


# ── gli adattatori: nome -> (settore, dipendenti, fascia, scheda) o None ─
def _fr(cli: httpx.Client, nome: str):
    r = cli.get("https://recherche-entreprises.api.gouv.fr/search",
                params={"q": nome, "per_page": 10})
    r.raise_for_status()
    # fra le omonime vince l'entita' con PIU' dipendenti: i gruppi
    # francesi hanno decine di unita' legali col medesimo nome, e la
    # prima del motore di ricerca puo' essere una filiale minuscola
    # (visto: Bureau Veritas -> 14 dipendenti).
    attivi = []
    for ris in r.json().get("results", []):
        # 16/12/2026 (compliance SIRENE, doc recherche-entreprises.api.gouv.fr/docs/):
        # solo unita' legali con diffusione completa ('O'), attive ('A') e
        # NON persone fisiche / entrepreneur individuel (nature_juridique 1*/2*
        # o complements.est_entrepreneur_individuel).
        if ris.get("statut_diffusion") != "O":
            continue
        if ris.get("etat_administratif") != "A":
            continue
        nat = str(ris.get("nature_juridique") or "") or None
        if (nat or "").startswith(("1", "2")):
            continue
        complements = ris.get("complements") or {}
        if complements.get("est_entrepreneur_individuel") is True:
            continue
        nomi = [ris.get("nom_complet"), ris.get("nom_raison_sociale"),
                ris.get("sigle")]
        if not _combacia(nome, [n for n in nomi if n]):
            continue
        fascia = _TRANCHE.get(ris.get("tranche_effectif_salarie") or "")
        sede = ris.get("siege") or {}
        diff_sede = sede.get("statut_diffusion_etablissement")
        indirizzo_ok = diff_sede in (None, "", "O")
        scheda = _scheda(
            legal_name=ris.get("nom_raison_sociale") or ris.get("nom_complet"),
            registro_id=ris.get("siren"), legal_form_code=nat,
            legal_form=_NATURE_FR.get(nat or ""),
            street=sede.get("adresse") if indirizzo_ok else None,
            postal_code=sede.get("code_postal") if indirizzo_ok else None,
            city=sede.get("libelle_commune") if indirizzo_ok else None, country="FR",
            latitude=_num(sede.get("latitude")) if indirizzo_ok else None,
            longitude=_num(sede.get("longitude")) if indirizzo_ok else None,
            founded=ris.get("date_creation"), categoria=ris.get("categorie_entreprise"),
            status="active")
        cand = (_nace(ris.get("activite_principale")),
                fascia[1] if fascia else None,
                fascia[0] if fascia else None, scheda)
        attivi.append((ris.get("siren") or "", cand))
    # 17/12/2026: mai piu' «vince chi ha piu' dipendenti» fra omonime
    # (Bureau Veritas / Joko / Horace): >1 attivo col nocciolo esatto = niente match.
    return _scegli_unico(attivi)


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _no(cli: httpx.Client, nome: str):
    r = cli.get("https://data.brreg.no/enhetsregisteret/api/enheter",
                params={"navn": nome, "size": 3})
    r.raise_for_status()
    attivi = []
    for ris in (r.json().get("_embedded") or {}).get("enheter", []):
        if ris.get("konkurs") or ris.get("underAvvikling"):
            continue
        if not _combacia(nome, [ris.get("navn")]):
            continue
        cod = (ris.get("naeringskode1") or {}).get("kode")
        forma = ris.get("organisasjonsform") or {}
        ind = ris.get("forretningsadresse") or {}
        scheda = _scheda(
            legal_name=ris.get("navn"), registro_id=ris.get("organisasjonsnummer"),
            legal_form_code=forma.get("kode"), legal_form=forma.get("beskrivelse"),
            street=", ".join(ind.get("adresse") or []) or None, postal_code=ind.get("postnummer"),
            city=ind.get("poststed"), region=ind.get("kommune"), country=ind.get("landkode") or "NO",
            founded=ris.get("stiftelsesdato"), website=ris.get("hjemmeside"), status="active")
        attivi.append((ris.get("organisasjonsnummer") or "",
                       (_nace(cod), ris.get("antallAnsatte"), None, scheda)))
    return _scegli_unico(attivi)


def _fi(cli: httpx.Client, nome: str):
    r = cli.get("https://avoindata.prh.fi/opendata-ytj-api/v3/companies",
                params={"name": nome, "page": 1})
    r.raise_for_status()
    attivi = []
    for ris in r.json().get("companies", [])[:10]:
        nomi = [n.get("name") for n in ris.get("names", [])]
        if not _combacia(nome, nomi):
            continue
        mbl = ris.get("mainBusinessLine") or {}
        forma = forma_cod = None
        for f in ris.get("companyForms") or []:
            if f.get("endDate"):
                continue
            forma_cod = f.get("type")
            for d in f.get("descriptions") or []:
                if d.get("languageCode") == "3":          # 3 = inglese
                    forma = d.get("description")
            forma = forma or next((d.get("description") for d in f.get("descriptions") or []), None)
        via = cap = citta = None
        for a in ris.get("addresses") or []:
            if a.get("endDate"):
                continue
            via = a.get("street") or via
            cap = a.get("postCode") or cap
            citta = next((po.get("city") for po in a.get("postOffices") or [] if po.get("languageCode") in ("1", "3")), citta)
            if a.get("type") == 1:      # 1 = sede, 2 = postale
                break
        bid = ris.get("businessId", {}).get("value") if isinstance(ris.get("businessId"), dict) else ris.get("businessId")
        scheda = _scheda(legal_name=nomi[0] if nomi else None, registro_id=bid,
                         legal_form_code=forma_cod, legal_form=forma, street=via, postal_code=cap, city=citta,
                         country="FI", founded=ris.get("registrationDate"), website=ris.get("website"))
        # il codice YTJ e' TOL 2008 = NACE con cifre in piu'
        attivi.append((bid or "", (_nace(mbl.get("type")), None, None, scheda)))
    return _scegli_unico(attivi)


def _dk(cli: httpx.Client, nome: str):
    r = cli.get("https://cvrapi.dk/api",
                params={"search": nome, "country": "dk"})
    if r.status_code == 404:
        return None            # non trovata: e' un esito, si marca
    # 429 (quota cvrapi finita) o altro errore HTTP: guasto di TRASPORTO,
    # non un esito — si alza e il chiamante non marca reg_checked_at
    r.raise_for_status()
    ris = r.json()
    if not isinstance(ris, dict) or not _combacia(nome, [ris.get("name")]):
        return None
    # employees puo' essere un numero O una fascia testuale ("200-499")
    dip, fascia = ris.get("employees"), None
    if isinstance(dip, str):
        m = re.match(r"^(\d+)\s*-\s*(\d+)$", dip.strip())
        if m:
            fascia = dip.strip()
            dip = (int(m.group(1)) + int(m.group(2))) // 2
        else:
            dip = int(dip) if dip.strip().isdigit() else None
    fondata = ris.get("startdate")
    if isinstance(fondata, str) and re.match(r"^\d{2}/\d{2}/\d{4}$", fondata):
        g, m_, a = fondata.split("/")
        fondata = f"{a}-{m_}-{g}"
    else:
        fondata = None
    scheda = _scheda(legal_name=ris.get("name"), registro_id=str(ris.get("vat") or "") or None,
                     legal_form=ris.get("companydesc"), street=ris.get("address"), postal_code=ris.get("zipcode"),
                     city=ris.get("city"), country="DK", founded=fondata,
                     status="inactive" if ris.get("enddate") else "active")
    return (ris.get("industrydesc"), dip, fascia, scheda)


# ── Spagna: BORME via OpenMercantil (26/09/2026) ──────────────────────
# Fino a ieri la Spagna era fra i «paesi senza registro gratuito». Poi la
# misura: l'API del BOE per il BORME risponde 200 senza chiave, e sopra il
# BORME c'e' OpenMercantil (2,8M aziende indicizzate, CC-BY 4.0, licenza
# compatibile col prodotto B2B). 200 chiamate/giorno per IP senza chiave:
# la coda ES avanza piano ma gratis, e un 429 non marca — si riprova.
# La forma giuridica la si legge dal suffisso del nome (SA, SL, SLU...):
# il dettaglio per slug costerebbe una seconda chiamata della quota.
_FORME_ES = [
    ("S.L.U.", "Sociedad Limitada Unipersonal"), ("S.L.N.E.", "Sociedad Limitada Nueva Empresa"),
    ("S.L.L.", "Sociedad Limitada Laboral"), ("S.L.", "Sociedad Limitada"),
    ("S.A.U.", "Sociedad Anónima Unipersonal"), ("S.A.", "Sociedad Anónima"),
    ("S.COOP.", "Sociedad Cooperativa"), ("S.C.P.", "Sociedad Civil Privada"),
    ("S.COM.", "Sociedad en Comandita"), ("S.E.", "Societas Europaea"),
]


def _forma_es(nome_legale: str) -> str | None:
    coda = (nome_legale or "").upper().rstrip()
    for sigla, estesa in _FORME_ES:
        if coda.endswith((sigla, sigla.replace(".", ""))):
            return estesa
    return None


def _es(cli: httpx.Client, nome: str):
    r = cli.get("https://openmercantil.es/api/v1/search",
                params={"q": nome, "limit": 10})
    if r.status_code == 404:
        return None            # non trovata: e' un esito, si marca
    r.raise_for_status()       # 429 (quota del giorno): trasporto, non esito
    attivi = []
    for it in r.json().get("items", []):
        if not _combacia(nome, [it.get("name")]):
            continue
        # first_seen e' il primo ATTO visto dal loro indice, non la
        # nascita: non si spaccia per data di fondazione
        scheda = _scheda(legal_name=it.get("name"),
                         registro_id=it.get("cif"),
                         legal_form=_forma_es(it.get("name") or ""),
                         region=it.get("province"), country="ES",
                         status="active")
        # CNAE-2009 e' armonizzato con NACE Rev.2 a livello di divisione:
        # la stessa mappa delle due cifre vale per entrambi
        attivi.append((it.get("cif") or "", (_nace(it.get("cnae_code")), None, None, scheda)))
    return _scegli_unico(attivi)


# ── Regno Unito: Companies House (22/09/2026) ─────────────────────────
# API gratuita con chiave (account sviluppatore di Giuseppe), 600 chiamate
# ogni 5 minuti. La ricerca da' sede legale, tipo e data di costituzione; il
# dettaglio i codici SIC 2007, che nelle prime due cifre coincidono con le
# divisioni NACE Rev.2: la stessa mappa dei registri europei li traduce.
_TIPI_GB = {
    "ltd": "Private limited company", "plc": "Public limited company", "llp": "Limited liability partnership",
    "private-unlimited": "Private unlimited company", "private-limited-guarant-nsc": "Private company limited by guarantee",
    "private-limited-guarant-nsc-limited-exemption": "Private company limited by guarantee",
    "oversea-company": "Overseas company (UK establishment)", "limited-partnership": "Limited partnership",
    "scottish-partnership": "Scottish partnership", "royal-charter": "Royal charter company",
    "charitable-incorporated-organisation": "Charitable incorporated organisation",
    "registered-society-non-jurisdictional": "Registered society", "industrial-and-provident-society": "Industrial and provident society",
    "unregistered-company": "Unregistered company", "european-public-limited-liability-company-se": "Societas Europaea",
}


def _chiave_env(nome: str) -> str | None:
    import os
    v = os.environ.get(nome)
    if v:
        return v.strip()
    for f in ("/opt/nivult/engine/.env", "/opt/nivult/.env"):
        try:
            with open(f, encoding="utf-8") as fh:
                m = re.search(rf"^{nome}=(.*)$", fh.read(), re.MULTILINE)
            if m:
                return m.group(1).strip().strip('"')
        except OSError:
            pass
    return None


def _gb(cli: httpx.Client, nome: str):
    chiave = _chiave_env("COMPANIES_HOUSE_KEY")
    if not chiave:
        raise RuntimeError("COMPANIES_HOUSE_KEY mancante")
    auth = (chiave, "")
    r = cli.get("https://api.company-information.service.gov.uk/search/companies",
                params={"q": nome, "items_per_page": 5}, auth=auth)
    if r.status_code == 429:
        time.sleep(30)
        r = cli.get("https://api.company-information.service.gov.uk/search/companies",
                    params={"q": nome, "items_per_page": 5}, auth=auth)
    r.raise_for_status()
    attivi = [it for it in r.json().get("items", [])
              if it.get("company_status") in (None, "active", "open")
              and _combacia(nome, [it.get("title")])]
    it = _scegli_unico([(x.get("company_number") or "", x) for x in attivi])
    if it is None:
        return None
    num = it.get("company_number")
    ind = it.get("address") or {}
    settore = None
    if num:
        time.sleep(0.6)
        d = cli.get(f"https://api.company-information.service.gov.uk/company/{num}", auth=auth)
        if d.status_code == 200:
            j = d.json()
            sic = (j.get("sic_codes") or [None])[0]
            settore = _nace(sic) if sic else None
            ind = j.get("registered_office_address") or ind
    via = ", ".join(x for x in (ind.get("premises"), ind.get("address_line_1"), ind.get("address_line_2")) if x) or None
    scheda = _scheda(legal_name=it.get("title"), registro_id=num, legal_form_code=it.get("company_type"),
                     legal_form=_TIPI_GB.get(it.get("company_type") or "", it.get("company_type")),
                     street=via, postal_code=ind.get("postal_code"), city=ind.get("locality"), region=ind.get("region"),
                     country="GB", founded=it.get("date_of_creation"),
                     status="active" if it.get("company_status") in ("active", "open") else it.get("company_status"))
    return (settore, None, None, scheda)


# ── Cechia: ARES (22/09/2026), senza chiave: sede, forma, fondazione, NACE ─
_FORME_CZ = {"121": "Akciová společnost (a.s.)", "112": "Společnost s ručením omezeným (s.r.o.)", "111": "Veřejná obchodní společnost",
             "113": "Komanditní společnost", "205": "Družstvo", "301": "Státní podnik", "421": "Odštěpný závod zahraniční osoby",
             "101": "Fyzická osoba podnikající", "141": "Obecně prospěšná společnost", "161": "Ústav", "706": "Spolek",
             "801": "Obec", "331": "Příspěvková organizace", "932": "Evropská společnost (SE)", "941": "Evropské hospodářské zájmové sdružení"}


def _cz(cli: httpx.Client, nome: str):
    r = cli.post("https://ares.gov.cz/ekonomicke-subjekty-v-be/rest/ekonomicke-subjekty/vyhledat",
                 json={"obchodniJmeno": nome, "pocet": 5})
    r.raise_for_status()
    attivi = []
    for e in r.json().get("ekonomickeSubjekty", []):
        if e.get("datumZaniku"):
            continue
        if not _combacia(nome, [e.get("obchodniJmeno")]):
            continue
        sede = e.get("sidlo") or {}
        nace = next((c for c in (e.get("czNace2008") or e.get("czNace") or []) if c and c != "00"), None)
        forma = str(e.get("pravniForma") or "") or None
        via = " ".join(str(x) for x in (sede.get("nazevUlice"), sede.get("cisloDomovni")) if x) or sede.get("textovaAdresa")
        scheda = _scheda(legal_name=e.get("obchodniJmeno"), registro_id=e.get("ico"), legal_form_code=forma,
                         legal_form=_FORME_CZ.get(forma or ""), street=via, postal_code=str(sede.get("psc") or "") or None,
                         city=sede.get("nazevObce"), region=sede.get("nazevKraje"), country=sede.get("kodStatu") or "CZ",
                         founded=e.get("datumVzniku"), status="active")
        attivi.append((e.get("ico") or "", (_nace(nace) if nace else None, None, None, scheda)))
    return _scegli_unico(attivi)


# ── Slovacchia: RPO (22/09/2026), senza chiave: sede e fondazione dalla
# ricerca, forma giuridica dal dettaglio ─────────────────────────────────
def _sk(cli: httpx.Client, nome: str):
    r = cli.get("https://api.statistics.sk/rpo/v1/search", params={"fullName": nome, "onlyActive": "true"})
    r.raise_for_status()
    attivi = []
    for e in r.json().get("results", []):
        if e.get("termination"):
            continue
        nomi = [n.get("value") for n in e.get("fullNames", []) if not n.get("validTo")]
        if not _combacia(nome, [n for n in nomi if n]):
            continue
        ind = next((a for a in e.get("addresses", []) if not a.get("validTo")), {})
        ico = next((i.get("value") for i in e.get("identifiers", []) if not i.get("validTo")), None)
        forma = forma_cod = settore = None
        try:
            time.sleep(0.4)
            d = cli.get(f"https://api.statistics.sk/rpo/v1/entity/{e.get('id')}")
            if d.status_code == 200:
                j = d.json()
                lf = next((f.get("value") or {} for f in j.get("legalForms", []) if not f.get("validTo")), {})
                forma, forma_cod = lf.get("value"), lf.get("code")
                act = next((a for a in j.get("activities", []) if not a.get("validTo")), {})
                settore = (act.get("economicActivityDescription") or act.get("value")) if isinstance(act, dict) else None
                if isinstance(settore, dict):
                    settore = settore.get("value")
        except Exception:                        # noqa: BLE001, S110
            pass
        via = " ".join(str(x) for x in (ind.get("street"), ind.get("buildingNumber")) if x) or None
        scheda = _scheda(legal_name=nomi[0] if nomi else None, registro_id=ico, legal_form_code=forma_cod, legal_form=forma,
                         street=via, postal_code=(ind.get("postalCodes") or [None])[0],
                         city=(ind.get("municipality") or {}).get("value"), country="SK",
                         founded=e.get("establishment"), status="active")
        attivi.append((ico or str(e.get("id") or ""),
                       (settore[:80] if isinstance(settore, str) else None, None, None, scheda)))
    return _scegli_unico(attivi)


# ── Austria: FinAPU Firmenbuch (01/10/2026) ─────────────────────────────
# Gratis, senza chiave ne' limiti dichiarati, aggiornato ogni giorno:
# ricerca per nome (forma giuridica, sede, stato, data) e dettaglio
# (indirizzo completo, legali rappresentanti). E' terza parte che
# rielabora il Firmenbuch ufficiale: la fonte si dichiara tale.
# Provata anche opendata.host: la chiave funziona ma il loro endpoint
# di ricerca per nome e' guasto (404 a chiunque, misurato oggi).
_FINAPU = "https://firmenbuch.finapu.com/fb-svc/firmen-service"
_TIPI_AT = {"AG": "Aktiengesellschaft", "GES": "Gesellschaft mit beschränkter Haftung",
            "OG": "Offene Gesellschaft", "KG": "Kommanditgesellschaft",
            "EG": "Einzelunternehmen", "SE": "Societas Europaea",
            "KGA": "Kommanditaktiengesellschaft"}


def _at(cli: httpx.Client, nome: str):
    r = cli.post(_FINAPU, json={
        "query": "search-firma",
        "params": {"firmenname": nome,
                   "searchOptions": {"withHistory": False, "withAddress": False,
                                      "withActivity": False, "withPersons": False,
                                      "withName": True},
                   "offset": 0}})
    r.raise_for_status()
    attivi = []
    for ris in r.json().get("results") or []:
        if not _combacia(nome, [ris.get("name") or ""]):
            continue
        d = {}
        try:
            time.sleep(0.3)
            det = cli.post(_FINAPU, json={"query": "details-firma",
                                          "params": {"fnr": ris.get("fnr")}})
            if det.status_code == 200:
                d = det.json() or {}
        except Exception:                        # noqa: BLE001, S110
            pass
        rf = d.get("rechtsform") or {}
        forma = rf.get("code") or ris.get("rechtsform")
        adr = d.get("adresse") or {}
        via = " ".join(str(x) for x in (adr.get("strasse"), adr.get("hausnr"))
                       if x and x != "Unknown") or None
        stato = d.get("status") or ris.get("status")
        if stato not in (None, "", "active"):
            continue
        scheda = _scheda(
            legal_name=d.get("bezeichnung") or ris.get("name"),
            registro_id=ris.get("fnr"),
            legal_form_code=forma,
            legal_form=rf.get("text") or _TIPI_AT.get(forma or ""),
            street=via,
            postal_code=adr.get("plz") if adr.get("plz") != "Unknown" else None,
            city=adr.get("ort") if adr.get("ort") != "Unknown" else None,
            region=d.get("sitz") or ris.get("sitz"),
            country="AT",
            founded=d.get("initDate") or ris.get("initDate"),
            status="active")
        # il Firmenbuch non porta ne' settore (NACE) ne' dipendenti
        attivi.append((ris.get("fnr") or "", (None, None, None, scheda)))
    return _scegli_unico(attivi)


# ── Belgio: KBO/BCE (22/09/2026) ─────────────────────────────────────
# Nessuna API: lo zip mensile scaricato da Giuseppe entra in `kbo_imprese`
# con scripts/kbo_carica.py. Qui si cerca per nome normalizzato nella
# tabella locale; la connessione la presta arricchisci() (_DB_LOCALE).
_DB_LOCALE = None


def _be(cli: httpx.Client, nome: str):
    c = _DB_LOCALE
    if c is None:
        return None
    chiave = _norm(nome)
    if len(chiave) < 3:
        return None
    try:
        righe = c.execute("""SELECT numero, stato, forma_codice, forma, inizio, nome, nomi, via, civico, cap, comune, nace
                               FROM kbo_imprese
                              WHERE (nome_norm = %s OR nome_norm LIKE %s)
                                AND nullif(forma_codice, '') IS NOT NULL LIMIT 20""",
                          (chiave, chiave + " %")).fetchall()
    except psycopg.errors.UndefinedTable:
        return None
    attivi = []
    for numero, stato, fcod, forma, inizio, nome_reg, nomi, via, civico, cap, comune, nace in righe:
        if stato != "AC" or not (fcod or "").strip():
            continue
        if not _combacia(nome, [nome_reg] + [x for x in (nomi or "").split(" | ") if x]):
            continue
        scheda = _scheda(legal_name=nome_reg, registro_id=numero, legal_form_code=fcod, legal_form=forma,
                         street=" ".join(x for x in (via, civico) if x) or None, postal_code=cap, city=comune,
                         country="BE", founded=inizio.isoformat() if inizio else None, status="active")
        attivi.append((numero, (_nace(nace) if nace else None, None, None, scheda)))
    return _scegli_unico(attivi)


# ── Canada: Corporations Canada (22/09/2026), tabella locale ca_imprese
# caricata da scripts/ca_carica.py (CSV federali aperti, ogni giorno). Solo
# le societa' FEDERALI: le provinciali (Ontario, Québec) non ci sono.
_LEGGI_CA = {"Canada Business Corporations Act": "Business corporation (CBCA)",
             "Canada Not-for-profit Corporations Act": "Not-for-profit corporation",
             "Canada Cooperatives Act": "Cooperative", "Boards of Trade Act - Part II": "Board of trade",
             "Canada Corporations Act - Part II": "Corporation (CCA Part II)"}


def _norm_ca(s: str) -> str:
    s = re.sub(r"\b(inc|incorporated|ltd|limited|ltee|ltée|corp|corporation|co|company|llc|llp|"
               r"group|groupe|holding|holdings|canada)\b\.?", " ", s.lower())
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _ca(cli: httpx.Client, nome: str):
    c = _DB_LOCALE
    if c is None:
        return None
    chiave = _norm_ca(nome)
    if len(chiave) < 3:
        return None
    try:
        righe = c.execute("""SELECT numero, nome, nome2, legge, stato, anniversario, via, citta, provincia, paese, cap
                               FROM ca_imprese WHERE nome_norm = %s OR nome_norm LIKE %s LIMIT 20""",
                          (chiave, chiave + " %")).fetchall()
    except psycopg.errors.UndefinedTable:
        return None
    attivi = []
    for numero, nome_reg, nome2, legge, stato, ann, via, citta, prov, paese, cap in righe:
        if stato != "Active":
            continue
        if not _combacia(nome, [x for x in (nome_reg, nome2) if x]):
            continue
        scheda = _scheda(legal_name=nome_reg, registro_id=numero, legal_form_code=legge,
                         legal_form=_LEGGI_CA.get(legge or "", legge), street=via or None, postal_code=cap,
                         city=citta, region=prov, country=paese or "CA",
                         founded=ann.isoformat() if ann else None, status="active")
        attivi.append((numero, (None, None, None, scheda)))
    return _scegli_unico(attivi)


# ── Australia: ABN Lookup (23/09/2026) ─────────────────────────────
# API gratuita con GUID registrato (env ABN_LOOKUP_GUID, di Giuseppe —
# in .env, mai nel repo). Risponde in JSONP (callback({...})). La
# ricerca per nome da' i candidati col punteggio; il dettaglio da'
# EntityName, tipo societario, stato (NSW/VIC/...), CAP. La data di
# fondazione NON c'e': il campo Gst e' la registrazione IVA, non la
# costituzione — non si scambia per quella.
def _jsonp(t: str):
    m = re.match(r"^callback\((.*)\)\s*$", t, re.DOTALL)
    return json.loads(m.group(1)) if m else {}


def _prefisso(nome: str, candidato: str) -> bool:
    """SOLO uguaglianza esatta del nocciolo (17/12/2026): anche l'inizio
    nome accettava «MARSH MCLENNAN LTD» per «Marsh». «QANTAS LIMITED»
    normalizzato e' «qantas»: l'uguaglianza del nocciolo basta, il
    business name di un titolare terzo («PAC CONSTRUCTIONS PTY LTD»)
    non passa piu' nemmeno se inizia col nome."""
    core, cn = _norm(nome), _norm(candidato or "")
    return len(core) >= 4 and cn == core


def _au(cli: httpx.Client, nome: str):
    guid = _chiave_env("ABN_LOOKUP_GUID")
    if not guid:
        raise RuntimeError("ABN_LOOKUP_GUID mancante")
    r = cli.get("https://abr.business.gov.au/json/MatchingNames.aspx",
                params={"name": nome, "guid": guid})
    r.raise_for_status()
    # i nomi famosi sono sepolti sotto i Trading Name di piccoli titolari
    # (Telstra: il gruppo e' settimo per punteggio): prima Entity e
    # Business Name, poi il resto. La guardia _prefisso filtra comunque.
    candidati = [c for c in (_jsonp(r.text).get("Names") or [])
                 if c.get("IsCurrent") and c.get("Name")]
    preferiti = [c for c in candidati if c.get("NameType") in
                 ("Entity Name", "Business Name")]
    altri = [c for c in candidati if c.get("NameType") not in
             ("Entity Name", "Business Name")]
    attivi = []
    for cand in (preferiti + altri)[:8]:
        if not _prefisso(nome, cand.get("Name")):
            continue
        time.sleep(0.6)
        d = cli.get("https://abr.business.gov.au/json/AbnDetails.aspx",
                    params={"abn": cand.get("Abn"), "guid": guid})
        d.raise_for_status()          # trasporto: NON si marca (regola 6)
        j = _jsonp(d.text)
        if j.get("AbnStatus") != "Active":
            continue                  # cancellato (Bunnings NT): il prossimo
        legale = j.get("EntityName") or cand.get("Name")
        if not _prefisso(nome, legale):
            continue                  # titolare del business name ≠ l'azienda
        scheda = _scheda(legal_name=legale,
                         registro_id=str(j.get("Abn") or cand.get("Abn") or ""),
                         legal_form_code=j.get("EntityTypeCode"),
                         legal_form=j.get("EntityTypeName"),
                         postal_code=j.get("AddressPostcode"),
                         region=j.get("AddressState"), country="AU",
                         status="active")
        attivi.append((str(j.get("Abn") or cand.get("Abn") or ""), (None, None, None, scheda)))
    return _scegli_unico(attivi)


class _Edgar:
    """SEC EDGAR: l'indice dei nomi si scarica UNA volta per giro
    (company_tickers.json, ~10k quotate), poi ogni match costa una
    chiamata a submissions/ per la sicDescription."""

    def __init__(self, cli: httpx.Client):
        self.cli = cli
        self.indice: list[tuple[str, str]] | None = None   # (nome, cik)

    def cerca(self, nome: str):
        if self.indice is None:
            r = self.cli.get("https://www.sec.gov/files/company_tickers.json")
            r.raise_for_status()
            self.indice = [(v["title"], str(v["cik_str"]).zfill(10))
                           for v in r.json().values()]
        core = _norm(nome)
        if len(core) < 4:
            return None
        for titolo, cik in self.indice:
            if _combacia(nome, [titolo], stretto=True):
                r = self.cli.get(
                    f"https://data.sec.gov/submissions/CIK{cik}.json")
                if r.status_code == 404:
                    return None        # CIK nell'indice ma senza submissions
                # 429/5xx: la SEC risponde cosi' sotto pressione; e' un
                # guasto di TRASPORTO, non un esito — il chiamante non marca
                r.raise_for_status()
                j = r.json()
                ind = (j.get("addresses") or {}).get("business") or {}
                scheda = _scheda(legal_name=j.get("name"), registro_id=cik, website=j.get("website") or None,
                                 street=", ".join(x for x in (ind.get("street1"), ind.get("street2")) if x) or None,
                                 city=ind.get("city"), region=ind.get("stateOrCountry"), postal_code=ind.get("zipCode"),
                                 country="US" if len(ind.get("stateOrCountry") or "") == 2 and (ind.get("stateOrCountry") or "").isupper() else None,
                                 legal_form=j.get("entityType"))
                return (j.get("sicDescription") or None, None, None, scheda)
        return None


_PAESI = {"FR": (_fr, 0.5), "NO": (_no, 1.0), "FI": (_fi, 1.0),
          "DK": (_dk, 2.0), "GB": (_gb, 1.0), "CZ": (_cz, 0.5),
          "SK": (_sk, 0.5), "BE": (_be, 0.0), "CA": (_ca, 0.0),
          "AU": (_au, 1.0), "ES": (_es, 1.0), "AT": (_at, 1.0)}   # fonte, secondi di pausa
_FONTI = {"FR": "sirene", "NO": "brreg", "FI": "prh", "DK": "cvr",
          "GB": "companies_house", "CZ": "ares", "SK": "rpo", "BE": "kbo",
          "CA": "corporations_canada", "AU": "abn_lookup",
          "ES": "borme_openmercantil", "AT": "finapu"}


SQL_SCHEDA = """
INSERT INTO aziende_registro (company_id, fonte, legal_name, registro_id, legal_form_code, legal_form, street, postal_code,
                              city, region, country, latitude, longitude, founded, website, categoria, status, evidence)
VALUES (%(company_id)s, %(fonte)s, %(legal_name)s, %(registro_id)s, %(legal_form_code)s, %(legal_form)s, %(street)s,
        %(postal_code)s, %(city)s, %(region)s, %(country)s, %(latitude)s, %(longitude)s, %(founded)s, %(website)s,
        %(categoria)s, %(status)s, %(evidence)s::jsonb)
ON CONFLICT (company_id, fonte) DO UPDATE SET
  legal_name = EXCLUDED.legal_name, registro_id = EXCLUDED.registro_id, legal_form_code = EXCLUDED.legal_form_code,
  legal_form = EXCLUDED.legal_form, street = EXCLUDED.street, postal_code = EXCLUDED.postal_code, city = EXCLUDED.city,
  region = EXCLUDED.region, country = EXCLUDED.country, latitude = EXCLUDED.latitude, longitude = EXCLUDED.longitude,
  founded = EXCLUDED.founded, website = EXCLUDED.website, categoria = EXCLUDED.categoria, status = EXCLUDED.status,
  -- evidence: si AGGIUNGONO chiavi, quelle esistenti (merge, gleif_disaccordi)
  -- non si toccano mai
  evidence = CASE WHEN EXCLUDED.evidence IS NULL THEN aziende_registro.evidence
                  ELSE coalesce(aziende_registro.evidence, '{}'::jsonb) || EXCLUDED.evidence END,
  fetched_at = now()
"""
_CAMPI_SCHEDA = ("legal_name", "registro_id", "legal_form_code", "legal_form", "street", "postal_code", "city",
                 "region", "country", "latitude", "longitude", "founded", "website", "categoria", "status")


def scrivi_scheda(c, company_id, fonte: str, scheda: dict | None,
                  stats: dict | None = None,
                  evidence: dict | None = None) -> bool:
    """Una riga in aziende_registro, se la scheda dice qualcosa. La data di
    fondazione arriva in forme diverse (2026-01-01, 01/01/2026 gia' girata,
    o solo l'anno): si scrive solo se e' una data."""
    if not scheda:
        return False
    riga = {k: scheda.get(k) for k in _CAMPI_SCHEDA}
    # i registri incartano alcuni valori (PRH: website = {"url": ...}):
    # un dict o una lista non entrano in una colonna di testo
    for k, v in list(riga.items()):
        if isinstance(v, dict):
            riga[k] = next((v[x] for x in ("url", "value", "name", "description") if isinstance(v.get(x), str)), None)
        elif isinstance(v, (list, tuple)):
            riga[k] = next((x for x in v if isinstance(x, str)), None)
    f = riga.get("founded")
    if isinstance(f, str):
        f = f.strip()[:10]
        if re.match(r"^\d{4}$", f):
            f += "-01-01"
        riga["founded"] = f if re.match(r"^\d{4}-\d{2}-\d{2}$", f) else None
    else:
        riga["founded"] = None
    for k in ("street", "city", "legal_name", "legal_form", "website"):
        if isinstance(riga.get(k), str):
            riga[k] = riga[k].strip()[:300] or None
    riga["website"] = normalize_company_domain(riga.get("website"))
    if riga.get("registro_id") in (None, ""):
        # senza identificativo la riga non identifica nulla: il 09/12/2026
        # una scheda borme (openmercantil senza 'cif') e' entrata con
        # registro_id NULL e il build shadow e' caduto sull'INSERT dei claim
        # (entity_key NOT NULL). Non si scrive; il contatore dichiara il
        # buco nel riepilogo del modulo invece di seppellirlo.
        if stats is not None:
            stats["senza_id"] = stats.get("senza_id", 0) + 1
        return False
    if not any(riga.get(k) for k in ("street", "city", "legal_form", "founded", "categoria")):
        return False
    c.execute(SQL_SCHEDA, {"company_id": company_id, "fonte": fonte, **riga,
                           "evidence": json.dumps(evidence) if evidence else None})
    return True


# ── Cancello UK/FR: prova indipendente GIA' in casa (17/12/2026) ──────
# Dopo il NO-GO sul censimento UK/FR (prove circolari: sede/CAP/anno letti
# dalla stessa scheda CH/SIRENE che dovevano verificare), per GB e FR il
# nome esatto + candidato attivo unico NON basta piu': serve almeno una
# prova indipendente gia' presente in Postgres, senza chiamate esterne.
# Fonti ammesse in casa per il LUOGO (B1/B2): PDL (pdl_locality) e sede da
# offerte/sito/ATS (aziende_dettagli.hq_da non di registro nazionale).
# GLEIF (aziende_registro fonte='gleif') NON e' una prova di luogo: il merge
# bulk scrive city/postal_code solo se concordano con la citta' gia' sul
# Golden (T2/T4 la usano per agganciare, T1 e' lo stesso numero di registro),
# quindi rileggerla qui e' circolare (caso reale Ukmed -> UKMED LTD 06461129
# mentre Wikidata Q126177727 da' la charity CE006615). GLEIF founded resta
# solo come corroborazione B3, che da sola non conferma mai (R1).
# NON verificabili in SQL vivo: A1/A3 (estratto sito non persistito in DB),
# A4 (Wikidata P-ID non in tabella) e A2 (RegistrationAuthorityEntityID di
# GLEIF non salvato in aziende_registro): il batch stock le usa da file.
#
# Seconda stretta (sempre 17/12, dopo la lettura integrale del capocantiere):
# R1 — l'ANNO da solo non basta, nemmeno ripetuto da due fonti: serve una
# prova di LUOGO (B1 CAP sede non-registro non domiciliatario, o B2 citta'
# PDL/sede escluse Londra/Parigi). Il nome esatto unico (_scegli_unico) e'
# il biglietto d'ingresso, non una prova: B3 corrobota ma non sostituisce.
# R2 — forma giuridica straniera nel nome azienda (GmbH, Inc, LLC, BV, AB,
# AS, SpA, Srl...) incompatibile col registro GB/FR: niente match.
_FONTI_REGISTRO_NAZIONALI = frozenset({
    "companies_house", "sirene", "kbo", "brreg", "prh", "cvr", "ares", "rpo",
    "borme_openmercantil", "finapu", "corporations_canada", "abn_lookup", "edgar",
})
# Fonti DERIVATE dal registro nazionale (18/12/2026, caso Ukmed): GLEIF
# eredita sede e anno dal registro stesso, quindi come «prova» e' circolare.
# Elenco conservativo; PDL, Wikidata, sito del datore e offerte restano
# indipendenti.
_FONTI_NON_INDIPENDENTI = _FONTI_REGISTRO_NAZIONALI | frozenset({
    "gleif", "lei", "opencorporates", "registro", "registry", "registro_imprese",
})
def _fonte_indipendente(fonte) -> bool:
    """Una provenienza vale come prova solo se NON e' derivata dal registro.
    Composte («gleif+cctld», «sirene:bulk»): ogni pezzo separato da «+», e di
    ciascuno la parte prima di «:»; basta UN pezzo non indipendente per
    escluderla (criterio conservativo). Vuota/NULL: non e' una prova."""
    f = (fonte or "").strip().lower() if isinstance(fonte, str) else ""
    if not f:
        return False
    pezzi = [x.split(":", 1)[0].strip() for x in f.split("+")]
    return all(x and x not in _FONTI_NON_INDIPENDENTI for x in pezzi)


_CAP_DOM_UK = frozenset({
    "WC2H9JQ", "N17GU", "EC2A4NE", "EC1V2NX", "W1W7LT", "E10SG", "EC1N8PA",
    "EC2A4DB", "EC2M4RB", "SE19SG", "WC1H9JG", "WC1X8RP", "N16STL", "SW1Y4LB",
})
_CITTA_B2_ESCLUSE = frozenset({"london", "londra", "greater london", "paris", "parigi"})
_FORMA_ESTERA_RX = re.compile(
    r"\b(inc|incorporated|corp|corporation|llc|pllc|gmbh|ag|kg|ohg|ug|"
    r"spa|s\.p\.a|srl|s\.r\.l|sas di|bv|b\.v|nv|n\.v|oy|oyj|ab|aps|a/s|"
    r"sro|s\.r\.o|spol|pte|pty|ltda|lda|sl|s\.l|sa de cv|kk|kabushiki)\b\.?",
    re.IGNORECASE)


def _forma_estera_indice(paese: str, nome: str) -> str | None:
    """R2: forma giuridica straniera nel nome azienda, incompatibile col
    registro GB/FR. Il match vale solo se la forma NON e' la prima parola
    (evita i marchi acronimo tipo «AG BARR»)."""
    if paese not in ("GB", "FR") or not nome:
        return None
    m = _FORMA_ESTERA_RX.search(nome)
    if not m:
        return None
    prima = re.match(r"\s*[^\s]+", nome)
    if prima and m.start() <= prima.end():
        return None
    return m.group(1).lower().rstrip(".")


def _piega_citta(s: str) -> str:
    import unicodedata
    s = "".join(c for c in unicodedata.normalize("NFKD", s or "")
                if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s.lower())).strip()


def _cap_ukfr(paese: str, cap: str) -> str:
    c = re.sub(r"[^A-Z0-9]", "", (cap or "").upper())
    if paese == "FR":
        return c[:5] if re.fullmatch(r"\d{5}", c) else ""
    return c if re.fullmatch(r"[A-Z]{1,2}\d[A-Z0-9]?\d[A-Z]{2}", c) else ""


def _paese_sede_ok(cc: str, paese: str) -> bool:
    cc = (cc or "").strip().upper()
    if not cc:
        return True
    if paese == "GB":
        return cc in {"GB", "UK", "UNITED KINGDOM", "GREAT BRITAIN", "ENGLAND",
                      "SCOTLAND", "WALES", "NORTHERN IRELAND"}
    return cc in {"FR", "FRA", "FRANCE"}


def _anno4(v) -> int | None:
    m = re.match(r"^\s*((?:18|19|20)\d{2})", str(v or ""))
    return int(m.group(1)) if m else None


def _valuta_prove_ukfr(paese: str, scheda: dict, pdl: dict,
                       dettagli: list[dict], reg_indip: list[dict]) -> str | None:
    return _valuta_prove_ukfr_ev(paese, scheda, pdl, dettagli, reg_indip)[0]


def _valuta_prove_ukfr_ev(paese: str, scheda: dict, pdl: dict,
                          dettagli: list[dict], reg_indip: list[dict]
                          ) -> tuple[str | None, dict | None]:
    """(codice, evidence). L'evidence dice QUALE prova ha fatto passare la
    regola: codici, provenienza e valore confrontato (CAP, citta', anno di
    un'azienda: nessun dato personale)."""
    citta_s = _piega_citta(scheda.get("city") or "")
    cap_s = _cap_ukfr(paese, scheda.get("postal_code") or "")
    anno_s = _anno4(scheda.get("founded"))
    # B1/B2 solo da sedi non di registro (dettagli offerte/sito): mai da
    # reg_indip (GLEIF), la cui citta'/CAP e' eco del Golden o dello stesso
    # registro (T1/T2). reg_indip resta solo per B3 (anno, mai sufficiente).
    sedi = [d for d in dettagli if _fonte_indipendente(d.get("fonte"))]

    b1 = b2 = b3 = v1 = v2 = v3 = None
    if cap_s and not (paese == "GB" and cap_s in _CAP_DOM_UK):
        for d in sedi:
            if not _paese_sede_ok(d.get("country"), paese):
                continue
            cap_d = _cap_ukfr(paese, d.get("zipcode") or d.get("postal_code") or "")
            if cap_d and cap_d == cap_s:
                b1 = f"B1:{d['fonte']}"
                v1 = cap_s
                break
    if citta_s and citta_s not in _CITTA_B2_ESCLUSE:
        if _paese_sede_ok(pdl.get("pdl_country"), paese) \
                and _piega_citta(pdl.get("pdl_locality") or "") == citta_s:
            b2 = "B2:pdl_locality"
            v2 = citta_s
        else:
            for d in sedi:
                if _paese_sede_ok(d.get("country"), paese) \
                        and _piega_citta(d.get("city") or "") == citta_s:
                    b2 = f"B2:{d['fonte']}"
                    v2 = citta_s
                    break
    if anno_s:
        an_pdl = _anno4(pdl.get("pdl_founded"))
        if an_pdl and abs(an_pdl - anno_s) <= 1:
            b3 = "B3:pdl_founded"
            v3 = an_pdl
        else:
            for r in reg_indip:
                if not _fonte_indipendente(r.get("fonte")):
                    continue
                an_r = _anno4(r.get("founded"))
                if an_r and abs(an_r - anno_s) <= 1:
                    b3 = f"B3:{r['fonte']}"
                    v3 = an_r
                    break

    # R1: l'anno (B3) da solo, anche ripetuto da due fonti, NON conferma:
    # serve una prova di luogo (B1 CAP o B2 citta'). Il candidato ha gia'
    # passato il nome esatto unico, che fa da B4: B1/B2 + B4 bastano, e B3
    # corrobota la prova di luogo quando c'e'.
    luogo = b1 or b2
    if not luogo:
        return None, None
    prove = [{"codice": cod.split(":")[0], "fonte": cod.split(":", 1)[1], "valore": val}
             for cod, val in ((b1, v1), (b2, v2), (b3, v3)) if cod]
    codice = luogo + (f"+{b3}" if b3 else "")
    return codice, {"prova_ukfr": {"regola": codice, "prove": prove,
                                   "anno_registro": anno_s, "versione": 2}}


def _num_ukfr(v) -> str:
    return re.sub(r"\s+", "", str(v or "")).upper()


def _svuotati_ukfr() -> frozenset | None:
    """(fonte, registro_id) gia' giudicati sbagliati e tolti: la lista di
    svuotamento versionata (UKFR_SVUOTA_LISTA per cambiarla). Numeri normalizzati
    (spazi tolti, maiuscolo). Lista assente, illeggibile, senza colonne o
    vuota = None: il chiamante FALLISCE CHIUSO su GB/FR."""
    import csv
    import os
    from pathlib import Path
    p = Path(os.environ.get("UKFR_SVUOTA_LISTA") or
             Path(__file__).resolve().parents[3] / "registri-ukfr-dati" / "svuota_ukfr4_lista.tsv")
    try:
        with open(p, newline="", encoding="utf-8") as f:
            rd = csv.DictReader(f, delimiter="\t")
            if not rd.fieldnames or not {"fonte", "registro_id"} <= set(rd.fieldnames):
                log.error("lista di svuotamento UK/FR senza colonne fonte/registro_id: %s", p)
                return None
            ins = frozenset((r["fonte"].strip().lower(), _num_ukfr(r["registro_id"]))
                            for r in rd if r.get("fonte") and r.get("registro_id"))
    except (OSError, UnicodeDecodeError, csv.Error):
        log.error("lista di svuotamento UK/FR non leggibile: %s", p)
        return None
    if not ins:
        log.error("lista di svuotamento UK/FR vuota: %s", p)
        return None
    return ins


def prova_indipendente_ukfr(c, company_id, pid: str, slug: str,
                            paese: str, scheda: dict,
                            nome_azienda: str = "") -> str | None:
    return prova_indipendente_ukfr_ev(c, company_id, pid, slug, paese,
                                      scheda, nome_azienda)[0]


def prova_indipendente_ukfr_ev(c, company_id, pid: str, slug: str,
                               paese: str, scheda: dict,
                               nome_azienda: str = ""
                               ) -> tuple[str | None, dict | None]:
    """Legge SOLO tabelle locali gia' popolate (nessuna chiamata di rete).
    R2: forma giuridica straniera nel nome azienda incompatibile col registro
    GB/FR -> niente prova, niente match."""
    if _forma_estera_indice(paese, nome_azienda):
        return None, None
    pdl_row = c.execute(
        "SELECT pdl_locality, pdl_country, pdl_founded FROM ats_companies "
        "WHERE platform_id = %s AND slug = %s", (pid, slug)).fetchone()
    pdl = {"pdl_locality": pdl_row[0], "pdl_country": pdl_row[1],
           "pdl_founded": pdl_row[2]} if pdl_row else {}
    dettagli = []
    if _tabella_ce(c, "aziende_dettagli"):
        d = c.execute(
            "SELECT hq_city, hq_zipcode, hq_country, hq_da FROM aziende_dettagli "
            "WHERE company_id = %s", (company_id,)).fetchone()
        if d and (d[0] or d[1]) and _fonte_indipendente(d[3]):
            dettagli.append({"city": d[0], "zipcode": d[1], "country": d[2],
                             "fonte": d[3].strip().lower()})
    reg_indip = [
        {"fonte": r[0], "city": r[1], "postal_code": r[2], "country": r[3], "founded": r[4]}
        for r in c.execute(
            "SELECT fonte, city, postal_code, country, founded FROM aziende_registro "
            "WHERE company_id = %s", (company_id,)).fetchall()
        if _fonte_indipendente(r[0])      # composte comprese, filtro unico
    ]
    return _valuta_prove_ukfr_ev(paese, scheda, pdl, dettagli, reg_indip)


def arricchisci(dsn: str, limite: int = 1000,
                paesi: list[str] | None = None, rifai: bool = False) -> dict:
    """`rifai`: ripassa le aziende GIA' trovate in un registro ma senza
    scheda (indirizzo, forma giuridica): quelle lette prima del 21/09."""
    stats: dict = {"esaminate": 0, "trovate": 0, "settore": 0,
                   "dipendenti": 0, "schede": 0, "errori": 0}
    cli = httpx.Client(timeout=25, headers={"User-Agent": _UA},
                       follow_redirects=True)
    edgar = _Edgar(cli)
    ammessi = set(paesi or list(_PAESI) + ["US"])
    svuotati = _svuotati_ukfr()
    global _DB_LOCALE
    with psycopg.connect(dsn, autocommit=True) as c:
        _DB_LOCALE = c            # per i registri caricati in tabella (BE, CA)
        # il paese: quello dell'azienda, o quello dove pubblica di piu'
        con_geo = _tabella_ce(c, "azienda_paese")
        geo_sql = """coalesce(ac.country, (
              SELECT ap.country FROM azienda_paese ap
               WHERE ap.platform_id = ac.platform_id AND ap.slug = ac.slug
               ORDER BY ap.jobs DESC LIMIT 1))""" if con_geo \
            else "ac.country"
        condizione = ("ac.reg_source IS NOT NULL AND NOT EXISTS (SELECT 1 FROM aziende_registro r WHERE r.company_id = ac.id AND r.fonte = ac.reg_source)"
                      if rifai else "ac.reg_checked_at IS NULL")
        righe = c.execute(f"""
            SELECT ac.platform_id, ac.slug, ac.company_name,
                   {geo_sql} AS paese, ac.id
              FROM ats_companies ac
             WHERE ac.is_active AND ac.job_count > 0
               AND ac.company_name IS NOT NULL
               AND {condizione}
               -- i paesi senza registro gratuito si saltano GIA' nella
               -- selezione: prima restavano in coda e venivano riletti a
               -- ogni giro, e senza LIMIT la query li trascinava tutti in
               -- memoria (26/09/2026)
               AND {geo_sql} = ANY(%s::text[])
             ORDER BY ac.job_count DESC
             LIMIT %s""", (sorted(ammessi), limite)).fetchall()
        for pid, slug, nome, paese, cid in righe:
            if stats["esaminate"] >= limite:
                break
            if paese not in ammessi:
                continue
            stats["esaminate"] += 1
            esito, fonte, evidence = None, None, None
            try:
                if paese == "US":
                    esito, fonte = edgar.cerca(nome), "edgar"
                    time.sleep(0.3)
                else:
                    fn, pausa = _PAESI[paese]
                    esito, fonte = fn(cli, nome), _FONTI[paese]
                    time.sleep(pausa)
            except Exception as exc:                  # noqa: BLE001
                stats["errori"] += 1
                log.warning("%s %s/%s: %s", paese, pid, slug,
                            type(exc).__name__)
                time.sleep(3)
                continue      # errore di rete: NON si marca, si riprova
            settore = dip = fascia = scheda = None
            if esito:
                settore, dip, fascia, scheda = (tuple(esito) + (None,))[:4]
            if paese in ("GB", "FR") and scheda:
                bloccata = None
                if svuotati is None:
                    # lista non affidabile: fallire CHIUSO, nessuna scrittura UK/FR
                    bloccata = "ukfr_lista_assente"
                elif (str(fonte).lower(), _num_ukfr(scheda.get("registro_id"))) in svuotati:
                    # stesso numero gia' tolto come sbagliato: nemmeno con prova.
                    # Blocco per (fonte, numero), scelta conservativa: possibile
                    # falso negativo su un altro tenant con lo stesso numero.
                    bloccata = "ukfr_gia_svuotato"
                if bloccata:
                    prova, evidence = None, None
                    stats[bloccata] = stats.get(bloccata, 0) + 1
                else:
                    prova, evidence = prova_indipendente_ukfr_ev(
                        c, cid, pid, slug, paese, scheda, nome)
                if prova:
                    stats["ukfr_prova_indipendente"] = stats.get("ukfr_prova_indipendente", 0) + 1
                else:
                    if not bloccata:
                        stats["ukfr_bocciate_senza_prova"] = stats.get("ukfr_bocciate_senza_prova", 0) + 1
                    settore = dip = fascia = scheda = None
            if settore or dip is not None:
                stats["trovate"] += 1
                stats["settore"] += 1 if settore else 0
                stats["dipendenti"] += 1 if dip is not None else 0
            if scrivi_scheda(c, cid, fonte, scheda, stats, evidence):
                stats["schede"] += 1
            if rifai:
                continue          # settore e dipendenti restano quelli di prima
            c.execute("""UPDATE ats_companies
                            SET industry_reg = coalesce(%s, industry_reg),
                                employees_reg = coalesce(%s, employees_reg),
                                employees_reg_band = coalesce(%s, employees_reg_band),
                                reg_source = CASE WHEN %s::text IS NOT NULL
                                     OR %s::int IS NOT NULL THEN %s
                                     ELSE reg_source END,
                                reg_checked_at = now()
                          WHERE platform_id = %s AND slug = %s""",
                      (settore, dip, fascia, settore, dip, fonte,
                       pid, slug))
    log.info("registri: %s", stats)
    return stats


def settore_dal_mix(dsn: str) -> dict:
    """Il settore DERIVATO dal nostro stesso corpus: se >=45%% delle
    offerte attive di un'azienda sta in una famiglia professionale (con
    almeno 3 offerte), quella famiglia dice il mestiere dominante dei
    SUOI annunci. Campo suo (industry_mix), mai mescolato coi registri.

    Soglia allargata il 23/09/2026 da (5 offerte, 60%%) a (3, 45%%):
    copriva 9.783 aziende, ora 21.313. Precisione misurata a mano su 30
    aziende con settore noto da registro/wikidata: ~82%% (le agenzie di
    somministrazione dicono PER CHI assumono, non cosa sono — e va
    dichiarato, e` il loro mestiere). La quota (n/tot) va in
    industry_mix_share, cosi' chi compra vede la forza del segnale."""
    with psycopg.connect(dsn, autocommit=True) as c:
        cte = """
            WITH mix AS (
              SELECT j.platform_id, j.slug, jc.family,
                     count(*) AS n,
                     sum(count(*)) OVER (PARTITION BY j.platform_id,
                                                      j.slug) AS tot
                FROM ats_jobs j
                JOIN job_classifications jc ON jc.job_id = j.id
               WHERE j.expired_at IS NULL AND jc.family IS NOT NULL
               GROUP BY 1, 2, 3),
            dominante AS (
              SELECT DISTINCT ON (platform_id, slug)
                     platform_id, slug, family, n, tot
                FROM mix
               WHERE n >= 3 AND n * 100 >= tot * 45
               ORDER BY platform_id, slug, n DESC)"""
        n = c.execute(cte + """
            UPDATE ats_companies ac
               SET industry_mix = d.family,
                   industry_mix_share = round(100.0 * d.n / d.tot, 1)
              FROM dominante d
             WHERE ac.platform_id = d.platform_id
               AND ac.slug = d.slug
               AND (ac.industry_mix IS DISTINCT FROM d.family
                    OR ac.industry_mix_share IS DISTINCT FROM
                       round(100.0 * d.n / d.tot, 1))""").rowcount
        # il mix non e' storico, e' una stima corrente: chi scende sotto
        # soglia (o perde le offerte classificate) non ha piu' un mestiere
        # dominante e la riga va aggiornata lo stesso — a NULL (26/09/2026).
        # Prima il settore vecchio restava scritto per sempre.
        tolte = c.execute(cte + """
            UPDATE ats_companies ac
               SET industry_mix = NULL, industry_mix_share = NULL
             WHERE ac.industry_mix IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM dominante d
                                WHERE d.platform_id = ac.platform_id
                                  AND d.slug = ac.slug)""").rowcount
    log.info("settore dal mix: %d aziende aggiornate, %d tolte", n, tolte)
    return {"aggiornate": n, "tolte": tolte}


def main() -> int:
    import argparse

    from .runner import ATS_DSN
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="nivult.ats.registri_imprese")
    ap.add_argument("--limite", type=int, default=1000)
    ap.add_argument("--paesi", help="es. FR,NO (default: tutti)")
    ap.add_argument("--rifai", action="store_true",
                    help="scheda di registro (indirizzo, forma) per le aziende gia' trovate")
    ap.add_argument("--mix", action="store_true",
                    help="solo il settore derivato dal corpus")
    a = ap.parse_args()
    if a.mix:
        print(json.dumps(settore_dal_mix(ATS_DSN)))
        return 0
    paesi = a.paesi.upper().split(",") if a.paesi else None
    print(json.dumps(arricchisci(ATS_DSN, a.limite, paesi, a.rifai)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
