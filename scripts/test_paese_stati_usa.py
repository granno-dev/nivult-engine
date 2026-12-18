"""Banco senza DB per il fix «paesi finti» (14/12/2026).

Copre R1–R6, la priorita' del paese/stato dichiarato dal feed (`raw`),
il parsing da destra a sinistra con verifica citta'->suddivisione (USA,
Canada, Australia, Germania, India, Brasile, Messico, Italia, Svizzera),
i segnaposti, le multi-sedi `;` e i 40 esempi reali dell'indagine.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from nivult.ats import runner
from nivult.ats.adapters import Ashby, Recruitee, Workable, Workday, _paese_da_coda
from nivult.ats.arricchisci import _paese_dal_testo
from nivult.ats.geonames import (
    _SUDDIVISIONI_ISO,
    GeoNamesResolver,
    configura_snapshot,
    costruisci_snapshot,
)
from nivult.ats.normalizzazione import geo_dichiarata_raw, geografia_export, geografia_pubblica
from test_wave3a_geonames import _alias, _city, _country

SNAPSHOT_REALE = Path("/opt/nivult/wave3-snapshots/geonames.sqlite3")


@pytest.fixture
def snapshot_sintetico(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "countryInfo.txt").write_text("\n".join([
        _country("US", "USA", "United States", 3001),
        _country("CA", "CAN", "Canada", 3002),
        _country("MX", "MEX", "Mexico", 3003),
        _country("CO", "COL", "Colombia", 3004),
        _country("DE", "DEU", "Germany", 3005),
        _country("FR", "FRA", "France", 3006),
        _country("GR", "GRC", "Greece", 3007),
        _country("JE", "JEY", "Jersey", 3008),
        _country("GE", "GEO", "Georgia", 3009),
        _country("LA", "LAO", "Laos", 3010),
        _country("SV", "SLV", "El Salvador", 3011),
        _country("NL", "NLD", "Netherlands", 3012),
        _country("IT", "ITA", "Italy", 3013),
    ]) + "\n", encoding="utf-8")
    (raw / "admin1CodesASCII.txt").write_text(
        "US.NM\tNew Mexico\tNew Mexico\t2001\n"
        "US.NJ\tNew Jersey\tNew Jersey\t2002\n"
        "US.DC\tDistrict of Columbia\tDistrict of Columbia\t2003\n"
        "US.CO\tColorado\tColorado\t2004\n"
        "US.DE\tDelaware\tDelaware\t2005\n"
        "US.OH\tOhio\tOhio\t2006\n"
        "US.TX\tTexas\tTexas\t2007\n"
        "CA.02\tBritish Columbia\tBritish Columbia\t2008\n"
        "CA.08\tOntario\tOntario\t2009\n"
        "DE.02\tBavaria\tBavaria\t2010\n"
        "DE.16\tState of Berlin\tState of Berlin\t2011\n"
        "FR.11\tÎle-de-France\tÎle-de-France\t2012\n"
        "IT.04\tCampania\tCampania\t2013\n"
        "US.CA\tCalifornia\tCalifornia\t2014\n", encoding="utf-8")
    (raw / "cities1000.txt").write_text("\n".join([
        _city(1001, "Albuquerque", "US", "NM", 560000),
        _city(1002, "Florham Park", "US", "NJ", 12000),
        _city(1003, "Washington", "US", "DC", 690000),
        _city(1004, "Denver", "US", "CO", 710000),
        _city(1005, "Wilmington", "US", "DE", 70000),
        _city(1006, "Toledo", "US", "OH", 265000),
        _city(1007, "Toledo", "ES", "54", 86000),
        _city(1008, "Durango", "US", "CO", 19000),
        _city(1009, "Victoria de Durango", "MX", "10", 520000),
        _city(1010, "Durango", "MX", "10", 1000),
        _city(1011, "El Paso", "US", "TX", 700000),
        _city(1012, "Lebanon", "US", "OH", 20000),
        _city(1013, "Lebanon", "LB", "BA", 5000),
        _city(1014, "La Spezia", "IT", "08", 90000),
        _city(1015, "Toronto", "CA", "08", 2600000),
        _city(1016, "Munich", "DE", "02", 1500000),
        _city(1017, "Berlin", "DE", "16", 3600000),
        _city(1018, "Paris", "FR", "11", 2100000),
        _city(1019, "Bogotá", "CO", "DC", 7000000),
        _city(1020, "Victoria", "CA", "02", 90000),
        _city(1021, "Naples", "IT", "04", 950000),
        _city(1022, "Los Angeles", "US", "CA", 3900000),
    ]) + "\n", encoding="utf-8")
    (raw / "alternateNamesV2.txt").write_text("\n".join([
        _alias(1, 3005, "de", "Deutschland"),
        _alias(2, 3012, "nl", "Nederland"),
        _alias(3, 1016, "de", "München"),
        _alias(4, 1021, "it", "Napoli"),
    ]) + "\n", encoding="utf-8")
    path = costruisci_snapshot(raw, tmp_path / "current" / "geonames.sqlite3")
    configura_snapshot(path)
    yield path
    configura_snapshot(None)


# ── R1: _paese_dal_testo non legge «Mexico» in «New Mexico» ───────────────

@pytest.mark.parametrize("testo,atteso", [
    ("albuquerque, new mexico", None),
    ("farmington, new mexico", None),
    ("new mexico", None),
    ("santa fe, new mexico, united states", "US"),
    ("mexico", "MX"),
    ("mexico city", "MX"),
    ("puebla, mexico", "MX"),
    ("paris, france", "FR"),
    ("france and germany", None),
])
def test_r1_paese_dal_testo(testo, atteso):
    assert _paese_dal_testo(testo) == atteso


# ── R2/R3/R4: parsing da destra a sinistra e _stacca validato ────────────

@pytest.mark.parametrize("loc,country,state,city", [
    ("Albuquerque, New Mexico", "US", "New Mexico", "Albuquerque"),
    ("Florham Park, New Jersey", "US", "New Jersey", "Florham Park"),
    ("Washington, District of Columbia", "US", "District of Columbia", "Washington"),
    ("Victoria, British Columbia", "CA", "British Columbia", "Victoria"),
    ("Denver, CO", "US", "Colorado", "Denver"),
    ("Wilmington, DE", "US", "Delaware", "Wilmington"),
    ("Toledo, Ohio", "US", "Ohio", "Toledo"),
    ("Durango, Colorado", "US", "Colorado", "Durango"),
    ("El Paso, Texas", "US", "Texas", "El Paso"),
    ("El Paso, TX, United States", "US", "Texas", "El Paso"),
    ("München, DE", "DE", "Bavaria", "Munich"),
    ("Berlin, DE", "DE", "State of Berlin", "Berlin"),
    ("Paris, FR", "FR", "Île-de-France", "Paris"),
    ("Bogotá, CO", "CO", None, "Bogotá"),
    ("La Spezia", "IT", None, "La Spezia"),
    ("Napoli IT", "IT", None, None),
    ("Los Angeles: S Figueroa St/ 8th St", "US", "California", "Los Angeles"),
])
def test_r2_r3_r4_destra_a_sinistra(snapshot_sintetico, loc, country, state, city):
    with GeoNamesResolver(snapshot_sintetico) as r:
        res = r.resolve(loc)
    assert res.status == "resolved"
    assert res.country == country
    if state is not None:
        assert res.state == state
    if city is not None:
        assert res.city == city


def test_conflitto_paese_regione_dichiarati_nel_feed(snapshot_sintetico):
    raw = {"jobLocation": {"address": {
        "addressCountry": "CO", "addressRegion": "Bavaria", "addressLocality": "Munich"}}}
    # addressCountry=CO (Colombia) + addressRegion=Bavaria (DE): non aggancia
    # una cittadina omonima in CO, ricade sulla regione/citta' esplicite (DE).
    geo = geografia_pubblica("Munich", None, None, "Munich", raw=raw)
    assert geo["country"] == "DE"


@pytest.mark.parametrize("loc", ["N/A", "n/a", "TBD", "Various", "Varie", "-", "Toledo"])
def test_r4_segnaposti_e_omonimi_ambigui_non_risolti(snapshot_sintetico, loc):
    with GeoNamesResolver(snapshot_sintetico) as r:
        res = r.resolve(loc)
    assert res.country is None
    assert res.status == "unresolved"


def test_el_salvador_e_el_iso_restano_validi(snapshot_sintetico):
    with GeoNamesResolver(snapshot_sintetico) as r:
        assert r.resolve("El Salvador").country == "SV"
        assert r.country("EL").country == "GR"


# ── Multi-sede `;` e suffissi «- Hybrid» / «- Remote» ─────────────────────

def test_multi_sede_stesso_paese_e_conflitto(snapshot_sintetico):
    with GeoNamesResolver(snapshot_sintetico) as r:
        stessa = r.resolve("Denver, CO - Hybrid; Toledo, OH - Remote")
        assert (stessa.country, stessa.state, stessa.city) == ("US", "Colorado", "Denver")
        conflitto = r.resolve("Denver, CO; Toronto, ON")
        assert conflitto.country is None
        assert conflitto.status == "unresolved"
        conflitto_remote = r.resolve("Denver, CO - Hybrid; Toronto, ON - Hybrid")
        assert conflitto_remote.country is None


# ── R5: il paese/stato dichiarato dal feed vince sulle omonimie ───────────

@pytest.mark.parametrize("raw,atteso", [
    ({"country": "United States", "countryCode": "US", "state": "Ohio"}, ("US", "Ohio")),
    ({"atsLocation": {"country": "United States", "state": "New Jersey"}},
     ("United States", "New Jersey")),
    ({"jobLocation": {"address": {"addressCountry": "Nederland"}}}, ("Nederland", None)),
    ({"location": {"country": {"id": "PA", "name": "Panama"}, "state": {"id": "08"}}}, ("PA", "08")),
    ({"address": {"postalAddress": {"addressCountry": "Singapore"}}}, ("Singapore", None)),
    ({"workLocation": [{"Country": "US", "Region2": "CA", "TownOrCity": "Torrance"}]}, ("US", "CA")),
    ({"locations": [{"countryCode": "US", "region": "Ohio", "city": "Lebanon"}]}, ("US", "Ohio")),
])
def test_r5_geo_dichiarata_raw(raw, atteso):
    assert geo_dichiarata_raw(raw)[:2] == atteso


def test_r5_geografia_pubblica_feed_vince_su_omonimo(snapshot_sintetico):
    raw = {"country": "United States", "countryCode": "US", "state": "Ohio"}
    geo = geografia_pubblica("Lebanon", None, None, "Lebanon", raw=raw)
    assert (geo["country"], geo["state"], geo["geo_status"]) == ("US", "Ohio", "resolved")
    # Senza feed raw, un country archiviato valido non viene scavalcato da un
    # segmento solo omonimo; una localita' esplicita «City, State» invece corregge
    # un country archiviato sporco.
    assert geografia_pubblica("Lebanon", "US", "Ohio", "Lebanon")["country"] == "US"
    assert geografia_pubblica("Albuquerque, New Mexico", "MX", None, None)["country"] == "US"
    assert geografia_pubblica("N/A", "TK", None, None)["geo_status"] == "unresolved"


def test_r5_paese_all_ingresso_e_scrittura_runner(snapshot_sintetico, monkeypatch):
    j = SimpleNamespace(country=None, location="Lebanon", city="Lebanon",
                        raw={"countryCode": "US", "state": "Ohio"})
    assert runner._paese_all_ingresso(j) == "US"
    j_vuoto = SimpleNamespace(country=None, location=None, city=None,
                              raw={"jobLocation": {"address": {"addressCountry": "Nederland"}}})
    assert runner._paese_all_ingresso(j_vuoto) == "NL"
    j_nm = SimpleNamespace(country=None, location="Albuquerque, New Mexico", city=None, raw={})
    assert runner._paese_all_ingresso(j_nm) == "US"

    catturato = {}

    class Cur:
        def execute(self, sql, params=None):
            catturato["sql"] = sql
            catturato["params"] = params

        def fetchone(self):
            return (True,)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class Conn:
        def cursor(self):
            return Cur()

    monkeypatch.setattr(runner, "_paese_all_ingresso", lambda job: "MX")
    stats = {"nuove": 0, "aggiornate": 0, "escluse": 0, "offerte": 0}
    runner._scrivi_offerta(Conn(), SimpleNamespace(
        title="Engineer", city="Albuquerque", country=None,
        location="Albuquerque, New Mexico", platform_id="bamboohr", slug="acme",
        external_id="1", url="https://example/1", posted_at=None, department=None,
        raw={"atsLocation": {"country": "United States", "state": "New Mexico"}},
    ), stats)
    assert catturato["params"][6] == "US"
    assert "COALESCE(EXCLUDED.country, ats_jobs.country)" in catturato["sql"]


# ── Adapter: Workable, Ashby, Recruitee/Workday ───────────────────────────

def test_adapter_workable_non_perde_stato(snapshot_sintetico):
    class Client:
        def get(self, *_a, **_k):
            return SimpleNamespace(status_code=200, json=lambda: {"jobs": [{
                "shortcode": "ABC123", "title": "Agronomist", "city": "Lebanon",
                "state": "Ohio", "country": "United States", "countryCode": "US",
            }]})

    adapter = Workable()
    adapter.client.close()
    adapter.client = Client()
    jobs = adapter.jobs("hiddenvalleyorchards")
    assert jobs[0].location == "Lebanon, Ohio"
    assert jobs[0].country == "US"


def test_adapter_ashby_e_coda_recruitee_workday(snapshot_sintetico):
    class ClientAshby:
        def get(self, *_a, **_k):
            return SimpleNamespace(
                status_code=200, raise_for_status=lambda: None,
                json=lambda: {"jobs": [{
                    "id": "1", "title": "Ops", "location": "Valencia, CA",
                    "address": {"postalAddress": {"addressCountry": "United States"}},
                }]})

    adapter = Ashby()
    adapter.client.close()
    adapter.client = ClientAshby()
    assert adapter.jobs("acme")[0].country == "US"
    assert _paese_da_coda("Denver, CO", ["Denver", "CO"]) == "US"
    assert _paese_da_coda("Bogotá, CO", ["Bogotá", "CO"]) == "CO"
    assert _paese_da_coda("Austin, Texas, United States", ["Austin", "Texas", "United States"]) == "US"
    assert Recruitee is not None and Workday is not None


# ── Snapshot reale di produzione: 40 esempi + collisioni internazionali ───

CASI_REALI_40 = [
    ("Albuquerque, New Mexico", None, None, "US"),
    ("Farmington, New Mexico", None, None, "US"),
    ("Washington, District of Columbia", None, None, "US"),
    ("Florham Park, New Jersey", "US", "New Jersey", "US"),
    ("GLASSBORO, New Jersey", None, None, "US"),
    ("Neptune, New Jersey", None, None, "US"),
    ("Toledo, Ohio", None, None, "US"),
    ("Lebanon", "US", "Ohio", "US"),
    (("Denver, CO - Hybrid; New York, NY - Hybrid; San Francisco, CA - Hybrid; "
      "Scottsdale, AZ - Hybrid"), None, None, "US"),
    ("Washington DC, District of Columbia", None, None, "US"),
    ("Esquimalt, British Columbia", None, None, "CA"),
    ("N/A", None, None, None),
    ("El Paso, TX, United States", None, None, "US"),
    ("Valencia, CA - Sunrise at Sterling Canyon", None, None, "US"),
    ("Dedham, MA", None, None, "US"),
    ("Kingston upon Thames", "GB", "Greater London", "GB"),
    ("Hattiesburg MS", "US", None, "US"),
    ("Remote", "NG", None, "NG"),
    ("Venda Do Pinheiro, PT, 2665-618", None, None, "PT"),
    ("N/A, California", "US", "California", "US"),
    ("Le Creusot, D, FR", None, None, "FR"),
    ("Columbia, Maryland", None, None, "US"),
    ("Columbia, MD", "US", None, "US"),
    ("Roswell, New Mexico", None, None, "US"),
    ("Santa Fe, New Mexico, United States", "US", "New Mexico", "US"),
    ("Victoria, British Columbia, CA, V8Z 0B9", None, None, "CA"),
    ("Barranquilla, Colombia; Bogota, Colombia; Medellin, Colombia; Mexico City, Mexico",
     None, None, None),
    ("Eclectic, AL", None, None, "US"),
    ("La Rochelle, 17, FR", None, None, "FR"),
    ("Freiburg, Freiburg, CH", "CH", "Freiburg", "CH"),
    (("Austin, Texas, United States; Santa Clara, California, United States; "
      "Toronto, Ontario, Canada"), None, None, None),
    ("Brandon, Manitoba", None, None, "CA"),
    ("Kouroussa, Kankan", None, None, "GN"),
    ("Panama City, PA", "PA", None, "PA"),
    ("Puebla", "MX", None, "MX"),
    # Giro 2 (G1/D4.2): nome breve di micro-territorio da solo -> non risolto.
    ("Jersey", None, None, None),
    ("Georgia", None, None, "GE"),
    ("Tbilisi, Georgia", None, None, "GE"),
    ("Atlanta, Georgia", None, None, "US"),
    ("Lebanon", None, None, "LB"),
    ("Columbia", None, None, "CO"),
    ("Colombia", None, None, "CO"),
    ("Ontario", None, None, "CA"),
    ("Toronto; Ontario", None, None, "CA"),
    ("Toronto, Ontario", None, None, "CA"),
]

COLLISIONI_INTERNAZIONALI = [
    ("Toronto, ON", "CA", "Ontario"),
    ("Vancouver, BC", "CA", "British Columbia"),
    ("St. John's, NL", "CA", "Newfoundland and Labrador"),
    ("Sydney, NSW", "AU", "New South Wales"),
    ("Adelaide, SA", "AU", "South Australia"),
    ("Perth, WA", "AU", "Western Australia"),
    ("Melbourne, VIC", "AU", "Victoria"),
    ("München, BY", "DE", "Bavaria"),
    ("Berlin, BE", "DE", "State of Berlin"),
    ("Hamburg, HH", "DE", "Hamburg"),
    ("Mumbai, MH", "IN", "Maharashtra"),
    ("Bengaluru, KA", "IN", "Karnataka"),
    ("Chennai, TN", "IN", "Tamil Nadu"),
    ("Ahmedabad, GJ", "IN", "Gujarat"),
    ("São Paulo, SP", "BR", "São Paulo"),
    ("Rio de Janeiro, RJ", "BR", "Rio de Janeiro"),
    ("Monterrey, NL", "MX", "Nuevo León"),
    ("Guadalajara, JAL", "MX", "Jalisco"),
    ("Napoli, NA", "IT", "Campania"),
    ("Torino, TO", "IT", "Piedmont"),
    ("Milano, MI", "IT", "Lombardy"),
    ("Palermo, PA", "IT", "Sicily"),
    ("Firenze, FI", "IT", "Tuscany"),
    ("Roma, RM", "IT", "Lazio"),
    ("Geneva, GE", "CH", "Geneva"),
    ("Lugano, TI", "CH", "Ticino"),
]


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,country,state,atteso", CASI_REALI_40)
def test_40_esempi_indagine_su_snapshot_reale(loc, country, state, atteso):
    with GeoNamesResolver(SNAPSHOT_REALE) as r:
        res, _ = r.resolve_con_evidenza(loc, country=country, state=state)
    assert (res.country if res else None) == atteso


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,country,state", COLLISIONI_INTERNAZIONALI)
def test_collisioni_iso3166_2_su_snapshot_reale(loc, country, state):
    with GeoNamesResolver(SNAPSHOT_REALE) as r:
        res = r.resolve(loc)
    assert (res.country, res.state) == (country, state)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,country,state,raw_c,raw_s,atteso,atteso_stato", [
    ("Uxbridge", "GB", "South East", "United Kingdom", "South East", "GB", "England"),
    ("Not Specified", "GB", "South East", "GB", "South East", "GB", None),
    ("Adelaide", "AU", "SA", "au", "SA", "AU", "South Australia"),
    ("Hannover", "DE", "NI", "DE", "NI", "DE", "Lower Saxony"),
    ("Colombia", "CO", "Huila Department", "CU", "Huila Department", "CO", "Huila Department"),
])
def test_stato_parametro_iso3166_2_e_regioni_non_in_geonomes(
        loc, country, state, raw_c, raw_s, atteso, atteso_stato):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        raw = {"jobLocation": {"address": {
            "addressCountry": raw_c, "addressRegion": raw_s, "addressLocality": loc}}}
        geo = geografia_pubblica(loc, country, state, None, raw=raw)
        assert geo["country"] == atteso
        if atteso_stato is not None:
            assert geo["state"] == atteso_stato
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_tabella_iso3166_2_coerente_con_snapshot():
    with GeoNamesResolver(SNAPSHOT_REALE) as r:
        for cc, mappa in _SUDDIVISIONI_ISO.items():
            for sigla, admin1 in mappa.items():
                row = r._connection().execute(
                    "SELECT 1 FROM luoghi WHERE tipo='admin1' AND country=? AND admin1=?",
                    (cc, admin1)).fetchone()
                assert row is not None, f"{cc}-{sigla} -> admin1 {admin1} mancante"
                assert admin1 in {s["admin1"] for s in r._suddivisioni_da_codice(sigla, cc)}


# ── Giro 2 (14/12 sera): D1 feed-vs-città, D2 multi-paese, D3 stato, D4.1 ──

def _geo_feed(loc, feed_cc, feed_stato=None, db=None):
    raw = {"_jobposting": {"address": {"addressCountry": feed_cc}}}
    if feed_stato:
        raw["_jobposting"]["address"]["addressRegion"] = feed_stato
    configura_snapshot(SNAPSHOT_REALE)
    try:
        return geografia_pubblica(loc, db, None, None, raw=raw)
    finally:
        configura_snapshot(None)


# D1: il feed vince solo con (a) città esistente nel paese del feed, (b) stato
# coerente con la località, (c) località vuota/segnaposto/indirizzo. Altrimenti
# conflitto: vale la località se univoca, altrimenti non risolto; la
# riparazione storica salta e conta (motivo_salto='conflitto_feed').
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,feed,atteso_cc,atteso_salto", [
    ("Berlin", "NL", "DE", "conflitto_feed"),          # città univoca altrove
    ("Porto", "NL", "PT", "conflitto_feed"),
    ("Alicante", "NL", "ES", "conflitto_feed"),
    ("Lagos", "NL", "NG", "conflitto_feed"),
    ("Mannheim", "AT", "DE", "conflitto_feed"),
    ("Beringe Limburg Netherlands", "DE", "NL", "conflitto_feed"),
    ("Viet Nam", "US", None, "conflitto_feed"),        # paese esplicito diverso
    ("Mirzapur", "US", None, "conflitto_feed"),        # omonima, non univoca
    ("Barcelona", "US", None, "conflitto_feed"),       # 1.7M vs 815k: ambigua
    ("Latin America", "IT", None, "conflitto_feed"),   # descrittore d'area
    ("Kampen", "DE", None, "conflitto_feed"),          # NL/FI omonime
])
def test_d1_feed_non_sovrascrive_citta_univoca(loc, feed, atteso_cc, atteso_salto):
    geo = _geo_feed(loc, feed, db=feed)
    assert geo["country"] == atteso_cc
    assert geo["motivo_salto"] == atteso_salto
    assert geo["conflitto"] == (atteso_cc is not None)


# D1 casi che devono restare validi: la città esiste nel paese del feed (a) o
# il feed dichiara uno stato coerente con la località (b).
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,feed,feed_stato,atteso_cc,atteso_stato", [
    ("Paris", "US", "Texas", "US", "Texas"),
    ("Vienna", "US", "Missouri", "US", "Missouri"),
    ("Dublin", "US", "Virginia", "US", "Virginia"),
    ("Alexandria", "US", None, "US", "Virginia"),      # esiste nel feed: spareggio
    ("Manchester", "GB", None, "GB", "England"),
    ("Lebanon", "US", "Ohio", "US", "Ohio"),           # città nel feed + stato
    ("St. John", "US", None, "US", "Indiana"),
    ("Victoria", "CA", None, "CA", "British Columbia"),
])
def test_d1_feed_vince_con_prova(loc, feed, feed_stato, atteso_cc, atteso_stato):
    geo = _geo_feed(loc, feed, feed_stato, db=feed)
    assert geo["country"] == atteso_cc
    assert geo["state"] == atteso_stato
    assert geo["motivo_salto"] is None


# D2: più paesi distinti nella stessa stringa -> non risolto, mai l'ultimo token.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc", [
    "Charlotte, New York, Santa Clara, Remote - US, Canada",
    ("Canada (Remote), United States (Remote), United Kingdom (Remote) "
     "Mexico City, Mexico - Hybrid"),
    "Berlin, DE; Amsterdam, NL",
])
def test_d2_multi_paese_non_collassa(loc):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = geografia_pubblica(loc, "US", None, None)
        assert geo["country"] is None
        assert geo["motivo_salto"] == "multi_paese"
    finally:
        configura_snapshot(None)


# D3-D4 (campione 4): la regione rispetta lo stato VALIDO del feed; la
# città si cerca dentro quello stato e, se non c'e', regione = stato del
# feed e città vuota — MAI la città omonima piu' popolosa di un altro
# stato (regola B di Giuseppe, 15/12 sera: «San Mateo» con feed US/FL e'
# US Florida, non la città omonima della California).
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,feed,feed_stato,atteso_cc,atteso_stato,atteso_citta", [
    ("Malta, NY", "US", None, "US", "New York", None),     # Malta non è in NY
    ("MORA", "SE", None, "SE", "Dalarna", "Mora"),
    ("San Mateo", "US", "Florida", "US", "Florida", None),  # B: mai l'omonima in altro stato
])
def test_d3_stato_nella_localita_vince_sul_feed(loc, feed, feed_stato,
                                                atteso_cc, atteso_stato, atteso_citta):
    geo = _geo_feed(loc, feed, feed_stato, db=atteso_cc)
    assert (geo["country"], geo["state"], geo["city"]) == (
        atteso_cc, atteso_stato, atteso_citta)


# D4.1: le forme con prova esplicita vanno riconosciute (fascia A).
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,db,atteso_cc,atteso_stato,atteso_citta", [
    ("Philadelphia PA", "PA", "US", "Pennsylvania", "Philadelphia"),
    ("Seneca SC", "SC", "US", "South Carolina", "Seneca"),
    ("Charlotte NC - 214 North Tryon Street", "VC", "US", "North Carolina", "Charlotte"),
    ("Roadtex, Woodridge IL", "IL", "US", "Illinois", "Woodridge"),
    ("MD - Olney", "MD", "US", "Maryland", "Olney"),
    ("GA - Canton", "GA", "US", "Georgia", "Canton"),
    ("US-NY-Jamaica", "JM", "US", "New York", "Jamaica"),
    ("Canada-British Columbia", "CO", "CA", "British Columbia", None),
    ("317 Commercial St. NE, Albuquerque NM 87102", "NE", "US", "New Mexico", "Albuquerque"),
    ("Nottinghamshire", "TK", "GB", None, None),
    ("86 - MIGNE AUXANCES", "MQ", "FR", None, "Migné"),
    ("SAINT JEAN DES MAUVRETS", "JE", "FR", None, "Saint-Jean-des-Mauvrets"),
    ("Castelnuovo", "ME", "IT", None, "Castelnuovo"),
    ("Northwest, AL and Northeast, MS", "AL", "US", None, None),
])
def test_d4_1_forme_esplicite_riconosciute(loc, db, atteso_cc, atteso_stato, atteso_citta):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = geografia_pubblica(loc, db, None, None)
        assert geo["country"] == atteso_cc
        if atteso_stato is not None:
            assert geo["state"] == atteso_stato
        if atteso_citta is not None:
            assert geo["city"] == atteso_citta
    finally:
        configura_snapshot(None)


# D4.2: micro-territorio da città singola senza altra prova -> non risolto
# all'ingresso; nello storico resta (non si azzera) ed è conteggiato.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,db", [
    ("Norfolk", "NF"),
    ("Jersey", "JE"),
    ("Guernsey", "GG"),
])
def test_d4_2_micro_territori_nome_breve(loc, db):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        resolver = GeoNamesResolver(SNAPSHOT_REALE)
        res, _ = resolver.resolve_con_evidenza(loc)
        assert res.country is None or res.country != db
        geo = geografia_pubblica(loc, db, None, None)
        assert geo["country"] == db          # storico: resta, non si azzera
    finally:
        configura_snapshot(None)


# G1-b boomerang: nome di paese + sigla omonima di suddivisione NON risale al
# nome-paese->codice->stato (Malta->MT->Montana). Coppie: tutta la lista
# dinamica (nome ISO2 anche codice admin1 di un altro paese) + le 5 note.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_g1_boomerang_coppie_complete_dallo_snapshot():
    with GeoNamesResolver(SNAPSHOT_REALE) as r:
        conn = r._connection()
        paesi = {row["country"]: row["nome"] for row in conn.execute(
            "SELECT country, nome FROM luoghi WHERE tipo='country'")}
        admin1_codici = {row[0] for row in conn.execute(
            "SELECT DISTINCT admin1 FROM luoghi WHERE tipo='admin1' AND admin1 IS NOT NULL")}
        coppie = [(iso, nome) for iso, nome in paesi.items() if iso in admin1_codici]
        assert len(coppie) >= 24, f"attese >=24 coppie boomerang, trovate {len(coppie)}"
        note = {"PA": "Panama", "CO": "Colombia", "GE": "Georgia",
                "IN": "India", "MT": "Malta"}
        for iso, nome in note.items():
            assert (iso, nome) in coppie, f"coppia nota {iso}/{nome} non nello snapshot"
        # la catena proibita non scatta MAI: «Nome ISO2» dà il paese o non risolto
        for iso, nome in coppie:
            res = r.resolve(f"{nome} {iso}")
            assert res is None or res.country in (iso, None), \
                f"{nome} {iso} -> {res.country} (boomerang!)"
            res2 = r.resolve(f"{iso} {nome}")
            assert res2 is None or res2.country in (iso, None), \
                f"{iso} {nome} -> {res2.country} (boomerang!)"


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,atteso_cc", [
    ("Malta MT", "MT"),
    ("Malta, MT", "MT"),
    ("Panama PA", "PA"),
    ("India IN", "IN"),
    ("Georgia GA", "GE"),       # sigla != codice ISO del paese: vince il paese
    ("Colombia SC", "CO"),
    ("Malta, NY", "US"),        # D3: stato testuale rispettato, città vuota
])
def test_g1_boomerang_casi_nominati(loc, atteso_cc):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        resolver = GeoNamesResolver(SNAPSHOT_REALE)
        res, _ = resolver.resolve_con_evidenza(loc)
        assert res.country == atteso_cc
    finally:
        configura_snapshot(None)


# Casi validi del giro 1 che devono restare tali (senza feed: prova testuale).
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,db,atteso_cc", [
    ("Haciendas del Canada", "MX", "MX"),
    ("Brandon, Manitoba", "CA", "CA"),
    ("Kouroussa", "GN", "GN"),
    ("Panama City, PA", "PA", "PA"),
    ("Puebla", "MX", "MX"),
    ("Horn TG", "TG", "CH"),
    ("Küssnacht SZ", "SZ", "CH"),
])
def test_casi_validi_giro1_restan_validi(loc, db, atteso_cc):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = geografia_pubblica(loc, db, None, None)
        assert geo["country"] == atteso_cc
    finally:
        configura_snapshot(None)


# Casi validi del giro 1 con feed coerente (R5) che devono restare tali.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,feed,atteso_cc", [
    ("Halle", "DE", "DE"),
    ("Marlow", "DE", "DE"),
    ("Windsor", "GB", "GB"),
    ("BURGDORF", "CH", "CH"),
    ("Victoria", "CA", "CA"),
    ("Champoluc", "IT", "IT"),
    ("Al Ahsa Governorate", "SA", "SA"),
])
def test_casi_validi_giro1_con_feed_restan_validi(loc, feed, atteso_cc):
    geo = _geo_feed(loc, feed, db=feed)
    assert geo["country"] == atteso_cc
    assert geo["motivo_salto"] is None


# ── G2 (15/12): geografia_export — l'export legge il paese dalla colonna DB ──

def test_g2_export_paese_dalla_colonna_quando_resolver_divisa(snapshot_sintetico):
    # «Paris» nel sintetico esiste solo in FR; il DB dice US. Regola 18/12
    # (spec 2c): una sola prova per FR, nessuna per US -> nessuna lettura
    # sostenuta, paese vuoto (prima: US dalla colonna).
    geo = geografia_export("Paris", "US", None, None)
    assert geo["country"] is None
    assert geo["city"] is None
    assert geo["latitude"] is None
    # il vecchio comportamento invece scavalcava la colonna:
    assert geografia_pubblica("Paris", "US", None, None)["country"] == "FR"


def test_g2_export_parita_identica_quando_resolver_concorda(snapshot_sintetico):
    # Resolver e DB d'accordo: risultato IDENTICO a geografia_pubblica.
    attesa = geografia_pubblica("Berlin, Germany", "DE", None, None)
    geo = geografia_export("Berlin, Germany", "DE", None, None)
    assert geo == attesa
    assert geo["country"] == "DE"
    assert geo["city"] == "Berlin"


def test_g2_export_citta_coerente_col_paese_db(snapshot_sintetico):
    # DB = Colombia, localita' «Bogotá»: il resolver la risolve a CO == DB:
    # parita' piena, citta' popolata.
    geo = geografia_export("Bogotá", "CO", None, None)
    assert geo["country"] == "CO"
    assert geo["city"] == "Bogotá"


def test_g2_export_senza_snapshot_come_prima(snapshot_sintetico):
    configura_snapshot(None)
    try:
        geo = geografia_export("Berlin", "DE", "Berlin", "Berlin")
        assert geo["country"] == "DE"
        assert geo["geo_status"] == "legacy"
        assert geo["city"] == "Berlin"
    finally:
        configura_snapshot(snapshot_sintetico)


@pytest.mark.parametrize("country", [None, "XX", ""])
def test_g2_export_paese_db_non_valido_come_prima(snapshot_sintetico, country):
    # Colonna assente/non valida: comportamento invariato (geografia_pubblica).
    attesa = geografia_pubblica("Paris", country, None, None)
    geo = geografia_export("Paris", country, None, None)
    assert geo == attesa


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_g2_export_munster_parita_con_nuovo_resolver():
    # Caso reale del giro 1 («solo export»: il resolver di MAIN dava IE/Munster
    # su DB=DE): con il resolver del ramo geografia_pubblica concorda col DB,
    # quindi geografia_export e' identica — la protezione G2 resta sui casi in
    # cui il resolver propone ancora un paese diverso dalla colonna (es. il
    # prefisso ATS del test seguente).
    configura_snapshot(SNAPSHOT_REALE)
    try:
        attesa = geografia_pubblica("Münster", "DE", None, None)
        assert attesa["country"] == "DE"
        geo = geografia_export("Münster", "DE", None, None)
        assert geo == attesa
        assert geo["city"] is not None
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_g2_export_jamaica_prefisso_ats_restano_colonna():
    # «US-NY-Jamaica» con DB=JM: il resolver lo risolverebbe a US, l'export
    # resta fedele alla colonna (la riparazione storica sistemera' il DB).
    configura_snapshot(SNAPSHOT_REALE)
    try:
        vecchia = geografia_pubblica("US-NY-Jamaica", "JM", None, None)
        assert vecchia["country"] == "US"
        # Regola 18/12: prefisso ATS = due prove (paese + stato) contro il
        # solo nome «Jamaica»: vince la stringa (Jamaica, Queens, NY).
        geo = geografia_export("US-NY-Jamaica", "JM", None, None)
        assert geo["country"] == "US"
    finally:
        configura_snapshot(None)


# ── Giro 3 (15/12): soglia «città univoca» parametrica + capitali ───────────

def test_soglia_default_10x_non_risolve_toledo_sintetico(snapshot_sintetico):
    resolver = GeoNamesResolver(snapshot_sintetico)
    assert resolver.soglia_dominanza == 10.0     # default nel codice: 10x
    riga, verdetto = resolver._citta_univoca("Toledo")   # US 265k vs ES 86k
    assert riga is None and verdetto == "ambigua"


def test_soglia_2x_risolve_toledo_sintetico(snapshot_sintetico):
    resolver = GeoNamesResolver(snapshot_sintetico, soglia_dominanza=2.0)
    riga, verdetto = resolver._citta_univoca("Toledo")
    assert riga is not None and verdetto == "dominante" and riga["country"] == "US"
    # pareggio di popolazione: mai forzato (St Claude/MB del giro 2)
    resolver_1x = GeoNamesResolver(snapshot_sintetico, soglia_dominanza=1.0)
    assert resolver_1x._citta_univoca("Toledo")[1] == "dominante"


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("nome,cc_10x,cc_2x", [
    ("Toledo", None, None),      # reale ha >2 omonime (US/ES/PH): ambigua ovunque
    ("Barcelona", None, "ES"),
    ("Cordoba", None, "AR"),     # falso positivo atteso a 2x: vince l'Argentina
    ("Valencia", None, None),    # ~2.02x: dipende dalle omonime, resta ambigua
    ("Cambridge", None, None),
])
def test_soglia_verdetti_reali_10x_vs_2x(nome, cc_10x, cc_2x):
    r10 = GeoNamesResolver(SNAPSHOT_REALE)
    riga10, _ = r10._citta_univoca(nome)
    assert (riga10["country"] if riga10 else None) == cc_10x
    r2 = GeoNamesResolver(SNAPSHOT_REALE, soglia_dominanza=2.0)
    riga2, _ = r2._citta_univoca(nome)
    assert (riga2["country"] if riga2 else None) == cc_2x


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_variante_capitale_nazionale_sempre_univoca():
    r10 = GeoNamesResolver(SNAPSHOT_REALE)
    assert r10._citta_univoca("Dublin")[1] == "dominante"   # gia' 10x: IE >> US
    rcap = GeoNamesResolver(SNAPSHOT_REALE, capitale_sempre_univoca=True)
    riga, verdetto = rcap._citta_univoca("Victoria")   # capitale di SC, omonima CA
    assert verdetto == "capitale" and riga["country"] == "SC"
    # nome non capitale: invariato
    assert rcap._citta_univoca("Cambridge")[0] is None


# ── Giro 3 (15/12, ciclo G4): bug trovati sul campione3 e corretti ──────────

@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,atteso", [
    ("National, ZA", None),          # «Za» e' una città della CI: mai come città
    ("Rosemont, PA", "US"),          # A2: PA sigla di stato USA -> US Pennsylvania
    ("Beaver County, PA", None),
    ("Birmingham, West Midlands, UK", None),  # non risolto: GB storico resta
    ("Halethorpe, Maryland", None),  # Maryland US/LR: la città AU non vince
    ("US; Remote", "US"),
    ("FR - Paris", "FR"),            # Parigi FR, non il canton Friborgo CH
    ("41 - Chambord", "FR"),         # dipartimento valido anche senza comune
    ("16 - ST LAURENT DE CERIS", "FR"),
    ("24 - 7 on call", None),        # comune numerico: niente prova FR
])
def test_giro3_bug_sigla_come_citta_e_fix(loc, atteso):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        resolver = GeoNamesResolver(SNAPSHOT_REALE)
        res, _ = resolver.resolve_con_evidenza(loc)
        assert (res.country if res else None) == atteso
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_giro3_hint_city_stale_non_rubano_il_verdetto():
    # La colonna city del DB puo' essere stale («Us» scritto dal vecchio
    # pipeline): non deve trascinare il resolver sulla micro-città omonima.
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = geografia_export("US; Remote", "US", None, "Us")
        assert geo["country"] == "US"
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,atteso", [
    ("Baltimore, Maryland", "US"),   # i form «Città, Stato-testuale» restano US
    ("Baltimore, MD", "US"),
    ("Springfield, Illinois", "US"),
    ("Miami, Florida", "US"),
    ("Wareham, MA", "US"),           # A2: sigla di stato USA -> US Massachusetts
    ("MD - Olney", "US"),
    ("IN - Hobart", "US"),
])
def test_giro3_forme_usa_invariate(loc, atteso):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        resolver = GeoNamesResolver(SNAPSHOT_REALE)
        res, _ = resolver.resolve_con_evidenza(loc)
        assert (res.country if res else None) == atteso
    finally:
        configura_snapshot(None)


# ---------------------------------------------------------------------------
# Giro 4 (15/12 sera) — difetti trovati leggendo il campione3 a mano.
# Per ogni classe: test rosso -> fix -> verde. Cerca la CLASSE, non il caso.
# ---------------------------------------------------------------------------

def _geo_feed4(loc, feed, feed_stato=None, db=None):
    raw = {}
    if feed:
        raw["country"] = feed
    if feed_stato:
        raw["state"] = feed_stato
    return geografia_pubblica(loc, db, None, None, raw=raw or None)


# A1: sigla fra parentesi dopo un comune = provincia/cantone/Land, mai paese
# ISO; HTML entity (&nbsp;) decodificate prima del parsing.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,atteso_cc,atteso_citta", [
    ("vicinanze Castrezzato&nbsp;(BS).", "IT", None),   # &nbsp; non rompe il comune
    ("Castrezzato (BS)", "IT", "Castrezzato"),
    ("Pegognaga (MN)", "IT", "Pegognaga"),
    ("Rubano (PD)", "IT", "Rubano"),
    ("&nbsp;Valdobbiadene (TV)", "IT", "Valdobbiadene"),
    ("Nassaunbsp;", None, None),
])
def test_giro4_a1_sigla_parentesi_mai_paese(loc, atteso_cc, atteso_citta):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None, db=atteso_cc)
        assert geo["country"] == atteso_cc
        assert geo["city"] == atteso_citta
    finally:
        configura_snapshot(None)


# A2: «Città, XX» con XX sigla di stato USA -> US con stato XX (città vuota se
# la città non e' nello stato per quella sigla), mai l'omonima piu' popolosa
# in un altro paese; province CA e stati AU si decidono con la prova
# (città, admin1), se nessuna si verifica -> non risolto.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,feed,feed_stato,atteso_cc,atteso_stato", [
    ("Wareham, MA", None, None, "US", "Massachusetts"),
    ("High Wycombe, WA", None, None, "AU", "Western Australia"),
    ("Borroloola, NT", None, None, None, None),       # prova AU/PA fallisce
    ("Berlin, DE", None, None, "DE", "State of Berlin"),  # DE e' Germania, non DE US
    ("Augusta, ME", None, None, "US", "Maine"),  # vince la prova USA, non Augusta IT
    ("Willington, CT", None, None, "US", "Connecticut"),  # CT non e' ISO: US anyway
])
def test_giro4_a2_citta_sigla_stato_usa(loc, feed, feed_stato,
                                        atteso_cc, atteso_stato):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, feed, feed_stato, db=None)
        assert geo["country"] == atteso_cc
        assert geo["state"] == atteso_stato
    finally:
        configura_snapshot(None)


# A3: un token che e' il nome di un PAESE non si passa mai al lookup città.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_giro4_a3_nome_paese_mai_citta():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4("Remote - Australia: Select locations", None, db="AU")
        assert geo["country"] == "AU"
        assert geo["city"] is None
    finally:
        configura_snapshot(None)


# A4: un «country» del feed che coincide con la sigla dello stato USA gia'
# presente nel testo e' una sigla di stato, non un paese.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_giro4_a4_feed_country_sigla_stato_usa():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4("Boston Massachusetts United States of", "MA", db="US")
        assert geo["country"] == "US"
    finally:
        configura_snapshot(None)


# A5: dipartimenti d'oltremare 971/972/973/974/976 -> GP/MQ/GF/RE/YT, il
# comune si cerca in QUEL territorio, mai regione metropolitana FR.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,atteso_cc,atteso_citta", [
    ("974 - Saint-Leu - REGION SUD-OUEST DE L'ILE", "RE", "Saint-Leu"),
    ("971 - Port-Louis", "GP", "Port-Louis"),
    ("59 - Bailleul", "FR", "Bailleul"),     # metropoli invariata
])
def test_giro4_a5_dipartimenti_oltremare(loc, atteso_cc, atteso_citta):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None)
        assert geo["country"] == atteso_cc
        if atteso_citta:
            assert geo["city"] == atteso_citta
    finally:
        configura_snapshot(None)


# A6: separatori « / » e « | » come «;»: piu' sedi in piu' paesi -> non risolto.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc", [
    ("Austin, Texas / Monterrey, Nuevo León"),
    ("CA-BC-Vancouver | US-NV"),
    ("London, England, United Kingdom; New York, New York, United States"),
])
def test_giro4_a6_multisede_separatori(loc):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        resolver = GeoNamesResolver(SNAPSHOT_REALE)
        res, _ev = resolver.resolve_con_evidenza(loc)
        assert res.country is None
        assert res.motivo_salto == "multi_paese"
    finally:
        configura_snapshot(None)


# A7: «St»/«St.»/«ST» e' Saint o Street: mai una suddivisione (Streymoy FO).
# Stessa classe: numeri di civico non sono FIPS di municipi («131 PIONEER
# ROAD» non e' San Sebastian PR) e «(US)» in «Remote (US)» resta il paese.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc", [
    ("St James Hospital; Butte Clinic"),
    ("L21080400_2310 N 1ST ST"),
    ("131 PIONEER ROAD"),
])
def test_giro4_a7_st_mai_suddivisione(loc):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        resolver = GeoNamesResolver(SNAPSHOT_REALE)
        res, _ = resolver.resolve_con_evidenza(loc)
        assert res.country != "FO"
        assert res.country != "PR"
        assert res.country is None
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_giro4_a7_parentesi_us_remote_resta_paese():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        resolver = GeoNamesResolver(SNAPSHOT_REALE)
        res, _ = resolver.resolve_con_evidenza("Remote (US)")
        assert res.country == "US"
        assert res.city is None  # «Us» FR (stale city) non ruba il verdetto
    finally:
        configura_snapshot(None)


# B: stato_raw valido = la città si cerca DENTRO quello stato; se non c'e',
# regione = stato_raw e città vuota. Mai una città omonima in un altro stato;
# elenco di piu' stati dello stesso paese -> paese si', regione vuota.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,feed,feed_stato,atteso_cc,atteso_stato,atteso_citta", [
    ("Dundee", "US", "OH", "US", "Ohio", None),
    ("Ashford", "US", "WA", "US", "Washington", None),
    ("Ashton", "US", "MD", "US", "Maryland", None),
    ("Eldorado", "US", "Arkansas", "US", "Arkansas", None),
    ("Shikarpur", "IN", "Karnataka", "IN", "Karnataka", None),
    ("San Mateo", "US", "Florida", "US", "Florida", None),
    ("California, New Mexico, Florida, Massachusetts", None, None, "US", None, None),
])
def test_giro4_b_regione_dentro_stato_feed(loc, feed, feed_stato,
                                           atteso_cc, atteso_stato, atteso_citta):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, feed, feed_stato, db=atteso_cc)
        assert (geo["country"], geo["state"], geo["city"]) == (
            atteso_cc, atteso_stato, atteso_citta)
    finally:
        configura_snapshot(None)


# C: stato del feed coerente col paese del feed = prova sufficiente anche se
# la città non e' nello snapshot; elenco di citta' del paese del feed non e'
# un conflitto (paese = feed, regione/città vuote). I conflitti veri restano
# saltati: città che esiste (univoca o risolta) solo in un altro paese.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,feed,feed_stato,atteso_cc,atteso_stato", [
    ("Amenia", "US", "NY", "US", "New York"),
    ("La Sal", "US", "UT", "US", "Utah"),
    ("Ontario Center", "US", "New York", "US", "New York"),
    ("Lopez", "US", "PA", "US", "Pennsylvania"),
    ("Canning", "CA", "NOVA SCOTIA", "CA", "Nova Scotia"),
    ("Somerton", "AU", "VIC", "AU", "Victoria"),
    ("Leipzig, Chemnitz, Dresden, Halle", "DE", None, "DE", None),
    ("Düsseldorf, Munich, Frankfurt", "DE", "Hessen", "DE", None),
    ("Hilversum - Zeewolde - Thuis", "NL", None, "NL", None),
    ("Naumburg/Laucha", "DE", None, "DE", None),
    ("San Diego - Headquarters", "US", None, "US", "California"),
])
def test_giro4_c_stato_feed_prova_sufficiente(loc, feed, feed_stato,
                                              atteso_cc, atteso_stato):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, feed, feed_stato, db=atteso_cc)
        assert geo["country"] == atteso_cc
        assert geo["state"] == atteso_stato
        assert geo["motivo_salto"] is None
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,feed,feed_stato,atteso_cc", [
    ("Malaga", "Australia", "Western Australia", "ES"),
    ("Riverside", "NG", None, "US"),
    ("Noida, New Delhi, Delhi / NCR", "US", None, "IN"),
    ("Heilbron - Stuttgart", "DE", None, "ZA"),
    ("Westfalia - RS - Dortmund", "DE", None, "BR"),
])
def test_giro4_c_conflitti_veri_restan_saltati(loc, feed, feed_stato, atteso_cc):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, feed, feed_stato, db=atteso_cc)
        # saltate: il paese storico resta (non si azzera mai) e si conta.
        assert geo["country"] == atteso_cc
        assert geo["motivo_salto"] == "conflitto_feed"
    finally:
        configura_snapshot(None)


# D: controlli «non cambiati» che avevano invece una prova esplicita:
# contee inglesi (X, Norfolk|Devon|... con X in GB -> GB), CAP canadese con
# provincia, sigla ISO esplicita in forma «Citta, Strada, DE, PLZ», sigla-
# prima «NE Omaha», coppie «Citta NomeStato» US.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,db,atteso_cc", [
    ("Norwich, Norfolk", "NF", "GB"),
    ("Great Yarmouth, Norfolk", "NF", "GB"),
    ("Thetford, Norfolk", "NF", "GB"),
    ("HMP Norwich, Norfolk NR1 4LU", "NF", "GB"),
    ("692 McKay St, Kingston, ON K7M 7G2", "JM", "CA"),
    ("Königslutter - Beienrode, Beienroder Hauptstr. 1, DE, 38154", "NP", "DE"),
    ("Northeim, DE, 37154", "US", "DE"),
    ("NE Omaha", "NE", "US"),
    ("Bellmawr New Jersey, Philadelphia Pennsylvania", "JE", "US"),
    ("Vancouver (NE Downtown / Harbour Centre / Gastown / Yaletown), Canada",
     "NE", "CA"),
])
def test_giro4_d_controlli_finti_con_prova(loc, db, atteso_cc):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None, None, db=db)
        assert geo["country"] == atteso_cc
    finally:
        configura_snapshot(None)


# D: senza prova esplicita restano com'erano (il paese non si azzera mai).
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,db", [
    ("West Norfolk", "NF"),                 # nessuna citta' nella contea
    ("Clyst St. Mary, Devon", "JE"),        # citta' assente dallo snapshot
    ("London, Bristol, Manchester", "JM"),  # lista GB senza stato/prova
    ("Borroloola, NT", "PA"),               # prova NT fallisce, storico resta
])
def test_giro4_d_senza_prova_resta_come_era(loc, db):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None, None, db=db)
        assert geo["country"] == db
    finally:
        configura_snapshot(None)


# Caversham/Forest Town: contea inglese del feed assente da GeoNames admin1 —
# paese = feed, regione = la stringa dichiarata dal feed.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,feed_stato,atteso_stato", [
    ("Caversham", "Oxfordshire", "Oxfordshire"),
    ("Forest Town", "Nottinghamshire", "Nottinghamshire"),
])
def test_giro4_c_contea_gb_feed(loc, feed_stato, atteso_stato):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, "United Kingdom", feed_stato, db=None)
        assert geo["country"] == "GB"
        assert geo["state"] == atteso_stato
    finally:
        configura_snapshot(None)


# ═══ Giro 4b (16/12 notte): i 5 residui del campione4 come CLASSI ═══

# Classe 1: separatori dash normalizzati (« - », «- », « -», «–», «—») e, in
# generale, con il nome esteso di un paese nel testo un token ambiguo
# stato/paese (Georgia, Jersey, Panama…) si risolve DENTRO quel paese.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc", [
    "United States- Atlanta, Georgia",   # trattino senza spazio prima
    "United States - Atlanta, Georgia",
    "United States -Atlanta, Georgia",   # trattino senza spazio dopo
    "United States – Atlanta, Georgia",  # en-dash
    "United States — Atlanta, Georgia",  # em-dash
    "Atlanta, Georgia, United States",   # gerarchia classica
    "Atlanta, Georgia, USA",
])
def test_giro4b_1_dash_e_token_ambiguo_dentro_paese_nominato(loc):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None, db="US")
        assert geo["country"] == "US"
        assert geo["state"] == "Georgia"
        assert geo["city"] == "Atlanta"
    finally:
        configura_snapshot(None)


# …ma il trattino DENTRO la parola non divide: «Wilkes-Barre» resta un nome.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_giro4b_1_trattino_interno_non_divide():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4("Wilkes-Barre, PA", None, db=None)
        assert geo["country"] == "US"
        assert geo["state"] == "Pennsylvania"
        assert geo["city"] == "Wilkes-Barre"
    finally:
        configura_snapshot(None)


# Classe 2: «CAP Città» in un segmento (ES/IT/DE/FR/NL…) — togli il CAP,
# risolvi la citta'; MAI gli US di default dagli articoli «de»/«la» (codici
# admin1 di Delaware/Louisiana negli indirizzi spagnoli/italiani).
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,atteso_cc,atteso_citta", [
    ("Carrer de la Llacuna 161, 08018 Barcelona", "ES", "Barcelona"),
    ("10117 Berlin", "DE", "Berlin"),
    ("00184 Roma", "IT", "Rome"),
    ("69002 Lyon", "FR", "Lyon"),
])
def test_giro4b_2_cap_prima_della_citta(loc, atteso_cc, atteso_citta):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None, db=None)
        assert geo["country"] == atteso_cc
        assert geo["city"] == atteso_citta
    finally:
        configura_snapshot(None)


# Classe 3: prefisso gerarchico «US NM …» (con spazi) o «US-NM-…» fissa paese
# e stato: i token successivi (indirizzo, «W. Bender» = municipio MD) non
# possono cambiare paese.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,atteso_stato", [
    ("US NM Hobbs 1507 W. Bender", "New Mexico"),
    ("US-NM-Hobbs", "New Mexico"),
    ("US NM Hobbs", "New Mexico"),
    ("US-NC-Bolivia", "North Carolina"),
])
def test_giro4b_3_prefisso_gerarchico_fissa_paese_e_stato(loc, atteso_stato):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None, db="US")
        assert geo["country"] == "US"
        assert geo["state"] == atteso_stato
    finally:
        configura_snapshot(None)


# Classe 4: mai l'omonimo piu' popoloso di UN solo token quando l'altro token
# a pari livello non esiste in quel paese («Lavaux - Oron»: Oron NG non vince
# su Lavaux, distretto CH — non verificabile -> non risolto, il paese storico
# non si azzera).
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_giro4b_4_mai_dominante_su_token_unico():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4("Lavaux - Oron", None, db="DE")
        assert geo["country"] == "DE"      # il paese non si azzera mai
        assert geo["city"] is None
        assert geo["geo_status"] != "resolved" or geo["city"] is None
        libero = _geo_feed4("Lavaux - Oron", None, db=None)
        assert libero["country"] is None   # fail-closed, mai NG
    finally:
        configura_snapshot(None)


# Classe 5: lista con «/» — tutti i token devono avere un candidato nello
# stesso paese, altrimenti non risolto; MAI il paese dell'ultimo token.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc", [
    "Chaguanas/ Caroni/ Freeport",   # TT + TT + BS -> mai BS
    "Seoul/Bangkok",                 # KR + TH -> non risolto
])
def test_giro4b_5_lista_mista_mai_paese_ultimo_token(loc):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None, db="TT")
        assert geo["country"] == "TT"      # il paese non si azzera mai
        assert geo["city"] is None
        libero = _geo_feed4(loc, None, db=None)
        assert libero["country"] is None   # fail-closed
    finally:
        configura_snapshot(None)


# …e la lista TUTTA nello stesso paese continua a valere (controllo).
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_giro4b_5_lista_mono_paese_vale():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4("Leipzig / Schkeuditz / Halle (Saale)", None, db=None)
        assert geo["country"] == "DE"
        assert geo["city"] == "Leipzig"
    finally:
        configura_snapshot(None)


# ═══ Conferme chieste da Giuseppe (report: CONFERMATO + prova) ═══

# (a) Liste multi-citta': per OGNI token con candidati, il candidato deve
# esistere nel paese del feed; se tutti si' -> paese del feed, citta' NULL,
# nessun conflitto. Token senza candidati (Thuis) sono neutrali.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_giro4b_conferma_a_liste_multi_citta():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        for loc, feed in (("Leipzig, Chemnitz, Dresden, Halle", "DE"),
                          ("Hilversum - Zeewolde - Thuis", "NL"),
                          ("Naumburg/Laucha", "DE"),
                          ("Düsseldorf, Munich, Frankfurt", "DE")):
            geo = _geo_feed4(loc, feed, db="ZZ")
            assert geo["country"] == feed, loc
            assert geo["city"] is None, loc
            assert geo["motivo_salto"] is None, loc
            assert geo["conflitto"] is False, loc
        # lista MISTA (Paris candidata solo FR): conflitto, non il feed
        mista = _geo_feed4("Leipzig, Chemnitz, Paris", "DE", db="ZZ")
        assert mista["country"] is None
        assert mista["motivo_salto"] == "conflitto_feed"
    finally:
        configura_snapshot(None)


# (b) L'ordine di precedenza documentato nel docstring di geonames.py:
#  1. rumore/parentesi; 2. nomi di paese pieni prima delle citta';
#  3. boomerang inverso; 4. prefissi DOM-TOM PRIMA della regola FR;
#  5. vincolo stato/regione del feed.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_giro4b_conferma_b_precedenza_documentata():
    from nivult.ats import geonames as _gn
    doc = _gn.__doc__
    assert "ORDINE DI PRECEDENZA" in doc
    for voce in ("parentesi", "nomi di paese", "boomerang", "DOM-TOM",
                 "vincolo stato/regione del feed"):
        assert voce in doc
    configura_snapshot(SNAPSHOT_REALE)
    try:
        # 1. rumore/parentesi: la sigla fra parentesi e' provincia, mai ISO
        geo = _geo_feed4("Castrezzato (BS)", None, db="IT")
        assert geo["country"] == "IT"
        # 2. nome di paese pieno prima della tabella citta'
        geo = _geo_feed4("Remote - Australia: Select locations", None, db="AU")
        assert geo["country"] == "AU"
        # 3. boomerang inverso: MA e' Massachusetts, mai il Marocco
        geo = _geo_feed4("Boston Massachusetts United States of", "MA", db="US")
        assert geo["country"] == "US"
        geo = _geo_feed4("Wareham, MA", None, db=None)
        assert (geo["country"], geo["state"]) == ("US", "Massachusetts")
        # 4. DOM-TOM (anche i nuovi 975/977/978/986/987/988) prima della FR
        for loc, atteso_cc, atteso_citta in (
                ("974 - Saint-Leu", "RE", "Saint-Leu"),
                ("972 - Sainte-Luce", "MQ", "Sainte-Luce"),
                ("98701 Papeete", "PF", "Papeete"),
                ("98801 Nouméa", "NC", "Nouméa"),
                ("97500 Saint-Pierre", "PM", "Saint-Pierre")):
            geo = _geo_feed4(loc, None, db=None)
            assert geo["country"] == atteso_cc, loc
            assert geo["city"] == atteso_citta, loc
        # CAP tedesco omografico 977xx: NON va nel DOM-TOM
        geo = _geo_feed4("97762 Hammelburg", None, db=None)
        assert geo["country"] == "DE"
        # 5. vincolo stato/regione del feed
        geo = _geo_feed4("Dundee", "US", "OH", db="US")
        assert (geo["country"], geo["state"]) == ("US", "Ohio")
    finally:
        configura_snapshot(None)


# Giro 5 (16/12): regressione g4b — «Walldorf, Baden» (comune DE-BW + regione
# storica Baden) non deve finire sulla cittadina Baden AT/CH; se il primo
# token ha un candidato in DE-BW e la coda e' «Baden», vale DE Baden-Wurttemberg.
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,citta", [
    ("Walldorf, Baden", "Walldorf"),
    ("Pfullendorf, Baden", "Pfullendorf"),
    ("Mosbach, Baden", "Mosbach"),
    ("Rheinstetten, Baden", "Rheinstetten"),
    ("Stockach, Baden", "Stockach"),
    ("Wehr, Baden", "Wehr"),
    ("Heddesheim, Baden", "Heddesheim"),
    ("Eppelheim, Baden", "Eppelheim"),
    ("Weingarten (Baden)", "Weingarten"),
])
def test_giro5_coda_baden_con_citta_in_bw(loc, citta):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None, db="AT")
        assert geo["country"] == "DE", loc
        assert geo["state"] == "Baden-Wurttemberg", loc
        assert geo["city"] == citta, loc
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("loc,atteso_cc,atteso_stato", [
    ("Baden, Austria", "AT", "Lower Austria"),
    ("Baden bei Wien", "AT", "Lower Austria"),
    ("Baden, AG", "CH", "Aargau"),
])
def test_giro5_baden_esplicito_resta_at_ch(loc, atteso_cc, atteso_stato):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _geo_feed4(loc, None, db=None)
        assert (geo["country"], geo["state"]) == (atteso_cc, atteso_stato), loc
        assert geo["city"] == "Baden", loc
    finally:
        configura_snapshot(None)
