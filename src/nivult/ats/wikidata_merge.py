"""Merge Wikidata -> Golden Record: staging, match LEI/dominio, guardie, merge.

Sprint 2 blocco Wikidata (12-13/12/2026), sul modello di pdl_merge/gleif_merge
con la stessa disciplina: DRY-RUN di default, scrittura solo con --conferma +
--backup-file, rollback chirurgico con --annulla. ZERO scrittura su Postgres
senza --conferma. Con --conferma scrive in UNICA transazione i candidati
accettati (0134, audit) e i valori dell'UNICO QID scelto per Golden (0135,
`wikidata_merge_values`), che il build shadow legge agganciando per golden_id
+ ancora decisa qui (mai un nuovo join per dominio).

Fonte: Wikidata Query Service / API, licenza CC0 1.0 (pubblico dominio:
nessuna attribuzione richiesta; la provenienza resta in `fonte`). I candidati
sono gli ITEM Wikidata con i claim che ci servono, in un file JSONL/CSV
prodotto da un fetch a parte (da autorizzare: il fetch SPARQL va a rate
limit, niente dump — il dump Wikidata e' ~100 GB, escluso per regola). Il
modulo NON fa rete: legge solo il file dei candidati e lo snapshot read-only
dei Golden. Formato candidato (una riga per item):

    qid, lei, sito, nome, p31, settore, dipendenti, fondata, paese,
    capogruppo, isin, linkedin, sede, descrizione, provenienza
    (+ dipendenti_anno, lei_ambiguo, p31_label, impresa_collegata: colonne
    AGGIUNTE, mai rinominate o tolte; p31 resta QID separati da ';' —
    p31_label ne tiene le label en per l'umano; impresa_collegata e' il
    QID dell'item-impresa proposto dal caso via_item_collegato, se dimostrato)

  - qid:       id item ("Q339142")
  - lei:       P1278 (LEI) o NULL; 'lei_ambiguo'=vero quando l'item ha piu'
               LEI validi: niente match LEI ambiguo (esito esplicito)
  - sito:      P856 (sito ufficiale, URL grezzo) o NULL
  - nome:      label inglese (conferma, MAI chiave di match)
  - p31:       istanze (QID separati da ';') o NULL
  - settore:   P452 (label) / dipendenti: P1128 (intero) / fondata: P571
  - dipendenti_anno: l'anno P585 (point in time) del valore P1128 scelto,
               conservato accanto al numero
  - paese:     P17 come ISO 3166-1 alpha-2 (il fetch risolve il QID). Per
               la RIGA VALORE l'hq_country preferisce pero' il paese
               (P17->P297) della localita' P159 quando dichiarata
               (decisione Giuseppe 13/12): colonna 'paese_sede'; il P17 vale
               solo se P159 manca. Regola sede multipla (sempre 13/12): se
               l'item ha PIU' P159 in paesi DIVERSI la sede e' ambigua e il
               claim hq_country NON si emette — l'export ricomputa paese_sede
               su TUTTE le P159 dalla cache grezza (`paesi_da_sede`) e marca
               la riga 'paese_sede_ambiguo'; piu' P159 concordi si emettono.
  - capogruppo: P749 (qid) / isin: P946 / linkedin: P4264 / sede: P159 (label)

I valori arrivano dal parser `candidato_da_entita()` (piu' sotto), che
applica le regole di selezione sui claim: rank 'deprecated' scartato per
tutte le proprieta'; P856 senza qualificatore P582 (end time), piu' siti
-> 'preferred' poi piu' recente P580; P1128 'preferred' altrimenti P585
piu' recente; P1278 senza 'deprecated', ambiguita' esplicita. Un test per
regola in scripts/test_wikidata_merge.py, statement finti nel formato
reale di wbgetentities/SPARQL.

Chiavi di match, in ordine di preferenza (come da disegno Sprint 2):

  1) LEI esatto (P1278 == companies_golden.lei): identita' certa, analogo
     del match di registro T1 GLEIF: nessuna guardia QC, accettato diretto;
  2) dominio registrabile (P856 normalizzato eTLD+1 == primary_domain del
     Golden, stessa normalizzazione di domain_guard);
  3) MAI il solo nome: il nome dell'item e' solo conferma dentro le guardie.

Una coppia (golden, item) trovata da ENTRAMBE le chiavi tiene la 'lei'
(precedenza esplicita). Se il Golden ha un LEI e l'item ne ha uno DIVERSO,
il match per dominio e' un conflitto d'identita' (`lei_non_coincide`): il
dominio non sposta la firma del registro.

Guardie (funzioni pure, registrate come UDF DuckDB; le stesse di GLEIF/PDL,
nessuna copia — la parita' e' verificata dai test):

  policy 0. lei_non_coincide: entrambi i LEI noti e diversi (solo match per
     dominio) -> scarta;
  1. item_non_impresa (sulla chiave DOMINIO, guardia POSITIVA): l'item e'
     ammesso solo se una sua P31 — o una superclasse entro 3 passi di P279,
     chiusura risolta una volta e cachata su disco — tocca l'allowlist
     esplicita (ancore: company Q783794, business Q4830453, enterprise
     Q6881511; rami mirati: nonprofit Q163740/Q79913, hospital Q16917,
     university Q3918 subordinata a entita_non_ordinaria). NON si ancorata
     a organization Q43229 (radio/TV/enti/squadre ci discendono — e' il
     NO-GO WWNC). ESCLUSIONI esplicite che vincono sulla allowlist: radio,
     TV/emittenti, agenzie governative, squadre sportive, testate (opere),
     oltre alla vecchia denylist (persona, disambigua, marchio, videogioco,
     software, luogo). Prodotto/software/sito/app/modello AI restano fuori
     perche' la loro chiusura non tocca le ancore. Item SENZA P31 = scarta;
  1b. controllo negativo sulla chiave LEI: il LEI esatto e' gia' prova di
     entita' legale — si respinge e segnala solo persona/luogo/opera/
     prodotto dichiarati (P31 diretta). Atteso ~0 casi;
  1c. via_item_collegato (caso «prodotto/indice e azienda stesso sito»,
     Figma / EURO STOXX 50): l'item NON impresa e' sempre escluso — su
     OGNI chiave, LEI incluso (un indice non scrive mai paese/fondazione
     dell'indice sul Golden dell'azienda) — e la colonna `impresa_collegata`
     lo rinvia all'ITEM IMPRESA (P178/P127/P176/P137/P749 con stesso eTLD+1).
     L'item-impresa e' materializzato come candidato autonomo
     (`via_collegato='true'`, vedi `materializza_imprese_collegate`) e deve
     superare DA SOLO tutte le guardie dominio (eTLD+1 uguale, nome, paese),
     senza scorciatoia LEI. Se il link non e' dimostrabile, resta escluso;
  2. sito_condiviso: il P856 dell'item e' dominio condiviso/piattaforma/
     social (stessa denylist + domain_guard di PDL: un item il cui «sito
     ufficiale» e' linkedin.com o un hosted ATS non prova identita' per
     dominio) -> scarta;
  3. golden_gia_registrato (GLEIF 1): Golden gia' con numero di registro ->
     il nome item deve combaciare con un nome attuale del Golden;
  4. paese_non_coincide (GLEIF 2): hq_country e paese item entrambi noti e
     diversi -> scarta; Golden senza paese ammesso, marcato in evidence;
  5. entita_non_ordinaria (GLEIF 3): Golden (o un suo dominio membro) su
     dominio governativo/istituzionale (.gov, .gov.uk, .ca.gov, .gouv.fr,
     .edu);
  6. dominio_non_corrobora (GLEIF 4): la SLD del dominio deve «parlare» col
     nome item (stessa funzione e soglie GLEIF; TOKEN_GENERICI_NOME non
     valgono);
  7. nome_attuale_non_corrobora (GLEIF 5): il nome item deve combaciare con
     un nome attuale del Golden, non con un'ex ragione sociale.

La prima guardia che scatta decide il motivo (come in gleif_merge/pdl_merge).
Le guardie 1-7 valgono sul match per dominio; sulla chiave LEI l'unico
controllo e' 1b (negativo, persona/luogo/opera dichiarati): il match per
LEI e' l'identificativo esatto ed e' il canale quasi sempre ammesso.

Fasi (default: staging -> match -> report):

    python -m nivult.ats.wikidata_merge --workdir /mnt/HC_Volume_106941692/wikidata-staging --staging
    python -m nivult.ats.wikidata_merge --match
    python -m nivult.ats.wikidata_merge --report
    python -m nivult.ats.wikidata_merge --esporta-accettati
    python -m nivult.ats.wikidata_merge --esporta-valori           # CSV offline per prova build
    python -m nivult.ats.wikidata_merge --applica                 # DRY-RUN
    python -m nivult.ats.wikidata_merge --applica --conferma --backup-file <path>
    python -m nivult.ats.wikidata_merge --annulla                 # DRY-RUN

Lettura a flusso: snapshot Golden + domini membri in UNICA transazione
read-only verso Postgres (COPY), i candidati da file, matching in DuckDB,
export a blocchi fetchmany: niente dataset intero in RAM.

Nota di perimetro (13/12/2026): il canale storico `organizations` (7 righe,
13 claim) resta invariato. Il canale nuovo (`wikidata_merge_values`) porta i
valori dell'item sul Golden deciso dal merge: un solo QID per Golden (chiave
LEI > dominio, poi piu' campi valorizzati, poi QID numerico piu' basso) e
lista di esclusione manuale versionata (`wikidata_esclusioni.json`).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import logging
import os
import re
import resource
import time
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import duckdb
import psycopg

from nivult.ats import gleif_bulk, gleif_merge, pdl_merge
from nivult.ats.company_resolution import (
    WIKIDATA_MERGE_MARKER,
    WIKIDATA_MERGE_PREFIX,
    normalize_lei,
    wikidata_merge_ancora,
)
from nivult.domain_guard import normalize_company_domain

log = logging.getLogger("nivult.ats.wikidata_merge")

WORKDIR_DEFAULT = "/mnt/HC_Volume_106941692/wikidata-staging"
EXPORT_NOME = "export-accettati-wikidata.jsonl"
VALORI_NOME = "valori-scrittura-wikidata.csv"
ESCLUSIONI_DEFAULT = Path(__file__).with_name("wikidata_esclusioni.json")
SCELTE_DEFAULT = Path(__file__).with_name("wikidata_scelte.json")
REPORT_NOME = "report-wikidata"
FONTE = "Wikidata Query Service, CC0 1.0"
MERGE_MARKER = WIKIDATA_MERGE_MARKER

# Campi dell'item contati per lo spareggio «piu' campi valorizzati» quando
# piu' QID accettati puntano allo stesso Golden (proposta Giuseppe 13/12).
CAMPI_ITEM = (
    "nome", "sito", "p31", "settore", "dipendenti", "dipendenti_anno",
    "fondata", "paese", "capogruppo", "isin", "linkedin", "sede", "descrizione",
)
VALORI_COLONNE = (
    "golden_id", "qid", "chiave", "ancora", "nome", "paese", "fondata",
    "dipendenti", "dipendenti_anno", "settore", "isin", "linkedin",
    "capogruppo", "sede", "descrizione", "sito", "p31", "n_candidati",
    "fonte", "merge", "evidence", "aggiornato",
)

MOTIVO_LEI_NON_COINCIDE = "lei_non_coincide"
MOTIVO_ITEM_NON_IMPRESA = "item_non_impresa"
MOTIVO_SITO_CONDIVISO = "sito_condiviso"
MOTIVO_PAESE_NON_COINCIDE = "paese_non_coincide"
MOTIVO_NOME_ATTUALE_NON_CORROBORA = "nome_attuale_non_corrobora"

# ── Guardia 1 (positiva, decisione Giuseppe 12/12/2026): l'item deve essere
# un'IMPRESA/ORGANIZZAZIONE. Requisito positivo con allowlist esplicita,
# NON piu' una denylist: Figma/Udio/WWNC del campione C passavano perche' la
# vecchia denylist a 6 classi non elencava website/web application/
# vector graphics editor/generative AI/radio station. Qui sotto TABELLE
# commentate; i QID sono stati verificati su Wikidata il 12/12/2026.
#
# TABELLA 1 — ANCORE dell'allowlist (e le loro sottoclassi via P279*):
#   QID       | label (en)   | nota
#   ----------+--------------+------------------------------------------
#   Q783794   | company      | ancora principale (verificata: P279->Q43229)
#   Q4830453  | business     | copre business/azienda in senso lato
#   Q6881511  | enterprise   | impresa
# NON si ancorata al generico Q43229 (organization): su Wikidata radio
# station (Q14350), television station/channel, government agency e
# sports team discendono da Q43229 (verificato sui dati reali il
# 12/12/2026) e rientrerebbero — e' il motivo del NO-GO WWNC.
#
# TABELLA 2 — RAMI mirati di datori di lavoro ammessi (uno per uno):
#   QID       | label (en)                    | nota
#   ----------+-------------------------------+---------------------------
#   Q163740   | nonprofit organization        | con le sue sottoclassi
#   Q79913    | non-governmental organization | P279->Q163740 (verificato)
#   Q16917    | hospital                      |
#   Q3918     | university                    | SOLO se coerente: la
#                                           | guardia entita_non_ordinaria
#                                           | (.edu/.gov, GLEIF 3) resta e
#                                           | PREVALE su questo ramo
IMPRESA_ANCORE = frozenset({
    "Q783794",   # company
    "Q4830453",  # business
    "Q6881511",  # enterprise
})
IMPRESA_RAMI_AMMESSI = frozenset({
    "Q163740",   # nonprofit organization
    "Q79913",    # non-governmental organization
    "Q16917",    # hospital
    "Q3918",     # university (subordinata a entita_non_ordinaria)
})
P31_AMMESI_IMPRESA = IMPRESA_ANCORE | IMPRESA_RAMI_AMMESSI

# TABELLA 3 — ESCLUSIONI, su due livelli (misura sui dati reali 12/12:
# 365 classi in chiusura):
#
# a) P31_ESCLUSI_DIRETTI — la vecchia denylist: cos'e' L'ITEM. Valgono sulla
#    P31 DIRETTA dell'item, NON in chiusura: hospital (Q16917, ramo AMMESSO)
#    ha Q2221906 fra gli antenati (medical facility -> facility -> luogo
#    geografico) e le classi software (web application ecc.) discendono da
#    Q7397: un veto in chiusura su queste 6 escluderebbe per errore ospedali
#    e (con Q431289) marchi-aziende tipo Deutz AG (52 classi toccate sui
#    dati reali — bug trovato col campione D del 12/12).
#    QID        | label (en)
#    -----------+----------------------------
#    Q5         | human
#    Q4167410   | Wikimedia disambiguation page
#    Q431289    | brand (l'item e' il MARCHIO, non l'impresa)
#    Q7889      | video game
#    Q7397      | software
#    Q2221906   | geographic location
#
# b) P31_ESCLUSI_CHIUSURA — le esclusioni esplicite della decisione: vincono
#    sulla allowlist ANCHE in chiusura (anche discendendo da un'ancora).
#    Conseguenza misurata e accettata: central bank (Q66344, discende da
#    government agency E da business) e' esclusa — e' un ente governativo
#    per la decisione. Nessuna altra classe impresa reale e' toccata.
#    QID        | label (en)
#    -----------+----------------------------
#    Q14350     | radio station            (caso WWNC del NO-GO)
#    Q1616075   | television station       (emittente TV)
#    Q2001305   | television channel       (canale TV)
#    Q15265344  | broadcast station        (genitore comune radio/TV)
#    Q327333    | government agency        (enti governativi)
#    Q12973014  | sports team              (squadre sportive)
#    Q11032     | newspaper                (testate come opera/pubblicazione)
#    Q41298     | magazine                 (riviste come opera/pubblicazione)
# Prodotto/software/sito web/app/modello AI non sono elencati per nome: la
# guardia positiva li esclude gia' perche' NESSUNA delle loro classi tocca
# un'ancora entro 3 passi P279 (verificato sui dati reali del 12/12:
# Figma Q96186334 = website/web application/vector graphics editor/...,
# Udio Q125475915 = web application/generative AI — nessuna catena).
P31_ESCLUSI_DIRETTI = frozenset({
    "Q5",        # umano
    "Q4167410",  # pagina di disambiguazione
    "Q431289",   # marchio: l'item e' il marchio, non l'impresa
    "Q7889",     # videogioco
    "Q7397",     # software
    "Q2221906",  # luogo geografico
})
P31_ESCLUSI_CHIUSURA = frozenset({
    "Q14350", "Q1616075", "Q2001305", "Q15265344",  # radio/TV/broadcast
    "Q327333",   # agenzia governativa
    "Q12973014",  # squadra sportiva
    "Q11032", "Q41298",  # testate (opere)
})
P31_ESCLUSI_NON_IMPRESA = P31_ESCLUSI_DIRETTI | P31_ESCLUSI_CHIUSURA

# Nodi P279 che NON si attraversano per arrivare a un'ancora impresa: sono
# il varco «solo servizio/sito/app» (NewsBreak Q128164716: news aggregator
# Q498267 -> aggregator Q393351 -> service provider Q2169973 -> enterprise
# Q6881511). Non blocchiamo Q2169973 (service provider) perche' su Wikidata
# ci passano anche datori di lavoro veri (educational institution -> service
# provider -> enterprise: scuole/collegi; agency -> service provider ->
# enterprise: agenzie marketing/recruiting). aggregator Q393351 e' il varco
# specifico: nella chiusura dei candidati compare SOLO sotto news aggregator.
P31_PONTI_NON_IMPRESA = frozenset({
    "Q393351",   # aggregator
})

# Controllo negativo SOLO sulla chiave LEI (P1278 esatto): il LEI e' gia'
# prova di entita' legale, quindi si respinge solo l'evidente NON-entita'
# (persona, disambiguazione, marchio, opera/prodotto, luogo) — le 6 classi
# della denylist originale. Non e' la guardia 1: NON usa la chiusura P279.
P31_LEI_ESCLUSI = frozenset({
    "Q5", "Q4167410", "Q431289", "Q7889", "Q7397", "Q2221906",
})

# Chiusura P31: qid della classe -> {se stesso + antenati via P279, max
# PROFONDITA_P279 passi}. Risolta UNA VOLTA da `risolvi_classe_impresa` e
# cachata su disco (p31_closure.json nel workdir); caricata in memoria da
# `carica_classe_impresa` prima del match. Nei test si inietta con
# `imposta_classe_impresa`.
PROFONDITA_P279 = 3
CLASSE_IMPRESA: dict[str, frozenset[str]] = {}


def imposta_classe_impresa(chiusura: dict[str, set[str]] | None) -> None:
    """Inietta la chiusura P31 (test) o svuotala (None)."""
    global CLASSE_IMPRESA
    CLASSE_IMPRESA = ({q: frozenset(v) for q, v in chiusura.items()}
                      if chiusura else {})


def carica_classe_impresa(workdir: Path) -> dict[str, frozenset[str]]:
    """Carica la chiusura P31 cachata su disco; assente = chiusura vuota
    (la guardia vale comunque sulle tabelle dirette, distanza 0)."""
    percorso = Path(workdir) / "p31_closure.json"
    if percorso.is_file():
        imposta_classe_impresa({q: set(v)
                                for q, v in json.loads(percorso.read_text()).items()})
    else:
        imposta_classe_impresa(None)
    return CLASSE_IMPRESA


def _qid_p31(p31: Any) -> set[str]:
    if not p31:
        return set()
    return {q.strip().upper() for q in str(p31).replace(",", ";").split(";")
            if q.strip().startswith("Q")}


def _chiusura_p31(qids: set[str]) -> set[str]:
    out = set(qids)
    for q in qids:
        out |= CLASSE_IMPRESA.get(q, frozenset())
    return out


def item_impresa(p31: Any) -> bool:
    """Guardia 1 (positiva): sulla chiave DOMINIO l'item e' ammesso solo se
    una sua P31 — o una superclasse entro PROFONDITA_P279 passi di P279,
    dalla chiusura cachata su disco — tocca l'allowlist (TABELLE 1-2) e
    NESSUNA esclusione scatta: le 6 classi DIRETTE (cos'e' l'item: persona,
    marchio, prodotto, luogo — TABELLA 3a) sulla P31 dichiarata, le 8
    esplicite (radio/TV/enti/squadre/testate — TABELLA 3b) ovunque nella
    chiusura, dove vincono anche su un'ancora. Item SENZA P31 = non ammesso
    (escluso sulla chiave dominio). Formato atteso: QID separati da ';'
    (le label non matchano mai le tabelle => esclusione conservativa)."""
    qids = _qid_p31(p31)
    if not qids:
        return False
    if qids & P31_ESCLUSI_DIRETTI:
        return False
    chiusura = _chiusura_p31(qids)
    if chiusura & P31_ESCLUSI_CHIUSURA:
        return False
    return bool(chiusura & P31_AMMESI_IMPRESA)


def item_non_impresa_lei(p31: Any) -> bool:
    """Controllo negativo della chiave LEI: il LEI esatto e' gia' identita'
    di entita' legale; si respinge e si segnala solo se l'item NON e'
    un'organizzazione AFFATTO: ha una classe esclusa (persona/luogo/opera/
    prodotto) e NESSUNA classe impresa in chiusura. Cosi' le aziende che
    portano ANCHE una classe brand/software (Husqvarna Group enterprise+
    brand, Zuora business+software, trovate col controllo del 12/12) NON
    vengono respinte: sono imprese con classi extra, non item-di-prodotto.
    Atteso ~0 casi sui 721: chi ha un LEI e' quasi sempre un'entita'."""
    qids = _qid_p31(p31)
    if not qids or not (qids & P31_LEI_ESCLUSI):
        return False
    return not bool(_chiusura_p31(qids) & P31_AMMESI_IMPRESA)


# ── guardie (funzioni pure: le stesse che DuckDB registra come UDF) ──

def _norm_lei(valore: Any) -> str | None:
    return normalize_lei(str(valore)) if valore and str(valore).strip() else None


def sito_condiviso(sito: Any) -> bool:
    """Guardia 2: il P856 dell'item e' dominio condiviso/piattaforma/social
    (stessa denylist PDL + domain_guard: sito 'ufficiale' su linkedin.com o
    hosted ATS non prova identita')."""
    return pdl_merge.dominio_piattaforma(sito)


def lei_non_coincide(lei_golden: Any, lei_item: Any) -> bool:
    """Policy 0: entrambi i LEI noti e diversi -> il match per dominio
    contraddice la firma di registro del Golden (e di GLEIF)."""
    g, w = _norm_lei(lei_golden), _norm_lei(lei_item)
    return g is not None and w is not None and g != w


def dominio_corrobora_nome_wd(dominio: Any, nome_item: Any) -> bool:
    """Guardia 6 (forma base): la SLD del dominio «parla» col nome item
    (stessa funzione e soglie GLEIF; token generici non valgono come prova).
    Nel match vale la variante estesa `_corrobora_esteso_wd` (decisione 3
    PDL: forme compatte quando il dominio eTLD+1 coincide esattamente)."""
    return pdl_merge.dominio_corrobora_nome_pdl(dominio, nome_item)


def _corrobora_esteso_wd(dominio: Any, nome_item: Any, trade_name: Any,
                         legal_name: Any, dominio_esatto: Any) -> bool:
    # RIUSA pdl_merge (decisione 3, 12/12/2026): niente copia — la parita'
    # e' testata in test_gleif_pdl_parita_funzioni_condivise
    return pdl_merge._corrobora_esteso_udf(
        dominio, nome_item, trade_name, legal_name, dominio_esatto)


def _nome_combacia_esteso_wd(nome_item: Any, trade_name: Any, legal_name: Any,
                             dominio_esatto: Any, dom_norm: Any) -> bool:
    # RIUSA pdl_merge (decisione 3): «Pure Storage» <-> purestorage ecc.
    return pdl_merge._nome_combacia_esteso_udf(
        nome_item, trade_name, legal_name, dominio_esatto, dom_norm)


def _gia_registrato_esteso_wd(registry_country: Any, registry_id: Any,
                              nome_item: Any, trade_name: Any,
                              legal_name: Any, dominio_esatto: Any,
                              dom_norm: Any) -> bool:
    # RIUSA pdl_merge (decisione 3)
    return pdl_merge._gia_registrato_esteso_udf(
        registry_country, registry_id, nome_item, trade_name, legal_name,
        dominio_esatto, dom_norm)


def _nome_combacia_3(nome_item: Any, trade_name: Any, legal_name: Any) -> bool:
    """Forma base della guardia 7 (senza decisione 3): nome item contro i
    nomi attuali del Golden. Nel match vale `_nome_combacia_esteso_wd`."""
    return pdl_merge.nomi_combaciano(nome_item, trade_name, legal_name)


def nome_monoparola(nome: Any) -> bool:
    """Il nome normalizzato si riduce a un token solo (misura di rischio)."""
    norm = gleif_bulk.norm_nome_gleif(str(nome or ""))
    return bool(norm) and " " not in norm


def cctld_paese(cc: Any) -> str | None:
    return pdl_merge.cctld_paese(cc)


# ── criterio deterministico «filiale/ramo nazionale» (decisione Giuseppe
# 13/12/2026): il claim headcount NON si genera su questi Golden (mai i
# dipendenti di gruppo di un item sul Golden di una filiale) e per loro il
# claim hq_country NON si genera quando il Golden ha gia' un paese (Wikidata
# non deve sostituire il paese locale dichiarato con quello della
# capogruppo). Tre indizi INDIPENDENTI, ciascuno sufficiente per il
# headcount; per il hq_country vale la regola stretta spiegata sotto.
# «Nel dubbio: non scrivere».
#
# F1 nome_unita_nazionale: trade_name o legal_name del Golden contiene un
#    marcatore di unita' nazionale/regionale come token separato o tra
#    parentesi («Tenneco (Belgium)», «Universal Music France», «Sibelco
#    Nordic»). Lista versionata qui sotto: nomi di paesi (en + principali
#    locali), macro-regioni d'impiego comuni e qualificatori tipo «UK».
#    MAI token ambigui che possano far parte del marchio: «US» escluso
#    («US Foods» e' il gruppo), «France» e' ammesso perche' come token
#    separato indica l'unita' nazionale («Air France» non e' un Golden del
#    piano con dipendenti: verificato sui 924).
# F2 paese_item_diverso: hq_country del Golden (ISO-2) noto e diverso dal
#    paese ISO dell'item (P17): l'item descrive un soggetto con sede in
#    un altro paese (capogruppo estera o golden con paese dichiarato
#    scorretto — in entrambi i casi i «dipendenti di gruppo» sull'entita'
#    puntata non sono quelli del Golden).
# F3 item_con_capogruppo: l'item dichiara un genitore P749 DIVERSO da se'
#    stesso (label/QID normalizzato diverso dal nome item): il P1128 con
#    scope 'group' rischia di essere il consolidato del gruppo del genitore.
#    P749 che punta all'item stesso (WS Audiology -> WS Audiology) NON
#    conta: l'item e' la testa del gruppo.
#
# Effetto misurato sui 924 del piano (13/12): l'unione F1|F2|F3 prende
# tutti i 61 del primo giro piu' 109 Golden senza dipendenti (nessun
# effetto pratico sul headcount); per WS Audiology (auto-genitore) l'effetto
# e' nullo perche' il suo P1128 non ha anno (decisione «dato recente»).

UNITA_NAZIONALI_RX = re.compile(
    r"(?:\b|\()(?:"
    r"canada|germany|deutschland|sweden|sverige|italy|italia|france(?!s)|"
    r"spain|espana|espanha|united kingdom|uk|netherlands|nederland|"
    r"belgium|belgique|belgien|austria|osterreich|switzerland|schweiz|"
    r"suisse|svizzera|norway|norge|denmark|danmark|finland|suomi|poland|"
    r"polska|portugal|australia|india|japan|mexico|brazil|brasil|"
    r"singapore|ireland|israel|emea|apac|latam|north america|nordic|"
    r"nordics|scandinavia|benelux|dach|new zealand|usa|türkiye|turkey|"
    r"china|korea|hong kong|taiwan|thailand|malaysia|indonesia|"
    r"philippines|vietnam|argentina|chile|colombia|peru|uruguay|"
    r"south africa|czech|slovakia|slovenia|hungary|magyar|romania|"
    r"bulgaria|greece|frankreich|espagne|vereinigtes|england|scotland|"
    r"wales"
    r")(?:\b|\))", re.IGNORECASE)


def _norm_testo(valore: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(valore or "").lower())


def indizi_filiale(golden: Mapping[str, Any] | None,
                   wd: Mapping[str, Any]) -> list[str]:
    """Indizi di filiale/ramo nazionale fra il Golden e l'item scelto.
    Ritorna la lista dei motivi (vuota = Golden «capogruppo», nessun
    vincolo). Determinismo: solo questi tre indizi, dati gia' nel match."""
    motivi: list[str] = []
    g = golden or {}
    nome_golden = f"{g.get('trade_name') or ''} {g.get('legal_name') or ''}"
    if UNITA_NAZIONALI_RX.search(nome_golden):
        motivi.append("nome_unita_nazionale")
    hq = str(g.get("hq_country") or "").strip().upper()
    paese_item = str(wd.get("paese") or "").strip()
    paese_iso = (paese_item if re.fullmatch(r"[A-Z]{2}", paese_item)
                 else None)
    if hq and paese_iso and hq != paese_iso:
        motivi.append("paese_item_diverso")
    capo = str(wd.get("capogruppo") or "").strip()
    if capo and _norm_testo(capo) != _norm_testo(wd.get("nome")):
        motivi.append("item_con_capogruppo")
    return motivi


def filiale_blocca_hq_country(motivi: list[str]) -> bool:
    """Per quali filiali il claim hq_country NON si genera se il Golden ha
    gia' un paese: il Golden E' una unita' locale (nome marcato) oppure
    l'item e' controllata E descrive un paese diverso (caso «paese della
    capogruppo»). Il solo paese diverso senza altri indizi (es. Zumtobel
    Group con hq BE dichiarato scorretto, item AT) NON basta: la' il fix
    del paese e' voluto. Il solo capogruppo senza paese diverso (item
    controllata ma coerente col Golden) non basta: il P17 dell'item e'
    quello dell'entita' stessa."""
    return ("nome_unita_nazionale" in motivi
            or {"item_con_capogruppo", "paese_item_diverso"} <= set(motivi))


def _iso_paese_di_luogo(luogo: str, catalogo: Mapping[str, dict]) -> str | None:
    """ISO alpha-2 (P17->P297) di UNA localita'; prima catena risolvibile."""
    entita_luogo = catalogo.get(luogo.strip()) or {}
    for st in (entita_luogo.get("claims") or {}).get("P17") or []:
        valore = ((st.get("mainsnak") or {}).get("datavalue")
                  or {}).get("value")
        if not (isinstance(valore, dict)
                and str(valore.get("id") or "").startswith("Q")):
            continue
        entita_paese = catalogo.get(str(valore["id"])) or {}
        for stp in (entita_paese.get("claims") or {}).get("P297") or []:
            iso = ((stp.get("mainsnak") or {}).get("datavalue")
                   or {}).get("value")
            if isinstance(iso, str) and re.fullmatch(r"[A-Za-z]{2}",
                                                    iso.strip()):
                return iso.strip().upper()
    return None


def paesi_da_sede(sede_qid: Any, catalogo: Mapping[str, dict]
                  ) -> tuple[str | None, bool]:
    """(ISO alpha-2, ambiguo) del paese/i della/e localita' P159, valutate
    TUTTE (decisione Giuseppe 13/12): piu' P159 che portano a paesi DIVERSI =
    sede ambigua -> (None, True) e il claim hq_country non si emette (caso
    Sanity: Oslo NO + San Francisco US); stesso paese, o una sola localita'
    risolvibile -> (paese, False); nessuna risolvibile -> (None, False).
    Catena per localita': P17 della localita' -> P297 del paese."""
    if not sede_qid:
        return None, False
    visti: dict[str, None] = {}
    for luogo in str(sede_qid).split(";"):
        iso = _iso_paese_di_luogo(luogo, catalogo)
        if iso:
            visti.setdefault(iso)
    if len(visti) > 1:
        return None, True
    return next(iter(visti), None), False


def paese_da_sede(sede_qid: Any, catalogo: Mapping[str, dict]) -> str | None:
    """ISO alpha-2 del paese (P17->P297) della localita' P159 (decisione
    Giuseppe 13/12: hq_country = paese della sede in P159 quando presente;
    solo se P159 manca si usa il P17 dell'item). Piu' P159 concordi danno il
    paese comune; P159 in paesi diversi danno None (sede ambigua, vedi
    `paesi_da_sede`)."""
    paese, _ = paesi_da_sede(sede_qid, catalogo)
    return paese


def pulisci_settore(settore: Any) -> str | None:
    """Dal settore «etichette;Q112165xxx;...» toglie i token rimasti grezzi
    ^Q\\d+$ (decisione Giuseppe 13/12: un settore senza etichetta non si
    scrive; se non resta nulla -> nessun claim industry). Ritorna la lista
    pulita separata da ';' o None se vuota."""
    if not settore:
        return None
    tenuti = [t.strip() for t in str(settore).split(";")
              if t.strip() and not re.fullmatch(r"Q[1-9][0-9]*", t.strip())]
    return ";".join(tenuti) or None


# ── parser dei claim (JSON di wbgetentities/SPARQL che il modulo usa) ──
# Le regole di selezione dei valori per il file dei candidati; il fetch
# SPARQL e' un passo a parte (da autorizzare), questo parser ne e' il
# quality gate. Statement nel formato reale: {rank, mainsnak.datavalue,
# qualifiers}. Regole (decisione Giuseppe 11/12, un test ciascuna in
# scripts/test_wikidata_merge.py):
# - rank 'deprecated' scartato per TUTTE le proprieta' usate;
# - P856: scartati i valori con qualificatore P582 (end time = sito chiuso);
#   piu' siti validi -> prima rank 'preferred', poi il piu' recente per
#   P580 (start time), a parita' ordine del documento;
# - P1128: prima rank 'preferred', altrimenti il valore con P585 (point in
#   time) piu' recente; l'anno P585 resta accanto al numero;
# - P1278: ignora 'deprecated'; piu' LEI validi distinti -> niente match
#   LEI ambiguo, esito esplicito (None, True).

def _statements(claims: Any, prop: str) -> list[dict]:
    if not isinstance(claims, dict):
        return []
    return [st for st in claims.get(prop) or [] if isinstance(st, dict)]


def _rank_valido(st: dict) -> bool:
    return st.get("rank", "normal") != "deprecated"


def _valore_st(st: dict) -> Any:
    return (st.get("mainsnak") or {}).get("datavalue", {}).get("value")


def _qualificatori(st: dict, prop: str) -> list[dict]:
    return [q for q in (st.get("qualifiers") or {}).get(prop) or []
            if isinstance(q, dict)]


def _anno_da_tempo(valore: Any) -> int | None:
    t = str((valore or {}).get("time") or "")
    if len(t) >= 5 and t[0] in "+-" and t[1:5].isdigit():
        return int(t[1:5])
    return None


def _anno_qualificatore(st: dict, prop: str) -> int | None:
    for q in _qualificatori(st, prop):
        anno = _anno_da_tempo((q.get("datavalue") or {}).get("value"))
        if anno is not None:
            return anno
    return None


def sito_da_claims(claims: Any) -> str | None:
    """P856: ignora rank deprecated e valori con P582 (end time). Piu' siti
    validi: prima rank 'preferred', poi il piu' recente per P580."""
    validi = [st for st in _statements(claims, "P856")
              if _rank_valido(st) and not _qualificatori(st, "P582")
              and isinstance(_valore_st(st), str) and _valore_st(st).strip()]
    if not validi:
        return None
    scelta = [st for st in validi if st.get("rank") == "preferred"] or validi
    scelta = sorted(scelta,
                    key=lambda st: _anno_qualificatore(st, "P580") or -(10 ** 9),
                    reverse=True)
    return str(_valore_st(scelta[0])).strip()


def dipendenti_da_claims(claims: Any) -> tuple[int | None, int | None]:
    """P1128: mai rank deprecated; prima rank 'preferred', altrimenti il
    valore con P585 (point in time) piu' recente. Restituisce
    (numero, anno P585): l'anno resta accanto al numero."""
    validi = [st for st in _statements(claims, "P1128") if _rank_valido(st)]
    scelta = [st for st in validi if st.get("rank") == "preferred"] or validi
    if not scelta:
        return None, None
    scelta = sorted(scelta,
                    key=lambda st: _anno_qualificatore(st, "P585") or -(10 ** 9),
                    reverse=True)
    prescelto = scelta[0]
    valore = _valore_st(prescelto)
    try:
        numero = int(float(str((valore or {}).get("amount"))))
    except (TypeError, ValueError):
        numero = None
    return numero, _anno_qualificatore(prescelto, "P585")


def lei_da_claims(claims: Any) -> tuple[str | None, bool]:
    """P1278: ignora rank deprecated; piu' LEI validi DISTINTI -> niente
    match LEI ambiguo: (None, True), esito esplicito."""
    leii = {_norm_lei(_valore_st(st)) for st in _statements(claims, "P1278")
            if _rank_valido(st)}
    leii.discard(None)
    if len(leii) > 1:
        return None, True
    return (leii.pop(), False) if leii else (None, False)


def _primo_valore(claims: Any, prop: str) -> str | None:
    for st in _statements(claims, prop):
        if _rank_valido(st):
            valore = _valore_st(st)
            if valore is not None and str(valore).strip():
                return str(valore).strip()
    return None


def _qid_primo(claims: Any, prop: str) -> str | None:
    """Primo QID valido: nel JSON reale il valore item e' un dict con 'id'."""
    for st in _statements(claims, prop):
        if not _rank_valido(st):
            continue
        valore = _valore_st(st)
        if isinstance(valore, dict) and str(valore.get("id") or "").startswith("Q"):
            return str(valore["id"])
        if isinstance(valore, str) and valore.strip().startswith("Q"):
            return valore.strip()
    return None


def _qid_tutti(claims: Any, prop: str) -> str | None:
    visti: dict[str, None] = {}
    for st in _statements(claims, prop):
        if not _rank_valido(st):
            continue
        valore = _valore_st(st)
        if isinstance(valore, dict) and valore.get("id"):
            visti.setdefault(str(valore["id"]))
    return ";".join(visti) or None


def _anno_da_claims(claims: Any, prop: str) -> str | None:
    for st in _statements(claims, prop):
        if _rank_valido(st):
            anno = _anno_da_tempo(_valore_st(st))
            if anno is not None:
                return str(anno)
    return None


def candidato_da_entita(qid: str, entity: dict) -> dict:
    """Dal JSON wbgetentities di UN item alla riga candidato del file
    snapshot/wikidata_candidates.csv dello staging (colonne + le due
    aggiunte 'dipendenti_anno' e 'lei_ambiguo': colonne in piu', mai
    rinominate o tolte). Le etichette dei settori (P452) e il paese (P17)
    arrivano come QID e si risolvono a fetch time, in blocco."""
    claims = entity.get("claims") or {}
    labels = entity.get("labels") or {}
    descrizioni = entity.get("descriptions") or {}
    dipendenti, dipendenti_anno = dipendenti_da_claims(claims)
    lei, lei_ambiguo = lei_da_claims(claims)
    return {
        "qid": qid,
        "lei": lei,
        "sito": sito_da_claims(claims),
        "nome": (labels.get("en") or {}).get("value"),
        "p31": _qid_tutti(claims, "P31"),
        "settore": _qid_tutti(claims, "P452"),
        "dipendenti": dipendenti,
        "dipendenti_anno": dipendenti_anno,
        "fondata": _anno_da_claims(claims, "P571"),
        "paese": _qid_tutti(claims, "P17"),
        "capogruppo": _qid_primo(claims, "P749"),
        "isin": _primo_valore(claims, "P946"),
        "linkedin": _primo_valore(claims, "P4264"),
        "sede": _qid_primo(claims, "P159"),
        "descrizione": (descrizioni.get("en") or {}).get("value"),
        "provenienza": FONTE,
        "lei_ambiguo": lei_ambiguo,
    }


# ── chiusura P31 (P279) risolta una volta e cachata su disco ─────────
# La guardia 1 (item_impresa) lavora sulla chiusura {classe P31 + antenati
# via P279, max PROFONDITA_P279 passi}: risolta qui, salvata in
# p31_closure.json nel workdir e caricata da carica_classe_impresa prima
# del match. Questo passo e' l'UNICO che tocca la rete (educata: <=1 req/s,
# backoff, cache su disco) e solo per le classi/link mancanti: nel run del
# 12/12 TUTTE le 338 classi P31 dei candidati erano gia' in cache.

def _p279_diretti(entity: dict) -> set[str]:
    """Genitori P279 diretti di UN'entita' dal JSON wbgetentities."""
    out: set[str] = set()
    for st in (entity.get("claims") or {}).get("P279") or []:
        valore = (st.get("mainsnak") or {}).get("datavalue", {}).get("value")
        if isinstance(valore, dict) and str(valore.get("id") or "").startswith("Q"):
            out.add(str(valore["id"]))
    return out


def _qid_claim(claims: Any, prop: str) -> list[str]:
    """QID item-valore di una proprieta' dal JSON grezzo wbgetentities."""
    out: list[str] = []
    for st in (claims or {}).get(prop) or []:
        valore = (st.get("mainsnak") or {}).get("datavalue", {}).get("value")
        if isinstance(valore, dict) and str(valore.get("id") or "").startswith("Q"):
            out.append(str(valore["id"]))
    return out


def risolvi_classe_impresa(candidati: list[dict], entita: dict, ausiliarie: dict,
                           fetch=None) -> tuple[dict[str, set[str]], dict[str, str]]:
    """Chiusura P31->P279 (<=PROFONDITA_P279) di TUTTE le classi P31 dei
    candidati e degli item da essi linkati, risolta una volta, + proposta
    via_item_collegato per gli item NON impresa. `entita` e `ausiliarie`
    sono i dict qid->entity del fetch (la cache su disco); `fetch(qids)->
    dict` e' il fetch educato per i mancanti (<=1 req/s, cache). Ritorna
    (chiusura, collegati: qid_item -> qid_impresa_collegata)."""
    catalogo: dict[str, dict] = {**ausiliarie, **entita}

    def entita_per(qids: set[str]) -> None:
        mancanti = sorted({q for q in qids if q not in catalogo})
        while mancanti:
            blocco, mancanti = mancanti[:50], mancanti[50:]
            if fetch is None:
                # solo nei test: classe senza entita' in cache = nessun
                # genitore noto (la guardia decide sulle tabelle dirette)
                continue
            catalogo.update(fetch(blocco) or {})

    link_prop = ("P178", "P127", "P176", "P137", "P749")

    def espandi(classi_da_seme: set[str]) -> None:
        """BFS sui genitori P279 (max PROFONDITA_P279) che estende la
        chiusura globale partendo dai semi dati."""
        for q in classi_da_seme:
            chiusura.setdefault(q, {q})
        frontiere = {q: set(chiusura[q]) for q in classi_da_seme}
        for _ in range(PROFONDITA_P279):
            entita_per({a for f in frontiere.values() for a in f})
            nuove: dict[str, set[str]] = {}
            for q, f in frontiere.items():
                genitori = set()
                for a in f:
                    if a in P31_PONTI_NON_IMPRESA:
                        continue
                    genitori |= _p279_diretti(catalogo.get(a) or {})
                nuovi = genitori - chiusura[q]
                chiusura[q] |= nuovi
                nuove[q] = nuovi
            frontiere = nuove
            if not any(frontiere.values()):
                break

    # 1) chiusura delle classi P31 dei candidati; SOLO DOPO si puo'
    #    classificare item_impresa (anche via antenati)
    chiusura: dict[str, set[str]] = {}
    espandi({q for c in candidati for q in _qid_p31(c.get("p31"))})
    imposta_classe_impresa(chiusura)

    # 2) item linkati (P178/P127/P176/P137/P749) degli item NON impresa:
    #    servono per via_item_collegato; le LORO classi P31 entrano in
    #    chiusura (l'impresa linkata puo' essere ammessa per ramo)
    non_impresa = [c for c in candidati if not item_impresa(c.get("p31"))]
    linkati: dict[str, list[str]] = {}
    for c in non_impresa:
        ent = entita.get(str(c.get("qid") or "")) or {}
        linkati[str(c.get("qid") or "")] = [
            q for p in link_prop for q in _qid_claim(ent.get("claims"), p)]
    entita_per({q for v in linkati.values() for q in v})
    espandi({q for v in linkati.values() for q in v
             for q in _qid_claim((catalogo.get(q) or {}).get("claims"), "P31")})
    imposta_classe_impresa(chiusura)

    # 3) via_item_collegato: item NON impresa il cui link e' un'impresa il
    #    cui P856 ha lo stesso eTLD+1 del sito dell'item (caso Figma: il
    #    prodotto e l'azienda condividono figma.com -> si propone l'ITEM
    #    IMPRESA Q138548226, che aggancia il Golden per conto suo).
    collegati: dict[str, str] = {}
    for c in non_impresa:
        qid_item = str(c.get("qid") or "")
        sito_norm = normalize_company_domain(str(c.get("sito") or ""))
        if not sito_norm:
            continue
        for linkato in dict.fromkeys(linkati.get(qid_item) or []):
            ent_l = catalogo.get(linkato) or {}
            sito_l = sito_da_claims(ent_l.get("claims") or {})
            if normalize_company_domain(str(sito_l or "")) != sito_norm:
                continue
            p31_l = ";".join(sorted(set(
                _qid_claim(ent_l.get("claims"), "P31"))))
            if p31_l and item_impresa(p31_l):
                collegati[qid_item] = linkato
                break
    imposta_classe_impresa(chiusura)
    return chiusura, collegati


def _tabelle_etichette(catalogo: dict[str, dict]) -> tuple[dict, dict]:
    label: dict[str, Any] = {}
    iso: dict[str, str] = {}
    for q, e in catalogo.items():
        label[q] = ((e.get("labels") or {}).get("en") or {}).get("value")
        for st in (e.get("claims") or {}).get("P297") or []:
            v = ((st.get("mainsnak") or {}).get("datavalue") or {}).get("value")
            if isinstance(v, str) and len(v.strip()) == 2:
                iso[q] = v.strip().upper()
    return label, iso


def _mappa_qid(valore: Any, tabella: dict) -> str | None:
    if not valore:
        return None
    return ";".join(tabella.get(p.strip()) or p.strip()
                    for p in str(valore).split(";"))


def arricchisci_candidato(r: dict, catalogo: dict[str, dict]) -> dict:
    """Risolve QID ausiliari in label en / ISO-2 (P297) su una riga
    candidato grezza da `candidato_da_entita` (stessa mappatura del fetch).
    Aggiunge 'paese_sede': ISO alpha-2 del paese della localita' P159
    (P17->P297 della sede), calcolato sul QID grezzo prima della mappatura
    a label di 'sede' (decisione Giuseppe 13/12: l'hq_country della riga
    valore preferisce la sede P159; il P17 resta in 'paese'). Qui 'sede' e'
    la PRIMA P159: la regola sede multipla (piu' P159 in paesi diversi ->
    ambigua, nessun hq_country) viene applicata in `esporta_accettati` su
    tutte le P159 dell'item dalla cache grezza."""
    label, iso = _tabelle_etichette(catalogo)
    out = dict(r)
    out["paese_sede"] = paese_da_sede(out.get("sede"), catalogo)
    out["settore"] = _mappa_qid(out.get("settore"), label)
    out["paese"] = _mappa_qid(out.get("paese"), iso)
    out["sede"] = _mappa_qid(out.get("sede"), label)
    out["capogruppo"] = _mappa_qid(out.get("capogruppo"), label)
    out["p31_label"] = _mappa_qid(out.get("p31"), label)
    return out


def materializza_imprese_collegate(candidati: list[dict], entita: dict,
                                   ausiliarie: dict, collegati: dict[str, str],
                                   fetch=None) -> list[dict]:
    """Un item non-impresa NON si scrive mai: la proposta via_item_collegato
    diventa una riga candidato autonoma per l'ITEM IMPRESA (aggiunta se non
    gia' nei candidati), marcata via_collegato='true' perche' deve superare
    da sola TUTTE le guardie (dominio eTLD+1 uguale, nome, paese) senza la
    scorciatoia LEI dell'item-prodotto/indice (caso EURO STOXX 50 Q981010 ->
    Stoxx Limited Q681317: il LEI dell'indice non deve scrivere DE/1998)."""
    per_qid = {str(c.get("qid") or ""): dict(c) for c in candidati}
    q_impresa = set(collegati.values())
    if not q_impresa:
        return [dict(c) for c in candidati]
    catalogo: dict[str, dict] = {**ausiliarie, **entita}

    def entita_per(qids: set[str]) -> None:
        mancanti = sorted(q for q in qids if q and q not in catalogo)
        while mancanti:
            blocco, mancanti = mancanti[:50], mancanti[50:]
            if fetch is None:
                continue
            catalogo.update(fetch(blocco) or {})

    entita_per(q_impresa)
    aus_qids = {a for q in q_impresa
                for p in ("P17", "P452", "P31", "P159", "P749")
                for a in _qid_claim((catalogo.get(q) or {}).get("claims"), p)}
    entita_per(aus_qids)
    label, iso = _tabelle_etichette(catalogo)
    out: list[dict] = []
    for c in candidati:
        r = dict(c)
        qid = str(r.get("qid") or "")
        r["via_collegato"] = "true" if qid in q_impresa else (r.get("via_collegato") or None)
        out.append(r)
    presenti = set(per_qid)
    for q in sorted(q_impresa - presenti):
        ent = catalogo.get(q)
        if not ent:
            continue
        r = candidato_da_entita(q, ent)
        r["paese_sede"] = paese_da_sede(r.get("sede"), catalogo)
        r["settore"] = _mappa_qid(r["settore"], label)
        r["paese"] = _mappa_qid(r["paese"], iso)
        r["sede"] = _mappa_qid(r["sede"], label)
        r["capogruppo"] = _mappa_qid(r["capogruppo"], label)
        r["p31_label"] = _mappa_qid(r["p31"], label)
        r["impresa_collegata"] = None
        r["via_collegato"] = "true"
        out.append(r)
    return out


def salva_classe_impresa(workdir: Path, chiusura: dict[str, set[str]]) -> Path:
    percorso = Path(workdir) / "p31_closure.json"
    percorso.write_text(json.dumps({q: sorted(v) for q, v in sorted(chiusura.items())},
                                   ensure_ascii=False))
    return percorso


# ── snapshot: UNICA transazione read-only verso Postgres ─────────────
_COPY_WD_GOLDEN = """
COPY (
  SELECT golden_id::text, canonical_key, entity_kind, trade_name, legal_name,
         primary_domain, hq_country, hq_region, hq_city, lei,
         registry_country, registry_id, founded_date::text,
         industry, size_range, linkedin_url
    FROM companies_golden
   WHERE status = 'active' AND merged_into IS NULL
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""

_COPY_WD_DOMINI_MEMBRI = """
COPY (
  SELECT m.golden_id::text, a.site_domain AS dominio
    FROM company_entity_members m JOIN ats_companies a ON a.id = m.ats_company_id
   WHERE m.link_status = 'active' AND a.site_domain IS NOT NULL
     AND btrim(a.site_domain) <> ''
  UNION
  SELECT m.golden_id::text, a.logo_domain
    FROM company_entity_members m JOIN ats_companies a ON a.id = m.ats_company_id
   WHERE m.link_status = 'active' AND a.logo_domain IS NOT NULL
     AND btrim(a.logo_domain) <> ''
  UNION
  SELECT m.golden_id::text, d.domain
    FROM company_entity_members m JOIN company_domains d ON d.id = m.domain_id
   WHERE m.link_status = 'active' AND d.domain IS NOT NULL
     AND btrim(d.domain) <> ''
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""


def estrai_snapshot(workdir: Path, dsn: str) -> dict:
    """Golden + domini membri in UNA transazione read-only: nessun lock
    resta aperto, nessuna scrittura possibile. I candidati Wikidata NON si
    scaricano qui: arrivano da file (--candidati), prodotto da un fetch a
    parte da autorizzare."""
    out = workdir / "snapshot"
    out.mkdir(parents=True, exist_ok=True)
    conteggi = {}
    opzioni = "-c default_transaction_read_only=on -c statement_timeout=30000"
    with psycopg.connect(dsn, autocommit=False, options=opzioni) as con:
        with con.cursor() as cur:
            for nome, sql in (("golden", _COPY_WD_GOLDEN),
                              ("domini_membri", _COPY_WD_DOMINI_MEMBRI)):
                percorso = out / f"{nome}.csv"
                with cur.copy(sql) as copia, open(percorso, "wb") as f:
                    f.writelines(copia)
                with open(percorso, "rb") as f:
                    conteggi[nome] = max(sum(1 for _ in f) - 1, 0)
        con.rollback()  # era tutto SELECT: si chiude senza scrivere nulla
    log.info("snapshot wikidata: %s", conteggi)
    return conteggi


def _apri_duckdb(workdir: Path) -> duckdb.DuckDBPyConnection:
    (workdir / "duckdb-tmp").mkdir(parents=True, exist_ok=True)
    config = {**gleif_bulk.DUCKDB_CONFIG,
              "temp_directory": str(workdir / "duckdb-tmp")}
    con = duckdb.connect(str(workdir / "wikidata.duckdb"), config=config)
    udf = (
        ("nivult_wd_company_domain", normalize_company_domain, [str], str),
        ("nivult_wd_norm_lei", _norm_lei, [str], str),
        ("nivult_wd_impresa", item_impresa, [str], bool),
        ("nivult_wd_non_impresa_lei", item_non_impresa_lei, [str], bool),
        ("nivult_wd_sito_condiviso", sito_condiviso, [str], bool),
        ("nivult_wd_lei_non_coincide", lei_non_coincide, [str] * 2, bool),
        ("nivult_wd_gia_registrato", _gia_registrato_esteso_wd,
         [str] * 5 + [bool, str], bool),
        ("nivult_wd_ente_pubblico", gleif_merge._dominio_ente_pubblico, [str], bool),
        ("nivult_wd_corrobora", _corrobora_esteso_wd, [str] * 4 + [bool], bool),
        ("nivult_wd_nome_combacia", _nome_combacia_esteso_wd,
         [str] * 3 + [bool, str], bool),
        ("nivult_wd_monoparola", nome_monoparola, [str], bool),
        ("nivult_wd_cctld_paese", cctld_paese, [str], str),
    )
    for nome, funzione, params, ritorno in udf:
        con.create_function(nome, funzione, parameters=params,
                            return_type=ritorno, null_handling="SPECIAL")
    return con


CANDIDATI_COLONNE = (
    "qid", "lei", "sito", "nome", "p31", "settore", "dipendenti", "fondata",
    "paese", "capogruppo", "isin", "linkedin", "sede", "descrizione",
    "provenienza",
    # aggiunte (mai rinominate/tolte): p31 resta QID; p31_label e' per
    # l'occhio umano; impresa_collegata = QID proposto via_item_collegato;
    # via_collegato='true' sull'item-impresa materializzato (niente scorciatoia LEI);
    # paese_sede = ISO-2 del paese della localita' P159 (P17->P297 della sede),
    # usato per l'hq_country della riga valore (P159 preferito al P17).
    "p31_label", "impresa_collegata", "via_collegato", "paese_sede",
)


def staging(workdir: Path, dsn: str, refresh: bool = False,
            candidati: Path | None = None) -> dict:
    """Snapshot Golden (+ domini membri) e caricamento dei candidati da
    file. I candidati mancanti sono un errore esplicito: il fetch SPARQL e'
    un passo a parte, da autorizzare (rate limit, niente dump)."""
    inizio = time.perf_counter()
    snap = workdir / "snapshot"
    percorso_candidati = Path(candidati or snap / "wikidata_candidates.csv")
    if not percorso_candidati.is_file():
        raise SystemExit(
            f"candidati wikidata non trovati: {percorso_candidati} — il fetch "
            "SPARQL e' un passo a parte (rate limit, niente dump): vedi il "
            "runbook in .kimi-logs/gennaio/wikidata-preparazione-20261212.md")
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
        con.execute(f"CREATE OR REPLACE TABLE domini_membri AS "
                    f"SELECT * FROM read_csv('{s / 'domini_membri.csv'}', header=true, all_varchar=true)")
        con.execute(f"CREATE OR REPLACE TABLE wikidata_candidates AS "
                    f"SELECT * FROM read_csv('{percorso_candidati}', header=true, all_varchar=true)")
        colonne_cand = {r[1] for r in con.execute(
            "PRAGMA table_info('wikidata_candidates')").fetchall()}
        for col in ("p31_label", "impresa_collegata", "via_collegato", "paese_sede"):
            if col not in colonne_cand:
                con.execute(f"ALTER TABLE wikidata_candidates ADD COLUMN {col} VARCHAR")
        conteggi_db = {
            t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("golden_snapshot", "domini_membri", "wikidata_candidates")}
    finally:
        con.close()
    stats = {"snapshot": conteggi, "duckdb": conteggi_db,
             "candidati": str(percorso_candidati),
             "secondi": round(time.perf_counter() - inizio, 1)}
    log.info("staging wikidata: %s", stats)
    return stats


# ── match (SQL puro, guardie come UDF; una sola passata, niente drift
# fra scarti e accettati: status e motivo nascono dallo stesso CASE) ──
_SQL_MATCH_WD = [
    # uso del dominio fra TUTTI i golden company: un dominio su piu' golden
    # e' conflitto anche quando il match tocca un golden solo.
    """CREATE OR REPLACE TEMP TABLE _dg AS
       SELECT coalesce(nivult_wd_company_domain(primary_domain),
                       lower(trim(primary_domain))) AS dom_norm,
              count(*) AS n_golden
         FROM golden_snapshot
        WHERE entity_kind = 'company'
          AND primary_domain IS NOT NULL AND primary_domain <> ''
        GROUP BY 1""",
    # candidati con LEI, sito normalizzato e host di riserva (la norm e' la
    # stessa del resto del codice; siti che domain_guard respinge — linkedin,
    # hosted ATS, ... — hanno sito_norm NULL ma restano agganciabili
    # sull'host grezzo: il match entra e la guardia sito_condiviso lo scarta
    # con motivo, invece di sparire invisibile).
    """CREATE OR REPLACE TEMP TABLE _cand AS
       SELECT *, lower(coalesce(via_collegato, '')) = 'true' AS via_collegata_flag,
                  nivult_wd_norm_lei(lei) AS lei_norm,
                  nivult_wd_company_domain(sito) AS sito_norm,
                  nullif(lower(trim(regexp_replace(
                      regexp_extract(sito, '^[a-zA-Z][a-zA-Z0-9+.-]*://([^/]+)', 1),
                      '^www\\.', ''))), '') AS sito_host
         FROM wikidata_candidates""",
    # join sulle due chiavi: LEI esatto prima, dominio registrabile poi.
    # una coppia (golden, item) trovata da entrambe tiene la riga 'lei'.
    """CREATE OR REPLACE TEMP TABLE _join AS
       SELECT golden_id, canonical_key, trade_name, legal_name,
              primary_domain, hq_country, hq_city, hq_region,
              registry_country, registry_id, founded_date,
              industry, size_range, linkedin_url, g.lei AS golden_lei,
              qid, c.lei, c.sito, c.nome, c.p31, c.settore, c.dipendenti,
              c.dipendenti_anno,
              c.fondata, c.paese, c.capogruppo, c.isin, c.linkedin,
              c.sede, c.descrizione, c.provenienza, c.lei_norm, c.sito_norm,
              c.impresa_collegata, c.via_collegata_flag, c.paese_sede,
              'lei' AS chiave
         FROM golden_snapshot g JOIN _cand c
           ON nivult_wd_norm_lei(g.lei) IS NOT NULL
          AND nivult_wd_norm_lei(g.lei) = c.lei_norm
        WHERE g.entity_kind = 'company'
          AND NOT c.via_collegata_flag
       UNION ALL
       SELECT golden_id, canonical_key, trade_name, legal_name,
              primary_domain, hq_country, hq_city, hq_region,
              registry_country, registry_id, founded_date,
              industry, size_range, linkedin_url, g.lei AS golden_lei,
              qid, c.lei, c.sito, c.nome, c.p31, c.settore, c.dipendenti,
              c.dipendenti_anno,
              c.fondata, c.paese, c.capogruppo, c.isin, c.linkedin,
              c.sede, c.descrizione, c.provenienza, c.lei_norm, c.sito_norm,
              c.impresa_collegata, c.via_collegata_flag, c.paese_sede,
              'dominio' AS chiave
         FROM golden_snapshot g
         JOIN _cand c ON coalesce(c.sito_norm, c.sito_host) = coalesce(
                             nivult_wd_company_domain(g.primary_domain),
                             lower(trim(g.primary_domain)))
        WHERE g.entity_kind = 'company'
          AND g.primary_domain IS NOT NULL AND g.primary_domain <> ''""",
    """CREATE OR REPLACE TEMP TABLE _base AS
       SELECT * FROM (
         SELECT j.*,
                row_number() OVER (
                  PARTITION BY golden_id, qid
                  ORDER BY CASE chiave WHEN 'lei' THEN 0 ELSE 1 END) AS rn
           FROM _join j
       ) t WHERE rn = 1""",
    # conflitti: un LEI (o un dominio) che aggancia piu' golden company e'
    # ambiguita' d'identita', mai un match. Il LEI dell'item ambiguo sporca
    # tutte le sue righe (identita' dell'item in dubbio); il dominio condiviso
    # sporca solo i match PER DOMINIO (il LEI esatto non usa il dominio).
    """CREATE OR REPLACE TEMP TABLE _conf_lei AS
       SELECT lei_norm, count(DISTINCT golden_id) AS n_golden
         FROM _base WHERE chiave = 'lei' GROUP BY 1 HAVING count(DISTINCT golden_id) > 1""",
    """CREATE OR REPLACE TABLE wikidata_match_candidates AS
       SELECT golden_id, qid, chiave, trade_name, legal_name, primary_domain,
              hq_country, registry_country, registry_id, industry, size_range,
              founded_date, linkedin_url, golden_lei,
              sito, nome, p31, impresa_collegata,
              settore, dipendenti, dipendenti_anno, fondata, paese,
              capogruppo, isin, linkedin,
              sede, descrizione, provenienza, paese_sede,
              CASE WHEN cl.lei_norm IS NOT NULL
                     OR (chiave = 'dominio' AND dg.n_golden > 1)
                   THEN 'conflitto_n1'
                   WHEN motivo IS NOT NULL THEN 'scartato'
                   ELSE 'accettato' END AS status,
              CASE WHEN cl.lei_norm IS NOT NULL THEN 'lei_su_piu_golden'
                   WHEN chiave = 'dominio' AND dg.n_golden > 1
                   THEN 'dominio_su_piu_golden'
                   ELSE motivo END AS motivo,
              CASE WHEN cl.lei_norm IS NOT NULL
                     OR (chiave = 'dominio' AND dg.n_golden > 1) OR motivo IS NOT NULL
                   THEN 0.0 ELSE 1.0 END AS confidence,
              json_object(
                  'chiave', chiave, 'qid', qid,
                  'lei_item', lei, 'lei_golden', golden_lei,
                  'sito', sito, 'nome_item', nome,
                  'paese_item', paese, 'paese_golden', hq_country,
                  'paese_mancante_golden', hq_country IS NULL,
                  'n_golden_dominio', coalesce(dg.n_golden, 0),
                  'dipendenti_anno', dipendenti_anno,
                  'motivo', CASE WHEN cl.lei_norm IS NOT NULL THEN 'lei_su_piu_golden'
                                 WHEN chiave = 'dominio' AND dg.n_golden > 1
                                 THEN 'dominio_su_piu_golden'
                                 ELSE motivo END,
                  'fonte', FONTE_FISSA,
                  'guardie', json_object(
                      'lei_non_coincide', nivult_wd_lei_non_coincide(golden_lei, lei),
                      'item_impresa', nivult_wd_impresa(p31),
                      'item_non_impresa_lei', nivult_wd_non_impresa_lei(p31),
                      'via_item_collegato', impresa_collegata,
                      'via_collegato', via_collegata_flag,
                      'sito_condiviso', nivult_wd_sito_condiviso(sito),
                      'gia_registrato', nivult_wd_gia_registrato(
                          registry_country, registry_id, nome, trade_name,
                          legal_name, scarti.dominio_esatto, scarti.dom_norm),
                      'ente_pubblico', nivult_wd_ente_pubblico(
                          coalesce(nivult_wd_company_domain(primary_domain),
                                   lower(trim(primary_domain)))),
                      'dominio_corrobora', nivult_wd_corrobora(
                          primary_domain, nome, trade_name, legal_name,
                          scarti.dominio_esatto),
                      'nome_combacia', nivult_wd_nome_combacia(
                          nome, trade_name, legal_name, scarti.dominio_esatto,
                          scarti.dom_norm))) AS evidence
         FROM (
           SELECT b.*,
                  (nivult_wd_company_domain(primary_domain) IS NOT NULL)
                      AS dominio_esatto,
                  coalesce(nivult_wd_company_domain(primary_domain),
                           lower(trim(primary_domain))) AS dom_norm,
                  CASE
                    WHEN chiave = 'lei' AND (nivult_wd_non_impresa_lei(p31)
                         OR (impresa_collegata IS NOT NULL
                             AND NOT nivult_wd_impresa(p31)))
                         THEN 'item_non_impresa'
                    WHEN chiave = 'dominio'
                         AND nivult_wd_lei_non_coincide(golden_lei, lei)
                         THEN 'lei_non_coincide'
                    WHEN chiave = 'dominio' AND NOT nivult_wd_impresa(p31)
                         THEN 'item_non_impresa'
                    WHEN chiave = 'dominio' AND nivult_wd_sito_condiviso(sito)
                         THEN 'sito_condiviso'
                    WHEN chiave = 'dominio'
                         AND nivult_wd_gia_registrato(registry_country, registry_id,
                                                      nome, trade_name, legal_name,
                                                      dominio_esatto, dom_norm)
                         THEN 'golden_gia_registrato'
                    WHEN chiave = 'dominio'
                         AND hq_country IS NOT NULL AND paese IS NOT NULL
                         AND upper(trim(hq_country)) <> upper(trim(paese))
                         THEN 'paese_non_coincide'
                    WHEN chiave = 'dominio'
                         AND (nivult_wd_ente_pubblico(
                                  coalesce(nivult_wd_company_domain(primary_domain),
                                           lower(trim(primary_domain))))
                              OR EXISTS (SELECT 1 FROM domini_membri dm
                                          WHERE dm.golden_id = b.golden_id
                                            AND nivult_wd_ente_pubblico(dm.dominio)))
                         THEN 'entita_non_ordinaria'
                    WHEN chiave = 'dominio'
                         AND NOT nivult_wd_corrobora(primary_domain, nome,
                                                     trade_name, legal_name,
                                                     dominio_esatto)
                         THEN 'dominio_non_corrobora'
                    WHEN chiave = 'dominio'
                         AND (trade_name IS NOT NULL OR legal_name IS NOT NULL)
                         AND NOT nivult_wd_nome_combacia(nome, trade_name,
                                                         legal_name,
                                                         dominio_esatto, dom_norm)
                         THEN 'nome_attuale_non_corrobora'
                  END AS motivo
             FROM _base b
         ) scarti
         LEFT JOIN _dg dg
           ON dg.dom_norm = coalesce(nivult_wd_company_domain(primary_domain),
                                     lower(trim(primary_domain)))
         LEFT JOIN _conf_lei cl ON cl.lei_norm = scarti.lei_norm""",
]

# DuckDB non vede il modulo Python dentro il SQL: la fonte entra come
# costante testuale nel json_object.
_FONTE_SQL = FONTE.replace("'", "''")
_SQL_MATCH_WD = [s.replace("FONTE_FISSA", f"'{_FONTE_SQL}'") for s in _SQL_MATCH_WD]


def esegui_match(con: duckdb.DuckDBPyConnection) -> dict:
    for sql in _SQL_MATCH_WD:
        con.execute(sql)
    righe = con.execute(
        "SELECT status, coalesce(motivo, '-'), count(*) FROM wikidata_match_candidates "
        "GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
    return {f"{s}/{m}": n for s, m, n in righe}


def match(workdir: Path) -> dict:
    inizio = time.perf_counter()
    carica_classe_impresa(workdir)
    con = _apri_duckdb(workdir)
    try:
        conteggi = esegui_match(con)
    finally:
        con.close()
    log.info("match wikidata: %s (%ss)", conteggi,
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
            "candidati_item": con.execute(
                "SELECT count(*) FROM wikidata_candidates").fetchone()[0],
            "candidati_con_lei": con.execute(
                "SELECT count(*) FROM wikidata_candidates WHERE lei IS NOT NULL "
                "AND trim(lei) <> ''").fetchone()[0],
            "candidati_con_sito": con.execute(
                "SELECT count(*) FROM wikidata_candidates WHERE sito IS NOT NULL "
                "AND trim(sito) <> ''").fetchone()[0],
            "golden_con_match": con.execute(
                "SELECT count(DISTINCT golden_id) FROM wikidata_match_candidates"
            ).fetchone()[0],
        }
        per_status = {f"{s}/{m}": n for s, m, n in con.execute(
            "SELECT status, coalesce(motivo, '-'), count(*) FROM wikidata_match_candidates "
            "GROUP BY 1, 2 ORDER BY 1, 2").fetchall()}
        cop = con.execute("""
            SELECT count(*),
              count(*) FILTER (chiave = 'lei'),
              count(*) FILTER (dipendenti IS NOT NULL AND (size_range IS NULL OR trim(size_range) = '')),
              count(*) FILTER (settore IS NOT NULL AND (industry IS NULL OR trim(industry) = '')),
              count(*) FILTER (fondata IS NOT NULL AND founded_date IS NULL),
              count(*) FILTER (isin IS NOT NULL),
              count(*) FILTER (linkedin IS NOT NULL AND (linkedin_url IS NULL OR trim(linkedin_url) = '')),
              count(*) FILTER (paese IS NOT NULL AND hq_country IS NULL),
              count(*) FILTER (paese IS NOT NULL AND hq_country IS NOT NULL
                               AND upper(trim(hq_country)) <> upper(trim(paese)))
            FROM wikidata_match_candidates WHERE status = 'accettato'""").fetchone()
        copertura = dict(zip(
            ("match", "per_lei", "size_range", "industry", "fondata", "isin",
             "linkedin_url", "hq_country", "disaccordo_paese"), cop, strict=True))
        campione = _campione(con)
    finally:
        con.close()
    risultato = {
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
        "fonte": FONTE,
        "base": base,
        "match": per_status,
        "copertura": copertura,
        "campione": campione,
        "risorse": {"secondi": round(time.perf_counter() - inizio, 1),
                    "max_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024},
    }
    _scrivi_report(workdir, risultato)
    return risultato


def _tld_sql() -> str:
    return "(" + ", ".join(f"'{t}'" for t in sorted(_TLD_GENERICI)) + ")"


def _campione(con: duckdb.DuckDBPyConnection, n_casuali: int = 30,
              n_rischiosi: int = 20, n_esclusi: int = 5) -> list[dict]:
    """30 accettati casuali (md5 deterministico) + i piu' rischiosi (match
    solo per dominio: senza paese Golden, nome item monoparola, ccTLD
    dominio != paese item) + esclusi per ogni motivo."""
    righe: list[dict] = []

    def aggiungi(rows: list, strato: str) -> None:
        for r in rows:
            (gid, qid, chiave, nome, sito, paese_item, settore, dipendenti,
             trade, legal, gdom, paese_g, stato, motivo) = r
            righe.append({
                "golden_id": gid, "qid": qid, "chiave": chiave,
                "nome_item": nome, "sito": sito, "paese_item": paese_item,
                "settore": settore, "dipendenti": dipendenti,
                "trade_name": trade, "legal_name": legal,
                "golden_dominio": gdom, "paese_golden": paese_g,
                "status": stato, "motivo": motivo, "strato": strato,
                "giudizio": None,
            })

    colonne = """golden_id, qid, chiave, nome, sito, paese, settore, dipendenti,
                 trade_name, legal_name, primary_domain, hq_country, status, motivo"""
    aggiungi(con.execute(f"""
        SELECT {colonne} FROM wikidata_match_candidates
         WHERE status = 'accettato'
         ORDER BY md5(golden_id || qid) LIMIT {n_casuali}""").fetchall(), "A-casuale")
    aggiungi(con.execute(f"""
        SELECT {colonne} FROM wikidata_match_candidates
         WHERE status = 'accettato' AND chiave = 'dominio'
           AND (hq_country IS NULL
                OR nivult_wd_monoparola(nome)
                OR (length(nivult_wd_cctld_paese(regexp_extract(sito, '([a-z]+)$', 1))) = 2
                    AND lower(regexp_extract(sito, '([a-z]+)$', 1)) NOT IN {_tld_sql()}
                    AND paese IS NOT NULL
                    AND upper(nivult_wd_cctld_paese(regexp_extract(sito, '([a-z]+)$', 1)))
                        <> upper(paese)))
         ORDER BY md5(golden_id || qid || 'rischio') LIMIT {n_rischiosi}""").fetchall(), "B-rischioso")
    for (motivo,) in con.execute(
            "SELECT DISTINCT motivo FROM wikidata_match_candidates "
            "WHERE status = 'scartato' AND motivo IS NOT NULL ORDER BY 1").fetchall():
        aggiungi(con.execute(f"""
            SELECT {colonne} FROM wikidata_match_candidates
             WHERE status = 'scartato' AND motivo = ?
             ORDER BY md5(golden_id || qid || 'escluso') LIMIT {n_esclusi}""",
            (motivo,)).fetchall(), f"C-escluso:{motivo}")
    return righe


def _scrivi_report(workdir: Path, r: dict) -> None:
    (workdir / f"{REPORT_NOME}.json").write_text(
        json.dumps(r, indent=1, ensure_ascii=False, default=str))
    base, match, cop = r["base"], r["match"], r["copertura"]
    righe_match = "\n".join(f"| {k} | {v} |" for k, v in sorted(match.items()))
    campione_md = "\n".join(
        "| {strato} | {chiave} | {qid} | {sito} | {nome_item} | {trade_name} / {legal_name} | "
        "{paese_item} / {paese_golden} |".format(**{
            k: (str(v)[:60] if v is not None else "")
            for k, v in x.items() if k in {
                "strato", "chiave", "qid", "sito", "nome_item", "trade_name",
                "legal_name", "paese_item", "paese_golden"}})
        for x in r["campione"])
    md = f"""# Report Wikidata — match LEI/dominio sui Golden (dry-run)

Generato: {r['generato_at']} — fonte: {r['fonte']}

## 1. Base
- Golden attivi: **{base['golden_attivi']}** (company: **{base['golden_company']}**)
- Item candidati: **{base['candidati_item']}** (con P1278/LEI: **{base['candidati_con_lei']}**, con P856/sito: **{base['candidati_con_sito']}**)
- Golden con match candidato: **{base['golden_con_match']}**

## 2. Match per status/motivo
| status/motivo | n |
|---|---|
{righe_match}

## 3. Copertura sugli accettati
| voce | n |
|---|---|
| match accettati | {cop['match']} |
| di cui per LEI esatto (P1278) | {cop['per_lei']} |
| size_range oggi NULL (Wikidata la riempirebbe) | {cop['size_range']} |
| industry oggi NULL (Wikidata la riempirebbe) | {cop['industry']} |
| founded_date oggi NULL (Wikidata la riempirebbe) | {cop['fondata']} |
| ISIN presente (campo nuovo) | {cop['isin']} |
| linkedin_url oggi NULL (Wikidata la riempirebbe) | {cop['linkedin_url']} |
| hq_country oggi NULL (Wikidata la riempirebbe) | {cop['hq_country']} |
| disaccordo paese Golden!=item fra accettati | {cop['disaccordo_paese']} |

## 4. Risorse
```json
{json.dumps(r['risorse'], indent=1)}
```

## 5. Campione di {len(r['campione'])} righe (selezione deterministica, giudizio in revisione)
| strato | chiave | qid | sito item | nome item | Golden trade/legal | paese item/Golden |
|---|---|---|---|---|---|---|
{campione_md}
"""
    (workdir / f"{REPORT_NOME}.md").write_text(md)


# ── esporta accettati ────────────────────────────────────────────────
def _catalogo_workdir(workdir: Path) -> dict[str, dict] | None:
    """Cache grezza wbgetentities del workdir (entita.json + ausiliarie.json),
    la stessa sorgente con cui il fetch arricchisce i candidati: qui l'export
    la riusa per risolvere TUTTE le P159 di un item (regola sede multipla).
    None se i file mancano: l'export torna alle colonne gia' in DuckDB."""
    entita_p, aus_p = workdir / "entita.json", workdir / "ausiliarie.json"
    if not (entita_p.is_file() and aus_p.is_file()):
        return None
    ausiliarie = json.loads(aus_p.read_text(encoding="utf-8"))
    entita = json.loads(entita_p.read_text(encoding="utf-8"))
    return {**ausiliarie, **entita}


def esporta_accettati(workdir: Path) -> dict:
    con = _apri_duckdb(workdir)
    catalogo = _catalogo_workdir(workdir)
    if catalogo is None:
        log.warning("esporta accettati: cache entita/ausiliarie assente in %s "
                    "— paese_sede non ricomputato (regola P159 multipla non "
                    "applicata)", workdir)
    percorso = workdir / EXPORT_NOME
    provenienza = {"fonte": FONTE,
                   "esportato_at": dt.datetime.now(dt.UTC).isoformat()}
    viste: set[tuple[str, str]] = set()
    n = 0
    try:
        cur = con.execute("""
            SELECT golden_id, qid, chiave, nome, sito, p31, settore, dipendenti,
                   dipendenti_anno, fondata, paese, capogruppo, isin, linkedin,
                   sede, descrizione, provenienza, paese_sede, evidence,
                   trade_name, legal_name, primary_domain, hq_country,
                   founded_date, industry, size_range, linkedin_url
              FROM wikidata_match_candidates
             WHERE status = 'accettato'
             ORDER BY golden_id, qid""")
        with percorso.open("w", encoding="utf-8") as f:
            while True:
                lotti = cur.fetchmany(5000)
                if not lotti:
                    break
                for r in lotti:
                    (golden_id, qid, chiave, nome, sito, p31, settore, dipendenti,
                     dipendenti_anno, fondata, paese, capogruppo, isin, linkedin,
                     sede, descrizione, _provenienza_c, paese_sede,
                     evidence, trade_name, legal_name,
                     primary_domain, hq_country, founded_date, _industry,
                     _size_range, _linkedin_url) = r
                    chiave_export = (golden_id, qid)
                    if chiave_export in viste:
                        raise RuntimeError(f"export non 1:1: coppia duplicata {chiave_export}")
                    viste.add(chiave_export)
                    # regola sede multipla (decisione Giuseppe 13/12):
                    # paese_sede viene ricomputato su TUTTE le P159 dell'item
                    # dalla cache grezza; piu' P159 in paesi diversi -> sede
                    # ambigua: paese_sede None + flag (nessun claim
                    # hq_country dalla riga valore). Senza cache: colonne
                    # DuckDB del match (prima P159), regola non applicata.
                    paese_sede_export = paese_sede
                    ambiguo_export = False
                    if catalogo is not None:
                        item_ent = catalogo.get(str(qid)) or {}
                        p159 = _qid_tutti(item_ent.get("claims") or {}, "P159")
                        if p159:
                            paese_sede_export, ambiguo_export = paesi_da_sede(
                                p159, catalogo)
                    wd_export = {"nome": nome, "sito": sito, "p31": p31,
                                 "settore": settore, "dipendenti": dipendenti,
                                 "dipendenti_anno": dipendenti_anno,
                                 "fondata": fondata, "paese": paese,
                                 "capogruppo": capogruppo, "isin": isin,
                                 "linkedin": linkedin, "sede": sede,
                                 "descrizione": descrizione,
                                 "paese_sede": paese_sede_export}
                    if ambiguo_export:
                        wd_export["paese_sede_ambiguo"] = True
                    f.write(json.dumps({
                        "golden_id": golden_id, "qid": qid, "chiave": chiave,
                        "wikidata": wd_export,
                        "golden": {"trade_name": trade_name, "legal_name": legal_name,
                                   "primary_domain": primary_domain,
                                   "hq_country": hq_country,
                                   "founded_date": founded_date},
                        "evidence": json.loads(evidence) if evidence else {},
                        "provenienza": provenienza,
                    }, ensure_ascii=False) + "\n")
                    n += 1
    finally:
        con.close()
    meta = {"righe": n, "file": EXPORT_NOME, "provenienza": provenienza}
    (workdir / "export-accettati-wikidata.meta.json").write_text(
        json.dumps(meta, indent=1, ensure_ascii=False))
    log.info("export accettati wikidata: %s righe", n)
    return meta


# ── selezione 1 QID per Golden + lista di esclusione versionata ──────
def carica_esclusioni(percorso: Path | None = None) -> dict[tuple[str, str], dict]:
    path = percorso or ESCLUSIONI_DEFAULT
    if not path.is_file():
        if percorso is not None:
            raise SystemExit(f"lista esclusioni non trovata: {path}")
        return {}
    voci = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(voci, list):
        raise TypeError(f"lista esclusioni non valida (atteso array): {path}")
    out: dict[tuple[str, str], dict] = {}
    for voce in voci:
        gid = str(uuid.UUID(str(voce["golden_id"])))
        qid = str(voce["qid"])
        if not re.fullmatch(r"Q[1-9][0-9]*", qid) or not str(voce.get("motivo") or "").strip():
            raise ValueError(f"voce di esclusione incompleta/non valida: {voce}")
        out[(gid, qid)] = dict(voce)
    return out


def carica_scelte(percorso: Path | None = None) -> dict[str, dict]:
    """Scelte di voce fissate a mano (golden_id -> QID), file versionato:
    vincono sullo spareggio automatico (decisione Giuseppe 13/12/2026).
    Una voce e' valida solo se il QID e' fra i candidati ACCETTATI di quel
    Golden: qui si valida solo la forma; l'appartenenza ai candidati e'
    verificata da `seleziona_un_qid_per_golden`, che fallisce chiuso."""
    path = percorso or SCELTE_DEFAULT
    if not path.is_file():
        if percorso is not None:
            raise SystemExit(f"file scelte manuali non trovato: {path}")
        return {}
    voci = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(voci, list):
        raise TypeError(f"file scelte non valido (atteso array): {path}")
    out: dict[str, dict] = {}
    for voce in voci:
        gid = str(uuid.UUID(str(voce["golden_id"])))
        qid = str(voce["qid"])
        if not re.fullmatch(r"Q[1-9][0-9]*", qid) or not str(voce.get("motivo") or "").strip():
            raise ValueError(f"voce di scelta manuale incompleta/non valida: {voce}")
        out[gid] = dict(voce)
    return out


def campi_valorizzati(wd: Mapping[str, Any]) -> int:
    return sum(1 for c in CAMPI_ITEM if wd.get(c) not in (None, "", []))


def _chiave_ordinamento_qid(r: Mapping[str, Any]) -> tuple[int, int, int]:
    """1) chiave LEI batte dominio; 2) piu' campi valorizzati; 3) QID numerico
    piu' basso (deterministico, nessun pareggio possibile fra QID distinti)."""
    return (
        0 if r.get("chiave") == "lei" else 1,
        -campi_valorizzati(r.get("wikidata") or {}),
        int(str(r["qid"])[1:]),
    )


def seleziona_un_qid_per_golden(
    righe: Iterable[dict], esclusioni: Mapping[tuple[str, str], dict] | None = None,
    scelte: Mapping[str, dict] | None = None,
) -> tuple[list[dict], dict[str, Any]]:
    escl = carica_esclusioni() if esclusioni is None else esclusioni
    scel = carica_scelte() if scelte is None else scelte
    per_golden: dict[str, list[dict]] = defaultdict(list)
    esclusi: list[dict] = []
    letti = 0
    for r in righe:
        letti += 1
        gid = str(r["golden_id"])
        qid = str(r["qid"])
        if (gid, qid) in escl:
            esclusi.append({
                "golden_id": gid, "qid": qid,
                "motivo": escl[(gid, qid)]["motivo"],
            })
            continue
        per_golden[gid].append(r)
    # scelte manuali (decisione Giuseppe 13/12/2026): vincono sullo
    # spareggio automatico, ma SOLO se il QID scelto e' fra i candidati
    # accettati di quel Golden: altrimenti fail-closed (meglio non scrivere
    # che puntare alla voce sbagliata).
    scelte_applicate: list[dict] = []
    scelte_non_valide: list[dict] = []
    scelta_riga: dict[str, dict] = {}
    for gid, voce in sorted(scel.items()):
        qid = str(voce["qid"])
        candidati = per_golden.get(gid) or []
        prescelto = next((c for c in candidati if str(c["qid"]) == qid), None)
        if prescelto is not None:
            scelta_riga[gid] = prescelto
            scelte_applicate.append({"golden_id": gid, "qid": qid,
                                     "motivo": voce["motivo"]})
        else:
            scelte_non_valide.append({
                "golden_id": gid, "qid": qid,
                "accettati_di_questo_golden": [str(c["qid"]) for c in candidati],
            })
    if scelte_non_valide:
        raise SystemExit(
            "scelta manuale Wikidata non valida (QID non fra gli accettati "
            "del Golden): " + json.dumps(scelte_non_valide, ensure_ascii=False))
    scelti: list[dict] = []
    multi: list[dict] = []
    for gid in sorted(per_golden):
        candidati = sorted(per_golden[gid], key=_chiave_ordinamento_qid)
        manuale = scelta_riga.get(gid)
        scelto = dict(manuale) if manuale is not None else dict(candidati[0])
        scelto["_n_candidati"] = len(candidati)
        scelti.append(scelto)
        if len(candidati) > 1:
            ordinati = ([manuale] + [c for c in candidati if c is not manuale]) \
                if manuale is not None else candidati
            multi.append({
                "golden_id": gid,
                "nome_golden": (scelto.get("golden") or {}).get("trade_name"),
                "scelto": scelto["qid"],
                "scartati": [c["qid"] for c in ordinati[1:]],
                "classifica": [
                    {"qid": c["qid"], "chiave": c["chiave"],
                     "campi_valorizzati": campi_valorizzati(c.get("wikidata") or {})}
                    for c in ordinati
                ],
            })
    stats = {
        "letti": letti,
        "esclusi": esclusi,
        "multi_qid": multi,
        "scelte_manuali": scelte_applicate,
        "abbinamenti": len(scelti),
        "golden": len(per_golden),
    }
    return scelti, stats


def riga_valore_da_export(m: Mapping[str, Any], *, aggiornato: str) -> dict[str, Any]:
    gid = str(m["golden_id"])
    qid = str(m["qid"])
    if not re.fullmatch(r"Q[1-9][0-9]*", qid):
        raise ValueError(f"QID non valido: {qid}")
    chiave = m.get("chiave")
    evidence = dict(m.get("evidence") or {})
    ancora = wikidata_merge_ancora(
        chiave, lei=evidence.get("lei_golden"),
        dominio=(m.get("golden") or {}).get("primary_domain"),
    )
    if not ancora:
        raise ValueError(f"ancora non derivabile per {gid}/{qid} (chiave={chiave})")
    wd = m.get("wikidata") or {}
    dip = wd.get("dipendenti")
    anno = wd.get("dipendenti_anno")
    evidence["n_candidati"] = int(m.get("_n_candidati") or 1)
    if m.get("provenienza") is not None:
        evidence["provenienza"] = m["provenienza"]
    # ── paese della riga valore (decisione Giuseppe 13/12/2026): hq_country
    # = paese (P17->P297) della localita' in P159 quando l'item la dichiara;
    # solo se P159 manca si usa il P17 dell'item (logica attuale: singola
    # ISO-2, stringhe multi-paese o non ISO non emettono claim). Piu' P159
    # in paesi DIVERSI = sede ambigua: nessun paese, nessun claim hq_country
    # (flag dall'export, calcolato su tutte le P159). P159 presente ma non
    # risolvibile (localita' fuori cache): nessun paese — «nel dubbio: non
    # scrivere». Il P17 grezzo resta in evidence.
    paese_p17 = wd.get("paese")
    sede_presente = bool(str(wd.get("sede") or "").strip())
    paese_sede = str(wd.get("paese_sede") or "").strip() or None
    if sede_presente:
        evidence["paese_regola"] = "p159"
        if wd.get("paese_sede_ambiguo"):
            evidence["paese_p159_ambiguo"] = True
            paese_valore = None
        else:
            paese_valore = paese_sede
            if not paese_valore:
                evidence["paese_p159_non_risolto"] = True
    else:
        evidence["paese_regola"] = "p17"
        paese_valore = paese_p17
    evidence["paese_item_p17"] = paese_p17
    # ── settore: i token rimasti grezzi ^Q\d+$ (etichetta assente su
    # Wikidata alla data del fetch autorizzato) si scartano; se non resta
    # nulla il claim industry non si genera. Il grezzo resta in evidence.
    settore_pulito = pulisci_settore(wd.get("settore"))
    if settore_pulito != (wd.get("settore") or None):
        evidence["settore_raw"] = wd.get("settore")
    # ── indizi di filiale/ramo nazionale (headcount mai; hq_country solo
    # col Golden gia' provvisto di paese e secondo la regola stretta).
    motivi_filiale = indizi_filiale(m.get("golden"), wd)
    if motivi_filiale:
        evidence["filiale"] = motivi_filiale
        evidence["filiale_blocca_hq_country"] = filiale_blocca_hq_country(motivi_filiale)
    return {
        "golden_id": gid,
        "qid": qid,
        "chiave": chiave,
        "ancora": ancora,
        "nome": wd.get("nome"),
        "paese": paese_valore,
        "fondata": wd.get("fondata"),
        "dipendenti": int(dip) if dip not in (None, "") else None,
        "dipendenti_anno": int(anno) if anno not in (None, "") else None,
        "settore": settore_pulito,
        "isin": wd.get("isin"),
        "linkedin": wd.get("linkedin"),
        "capogruppo": wd.get("capogruppo"),
        "sede": wd.get("sede"),
        "descrizione": wd.get("descrizione"),
        "sito": wd.get("sito"),
        "p31": wd.get("p31"),
        "n_candidati": int(m.get("_n_candidati") or 1),
        "fonte": FONTE,
        "merge": MERGE_MARKER,
        "evidence": evidence,
        "aggiornato": aggiornato,
    }


def prepara_valori_scelta(
    righe: Iterable[dict], esclusioni: Mapping[tuple[str, str], dict] | None = None,
    scelte: Mapping[str, dict] | None = None,
    *, aggiornato: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    scelti, selezione = seleziona_un_qid_per_golden(righe, esclusioni, scelte)
    ts = aggiornato or dt.datetime.now(dt.UTC).isoformat()
    return [riga_valore_da_export(m, aggiornato=ts) for m in scelti], selezione


def _itera_export(percorso: Path):
    with percorso.open(encoding="utf-8") as f:
        for riga in f:
            if riga.strip():
                yield json.loads(riga)


def esporta_valori(workdir: Path, export_path: Path | None = None) -> dict:
    """Materializza in CSV i valori 1-QID-per-Golden (stessa funzione usata
    da --applica) per la prova a secco del build senza scrivere su Postgres."""
    import hashlib

    percorso = export_path or workdir / EXPORT_NOME
    if not percorso.is_file():
        raise SystemExit(f"export non trovato: {percorso} — prima --esporta-accettati")
    valori, selezione = prepara_valori_scelta(_itera_export(percorso))
    out = workdir / VALORI_NOME
    with out.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(VALORI_COLONNE))
        writer.writeheader()
        for v in valori:
            writer.writerow({
                **{k: ("" if v[k] is None else v[k]) for k in VALORI_COLONNE},
                "evidence": json.dumps(v["evidence"], ensure_ascii=False, sort_keys=True),
            })
    meta = {
        "file": VALORI_NOME,
        "sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
        **selezione,
    }
    (workdir / "valori-scrittura-wikidata.meta.json").write_text(
        json.dumps(meta, indent=1, ensure_ascii=False))
    log.info("valori scrittura wikidata: %s righe (%s esclusi, %s multi-QID)",
             len(valori), len(selezione["esclusi"]), len(selezione["multi_qid"]))
    return meta


# ── merge: applica / annulla (DRY-RUN di default) ────────────────────
_SQL_TABELLE_MERGE = """
SELECT to_regclass('public.wikidata_match_candidates') IS NOT NULL,
       to_regclass('public.wikidata_merge_values') IS NOT NULL
"""


def _verifica_schema_merge(cur) -> None:
    cur.execute(_SQL_TABELLE_MERGE)
    has_candidates, has_values = cur.fetchone()
    if not has_candidates or not has_values:
        raise SystemExit(
            "mancano tabelle del merge Wikidata: applicare prima le migrazioni "
            "0134 e 0135 (`python -m nivult.migrate up --scope ats`)")


_SQL_INSERT_CANDIDATO = """
INSERT INTO wikidata_match_candidates (golden_id, qid, chiave, status,
    motivo, confidence, evidence, fonte, merge)
VALUES (%(golden_id)s, %(qid)s, %(chiave)s, %(status)s,
    %(motivo)s, %(confidence)s, %(evidence)s::jsonb, %(fonte)s, %(merge)s)
ON CONFLICT (golden_id, qid) DO NOTHING
"""

_SQL_INSERT_VALORE = """
INSERT INTO wikidata_merge_values (
    golden_id, qid, chiave, ancora, nome, paese, fondata, dipendenti,
    dipendenti_anno, settore, isin, linkedin, capogruppo, sede, descrizione,
    sito, p31, n_candidati, fonte, merge, evidence, aggiornato
) VALUES (
    %(golden_id)s, %(qid)s, %(chiave)s, %(ancora)s, %(nome)s, %(paese)s,
    %(fondata)s, %(dipendenti)s, %(dipendenti_anno)s, %(settore)s, %(isin)s,
    %(linkedin)s, %(capogruppo)s, %(sede)s, %(descrizione)s, %(sito)s,
    %(p31)s, %(n_candidati)s, %(fonte)s, %(merge)s, %(evidence)s::jsonb,
    %(aggiornato)s
)
"""


def _lotti(valori: list[dict], batch_size: int):
    for i in range(0, len(valori), batch_size):
        yield valori[i:i + batch_size]


def applica(workdir: Path, dsn: str, *, conferma: bool = False,
            backup_file: str | None = None, export_path: Path | None = None,
            batch_size: int = 5000) -> dict:
    """DRY-RUN di default (nessuna connessione al DB): applica esclusioni e
    regola 1-QID-per-Golden e conta le righe. Con --conferma (dopo
    verifica_backup + migrazioni 0134/0135) scrive candidati e valori in
    UNICA transazione; la riesecuzione sostituisce i valori 'wikidata:merge'
    precedenti, cosi' un'esclusione aggiunta non lascia righe orfane."""
    if conferma:
        gleif_merge.verifica_backup(backup_file)
    percorso = export_path or workdir / EXPORT_NOME
    if not percorso.is_file():
        raise SystemExit(f"export non trovato: {percorso} — prima --esporta-accettati")
    valori, selezione = prepara_valori_scelta(_itera_export(percorso))
    da_scrivere: dict | None = None
    scritti: dict | None = None
    if not conferma:
        da_scrivere = {"candidati": len(valori)}
    else:
        with psycopg.connect(dsn, autocommit=True) as con, con.cursor() as cur:
            _verifica_schema_merge(cur)
            scritti = {"candidati": 0, "valori": 0, "valori_sostituiti": 0}
            with con.transaction():
                scritti["valori_sostituiti"] = cur.execute(
                    "DELETE FROM wikidata_merge_values WHERE merge = %s",
                    (MERGE_MARKER,)).rowcount
                for lotto in _lotti(valori, batch_size):
                    cur.executemany(_SQL_INSERT_CANDIDATO, [
                        {
                            "golden_id": uuid.UUID(v["golden_id"]),
                            "qid": v["qid"], "chiave": v["chiave"],
                            "status": "accettato", "motivo": None,
                            "confidence": 1.0,
                            "evidence": json.dumps(
                                v["evidence"], ensure_ascii=False),
                            "fonte": v["fonte"], "merge": v["merge"],
                        }
                        for v in lotto
                    ])
                    scritti["candidati"] += len(lotto)
                    cur.executemany(_SQL_INSERT_VALORE, [
                        {**v, "golden_id": uuid.UUID(v["golden_id"]),
                         "evidence": json.dumps(v["evidence"], ensure_ascii=False)}
                        for v in lotto
                    ])
                    scritti["valori"] += len(lotto)
                cur.execute(
                    "SELECT count(*) FROM wikidata_merge_values WHERE merge = %s",
                    (MERGE_MARKER,))
                presenti = cur.fetchone()[0]
                if presenti != len(valori):
                    raise RuntimeError(
                        f"wikidata_merge_values: attese {len(valori)} righe, "
                        f"trovate {presenti} — rollback transazione")
    report = {
        "conferma": conferma, "backup_file": backup_file if conferma else None,
        "export": str(percorso),
        "da_scrivere": da_scrivere, "valori": len(valori),
        "selezione": selezione, "scritti": scritti,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    nome = "applica-wikidata-report.json" if conferma else "applica-wikidata-dryrun.json"
    (workdir / nome).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    log.info("applica wikidata (conferma=%s): %s", conferma,
             scritti if conferma else da_scrivere)
    return report


# Predicato univoco dei claim pubblicati dal merge in company_claims:
# claims_from_wikidata_merge emette source='wikidata' con entity_key
# 'wikidata-merge:<golden_id>' (company_resolution.WIKIDATA_MERGE_PREFIX).
# Il vecchio canale `organizations` ha entity_key 'domain:<dominio>' (13
# claim su domain:abbvie.com e domain:accor.com) e NON viene mai toccato.
_WHERE_CLAIM_MERGE = "source = %s AND entity_key LIKE %s"
_PARAMS_CLAIM_MERGE = ("wikidata", f"{WIKIDATA_MERGE_PREFIX}%")


def _conteggi_annulla(cur) -> dict:
    cur.execute("SELECT count(*) FROM wikidata_match_candidates WHERE merge = %s",
                (MERGE_MARKER,))
    candidati = cur.fetchone()[0]
    cur.execute("SELECT to_regclass('public.wikidata_merge_values')")
    valori = None
    if cur.fetchone()[0] is not None:
        cur.execute("SELECT count(*) FROM wikidata_merge_values WHERE merge = %s",
                    (MERGE_MARKER,))
        valori = cur.fetchone()[0]
    cur.execute(
        f"SELECT count(*) FROM company_claims WHERE {_WHERE_CLAIM_MERGE}",
        _PARAMS_CLAIM_MERGE)
    claim_pubblicati = cur.fetchone()[0]
    return {"candidati": candidati, "valori": valori,
            "claim_pubblicati": claim_pubblicati}


def annulla(workdir: Path, dsn: str, *, conferma: bool = False,
            backup_file: str | None = None) -> dict:
    """Rollback chirurgico: DELETE di candidati, valori (marcatore
    merge='wikidata:merge') E claim pubblicati in company_claims
    (source='wikidata' AND entity_key LIKE 'wikidata-merge:%') in UNICA
    transazione. DRY-RUN di default (conta le tre impronte in sola lettura);
    con --conferma verifica backup e che tutte e tre tornino a zero. Dopo
    l'annulla rieseguire il build shadow per ripubblicare companies_golden
    senza i valori del merge (sync_claims_csv e' solo upsert)."""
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
                eseguito = {
                    "candidati": cur.execute(
                        "DELETE FROM wikidata_match_candidates WHERE merge = %s",
                        (MERGE_MARKER,)).rowcount,
                    "valori": cur.execute(
                        "DELETE FROM wikidata_merge_values WHERE merge = %s",
                        (MERGE_MARKER,)).rowcount,
                    "claim_pubblicati": cur.execute(
                        f"DELETE FROM company_claims WHERE {_WHERE_CLAIM_MERGE}",
                        _PARAMS_CLAIM_MERGE).rowcount,
                }
            dopo = _conteggi_annulla(cur)
            if any(dopo.values()):
                raise RuntimeError(
                    f"annulla non pulito, impronte residue: {dopo} — STOP")
    report = {
        "conferma": conferma, "backup_file": backup_file if conferma else None,
        "impronte_prima": prima, "eseguito": eseguito, "impronte_dopo": dopo,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    nome = "annulla-wikidata-report.json" if conferma else "annulla-wikidata-dryrun.json"
    (workdir / nome).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    log.info("annulla wikidata (conferma=%s): prima=%s eseguito=%s",
             conferma, prima, eseguito)
    return report


def _dsn_ats() -> str:
    return gleif_bulk._dsn_ats()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="wikidata_merge", description=__doc__.splitlines()[0])
    ap.add_argument("--workdir", default=os.environ.get("WIKIDATA_WORKDIR", WORKDIR_DEFAULT))
    ap.add_argument("--staging", action="store_true")
    ap.add_argument("--match", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--refresh-snapshot", action="store_true")
    ap.add_argument("--candidati", default=None,
                    help="CSV dei candidati Wikidata (default: snapshot/wikidata_candidates.csv)")
    ap.add_argument("--dsn", default=None)
    ap.add_argument("--esporta-accettati", action="store_true")
    ap.add_argument("--esporta-valori", action="store_true")
    ap.add_argument("--applica", action="store_true")
    ap.add_argument("--annulla", action="store_true")
    ap.add_argument("--conferma", action="store_true")
    ap.add_argument("--backup-file", default=None)
    ap.add_argument("--batch-size", type=int, default=5000)
    args = ap.parse_args(argv)
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    if args.esporta_accettati:
        esporta_accettati(workdir)
    if args.esporta_valori:
        esporta_valori(workdir)
    if args.applica or args.annulla:
        dsn = args.dsn or _dsn_ats()
        if args.applica:
            applica(workdir, dsn, conferma=args.conferma,
                    backup_file=args.backup_file, batch_size=args.batch_size)
        if args.annulla:
            annulla(workdir, dsn, conferma=args.conferma, backup_file=args.backup_file)
        return 0
    if args.esporta_accettati or args.esporta_valori:
        return 0
    dsn = args.dsn or _dsn_ats()
    tutte = not (args.staging or args.match or args.report)
    if args.staging or tutte:
        staging(workdir, dsn, refresh=args.refresh_snapshot,
                candidati=Path(args.candidati) if args.candidati else None)
    if args.match or tutte:
        match(workdir)
    if args.report or tutte:
        report(workdir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
