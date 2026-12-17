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
    # Ogni voce rende esattamente il proprio ISO; un prefisso proprio (sotto
    # i 4 caratteri) o un'estensione di una voce non e' mai un nome di paese,
    # a meno che non sia a sua volta una voce con quell'ISO. Prima del 17/12
    # il test confrontava il prefisso con se stesso e non poteva fallire.
    for chiave, iso in ALIAS.items():
        assert iso_da_nome_intero(chiave) == iso
        for n in (2, 3):
            if len(chiave) > n:
                atteso = ALIAS.get(chiave[:n])
                assert iso_da_nome_intero(chiave[:n]) == atteso
                if atteso is not None:
                    assert atteso == iso
        assert ALIAS.get(chiave + "x") is None
    assert iso_da_nome_intero("Nederland") == "NL" and iso_da_nome_intero("Nigeria") == "NG"
    assert iso_da_nome_intero("Niger") == "NE"


@pytest.mark.parametrize("nome", ["Monaco", "Island", "Munchen"])
def test_alias_ambigui_fuori(nome):
    assert iso_da_nome_intero(nome) is None


SIGLE = {
    "Munich, DE": "DE", "Dover, DE": "US", "Paris, FR": "FR", "Toronto, CA": "CA",
    "San Francisco, CA": "US", "Bogot\u00e1, CO": "CO", "Denver, CO": "US",
    "Mumbai, IN": "IN", "Indianapolis, IN": "US", "Casablanca, MA": "MA",
    "Boston, MA": "US", "Buenos Aires, AR": "AR", "Little Rock, AR": "US",
    "Tunis, TN": "TN", "Nashville, TN": "US", "Tel Aviv, IL": "IL", "Chicago, IL": "US",
    "Berlin, DE": "DE", "Milan, IT": "IT", "Beirut, LB": "LB",
    "Beirut, Lebanon": "LB", "Lima, Peru": "PE", "Tbilisi, Georgia": "GE",
    "Paris, France": "FR", "Lebanon, PA": "US", "Beirut, Lebanon / Austin, TX": "LB",
    "NE Omaha": "US", "Omaha, NE": "US",
    "2M St NE, Washington, D.C.": "US",
    "317 Commercial St. NE, Albuquerque NM 87102": "US",
    "Nederland, CO": "US", "Nederland, Texas": "US",
}


@pytest.mark.parametrize("localita,iso", list(SIGLE.items()))
def test_sigle_snapshot(localita, iso):
    geonames.configura_snapshot(SNAPSHOT)
    try:
        assert paese_da_localita(localita) == iso
    finally:
        geonames.configura_snapshot(None)


def test_normalizzazione():
    assert normalizza("  BELGIË ") == "belgie"
    assert normalizza("U.S.A.") == "u s a"


def test_fail_closed_snapshot_mancante(tmp_path):
    geonames.configura_snapshot(tmp_path / "manca.sqlite3")
    try:
        assert iso_da_nome_paese("Nederland") is None
    finally:
        geonames.configura_snapshot(None)
