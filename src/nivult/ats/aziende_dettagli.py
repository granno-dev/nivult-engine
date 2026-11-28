"""La scheda azienda che il mercato vende: i campi di Coresignal che si ricavano
da cio' che abbiamo gia', senza fonti chiuse (21/09/2026).

Coresignal incolla su ogni annuncio 24 campi di azienda presi da LinkedIn,
Glassdoor e Indeed. Noi quelle fonti non le tocchiamo; ma buona parte di
quei campi si DEDUCE dalle offerte stesse e dalle fonti aperte che gia'
leggiamo, e si etichetta per quello che e':

  size_range        fascia di dipendenti (stile LinkedIn) dal numero migliore
                    che abbiamo: wikidata > sito > registro > dichiarato (il
                    registro conta l'unita' legale: vedi `dipendenti`), con
                    la categoria INSEE (PME/ETI/GE) che corregge la fascia
  legal_form, founded, registration_id, hq con via/CAP/coordinate: dalla
                    scheda di registro (aziende_registro: SIRENE, Brreg, PRH,
                    CVR, EDGAR, GLEIF)
  locations         le sedi VISTE nelle offerte, con quante offerte ciascuna;
                    la prima e' la piu' frequente (is_primary)
  hq_*              la sede principale: dal registro/GLEIF se ce l'abbiamo,
                    altrimenti la sede piu' frequente delle offerte, e
                    `hq_da` dice quale delle due e'
  description       la descrizione che l'azienda da' di se' negli annunci
                    (jsonld hiringOrganization.description, SmartRecruiters
                    companyDescription): parole SUE, non nostre
  keywords          le famiglie e le tecnologie piu' frequenti nei suoi annunci
  external_urls     sameAs / url dichiarati (sito, LinkedIn, ecc.)

Una riga per tenant in `aziende_dettagli`; tutto SQL e un giro Python al
giorno, niente modelli, niente GPU.

    python -m nivult.ats.aziende_dettagli [--limite N]
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import sys
import time

import psycopg

from .geografia import iso_da_nome_paese

log = logging.getLogger("nivult.ats.aziende_dettagli")

DDL = """
CREATE TABLE IF NOT EXISTS aziende_dettagli (
  company_id     uuid PRIMARY KEY REFERENCES ats_companies(id) ON DELETE CASCADE,
  size_range     text,
  size_da        text,
  employees_best integer,
  employees_scope text,      -- group / legal_entity / self_declared
  legal_name     text,
  legal_form     text,
  legal_form_code text,
  registration_id text,
  founded        date,
  hq_latitude    real,
  hq_longitude   real,
  locations      jsonb,       -- [{city, country, state, offerte, is_primary}]
  n_locations    integer,
  hq_country     text,
  hq_state       text,
  hq_city        text,
  hq_street      text,
  hq_zipcode     text,
  hq_full_address text,
  hq_da          text,        -- gleif / sirene / brreg / prh / cvr / edgar / offerte
  description    text,
  description_da text,        -- jsonld hiringOrganization / smartrecruiters companyDescription / sito (meta description)
  external_urls  jsonb,
  keywords       jsonb,       -- {famiglie: [...], tecnologie: [...]}
  calcolato_at   timestamptz NOT NULL DEFAULT now());
ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS dettagli_at timestamptz;
"""

FASCE = ((1, 10, "1-10"), (11, 50, "11-50"), (51, 200, "51-200"), (201, 500, "201-500"), (501, 1000, "501-1000"),
         (1001, 5000, "1001-5000"), (5001, 10000, "5001-10000"), (10001, 10**9, "10001+"))


def fascia(n: int | None) -> str | None:
    if not n or n <= 0:
        return None
    for a, b, et in FASCE:
        if a <= n <= b:
            return et
    return None


def dipendenti(e_reg, e_site, e_self, e_wd, band, categoria=None, pdl_size=None) -> tuple[int | None, str | None, str | None, str | None, str | None]:
    """LA regola dei dipendenti, una sola per scheda ed export (21/09/2026).

    Il registro conta l'UNITA' LEGALE: SIRENE dava Veolia Environnement SA a
    1.499, Renault a 4, Eurofins a 374, mentre Wikidata (che conta il
    gruppo) li da' a 220.000, 179.000 e 62.000. Il compratore vuole il
    gruppo: prima Wikidata, poi cio' che l'azienda dichiara sul proprio
    sito, poi il registro, per ultimo il numero letto negli annunci (rumoroso:
    «765» per Eurofins). La categoria INSEE, quando c'e', corregge la fascia:
    GE = impresa da 5.000+, ETI = 250-4.999, anche se l'unita' legale e'
    piccola. Restituisce (numero, fonte del numero, portata del numero,
    fascia, fonte della fascia): il numero resta quello della sua fonte con
    la sua portata (1.499 = unita' legale), la fascia puo' venire da un'altra
    (INSEE GE = 5001+). Dal 24/09 la fascia PDL (dichiarata dall'azienda,
    stessa forma delle fasce LinkedIn) chiude i buchi dopo la fascia di
    registro: e' l'ultima spiaggia prima del vuoto dichiarato."""
    best, da, portata = None, None, None
    for n, fonte, scope in ((e_wd, "wikidata", "group"), (e_site, "sito", "group"),
                            (e_reg, "registro", "legal_entity"), (e_self, "dichiarato", "self_declared")):
        if n and int(n) > 0:
            best, da, portata = int(n), fonte, scope
            break
    size, size_da = fascia(best), da
    if not size and band:
        size, size_da = band, "registro (fascia)"
        if not da:
            portata = "legal_entity"
    if not size and pdl_size:
        size, size_da = pdl_size, "pdl (free dataset)"
    # La correzione INSEE resta nel vocabolario FASCE (26/09/2026: «5001+» e
    # «251-5000» non ne facevano parte): GE vuol dire impresa da 5.000+, la
    # fascia piu' vicina e' 5001-10000; ETI vuol dire 250-4.999, per punto
    # medio 1001-5000. E non tocca una fascia DICHIARATA dall'azienda (PDL):
    # un dato dichiarato non si sovrascrive con una stima.
    if size_da != "pdl (free dataset)":
        if categoria == "GE" and (best or 0) < 5000:
            size, size_da = "5001-10000", "INSEE catégorie GE (impresa, non unità legale)"
        elif categoria == "ETI" and (best or 0) < 250:
            size, size_da = "1001-5000", "INSEE catégorie ETI (impresa, non unità legale)"
    return best, da, portata, size, size_da


SQL_TENANT = """
SELECT c.id, c.employees_reg, c.employees_site, c.employees_self, c.employees_wd, c.employees_reg_band, c.country,
       c.site_description
  FROM ats_companies c
 WHERE c.job_count > 0 AND (c.dettagli_at IS NULL OR c.dettagli_at < now() - interval '7 days')
 ORDER BY c.job_count DESC
 LIMIT %s
"""
# la scheda di registro: GLEIF (sede operativa) batte i registri nazionali
# (sede legale), che battono le offerte
SQL_REGISTRO = """
SELECT fonte, legal_name, legal_form, legal_form_code, registro_id, street, postal_code, city, region, country,
       latitude, longitude, founded, website, categoria
  FROM aziende_registro WHERE company_id = %s
 ORDER BY CASE fonte WHEN 'gleif' THEN 0 ELSE 1 END, fetched_at DESC
"""
SQL_SEDI = """
SELECT coalesce(j.city, ''), coalesce(j.country, ''), coalesce(d.state, ''), count(*) AS n
  FROM ats_jobs j LEFT JOIN offerte_dettagli d ON d.job_id = j.id
 WHERE j.platform_id = %s AND j.slug = %s AND j.expired_at IS NULL
 GROUP BY 1, 2, 3 ORDER BY n DESC LIMIT 25
"""
SQL_FAMIGLIE = """
SELECT coalesce(x.family, x.v1_family) AS f, count(*) AS n
  FROM ats_jobs j JOIN job_classifications x ON x.job_id = j.id
 WHERE j.platform_id = %s AND j.slug = %s AND j.expired_at IS NULL AND coalesce(x.family, x.v1_family) IS NOT NULL
 GROUP BY 1 ORDER BY n DESC LIMIT 5
"""
SQL_TEC = """
SELECT technology, annunci FROM azienda_tecnologie WHERE platform_id = %s AND slug = %s
 ORDER BY annunci_attivi DESC, annunci DESC LIMIT 12
"""
SQL_ORG = """
SELECT j.raw->'hiringOrganization', j.raw->'jobAd'->'sections'->'companyDescription'->>'text'
  FROM ats_jobs j
 WHERE j.platform_id = %s AND j.slug = %s AND j.expired_at IS NULL
   AND (j.raw ? 'hiringOrganization' OR j.raw->'jobAd'->'sections' ? 'companyDescription')
 ORDER BY j.posted_at DESC NULLS LAST LIMIT 3
"""
COLONNE = ("company_id", "size_range", "size_da", "employees_best", "employees_scope", "locations", "n_locations",
           "hq_country", "hq_state", "hq_city", "hq_street", "hq_zipcode", "hq_full_address", "hq_da",
           "hq_latitude", "hq_longitude", "legal_name", "legal_form", "legal_form_code", "registration_id", "founded", "founded_da",
           "description", "description_da", "external_urls", "keywords")
SQL_SCRIVI = ("INSERT INTO aziende_dettagli (" + ", ".join(COLONNE) + ") VALUES (" + ", ".join(["%s"] * len(COLONNE)) + ") "
              "ON CONFLICT (company_id) DO UPDATE SET " + ", ".join(f"{c} = EXCLUDED.{c}" for c in COLONNE[1:]) + ", calcolato_at = now()")
_TAG = re.compile(r"<[^>]+>")


def _indirizzo_intero(reg: dict) -> str | None:
    """Via, CAP citta', paese: senza ripetere cio' che la via gia' contiene
    (SIRENE scrive «3 RUE DU PRE FAUCON 74000 ANNECY» tutto in `adresse`)."""
    via = (reg.get("street") or "").strip()
    pezzi = [via] if via else []
    cap_citta = " ".join(y for y in (reg.get("postal_code"), reg.get("city")) if y).strip()
    if cap_citta and cap_citta.lower() not in via.lower():
        if reg.get("city") and reg["city"].lower() in via.lower() and reg.get("postal_code") and reg["postal_code"] in via:
            pass
        else:
            pezzi.append(cap_citta)
    if reg.get("country"):
        pezzi.append(reg["country"])
    return ", ".join(pezzi) or None


def _pulito(t) -> str:
    import html as _html
    t = t if isinstance(t, str) else ""
    return re.sub(r"\s+", " ", _TAG.sub(" ", _html.unescape(_html.unescape(t)))).strip()


def _descrizione_e_url(righe) -> tuple[str | None, str | None, list[str]]:
    urls: list[str] = []
    for org, sr in righe:
        if isinstance(org, dict):
            for k in ("url", "sameAs"):
                v = org.get(k)
                for u in (v if isinstance(v, list) else [v]):
                    if isinstance(u, str) and u.startswith("http") and u not in urls:
                        urls.append(u[:200])
            d = _pulito(org.get("description"))
            if len(d) >= 80:
                return d[:1500], "jsonld hiringOrganization", urls
        if isinstance(sr, str) and len(_pulito(sr)) >= 80:
            return _pulito(sr)[:1500], "smartrecruiters companyDescription", urls
    return None, None, urls


# ── la descrizione «chi siamo» presa dal boilerplate degli annunci ────
# Banchi del 23-24/09/2026, tre giri: (1) 18 aziende scelte, 88%% giuste;
# (2) giro reale su 40 in coda: 5 estrazioni su 6 erano schede di annuncio
# (filtro ruoli troppo stretto); (3) 80 a caso: 11 su 24 ancora ruolo, per
# lo piu' il NOME che compare dentro una frase di ruolo («Positionner HYDAC
# comme...», «compliance with the Dignio QMS») o forme di seconda persona
# non coperte (vous, je, candidate, your). Regola finale: il nome da solo
# non basta, deve fare da SOGGETTO (seguito da un verbo alla terza
# persona) oppure servire una formula esplicita (about us, we are...), e
# la frase non deve parlare al candidato (_SECONDA_RX).
_ABOUT_RX = re.compile(
    r"\b(about us|chi siamo|who we are|über uns|a propos|la nostra (azienda|societ)|"
    r"notre (mission|entreprise|société)|our (company|mission|team|story)|"
    r"we (\w+ly )?(are|believe|build|exist|serve|offer|provide|specialize|help|"
    r"make|deliver|develop|design|manufacture|empower|connect|enable|strive|"
    r"founded|started|create)|nosotros|nous sommes)\b", re.IGNORECASE)
_RUOLO_RX = re.compile(
    r"\b(you will|your role|reports to|job type|position summary|job summary|"
    r"we are (currently )?(looking|recruiting|hiring|seeking)|"
    r"(is|are) (currently |always |actively )?(recruiting|hiring|looking|seeking)|"
    r"what (we|we're|we are) (are )?looking for|"
    r"join our (team|quest|crew|mission|journey)|responsible for|"
    r"responsibilities|requirements|your profile|qualifications|"
    r"years? of (related |professional )?experience|experi[êe]ncia|requisitos|"
    r"apply (now|today|here)|click (below|here)|per candidatur|candidati|"
    r"il tuo ruolo|si cerca|requisiti|aufgaben|anforderungen|wir suchen|"
    r"tentative start|work location|job description|high level of|"
    r"401\(k|dental insurance|health insurance|vision insurance|life insurance|"
    r"paid time off|employee referral|equal opportunity|foundational role|"
    r"this (is a|role)|plays a (significant |key )?role|"
    r"bewirb|bewerbung|deine unterlagen|gehaltsvorstellung|"
    r"karriereseite|vi s[öo]ker|kompetenskrav|s[öo]ker dig|"
    r"minimum of \d+ years|why this role|will not be considered)\b|"
    r"\b(job type|sector|location|salary|experience|start date|contract|industry)\s*:", re.IGNORECASE)
# la frase che parla al candidato non descrive l'azienda, in nessuna lingua
_SECONDA_RX = re.compile(
    r"\b(you|your|yours|candidate|candidat|kandidat|vous|vos|votre|"
    r"du|dein|deine|dich|uw|jouw|jij|je|haz|tienes)\b", re.IGNORECASE)
# il nome dell'azienda conta solo da SOGGETTO: seguito entro poche parole
# da un verbo alla terza persona (costruita in _boilerplate_azienda)
_VERBI3P = (r"('s)?\b.{0,80}?\b(is|are|has|have|offers?|provides?|specializes?|"
            r"founded|helps?|builds?|makes?|delivers?|operates?|serves?|develops?|designs?|"
            r"manufactures?|empowers?|connects?|enables?|employs?|launched|created|started|"
            r"raised|earned|grown|expanded|leads?)\b")

# ccTLD geografici non ambigui -> ISO 3166-1 alpha-2 (B5, 24/09/2026).
# Fuori: com/org/net/edu/gov (generici), io/ai/co/app/dev (di moda, non
# dicono il paese), eu (regionale). «uk» mappa a GB, che e' il codice
# ISO e quello usato ovunque nel motore (companies_house, export).
# Misura sulla coda senza paese: ~700 aziende su 11.969, coperte gratis
# e dichiarate.
_CCTLD = {c: c.upper() for c in (
    "de", "fr", "nl", "it", "es", "se", "at", "ch", "be", "pl", "no", "dk",
    "fi", "ie", "pt", "ca", "au", "nz", "br", "za", "in", "jp", "cz", "sk",
    "hu", "ro", "gr", "il", "ae", "sg", "hk", "my", "mx", "ar", "cl", "us",
    "tr", "kr", "tw", "th", "vn", "id", "ph", "sa", "eg", "ng", "ke", "ma",
    "tn", "gh", "ua", "by", "kz", "bg", "hr", "rs", "si", "lt", "lv", "ee",
    "is", "lu", "mt", "cy")}
_CCTLD["uk"] = "GB"


def _boilerplate_azienda(c, pid: str, slug: str, nome: str | None) -> str | None:
    """Il blocco «chi siamo» dalle 3 offerte piu' recenti dell'azienda:
    il primo paragrafo denso che nomina l'azienda o le formule da
    boilerplate, mai un paragrafo di ruolo (filtro _RUOLO_RX)."""
    righe = c.execute("""
        SELECT raw->>'description' FROM ats_jobs
         WHERE platform_id = %s AND slug = %s AND expired_at IS NULL
           AND raw ? 'description'
         ORDER BY posted_at DESC NULLS LAST LIMIT 3""", (pid, slug)).fetchall()
    # nome di riserva: molti tenant non hanno company_name, ma lo slug
    # («aesseal») e' spesso il nome che compare nel testo
    n_norm = re.sub(r"[^a-z0-9]+", " ", (nome or (slug or "").replace("-", " ")).lower()).strip()
    soggetto_rx = re.compile(re.escape(n_norm) + _VERBI3P, re.IGNORECASE) if n_norm else None
    for (descr,) in righe:
        if not descr:
            continue
        # alcune piattaforme salvano l'HTML gia' escaped (&lt;p&gt;):
        # senza unescape il filtro dei tag non prende niente e resta zuppa
        t = re.sub(r"<[^>]+>", " ", html.unescape(descr))
        t = html.unescape(re.sub(r"\s+", " ", t))
        for frase in re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-Ü])", t)[:14]:
            f = frase.strip()
            if len(f) < 150 or _RUOLO_RX.search(f) or _SECONDA_RX.search(f):
                continue
            if _ABOUT_RX.search(f) or (soggetto_rx and soggetto_rx.search(f.lower())):
                return f[:1500]
    return None


def _schema(c) -> None:
    """Il DDL solo se manca qualcosa: `ALTER TABLE ... ADD COLUMN IF NOT
    EXISTS` prende il lock esclusivo su ats_companies anche quando la
    colonna c'e' gia' (vedi dettagli._schema, 21/09)."""
    tabella = c.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'aziende_dettagli'").fetchone()
    colonna = c.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'ats_companies' AND column_name = 'dettagli_at'").fetchone()
    c.execute("SET lock_timeout = '10s'")
    if not (tabella and colonna):
        c.execute(DDL)
    # le colonne aggiunte il 21/09 sera (scheda di registro): solo su
    # aziende_dettagli, che nessun demone legge
    presenti = {r[0] for r in c.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'aziende_dettagli'")}
    for col, tipo in (("employees_scope", "text"), ("legal_name", "text"), ("legal_form", "text"), ("legal_form_code", "text"),
                      ("registration_id", "text"), ("founded", "date"), ("hq_latitude", "real"), ("hq_longitude", "real"),
                      ("founded_da", "text")):
        if col not in presenti:
            c.execute(f"ALTER TABLE aziende_dettagli ADD COLUMN {col} {tipo}")
    # site_description la scrive scheda_sito; se non e' ancora passato, la
    # colonna si crea qui (lock_timeout 10s: se la tabella e' occupata si
    # rinuncia e si riprova al prossimo giro)
    if not c.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'ats_companies' AND column_name = 'site_description'").fetchone():
        c.execute("ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS site_description text")
        c.execute("ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS site_description_at timestamptz")
    # la fonte del paese azienda (26/09/2026): PDL scrive pdl_country ma
    # country restava vuoto — la propagazione la dichiara qui
    if not c.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'ats_companies' AND column_name = 'country_source'").fetchone():
        c.execute("ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS country_source text")
    c.execute("RESET lock_timeout")


def applica(dsn: str, limite: int = 20000) -> dict:
    st = {"viste": 0, "fascia": 0, "sedi": 0, "descrizione": 0, "keywords": 0,
          "paese_pdl": 0}
    t0 = time.time()
    with psycopg.connect(dsn, autocommit=True) as c:
        _schema(c)
        tenants = c.execute(SQL_TENANT, (limite,)).fetchall()
        for cid, e_reg, e_site, e_self, e_wd, band, paese, descr_sito in tenants:
            pid, slug, nome_az, logo_domain, pdl_size, pdl_founded, az_country, pdl_country = c.execute(
                "SELECT platform_id, slug, company_name, logo_domain, pdl_size, pdl_founded, country, pdl_country "
                "FROM ats_companies WHERE id = %s", (cid,)).fetchone()
            st["viste"] += 1
            if not az_country and pdl_country:
                # il paese dichiarato dal dataset PDL riempie il vuoto, con
                # la fonte scritta accanto (26/09/2026: 34.485 aziende lo
                # avevano li' fermo, mai propagato)
                iso = iso_da_nome_paese(pdl_country)
                if iso:
                    c.execute("UPDATE ats_companies SET country = %s, "
                              "country_source = 'pdl (free dataset)' "
                              "WHERE id = %s AND country IS NULL", (iso, cid))
                    st["paese_pdl"] += 1
            try:
                registri = c.execute(SQL_REGISTRO, (cid,)).fetchall()
            except psycopg.errors.UndefinedTable:
                registri = []
            reg = dict(zip(("fonte", "legal_name", "legal_form", "legal_form_code", "registro_id", "street", "postal_code",
                            "city", "region", "country", "latitude", "longitude", "founded", "website", "categoria"),
                           registri[0])) if registri else {}
            categoria = next((r[14] for r in registri if r[14]), None)
            best, _dip_da, portata, size, size_da = dipendenti(e_reg, e_site, e_self, e_wd, band, categoria, pdl_size)
            # fondata: il registro (data vera) vince; PDL da' il solo anno e
            # la fonte lo dichiara (founded_da, export founded_source)
            if reg.get("founded"):
                fondata, fondata_da = reg["founded"], reg["fonte"]
            elif pdl_founded and str(pdl_founded).strip()[:4].isdigit():
                fondata, fondata_da = f"{str(pdl_founded).strip()[:4]}-01-01", "pdl (free dataset, solo anno)"
            else:
                fondata, fondata_da = None, None
            sedi = c.execute(SQL_SEDI, (pid, slug)).fetchall()
            locs = [{"city": ci or None, "country": co or None, "state": s or None, "offerte": n, "is_primary": i == 0}
                    for i, (ci, co, s, n) in enumerate(sedi) if ci or co]
            # la sede: dal registro se ce l'ha (con via e CAP), altrimenti la
            # citta' piu' frequente nelle offerte
            if reg.get("city") or reg.get("street"):
                hq = {"country": reg.get("country") or paese, "state": reg.get("region"), "city": reg.get("city"),
                      "street": reg.get("street"), "zipcode": reg.get("postal_code"),
                      "full_address": _indirizzo_intero(reg),
                      "lat": reg.get("latitude"), "lon": reg.get("longitude"), "da": reg["fonte"]}
            elif locs:
                hq = {"country": locs[0]["country"] or paese, "state": locs[0]["state"], "city": locs[0]["city"],
                      "street": None, "zipcode": None, "full_address": None, "lat": None, "lon": None, "da": "offerte"}
            else:
                hq = None
            # il paese mancante lo puo' dire il ccTLD del dominio: il .de
            # dice dove il dominio vive, non la sede — «meglio un piccolo
            # errore di un campo vuoto», ma la fonte si dichiara (24/09)
            iso = _CCTLD.get((logo_domain or "").rsplit(".", 1)[-1].lower())
            if iso:
                if hq and not hq["country"]:
                    hq["country"] = iso
                    hq["da"] += "+cctld"
                elif not hq:
                    hq = {"country": iso, "state": None, "city": None, "street": None,
                          "zipcode": None, "full_address": None, "lat": None, "lon": None,
                          "da": "dominio (cctld)"}
            fam = [f for f, _ in c.execute(SQL_FAMIGLIE, (pid, slug)).fetchall()]
            try:
                tec = [t for t, _ in c.execute(SQL_TEC, (pid, slug)).fetchall()]
            except psycopg.errors.UndefinedTable:
                tec = []
            desc, desc_da, urls = _descrizione_e_url(c.execute(SQL_ORG, (pid, slug)).fetchall())
            if not desc and descr_sito:
                desc, desc_da = descr_sito, "sito (meta description)"
            if not desc:
                # il boilerplate «chi siamo» degli annunci: fonte
                # dichiarata, copre chi non ha jsonld ne' sito (23/09)
                desc = _boilerplate_azienda(c, pid, slug, nome_az)
                if desc:
                    desc_da = "annunci (boilerplate)"
            # rstrip("/") prima dello split: su «https://acme.com/» l'ultimo
            # pezzo e' la stringa vuota, e «"" in u» e' vero per ogni u — il
            # sito del registro non entrava mai fra gli external_urls (26/09)
            if reg.get("website") and not any(reg["website"].rstrip("/").split("/")[-1] in u for u in urls):
                w = reg["website"] if reg["website"].startswith("http") else "https://" + reg["website"]
                urls.append(w[:200])
            kw = {"famiglie": fam, "tecnologie": tec} if (fam or tec) else None
            c.execute(SQL_SCRIVI, (cid, size, size_da, best, portata, json.dumps(locs, ensure_ascii=False) if locs else None, len(locs),
                                   (hq or {}).get("country") or paese, (hq or {}).get("state"), (hq or {}).get("city"),
                                   (hq or {}).get("street"), (hq or {}).get("zipcode"), (hq or {}).get("full_address"), (hq or {}).get("da"),
                                   (hq or {}).get("lat"), (hq or {}).get("lon"),
                                   reg.get("legal_name"), reg.get("legal_form"), reg.get("legal_form_code"), reg.get("registro_id"), fondata, fondata_da,
                                   desc, desc_da, json.dumps(urls) if urls else None, json.dumps(kw, ensure_ascii=False) if kw else None))
            c.execute("UPDATE ats_companies SET dettagli_at = now() WHERE id = %s", (cid,))
            st["fascia"] += bool(size); st["sedi"] += bool(locs); st["descrizione"] += bool(desc); st["keywords"] += bool(kw)
            if st["viste"] % 500 == 0:
                log.info("aziende_dettagli: %s in %.0f s", st, time.time() - t0)
    return st


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--limite", type=int, default=20000)
    ap.add_argument("--tutte", action="store_true", help="rifa' anche le schede fresche (dopo una modifica della regola)")
    a = ap.parse_args(argv)
    if a.tutte:
        global SQL_TENANT
        SQL_TENANT = SQL_TENANT.replace("AND (c.dettagli_at IS NULL OR c.dettagli_at < now() - interval '7 days')", "")
    dsn = os.environ.get("ATS_DATABASE_URL")
    if not dsn:
        for f in ("/opt/nivult/.env", "/opt/nivult/engine/.env"):
            try:
                with open(f) as fh:
                    m = re.search(r"^POSTGRES_PASSWORD=(.*)$", fh.read(), re.MULTILINE)
                if m:
                    dsn = "postgresql://nivult:" + m.group(1).strip() + "@127.0.0.1:5432/nivult_ats"
                    break
            except OSError:
                pass
    print("Aziende dettagli:", applica(dsn, a.limite))
    return 0


if __name__ == "__main__":
    sys.exit(main())
