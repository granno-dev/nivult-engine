"""La versione registrata all'iscrizione e la data dei termini pubblicati
non possono piu' divergare: la stringa in config.py si alza a mano, la data
«last updated» di vetrina/terms.html si scrive a mano, e questo test le
confronta ad ogni giro.

Senza DB: legge il file della vetrina e importa config; l'ambiente conta
(zero, salvo override esplicito del test).

Caso Mavult: il codice e' condiviso ma i termini sono propri, quindi la
versione si legge da VERSIONE_TERMINI e l'istanza Mavult espone il suo
valore. Il test verifica il meccanismo dell'override, non il valore Mavult.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from nivult.config import versione_termini

PAGINA = REPO_ROOT / "vetrina" / "terms.html"
MESE_EN = {m: i for i, m in enumerate(
    ("January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"), start=1)}


def data_terms_html(percorso: Path = PAGINA) -> str:
    testo = percorso.read_text(encoding="utf-8")
    m = re.search(r"last updated\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", testo)
    assert m, "data «last updated» non trovata in terms.html"
    giorno, mese, anno = m.groups()
    assert mese in MESE_EN, f"mese «{mese}» non riconosciuto (pagina in inglese?)"
    return f"{anno}-{MESE_EN[mese]:02d}-{int(giorno):02d}"


def test_default_uguale_alla_data_della_pagina(monkeypatch):
    monkeypatch.delenv("VERSIONE_TERMINI", raising=False)
    assert versione_termini() == data_terms_html()


def test_override_da_ambiente(monkeypatch):
    monkeypatch.setenv("VERSIONE_TERMINI", " 2026-08-28 ")
    assert versione_termini() == "2026-08-28"


def test_valore_vuoto_ritorna_al_default(monkeypatch):
    monkeypatch.setenv("VERSIONE_TERMINI", "   ")
    assert versione_termini() == data_terms_html()


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
