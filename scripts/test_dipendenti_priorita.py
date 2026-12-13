"""Banco della priorita' sui campi volatili (size/fascia dipendenti).

`aziende_dettagli.dipendenti()` e' l'UNICA funzione che decide dipendenti e
fascia per scheda ed export (21/09/2026): NON esiste una seconda regola da
allineare. Decisione Sprint 2 (Giuseppe, 11/12): la fascia PDL e' dichiarata
dall'azienda ma e' una fascia LinkedIn — PDL sta SOTTO Wikidata e sotto i
dati da sito/crawler e riempie solo i buchi, senza mai sovrascrivere una
fonte migliore gia' esportata. Questi test fissano l'ordine perche' un
refactor futuro non lo sposti per sbaglio.

Ordine atteso (aziende_dettagli.py:79-90): wikidata > sito > registro >
dichiarato > fascia di registro > pdl (ultima spiaggia).
"""
from __future__ import annotations

from nivult.ats.aziende_dettagli import dipendenti


def test_pdl_ultima_spiaggia():
    # nessuna fonte migliore: PDL riempie il buco
    best, da, _portata, size, size_da = dipendenti(
        None, None, None, None, None, None, "51-200")
    assert (best, da, size, size_da) == (None, None, "51-200", "pdl (free dataset)")
    # niente PDL: il buco resta buco, niente inventato
    assert dipendenti(None, None, None, None, None, None, None) == (
        None, None, None, None, None)


def test_wikidata_batte_pdl():
    # il numero del gruppo Wikidata vince sulla fascia PDL
    best, da, portata, size, size_da = dipendenti(
        None, None, None, 62000, None, None, "10001+")
    assert (best, da, portata) == (62000, "wikidata", "group")
    assert size == "10001+" and size_da == "wikidata"


def test_sito_batte_pdl():
    # cio' che l'azienda dichiara sul proprio sito batte la fascia PDL
    best, da, _, size, size_da = dipendenti(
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
    *_, size, size_da = dipendenti(None, None, None, None, "11-50", None, "51-200")
    assert (size, size_da) == ("11-50", "registro (fascia)")


def test_insee_non_sovrascrive_fascia_dichiarata_pdl():
    # la correzione INSEE (GE/ETI) NON tocca una fascia dichiarata dall'azienda
    # (PDL): un dato dichiarato non si sovrascrive con una stima
    *_, size, size_da = dipendenti(None, None, None, None, None, "GE", "51-200")
    assert (size, size_da) == ("51-200", "pdl (free dataset)")
    *_, size, size_da = dipendenti(None, None, None, None, None, "ETI", "51-200")
    assert (size, size_da) == ("51-200", "pdl (free dataset)")
    # ma corretta il numero di un'unita' legale piccola con categoria GE/ETI
    *_, size, size_da = dipendenti(100, None, None, None, None, "GE", "51-200")
    assert (size, size_da) == ("5001-10000", "INSEE catégorie GE (impresa, non unità legale)")
    *_, size, size_da = dipendenti(100, None, None, None, None, "ETI", "51-200")
    assert (size, size_da) == ("1001-5000", "INSEE catégorie ETI (impresa, non unità legale)")
