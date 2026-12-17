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
    # CAP USA dopo nome o sigla di stato: US vince
    "Patterson, New Jersey 07501": "US", "Scotch Plains,New Jersey 07076": "US",
    "Middletown Township,New Jersey 07748": "US", "Providence, New Jersey 07504": "US",
    "Petersburg VA 23803, VA": "US", "Bensenville IL 60106": "US", "Bangor ME 04401": "US",
    "FCC Terre Haute 4700 Bureau Road South IN 47802": "US",
    "14902 Grant Street, Unit 120, Thornton CO 80023": "US",
    "Nevada City CA 95959, CA": "US",
    "9815 Roosevelt Blvd, Northeast Philadelphia, PA 19115": "US",
    "250 Worcester Rd Framingham, MA 01702": "US",
    "PCSO Administration - 971 Jason Lopez Circle Bldg C, Phoenix, AZ 85001": "US",
    "Dallas, TX / Bellevue, WA / Sunnyvale, CA": "US",
    "Maryland Heights, MO": "US", "Ozone Park, Queens 11420": "US", "LA, CA": "US",
    "2260 Watson Way  Vista, CA 92083": "US",
    "1668 S. Garfield Ave. 2nd Floor, Alhambra, CA 91801": "US",
    "2M St NE, Washington, District of Columbia": "US",
    "701 South Sixth Street, TN": "US", "US DC 9th St NW": "US",
    # CAP tedeschi e dichiarazione esplicita di un altro paese
    "Walldorf, DE, 69190": "DE", "Bielefeld, DE, 33617": "DE", "Walldorf DE 69190": "DE",
    "Paris, TX 75460, France": "FR",
    # casi richiesti
    "Charlotte, NC": "US", "Barcelona, ES": "ES", "Vitória, ES, BR": "BR",
    "Toronto, ON, CA": "CA", "Chennai, TN, IN 600113": "IN", "Riyadh, SA": "SA",
    "Malmö, SE": "SE", "Saint Helier Jersey": "JE", "Vatican City": "VA",
}
# caso davvero ambiguo: citta' omonima di una USA molto piu' grande, resta vuoto
AMBIGUI = ["Brooks, CA", "Montrose, CA", "Bridgeport, CA"]


@pytest.mark.parametrize("localita,iso", list(SIGLE.items()))
def test_sigle_snapshot(localita, iso):
    geonames.configura_snapshot(SNAPSHOT)
    try:
        assert paese_da_localita(localita) == iso
    finally:
        geonames.configura_snapshot(None)


@pytest.mark.parametrize("localita", AMBIGUI)
def test_sigla_ambigua_non_diventa_paese_piccolo(localita):
    geonames.configura_snapshot(SNAPSHOT)
    try:
        assert paese_da_localita(localita) is None
    finally:
        geonames.configura_snapshot(None)


def test_indirizzo_senza_paese_non_diventa_isola():
    geonames.configura_snapshot(SNAPSHOT)
    try:
        assert paese_da_localita("3 SHENTON WAY") is None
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
