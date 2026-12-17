"""Alias dei nomi di paese: stringa intera, mai prefissi (nessun DB)."""
import pytest

from nivult.ats import geonames
from nivult.ats.geografia import iso_da_nome_paese, paese_da_localita
from nivult.ats.mantenimento import _iso_da_nome
from nivult.ats.paesi_alias import ALIAS, iso_da_nome_intero, normalizza

SNAPSHOT = "/opt/nivult/wave3-snapshots/geonames.sqlite3"

POSITIVI = {
    "NL": ["Nederland", "Netherlands", "The Netherlands", "Paesi Bassi", "Pays-Bas"],
    "BE": ["België", "Belgique", "Belgien", "Belgium", "Belgio"],
    "DE": ["Deutschland", "Germany", "Allemagne", "Germania"],
    "NG": ["Nigeria"], "NE": ["Niger"], "MY": ["Malaysia"], "MA": ["Morocco", "Maroc"],
    "ZA": ["South Africa"], "NZ": ["New Zealand"], "CH": ["Schweiz", "Suisse", "Svizzera"],
    "AT": ["Österreich"], "ES": ["España"], "PL": ["Polska"], "SE": ["Sverige"],
}
CASI = [(n, iso) for iso, nomi in POSITIVI.items() for n in nomi]


@pytest.fixture(params=["legacy", "snapshot"])
def modo(request):
    if request.param == "snapshot":
        geonames.configura_snapshot(SNAPSHOT)
    else:
        geonames.configura_snapshot(None)
    yield request.param
    geonames.configura_snapshot(None)


@pytest.mark.parametrize("nome,iso", CASI)
def test_tabella(nome, iso):
    assert iso_da_nome_intero(nome) == iso


@pytest.mark.parametrize("nome,iso", CASI)
def test_iso_da_nome_paese_e_localita(modo, nome, iso):
    assert iso_da_nome_paese(nome) == iso
    assert paese_da_localita(nome) == iso


@pytest.mark.parametrize("nome,iso", CASI)
def test_mantenimento(nome, iso):
    assert _iso_da_nome(nome) == iso


def test_nederland_citta_americana(modo):
    assert paese_da_localita("Nederland, CO") == "US"
    assert paese_da_localita("Nederland, Texas") == "US"


@pytest.mark.parametrize("nome", ["", "   ", "Remote", "Europe", "Worldwide", "Nederlandse Antillen",
                                  "Belgiumland", "Netherlandsx", "Ne", "Georgia", "Congo",
                                  "Panama City", "Jersey", "Lebanon", "Peru", "Dominica"])
def test_negativi_tabella(nome):
    assert iso_da_nome_intero(nome) is None


def test_nessun_troncamento_a_prefisso():
    # nessun nome il cui inizio sia il codice ISO di un ALTRO paese puo'
    # dare quel codice (Nederland -> NE, Nigeria -> NI, Belgie -> BE ok solo se vero)
    for chiave, iso in ALIAS.items():
        for n in (2, 3):
            prefisso = chiave[:n].upper().replace(" ", "")
            if len(prefisso) == 2 and prefisso != iso:
                assert iso_da_nome_intero(chiave) != prefisso
    assert iso_da_nome_intero("Nederland") != "NE"
    assert iso_da_nome_intero("Nigeria") != "NI"
    assert iso_da_nome_intero("Niger") == "NE" and iso_da_nome_intero("Nigeria") == "NG"


def test_normalizzazione():
    assert normalizza("  BELGIË ") == "belgie"
    assert normalizza("U.S.A.") == "u s a"


def test_fail_closed_snapshot_mancante(tmp_path):
    geonames.configura_snapshot(tmp_path / "manca.sqlite3")
    try:
        assert iso_da_nome_paese("Nederland") is None
    finally:
        geonames.configura_snapshot(None)
