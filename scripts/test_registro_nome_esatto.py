"""17/12/2026: la regola di match dei registri e' nome-esatto normalizzato.

Nel campione UK/FR letto a mano (registri-ukfr-match-20261217.md) l'11%
dei numeri di registro pubblicati era falso perche' `_combacia` accettava
la sottostringa bidirezionale e `_prefisso` l'inizio del nome:
Vitality->staffing, Marsh McLennan->ditta IT, Vinci->studio legale,
Ascential->idraulico, Axians->installatore omonimo.
"""
from __future__ import annotations

from nivult.ats import registri_imprese as ri


def test_sottostringa_rifiutata_casi_noto_falsi():
    assert not ri._combacia("Vitality", ["VITALITY STAFFING LIMITED"])
    assert not ri._combacia("Ascential", ["ASCENTIAL HEATING SOLUTIONS LTD"])
    assert not ri._combacia("Bybit", ["BYBITSYSTEM LTD"])
    assert not ri._combacia("Domino's", ["DOMINO SALES LIMITED"])


def test_nome_candidato_contenuto_nel_nome_azienda_rifiutato():
    # «AXIAN» dentro «Axiansgroup»: prima cn-in-core accettava (caso Axians)
    assert not ri._combacia("Axiansgroup", ["AXIAN"])
    assert not ri._combacia("Globalwebindex", ["GLOBALWEBINDEX UK"])


def test_uguaglianza_esatta_rimane():
    assert ri._combacia("Vitality", ["VITALITY LTD"])
    assert ri._combacia("Vinci", ["VINCI"])
    assert ri._combacia("Pret a Manger", ["PRET A MANGER LIMITED"])
    assert ri._combacia("Nokia Oyj", ["NOKIA"])
    assert ri._combacia("Sutherland", ["SUTHERLAND LTD"])


def test_nocciolo_corto_rifiutato():
    assert not ri._combacia("All", ["ALL GROUP LTD"])
    assert not ri._combacia("IT", ["IT SERVICES LTD"])


def test_prefisso_au_solo_uguaglianza():
    assert ri._prefisso("Qantas", "QANTAS LIMITED")
    # «WESTPAC BANKING CORPORATION» e' il gruppo vero ma il nocciolo non
    # e' identico: con la regola del 17/12 non entra (nessun falso, meno
    # presi: il prezzo voluto della soglia esatta)
    assert not ri._prefisso("Westpac", "WESTPAC BANKING CORPORATION")
    assert not ri._prefisso("Westpac", "The Trustee for WESTPAC BUCKLAND FUND")
    # «MARSH MCLENNAN LTD» inizia con Marsh: prima passava, ora no
    assert not ri._prefisso("Marsh", "MARSH MCLENNAN LTD")


def test_stretto_compatibilita_chiamate():
    # le chiamate esistenti con stretto=True restano valide (no-op)
    assert ri._combacia("Vinci", ["VINCI"], stretto=True)
    assert not ri._combacia("Vitality", ["VITALITY STAFFING LIMITED"], stretto=True)
