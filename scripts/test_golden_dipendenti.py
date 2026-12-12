"""Banco decisione 1 (13/12/2026): deduplica `aziende_pdl` e gerarchia
dipendenti del grafo Golden.

La deduplica (fix landor.com) e' attiva e testata qui: fascia per valore
numerico, stub senza paese mai vincente su scheda con paese, scelta
deterministica. SENZA DB: DuckDB in memoria su righe sintetiche.

La gerarchia dipendenti nei Golden e' ferma al PROGETTO (v.
.kimi-logs/gennaio/pdl-rilavorazione-20261213.md, Parte 4): i due test
xfail sotto documentano il divario misurato il 12/12 (in `company_claims`
`size_range` esiste solo per PDL; registro/ATS non emettono claim
dipendenti nel build; Landor: 1.300 dal sito nel grafo, ma la fascia
Golden resta lo stub PDL 1-10). Il banco si accende quando il capocantiere
decide l'implementazione.
"""
from __future__ import annotations

import inspect

import duckdb
import pytest

from nivult.ats import aziende_pdl, company_claims, company_outcore


def _tabella_candidati(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("""
        CREATE TABLE candidati (
          dominio VARCHAR, id VARCHAR, nome VARCHAR, fondata INTEGER,
          fascia VARCHAR, localita VARCHAR, regione VARCHAR,
          paese_nome VARCHAR, settore VARCHAR, linkedin_url VARCHAR
        )
    """)


def test_dedup_fascia_numerica_non_lessicografica():
    con = duckdb.connect(":memory:")
    _tabella_candidati(con)
    con.executemany("""
        INSERT INTO candidati VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [
        # stessa pienezza: il vecchio ordinamento lessicografico prendeva
        # '51-200' ('1' > '0' al secondo carattere); quello numerico deve
        # prendere '501-1000' (500 > 51)
        ("a.com", "id-1", "A", 2000, "51-200", "x", None, "france", "s1", None),
        ("a.com", "id-2", "A", 2000, "501-1000", "x", None, "france", "s1", None),
        # '1-10' vs '10001+': lessicografico '1-10' > '10001+'
        ("b.com", "id-3", "B", 2000, "1-10", "x", None, "france", "s1", None),
        ("b.com", "id-4", "B", 2000, "10001+", "x", None, "france", "s1", None),
    ])
    righe = con.execute(aziende_pdl.sql_scegli_righe("candidati")).fetchall()
    vincitori = {r[0]: r[1] for r in righe}
    assert vincitori == {"a.com": "id-2", "b.com": "id-4"}
    con.close()


def test_dedup_stub_senza_paese_non_batte_scheda_completa():
    con = duckdb.connect(":memory:")
    _tabella_candidati(con)
    con.executemany("""
        INSERT INTO candidati VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [
        # landor.com reale: stub con TRE campi valorizzati ma paese NULL;
        # la scheda completa ha un solo campo ma il paese: deve vincere lei
        ("landor.com", "stub", "Landor", 1990, "1-10", "paris", None, None,
         "design", None),
        ("landor.com", "full", "Landor", None, None, None, None, "france",
         None, None),
    ])
    righe = con.execute(aziende_pdl.sql_scegli_righe("candidati")).fetchall()
    assert len(righe) == 1 and righe[0][1] == "full"
    con.close()


def test_dedup_deterministica_e_null():
    con = duckdb.connect(":memory:")
    _tabella_candidati(con)
    con.executemany("""
        INSERT INTO candidati VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [
        # pari merito (stesso paese, stessa pienezza, stessa fascia,
        # fascia NULL compresa): vince l'id piu' basso, sempre
        ("c.com", "id-b", "C", None, None, None, None, "italy", None, None),
        ("c.com", "id-a", "C", None, None, None, None, "italy", None, None),
        ("d.com", "id-x", "D", 2001, "11-50", "r", None, None, None, None),
        ("d.com", "id-y", "D", 2001, "11-50", "r", None, None, None, None),
    ])
    righe = con.execute(aziende_pdl.sql_scegli_righe("candidati")).fetchall()
    vincitori = {r[0]: r[1] for r in righe}
    assert vincitori == {"c.com": "id-a", "d.com": "id-x"}
    con.close()


def test_dedup_stesso_sql_usato_da_aggancia():
    # la funzione e' quella del percorso reale: niente copie nel test
    assert "row_number() OVER" in aziende_pdl.sql_scegli_righe("x")
    assert "fascia_num DESC NULLS LAST" in aziende_pdl.sql_scegli_righe("x")
    assert "(paese_nome IS NOT NULL)::INT DESC" in aziende_pdl.sql_scegli_righe("x")


@pytest.mark.xfail(
    strict=True,
    reason="PROGETTO decisione 1 (13/12/2026): la size_range del grafo deve "
           "seguire la gerarchia di aziende_dettagli.dipendenti() "
           "(wikidata>sito>registro>dichiarato>fascia registro>INSEE>PDL): "
           "oggi registry e' SOTTO pdl in SURVIVORSHIP['size_range'] — decido io")
def test_size_range_golden_segue_gerarchia_dipendenti():
    idx = company_claims.SURVIVORSHIP["size_range"].index
    # registro (e il dichiarato) devono battere PDL, come in dipendenti()
    assert idx("registry") < idx("pdl")


@pytest.mark.xfail(
    strict=True,
    reason="PROGETTO decisione 1 (13/12/2026): il build (company_outcore."
           "_create_sources) non emette claim dipendenti da employees_reg/"
           "employees_reg_band/employees_self — il Landor: 1.300 dal sito "
           "resta nel grafo ma la fascia PDL stub 1-10 non ha rivali su "
           "size_range — decido io")
def test_build_emette_dipendenti_da_registro_e_dichiarato():
    sorgente = inspect.getsource(company_outcore._create_sources)
    assert "employees_reg" in sorgente
    assert "employees_self" in sorgente
