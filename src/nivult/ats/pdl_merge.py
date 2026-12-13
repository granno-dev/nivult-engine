"""Merge PDL -> Golden Record: staging, match per dominio, guardie, merge.

Sprint 2 blocco PDL (12/12/2026), sul modello di gleif_bulk/gleif_merge con
la stessa disciplina: DRY-RUN di default, scrittura solo con --conferma +
--backup-file, rollback chirurgico con --annulla. ZERO scrittura su Postgres
senza --conferma (connessione aperta read-only) e zero scrittura sulle
tabelle del build in ogni caso.

Fonte: tabella `aziende_pdl` (People Data Labs, Free Company Dataset,
CC BY 4.0 — attribuzione nella colonna fonte), popolata da
`nivult.ats.aziende_pdl --aggancia`: il sottoinsieme del dump gratuito di
~22 milioni di aziende i cui domini normalizzati (eTLD+1, come
`nivult.domain_guard`) agganciano i domini che seguiamo. Il match e' SOLO
per dominio registrabile: il nome PDL e' conferma, mai chiave.

Fasi (default: staging -> match -> report):

    python -m nivult.ats.pdl_merge --workdir /mnt/HC_Volume_106941692/pdl-staging --staging
    python -m nivult.ats.pdl_merge --match
    python -m nivult.ats.pdl_merge --report
    python -m nivult.ats.pdl_merge --esporta-accettati
    python -m nivult.ats.pdl_merge --applica                 # DRY-RUN
    python -m nivult.ats.pdl_merge --applica --conferma --backup-file <path>
    python -m nivult.ats.pdl_merge --annulla                 # DRY-RUN

La scrittura di --applica va nella tabella pdl_match_candidates (migrazione
0136, letta dal cancello `nivult.ats.pdl_gate` nel build Golden e nell'export
legacy): rende i candidati accettati gli unici abbinamenti PDL ammessi, meno
la lista di esclusioni puntuali versionata (`pdl_esclusioni.json`). Le guardie
ereditate da GLEIF (`nivult.ats.gleif_merge`, validate 8-11/12/2026) e quelle
specifiche per una fonte a dominio:

0. dominio_condiviso: dominio della denylist piattaforme (base:
   qualita_golden.DENYLIST_PIATTAFORME + bank.in/hourly.io) o respinto da
   domain_guard, oppure usato come primary_domain da piu' Golden company
   (conflitto N:1 -> status conflitto_n1, mai accettato);
1. golden_gia_registrato: Golden gia' con numero di registro (qualsiasi
   fonte) -> il nome PDL deve combaciare con un nome attuale del Golden,
   altrimenti salta (l'anagrafica di registro vince sul dominio sporco);
   quando il dominio eTLD+1 coincide gia' esattamente, il confronto usa
   anche le forme normalizzate della decisione 3 (v. guardia 5);
2. paese_non_coincide: hq_country del Golden e paese PDL entrambi noti e
   diversi -> salta (niente match cross-country; il dominio non sposta la
   sede). Golden senza paese (decisione Giuseppe 11/12): ammesso QUANDO
   DOMINIO E NOME COINCIDONO — cioe' quando passa la guardia 4 con le
   regole esistenti — e marcato 'senza_paese_dominio_nome': resta
   'accettato' con confidence 1.0, il motivo e' un contrassegno da
   campionare a parte, non uno scarto;
3. entita_non_ordinaria: Golden (o un suo dominio membro) su dominio
   governativo/istituzionale (.gov, .gov.uk, .ca.gov, .gouv.fr, .edu);
4. dominio_non_corrobora: la SLD del dominio deve «parlare» col nome PDL
   (stessa funzione GLEIF: token >= 4 non generico, SLD contenuta nel
   nome compattato >= 5, acronimo >= 3; TOKEN_GENERICI_NOME non valgono);
   con dominio eTLD+1 gia' esatto vale anche la forma compatta del nome
   (sigle: bkr, hp-iq — i trattini non spezzano) e il nome segnaposto
   ATS conta come assente;
5. nome_attuale_non_corrobora: societa' rinominate — se il Golden ha nomi
   attuali (trade/legal), il nome PDL deve combaciarne uno (norm,
   contenimento o token distintivo condiviso): un nome PDL che e' solo
   l'ex ragione sociale non basta, anche se il dominio lo corrobora.
   Decisione 3 (12/12/2026): SOLO quando il dominio eTLD+1 coincide gia'
   esattamente, «combaciare» include le forme normalizzate in piu' (mai
   soglie piu' basse): forma compatta [a-z0-9] («add up» = «addup»,
   «corebridge solutions» = «corebridgesolutions»), nomi senza suffissi
   societari (gia' nella norm GLEIF: GmbH, Ltd, S.p.A., ...) ne' suffissi
   marketing dopo `|` o ` - `, sigle/acronimi coerenti col dominio (la
   forma compatta del nome e' la SLD: hp-iq, t-rex, bkr; trattini non
   spezzano), slug schiacciati tipo BambooHR riconosciuti via prefisso
   compatto condiviso, nomi ATS segnaposto («iCIMS Careers Portal»,
   «Careers X») trattati come nome assente, non discordante.
   Dopo tutte le guardie, le due guardie anti-conflitto «dominio passato
   di mano» (decisione 2, 12/12/2026 — il caso addup.com):
6. linkedin_discorde: il Golden ha gia' uno slug LinkedIn da fonte
   migliore (site/ats/... — non PDL) e quello PDL resta diverso DOPO la
   normalizzazione seria (schema, www, sottodomini paese xx.linkedin.com,
   maiuscole, slash finale, /company/ vs /school/ vs /showcase/,
   parametri, id numerico vs slug). NON e' uno scarto: il record resta
   ammesso ma il campo LinkedIn di PDL si esclude (variante prudente:
   nel mini-campione di 40 conflitti ~85-90% erano la STESSA azienda —
   slug cambiato, rebrand, pagina regionale/di gruppo — l'esclusione
   dell'intero record butterebbe legami buoni);
7. settore_incompatibile: il Golden ha gia' un settore da fonte migliore
   e quello PDL appartiene a un macro-settore in conflitto. Tabella
   esplicita di una dozzina di macro-settori (MAPPA_MACRO_SETTORE) con le
   etichette LinkedIn/PDL; etichette non mappate = nessun blocco. Blocca
   (record intero escluso) SOLO su coppie di macro dichiarate
   incompatibili in COPPIE_MACRO_INCOMPATIBILI (lista corta e
   conservativa: finanza/broker vs manifattura, costruzioni, logistica,
   energia, hospitality, PA, retail), oppure con macro diverse COMBINATE
   con un conflitto di paese o di LinkedIn;
8. paese_pdl_fuori_dalle_offerte (13/12/2026, decisione Giuseppe opzione 1,
   caso strategichr-me.com): il paese PDL e' valorizzato, il Golden ha
   offerte attive con paese (ats_jobs.country dei tenant membri attivi) e
   il paese PDL NON compare fra quei paesi, E non c'e' nessuna contro-prova
   forte di identita' (registro/LEI concorde, LinkedIn da fonte davvero
   non-PDL identico, oppure hq_country da gleif/registry/site uguale al
   paese PDL). Golden senza offerte con paese: la guardia non scatta e il
   caso viene contato a parte. Posizione: dopo paese_non_coincide (e dopo
   le guardie nome/settore, cosi' i motivi precedenti restano invariati),
   subito prima di scheda_sospetta_fascia;
9. scheda_sospetta_fascia (13/12/2026, caso pdshealth.com; ammorbidita il
   13/12 con opzione 1): il Golden ha una fascia dipendenti da fonte
   NON-PDL (dichiarato del tenant, sito, registro, Wikidata, INSEE —
   lettura `aziende_dettagli` del membro attivo con piu' annunci, come nel
   B2) e la fascia PDL dista >= 2 scaglioni sulle 8 fasce standard
   (`aziende_dettagli.FASCE`). A >= 2 scaglioni il record NON viene scartato
   se c'e' una contro-prova forte di identita' (le stesse di
   paese_pdl_fuori_dalle_offerte) OPPURE se la fascia Golden viene solo dal
   dichiarato ATS ('dichiarato', scope self_declared) e il paese PDL sta
   nei paesi delle offerte. Nei casi ammessi la fascia PDL resta comunque
   esclusa (NULL) quando PDL e' la piu' PICCOLA di >= 2 scaglioni, cosi' una
   scheda di sede locale non abbassa la fascia del gruppo. Negli altri casi
   resta lo scarto (`scartato`/`scheda_sospetta_fascia`). Il confronto usa
   solo dati PRE-PDL: mai una fascia con fonte contenente 'pdl'.

Le guardie sono eseguite DENTRO DuckDB come UDF sulle funzioni Python
condivise con GLEIF: un'unica fonte di verita', testabile senza DB. La
prima guardia che scatta decide il motivo (come in gleif_merge).

Lettura a flusso: snapshot Golden + aziende_pdl in UNICA transazione
read-only verso Postgres (COPY, come gleif_bulk.estrai_snapshot), tutto il
matching in DuckDB, niente dataset intero in RAM.

Nota di perimetro (Strada 2, 13/12/2026): il build (company_outcore/
company_shadow) e l'export legacy (esporta.aziende) non leggono piu' PDL
direttamente da aziende_pdl senza filtro, ma passano dal cancello
`nivult.ats.pdl_gate` su `pdl_match_candidates` (status='accettato',
merge='pdl:merge', meno `pdl_esclusioni.json`).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import re
import resource
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import duckdb
import psycopg

from nivult.ats import aziende_pdl, gleif_bulk, gleif_merge, qualita_golden
from nivult.ats.aziende_dettagli import FASCE
from nivult.ats.gleif_bulk import norm_nome_gleif
from nivult.ats.pdl_gate import carica_esclusioni, coppia_ammessa
from nivult.domain_guard import inspect_domain, normalize_company_domain

log = logging.getLogger("nivult.ats.pdl_merge")

WORKDIR_DEFAULT = "/mnt/HC_Volume_106941692/pdl-staging"
EXPORT_NOME = "export-accettati-pdl.jsonl"
REPORT_NOME = "report-pdl"
FONTE = "People Data Labs, Free Company Dataset, CC BY 4.0"
MERGE_MARKER = "pdl:merge"

# Denylist piattaforme: la base CERTA del blocco qualita' (09/12/2026) piu'
# i candidati specifici della fonte a dominio. hourly.io c'e' gia' (6 tenant,
# 3.250 offerte); bank.in e fin.in sono suffissi pubblici RBI (Reserve Bank
# of India) assenti dallo snapshot PSL della libreria; da togliere dopo
# l'aggiornamento controllato della PSL:
# inspect_domain('hdfc.bank.in') restituisce 'bank.in', fondendo ogni banca
# indiana in un unico dominio condiviso (idem x.fin.in -> fin.in).
DENYLIST_EXTRA_PDL = {
    "bank.in": "suffisso condiviso banche indiane (PSL non aggiornata)",
    "fin.in": "suffisso condiviso finanziarie indiane (PSL non aggiornata)",
    "hourly.io": "piattaforma Hourly (gia' in denylist qualita)",
}
DENYLIST_PIATTAFORME_PDL: dict[str, str] = {
    **qualita_golden.DENYLIST_PIATTAFORME, **DENYLIST_EXTRA_PDL}

MOTIVO_DOMINIO_CONDIVISO = "dominio_condiviso"
MOTIVO_PAESE_NON_COINCIDE = "paese_non_coincide"
MOTIVO_NOME_ATTUALE_NON_CORROBORA = "nome_attuale_non_corrobora"
# Contrassegno (non scarto) dei match accettati il cui Golden non ha paese:
# ammessi perche' dominio e nome coincidono (guardia 4 superata).
MOTIVO_SENZA_PAESE = "senza_paese_dominio_nome"

# ── guardie (funzioni pure: le stesse che DuckDB registra come UDF) ──

def dominio_piattaforma(dominio: Any) -> bool:
    """Dominio condiviso/piattaforma: denylist PDL (sul dominio grezzo o
    normalizzato eTLD+1) o respinto da domain_guard (hosted ATS, job board,
    freemail, suffisso privato sconosciuto, ...)."""
    if not dominio:
        return False
    d = str(dominio).strip().casefold()
    if d in DENYLIST_PIATTAFORME_PDL:
        return True
    if normalize_company_domain(dominio) in DENYLIST_PIATTAFORME_PDL:
        return True
    return inspect_domain(dominio).reject is not None


def nomi_combaciano(nome_pdl: Any, *nomi_golden: Any) -> bool:
    """Il nome PDL combacia con un nome attuale del Golden: norm uguali,
    contenimento, o un token distintivo (>= 4, non generico) condiviso."""
    a = norm_nome_gleif(str(nome_pdl or ""))
    if not a:
        return False
    ta = [t for t in a.split() if t not in gleif_merge.STOPWORDS_NOME]
    for nome in nomi_golden:
        b = norm_nome_gleif(str(nome or ""))
        if not b:
            continue
        if a == b or a in b or b in a:
            return True
        tb = {t for t in b.split() if t not in gleif_merge.STOPWORDS_NOME}
        if any(len(t) >= 4 and t not in gleif_merge.TOKEN_GENERICI_NOME
               and t in tb for t in ta):
            return True
    return False


def golden_gia_registrato(registry_country: Any, registry_id: Any,
                          nome_pdl: Any, trade_name: Any, legal_name: Any,
                          ) -> bool:
    """Guardia 1: il Golden ha gia' un numero di registro (qualsiasi fonte)
    -> il dominio da solo non basta, deve combaciare anche il nome."""
    if not (registry_country and str(registry_country).strip()
            and registry_id and str(registry_id).strip()):
        return False
    return not nomi_combaciano(nome_pdl, trade_name, legal_name)


def dominio_corrobora_nome_pdl(dominio: Any, nome_pdl: Any) -> bool:
    """Guardia 4: la SLD del dominio «parla» col nome PDL (stessa funzione
    e soglie GLEIF; token generici non valgono come prova)."""
    tokens = gleif_merge.tokens_nome_agganciato(
        norm_nome_gleif(str(nome_pdl or "")))
    sld = gleif_merge.etichetta_sld_dominio(dominio)
    return bool(sld) and gleif_merge.dominio_corrobora_nome(sld, tokens)


def nome_monoparola(nome: Any) -> bool:
    """Il nome normalizzato si riduce a un token solo (misura di rischio)."""
    norm = norm_nome_gleif(str(nome or ""))
    return bool(norm) and " " not in norm


def _nome_combacia_3(nome_pdl: Any, trade_name: Any, legal_name: Any) -> bool:
    return nomi_combaciano(nome_pdl, trade_name, legal_name)


def _forme_compatte_nome(nome: Any) -> set[str]:
    """Le forme normalizzate di un nome da confrontare (decisione 3):
    compatto grezzo, compatto senza suffissi marketing/parentesi, compatto
    della forma GLEIF (che toglie le forme giuridiche: GmbH, Ltd, S.p.A.,
    Inc, LLC, SAS, BV, AB, ...)."""
    grezzo = str(nome or "").strip()
    if not grezzo:
        return set()
    forme = {gleif_merge.compatto_nome(grezzo)}
    ridotto = gleif_merge.nome_senza_suffissi_estesi(grezzo).strip()
    if ridotto and ridotto.casefold() != grezzo.casefold():
        forme.add(gleif_merge.compatto_nome(ridotto))
        norm = norm_nome_gleif(ridotto)
        if norm:
            forme.add(gleif_merge.compatto_nome(norm))
    norm = norm_nome_gleif(grezzo)
    if norm:
        forme.add(gleif_merge.compatto_nome(norm))
    return {f for f in forme if f}


def nomi_combaciano_dominio_esatto(nome_pdl: Any, trade_name: Any,
                                   legal_name: Any, dom_norm: Any) -> bool:
    """Decisione 3 (12/12/2026) — caso «dominio eTLD+1 gia' esatto»: oltre
    alle regole esistenti (`nomi_combaciano`), il nome PDL combacia con un
    nome attuale del Golden se le forme compatte coincidono, se una e'
    contenuta nell'altra (la piu' corta >= 5), se condividono un prefisso
    compatto >= 6 (slug schiacciati tipo BambooHR: Sistemaaccount ↔
    sistema.bio, Kineticdd ↔ kinetic design + development) o se il nome e'
    la sigla coerente col dominio (compatto == SLD: bkr, hp-iq — i trattini
    non spezzano gli acronimi). I nomi ATS segnaposto valgono come assenti.
    Confronti in PIU' su forme normalizzate: nessuna soglia abbassata."""
    nomi_golden = [n for n in (trade_name, legal_name) if str(n or "").strip()]
    if gleif_merge.nome_ats_segnaposto(nome_pdl) or any(
            gleif_merge.nome_ats_segnaposto(n) for n in nomi_golden):
        return True
    if not nomi_golden:
        return False
    if nomi_combaciano(nome_pdl, *nomi_golden):
        return True
    pdl_forme = _forme_compatte_nome(nome_pdl)
    g_forme = [f for n in nomi_golden
               for f in _forme_compatte_nome(n)]
    if not pdl_forme or not g_forme:
        return False
    if pdl_forme & set(g_forme):
        return True
    for a in pdl_forme:
        for b in g_forme:
            if a != b and len(a) >= gleif_merge.MIN_COMPATTO_CONTENUTO and a in b:
                return True
            if b != a and len(b) >= gleif_merge.MIN_COMPATTO_CONTENUTO and b in a:
                return True
    sld = gleif_merge.etichetta_sld_dominio(dom_norm)
    if sld and (sld in pdl_forme or sld in set(g_forme)):
        return True
    for a in pdl_forme:
        for b in g_forme:
            prefisso = 0
            for ca, cb in zip(a, b):
                if ca != cb:
                    break
                prefisso += 1
            if prefisso >= gleif_merge.MIN_PREFISSO_COMUNE:
                return True
    return False


def dominio_corrobora_nome_pdl_esteso(dominio: Any, nome_pdl: Any,
                                      trade_name: Any, legal_name: Any,
                                      dominio_esatto: Any) -> bool:
    """Guardia 4 con la decisione 3: quando il dominio eTLD+1 coincide gia'
    esattamente, la SLD corrobora anche se il nome e' la sua forma compatta
    (hp-iq, bkr: trattini e sigle non spezzano) o se un nome in gioco e' un
    segnaposto ATS (nome assente, non prova di discordia — vale per il nome
    PDL e per i nomi attuali del Golden: uno slug «Careers X» della bacheca
    non puo' «parlare» col nome vero)."""
    if dominio_corrobora_nome_pdl(dominio, nome_pdl):
        return True
    if not dominio_esatto:
        return False
    if any(gleif_merge.nome_ats_segnaposto(n)
           for n in (nome_pdl, trade_name, legal_name)):
        return True
    sld = gleif_merge.etichetta_sld_dominio(dominio)
    compatto = gleif_merge.compatto_nome(nome_pdl)
    return bool(sld and compatto and compatto == sld)


def _nome_combacia_esteso_udf(nome_pdl: Any, trade_name: Any, legal_name: Any,
                              dominio_esatto: Any, dom_norm: Any) -> bool:
    if not dominio_esatto:
        return _nome_combacia_3(nome_pdl, trade_name, legal_name)
    return nomi_combaciano_dominio_esatto(nome_pdl, trade_name, legal_name,
                                          dom_norm)


def _gia_registrato_esteso_udf(registry_country: Any, registry_id: Any,
                               nome_pdl: Any, trade_name: Any,
                               legal_name: Any, dominio_esatto: Any,
                               dom_norm: Any) -> bool:
    if not (registry_country and str(registry_country).strip()
            and registry_id and str(registry_id).strip()):
        return False
    if not dominio_esatto:
        return not nomi_combaciano(nome_pdl, trade_name, legal_name)
    return not nomi_combaciano_dominio_esatto(nome_pdl, trade_name, legal_name,
                                              dom_norm)


def _corrobora_esteso_udf(dom_norm: Any, nome_pdl: Any, trade_name: Any,
                          legal_name: Any, dominio_esatto: Any) -> bool:
    return dominio_corrobora_nome_pdl_esteso(dom_norm, nome_pdl, trade_name,
                                             legal_name, dominio_esatto)


def cctld_paese(cc: Any) -> str | None:
    """ccTLD -> ISO2 minuscolo (uk -> gb), NULL se non e' un ccTLD a 2
    caratteri: usato nel campione per il rischio ccTLD != paese PDL."""
    cc = str(cc or "").strip().casefold()
    if len(cc) != 2:
        return None
    return "gb" if cc == "uk" else cc


# ── guardia anti-conflitto «dominio passato di mano» (decisione 2, 12/12) ──
_RX_LINKEDIN_GUARDIA = re.compile(
    r"/(company|school|showcase)/([a-z0-9][a-z0-9_-]*)/?", re.IGNORECASE)


def norma_linkedin_guardia(url: Any) -> tuple[str, str] | None:
    """Normalizzazione seria di un URL LinkedIn per la guardia: schema,
    www, sottodomini paese (xx.linkedin.com), maiuscole, slash finale,
    parametri/fragment vengono tolti; lo slug resta con il suo TIPO di
    pagina (/company/ vs /school/ vs /showcase/: tipi diversi = pagine
    diverse, anche a parita' di slug). Ritorna (tipo, slug) minuscoli, o
    None se non e' una pagina azienda/scuola/showcase riconoscibile."""
    candidato = str(url or "").strip()
    if not candidato:
        return None
    if "://" not in candidato:
        candidato = "https://" + candidato
    try:
        parti = urlsplit(candidato)
    except ValueError:
        return None
    host = (parti.hostname or "").lower()
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return None
    percorso = unquote(parti.path or "")
    match = _RX_LINKEDIN_GUARDIA.fullmatch(percorso)
    if not match:
        return None
    return match.group(1).lower(), match.group(2).lower()


def linkedin_discorde(linkedin_golden: Any, fonte_golden: Any,
                      linkedin_pdl: Any) -> bool:
    """Conflitto LinkedIn: il Golden ha gia' uno slug da fonte migliore
    (qualsiasi fonte non-PDL) e quello PDL e' diverso dopo la
    normalizzazione seria (o non e' nemmeno una pagina azienda)."""
    g = norma_linkedin_guardia(linkedin_golden)
    p = norma_linkedin_guardia(linkedin_pdl)
    if not g or not p:
        return False
    fonte = str(fonte_golden or "").strip().lower()
    if fonte in ("", "pdl"):
        return False
    return g != p


# ── guardia settore: macro-settori espliciti (decisione 2, 12/12/2026) ──
# Tabella esplicita di macro-settori (una dozzina) con la mappa delle
# etichette LinkedIn/PDL. Etichette non mappate = NESSUN blocco. Il blocco
# scatta SOLO su coppie di macro dichiarate incompatibili (lista corta e
# conservativa: il finanza/broker di un dominio passato di mano non e' mai
# una manifattura), oppure su un conflitto di macro COMBINATO con un
# conflitto di paese o di LinkedIn.
MACRO_SETTORI = (
    "finanza", "manifattura", "software_it", "sanita", "retail_consumo",
    "pa_istruzione", "media", "costruzioni", "logistica", "energia",
    "servizi_professionali", "hospitality",
)

MAPPA_MACRO_SETTORE = {
    # software / IT
    "computer software": "software_it",
    "information technology and services": "software_it",
    "internet": "software_it",
    "computer & network security": "software_it",
    "telecommunications": "software_it",
    "it services and it consulting": "software_it",
    "software development": "software_it",
    "artificial intelligence": "software_it",
    "data infrastructure and analytics": "software_it",
    # finanza / assicurazioni
    "financial services": "finanza",
    "insurance": "finanza",
    "banking": "finanza",
    "investment banking": "finanza",
    "investment management": "finanza",
    "venture capital and private equity": "finanza",
    "capital markets": "finanza",
    "credit intermediation": "finanza",
    # manifattura / industria
    "mechanical or industrial engineering": "manifattura",
    "machinery": "manifattura",
    "electrical/electronic manufacturing": "manifattura",
    "automotive": "manifattura",
    "computer hardware": "manifattura",
    "defense & space": "manifattura",
    "industrial automation": "manifattura",
    "aviation & aerospace": "manifattura",
    "textiles": "manifattura",
    "shipbuilding": "manifattura",
    "furniture and home furnishings": "manifattura",
    # etichette stile ATS (categorie delle bacheche): stessa mappa
    "engineering, technical studies": "manifattura",
    "engineering": "manifattura",
    "manufacturing": "manifattura",
    # sanita' / life sciences
    "hospital & health care": "sanita",
    "biotechnology": "sanita",
    "pharmaceuticals": "sanita",
    "medical devices": "sanita",
    "medical practice": "sanita",
    "mental health care": "sanita",
    "health, wellness and fitness": "sanita",
    "veterinary": "sanita",
    "alternative medicine": "sanita",
    "medical equipment": "sanita",
    # retail / consumo
    "retail": "retail_consumo",
    "consumer goods": "retail_consumo",
    "consumer services": "retail_consumo",
    "food & beverages": "retail_consumo",
    "apparel & fashion": "retail_consumo",
    "luxury goods & jewelry": "retail_consumo",
    "sporting goods": "retail_consumo",
    "cosmetics": "retail_consumo",
    "wine and spirits": "retail_consumo",
    # pubblica amministrazione / istruzione / nonprofit
    "government administration": "pa_istruzione",
    "education management": "pa_istruzione",
    "higher education": "pa_istruzione",
    "primary/secondary education": "pa_istruzione",
    "civic & social organization": "pa_istruzione",
    "non-profit organization management": "pa_istruzione",
    "religious institutions": "pa_istruzione",
    "libraries": "pa_istruzione",
    "individual & family services": "pa_istruzione",
    "philanthropy": "pa_istruzione",
    "political organization": "pa_istruzione",
    # media
    "marketing and advertising": "media",
    "media production": "media",
    "broadcast media": "media",
    "publishing": "media",
    "entertainment": "media",
    "writing and editing": "media",
    "online media": "media",
    "public relations and communications": "media",
    "design services": "media",
    "events services": "media",
    "performing arts": "media",
    # costruzioni / immobiliare
    "construction": "costruzioni",
    "real estate": "costruzioni",
    "architecture & planning": "costruzioni",
    "building materials": "costruzioni",
    "commercial real estate": "costruzioni",
    # logistica / trasporti
    "logistics and supply chain": "logistica",
    "transportation/trucking/railroad": "logistica",
    "airlines/aviation": "logistica",
    "maritime": "logistica",
    "import and export": "logistica",
    "packaging and containers": "logistica",
    "warehousing": "logistica",
    "freight & logistics services": "logistica",
    # energia / ambiente
    "utilities": "energia",
    "renewables & environment": "energia",
    "environmental services": "energia",
    "oil & energy": "energia",
    "mining": "energia",
    # servizi professionali
    "management consulting": "servizi_professionali",
    "human resources": "servizi_professionali",
    "staffing and recruiting": "servizi_professionali",
    "accounting": "servizi_professionali",
    "law practice": "servizi_professionali",
    "legal services": "servizi_professionali",
    "business supplies and equipment": "servizi_professionali",
    "outsourcing/offshoring": "servizi_professionali",
    "market research": "servizi_professionali",
    "translation and localization": "servizi_professionali",
    "professional training & coaching": "servizi_professionali",
    "business consulting and services": "servizi_professionali",
    # hospitality
    "hospitality": "hospitality",
    "restaurants": "hospitality",
    "travel & tourism": "hospitality",
    "recreational facilities and services": "hospitality",
    "food service": "hospitality",
}

# Coppie di macro-settori DICHIARATE incompatibili: lista corta e
# conservativa. Il caso d'origine e' finanza/broker (addup.com, ex broker
# CFD sul dominio di una stampa 3D) vs manifattura: un broker non e' mai
# una manifattura, ne' un'utility, ne' una costruzione...
COPPIE_MACRO_INCOMPATIBILI = frozenset(
    frozenset(coppia) for coppia in (
        ("finanza", "manifattura"),
        ("finanza", "costruzioni"),
        ("finanza", "logistica"),
        ("finanza", "energia"),
        ("finanza", "hospitality"),
        ("finanza", "pa_istruzione"),
        ("finanza", "retail_consumo"),
    ))


def macro_settore(etichetta: Any) -> str | None:
    """Etichetta LinkedIn/PDL -> macro-settore; etichette non mappate = None
    (nessun blocco, per decisione)."""
    chiave = re.sub(r"\s+", " ", str(etichetta or "").strip().casefold())
    return MAPPA_MACRO_SETTORE.get(chiave)


def settore_incompatibile(industry_golden: Any, fonte_golden: Any,
                          settore_pdl: Any, paese_conflitto: Any,
                          linkedin_conflitto: Any) -> bool:
    """Guardia anti-contaminazione del settore: il Golden ha gia' un
    settore da fonte migliore (non-PDL) e quello PDL appartiene a un
    macro-settore in conflitto. Blocca SOLO su coppie di macro dichiarate
    incompatibili, oppure con macro diverse COMBINATE con conflitto di
    paese o di LinkedIn."""
    if not str(industry_golden or "").strip() or not str(settore_pdl or "").strip():
        return False
    fonte = str(fonte_golden or "").strip().casefold()
    if fonte in ("", "pdl"):
        return False
    macro_g = macro_settore(industry_golden)
    macro_p = macro_settore(settore_pdl)
    if not macro_g or not macro_p or macro_g == macro_p:
        return False
    if frozenset((macro_g, macro_p)) in COPPIE_MACRO_INCOMPATIBILI:
        return True
    return bool(paese_conflitto) or bool(linkedin_conflitto)


def _linkedin_discorde_udf(linkedin_golden: Any, fonte_golden: Any,
                           linkedin_pdl: Any) -> bool:
    return linkedin_discorde(linkedin_golden, fonte_golden, linkedin_pdl)


def _settore_incompatibile_udf(industry_golden: Any, fonte_golden: Any,
                               settore_pdl: Any, paese_conflitto: Any,
                               linkedin_conflitto: Any) -> bool:
    return settore_incompatibile(industry_golden, fonte_golden, settore_pdl,
                                 paese_conflitto, linkedin_conflitto)


# ── contro-prove forti di identita' + guardie paese-offerte e fascia ──
MOTIVO_PAESE_FUORI_OFFERTE = "paese_pdl_fuori_dalle_offerte"
MOTIVO_SCHEDA_SOSPETTA_FASCIA = "scheda_sospetta_fascia"
_SCAGLIONI_FASCIA = {etichetta: i for i, (_a, _b, etichetta) in enumerate(FASCE)}

# Fonti del paese Golden ammesse come contro-prova (iii): gleif/registry/
# site (piu' le fonti concrete di registro e bilanci). Esclusi per
# circolarita' o debolezza: 'pdl*', 'company_domains' (riempita da PDL in
# aziende_pdl.aggancia), 'ats' (pdl (free dataset) o dominante annunci) e
# 'offerte'/'jobs' (luogo dell'annuncio, non sede legale).
FONTI_PAESE_NON_PDL_FORTI = frozenset({
    "gleif", "registry", "site", "esef", "bilanci", "xbrl",
    "companies_house", "sirene", "brreg", "prh", "cvr", "corporations_canada",
    "abn_lookup", "borme_openmercantil", "kbo", "finapu", "ares", "rpo",
    "edgar",
})
# `aziende_dettagli.dipendenti`: size_da='dichiarato' <=> employees_scope
# 'self_declared' (numero dichiarato sul tenant ATS).
FONTE_FASCIA_DICHIARATO = "dichiarato"


def controprova_registro(registry_id: Any, lei: Any = None,
                         lei_source: Any = None) -> bool:
    """(i) Registro concorde: il Golden ha un `registry_id` o un LEI da fonte
    non-PDL (in `SURVIVORSHIP` ne' `registry_key` ne' `lei` includono `pdl`),
    ed e' gia' passato il confronto nomi delle guardie 1/5 (canale
    `dominio+nome+registro_concorde`)."""
    if registry_id is not None and str(registry_id).strip():
        return True
    if lei is None or not str(lei).strip():
        return False
    fonte_lei = str(lei_source or "").strip().casefold()
    return "pdl" not in fonte_lei and fonte_lei != "company_domains"


def controprova_linkedin(linkedin_golden: Any, fonte_golden: Any,
                         linkedin_pdl: Any, specchio_pdl: Any = False) -> bool:
    """(ii) LinkedIn PDL uguale (normalizzato) al LinkedIn del Golden da
    fonte NON-PDL. Anti-circolarita': `ats_companies` espone SOLO
    `pdl_linkedin_url` (copiato dal dump PDL da `scripts/importa_pdl.py` e
    riesportato come `linkedin_url` ATS in `company_shadow.py`): se il
    LinkedIn del Golden con fonte 'ats' e' lo specchio di un
    `pdl_linkedin_url` membro (`specchio_pdl=True`), NON e' una contro-prova."""
    fonte = str(fonte_golden or "").strip().casefold()
    if not fonte or "pdl" in fonte or fonte == "company_domains":
        return False
    g = norma_linkedin_guardia(linkedin_golden)
    p = norma_linkedin_guardia(linkedin_pdl)
    if not g or not p or g != p:
        return False
    return not (fonte == "ats" and bool(specchio_pdl))


def controprova_paese_non_pdl(paese_pdl: Any, hq_country_golden: Any,
                              fonte_paese_golden: Any) -> bool:
    """(iii) Paese PDL uguale a `hq_country` del Golden proveniente da fonte
    forte NON-PDL (gleif/registry/site). Un paese Golden scritto da PDL (o
    da `company_domains`/`ats`) non e' una contro-prova."""
    fonte = str(fonte_paese_golden or "").strip().casefold()
    if fonte not in FONTI_PAESE_NON_PDL_FORTI:
        return False
    pp = str(paese_pdl or "").strip().upper()
    hg = str(hq_country_golden or "").strip().upper()
    return bool(pp and hg and pp == hg)


def controprova_identita(paese_pdl: Any, hq_country_golden: Any,
                         fonte_paese_golden: Any, registry_id: Any,
                         lei: Any = None, lei_source: Any = None,
                         linkedin_golden: Any = None,
                         fonte_linkedin_golden: Any = None,
                         linkedin_pdl: Any = None,
                         specchio_pdl: Any = False) -> str | None:
    """Prima contro-prova forte disponibile fra (i), (ii), (iii); None se
    nessuna regge."""
    if controprova_registro(registry_id, lei, lei_source):
        return "registro_concorde"
    if controprova_linkedin(linkedin_golden, fonte_linkedin_golden,
                            linkedin_pdl, specchio_pdl):
        return "linkedin_non_pdl"
    if controprova_paese_non_pdl(paese_pdl, hq_country_golden,
                                 fonte_paese_golden):
        return "hq_country_non_pdl"
    return None


def _controprova_udf(paese_pdl: Any, hq_country_golden: Any,
                     fonte_paese_golden: Any, registry_id: Any,
                     lei: Any, lei_source: Any, linkedin_golden: Any,
                     fonte_linkedin_golden: Any, linkedin_pdl: Any,
                     specchio_pdl: Any) -> str | None:
    return controprova_identita(
        paese_pdl, hq_country_golden, fonte_paese_golden, registry_id,
        lei, lei_source, linkedin_golden, fonte_linkedin_golden,
        linkedin_pdl, specchio_pdl)


def norma_linkedin_chiave(url: Any) -> str | None:
    norm = norma_linkedin_guardia(url)
    return f"{norm[0]}:{norm[1]}" if norm else None


def _insieme_paesi_offerte(paesi_offerte: Any) -> set[str]:
    """Accetta un iterabile di codici paese o una stringa 'US,DE' /
    'US:65, DE:12' e restituisce l'insieme dei codici ISO2 maiuscoli."""
    if paesi_offerte is None:
        return set()
    if isinstance(paesi_offerte, str):
        pezzi = paesi_offerte.split(",")
    else:
        try:
            pezzi = list(paesi_offerte)
        except TypeError:
            pezzi = [paesi_offerte]
    out: set[str] = set()
    for pezzo in pezzi:
        codice = str(pezzo or "").split(":", 1)[0].strip().upper()
        if codice:
            out.add(codice)
    return out


def paese_nelle_offerte(paese_pdl: Any, paesi_offerte: Any) -> bool | None:
    """True/False se il paese PDL e' fra i paesi delle offerte; None se manca
    il paese PDL o il Golden non ha offerte con paese (niente evidenza)."""
    pp = str(paese_pdl or "").strip().upper()
    if not pp:
        return None
    insieme = _insieme_paesi_offerte(paesi_offerte)
    if not insieme:
        return None
    return pp in insieme


def _paese_nelle_offerte_udf(paese_pdl: Any, paesi_offerte: Any) -> bool | None:
    return paese_nelle_offerte(paese_pdl, paesi_offerte)


def paese_pdl_fuori_dalle_offerte(paese_pdl: Any, paesi_offerte: Any,
                                  controprova: Any = None) -> bool:
    """Guardia 8: paese PDL valorizzato, Golden con offerte geolocalizzate,
    paese PDL assente da tutte le offerte e nessuna contro-prova forte."""
    dentro = paese_nelle_offerte(paese_pdl, paesi_offerte)
    if dentro is None:
        return False
    return not dentro and not bool(controprova)


def _paese_fuori_offerte_udf(paese_pdl: Any, paesi_offerte: Any,
                             controprova: Any) -> bool:
    return paese_pdl_fuori_dalle_offerte(paese_pdl, paesi_offerte, controprova)


def fascia_idx(fascia: Any) -> int | None:
    """Indice 0..7 della fascia sulle 8 fasce standard di
    `aziende_dettagli.FASCE` (accetta anche un numero di dipendenti)."""
    if fascia is None:
        return None
    s = str(fascia).strip()
    if s in _SCAGLIONI_FASCIA:
        return _SCAGLIONI_FASCIA[s]
    try:
        n = int(float(s))
    except (TypeError, ValueError):
        return None
    for i, (a, b, _et) in enumerate(FASCE):
        if a <= n <= b:
            return i
    return None


def distanza_fasce(fascia_a: Any, fascia_b: Any) -> int | None:
    ia, ib = fascia_idx(fascia_a), fascia_idx(fascia_b)
    return abs(ia - ib) if (ia is not None and ib is not None) else None


def fascia_pdl_da_escludere(fascia_golden: Any, fascia_pdl: Any) -> bool:
    """True quando la fascia PDL e' piu' PICCOLA di >= 2 scaglioni rispetto
    alla fascia Golden non-PDL (scheda di sede locale: non deve abbassare la
    fascia del gruppo anche quando l'abbinamento viene ammesso)."""
    ig, ip = fascia_idx(fascia_golden), fascia_idx(fascia_pdl)
    return ig is not None and ip is not None and (ig - ip) >= 2


def _escludi_fascia_pdl_udf(fascia_golden: Any, fascia_pdl: Any) -> bool:
    return fascia_pdl_da_escludere(fascia_golden, fascia_pdl)


def scheda_sospetta_fascia(fascia_golden: Any, fonte_golden: Any,
                           fascia_pdl: Any, controprova: Any = None,
                           paese_in_offerte: Any = False) -> bool:
    """Guardia 9 (ammorbidita 13/12, opzione 1): fascia PDL a >= 2 scaglioni
    da una fascia Golden da fonte NON-PDL (dichiarato, sito, registro,
    Wikidata, INSEE — come nel B2). Non scatta se c'e' una contro-prova
    forte di identita' OPPURE se la fascia Golden viene solo dal dichiarato
    ATS ('dichiarato', self_declared) e il paese PDL sta nei paesi delle
    offerte. Una fonte che contiene 'pdl' non e' un'ancora pre-PDL valida."""
    fonte = str(fonte_golden or "").strip().casefold()
    if not fonte or "pdl" in fonte:
        return False
    dist = distanza_fasce(fascia_golden, fascia_pdl)
    if dist is None or dist < 2:
        return False
    if controprova:
        return False
    return not (fonte == FONTE_FASCIA_DICHIARATO and bool(paese_in_offerte))


def _scheda_sospetta_fascia_udf(fascia_golden: Any, fonte_golden: Any,
                                fascia_pdl: Any, controprova: Any,
                                paese_in_offerte: Any) -> bool:
    return scheda_sospetta_fascia(fascia_golden, fonte_golden, fascia_pdl,
                                  controprova, paese_in_offerte)


# ── snapshot: UNICA transazione read-only verso Postgres ─────────────
_COPY_PDL_GOLDEN = """
COPY (
  SELECT golden_id::text, canonical_key, entity_kind, trade_name, legal_name,
         primary_domain, hq_country, hq_region, hq_city, lei,
         lineage->'lei'->>'source' AS lei_source,
         registry_country, registry_id, founded_date::text,
         industry, size_range, linkedin_url,
         lineage->'linkedin_url'->>'source' AS linkedin_url_source,
         lineage->'industry'->>'source' AS industry_source,
         lineage->'hq_country'->>'source' AS hq_country_source,
         lineage->'hq_city'->>'source' AS hq_city_source,
         lineage->'size_range'->>'source' AS size_range_source,
         ats.industry_ats, ats.linkedin_url_ats,
         fascia_np.size_range_non_pdl, fascia_np.size_fonte_non_pdl
    FROM companies_golden g
    LEFT JOIN LATERAL (
      SELECT COALESCE(a.industry_reg, a.industry, a.industry_site,
                      a.industry_mix) AS industry_ats,
             a.pdl_linkedin_url AS linkedin_url_ats
        FROM company_entity_members m
        JOIN ats_companies a ON a.id = m.ats_company_id
       WHERE m.golden_id = g.golden_id AND m.link_status = 'active'
       ORDER BY a.job_count DESC NULLS LAST, a.platform_id, a.slug
       LIMIT 1
    ) ats ON true
    LEFT JOIN LATERAL (
      SELECT d.size_range AS size_range_non_pdl,
             d.size_da AS size_fonte_non_pdl
        FROM company_entity_members m
        JOIN ats_companies a ON a.id = m.ats_company_id
        JOIN aziende_dettagli d ON d.company_id = m.ats_company_id
       WHERE m.golden_id = g.golden_id AND m.link_status = 'active'
         AND d.size_range IS NOT NULL AND trim(d.size_range) <> ''
         AND d.size_da IS NOT NULL AND trim(d.size_da) <> ''
         AND position('pdl' in lower(d.size_da)) = 0
       ORDER BY a.job_count DESC NULLS LAST, a.platform_id, a.slug
       LIMIT 1
    ) fascia_np ON true
   WHERE g.status = 'active' AND g.merged_into IS NULL
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""

_COPY_PDL_DOMINI_MEMBRI = """
COPY (
  SELECT m.golden_id::text, a.site_domain AS dominio
    FROM company_entity_members m JOIN ats_companies a ON a.id = m.ats_company_id
   WHERE m.link_status = 'active' AND a.site_domain IS NOT NULL
     AND trim(a.site_domain) <> ''
  UNION
  SELECT m.golden_id::text, a.logo_domain
    FROM company_entity_members m JOIN ats_companies a ON a.id = m.ats_company_id
   WHERE m.link_status = 'active' AND a.logo_domain IS NOT NULL
     AND trim(a.logo_domain) <> ''
  UNION
  SELECT m.golden_id::text, d.domain
    FROM company_entity_members m JOIN company_domains d ON d.id = m.domain_id
   WHERE m.link_status = 'active' AND d.domain IS NOT NULL
     AND trim(d.domain) <> ''
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""

_COPY_PDL_AZIENDE = """
COPY (
  SELECT dominio, pdl_id, nome, fondata, fascia, localita, regione, paese,
         paese_nome, settore, linkedin_url, fonte, aggiornato::text
    FROM aziende_pdl
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""

# Stessa fonte dell'analisi «paese PDL non fra i paesi delle offerte» della
# prova 3 (analisi_pdl_secco3_20261213._COPY_SEDI_OFFERTE + _sedi_golden):
# ats_jobs.country grezzo (maiuscolo, trim) delle offerte attive dei tenant
# membri attivi, aggregato per (golden_id, paese).
_COPY_PDL_OFFERTE_PAESE = """
COPY (
  SELECT m.golden_id::text, upper(btrim(j.country)) AS paese, count(*) AS n_offerte
    FROM company_entity_members m
    JOIN companies_golden g ON g.golden_id = m.golden_id
    JOIN ats_companies a ON a.id = m.ats_company_id
    JOIN ats_jobs j ON j.platform_id = a.platform_id AND j.slug = a.slug
   WHERE m.link_status = 'active'
     AND g.status = 'active' AND g.merged_into IS NULL
     AND g.entity_kind = 'company'
     AND j.expired_at IS NULL
     AND j.country IS NOT NULL AND btrim(j.country) <> ''
   GROUP BY 1, 2
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""

# LinkedIn dei tenant membri attivi: `ats_companies` ha SOLO
# `pdl_linkedin_url` (popolato da PDL). Serve a riconoscere quando il
# LinkedIn del Golden con fonte 'ats' e' lo specchio del dato PDL.
_COPY_PDL_LINKEDIN_MEMBRI = """
COPY (
  SELECT DISTINCT m.golden_id::text, a.pdl_linkedin_url AS linkedin_url
    FROM company_entity_members m
    JOIN ats_companies a ON a.id = m.ats_company_id
   WHERE m.link_status = 'active'
     AND a.pdl_linkedin_url IS NOT NULL AND btrim(a.pdl_linkedin_url) <> ''
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""


def estrai_snapshot(workdir: Path, dsn: str) -> dict:
    """Golden + domini membri + aziende_pdl + offerte/LinkedIn membri in
    UNA transazione read-only: nessun lock resta aperto, nessuna scrittura
    possibile."""
    out = workdir / "snapshot"
    out.mkdir(parents=True, exist_ok=True)
    conteggi = {}
    opzioni = "-c default_transaction_read_only=on -c statement_timeout=90000"
    with psycopg.connect(dsn, autocommit=False, options=opzioni) as con:
        with con.cursor() as cur:
            for nome, sql in (("golden", _COPY_PDL_GOLDEN),
                              ("domini_membri", _COPY_PDL_DOMINI_MEMBRI),
                              ("aziende_pdl", _COPY_PDL_AZIENDE),
                              ("offerte_paesi", _COPY_PDL_OFFERTE_PAESE),
                              ("linkedin_membri_pdl", _COPY_PDL_LINKEDIN_MEMBRI)):
                percorso = out / f"{nome}.csv"
                with cur.copy(sql) as copia, open(percorso, "wb") as f:
                    f.writelines(copia)
                with open(percorso, "rb") as f:
                    conteggi[nome] = max(sum(1 for _ in f) - 1, 0)
        con.rollback()  # era tutto SELECT: si chiude senza scrivere nulla
    log.info("snapshot pdl: %s", conteggi)
    return conteggi


def _apri_duckdb(workdir: Path) -> duckdb.DuckDBPyConnection:
    (workdir / "duckdb-tmp").mkdir(parents=True, exist_ok=True)
    config = {**gleif_bulk.DUCKDB_CONFIG,
              "temp_directory": str(workdir / "duckdb-tmp")}
    con = duckdb.connect(str(workdir / "pdl.duckdb"), config=config)
    udf = (
        ("nivult_company_domain", normalize_company_domain, [str], str),
        ("nivult_pdl_piattaforma", dominio_piattaforma, [str], bool),
        ("nivult_pdl_gia_registrato", golden_gia_registrato, [str] * 5, bool),
        ("nivult_pdl_ente_pubblico", gleif_merge._dominio_ente_pubblico, [str], bool),
        ("nivult_pdl_corrobora", dominio_corrobora_nome_pdl, [str] * 2, bool),
        ("nivult_pdl_nome_combacia", _nome_combacia_3, [str] * 3, bool),
        ("nivult_pdl_monoparola", nome_monoparola, [str], bool),
        ("nivult_pdl_cctld_paese", cctld_paese, [str], str),
        # decisione 3 (12/12/2026): varianti con il confronto esteso sulle
        # forme normalizzate, attive SOLO quando il dominio eTLD+1 coincide
        # gia' esattamente (flag dominio_esatto di _base)
        ("nivult_pdl_nome_combacia_esteso", _nome_combacia_esteso_udf,
         [str] * 3 + [bool, str], bool),
        ("nivult_pdl_gia_registrato_esteso", _gia_registrato_esteso_udf,
         [str] * 5 + [bool, str], bool),
        ("nivult_pdl_corrobora_esteso", _corrobora_esteso_udf,
         [str] * 4 + [bool], bool),
        # guardie anti-conflitto «dominio passato di mano» (decisione 2)
        ("nivult_pdl_linkedin_discorde", _linkedin_discorde_udf,
         [str] * 3, bool),
        ("nivult_pdl_settore_incompatibile", _settore_incompatibile_udf,
         [str, str, str, bool, bool], bool),
        ("nivult_pdl_fascia_idx", fascia_idx, [str], int),
        ("nivult_pdl_norm_linkedin", norma_linkedin_chiave, [str], str),
        ("nivult_pdl_controprova", _controprova_udf, [str] * 9 + [bool], str),
        ("nivult_pdl_paese_nelle_offerte", _paese_nelle_offerte_udf,
         [str, str], bool),
        ("nivult_pdl_paese_fuori_offerte", _paese_fuori_offerte_udf,
         [str, str, str], bool),
        ("nivult_pdl_escludi_fascia_pdl", _escludi_fascia_pdl_udf,
         [str, str], bool),
        ("nivult_pdl_scheda_sospetta_fascia", _scheda_sospetta_fascia_udf,
         [str, str, str, str, bool], bool),
    )
    for nome, funzione, params, ritorno in udf:
        con.create_function(nome, funzione, parameters=params,
                            return_type=ritorno, null_handling="SPECIAL")
    return con


def staging(workdir: Path, dsn: str, refresh: bool = False) -> dict:
    inizio = time.perf_counter()
    snap = workdir / "snapshot"
    if refresh or not (snap / "golden.csv").exists():
        conteggi = estrai_snapshot(workdir, dsn)
    else:
        log.info("staging: snapshot gia' presente, riuso i CSV")
        conteggi = {}
    con = _apri_duckdb(workdir)
    try:
        s = workdir / "snapshot"
        con.execute(f"CREATE OR REPLACE TABLE golden_snapshot AS "
                    f"SELECT * FROM read_csv('{s / 'golden.csv'}', header=true, all_varchar=true)")
        con.execute(f"CREATE OR REPLACE TABLE aziende_pdl AS "
                    f"SELECT * FROM read_csv('{s / 'aziende_pdl.csv'}', header=true, all_varchar=true)")
        con.execute(f"CREATE OR REPLACE TABLE domini_membri AS "
                    f"SELECT * FROM read_csv('{s / 'domini_membri.csv'}', header=true, all_varchar=true)")
        con.execute(f"CREATE OR REPLACE TABLE offerte_paesi AS "
                    f"SELECT * FROM read_csv('{s / 'offerte_paesi.csv'}', header=true, all_varchar=true)")
        con.execute(f"CREATE OR REPLACE TABLE linkedin_membri_pdl AS "
                    f"SELECT * FROM read_csv('{s / 'linkedin_membri_pdl.csv'}', header=true, all_varchar=true)")
        conteggi_db = {
            t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("golden_snapshot", "aziende_pdl", "domini_membri",
                      "offerte_paesi", "linkedin_membri_pdl")}
    finally:
        con.close()
    stats = {"snapshot": conteggi, "duckdb": conteggi_db,
             "secondi": round(time.perf_counter() - inizio, 1)}
    log.info("staging pdl: %s", stats)
    return stats


# ── match (SQL puro, guardie come UDF; una sola passata, niente drift
# fra scarti e accettati: status e motivo nascono dallo stesso CASE) ──
# La join golden×aziende_pdl e' SOLO su uguaglianza di dominio, ma la forma
# con OR sulla UDF Python `nivult_company_domain` spingeva DuckDB verso un
# BLOCKWISE_NL_JOIN (222.913 × 292.616 coppie con la UDF rivalutata nel
# loop: ~1.100 ore stimate, misurato 12/12/2026). I domini normalizzati si
# precomputano UNA volta in colonne (_p_dom, _g_cand) e la join diventa la
# UNION ALL delle due hash join: ramo eTLD+1 non nullo su entrambi i lati,
# ramo entrambi-null su dominio grezzo minuscolo. L'equivalenza riga per
# riga con la forma a OR e' un invariante del banco (test_pdl_merge.py,
# EXCEPT ALL bidirezionale = 0); _dg resta raggruppato su dom_norm quindi
# il join con _dg non puo' moltiplicare righe (niente fan-out).
_SQL_MATCH_PDL = [
    # uso del dominio fra TUTTI i golden company: un dominio su piu' golden
    # e' conflitto anche quando il match PDL tocca un golden solo. I domini
    # che domain_guard non normalizza rientrano grezzi: non possono fare
    # match, ma restano visibili fra gli scarti (denylist/guardie).
    """CREATE OR REPLACE TEMP TABLE _dg AS
       SELECT coalesce(nivult_company_domain(primary_domain),
                       lower(trim(primary_domain))) AS dom_norm,
              count(*) AS n_golden
         FROM golden_snapshot
        WHERE entity_kind = 'company'
          AND primary_domain IS NOT NULL AND primary_domain <> ''
        GROUP BY 1""",
    """CREATE OR REPLACE TEMP TABLE _p_dom AS
       SELECT p.*, nivult_company_domain(dominio) AS p_norm
         FROM aziende_pdl p""",
    """CREATE OR REPLACE TEMP TABLE _off_golden AS
       SELECT golden_id,
              string_agg(paese, ',' ORDER BY paese) AS paesi_offerte,
              string_agg(paese || ':' || n_offerte, ', '
                         ORDER BY n_offerte DESC, paese) AS offerte_paesi_conteggi,
              sum(n_offerte) AS n_offerte_con_paese
         FROM (SELECT golden_id, upper(trim(paese)) AS paese,
                      sum(try_cast(n_offerte AS INTEGER)) AS n_offerte
                 FROM offerte_paesi
                WHERE paese IS NOT NULL AND trim(paese) <> ''
                GROUP BY 1, 2)
        GROUP BY 1""",
    """CREATE OR REPLACE TEMP TABLE _li_pdl_norm AS
       SELECT DISTINCT golden_id, nivult_pdl_norm_linkedin(linkedin_url) AS li_norm
         FROM linkedin_membri_pdl
        WHERE nivult_pdl_norm_linkedin(linkedin_url) IS NOT NULL""",
    """CREATE OR REPLACE TEMP TABLE _g_cand AS
       SELECT g.*, nivult_company_domain(primary_domain) AS g_norm,
              -- ancore anti-contaminazione (decisione 2): il valore di
              -- registro/sito/ATS del tenant batte il valore gia' scritto
              -- da PDL (il flusso live puo' aver gia' contaminato il
              -- Golden: e' il caso addup.com, industry 'financial services'
              -- con fonte 'pdl' mentre il tenant ATS dice 'engineering,
              -- technical studies')
              CASE WHEN g.linkedin_url_source IS NOT NULL
                    AND g.linkedin_url_source <> 'pdl'
                   THEN g.linkedin_url ELSE g.linkedin_url_ats END
                AS li_golden_migliore,
              CASE WHEN g.linkedin_url_source IS NOT NULL
                    AND g.linkedin_url_source <> 'pdl'
                   THEN g.linkedin_url_source ELSE 'ats' END
                AS li_fonte_migliore,
              CASE WHEN g.industry_source IS NOT NULL
                    AND g.industry_source <> 'pdl'
                   THEN g.industry ELSE g.industry_ats END
                AS settore_golden_migliore,
              CASE WHEN g.industry_source IS NOT NULL
                    AND g.industry_source <> 'pdl'
                   THEN g.industry_source ELSE 'ats' END
                AS settore_fonte_migliore,
              -- ancora PRE-PDL della fascia dipendenti (guardia 8): mai
              -- una size_range che il Golden ha ricevuto da PDL stesso
              CASE WHEN g.size_range_source IS NOT NULL
                    AND position('pdl' in lower(g.size_range_source)) = 0
                    AND g.size_range IS NOT NULL AND trim(g.size_range) <> ''
                   THEN g.size_range ELSE g.size_range_non_pdl END
                AS fascia_golden_migliore,
              CASE WHEN g.size_range_source IS NOT NULL
                    AND position('pdl' in lower(g.size_range_source)) = 0
                    AND g.size_range IS NOT NULL AND trim(g.size_range) <> ''
                   THEN g.size_range_source ELSE g.size_fonte_non_pdl END
                AS fascia_fonte_migliore,
              -- anti-circolarita' LinkedIn (contro-prova ii): 'ats' su
              -- companies_golden e' lo specchio di pdl_linkedin_url, sia
              -- quando il Golden ha gia' il valore 'ats' sia quando
              -- li_golden_migliore ripiega su linkedin_url_ats
              (EXISTS (SELECT 1 FROM _li_pdl_norm lp
                        WHERE lp.golden_id = g.golden_id
                          AND lp.li_norm = nivult_pdl_norm_linkedin(
                              CASE WHEN g.linkedin_url_source IS NOT NULL
                                        AND g.linkedin_url_source <> 'pdl'
                                   THEN g.linkedin_url ELSE g.linkedin_url_ats END))
              ) AS li_specchio_pdl
         FROM golden_snapshot g
        WHERE g.entity_kind = 'company'
          AND g.primary_domain IS NOT NULL AND g.primary_domain <> ''""",
    """CREATE OR REPLACE TEMP TABLE _base AS
       SELECT g.golden_id, g.canonical_key, g.trade_name, g.legal_name,
              g.primary_domain, g.hq_country, g.hq_city, g.hq_region,
              g.registry_country, g.registry_id, g.founded_date,
              g.industry, g.size_range, g.linkedin_url,
              g.lei, g.lei_source, g.li_specchio_pdl,
              o.paesi_offerte, o.offerte_paesi_conteggi,
              coalesce(o.n_offerte_con_paese, 0) AS n_offerte_con_paese,
              g.linkedin_url_source, g.industry_source,
              g.li_golden_migliore, g.li_fonte_migliore,
              g.settore_golden_migliore, g.settore_fonte_migliore,
              g.hq_country_source, g.hq_city_source, g.size_range_source,
              g.fascia_golden_migliore, g.fascia_fonte_migliore,
              p.dominio, p.pdl_id, p.nome, p.fondata, p.fascia, p.localita,
              p.regione, p.paese, p.settore, p.linkedin_url AS pdl_linkedin_url,
              p.fonte AS pdl_fonte,
              g.g_norm AS dom_norm,
              (g.g_norm IS NOT NULL) AS dominio_esatto,
              d.n_golden AS n_golden_dominio
         FROM _g_cand g
         JOIN _p_dom p ON g.g_norm IS NOT NULL AND p.p_norm = g.g_norm
         JOIN _dg d ON d.dom_norm = g.g_norm
         LEFT JOIN _off_golden o ON o.golden_id = g.golden_id
       UNION ALL
       SELECT g.golden_id, g.canonical_key, g.trade_name, g.legal_name,
              g.primary_domain, g.hq_country, g.hq_city, g.hq_region,
              g.registry_country, g.registry_id, g.founded_date,
              g.industry, g.size_range, g.linkedin_url,
              g.lei, g.lei_source, g.li_specchio_pdl,
              o.paesi_offerte, o.offerte_paesi_conteggi,
              coalesce(o.n_offerte_con_paese, 0) AS n_offerte_con_paese,
              g.linkedin_url_source, g.industry_source,
              g.li_golden_migliore, g.li_fonte_migliore,
              g.settore_golden_migliore, g.settore_fonte_migliore,
              g.hq_country_source, g.hq_city_source, g.size_range_source,
              g.fascia_golden_migliore, g.fascia_fonte_migliore,
              p.dominio, p.pdl_id, p.nome, p.fondata, p.fascia, p.localita,
              p.regione, p.paese, p.settore, p.linkedin_url AS pdl_linkedin_url,
              p.fonte AS pdl_fonte,
              lower(trim(g.primary_domain)) AS dom_norm,
              (g.g_norm IS NOT NULL) AS dominio_esatto,
              d.n_golden AS n_golden_dominio
         FROM _g_cand g
         JOIN _p_dom p ON g.g_norm IS NULL AND p.p_norm IS NULL
                      AND lower(trim(p.dominio)) = lower(trim(g.primary_domain))
         JOIN _dg d ON d.dom_norm = lower(trim(g.primary_domain))
         LEFT JOIN _off_golden o ON o.golden_id = g.golden_id""",
    """CREATE OR REPLACE TEMP TABLE _arricchito AS
       SELECT b.*,
              nivult_pdl_controprova(
                  b.paese, b.hq_country, b.hq_country_source, b.registry_id,
                  b.lei, b.lei_source, b.li_golden_migliore, b.li_fonte_migliore,
                  b.pdl_linkedin_url, b.li_specchio_pdl) AS controprova,
              nivult_pdl_paese_nelle_offerte(b.paese, b.paesi_offerte)
                  AS paese_in_offerte,
              nivult_pdl_escludi_fascia_pdl(b.fascia_golden_migliore, b.fascia)
                  AS fascia_pdl_esclusa_flag
         FROM _base b""",
    """CREATE OR REPLACE TABLE pdl_match_candidates AS
       SELECT golden_id, canonical_key, trade_name, legal_name, primary_domain,
              hq_country, hq_city, hq_region, registry_country, registry_id,
              founded_date, industry, size_range, linkedin_url,
              dominio, pdl_id, nome, fondata,
              CASE WHEN fascia_pdl_esclusa_flag THEN NULL ELSE fascia END
                   AS fascia,
              localita, regione, paese, settore,
              CASE WHEN linkedin_discorde_flag THEN NULL ELSE pdl_linkedin_url END
                   AS pdl_linkedin_url,
              pdl_fonte, dom_norm, n_golden_dominio, dominio_esatto,
              linkedin_url_source, industry_source, linkedin_discorde_flag,
              li_golden_migliore, settore_golden_migliore,
              fascia_golden_migliore, fascia_fonte_migliore,
              lei, lei_source, paesi_offerte, offerte_paesi_conteggi,
              n_offerte_con_paese, paese_in_offerte,
              controprova AS controprova_identita, fascia_pdl_esclusa_flag,
              CASE WHEN n_golden_dominio > 1 THEN 'conflitto_n1'
                   WHEN motivo_scarto IS NOT NULL THEN 'scartato'
                   ELSE 'accettato' END AS status,
              CASE WHEN n_golden_dominio > 1 THEN 'dominio_su_piu_golden'
                   ELSE coalesce(motivo_scarto, marca_senza_paese) END AS motivo,
              CASE WHEN n_golden_dominio > 1 OR motivo_scarto IS NOT NULL THEN 0.0
                   ELSE 1.0 END AS confidence,
              json_object(
                  'nome_pdl', nome, 'paese_pdl', paese, 'paese_golden', hq_country,
                  'paese_mancante_golden', hq_country IS NULL,
                  'n_golden_dominio', n_golden_dominio,
                  'motivo', CASE WHEN n_golden_dominio > 1
                                 THEN 'dominio_su_piu_golden'
                                 ELSE coalesce(motivo_scarto, marca_senza_paese) END,
                  'senza_paese_dominio_nome',
                  marca_senza_paese IS NOT NULL AND motivo_scarto IS NULL,
                  'dominio', dominio, 'pdl_id', pdl_id, 'fonte', pdl_fonte,
                  'linkedin_discorde', linkedin_discorde_flag,
                  'guardie', json_object(
                      'piattaforma', nivult_pdl_piattaforma(dom_norm),
                      'gia_registrato', nivult_pdl_gia_registrato_esteso(
                          registry_country, registry_id, nome, trade_name, legal_name,
                          dominio_esatto, dom_norm),
                      'ente_pubblico', nivult_pdl_ente_pubblico(dom_norm),
                      'dominio_corrobora', nivult_pdl_corrobora_esteso(
                          dom_norm, nome, trade_name, legal_name, dominio_esatto),
                      'nome_combacia', nivult_pdl_nome_combacia_esteso(
                          nome, trade_name, legal_name, dominio_esatto, dom_norm),
                      'dominio_esatto', dominio_esatto),
                  'paesi_offerte', paesi_offerte,
                  'offerte_paesi_conteggi', offerte_paesi_conteggi,
                  'n_offerte_con_paese', n_offerte_con_paese,
                  'golden_senza_offerte_con_paese', n_offerte_con_paese = 0,
                  'paese_pdl_in_offerte', paese_in_offerte,
                  'controprova_identita', controprova,
                  'paese_pdl_fuori_dalle_offerte',
                  nivult_pdl_paese_fuori_offerte(paese, paesi_offerte, controprova),
                  'scheda_sospetta_fascia', nivult_pdl_scheda_sospetta_fascia(
                      fascia_golden_migliore, fascia_fonte_migliore, fascia,
                      controprova, paese_in_offerte),
                  'fascia_golden_non_pdl', fascia_golden_migliore,
                  'fonte_fascia_golden_non_pdl', fascia_fonte_migliore,
                  'distanza_fascia_scaglioni',
                  nivult_pdl_fascia_idx(fascia) - nivult_pdl_fascia_idx(fascia_golden_migliore),
                  'fascia_pdl_esclusa', fascia_pdl_esclusa_flag,
                  'fascia_pdl_originale', fascia,
                  'ammorbidimento_fascia',
                  CASE WHEN fascia_pdl_esclusa_flag
                        AND NOT nivult_pdl_scheda_sospetta_fascia(
                            fascia_golden_migliore, fascia_fonte_migliore, fascia,
                            controprova, paese_in_offerte)
                       THEN CASE WHEN controprova IS NOT NULL THEN 'controprova_identita'
                                 ELSE 'dichiarato_e_paese_in_offerte' END
                  END
              ) AS evidence
         FROM (
           SELECT b.*,
                  CASE
                    WHEN nivult_pdl_piattaforma(dom_norm) THEN 'dominio_condiviso'
                    WHEN nivult_pdl_gia_registrato_esteso(registry_country, registry_id,
                                                          nome, trade_name, legal_name,
                                                          dominio_esatto, dom_norm)
                         THEN 'golden_gia_registrato'
                    WHEN hq_country IS NOT NULL AND paese IS NOT NULL
                         AND upper(trim(hq_country)) <> upper(trim(paese))
                         THEN 'paese_non_coincide'
                    WHEN nivult_pdl_ente_pubblico(dom_norm)
                      OR EXISTS (SELECT 1 FROM domini_membri dm
                                  WHERE dm.golden_id = b.golden_id
                                    AND nivult_pdl_ente_pubblico(dm.dominio))
                         THEN 'entita_non_ordinaria'
                    WHEN NOT nivult_pdl_corrobora_esteso(dom_norm, nome, trade_name,
                                                         legal_name, dominio_esatto)
                         THEN 'dominio_non_corrobora'
                    WHEN (trade_name IS NOT NULL OR legal_name IS NOT NULL)
                         AND NOT nivult_pdl_nome_combacia_esteso(
                                 nome, trade_name, legal_name, dominio_esatto, dom_norm)
                         THEN 'nome_attuale_non_corrobora'
                    WHEN nivult_pdl_settore_incompatibile(
                             settore_golden_migliore, settore_fonte_migliore, settore,
                             (hq_country IS NOT NULL AND paese IS NOT NULL
                              AND upper(trim(hq_country)) <> upper(trim(paese))),
                             nivult_pdl_linkedin_discorde(
                                 li_golden_migliore, li_fonte_migliore, pdl_linkedin_url))
                         THEN 'settore_incompatibile'
                    WHEN nivult_pdl_paese_fuori_offerte(
                             paese, paesi_offerte, controprova)
                         THEN 'paese_pdl_fuori_dalle_offerte'
                    WHEN nivult_pdl_scheda_sospetta_fascia(
                             fascia_golden_migliore, fascia_fonte_migliore, fascia,
                             controprova, paese_in_offerte)
                         THEN 'scheda_sospetta_fascia'
                  END AS motivo_scarto,
                  -- conflitto LinkedIn col Golden (fonte migliore): non e'
                  -- uno scarto — il record resta ammesso ma il campo
                  -- LinkedIn di PDL si esclude (variante prudente della
                  -- decisione 2: nel mini-campione ~85-90% dei conflitti
                  -- erano la STESSA azienda, mai buttare il record intero)
                  nivult_pdl_linkedin_discorde(
                      li_golden_migliore, li_fonte_migliore, pdl_linkedin_url
                  ) AS linkedin_discorde_flag,
                  -- Golden senza paese: contrassegno sull'accettato, NON uno
                  -- scarto (ci arrivano solo i match che hanno gia' passato
                  -- tutte le guardie, dominio-nome compreso).
                  CASE WHEN hq_country IS NULL OR trim(hq_country) = ''
                       THEN 'senza_paese_dominio_nome' END AS marca_senza_paese
             FROM _arricchito b
         ) scarti""",
]


_SQL_ESCLUSIONI_PUNTUALI = """
    UPDATE pdl_match_candidates
       SET status = 'scartato', motivo = 'esclusione_puntuale', confidence = 0.0,
           fascia = NULL, pdl_linkedin_url = NULL,
           evidence = json_merge_patch(evidence, json_object(
               'esclusione_puntuale', true,
               'motivo_esclusione', (
                   SELECT e.motivo FROM _pdl_esclusioni e
                    WHERE (e.dominio IS NULL OR e.dominio = pdl_match_candidates.dom_norm)
                      AND (e.golden_id IS NULL OR e.golden_id = pdl_match_candidates.golden_id)
                      AND (e.pdl_id IS NULL OR e.pdl_id = pdl_match_candidates.pdl_id)
                    LIMIT 1
               )
           ))
     WHERE EXISTS (
         SELECT 1 FROM _pdl_esclusioni e
          WHERE (e.dominio IS NULL OR e.dominio = pdl_match_candidates.dom_norm)
            AND (e.golden_id IS NULL OR e.golden_id = pdl_match_candidates.golden_id)
            AND (e.pdl_id IS NULL OR e.pdl_id = pdl_match_candidates.pdl_id)
     )
"""


def esegui_match(con: duckdb.DuckDBPyConnection, *, esclusioni=None) -> dict:
    lista_escl = list(esclusioni) if esclusioni is not None else carica_esclusioni()
    con.execute("""
        CREATE OR REPLACE TEMP TABLE _pdl_esclusioni (
          dominio VARCHAR, golden_id VARCHAR, pdl_id VARCHAR, motivo VARCHAR
        )
    """)
    if lista_escl:
        con.executemany(
            "INSERT INTO _pdl_esclusioni VALUES (?, ?, ?, ?)",
            [(e.get("dominio"), e.get("golden_id"), e.get("pdl_id"), e.get("motivo"))
             for e in lista_escl],
        )
    for sql in _SQL_MATCH_PDL:
        con.execute(sql)
    con.execute(_SQL_ESCLUSIONI_PUNTUALI)
    righe = con.execute(
        "SELECT status, coalesce(motivo, '-'), count(*) FROM pdl_match_candidates "
        "GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
    return {f"{s}/{m}": n for s, m, n in righe}


def match(workdir: Path) -> dict:
    inizio = time.perf_counter()
    con = _apri_duckdb(workdir)
    try:
        conteggi = esegui_match(con)
    finally:
        con.close()
    log.info("match pdl: %s (%ss)", conteggi,
             round(time.perf_counter() - inizio, 1))
    return conteggi


# ── report ───────────────────────────────────────────────────────────
_TLD_GENERICI = frozenset({
    "com", "org", "net", "io", "co", "ai", "app", "inc", "dev", "xyz", "biz",
    "info", "jobs", "careers",
})


def report(workdir: Path) -> dict:
    inizio = time.perf_counter()
    con = _apri_duckdb(workdir)
    try:
        base = {
            "golden_attivi": con.execute(
                "SELECT count(*) FROM golden_snapshot").fetchone()[0],
            "golden_company": con.execute(
                "SELECT count(*) FROM golden_snapshot WHERE entity_kind = 'company'"
            ).fetchone()[0],
            "aziende_pdl_righe": con.execute(
                "SELECT count(*) FROM aziende_pdl").fetchone()[0],
            "golden_con_dominio_pdl": con.execute(
                "SELECT count(DISTINCT golden_id) FROM pdl_match_candidates"
            ).fetchone()[0],
        }
        per_status = {f"{s}/{m}": n for s, m, n in con.execute(
            "SELECT status, coalesce(motivo, '-'), count(*) FROM pdl_match_candidates "
            "GROUP BY 1, 2 ORDER BY 1, 2").fetchall()}
        cop = con.execute("""
            SELECT count(*),
              count(*) FILTER (fascia IS NOT NULL AND (size_range IS NULL OR trim(size_range) = '')),
              count(*) FILTER (fondata IS NOT NULL AND founded_date IS NULL),
              count(*) FILTER (fondata IS NOT NULL AND founded_date IS NOT NULL
                               AND try_cast(split_part(founded_date, '-', 1) AS INTEGER) <> try_cast(fondata AS INTEGER)),
              count(*) FILTER (settore IS NOT NULL AND (industry IS NULL OR trim(industry) = '')),
              count(*) FILTER (pdl_linkedin_url IS NOT NULL AND (linkedin_url IS NULL OR trim(linkedin_url) = '')),
              count(*) FILTER (paese IS NOT NULL AND hq_country IS NULL),
              count(*) FILTER (localita IS NOT NULL AND (hq_city IS NULL OR trim(hq_city) = '')),
              count(*) FILTER (paese IS NOT NULL AND hq_country IS NOT NULL
                               AND upper(trim(hq_country)) <> upper(trim(paese))),
              count(*) FILTER (motivo = 'senza_paese_dominio_nome')
            FROM pdl_match_candidates WHERE status = 'accettato'""").fetchone()
        copertura = dict(zip(
            ("match", "size_range", "fondata", "disaccordo_fondata", "industry",
             "linkedin_url", "hq_country", "hq_city", "disaccordo_paese",
             "senza_paese"),
            cop, strict=True))
        gpf = con.execute("""
            SELECT
              count(*) FILTER (status = 'accettato' AND n_offerte_con_paese = 0),
              count(*) FILTER (n_offerte_con_paese = 0 AND (
                  status = 'accettato'
                  OR motivo IN ('paese_pdl_fuori_dalle_offerte', 'scheda_sospetta_fascia'))),
              count(*) FILTER (status = 'accettato' AND controprova_identita IS NOT NULL),
              count(*) FILTER (status = 'accettato' AND controprova_identita = 'registro_concorde'),
              count(*) FILTER (status = 'accettato' AND controprova_identita = 'linkedin_non_pdl'),
              count(*) FILTER (status = 'accettato' AND controprova_identita = 'hq_country_non_pdl'),
              count(*) FILTER (status = 'accettato' AND fascia_pdl_esclusa_flag),
              count(*) FILTER (status = 'accettato'
                               AND abs(nivult_pdl_fascia_idx(fascia_golden_migliore)
                                       - nivult_pdl_fascia_idx(evidence->>'fascia_pdl_originale')) >= 2)
            FROM pdl_match_candidates""").fetchone()
        guardie_paese_fascia = dict(zip(
            ("ammessi_senza_offerte_con_paese",
             "valutati_dalle_nuove_guardie_senza_offerte_con_paese",
             "ammessi_con_controprova",
             "ammessi_controprova_registro_concorde",
             "ammessi_controprova_linkedin_non_pdl",
             "ammessi_controprova_hq_country_non_pdl",
             "ammessi_con_fascia_pdl_esclusa",
             "ammessi_dist_fascia_ge2"),
            gpf, strict=True))
        campione = _campione(con)
    finally:
        con.close()
    risultato = {
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
        "fonte": FONTE,
        "dataset": aziende_pdl.DATASET,
        "base": base,
        "match": per_status,
        "copertura": copertura,
        "guardie_paese_fascia": guardie_paese_fascia,
        "campione": campione,
        "risorse": {"secondi": round(time.perf_counter() - inizio, 1),
                    "max_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024},
    }
    _scrivi_report(workdir, risultato)
    return risultato


def _tld_sql() -> str:
    return "(" + ", ".join(f"'{t}'" for t in sorted(_TLD_GENERICI)) + ")"


def _campione(con: duckdb.DuckDBPyConnection, n_casuali: int = 30,
              n_rischiosi: int = 20, n_senza_paese: int = 20,
              n_esclusi: int = 5) -> list[dict]:
    """30 accettati casuali (md5 deterministico) + i piu' rischiosi (senza
    paese Golden, nome monoparola, ccTLD dominio != paese PDL) + 20 del
    gruppo a parte 'senza_paese_dominio_nome' (accettati con Golden senza
    paese: dominio e nome coincidono, revisione dedicata) + esclusi per ogni
    motivo. I giudizi si aggiungono a mano in revisione."""
    righe: list[dict] = []

    def aggiungi(rows: list, strato: str) -> None:
        for r in rows:
            (gid, dominio, pdl_id, nome, fondata, fascia, paese_pdl, settore,
             trade, legal, gdom, paese_g, citta_g, stato, motivo) = r
            righe.append({
                "golden_id": gid, "dominio": dominio, "pdl_id": pdl_id,
                "nome_pdl": nome, "fondata": fondata, "fascia": fascia,
                "paese_pdl": paese_pdl, "settore": settore,
                "trade_name": trade, "legal_name": legal,
                "golden_dominio": gdom, "paese_golden": paese_g,
                "citta_golden": citta_g,
                "status": stato, "motivo": motivo, "strato": strato,
                "giudizio": None,
            })

    colonne = """golden_id, dominio, pdl_id, nome, fondata, fascia, paese, settore,
                 trade_name, legal_name, primary_domain, hq_country, hq_city, status, motivo"""
    aggiungi(con.execute(f"""
        SELECT {colonne} FROM pdl_match_candidates
         WHERE status = 'accettato'
         ORDER BY md5(golden_id || dominio) LIMIT {n_casuali}""").fetchall(), "A-casuale")
    aggiungi(con.execute(f"""
        SELECT {colonne} FROM pdl_match_candidates
         WHERE status = 'accettato'
           AND (hq_country IS NULL
                OR nivult_pdl_monoparola(nome)
                OR (length(nivult_pdl_cctld_paese(regexp_extract(dominio, '([a-z]+)$', 1))) = 2
                    AND lower(regexp_extract(dominio, '([a-z]+)$', 1)) NOT IN {_tld_sql()}
                    AND paese IS NOT NULL
                    AND upper(nivult_pdl_cctld_paese(regexp_extract(dominio, '([a-z]+)$', 1)))
                        <> upper(paese)))
         ORDER BY md5(golden_id || dominio || 'rischio') LIMIT {n_rischiosi}""").fetchall(), "B-rischioso")
    aggiungi(con.execute(f"""
        SELECT {colonne} FROM pdl_match_candidates
         WHERE status = 'accettato' AND motivo = 'senza_paese_dominio_nome'
         ORDER BY md5(golden_id || dominio || 'senzapaese') LIMIT {n_senza_paese}""").fetchall(),
        "D-senza_paese")
    for (motivo,) in con.execute(
            "SELECT DISTINCT motivo FROM pdl_match_candidates "
            "WHERE status = 'scartato' AND motivo IS NOT NULL ORDER BY 1").fetchall():
        aggiungi(con.execute(f"""
            SELECT {colonne} FROM pdl_match_candidates
             WHERE status = 'scartato' AND motivo = ?
             ORDER BY md5(golden_id || dominio || 'escluso') LIMIT {n_esclusi}""",
            (motivo,)).fetchall(), f"C-escluso:{motivo}")
    return righe


def _scrivi_report(workdir: Path, r: dict) -> None:
    (workdir / f"{REPORT_NOME}.json").write_text(
        json.dumps(r, indent=1, ensure_ascii=False, default=str))
    base, match, cop = r["base"], r["match"], r["copertura"]
    righe_match = "\n".join(f"| {k} | {v} |" for k, v in sorted(match.items()))
    campione_md = "\n".join(
        "| {strato} | {dominio} | {nome_pdl} | {trade_name} / {legal_name} | "
        "{paese_pdl} / {paese_golden} | {fascia} | {fondata} |".format(**{
            k: (str(v)[:60] if v is not None else "")
            for k, v in x.items() if k in {
                "strato", "dominio", "nome_pdl", "trade_name", "legal_name",
                "paese_pdl", "paese_golden", "fascia", "fondata"}})
        for x in r["campione"])
    md = f"""# Report PDL — match per dominio sui Golden (dry-run)

Generato: {r['generato_at']} — fonte: {r['fonte']}

## 1. Base
- Golden attivi: **{base['golden_attivi']}** (company: **{base['golden_company']}**)
- Righe `aziende_pdl` (dump PDL agganciato ai domini seguiti): **{base['aziende_pdl_righe']}**
- Golden con match candidato per dominio: **{base['golden_con_dominio_pdl']}**

## 2. Match per status/motivo
| status/motivo | n |
|---|---|
{righe_match}

## 3. Copertura sugli accettati
| voce | n |
|---|---|
| match accettati | {cop['match']} |
| size_range oggi NULL (PDL la riempirebbe) | {cop['size_range']} |
| founded_date oggi NULL (PDL la riempirebbe) | {cop['fondata']} |
| disaccordo fondata (anno Golden != PDL) | {cop['disaccordo_fondata']} |
| industry oggi NULL (PDL la riempirebbe) | {cop['industry']} |
| linkedin_url oggi NULL (PDL la riempirebbe) | {cop['linkedin_url']} |
| hq_country oggi NULL (PDL la riempirebbe) | {cop['hq_country']} |
| hq_city oggi NULL (PDL la riempirebbe) | {cop['hq_city']} |
| disaccordo paese Golden!=PDL fra accettati | {cop['disaccordo_paese']} |
| accettati con marca `senza_paese_dominio_nome` (Golden senza paese, dominio+nome ok) | {cop['senza_paese']} |

## 4. Guardie paese-offerte e fascia ammorbidita
```json
{json.dumps(r['guardie_paese_fascia'], indent=1, ensure_ascii=False)}
```

## 5. Risorse
```json
{json.dumps(r['risorse'], indent=1)}
```

## 6. Campione di {len(r['campione'])} righe (selezione deterministica, giudizio in revisione)
| strato | dominio | nome PDL | Golden trade/legal | paese PDL/Golden | fascia | fondata |
|---|---|---|---|---|---|---|
{campione_md}
"""
    (workdir / f"{REPORT_NOME}.md").write_text(md)


# ── esporta accettati ────────────────────────────────────────────────
def esporta_accettati(workdir: Path) -> dict:
    con = _apri_duckdb(workdir)
    percorso = workdir / EXPORT_NOME
    provenienza = {"fonte": FONTE,
                   "dataset": aziende_pdl.DATASET,
                   "esportato_at": dt.datetime.now(dt.UTC).isoformat()}
    viste: set[tuple[str, str]] = set()
    n = 0
    try:
        cur = con.execute("""
            SELECT golden_id, dominio, pdl_id, nome, fondata, fascia, localita,
                   regione, paese, settore, pdl_linkedin_url, pdl_fonte, evidence,
                   trade_name, legal_name, primary_domain, hq_country, founded_date,
                   paesi_offerte, offerte_paesi_conteggi, controprova_identita,
                   paese_in_offerte, fascia_pdl_esclusa_flag
              FROM pdl_match_candidates
             WHERE status = 'accettato'
             ORDER BY golden_id, dominio""")
        with percorso.open("w", encoding="utf-8") as f:
            while True:
                lotti = cur.fetchmany(5000)
                if not lotti:
                    break
                for r in lotti:
                    (golden_id, dominio, pdl_id, nome, fondata, fascia, localita,
                     regione, paese, settore, pdl_linkedin_url, _pdl_fonte, evidence,
                     trade_name, legal_name, primary_domain, hq_country,
                     founded_date, paesi_offerte, offerte_paesi_conteggi,
                     controprova_identita, paese_in_offerte,
                     fascia_pdl_esclusa) = r
                    chiave = (golden_id, dominio)
                    if chiave in viste:
                        raise RuntimeError(f"export non 1:1: coppia duplicata {chiave}")
                    viste.add(chiave)
                    f.write(json.dumps({
                        "golden_id": golden_id, "dominio": dominio, "pdl_id": pdl_id,
                        "pdl": {"nome": nome, "fondata": fondata, "fascia": fascia,
                                "localita": localita, "regione": regione, "paese": paese,
                                "settore": settore, "linkedin_url": pdl_linkedin_url},
                        "golden": {"trade_name": trade_name, "legal_name": legal_name,
                                   "primary_domain": primary_domain,
                                   "hq_country": hq_country,
                                   "founded_date": founded_date},
                        "offerte_paesi": {
                            "paesi": paesi_offerte,
                            "conteggi": offerte_paesi_conteggi,
                            "paese_pdl_in_offerte": paese_in_offerte,
                        },
                        "controprova_identita": controprova_identita,
                        "fascia_pdl_esclusa": fascia_pdl_esclusa,
                        "evidence": json.loads(evidence) if evidence else {},
                        "provenienza": provenienza,
                    }, ensure_ascii=False) + "\n")
                    n += 1
    finally:
        con.close()
    sha256 = hashlib.sha256(percorso.read_bytes()).hexdigest()
    meta = {"righe": n, "file": EXPORT_NOME, "sha256": sha256, "provenienza": provenienza}
    (workdir / "export-accettati-pdl.meta.json").write_text(
        json.dumps(meta, indent=1, ensure_ascii=False))
    log.info("export accettati pdl: %s righe (sha256=%s)", n, sha256)
    return meta


# ── merge: applica / annulla (DRY-RUN di default) ────────────────────
_SQL_TABELLA_MERGE = """
SELECT count(*) FROM information_schema.tables
 WHERE table_schema = 'public' AND table_name = 'pdl_match_candidates'
"""


def _verifica_schema_merge(cur) -> None:
    cur.execute(_SQL_TABELLA_MERGE)
    if cur.fetchone()[0] != 1:
        raise SystemExit(
            "manca la tabella pdl_match_candidates: applicare prima la "
            "migrazione 0136 (`python -m nivult.migrate up --scope ats`)")


_SQL_INSERT_CANDIDATO = """
INSERT INTO pdl_match_candidates (
    golden_id, dominio, pdl_id, nome, status, motivo, confidence,
    fascia_pdl_esclusa, linkedin_escluso, controprova_identita,
    paesi_offerte, hash_piano, evidence, fonte, merge)
VALUES (%(golden_id)s, %(dominio)s, %(pdl_id)s, %(nome)s, %(status)s,
    %(motivo)s, %(confidence)s, %(fascia_pdl_esclusa)s, %(linkedin_escluso)s,
    %(controprova_identita)s, %(paesi_offerte)s, %(hash_piano)s,
    %(evidence)s::jsonb, %(fonte)s, %(merge)s)
ON CONFLICT (golden_id, dominio) DO NOTHING
"""


def _itera_export(percorso: Path):
    with percorso.open(encoding="utf-8") as f:
        for riga in f:
            if riga.strip():
                yield json.loads(riga)


def _riga_candidato(m: dict, *, hash_piano: str | None, esclusioni,
                    conferma: bool = False) -> dict:
    ok, motivo = coppia_ammessa(
        status="accettato", merge=MERGE_MARKER, confidence=1.0,
        dominio=m.get("dominio"), golden_id=m.get("golden_id"),
        pdl_id=m.get("pdl_id"), esclusioni=esclusioni,
    )
    if not ok:
        raise SystemExit(
            f"coppia non ammessa nell'export PDL ({m.get('dominio')} / "
            f"{m.get('golden_id')}): {motivo} — STOP")
    evidence = m.get("evidence") or {}
    offerte = m.get("offerte_paesi") or {}
    gid = uuid.UUID(m["golden_id"]) if conferma else m["golden_id"]
    return {
        "golden_id": gid,
        "dominio": m["dominio"], "pdl_id": m.get("pdl_id"),
        "nome": (m.get("pdl") or {}).get("nome"),
        "status": "accettato", "motivo": None, "confidence": 1.0,
        "fascia_pdl_esclusa": bool(m.get("fascia_pdl_esclusa")),
        "linkedin_escluso": bool(evidence.get("linkedin_discorde")),
        "controprova_identita": m.get("controprova_identita"),
        "paesi_offerte": offerte.get("paesi"),
        "hash_piano": hash_piano,
        "evidence": json.dumps(evidence, ensure_ascii=False),
        "fonte": FONTE, "merge": MERGE_MARKER,
    }


def applica(workdir: Path, dsn: str, *, conferma: bool = False,
            backup_file: str | None = None, export_path: Path | None = None,
            batch_size: int = 5000) -> dict:
    """DRY-RUN di default: valida l'export contro `pdl_esclusioni.json` e conta
    cosa scriverebbe senza toccare il DB. Con --conferma (dopo verifica_backup
    + migrazione 0136) scrive i candidati accettati in pdl_match_candidates in
    UNICA transazione, a blocchi per non tenere l'intero export in RAM."""
    if conferma:
        gleif_merge.verifica_backup(backup_file)
    percorso = export_path or workdir / EXPORT_NOME
    if not percorso.is_file():
        raise SystemExit(f"export non trovato: {percorso} — prima --esporta-accettati")
    esclusioni = carica_esclusioni()
    meta_path = workdir / "export-accettati-pdl.meta.json"
    hash_piano = None
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("file") == percorso.name:
            hash_piano = meta.get("sha256")
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    da_scrivere: dict | None = None
    scritti: dict | None = None
    if not conferma:
        da_scrivere = {"candidati": sum(
            1 for m in _itera_export(percorso)
            if _riga_candidato(m, hash_piano=hash_piano, esclusioni=esclusioni)
        )}
    else:
        with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
                con.cursor() as cur:
            _verifica_schema_merge(cur)
            scritti = {"candidati": 0}
            with con.transaction():
                lotti: list[dict] = []
                for m in _itera_export(percorso):
                    lotti.append(_riga_candidato(
                        m, hash_piano=hash_piano, esclusioni=esclusioni, conferma=True))
                    if len(lotti) >= batch_size:
                        cur.executemany(_SQL_INSERT_CANDIDATO, lotti)
                        scritti["candidati"] += len(lotti)
                        lotti = []
                if lotti:
                    cur.executemany(_SQL_INSERT_CANDIDATO, lotti)
                    scritti["candidati"] += len(lotti)
    report = {
        "conferma": conferma, "backup_file": backup_file if conferma else None,
        "export": str(percorso), "hash_piano": hash_piano,
        "da_scrivere": da_scrivere, "scritti": scritti,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    nome = "applica-pdl-report.json" if conferma else "applica-pdl-dryrun.json"
    (workdir / nome).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    log.info("applica pdl (conferma=%s): %s", conferma,
             scritti if conferma else da_scrivere)
    return report


_SQL_ANNULLA_PDL = "DELETE FROM pdl_match_candidates WHERE merge = %s"
_WHERE_CLAIM_PDL_MERGE = "source = 'pdl' AND entity_key LIKE 'pdl-merge:%'"


def _conteggi_annulla(cur) -> dict:
    cur.execute("SELECT count(*) FROM pdl_match_candidates WHERE merge = %s",
                (MERGE_MARKER,))
    candidati = cur.fetchone()[0]
    cur.execute(
        f"SELECT count(*) FROM company_claims WHERE {_WHERE_CLAIM_PDL_MERGE} "
        "AND status <> 'revoked'")
    claim_pubblicati = cur.fetchone()[0]
    return {"candidati": candidati, "claim_pubblicati": claim_pubblicati}


def annulla(workdir: Path, dsn: str, *, conferma: bool = False,
            backup_file: str | None = None) -> dict:
    """Rollback chirurgico: DELETE dei candidati scritti dal merge
    (marcatore merge='pdl:merge') e revoca (`status='revoked'`) dei claim
    `pdl-merge:%` gia' pubblicati in company_claims, in UNICA transazione.
    DRY-RUN di default; con --conferma scrive dopo verifica_backup e verifica
    che l'impronta torni a zero. Poi serve un rebuild shadow."""
    if conferma:
        gleif_merge.verifica_backup(backup_file)
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
            con.cursor() as cur:
        prima = _conteggi_annulla(cur)
        eseguito = None
        dopo = None
        if conferma:
            _verifica_schema_merge(cur)
            with con.transaction():
                n_cand = cur.execute(_SQL_ANNULLA_PDL, (MERGE_MARKER,)).rowcount
                n_claim = cur.execute(
                    f"UPDATE company_claims SET status = 'revoked' "
                    f"WHERE {_WHERE_CLAIM_PDL_MERGE} AND status <> 'revoked'"
                ).rowcount
                eseguito = {"candidati": n_cand, "claim_pubblicati": n_claim}
            dopo = _conteggi_annulla(cur)
            if any(dopo.values()):
                raise RuntimeError(
                    f"annulla non pulito, impronte residue: {dopo} — STOP")
    report = {
        "conferma": conferma, "backup_file": backup_file if conferma else None,
        "impronte_prima": prima, "eseguito": eseguito, "impronte_dopo": dopo,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    nome = "annulla-pdl-report.json" if conferma else "annulla-pdl-dryrun.json"
    (workdir / nome).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    log.info("annulla pdl (conferma=%s): prima=%s eseguito=%s",
             conferma, prima, eseguito)
    return report


def _dsn_ats() -> str:
    return gleif_bulk._dsn_ats()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="pdl_merge", description=__doc__.splitlines()[0])
    ap.add_argument("--workdir", default=os.environ.get("PDL_WORKDIR", WORKDIR_DEFAULT))
    ap.add_argument("--staging", action="store_true")
    ap.add_argument("--match", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--refresh-snapshot", action="store_true")
    ap.add_argument("--dsn", default=None)
    ap.add_argument("--esporta-accettati", action="store_true")
    ap.add_argument("--applica", action="store_true")
    ap.add_argument("--annulla", action="store_true")
    ap.add_argument("--conferma", action="store_true")
    ap.add_argument("--backup-file", default=None)
    ap.add_argument("--batch-size", type=int, default=5000)
    args = ap.parse_args(argv)
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    dsn = args.dsn or _dsn_ats()
    if args.esporta_accettati:
        esporta_accettati(workdir)
    if args.applica:
        applica(workdir, dsn, conferma=args.conferma,
                backup_file=args.backup_file, batch_size=args.batch_size)
    if args.annulla:
        annulla(workdir, dsn, conferma=args.conferma, backup_file=args.backup_file)
    if args.esporta_accettati or args.applica or args.annulla:
        return 0
    tutte = not (args.staging or args.match or args.report)
    if args.staging or tutte:
        staging(workdir, dsn, refresh=args.refresh_snapshot)
    if args.match or tutte:
        match(workdir)
    if args.report or tutte:
        report(workdir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
