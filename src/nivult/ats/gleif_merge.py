"""Merge GLEIF -> Golden Record: export dei match accettati e applicazione.

Fase A del blocco GLEIF (08/12/2026). `--esporta-accettati` scrive lo
snapshot JSONL dei soli match T1/T2/T4 con status 'accettato' (decisione del
capocantiere: T3/T5/T6, conflitti N:1 e T0 incoerenti restano fuori).
`--applica` e' DRY-RUN di default e scrive solo con `--conferma` piu'
`--backup-file` esistente e non vuoto. `--annulla` e' il rollback chirurgico
(dry-run di default, stesse guardie di --applica).

Regole della fase B (decisioni del capocantiere, 08/12/2026):

1. GLEIF riempie, non sovrascrive, sede e fondazione: nella scheda
   `aziende_registro` paese/citta'/fondazione si scrivono solo se il Golden
   ha il campo NULL o gia' lo stesso valore (confronto normalizzato,
   case-insensitive; per la data: stesso giorno). Sul disaccordo il campo
   resta NULL e il valore GLEIF si registra in
   `evidence->'gleif_disaccordi'`: consultabile, ma non vince la
   survivorship (gleif e' primo per hq_* e legal_name). Idempotente: al
   secondo giro il valore scritto da GLEIF risulta 'confermato' e la scheda
   non cambia.
2. `region` non si scrive MAI (GLEIF usa ISO-3166-2, la colonna hq_region
   dei Golden usa nomi estesi: formati incoerenti).
3. legal_name, LEI (registro_id), forma giuridica (ELF): GLEIF vince
   sempre — e' l'autorita' di registro.
4. Stretta su T4: i match T4 con n_lei >= 5 (nome con troppi omonimi nel
   paese, es. «Innova» a Roma con 15 LEI) sono esclusi dal set export e
   guardati anche in piano_match (export vecchi).
5. Le guardie di fase A (canonical non-dominio, LEI in bilanci, LEI diverso
   sul Golden, conflitti dominio/LEI, ...) restano invariate.
6. Mai T3/T5/T6/conflitti.
7. Guardie di qualita' QC (STOP pre-scrittura 10/12/2026, 7 match chiaramente
   sbagliati su campione 55): i match per NOME (T2/T4) passano tre guardie,
   ciascuna con contatore di scarto nel riepilogo (salta:<motivo>). Il match
   di registro T1 — identificativo identico, stessa giurisdizione — resta
   l'unico canale sempre ammesso:
   a. registry-id: Golden gia' con numero di registro (qualsiasi fonte) ->
      vale SOLO il match esatto su quel numero, nessun match per nome
      (AVEVA Ltd -> AVEVA Group, Browns -> Farfetch, Petroineos UK ->
      Jersey, LayerZero Canada -> BVI);
   b. sede legale: il paese della sede LEGALE dell'entita' GLEIF deve
      coincidere col paese del Golden — la «headquarters» che una controllata
      estera dichiara come HQ globale non basta; Golden senza paese ->
      nessun match per nome (Air Products PL su golden US, Zimmer PT con
      legale BE);
   c. entita' non ordinarie: categorie GLEIF non GENERAL (enti pubblici,
      branch, fondi, ...) e Golden su dominio governativo (.gov, ca.gov,
      gov.uk, .gouv.fr, .edu) -> nessun match per nome (Sanbruno ca.gov ->
      State of California);
   d. dominio non corrobora (STOP QC 11/12/2026): sempre sui T4 (omonimi,
      2-4 LEI candidati) e sui T2 il cui nome agganciato — tolti forma
      giuridica e stopword — e' un token solo. La SLD del dominio del
      Golden deve «parlare» col nome agganciato: contenerne un token >= 4
      NON generico (TOKEN_GENERICI_NOME), esserne contenuta nel nome
      compattato (SLD >= 5 e non generica), o iniziarne l'acronimo delle
      iniziali (>= 3). Golden senza dominio -> escluso. Un nome generico
      monoparola agganciato per omonimia a un'entita' GLEIF senza alcun
      legame col dominio del Golden — «Connect» (mheducation.com, McGraw
      Hill) -> Connect Holding LLC — e un suffisso condiviso come
      «bank.in» su «HDFC BANK» sono i difetti che questa guardia
      intercetta;
   e. ex ragione sociale (STOP QC 11/12/2026, seconda stretta): se il
      match T2/T4 e' su un altro nome (`match_su=other`) di tipo
      `PREVIOUS_LEGAL_NAME`, il dominio del Golden deve corroborare anche
      il nome legale ATTUALE (stessa funzione e regole di d); altrimenti
      escluso con `ex_nome_non_corrobora` (Seokratie -> Dziki Investment,
      Harklinikken -> MH-Investment, Boardtalk -> AB SoLiamo).
      Entrambe le stretta 2 sono solo restrittive: non aggiungono match.

Il canale durevole NON e' una scrittura diretta su companies_golden ne' su
company_claims: il build notturno (company_shadow -> company_outcore)
rigenera i claim dalle tabelle sorgente e una riga inserita a mano in
company_claims verrebbe ignorata dal build (mai revocata, ma inerte). Il
canale e' quello gia' esistente, lo stesso di nivult.ats.gleif +
nivult.ats.bilanci:

1. una riga `aziende_registro` con fonte='gleif' per il tenant scelto del
   Golden (scheda: sede HQ con fallback legale, forma ELF, indirizzo e
   fondazione secondo la regola 1, regione mai, website NULL per non
   toccare primary_domain, evidence con marcatore 'gleif:bulk');
2. il LEI sul soggetto (`ats_companies.lei` o `company_domains.lei`, solo
   se NULL, lei_source='gleif:bulk'): senza di esso il soggetto
   `registry:gleif:<cc>:<lei>` creato dalla scheda formerebbe un componente
   NUOVO (golden nuovo) invece di unirsi a quello esistente.

Il build notturno poi attacca i claim `lei:<LEI>` al Golden perche' la
chiave entra nelle entity_keys dell'entita' risolta, e la survivorship
esistente (gleif primo per legal_name/hq_*/lei) decide i valori. Il merge
non cambia golden_id/canonical_key se il Golden ha canonical_key di dominio
(o gia' `lei:<LEI>`): per questo i match con canonical_key registry:/tenant:
vengono saltati, insieme a quelli con LEI gia' presente su un altro Golden
(o su righe che oggi non sono in nessun Golden), con LEI diverso sul Golden,
con il LEI in bilanci quando la riga ESEF non e' gia' nel build (i suoi
claim, headcount in testa, si attaccherebbero al Golden) o quando il Golden
ha gia' un LEI diverso, e con il dominio del soggetto in conflitto LEI (il
dominio diventerebbe 'holding' e la canonical_key cambierebbe).

`--annulla` (rollback chirurgico): cancella le schede inserite dal merge
(fonte='gleif' AND evidence->>'merge'='gleif:bulk' — il marcatore distingue
le schede del merge da quelle del modulo API nivult.ats.gleif, che hanno
evidence NULL) e azzera lei/lei_source dove lei_source='gleif:bulk'
(marcatore usato solo da questo merge; bilanci usa 'esef:*'). NON tocca le
tabelle del build: companies_golden/company_claims/company_entity_members/
company_domain_policies si rigenerano da sole al build notturno successivo,
una volta tolte le sorgenti. Per il ripristino totale c'e' il pg_dump del
paracadute (ROLLBACK.md nella directory di backup).
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import logging
import random
import re
import resource
import time
import uuid
import zipfile
from collections import defaultdict, deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psycopg

from nivult.ats.company_resolution import (
    GLEIF_BULK_MARKER,
    Subject,
    domain_key,
    normalize_lei,
    normalize_linkedin_slug,
    normalize_registry_key,
    replace_subject_registries,
    resolve_subjects,
    scheda_gleif_bulk,
    subjects_from_ats_rows,
)
from nivult.ats.registri_imprese import _norm as norm_nome
from nivult.domain_guard import inspect_domain

log = logging.getLogger("nivult.ats.gleif_merge")

EXPORT_NOME = "export-accettati.jsonl"
ZIP_GLEIF_NOME = "gleif-lei2.csv.zip"
REPORT_PROVA_NOME = "prova-risoluzione-report.json"
ESCLUSI_PROVA_NOME = "esclusi-risoluzione.jsonl"
TIER_AMMESSI = ("T1", "T2", "T4")
LEI_SOURCE = GLEIF_BULK_MARKER
# decisione 4: T4 con n_lei >= soglia = nome generico con troppi omonimi
T4_N_LEI_MAX = 5

# Guardie di qualita' (STOP QC 10/12/2026, campione 55: 7 match chiaramente
# sbagliati). Valgono sui match per NOME (T2/T4): il match di registro T1 —
# identificativo identico, stessa giurisdizione — resta l'unico canale
# sempre ammesso. La prima guardia che scatta decide il motivo: un match
# scartato si conta una volta sola nel riepilogo (salta:<motivo>).
MOTIVO_GOLDIA_REGISTRATO = "golden_gia_registrato"
MOTIVO_SEDE_LEGALE = "sede_legale_non_coincide"
MOTIVO_ENTITA_NON_ORDINARIA = "entita_non_ordinaria"
MOTIVO_DOMINIO_NON_CORROBORA = "dominio_non_corrobora"
MOTIVO_EX_NOME_NON_CORROBORA = "ex_nome_non_corrobora"
# Categorie GLEIF (Entity.EntityCategory, gia' in staging) escluse dal match
# per nome: enti pubblici/governativi, branch, fondi, ...
CATEGORIE_ESCLUSE_NOME = frozenset({
    "FUND", "BRANCH", "SOLE_PROPRIETOR", "INTERNATIONAL_ORGANIZATION",
    "RESIDENT_GOVERNMENT_ENTITY",
})
# Golden su dominio governativo/istituzionale: niente match per nome (dominio
# condiviso o sporco attacca enti pubblici a bacheche locali: ca.gov sporco
# su una citta' -> State of California).
SUFFISSI_DOMINIO_ENTE_PUBBLICO = (
    ".gov", ".gov.uk", ".ca.gov", ".gouv.fr", ".edu",
)
CAMPI_SCHEDA = ("legal_name", "registro_id", "legal_form_code", "legal_form",
                "street", "postal_code", "city", "region", "country",
                "founded", "website", "categoria", "status", "evidence")

_SQL_EXPORT = """
SELECT c.golden_id, c.lei, c.tier, c.confidence, c.evidence,
       g.canonical_key, g.trade_name, g.legal_name, g.primary_domain,
       g.hq_country, g.hq_region, g.hq_city, g.lei, g.registry_country,
       g.registry_id, g.founded_date,
       e.legal_name, e.legal_addr1, e.legal_city, e.legal_region,
       e.legal_country, e.legal_postal,
       e.hq_addr1, e.hq_city, e.hq_region, e.hq_country, e.hq_postal,
       e.jurisdiction, e.entity_category, e.elf_code, e.entity_status,
       e.creation_date, e.reg_authority_id, e.reg_entity_id, e.registration_status
  FROM gleif_match_candidates c
  JOIN golden_snapshot g ON g.golden_id = c.golden_id
  JOIN gleif_entities e ON e.lei = c.lei
 WHERE c.status = 'accettato' AND c.tier IN ('T1', 'T2', 'T4')
 ORDER BY c.golden_id
"""


def _leggi_meta(workdir: Path, nome: str, default=None):
    percorso = workdir / "meta" / nome
    if not percorso.exists():
        return default
    testo = percorso.read_text().strip()
    return json.loads(testo) if nome.endswith(".json") else testo


def righe_export(con, provenienza: Mapping[str, Any] | None = None) -> list[dict]:
    """I match accettati (T1/T2/T4) con valori Golden, payload GLEIF ed
    evidenza. Solo lettura dalla connessione DuckDB del workdir."""
    provenienza = dict(provenienza or {})
    righe = []
    for r in con.execute(_SQL_EXPORT).fetchall():
        (golden_id, lei, tier, confidence, evidence,
         canonical_key, trade_name, g_legal, primary_domain,
         g_country, g_region, g_city, g_lei, g_reg_country, g_reg_id, g_founded,
         e_legal, l_addr1, l_city, l_region, l_country, l_postal,
         h_addr1, h_city, h_region, h_country, h_postal,
         jurisdiction, categoria, elf, e_status, creation,
         reg_auth, reg_id, reg_status) = r
        righe.append({
            "golden_id": golden_id, "lei": lei, "tier": tier,
            "confidence": confidence,
            "evidence": json.loads(evidence) if evidence else {},
            "golden": {
                "canonical_key": canonical_key, "trade_name": trade_name,
                "legal_name": g_legal, "primary_domain": primary_domain,
                "hq_country": g_country, "hq_region": g_region, "hq_city": g_city,
                "lei": g_lei, "registry_country": g_reg_country,
                "registry_id": g_reg_id, "founded_date": g_founded,
            },
            "gleif": {
                "legal_name": e_legal, "elf_code": elf, "entity_category": categoria,
                "entity_status": e_status, "registration_status": reg_status,
                "jurisdiction": jurisdiction, "reg_authority_id": reg_auth,
                "reg_entity_id": reg_id, "creation_date": creation,
                "hq": {"street": h_addr1, "city": h_city, "region": h_region,
                       "postal_code": h_postal, "country": h_country},
                "legal": {"street": l_addr1, "city": l_city, "region": l_region,
                          "postal_code": l_postal, "country": l_country},
            },
            "provenienza": provenienza,
        })
    return righe


def t4_n_lei_alto(match: Mapping[str, Any]) -> bool:
    """Decisione 4: un T4 con n_lei >= T4_N_LEI_MAX e' un nome generico con
    troppi omonimi nel paese (es. «Innova» a Roma con 15 LEI): fuori dal set.
    Vale sull'export (esporta_accettati) e come guardia in piano_match."""
    if match.get("tier") != "T4":
        return False
    try:
        return int((match.get("evidence") or {}).get("n_lei") or 0) >= T4_N_LEI_MAX
    except (TypeError, ValueError):
        return False


def _dominio_ente_pubblico(dominio: Any) -> bool:
    """Dominio governativo/istituzionale del Golden (o di un suo tenant)."""
    if not dominio:
        return False
    d = str(dominio).strip().casefold()
    return any(d == s or d.endswith(s) for s in SUFFISSI_DOMINIO_ENTE_PUBBLICO)


# Stopword tolte dal nome agganciato prima di contare i token (la forma
# giuridica e' gia' tolta da _norm a monte, nel name_norm dell'export).
STOPWORDS_NOME = frozenset({
    "the", "and", "of", "de", "del", "della", "der", "des", "di", "du",
    "van", "von", "und", "en", "et", "y", "le", "la", "les", "el", "los",
    "las",
})
# Token generici che NON valgono come prova di identita' fra nome e
# dominio (STOP QC 11/12/2026, seconda stretta: «bank.in» e' il suffisso
# condiviso delle banche indiane — tmb.bank.in, hdfc.bank.in — e «bank»
# in «HDFC BANK» non corrobora Tmb -> HDFC BANK). Forme giuridiche e
# stopword non si duplicano qui: sono gia' tolte a monte da `_norm` e da
# `tokens_nome_agganciato` (STOPWORDS_NOME).
TOKEN_GENERICI_NOME = frozenset({
    "bank", "banque", "banca",
    "group", "gruppe", "holding", "holdings",
    "international", "global", "capital", "media",
    "service", "services", "solutions", "systems",
    "tech", "technology", "technologies",
    "consulting", "partners", "industries", "management",
    "finance", "financial", "energy", "digital", "software", "labs",
    "first", "national", "american", "united", "trust",
    "invest", "investment", "investments",
    "insurance", "credit", "union", "company", "corporation",
})
# Precedenza fra i tipi GLEIF quando lo stesso (lei, name_norm) compare
# piu' volte fra gli altri nomi: vincono i nomi d'uso/attuali sui previous.
PRECEDENZA_TIPO_ALTRO = {
    "TRADING_OR_OPERATING_NAME": 0,
    "ALTERNATIVE_LANGUAGE_LEGAL_NAME": 1,
    "PREFERRED_ASCII_TRANSLITERATED_LEGAL_NAME": 2,
    "AUTO_ASCII_TRANSLITERATED_LEGAL_NAME": 3,
    "PREVIOUS_LEGAL_NAME": 4,
}
# Soglie della guardia «dominio non corrobora»: token distintivo del nome,
# SLD contenuta nel nome compattato (>= 5 e non generica), acronimo (>= 3).
MIN_TOKEN_DOMINIO = 4
MIN_SLD_COMPATTATO = 5
MIN_ACRONIMO_DOMINIO = 3
# Decisione 3 (12/12/2026, rilavorazione PDL): confronto nomi quando il
# dominio eTLD+1 coincide GIA' esattamente. Soglie dei confronti in piu'
# sulle forme normalizzate (NON sono soglie di similarita' piu' basse):
# contenimento fra forme compatte (il piu' corto deve valere quanto la SLD
# compattata della guardia 4), prefisso comune fra forme compatte.
MIN_COMPATTO_CONTENUTO = 5
MIN_PREFISSO_COMUNE = 6


def compatto_nome(nome: Any) -> str:
    """Forma compatta [a-z0-9] del nome: niente spazi, punteggiatura,
    accenti — «add up» e «addup» coincidono, come «corebridge solutions» e
    «corebridgesolutions» (decisione 3, 12/12/2026)."""
    return re.sub(r"[^a-z0-9]+", "", str(nome or "").casefold())


def nome_senza_suffissi_estesi(nome: Any) -> str:
    """Il nome senza i suffissi marketing dopo `|` o ` - ` e senza i gruppi
    tra parentesi (decorazioni tipo «talent(h)ify» che altrimenti romperebbero
    la forma compatta: la parentesi interna a una parola si rimuove senza
    lasciare spazio, le altre con uno spazio)."""
    testo = re.sub(r"(\w)\([^)]*\)(\w)", r"\1\2", str(nome or ""))
    testo = re.sub(r"\([^)]*\)", " ", testo)
    return re.split(r"\|| - ", testo, maxsplit=1)[0]


_RX_NOME_SEGNAPOSTO = re.compile(
    r"^(careers?|jobs)\b|\b(icims|workday|greenhouse|lever|ashby|bamboohr|"
    r"smartrecruiters|recruitee|successfactors|taleo|ultipro|adp|join|"
    r"personio|teamtailor|jobvite|workable)\b[^\n]*\b(careers?|jobs?|portal)\b",
    re.IGNORECASE)


def nome_ats_segnaposto(nome: Any) -> bool:
    """Nome segnaposto di un ATS («iCIMS Careers Portal», «Careers X» dallo
    slug della bacheca): trattato come nome ASSENTE, non come nome
    discordante (decisione 3). Pattern corti ed espliciti: prefisso
    careers/jobs, oppure piattaforma ATS + careers/portal. Gli slug
    schiacciati tipo BambooHR («Sistemaaccount») non sono elencati qui:
    li riconoscono le forme compatte (uguaglianza/contenimento/prefisso)."""
    testo = str(nome or "").strip()
    if not testo:
        return False
    return _RX_NOME_SEGNAPOSTO.search(testo) is not None


def tokens_nome_agganciato(nome_norm: Any) -> list[str]:
    """Token del nome agganciato (gia' normalizzato come name_norm) senza
    stopword: e' la misura «un token solo» della guardia sul dominio."""
    return [t for t in norm_nome(str(nome_norm or "")).split()
            if t not in STOPWORDS_NOME]


def etichetta_sld_dominio(dominio: Any) -> str | None:
    """Etichetta registrabile del dominio del Golden (SLD eTLD+1-aware,
    come `qualita_golden.etichetta_registrable` — qui per non importare
    qualita_golden, che dipende da questo modulo): minuscola, senza
    trattini ne' altro non alfanumerico — la stessa traslitterazione con
    cui il modulo normalizza i nomi, applicata alla SLD."""
    if not dominio:
        return None
    estratto = inspect_domain(dominio)
    if estratto.domain:
        grezza = estratto.domain.split(".")[0]
    else:
        parti = str(dominio).lower().split(".")
        grezza = parti[-2] if len(parti) >= 2 else parti[0]
    sld = re.sub(r"[^a-z0-9]+", "", grezza)
    return sld or None


def dominio_corrobora_nome(sld: str, tokens: list[str]) -> bool:
    """La SLD «parla» col nome senza usare token generici come prova: ne
    contiene un token distintivo >= 4, oppure (SLD >= 5 e non generica) e'
    contenuta nel nome compattato, oppure la SLD inizia con l'acronimo
    delle iniziali del nome (>= 3 lettere, clausola invariata)."""
    if any(len(t) >= MIN_TOKEN_DOMINIO and t not in TOKEN_GENERICI_NOME
           and t in sld for t in tokens):
        return True
    if (len(sld) >= MIN_SLD_COMPATTATO and sld not in TOKEN_GENERICI_NOME
            and sld in "".join(tokens)):
        return True
    acronimo = "".join(t[0] for t in tokens)
    return len(acronimo) >= MIN_ACRONIMO_DOMINIO and sld.startswith(acronimo)


def guardie_qualita_nome(match: Mapping[str, Any],
                         stato: Mapping[str, Any], *,
                         guardia_dominio: bool = True) -> str | None:
    """Le quattro guardie QC sui match per nome (T2/T4); il match di
    registro T1 passa sempre. Ritorna il motivo di scarto o None. Le
    guardie girano DOPO le guardie di policy (canonical/LEI/bilanci): i
    contatori salta:<motivo> misurano i match che altrimenti scriverebbero.
    `guardia_dominio=False` disattiva solo la guardia 4: serve al banco per
    verificare che sia solo restrittiva (applica nuovo ⊆ applica vecchio)."""
    if match.get("tier") == "T1":
        return None
    # 1) registry-id: il Golden gia' identificato da un numero di registro
    #    (qualsiasi fonte) vale SOLO col match esatto su quel numero (T1);
    #    un nome simile — anche 'other'/'transliterated' — non basta piu':
    #    controllate traslitterate e capogruppi restano fuori (AVEVA Ltd ->
    #    AVEVA Group, Browns -> Farfetch, Petroineos UK -> Jersey,
    #    LayerZero Canada -> BVI).
    if stato.get("registry_country") and stato.get("registry_id"):
        return MOTIVO_GOLDIA_REGISTRATO
    gleif = match.get("gleif") or {}
    # 2) sede legale: il paese della sede LEGALE dell'entita' GLEIF deve
    #    coincidere col paese del Golden. La «headquarters» — quella che una
    #    controllata estera dichiara come HQ globale del gruppo — non basta
    #    (Air Products: sede legale PL su golden US; Zimmer PT: legale BE).
    #    Golden senza paese: nessun match per nome.
    paese_golden = _norm_paese(stato.get("hq_country"))
    paese_legale = _norm_paese((gleif.get("legal") or {}).get("country"))
    if (paese_golden is None or paese_legale is None
            or paese_golden != paese_legale):
        return MOTIVO_SEDE_LEGALE
    # 3) entita' non ordinarie: enti pubblici/governativi, branch, fondi
    #    (categoria GLEIF) e Golden su dominio governativo (ca.gov sporco su
    #    una bacheca municipale -> State of California).
    if (gleif.get("entity_category") or "GENERAL") != "GENERAL":
        return MOTIVO_ENTITA_NON_ORDINARIA
    domini: list[Any] = [stato.get("primary_domain")]
    for t in stato.get("tenants") or []:
        domini.extend((t.get("site_domain"), t.get("logo_domain")))
    if any(_dominio_ente_pubblico(d) for d in domini):
        return MOTIVO_ENTITA_NON_ORDINARIA
    # 4) dominio non corrobora: sempre sui T4 (omonimi, 2-4 LEI candidati) e
    #    sui T2 il cui nome agganciato — tolti forma giuridica (gia' tolta
    #    nel name_norm) e stopword — si riduce a un token solo: un nome
    #    generico monoparola agganciato per omonimia a un'entita' GLEIF
    #    omonima senza legame col dominio del Golden (Connect su
    #    mheducation.com -> Connect Holding LLC) deve essere corroborato
    #    dalla SLD del dominio del Golden. I token generici
    #    (TOKEN_GENERICI_NOME: «bank» su bank.in, «software», «group», ...)
    #    non valgono come prova. Golden senza dominio: escluso.
    #    4b) match su ex ragione sociale (`match_su=other` con tipo
    #    `PREVIOUS_LEGAL_NAME`, qualunque tier per nome T2/T4): il nome di
    #    oggi puo' non c'entrare piu' col Golden (Seokratie -> Dziki
    #    Investment): il dominio deve corroborare anche il nome legale
    #    ATTUALE, altrimenti `ex_nome_non_corrobora`. Solo restrittiva: si
    #    somma al controllo sul nome agganciato, non lo sostituisce.
    if guardia_dominio:
        ev = match.get("evidence") or {}
        tokens = tokens_nome_agganciato(ev.get("nome"))
        sld = etichetta_sld_dominio(stato.get("primary_domain"))
        if (match.get("tier") == "T4" or len(tokens) <= 1) and (
                sld is None or not dominio_corrobora_nome(sld, tokens)):
            return MOTIVO_DOMINIO_NON_CORROBORA
        if (ev.get("match_su") == "other"
                and ev.get("tipo_altro_nome") == "PREVIOUS_LEGAL_NAME"):
            tokens_attuali = tokens_nome_agganciato(gleif.get("legal_name"))
            if sld is None or not dominio_corrobora_nome(sld, tokens_attuali):
                return MOTIVO_EX_NOME_NON_CORROBORA
    return None


def esporta_accettati(workdir: Path) -> dict:
    """Scrive export-accettati.jsonl + meta nel workdir. Nessuna scrittura
    fuori dal workdir: il DuckDB e' aperto in sola lettura."""
    import duckdb  # import locale: il modulo resta importabile senza duckdb

    download = _leggi_meta(workdir, "download-meta.json", {}) or {}
    provenienza = {
        "publish_date": download.get("publish_date"),
        "url": download.get("url"),
        "sha256": (_leggi_meta(workdir, "sha256.txt", "") or "").split()[0] or None,
        "esportato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    con = duckdb.connect(str(workdir / "gleif.duckdb"), read_only=True)
    try:
        righe = righe_export(con, provenienza)
    finally:
        con.close()
    esclusi_t4 = sum(1 for r in righe if t4_n_lei_alto(r))
    righe = [r for r in righe if not t4_n_lei_alto(r)]
    distinte = {(r["golden_id"], r["lei"]) for r in righe}
    if len(distinte) != len(righe):
        raise RuntimeError(f"export non 1:1: {len(righe)} righe, {len(distinte)} coppie")
    per_tier = {}
    for r in righe:
        per_tier[r["tier"]] = per_tier.get(r["tier"], 0) + 1
    percorso = workdir / EXPORT_NOME
    with percorso.open("w", encoding="utf-8") as f:
        for r in righe:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    meta = {"righe": len(righe), "per_tier": per_tier,
            "esclusi_t4_n_lei": esclusi_t4, "file": EXPORT_NOME,
            "provenienza": provenienza}
    (workdir / "export-accettati.meta.json").write_text(
        json.dumps(meta, indent=1, ensure_ascii=False))
    log.info("export accettati: %s (esclusi T4 n_lei>=%d: %d)",
             per_tier, T4_N_LEI_MAX, esclusi_t4)
    return meta


def _arricchisci_match_su(workdir: Path, righe: list[dict]) -> None:
    """Popola `evidence['match_su']` ('legal'/'other') e, per i match su
    altro nome, `evidence['tipo_altro_nome']` leggendo in streaming le
    colonne `.type` di OtherEntityNames dallo zip GLEIF del workdir,
    ristretto ai LEI dell'export (mai l'intera tabella nomi in memoria).
    Senza zip (banchi sintetici) lascia `evidence` invariato."""
    bersaglio = [r for r in righe
                 if r.get("tier") != "T1" and (r.get("evidence") or {}).get("nome")]
    archivio = workdir / ZIP_GLEIF_NOME
    if not bersaglio or not archivio.is_file():
        return
    from nivult.ats.gleif_bulk import norm_nome_gleif  # import locale: modulo leggero

    da_verificare: dict[str, set[str]] = defaultdict(set)
    for r in bersaglio:
        ev = r["evidence"]
        if norm_nome_gleif((r.get("gleif") or {}).get("legal_name")) == ev["nome"]:
            ev["match_su"] = "legal"
        else:
            da_verificare[r["lei"]].add(ev["nome"])
    if not da_verificare:
        return
    tipi: dict[tuple[str, str], str] = {}
    with zipfile.ZipFile(archivio) as zf:
        nome_csv = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        with zf.open(nome_csv) as grezzo, \
                io.TextIOWrapper(grezzo, encoding="utf-8-sig", errors="replace") as testo:
            lettore = csv.reader(testo)
            header = next(lettore)
            coppie = [(header.index(c[:-len(".type")]), i)
                      for i, c in enumerate(header)
                      if c.endswith(".type") and "OtherEntityName" in c]
            for riga in lettore:
                if riga[0] not in da_verificare:
                    continue
                attesi = da_verificare[riga[0]]
                for i_val, i_tipo in coppie:
                    if i_val >= len(riga) or not riga[i_val].strip():
                        continue
                    nome_norm = norm_nome_gleif(riga[i_val])
                    if nome_norm not in attesi:
                        continue
                    tipo = riga[i_tipo].strip() if i_tipo < len(riga) else ""
                    chiave = (riga[0], nome_norm)
                    if (PRECEDENZA_TIPO_ALTRO.get(tipo, 9)
                            < PRECEDENZA_TIPO_ALTRO.get(tipi.get(chiave, ""), 9)):
                        tipi[chiave] = tipo
    for r in bersaglio:
        ev = r["evidence"]
        if ev.get("match_su") == "legal":
            continue
        ev["match_su"] = "other"
        tipo = tipi.get((r["lei"], ev["nome"]))
        if tipo:
            ev["tipo_altro_nome"] = tipo


def carica_export(percorso: Path) -> list[dict]:
    with percorso.open(encoding="utf-8") as f:
        righe = [json.loads(riga) for riga in f if riga.strip()]
    _arricchisci_match_su(percorso.parent, righe)
    return righe


def _blocco_sede(gleif: Mapping[str, Any]) -> tuple[Mapping[str, Any], str]:
    """Il blocco indirizzo della scheda: quello operativo (HQ) se presente,
    altrimenti il legale — la stessa convenzione di nivult.ats.gleif
    (`headquartersAddress or legalAddress`). Un blocco solo, mai misto:
    citta' di uno e paese dell'altro darebbero un indirizzo che non esiste."""
    hq, legal = gleif.get("hq") or {}, gleif.get("legal") or {}
    campi = ("street", "city", "region", "country", "postal_code")
    if any(hq.get(k) for k in campi):
        return hq, "hq"
    return legal, "legale"


def indirizzo_scheda(gleif: Mapping[str, Any]) -> dict:
    """Sede per la scheda: blocco HQ se presente, altrimenti legale. Il
    paese ripiega sulla giurisdizione."""
    addr, _ = _blocco_sede(gleif)
    return {"street": addr.get("street"), "city": addr.get("city"),
            "region": addr.get("region"), "postal_code": addr.get("postal_code"),
            "country": addr.get("country") or gleif.get("jurisdiction")}


def _norm_paese(valore: Any) -> str | None:
    if valore is None:
        return None
    return str(valore).strip().upper() or None


def _norm_citta(valore: Any) -> str | None:
    # stessa forma di gleif_bulk.norm_citta, ridefinita qui per non
    # trascinare duckdb/httpx in un modulo che deve restare leggero
    if valore is None:
        return None
    testo = re.sub(r"[^a-z0-9]+", " ", str(valore).casefold()).strip()
    return testo or None


def _norm_giorno(valore: Any) -> str | None:
    if valore is None:
        return None
    return str(valore)[:10] or None


def _riempi_o_ometti(golden_val: Any, gleif_val: Any, norm) -> tuple[Any, str]:
    """Decisione 1: GLEIF riempie, non sovrascrive. Ritorna (valore, esito)
    con esito in riempito / confermato / omesso_disaccordo / assente_in_gleif.
    'confermato' riscrive lo stesso valore: innocuo al primo giro, ed e' cio'
    che rende il secondo giro identico al primo (idempotenza)."""
    g, e = norm(golden_val), norm(gleif_val)
    if e is None:
        return None, "assente_in_gleif"
    if g is None:
        return gleif_val, "riempito"
    if g == e:
        return gleif_val, "confermato"
    return None, "omesso_disaccordo"


def scheda_da_gleif(gleif: Mapping[str, Any], lei: str, *,
                    golden: Mapping[str, Any], elf_nome: str | None = None,
                    ) -> tuple[dict, dict]:
    """La riga aziende_registro (fonte='gleif') per il match + la disposizione
    per campo (per il report). `golden` porta hq_country/hq_city/founded_date
    LIVE. Regole: anagrafica di registro (legal_name, registro_id=LEI, forma
    ELF) sempre da GLEIF; paese/citta'/fondazione fill-only con disaccordo in
    evidence.gleif_disaccordi; regione mai; website sempre NULL. Via municipio
    e CAP seguono il blocco sede: si scrivono solo se almeno uno fra paese e
    citta' si scrive, cosi' la scheda non mescola mai due indirizzi."""
    addr, sede = _blocco_sede(gleif)
    creation = (gleif.get("creation_date") or "")[:10] or None
    country_gleif = addr.get("country") or gleif.get("jurisdiction")
    disaccordi: dict[str, dict] = {}
    campi: dict[str, str] = {}
    valori: dict[str, Any] = {}
    for campo, g_val, e_val, norm in (
            ("hq_country", golden.get("hq_country"), country_gleif, _norm_paese),
            ("hq_city", golden.get("hq_city"), addr.get("city"), _norm_citta),
            ("founded_date", golden.get("founded_date"), creation, _norm_giorno)):
        valori[campo], campi[campo] = _riempi_o_ometti(g_val, e_val, norm)
        if campi[campo] == "omesso_disaccordo":
            disaccordi[campo] = {"golden": g_val, "gleif": e_val}
    campi["hq_region"] = ("omesso_regione" if addr.get("region")
                          else "assente_in_gleif")
    indirizzo_scritto = valori["hq_country"] is not None or valori["hq_city"] is not None
    evidence: dict[str, Any] = {"merge": LEI_SOURCE, "sede": sede}
    if disaccordi:
        evidence["gleif_disaccordi"] = disaccordi
    scheda = {
        "legal_name": gleif.get("legal_name"),
        "registro_id": lei,
        "legal_form_code": gleif.get("elf_code"),
        "legal_form": elf_nome,
        "street": addr.get("street") if indirizzo_scritto else None,
        "postal_code": addr.get("postal_code") if indirizzo_scritto else None,
        "city": valori["hq_city"],
        "region": None,
        "country": valori["hq_country"],
        "founded": valori["founded_date"],
        "website": None,
        "categoria": gleif.get("entity_category"),
        "status": (gleif.get("entity_status") or "").lower() or None,
        "evidence": evidence,
    }
    return scheda, campi


def piano_match(match: Mapping[str, Any], stato: Mapping[str, Any]) -> dict:
    """Decisione pura per un match: cosa scrivere, o perche' saltare.
    `stato` porta lo stato LIVE del Golden (canonical_key, lei, hq_country,
    hq_city, founded_date) e dei suoi membri (vedi applica). Nessuna IO:
    il banco lo prova senza DB."""
    lei = match["lei"]
    if t4_n_lei_alto(match):
        return {"esito": "salta", "motivo": "t4_n_lei_alto"}
    golden_lei = stato.get("golden_lei")
    if golden_lei and golden_lei != lei:
        return {"esito": "salta", "motivo": "lei_diverso_sul_golden"}
    canonical = stato.get("canonical_key") or ""
    if canonical != f"lei:{lei}" and not canonical.startswith("domain:"):
        # aggiungere il LEI cambierebbe canonical_key -> golden_id nuovo
        return {"esito": "salta", "motivo": "canonical_non_domain"}
    if stato.get("altri_golden_con_lei"):
        return {"esito": "salta", "motivo": "lei_su_altro_golden"}
    if stato.get("altri_senza_golden"):
        # il LEI compare su righe che oggi non sono in nessun Golden: dopo la
        # nostra scrittura entrerebbero nel build e si unirebbero a questo
        return {"esito": "salta", "motivo": "lei_altrove_non_risolta"}
    if stato.get("lei_in_bilanci") and (golden_lei != lei or stato.get("bilanci_da_fuori")):
        # la riga ESEF entrerebbe (o gia' entra) nel build e i suoi claim
        # (headcount!) si attaccherebbero al Golden: fuori policy
        return {"esito": "salta", "motivo": "lei_in_bilanci"}
    motivo_guardia = guardie_qualita_nome(match, stato)
    if motivo_guardia:
        return {"esito": "salta", "motivo": motivo_guardia}
    conflitti = stato.get("domini_conflitto") or set()
    schede = stato.get("schede_esistenti") or set()
    tenant = None
    visti_sporchi = False

    def _ordine(t):
        # chi ha gia' il LEI vince (idempotenza), poi chi e' libero;
        # mai un tenant con un LEI diverso
        rank = 0 if t.get("lei") == lei else 1 if t.get("lei") is None else 2
        return (rank, t["id"])

    for t in sorted(stato.get("tenants") or [], key=_ordine):
        if t.get("lei") not in (None, lei):
            visti_sporchi = True
            continue
        domini = {d for d in (t.get("site_domain"), t.get("logo_domain")) if d}
        if t.get("lei") != lei and domini & conflitti:
            visti_sporchi = True
            continue
        tenant = t
        break
    if tenant is not None:
        scheda = None
        campi = None
        if tenant["id"] not in schede:
            scheda, campi = scheda_da_gleif(match["gleif"], lei, golden=stato,
                                            elf_nome=stato.get("elf_nome"))
        set_lei = ("ats", tenant["id"]) if tenant.get("lei") != lei else None
        if scheda is None and set_lei is None:
            return {"esito": "invariato", "via": "tenant", "tenant_id": tenant["id"]}
        return {"esito": "applica", "via": "tenant", "tenant_id": tenant["id"],
                "set_lei": set_lei, "scheda": scheda, "campi": campi}
    for d in sorted(stato.get("domini_membri") or [], key=lambda d: d["domain"]):
        if d.get("lei") not in (None, lei):
            continue
        if d.get("lei") != lei and d["domain"] in conflitti:
            visti_sporchi = True
            continue
        if d.get("lei") == lei:
            return {"esito": "invariato", "via": "dominio", "dominio": d["domain"]}
        # senza tenant ATS la riga aziende_registro non si puo' scrivere
        # (FK): il Golden riceve solo il LEI, niente claims GLEIF
        return {"esito": "applica", "via": "dominio", "dominio": d["domain"],
                "set_lei": ("dominio", d["domain"]), "scheda": None}
    return {"esito": "salta",
            "motivo": "conflitto_dominio_lei" if visti_sporchi else "nessun_membro_pulito"}


def verifica_backup(backup_file: str | None) -> Path:
    """Il merge si rifiuta di scrivere senza un backup dichiarato: il file
    deve esistere ed essere non vuoto."""
    if not backup_file:
        raise SystemExit("--conferma richiede --backup-file: nessun backup dichiarato")
    percorso = Path(backup_file)
    if not percorso.is_file() or percorso.stat().st_size == 0:
        raise SystemExit(f"backup assente o vuoto: {percorso}")
    return percorso


def _preload(cur, gids: list[uuid.UUID], leis: list[str]) -> dict:
    """Tutte le letture per i piani, una volta sola. Solo SELECT."""
    stato: dict[str, Any] = {}
    cur.execute("SELECT golden_id::text, canonical_key, lei, founded_date::text, "
                "hq_country, hq_city, registry_country, registry_id, primary_domain "
                "FROM companies_golden "
                "WHERE golden_id = ANY(%s::uuid[])", (gids,))
    stato["golden"] = {g: {"canonical_key": ck, "lei": l, "founded_date": f,
                           "hq_country": c, "hq_city": ct,
                           "registry_country": rc, "registry_id": ri,
                           "primary_domain": pd}
                       for g, ck, l, f, c, ct, rc, ri, pd in cur.fetchall()}
    cur.execute("""
        SELECT m.golden_id::text, a.id::text, a.lei, a.site_domain, a.logo_domain
          FROM company_entity_members m JOIN ats_companies a ON a.id = m.ats_company_id
         WHERE m.golden_id = ANY(%s::uuid[]) AND m.link_status = 'active'""", (gids,))
    tenants: dict[str, list] = {}
    for g, cid, lei, sd, ld in cur.fetchall():
        tenants.setdefault(g, []).append(
            {"id": cid, "lei": lei, "site_domain": sd, "logo_domain": ld})
    cur.execute("""
        SELECT m.golden_id::text, d.domain, d.lei
          FROM company_entity_members m JOIN company_domains d ON d.id = m.domain_id
         WHERE m.golden_id = ANY(%s::uuid[]) AND m.link_status = 'active'""", (gids,))
    domini: dict[str, list] = {}
    for g, dom, lei in cur.fetchall():
        domini.setdefault(g, []).append({"domain": dom, "lei": lei})
    ids_ats = sorted({t["id"] for v in tenants.values() for t in v})
    cur.execute("SELECT company_id::text FROM aziende_registro "
                "WHERE fonte = 'gleif' AND company_id = ANY(%s::uuid[])",
                (ids_ats or [uuid.UUID(int=0)],))
    schede = {r[0] for r in cur.fetchall()}
    # LEI gia' presenti: su chi, e di quale Golden e' membro
    cur.execute("SELECT id::text, lei FROM ats_companies WHERE lei = ANY(%s)", (leis,))
    lei_ats = cur.fetchall()
    cur.execute("SELECT id::text, lei FROM company_domains WHERE lei = ANY(%s)", (leis,))
    lei_dom = cur.fetchall()
    cur.execute("SELECT company_id::text, registro_id FROM aziende_registro "
                "WHERE fonte = 'gleif' AND registro_id = ANY(%s)", (leis,))
    lei_reg = cur.fetchall()
    cur.execute("SELECT DISTINCT lei FROM bilanci WHERE lei = ANY(%s)", (leis,))
    in_bilanci = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT lei, dominio FROM bilanci WHERE lei = ANY(%s)", (leis,))
    bilanci_righe = cur.fetchall()
    cur.execute("SELECT DISTINCT lei FROM ats_companies WHERE lei = ANY(%s)", (leis,))
    lei_su_ats = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT site_domain FROM ats_companies WHERE site_domain IS NOT NULL "
                "UNION SELECT logo_domain FROM ats_companies WHERE logo_domain IS NOT NULL")
    domini_ats = {r[0] for r in cur.fetchall()}
    ids_d = sorted({r[0] for r in lei_dom})
    ids_a = sorted({r[0] for r in lei_ats} | {r[0] for r in lei_reg})
    vuoto = [uuid.UUID(int=0)]
    cur.execute("SELECT ats_company_id::text, golden_id::text FROM company_entity_members "
                "WHERE ats_company_id = ANY(%s::uuid[])", (ids_a or vuoto,))
    golden_di_ats = dict(cur.fetchall())
    cur.execute("SELECT domain_id::text, golden_id::text FROM company_entity_members "
                "WHERE domain_id = ANY(%s::uuid[])", (ids_d or vuoto,))
    golden_di_dom = dict(cur.fetchall())
    altri: dict[str, set] = {}
    senza_golden: set[str] = set()
    for cid, lei in lei_ats:
        g = golden_di_ats.get(cid)
        if g:
            altri.setdefault(lei, set()).add(g)
        else:
            senza_golden.add(lei)
    for cid, lei in lei_reg:
        g = golden_di_ats.get(cid)
        if g:
            altri.setdefault(lei, set()).add(g)
        else:
            senza_golden.add(lei)
    for did, lei in lei_dom:
        g = golden_di_dom.get(did)
        if g:
            altri.setdefault(lei, set()).add(g)
        else:
            senza_golden.add(lei)
    # domini con piu' di un LEI fra le fonti lette dal build: scrivere un
    # LEI nuovo li farebbe diventare 'holding' e cambierebbe canonical_key
    domini_candidati = sorted(
        {d for v in tenants.values() for t in v
         for d in (t["site_domain"], t["logo_domain"]) if d}
        | {d["domain"] for v in domini.values() for d in v})
    conflitti: dict[str, set] = {}
    if domini_candidati:
        cur.execute("""
            SELECT raw_domain, raw_lei FROM (
              SELECT site_domain AS raw_domain, lei AS raw_lei FROM ats_companies
               WHERE site_domain = ANY(%s) AND lei IS NOT NULL
              UNION ALL SELECT logo_domain, lei FROM ats_companies
               WHERE logo_domain = ANY(%s) AND lei IS NOT NULL
              UNION ALL SELECT domain, lei FROM company_domains
               WHERE domain = ANY(%s) AND lei IS NOT NULL
              UNION ALL SELECT website, registro_id FROM aziende_registro
               WHERE website = ANY(%s) AND registro_id IS NOT NULL
              UNION ALL SELECT dominio, lei FROM bilanci
               WHERE dominio = ANY(%s) AND lei IS NOT NULL
            ) s""", (domini_candidati,) * 5)
        for dom, raw in cur.fetchall():
            ln = normalize_lei(raw)
            if ln:
                conflitti.setdefault(dom, set()).add(ln)
    cur.execute("SELECT codice, nome FROM elf_codes")
    elf = dict(cur.fetchall())
    return {"golden": stato["golden"], "tenants": tenants, "domini": domini,
            "schede": schede, "altri": altri, "senza_golden": senza_golden,
            "in_bilanci": in_bilanci, "bilanci_righe": bilanci_righe,
            "lei_su_ats": lei_su_ats, "domini_ats": domini_ats,
            "conflitti": conflitti, "elf": elf}


_SQL_INSERT_SCHEDA = """
INSERT INTO aziende_registro (company_id, fonte, legal_name, registro_id,
    legal_form_code, legal_form, street, postal_code, city, region, country,
    founded, website, categoria, status, evidence)
VALUES (%(company_id)s, 'gleif', %(legal_name)s, %(registro_id)s,
    %(legal_form_code)s, %(legal_form)s, %(street)s, %(postal_code)s,
    %(city)s, %(region)s, %(country)s, %(founded)s, NULL, %(categoria)s,
    %(status)s, %(evidence)s::jsonb)
ON CONFLICT (company_id, fonte) DO NOTHING
"""


def _colonna_evidence(cur) -> bool:
    """La colonna evidence arriva con la migrazione 0124: senza di essa il
    merge non puo' scrivere (e non esistono schede del merge da annullare)."""
    cur.execute("SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'aziende_registro' "
                "AND column_name = 'evidence'")
    return cur.fetchone()[0] == 1


def _verifica_schema_merge(cur) -> None:
    if not _colonna_evidence(cur):
        raise SystemExit(
            "manca aziende_registro.evidence: applicare prima la migrazione "
            "0124 (`python -m nivult.migrate up --scope ats`)")


def _scrivi_lotto(cur, lotti: list[dict]) -> dict:
    """Un lotto nella transazione corrente. L'UPDATE e' atomico sulla riga
    (WHERE lei IS NULL): se un altro processo ha scritto nel frattempo la
    scheda NON si inserisce e il match si conta come perso."""
    scritti = {"schede": 0, "lei_ats": 0, "lei_dominio": 0, "persi_concorrenza": 0}
    for p in lotti:
        if p.get("set_lei"):
            tipo, chiave = p["set_lei"]
            if tipo == "ats":
                n = cur.execute(
                    "UPDATE ats_companies SET lei = %s, lei_source = %s "
                    "WHERE id = %s::uuid AND lei IS NULL",
                    (p["lei"], LEI_SOURCE, chiave)).rowcount
                if n:
                    scritti["lei_ats"] += 1
                else:
                    attuale = cur.execute("SELECT lei FROM ats_companies WHERE id = %s::uuid",
                                          (chiave,)).fetchone()
                    if not attuale or attuale[0] != p["lei"]:
                        scritti["persi_concorrenza"] += 1
                        continue
            else:
                scritti["lei_dominio"] += cur.execute(
                    "UPDATE company_domains SET lei = %s, lei_source = %s "
                    "WHERE domain = %s AND lei IS NULL",
                    (p["lei"], LEI_SOURCE, chiave)).rowcount
        if p.get("scheda"):
            params = {**p["scheda"],
                      "evidence": json.dumps(p["scheda"]["evidence"], ensure_ascii=False)}
            scritti["schede"] += cur.execute(
                _SQL_INSERT_SCHEDA, {"company_id": p["tenant_id"], **params}).rowcount
    return scritti


def _stato_match(m: Mapping[str, Any], pre: Mapping[str, Any]) -> dict:
    """Lo stato LIVE che `piano_match` vuole per un match: golden, tenant,
    domini, conflitti, LEI altrove. Puro: legge solo `pre` (gia' caricato
    da `_preload`, solo SELECT)."""
    gid = m["golden_id"]
    g = pre["golden"].get(gid) or {}
    snap = (m.get("golden") or {})
    return {
        "golden_lei": g.get("lei"), "canonical_key": g.get("canonical_key"),
        "founded_date": g.get("founded_date"),
        "hq_country": g.get("hq_country"), "hq_city": g.get("hq_city"),
        # guardie di qualita': il live vince, l'export (snapshot) e' il
        # ripiego — un numero di registro o un dominio visti a export
        # valgono comunque come «qualsiasi fonte»
        "registry_country": g.get("registry_country") or snap.get("registry_country"),
        "registry_id": g.get("registry_id") or snap.get("registry_id"),
        "primary_domain": g.get("primary_domain") or snap.get("primary_domain"),
        "tenants": pre["tenants"].get(gid, []),
        "domini_membri": pre["domini"].get(gid, []),
        "domini_conflitto": {d for d in
                             {x for t in pre["tenants"].get(gid, [])
                              for x in (t["site_domain"], t["logo_domain"]) if x}
                             | {x["domain"] for x in pre["domini"].get(gid, [])}
                             if pre["conflitti"].get(d)
                             and any(l != m["lei"] for l in pre["conflitti"][d])},
        "altri_golden_con_lei": (pre["altri"].get(m["lei"]) or set()) - {gid},
        "altri_senza_golden": m["lei"] in pre["senza_golden"],
        "lei_in_bilanci": m["lei"] in pre["in_bilanci"],
        "bilanci_da_fuori": (
            m["lei"] in pre["in_bilanci"]
            and m["lei"] not in pre["lei_su_ats"]
            and any(not dom or dom not in pre["domini_ats"]
                    for l, dom in pre["bilanci_righe"] if l == m["lei"])
        ),
        "schede_esistenti": pre["schede"],
        "elf_nome": pre["elf"].get(m["gleif"].get("elf_code") or ""),
    }


def applica(workdir: Path, dsn: str, *, conferma: bool = False,
            backup_file: str | None = None, export_path: Path | None = None,
            batch_size: int = 500,
            prova_max_eta: dt.timedelta = dt.timedelta(hours=24)) -> dict:
    """DRY-RUN di default: calcola i piani e basta. Con `--conferma` scrive
    (e solo dopo verifica_backup + migrazione 0124). Richiede una prova a
    secco con la risoluzione (`--prova-risoluzione`, disegno nuovo) completa,
    recente, sullo stesso export e con gli invarianti a zero: senza di essa
    si rifiuta di partire. Connessione dedicata, lotti brevi."""
    if conferma:
        verifica_backup(backup_file)
    percorso = export_path or workdir / EXPORT_NOME
    if not percorso.is_file():
        raise SystemExit(f"export non trovato: {percorso} — prima --esporta-accettati")
    verifica_report_prova(workdir, percorso, max_eta=prova_max_eta)
    match = carica_export(percorso)
    gids = [uuid.UUID(m["golden_id"]) for m in match]
    leis = [m["lei"] for m in match]
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con:
        with con.cursor() as cur:
            if conferma:
                _verifica_schema_merge(cur)
            pre = _preload(cur, gids, leis)
        piani = []
        conteggi: dict[str, int] = {}
        campi_tot: dict[str, dict[str, int]] = {}
        for m in match:
            p = piano_match(m, _stato_match(m, pre))
            p["lei"] = m["lei"]
            p["golden_id"] = m["golden_id"]
            p["tier"] = m["tier"]
            chiave = p["esito"] if p["esito"] != "salta" else f"salta:{p['motivo']}"
            conteggi[chiave] = conteggi.get(chiave, 0) + 1
            for campo, disposizione in (p.get("campi") or {}).items():
                campi_tot.setdefault(campo, {}).setdefault(disposizione, 0)
                campi_tot[campo][disposizione] += 1
            piani.append(p)
        da_scrivere = [p for p in piani if p["esito"] == "applica"]
        scritti = {"schede": 0, "lei_ats": 0, "lei_dominio": 0, "persi_concorrenza": 0}
        if conferma:
            for i in range(0, len(da_scrivere), batch_size):
                lotto = da_scrivere[i:i + batch_size]
                with con.transaction():
                    esito = _scrivi_lotto(con.cursor(), lotto)
                for k, v in esito.items():
                    scritti[k] += v
                log.info("lotto %d-%d: %s", i, i + len(lotto), esito)
    nome_piani = "applica-piani.jsonl" if conferma else "applica-piani-dryrun.jsonl"
    with (workdir / nome_piani).open("w", encoding="utf-8") as f:
        for p in piani:
            f.write(json.dumps(p, ensure_ascii=False, default=str) + "\n")
    report = {
        "conferma": conferma, "backup_file": backup_file if conferma else None,
        "export": str(percorso), "match": len(match),
        "esiti": conteggi,
        "campi": campi_tot,
        "disaccordi": {campo: disp.get("omesso_disaccordo", 0)
                       for campo, disp in campi_tot.items()},
        "da_scrivere": {"match": len(da_scrivere),
                        "schede": sum(1 for p in da_scrivere if p.get("scheda")),
                        "lei_ats": sum(1 for p in da_scrivere if p.get("set_lei")
                                       and p["set_lei"][0] == "ats"),
                        "lei_dominio": sum(1 for p in da_scrivere if p.get("set_lei")
                                           and p["set_lei"][0] == "dominio")},
        "scritti": scritti if conferma else None,
        "piani": nome_piani,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    nome = "applica-report.json" if conferma else "applica-dryrun.json"
    (workdir / nome).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    log.info("applica (conferma=%s): %s", conferma, conteggi)
    return report


# ── prova a secco con la risoluzione vera ───────────────────────────
# `prova_risoluzione` simula la risoluzione del build notturno
# (`company_resolution.resolve_subjects`, la STESSA funzione chiamata dal
# build, mai reimplementata) su un sottoinsieme del grafo live letto in
# sola lettura, con la sovrapposizione GLEIF applicata in memoria. La
# costruzione dei soggetti rispecchia riga per riga
# `company_outcore._resolution` (scope ats-linked), incluse le regole:
# - scheda `gleif:bulk` -> chiave forte `lei:` sola, mai `registry:<cc>:<id>`
#   (`scheda_gleif_bulk`, disegno "nuovo"); col disegno "vecchio" la scheda
#   genera anche la chiave registry: e' la controprova e deve riprodurre la
#   quarantena dell'8/12;
# - domini con piu' LEI (domain_leis) -> holding/non mergeabile
#   (`replace_subject_registries`);
# - filtro "linked" dello scope ats-linked (target_domains/target_leis).
# La fedelta' non e' ribadita da test di equivalenza codice-per-codice ma
# dalla controprova obbligatoria sui tenant noti dell'8/12.

_QUERIES_PROVA = {
    "ats": """
        SELECT id::text, platform_id, slug, site_domain, logo_domain, lei,
               pdl_linkedin_url AS linkedin_url, source_type
          FROM ats_companies
    """,
    "domini": "SELECT id::text, domain, lei FROM company_domains",
    "registro": """
        SELECT company_id::text, fonte, country, registro_id, website,
               evidence::text
          FROM aziende_registro
    """,
    "bilanci": "SELECT lei, dominio, periodo_fine, fonte FROM bilanci",
}

_TABELLE_PROVA = ("ats", "domini", "registro", "bilanci")

# violazioni che fanno escludere un match dal set da applicare
MOTIVI_ESCLUSIONE = (
    "quarantina_nuova", "unresolved_nuovo", "golden_cambiato",
    "fusione_componenti", "componente_spezzato", "seed_senza_golden_dopo",
)


def _sha256_file(percorso: Path) -> str:
    digest = hashlib.sha256()
    with percorso.open("rb") as f:
        for blocco in iter(lambda: f.read(1 << 20), b""):
            digest.update(blocco)
    return digest.hexdigest()


def verifica_report_prova(workdir: Path, export_path: Path,
                          *, max_eta: dt.timedelta = dt.timedelta(hours=24),
                          ora: dt.datetime | None = None) -> dict:
    """Guardia di `--applica`: nessuna scrittura (nemmeno il dry-run) senza
    una prova a secco completa (non su campione), fatta col disegno nuovo,
    recente, sullo STESSO export (sha256) e con gli invarianti a zero sul
    set finale. `--annulla` non passa da qui."""
    percorso = workdir / REPORT_PROVA_NOME
    if not percorso.is_file():
        raise SystemExit(
            f"manca {REPORT_PROVA_NOME} in {workdir}: prima "
            "`gleif_bulk --prova-risoluzione --completo`, poi --applica")
    try:
        report = json.loads(percorso.read_text())
    except (OSError, ValueError) as exc:
        raise SystemExit(f"report prova-risoluzione illeggibile: {exc}")
    if report.get("disegno") != "nuovo":
        raise SystemExit("report prova-risoluzione fatto col disegno vecchio "
                         "(controprova): --applica richiede disegno nuovo")
    if not report.get("completo"):
        raise SystemExit("report prova-risoluzione su campione "
                         "(--campione/--tenant-ids): --applica richiede --completo")
    if not report.get("invarianti_zero"):
        raise SystemExit(
            "report prova-risoluzione con invarianti NON a zero: "
            f"{json.dumps(report.get('violazioni'), ensure_ascii=False)} — "
                            "non si applica nulla")
    sha = _sha256_file(export_path)
    if report.get("export_sha256") != sha:
        raise SystemExit("report prova-risoluzione riferito a un export diverso "
                         f"(sha256 {report.get('export_sha256')} != {sha}): "
                         "rifare --esporta-accettati e --prova-risoluzione")
    generato = dt.datetime.fromisoformat(report["generato_at"])
    if generato.tzinfo is None:
        generato = generato.replace(tzinfo=dt.UTC)
    eta = (ora or dt.datetime.now(dt.UTC)) - generato
    if eta < dt.timedelta(0) or eta > max_eta:
        raise SystemExit(f"report prova-risoluzione troppo vecchio o nel futuro "
                         f"(eta {eta}): rieseguire --prova-risoluzione")
    return report


def _carica_tenant_ids(percorso: Path | None) -> set[str]:
    if percorso is None:
        return set()
    dati = json.loads(percorso.read_text())
    out = set()
    for voce in dati:
        if isinstance(voce, str):
            out.add(voce)
        elif isinstance(voce, Mapping) and voce.get("tenant_id"):
            out.add(str(voce["tenant_id"]))
    return out


def _coalesce(a: Any, b: Any) -> Any:
    return a if a is not None else b


def _lookup_dominio(lookup: dict, raw: Any) -> str | None:
    if raw is None:
        return None
    chiave = lookup.get(raw)
    if chiave is None and raw not in lookup:
        chiave, _ev = domain_key(raw)
        lookup[raw] = chiave
    return chiave


def _registri_scheda(fonte: Any, country: Any, registro_id: Any, evidence: Any,
                     *, escludi_bulk: bool) -> tuple[tuple[str, str], ...]:
    """Le tuple (country, registro_id) con cui una scheda aziende_registro
    alimenta i registry-id di un soggetto. Con `escludi_bulk` la scheda
    gleif:bulk contribuisce ZERO (registro_id = LEI: chiave forte 'lei:'
    sola). Specchio delle regole in company_outcore._resolution."""
    if not country or not registro_id:
        return ()
    if escludi_bulk and scheda_gleif_bulk(fonte, evidence):
        return ()
    return ((str(country), str(registro_id)),)


def _carica_grafo(cur) -> dict[str, list[tuple]]:
    righe: dict[str, list[tuple]] = {}
    for tabella in _TABELLE_PROVA:
        cursore = cur.execute(_QUERIES_PROVA[tabella])
        nomi = [d.name for d in cursore.description]
        righe[tabella] = [tuple(r) for r in cursore.fetchall()]
        log.info("prova-risoluzione: %s righe %s", tabella, len(righe[tabella]))
        del nomi
    return righe


def _overlay_righe(righe: Mapping[str, list], overlay: Mapping[str, Any],
                   ) -> dict[str, list]:
    """Copia del grafo con la sovrapposizione GLEIF applicata in memoria:
    LEI su ats_companies/company_domains (solo dove NULL, come l'UPDATE di
    `--applica`) e schede sintetiche aziende_registro marcate gleif:bulk."""
    ats_lei = overlay.get("ats_lei") or {}
    dominio_lei = overlay.get("dominio_lei") or {}
    ats = [r if r[0] not in ats_lei else (r[0], r[1], r[2], r[3], r[4],
                                          ats_lei[r[0]], r[6], r[7])
           for r in righe["ats"]]
    domini = [r if r[1] not in dominio_lei else (r[0], r[1], dominio_lei[r[1]])
              for r in righe["domini"]]
    registro = list(righe["registro"])
    schede_idx = set()
    for scheda in overlay.get("schede") or []:
        schede_idx.add(len(registro))
        evidenza = json.dumps({"merge": LEI_SOURCE}, ensure_ascii=False)
        registro.append((scheda["tenant_id"], "gleif", scheda.get("country"),
                         scheda["lei"], None, evidenza))
    return {"ats": ats, "domini": domini, "registro": registro,
            "bilanci": list(righe["bilanci"])}, schede_idx


def _domini_lei(righe: Mapping[str, list], lookup: dict) -> dict[str, set]:
    """domain_leis: dominio -> insieme di LEI visti su QUALUNQUE fonte
    (specchio della CTE di company_outcore._resolution: ats, company_domains,
    aziende_registro.registro_id, bilanci)."""
    dom_leis: dict[str, set] = defaultdict(set)
    for r in righe["ats"]:
        chiave = _lookup_dominio(lookup, _coalesce(r[3], r[4]))
        lei = normalize_lei(r[5])
        if chiave and lei:
            dom_leis[chiave].add(lei)
    for r in righe["domini"]:
        chiave = _lookup_dominio(lookup, r[1])
        lei = normalize_lei(r[2])
        if chiave and lei:
            dom_leis[chiave].add(lei)
    for r in righe["registro"]:
        chiave = _lookup_dominio(lookup, r[4])
        lei = normalize_lei(r[3])
        if chiave and lei:
            dom_leis[chiave].add(lei)
    for r in righe["bilanci"]:
        chiave = _lookup_dominio(lookup, r[1])
        lei = normalize_lei(r[0])
        if chiave and lei:
            dom_leis[chiave].add(lei)
    return dom_leis


def _leis_di(dom_leis: Mapping[str, set], chiave: str | None) -> tuple[str, ...]:
    if chiave is None:
        return ()
    valori = dom_leis.get(chiave)
    return tuple(sorted(valori)) if valori and len(valori) > 1 else ()


def _chiavi_unione(righe: Mapping[str, list], lookup: dict, dom_leis,
                   target_d: set, target_l: set, ats_ids: set,
                   reg_chiavi_per_azienda) -> dict[tuple[str, int], list[str]]:
    """Chiavi d'unione per ogni riga-soggetto: dominio (solo se mergeabile,
    cioe' senza domain_lei conflittuali), lei:, wikidata:, linkedin:,
    registry:<cc>:<id>. Calcolate col disegno VECCHIO (scheda bulk anche
    come registry-id): superinsieme di quelle del disegno nuovo, quindi la
    chiusura BFS copre entrambi i disegni."""
    chiavi: dict[tuple[str, int], list[str]] = {}
    for i, r in enumerate(righe["ats"]):
        out = []
        chiave = _lookup_dominio(lookup, _coalesce(r[3], r[4]))
        if chiave and (r[7] or "direct") == "direct" and not _leis_di(dom_leis, chiave):
            out.append(chiave)
        lei = normalize_lei(r[5])
        if lei:
            out.append(f"lei:{lei}")
        li = normalize_linkedin_slug(r[6])
        if li:
            out.append(f"linkedin:{li}")
        out.extend(reg_chiavi_per_azienda.get(r[0], ()))
        chiavi[("ats", i)] = out
    for i, r in enumerate(righe["domini"]):
        chiave = _lookup_dominio(lookup, r[1])
        if not (chiave in target_d or normalize_lei(r[2]) in target_l):
            continue  # fuori scope ats-linked: non e' un soggetto del build
        out = []
        if chiave and not _leis_di(dom_leis, chiave):
            out.append(chiave)
        lei = normalize_lei(r[2])
        if lei:
            out.append(f"lei:{lei}")
        if out:
            chiavi[("domini", i)] = out
    for i, r in enumerate(righe["registro"]):
        if r[0] not in ats_ids:
            continue  # filtro ats-linked: company_id deve esistere in ats
        out = []
        chiave = _lookup_dominio(lookup, r[4])
        if chiave and not _leis_di(dom_leis, chiave):
            out.append(chiave)
        if r[1] == "gleif":
            lei = normalize_lei(r[3])
            if lei:
                out.append(f"lei:{lei}")
        for country, reg_id in _registri_scheda(r[1], r[2], r[3], r[5],
                                                escludi_bulk=False):
            chiave_reg = normalize_registry_key(country, reg_id)
            if chiave_reg:
                out.append(chiave_reg)
        chiavi[("registro", i)] = out
    for i, r in enumerate(righe["bilanci"]):
        chiave = _lookup_dominio(lookup, r[1])
        lei = normalize_lei(r[0])
        if not (chiave in target_d or lei in target_l):
            continue  # filtro linked dello scope ats-linked
        out = []
        if chiave and not _leis_di(dom_leis, chiave):
            out.append(chiave)
        if lei:
            out.append(f"lei:{lei}")
        if out:
            chiavi[("bilanci", i)] = out
    return chiavi


def _bfs_chiusura(chiavi: Mapping[tuple[str, int], list],
                  seed_refs: list[tuple[str, int]]) -> set[tuple[str, int]]:
    """Chiusura dei componenti che toccano i seed: BFS sulle chiavi
    d'unione. I componenti fuori dalla chiusura non condividono chiavi con
    i seed, quindi la sovrapposizione non puo' cambiarli."""
    indice: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for ref, ks in chiavi.items():
        for k in ks:
            indice[k].append(ref)
    visti: set[tuple[str, int]] = set()
    coda = deque(seed_refs)
    while coda:
        ref = coda.popleft()
        if ref in visti:
            continue
        visti.add(ref)
        for k in chiavi.get(ref, ()):
            for altro in indice.get(k, ()):
                if altro not in visti:
                    coda.append(altro)
    return visti


def _soggetti(righe: Mapping[str, list], chiusura: set[tuple[str, int]],
              *, lookup: dict, dom_leis, reg_tuples_per_azienda,
              escludi_bulk: bool, salta_registro: set[int]) -> list[Subject]:
    """Costruzione dei soggetti sulla chiusura, specchio di
    company_outcore._resolution (scope ats-linked)."""
    soggetti = []
    for tabella, i in sorted(chiusura):
        r = righe[tabella][i]
        if tabella == "ats":
            chiave = _lookup_dominio(lookup, _coalesce(r[3], r[4]))
            riga = {"platform_id": r[1], "slug": r[2], "company_id": r[0],
                    "source_type": r[7],
                    "site_domain": chiave.removeprefix("domain:") if chiave else r[3],
                    "logo_domain": r[4], "lei": r[5], "linkedin_url": r[6]}
            s = subjects_from_ats_rows([riga])[0]
            regs: list[tuple[str, str]] = []
            for fonte, country, reg_id, ev in reg_tuples_per_azienda.get(r[0], ()):
                regs.extend(_registri_scheda(fonte, country, reg_id, ev,
                                             escludi_bulk=escludi_bulk))
            soggetti.append(replace_subject_registries(
                s, tuple(regs), _leis_di(dom_leis, chiave)))
        elif tabella == "domini":
            soggetti.append(replace_subject_registries(Subject(
                subject_key=f"company-domain:{r[0]}", domain=r[1], lei=r[2],
                member_key=f"domain_record:{r[0]}", domain_id=r[0],
                evidence={}), (), _leis_di(dom_leis, _lookup_dominio(lookup, r[1]))))
        elif tabella == "registro":
            if i in salta_registro:
                continue
            chiave = f"{r[1]}:{r[2]}:{r[3]}"
            regs = _registri_scheda(r[1], r[2], r[3], r[5], escludi_bulk=escludi_bulk)
            soggetti.append(replace_subject_registries(Subject(
                subject_key=f"registry:{chiave}", domain=r[4],
                lei=r[3] if r[1] == "gleif" else None,
                member_key=f"registry:{chiave}",
                evidence={}), regs, _leis_di(dom_leis, _lookup_dominio(lookup, r[4]))))
        else:  # bilanci
            chiave = f"{r[0]}:{r[2]}:{r[3]}"
            soggetti.append(replace_subject_registries(Subject(
                subject_key=f"esef:{chiave}", domain=r[1], lei=r[0],
                member_key=f"esef:{chiave}", evidence={}),
                (), _leis_di(dom_leis, _lookup_dominio(lookup, r[1]))))
    return soggetti


def _risolvi(righe, chiusura, *, lookup, dom_leis, reg_tuples_per_azienda,
             escludi_bulk: bool, salta_registro: set[int]):
    soggetti = _soggetti(righe, chiusura, lookup=lookup, dom_leis=dom_leis,
                         reg_tuples_per_azienda=reg_tuples_per_azienda,
                         escludi_bulk=escludi_bulk,
                         salta_registro=salta_registro)
    return resolve_subjects(soggetti)


def _golden_per_tenant(result) -> dict[str, str]:
    return {m.ats_company_id: m.golden_id
            for m in result.members if m.ats_company_id}


def _info_golden(result) -> dict[str, dict]:
    return {e.golden_id: {"status": e.status, "entity_kind": e.entity_kind,
                          "canonical_key": e.canonical_key,
                          "membri": len(e.subject_keys)}
            for e in result.entities}


def _componenti_tenant(result) -> dict[str, set]:
    out: dict[str, set] = defaultdict(set)
    for m in result.members:
        if m.ats_company_id:
            out[m.golden_id].add(m.ats_company_id)
    return out


def _prima_live(cur, tenant_ids: list[str]):
    """Stato attuale (PRIMA) dei tenant e dei loro golden: solo SELECT.
    Ritorna (tenant->golden, golden->info, golden->insieme tenant)."""
    vuoto = ["00000000-0000-0000-0000-000000000000"]
    cur.execute("""
        SELECT m.ats_company_id::text, m.golden_id::text, m.link_status
          FROM company_entity_members m
         WHERE m.ats_company_id = ANY(%s::uuid[])
           AND m.ats_company_id IS NOT NULL""", (tenant_ids or vuoto,))
    tenant_golden = {}
    comp_per_golden: dict[str, set] = defaultdict(set)
    for tid, gid, _ls in cur.fetchall():
        tenant_golden.setdefault(tid, gid)
        comp_per_golden[gid].add(tid)
    goldens = {}
    if comp_per_golden:
        cur.execute("""
            SELECT golden_id::text, status, entity_kind, canonical_key
              FROM companies_golden
             WHERE golden_id = ANY(%s::uuid[])""", (list(comp_per_golden),))
        for gid, status, kind, canonical in cur.fetchall():
            goldens[gid] = {"golden_id": gid, "status": status,
                            "entity_kind": kind, "canonical_key": canonical}
        cur.execute("""
            SELECT golden_id::text, count(*) FROM company_entity_members
             WHERE golden_id = ANY(%s::uuid[])
             GROUP BY 1""", (list(comp_per_golden),))
        membri = dict(cur.fetchall())
        for gid, info in goldens.items():
            info["membri"] = membri.get(gid, 0)
    return tenant_golden, goldens, comp_per_golden


def _viola(tenant_id: str, prima_t: Mapping | None, dopo_t: Mapping | None,
           comp: set, prima_golden_per_tenant: Mapping,
           dopo_golden_per_tenant: Mapping, comp_prima_per_golden: Mapping) -> list[str]:
    """Invarianti PRIMA(sim, senza overlay)/DOPO per un seed tenant:
    niente quarantene/unresolved nuovi, niente golden_id cambiati, niente
    fusioni fra componenti, niente componenti spezzati, niente tenant che
    perdono il Golden. Il confronto e' causale: il PRIMA e' la risoluzione
    degli stessi dati senza sovrapposizione, cosi' il drift dei dati fra il
    build di ieri e oggi non viene addebitato al merge."""
    viol = []
    if prima_t is None:
        viol.append("seed_senza_golden_prima")
        return viol
    if dopo_t is None:
        return ["seed_senza_golden_dopo"]
    if dopo_t["status"] == "quarantined" and prima_t["status"] != "quarantined":
        viol.append("quarantina_nuova")
    if dopo_t["entity_kind"] == "unresolved" and prima_t["entity_kind"] != "unresolved":
        viol.append("unresolved_nuovo")
    if dopo_t["golden_id"] != prima_t["golden_id"]:
        viol.append("golden_cambiato")
    for u in comp:
        if u == tenant_id:
            continue
        pg = prima_golden_per_tenant.get(u)
        if pg is not None and pg != prima_t["golden_id"]:
            viol.append("fusione_componenti")
            break
    prima_comp = comp_prima_per_golden.get(prima_t["golden_id"], set())
    dopo_gs = {dopo_golden_per_tenant.get(u) for u in prima_comp}
    dopo_gs.discard(None)
    if len(dopo_gs) > 1:
        viol.append("componente_spezzato")
    return viol


def _reg_indici(righe: Mapping[str, list]) -> tuple[dict, dict]:
    """Per ogni azienda (company_id): le tuple (fonte,country,registro_id,
    evidence) delle schede e le chiavi registry:<cc>:<id> (disegno vecchio,
    per la BFS). Specchio dell'aggregazione di company_outcore._resolution."""
    tuples: dict[str, list] = defaultdict(list)
    chiavi: dict[str, list] = defaultdict(list)
    for r in righe["registro"]:
        if not (r[0] and r[2] and r[3]):
            continue
        tuples[r[0]].append((r[1], r[2], r[3], r[5]))
        chiave = normalize_registry_key(r[2], r[3])
        if chiave:
            chiavi[r[0]].append(chiave)
    return tuples, chiavi


def _overlay_da_piani(piani: list[dict]) -> dict:
    """La sovrapposizione in memoria = esattamente cio' che `--applica`
    scriverebbe (piani con esito 'applica'): LEI solo dove NULL, scheda
    marcata gleif:bulk."""
    overlay: dict[str, Any] = {"ats_lei": {}, "dominio_lei": {}, "schede": []}
    for p in piani:
        if p.get("esito") != "applica":
            continue
        if p.get("set_lei"):
            tipo, chiave = p["set_lei"]
            if tipo == "ats":
                overlay["ats_lei"][chiave] = p["lei"]
            else:
                overlay["dominio_lei"][chiave] = p["lei"]
        if p.get("scheda"):
            overlay["schede"].append({"tenant_id": p["tenant_id"], "lei": p["lei"],
                                      "country": p["scheda"].get("country")})
    return overlay


def _seleziona_scope(cur, match: list[dict], *, tenant_ids: set[str],
                     campione: int, seme: int, completo: bool) -> tuple[list[dict], set[str]]:
    """Match da sovrapporre e seed tenant. Con `completo` tutto l'export;
    altrimenti i match i cui golden contengono uno dei `tenant_ids` piu'
    `campione` match a caso (seme fisso). I seed sono i tenant live dei
    golden in scopo (piu' i tenant_ids diretti)."""
    if completo:
        scopo = list(match)
    else:
        scopo = []
        if tenant_ids:
            cur.execute("""
                SELECT DISTINCT m.golden_id::text
                  FROM company_entity_members m
                 WHERE m.ats_company_id = ANY(%s::uuid[])
                   AND m.ats_company_id IS NOT NULL""", (list(tenant_ids),))
            goldens_seed = {r[0] for r in cur.fetchall()}
            scopo.extend(m for m in match if m["golden_id"] in goldens_seed)
        if campione:
            rng = random.Random(seme)
            idx = rng.sample(range(len(match)), min(campione, len(match)))
            scopo.extend(match[i] for i in idx)
    visti = set()
    scopo_unico = []
    for m in scopo:
        chiave = (m["golden_id"], m["lei"])
        if chiave not in visti:
            visti.add(chiave)
            scopo_unico.append(m)
    seed_tenants = set(tenant_ids)
    gids = [uuid.UUID(m["golden_id"]) for m in scopo_unico]
    if gids:
        cur.execute("""
            SELECT m.ats_company_id::text
              FROM company_entity_members m
             WHERE m.golden_id = ANY(%s::uuid[])
               AND m.ats_company_id IS NOT NULL""", (gids,))
        seed_tenants |= {r[0] for r in cur.fetchall()}
    return scopo_unico, seed_tenants


def _prepara(righe, lookup):
    """lookup domini, domain_leis, target_domains/target_leis (scope
    ats-linked, specchio di company_outcore._create_lookups)."""
    for r in righe["ats"]:
        _lookup_dominio(lookup, _coalesce(r[3], r[4]))
    for r in righe["domini"]:
        _lookup_dominio(lookup, r[1])
    for r in righe["registro"]:
        _lookup_dominio(lookup, r[4])
    for r in righe["bilanci"]:
        _lookup_dominio(lookup, r[1])
    dom_leis = _domini_lei(righe, lookup)
    target_d = set()
    target_l = set()
    for r in righe["ats"]:
        chiave = _lookup_dominio(lookup, _coalesce(r[3], r[4]))
        if chiave:
            target_d.add(chiave)
        lei = normalize_lei(r[5])
        if lei:
            target_l.add(lei)
    return dom_leis, target_d, target_l


def _confronta_seed(seed_tenants: set[str], righe, chiusura, *,
                    escludi_bulk, salta_registro, lookup, dom_leis,
                    reg_tuples, prima_sim_gp, prima_sim_info,
                    prima_tg_live, prima_goldens_live) -> dict:
    """Un giro di risoluzione (disegno dato) + confronto PRIMA(sim)/DOPO
    per ogni seed. `prima_*_live` resta nel report come riferimento
    operativo; le violazioni sono causali (sim senza overlay)."""
    result = _risolvi(righe, chiusura, lookup=lookup, dom_leis=dom_leis,
                      reg_tuples_per_azienda=reg_tuples, escludi_bulk=escludi_bulk,
                      salta_registro=salta_registro)
    gp_t = _golden_per_tenant(result)
    info = _info_golden(result)
    comp_t = _componenti_tenant(result)
    comp_prima_sim: dict[str, set] = defaultdict(set)
    for u, g in prima_sim_gp.items():
        comp_prima_sim[g].add(u)
    dettagli = {}
    viol_global = []
    for tid in sorted(seed_tenants):
        pgid_live = prima_tg_live.get(tid)
        prima_live = prima_goldens_live.get(pgid_live) if pgid_live else None
        pgid_sim = prima_sim_gp.get(tid)
        prima_sim = (dict(prima_sim_info.get(pgid_sim), golden_id=pgid_sim)
                     if pgid_sim else None)
        dgid = gp_t.get(tid)
        dopo_t = dict(info.get(dgid), golden_id=dgid) if dgid else None
        comp = comp_t.get(dgid, set())
        viol = _viola(tid, prima_sim, dopo_t, comp, prima_sim_gp, gp_t,
                      comp_prima_sim)
        dettagli[tid] = {
            "prima": prima_live, "prima_sim": prima_sim, "dopo": dopo_t,
            "violazioni": viol, "comp_dopo": len(comp),
        }
        viol_global.extend(viol)
    return {"risultato": result, "golden_per_tenant": gp_t, "info": info,
            "comp_tenant": comp_t, "dettagli": dettagli,
            "violazioni": viol_global, "n_chiusura": len(chiusura)}


def _attribuisci_esclusi(*, dettagli, giro, piani, righe, lookup,
                         prima_tg, prima_comp, gia_esclusi) -> dict:
    """Quali match hanno CAUSATO le violazioni di un seed. Canali:
    B. il match e' sul golden PRIMA (live) del seed;
    A. il tenant target (o la scheda) e' nel componente DOPO del seed;
    C. il LEI del match compare su righe (anche preesistenti: bilanci,
       company_domains, schede) il cui dominio e' uno dei domini del seed
       (canale domain_leis/holding e merge via lei+dominio);
    D. i domini toccati dal match (tenant target, dominio-lei, scheda)
       sono domini del seed;
    E. le chiavi registry del match coincidono con chiavi registry del
       componente del seed.
    Resta euristico: il giro di conferma a fine loop verifica che togliendo
    gli esclusi le violazioni spariscano."""
    ats_per_id = {r[0]: r for r in righe["ats"]}
    dom_key_per_soggetto = {}
    for r in righe["registro"]:
        chiave = f"{r[1]}:{r[2]}:{r[3]}"
        dom_key_per_soggetto[f"registry:{chiave}"] = _lookup_dominio(lookup, r[4])
    for r in righe["bilanci"]:
        chiave = f"{r[0]}:{r[2]}:{r[3]}"
        dom_key_per_soggetto[f"esef:{chiave}"] = _lookup_dominio(lookup, r[1])
    dom_key_per_id = {r[0]: _lookup_dominio(lookup, r[1]) for r in righe["domini"]}
    lei_domains: dict[str, set] = defaultdict(set)
    for r in righe["ats"]:
        lei = normalize_lei(r[5])
        if lei:
            lei_domains[lei].add(_lookup_dominio(lookup, _coalesce(r[3], r[4])))
    for r in righe["domini"]:
        lei = normalize_lei(r[2])
        if lei:
            lei_domains[lei].add(_lookup_dominio(lookup, r[1]))
    for r in righe["registro"]:
        if r[1] == "gleif":
            lei = normalize_lei(r[3])
            if lei:
                lei_domains[lei].add(_lookup_dominio(lookup, r[4]))
    for r in righe["bilanci"]:
        lei = normalize_lei(r[0])
        if lei:
            lei_domains[lei].add(_lookup_dominio(lookup, r[1]))
    for chiavi_lei in lei_domains.values():
        chiavi_lei.discard(None)
    domini_comp = defaultdict(set)
    for m in giro["risultato"].members:
        if m.domain_id:
            domini_comp[m.golden_id].add(dom_key_per_id.get(str(m.domain_id)))
        if m.member_key in dom_key_per_soggetto:
            domini_comp[m.golden_id].add(dom_key_per_soggetto[m.member_key])

    def chiavi_dominio_ats(tid):
        r = ats_per_id.get(tid)
        if not r:
            return set()
        return {_lookup_dominio(lookup, _coalesce(r[3], r[4]))} - {None}

    def chiavi_registry_ats(tid):
        out = set()
        for r in righe["registro"]:
            if r[0] == tid and r[2] and r[3]:
                if scheda_gleif_bulk(r[1], r[5]):
                    continue
                chiave = normalize_registry_key(r[2], r[3])
                if chiave:
                    out.add(chiave)
        return out

    def domini_toccatti(p):
        out = set()
        tid = p.get("tenant_id")
        if tid:
            out |= chiavi_dominio_ats(tid)
        if p.get("dominio"):
            out |= {_lookup_dominio(lookup, p["dominio"])}
        return out - {None}

    def registry_toccatti(p):
        return chiavi_registry_ats(p["tenant_id"]) if p.get("tenant_id") else set()

    nuovi = {}
    for tid, det in dettagli.items():
        if not det["violazioni"]:
            continue
        dgid = det["dopo"]["golden_id"] if det["dopo"] else None
        comp = {u for u, g in giro["golden_per_tenant"].items() if g == dgid}
        prima_gs = {prima_tg.get(u) for u in comp}
        prima_gs |= {(det["prima"] or {}).get("golden_id")}
        prima_gs.discard(None)
        domini = (domini_comp.get(dgid, set()) - {None}
                  | {k for u in comp for k in chiavi_dominio_ats(u)})
        for u in prima_comp.get((det["prima"] or {}).get("golden_id"), set()):
            domini |= chiavi_dominio_ats(u)
        registry = {k for u in comp for k in chiavi_registry_ats(u)}
        for p in piani:
            chiave = (p["golden_id"], p["lei"])
            if chiave in gia_esclusi:
                continue
            tocca = (p["golden_id"] in prima_gs
                     or p.get("tenant_id") in comp
                     or bool(domini_toccatti(p) & domini)
                     or bool((lei_domains.get(p["lei"]) or set()) & domini)
                     or bool(registry_toccatti(p) & registry))
            if not tocca:
                continue
            voce = nuovi.setdefault(chiave, {
                "golden_id": p["golden_id"], "lei": p["lei"],
                "tier": p["tier"], "motivi": set(), "seeds": set()})
            voce["motivi"].update(det["violazioni"])
            voce["seeds"].add(tid)
    return nuovi


def prova_risoluzione(workdir: Path, dsn: str, *, export_path: Path | None = None,
                      tenant_ids_path: Path | None = None, campione: int = 0,
                      seme: int = 42, disegno: str = "nuovo",
                      completo: bool = False, attesi_path: Path | None = None,
                      max_eta_report: dt.timedelta = dt.timedelta(hours=24)) -> dict:
    """Prova a secco col disegno richiesto ('nuovo' di default; 'vecchio' e'
    la controprova): sovrappone in memoria i match in scopo, risolve col la
    risoluzione vera sui componenti toccati e confronta PRIMA/DOPO. Con il
    disegno nuovo esclude i match che violerebbero gli invarianti e riscrive
    il report per `--applica`. Solo SELECT sul live; unici file scritti:
    report + esclusi nello staging."""
    inizio = time.monotonic()
    percorso = export_path or workdir / EXPORT_NOME
    if not percorso.is_file():
        raise SystemExit(f"export non trovato: {percorso} — prima --esporta-accettati")
    match = carica_export(percorso)
    tenant_ids = _carica_tenant_ids(tenant_ids_path)
    escludi_bulk = disegno == "nuovo"
    with psycopg.connect(dsn, autocommit=True,
                         options="-c default_transaction_read_only=on "
                                 "-c statement_timeout=60000") as con:
        cur = con.cursor()
        scopo, seed_tenants = _seleziona_scope(
            cur, match, tenant_ids=tenant_ids, campione=campione,
            seme=seme, completo=completo)
        log.info("prova-risoluzione: scopo %s match, %s seed tenant",
                 len(scopo), len(seed_tenants))
        piani = []
        if scopo:
            gids = [uuid.UUID(m["golden_id"]) for m in scopo]
            leis = [m["lei"] for m in scopo]
            pre = _preload(cur, gids, leis)
            for m in scopo:
                p = piano_match(m, _stato_match(m, pre))
                p["lei"] = m["lei"]
                p["golden_id"] = m["golden_id"]
                p["tier"] = m["tier"]
                p["_match"] = m
                piani.append(p)
        righe_base = _carica_grafo(cur)
        ats_ids = {r[0] for r in righe_base["ats"]}
        seed_refs = [("ats", i) for i, r in enumerate(righe_base["ats"])
                     if r[0] in seed_tenants]
        seed_mancanti = sorted(seed_tenants - ats_ids)

        overlay = _overlay_da_piani(piani)
        righe, _schede_idx = _overlay_righe(righe_base, overlay)
        lookup: dict = {}
        dom_leis, target_d, target_l = _prepara(righe, lookup)
        reg_tuples, reg_chiavi = _reg_indici(righe)
        chiavi = _chiavi_unione(righe, lookup, dom_leis, target_d, target_l,
                                ats_ids, reg_chiavi)
        chiusura = _bfs_chiusura(chiavi, seed_refs)
        del chiavi
        log.info("prova-risoluzione: chiusura %s soggetti (disegno %s)",
                 len(chiusura), disegno)

        tenant_chiusura = sorted({righe["ats"][i][0] for t, i in chiusura if t == "ats"})
        prima_tg, prima_goldens, _prima_comp = _prima_live(cur, tenant_chiusura)

        # PRIMA causale: la risoluzione degli stessi dati SENZA overlay
        righe_prima, _ = _overlay_righe(righe_base, {"schede": []})
        dom_leis_p, target_d_p, target_l_p = _prepara(righe_prima, lookup)
        reg_tuples_p, reg_chiavi_p = _reg_indici(righe_prima)
        chiavi_p = _chiavi_unione(righe_prima, lookup, dom_leis_p, target_d_p,
                                  target_l_p, ats_ids, reg_chiavi_p)
        chiusura_p = _bfs_chiusura(chiavi_p, seed_refs)
        del chiavi_p
        prima_sim = _risolvi(righe_prima, chiusura_p, lookup=lookup,
                             dom_leis=dom_leis_p, reg_tuples_per_azienda=reg_tuples_p,
                             escludi_bulk=True, salta_registro=set())
        prima_sim_gp = _golden_per_tenant(prima_sim)
        prima_sim_info = _info_golden(prima_sim)

        giro = _confronta_seed(
            {tid for tid in seed_tenants if tid in ats_ids}, righe, chiusura,
            escludi_bulk=escludi_bulk, salta_registro=set(), lookup=lookup,
            dom_leis=dom_leis, reg_tuples=reg_tuples, prima_sim_gp=prima_sim_gp,
            prima_sim_info=prima_sim_info, prima_tg_live=prima_tg,
            prima_goldens_live=prima_goldens)

        violazioni = giro["violazioni"]
        esclusi: dict[tuple, dict] = {}
        dettagli = giro["dettagli"]
        giro_finale = giro
        if escludi_bulk:
            # esclusione iterativa: attributione multicanale, poi giro di
            # conferma col set finale; si ripete finche' le violazioni non
            # spariscono (massimo 5 giri)
            for _round in range(5):
                piani_finali = [p for p in piani
                                if (p["golden_id"], p["lei"]) not in esclusi]
                overlay_finale = _overlay_da_piani(piani_finali)
                righe_f, _ = _overlay_righe(righe_base, overlay_finale)
                dom_leis_f, target_d_f, target_l_f = _prepara(righe_f, lookup)
                reg_tuples_f, reg_chiavi_f = _reg_indici(righe_f)
                chiavi_f = _chiavi_unione(righe_f, lookup, dom_leis_f, target_d_f,
                                          target_l_f, ats_ids, reg_chiavi_f)
                chiusura_f = _bfs_chiusura(chiavi_f, seed_refs)
                del chiavi_f
                tenant_f = sorted({righe_f["ats"][i][0] for t, i in chiusura_f
                                   if t == "ats"})
                prima_tg_f, prima_goldens_f, prima_comp_f = _prima_live(cur, tenant_f)
                giro_finale = _confronta_seed(
                    {tid for tid in seed_tenants if tid in ats_ids}, righe_f, chiusura_f,
                    escludi_bulk=True, salta_registro=set(), lookup=lookup,
                    dom_leis=dom_leis_f, reg_tuples=reg_tuples_f,
                    prima_sim_gp=prima_sim_gp, prima_sim_info=prima_sim_info,
                    prima_tg_live=prima_tg_f, prima_goldens_live=prima_goldens_f)
                nuovi = _attribuisci_esclusi(
                    dettagli=giro_finale["dettagli"], giro=giro_finale, piani=piani,
                    righe=righe_f, lookup=lookup, prima_tg=prima_tg_f,
                    prima_comp=prima_comp_f, gia_esclusi=esclusi)
                esclusi.update(nuovi)
                if not nuovi:
                    break
            violazioni_finali = giro_finale["violazioni"]
            invarianti_zero = not violazioni_finali
            dettagli = giro_finale["dettagli"]
        else:
            piani_finali = piani
            violazioni_finali = violazioni
            invarianti_zero = False  # la controprova non e' un set da applicare

        delta_live = sorted(tid for tid in dettagli
                            if prima_sim_gp.get(tid) != prima_tg.get(tid))

        report = {
            "generato_at": dt.datetime.now(dt.UTC).isoformat(),
            "disegno": disegno,
            "completo": completo,
            "workdir": str(workdir),
            "export": str(percorso),
            "export_sha256": _sha256_file(percorso),
            "campione": campione, "seme": seme,
            "tenant_ids_file": str(tenant_ids_path) if tenant_ids_path else None,
            "scope": {"match_export": len(match), "match_scopo": len(scopo),
                      "seed_tenant": len(seed_tenants),
                      "seed_mancanti_in_ats": seed_mancanti,
                      "delta_live_sim_prima": len(delta_live)},
            "piani_esiti": _conta_piani(piani),
            "chiusura": dict(_conta_chiusura(chiusura)),
            "n_chiusura": len(chiusura),
            "violazioni": dict(_conta_viol(violazioni)),
            "prima_dopo": dettagli,
            "delta_live_simprima": delta_live,
            "fedele": not delta_live,
            "esclusi": {
                "n": len(esclusi),
                "per_motivo": dict(_conta_viol(
                    m for e in esclusi.values() for m in e["motivi"])),
                "file": ESCLUSI_PROVA_NOME,
            },
            "set_finale": {"match": len(piani_finali),
                           "violazioni": dict(_conta_viol(violazioni_finali))},
            "invarianti_zero": invarianti_zero,
            "controprova": None,
            "risorse": {
                "secondi": round(time.monotonic() - inizio, 1),
                "max_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
            },
        }
        if attesi_path is not None:
            attesi = _carica_tenant_ids(attesi_path)
            quar = {tid for tid, d in dettagli.items()
                    if d["dopo"] and d["dopo"]["status"] == "quarantined"}
            report["controprova"] = {
                "attesi": len(attesi),
                "quarantinati_nel_sim": len(quar),
                "riprodotti": len(quar & attesi),
                "mancati": sorted(attesi - quar)[:20],
                "extra": len(quar - attesi),
            }
    if escludi_bulk:
        with (workdir / ESCLUSI_PROVA_NOME).open("w", encoding="utf-8") as f:
            for voce in sorted(esclusi.values(),
                               key=lambda v: (v["golden_id"], v["lei"])):
                f.write(json.dumps({**voce, "motivi": sorted(voce["motivi"]),
                                    "seeds": sorted(voce["seeds"])},
                                   ensure_ascii=False) + "\n")
    (workdir / REPORT_PROVA_NOME).write_text(
        json.dumps(report, indent=1, ensure_ascii=False, default=str))
    log.info("prova-risoluzione (%s): violazioni=%s esclusi=%s rss=%sMB",
             disegno, report["violazioni"], report["esclusi"]["n"],
             report["risorse"]["max_rss_mb"])
    return report


def _conta_piani(piani: list[dict]) -> dict:
    out = {}
    for p in piani:
        chiave = p["esito"] if p["esito"] != "salta" else f"salta:{p['motivo']}"
        out[chiave] = out.get(chiave, 0) + 1
    return out


def _conta_chiusura(chiusura) -> dict:
    out = {}
    for tabella, _i in chiusura:
        out[tabella] = out.get(tabella, 0) + 1
    return out


def _conta_viol(viol) -> dict:
    out = {}
    for v in viol:
        out[v] = out.get(v, 0) + 1
    return out


# ── rollback chirurgico ─────────────────────────────────────────────
_SQL_ANNULLA_SCHEDE = ("DELETE FROM aziende_registro WHERE fonte = 'gleif' "
                       "AND evidence ->> 'merge' = %s")
_SQL_ANNULLA_ATS = ("UPDATE ats_companies SET lei = NULL, lei_source = NULL "
                    "WHERE lei_source = %s")
_SQL_ANNULLA_DOMINI = ("UPDATE company_domains SET lei = NULL, lei_source = NULL "
                       "WHERE lei_source = %s")


def _conteggi_annulla(cur, colonna_evidence: bool) -> dict:
    """Le tre impronte del merge, per marcatore. Solo SELECT."""
    if colonna_evidence:
        cur.execute("SELECT count(*) FROM aziende_registro "
                    "WHERE fonte = 'gleif' AND evidence ->> 'merge' = %s",
                    (LEI_SOURCE,))
        schede = cur.fetchone()[0]
    else:
        schede = 0  # senza la colonna il merge non ha mai potuto scrivere
    cur.execute("SELECT count(*) FROM ats_companies WHERE lei_source = %s",
                (LEI_SOURCE,))
    ats = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM company_domains WHERE lei_source = %s",
                (LEI_SOURCE,))
    domini = cur.fetchone()[0]
    return {"schede_registro": schede, "lei_ats": ats, "lei_dominio": domini}


def annulla(workdir: Path, dsn: str, *, conferma: bool = False,
            backup_file: str | None = None) -> dict:
    """Rollback chirurgico del merge (decisione B2): DELETE delle schede
    inserite dal merge (marcatore evidence->>'merge'='gleif:bulk', che le
    distingue dalle schede dell'API nivult.ats.gleif) e UPDATE a NULL di
    lei/lei_source dove lei_source='gleif:bulk'. Le tabelle del build non si
    toccano: si rigenerano al build notturno senza le nostre sorgenti.
    DRY-RUN di default; con `--conferma` scrive (dopo verifica_backup e
    migrazione 0124) e verifica che le tre impronte tornino a zero."""
    if conferma:
        verifica_backup(backup_file)
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, con.cursor() as cur:
        col_ev = _colonna_evidence(cur)
        prima = _conteggi_annulla(cur, col_ev)
        eseguito = None
        if conferma:
            _verifica_schema_merge(cur)
            with con.transaction():
                eseguito = {
                    "schede_registro": cur.execute(
                        _SQL_ANNULLA_SCHEDE, (LEI_SOURCE,)).rowcount,
                    "lei_ats": cur.execute(
                        _SQL_ANNULLA_ATS, (LEI_SOURCE,)).rowcount,
                    "lei_dominio": cur.execute(
                        _SQL_ANNULLA_DOMINI, (LEI_SOURCE,)).rowcount,
                }
            dopo = _conteggi_annulla(cur, col_ev)
            if any(dopo.values()):
                raise RuntimeError(
                    f"annulla non pulito, impronte residue: {dopo} — "
                    "STOP: valutare il ripristino dal dump (ROLLBACK.md)")
        else:
            dopo = None
    report = {
        "conferma": conferma, "backup_file": backup_file if conferma else None,
        "colonna_evidence": col_ev,
        "impronte_prima": prima, "eseguito": eseguito, "impronte_dopo": dopo,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    nome = "annulla-report.json" if conferma else "annulla-dryrun.json"
    (workdir / nome).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    log.info("annulla (conferma=%s): prima=%s eseguito=%s", conferma, prima, eseguito)
    return report
