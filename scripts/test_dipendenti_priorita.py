"""Banco della priorita' sui campi volatili (size/fascia dipendenti).

`aziende_dettagli.dipendenti()` e' l'UNICA funzione che decide dipendenti e
fascia per scheda ed export (21/09/2026): NON esiste una seconda regola da
allineare. Decisione Sprint 2 (Giuseppe, 11/12): la fascia PDL e' dichiarata
dall'azienda ma e' una fascia LinkedIn — PDL sta SOTTO Wikidata e sotto i
dati da sito/crawler e riempie solo i buchi, senza mai sovrascrivere una
fonte migliore gia' esportata. Questi test fissano l'ordine perche' un
refactor futuro non lo sposti per sbaglio.

Ordine atteso (aziende_dettagli.dipendenti): wikidata RECENTE (P585 >
2023) > sito > registro > dichiarato > wikidata vecchio/senza data (solo
come riempimento, col suo anno accanto) > fascia di registro > pdl (ultima
spiaggia). LIMITE DI ETA' P1128 (decisione Giuseppe 12/12, dopo il
campione E: Keolis 65.000 del 2019, LeoVegas 327 del 2016): wd piu' vecchio
di 3 anni NON vince su un'altra fonte presente; senza data = «eta'
ignota», cede a qualunque altra fonte e resta solo come riempimento.
"""
from __future__ import annotations

from nivult.ats.aziende_dettagli import ANNO_LIMITE_WD, dipendenti


def test_pdl_ultima_spiaggia():
    # nessuna fonte migliore: PDL riempie il buco
    best, da, _portata, size, size_da, _anno = dipendenti(
        None, None, None, None, None, None, "51-200")
    assert (best, da, size, size_da) == (None, None, "51-200", "pdl (free dataset)")
    # niente PDL: il buco resta buco, niente inventato
    assert dipendenti(None, None, None, None, None, None, None) == (
        None, None, None, None, None, None)


def test_wikidata_batte_pdl():
    # il numero del gruppo Wikidata vince sulla fascia PDL; senza anno e'
    # «eta' ignota» ma qui non c'e' NESSUNA altra fonte: resta con anno None
    best, da, portata, size, size_da, anno = dipendenti(
        None, None, None, 62000, None, None, "10001+")
    assert (best, da, portata) == (62000, "wikidata", "group")
    assert size == "10001+" and size_da == "wikidata"
    assert anno is None  # mai datato: si dichiara come tale


def test_sito_batte_pdl():
    # cio' che l'azienda dichiara sul proprio sito batte la fascia PDL
    best, da, _, size, size_da, _anno = dipendenti(
        None, 300, None, None, None, None, "51-200")
    assert (best, da) == (300, "sito")
    assert size == "201-500" and size_da == "sito"


def test_registro_e_dichiarato_battono_pdl():
    best, da, portata, *_ = dipendenti(50, None, None, None, None, None, "51-200")
    assert (best, da, portata) == (50, "registro", "legal_entity")
    best, da, portata, *_ = dipendenti(None, None, 12, None, None, None, "51-200")
    assert (best, da, portata) == (12, "dichiarato", "self_declared")


def test_fascia_registro_batte_pdl():
    # senza numeri ma con fascia di registro: la fascia registro vince su PDL
    *_, size, size_da, _anno = dipendenti(None, None, None, None, "11-50", None, "51-200")
    assert (size, size_da) == ("11-50", "registro (fascia)")


def test_insee_non_sovrascrive_fascia_dichiarata_pdl():
    # la correzione INSEE (GE/ETI) NON tocca una fascia dichiarata dall'azienda
    # (PDL): un dato dichiarato non si sovrascrive con una stima
    *_, size, size_da, _anno = dipendenti(None, None, None, None, None, "GE", "51-200")
    assert (size, size_da) == ("51-200", "pdl (free dataset)")
    *_, size, size_da, _anno = dipendenti(None, None, None, None, None, "ETI", "51-200")
    assert (size, size_da) == ("51-200", "pdl (free dataset)")
    # ma corretta il numero di un'unita' legale piccola con categoria GE/ETI
    *_, size, size_da, _anno = dipendenti(100, None, None, None, None, "GE", "51-200")
    assert (size, size_da) == ("5001-10000", "INSEE catégorie GE (impresa, non unità legale)")
    *_, size, size_da, _anno = dipendenti(100, None, None, None, None, "ETI", "51-200")
    assert (size, size_da) == ("1001-5000", "INSEE catégorie ETI (impresa, non unità legale)")


# ── LIMITE DI ETA' P1128 (decisione Giuseppe 12/12/2026) ─────────────
# Dopo il campione E della prova a secco: Keolis 65.000 (P585 2019), Kodak
# (Germania) 97.222 (2019), LeoVegas 327 (2016) — dati vecchi di gruppo che
# coprirebbero valori piu' recenti di altre fonti. Regola: P585 <= 2023 (piu'
# vecchio di 3 anni) NON vince se c'e' un'altra fonte; senza P585 = «eta'
# ignota», perde contro qualunque altra fonte; se resta (unica fonte) esce
# SEMPRE col suo anno nel sesto valore.

def test_wd_vecchio_cede_ad_altra_fonte_keolis():
    # Keolis 2019: wd vecchio + valore del sito -> vince il sito
    best, da, portata, _size, _size_da, anno = dipendenti(
        None, 1200, None, 65000, None, None, None, 2019)
    assert (best, da, portata) == (1200, "sito", "group")
    assert anno is None  # non e' uscito il wd: nessun anno da dichiarare
    # anche contro il registro
    best, da, *_ = dipendenti(1500, None, None, 65000, None, None, None, 2019)
    assert (best, da) == (1500, "registro")


def test_wd_vecchio_senza_altra_fonte_resta_con_anno_leovegas():
    # LeoVegas 2016: wd vecchio, nessun'altra fonte -> resta come riempimento
    # MA esce col suo anno (il consumatore vede che e' un 2016)
    best, da, portata, size, size_da, anno = dipendenti(
        None, None, None, 327, None, None, None, 2016)
    assert (best, da, portata) == (327, "wikidata", "group")
    assert anno == 2016
    assert size == "201-500" and size_da == "wikidata"


def test_wd_senza_data_eta_ignota():
    # P1128 senza P585 = «eta' ignota»: cede a QUALUNQUE altra fonte presente
    best, da, portata, *_ = dipendenti(500, None, None, 327, None)
    assert (best, da, portata) == (500, "registro", "legal_entity")
    best, da, *_ = dipendenti(None, 42, None, 327, None)
    assert (best, da) == (42, "sito")
    # senza altre fonti resta come riempimento, anno NULL dichiarato
    best, da, portata, _size, _size_da, _anno = dipendenti(
        None, None, None, 327, None)
    assert (best, da, portata) == (327, "wikidata", "group")
    assert _anno is None
    # una fascia PDL non e' una «fonte con valore»: wd senza data resta sopra
    best, da, *_ = dipendenti(None, None, None, 327, None, None, "51-200")
    assert (best, da) == (327, "wikidata")


def test_wd_recente_vince():
    # P585 recente (> 2023): wikidata vince come prima della decisione
    best, da, portata, size, size_da, anno = dipendenti(
        500, 1200, 7, 62000, None, None, None, 2025)
    assert (best, da, portata) == (62000, "wikidata", "group")
    assert anno == 2025
    assert size == "10001+" and size_da == "wikidata"
    # limite: 2023 e' «piu' vecchio di 3 anni» = NON recente
    best, da, *_ = dipendenti(500, None, None, 62000, None, None, None, 2023)
    assert (best, da) == (500, "registro")
    assert ANNO_LIMITE_WD == 2023
