"""Invarianti della regola di geografia_export (18/12/2026)."""
import os

import pytest

from nivult.ats.geonames import configura_snapshot, resolver_globale
from nivult.ats.normalizzazione import geografia_export

SNAPSHOT = os.environ.get("NIVULT_GEONAMES_SNAPSHOT",
                          "/opt/nivult/wave3-snapshots/geonames.sqlite3")
if not os.path.exists(SNAPSHOT):
    pytest.skip("snapshot GeoNames assente", allow_module_level=True)


@pytest.fixture(autouse=True)
def _snapshot():
    # Altri file (test_paese_stati_usa) chiudono con configura_snapshot(None):
    # senza questa fixture geografia_export cadeva nel ramo legacy (= DB) e
    # il file falliva 8/11 se lanciato dopo di loro.
    configura_snapshot(SNAPSHOT)
    yield
    configura_snapshot(None)


def _regione_nel_paese(g):
    if not g["state"] or not g["country"]:
        assert not g["state"] and not g["city"] or g["country"]
        return True
    r = resolver_globale()
    return r._stato(g["state"], g["country"]) is not None


@pytest.mark.parametrize("loc,db,state,city,atteso", [
    ("Lombardia", "IT", "Lombardy", None, "IT"),          # una sola prova non rovescia il DB
    ("Münster", "DE", None, None, "DE"),
    ("Kingston upon Thames", "JM", None, None, None),     # V usa un pezzo solo, P una prova: vuoto
    ("Arizona", "HN", None, None, "US"),                  # parita': regione batte citta'
    ("Goa", "PH", None, None, "IN"),
    ("Georgia", "US", None, None, None),                  # paese che e' anche stato: pari livello
    ("Rochester, Kent", "US", None, None, None),          # nessuna lettura sostenuta
    ("West Perth, WA", "US", None, None, "AU"),           # sigla ADM1 accanto alla citta'
    ("Scarborough,ON", "GB", None, None, "CA"),
    ("Cham ZG", "DE", None, None, "CH"),
    ("Ede, Gelderland", "NG", None, None, "NL"),
    ("New York NY", "NP", None, None, "US"),
    ("Tbilisi, Tbilisi, Georgia", "US", None, None, "GE"),
    ("Crofton, YOR, GB", "US", None, None, "GB"),
    ("Jena, Thüringen, DE", "DE", "Thuringia", "Jena", "DE"),
    ("München (DE)", "DE", "Delaware", None, "DE"),       # state DB inquinato
    ("Oregon, Portland", "US", "Oregon", "Portland", "US"),
    ("US - CO - Pueblo", "US", None, None, "US"),
])
def test_paese(loc, db, state, city, atteso):
    g = geografia_export(loc, db, state, city)
    assert g["country"] == atteso
    assert _regione_nel_paese(g)


def test_colonne_db_non_rovesciano_paese_esplicito():
    # city=Maryland / state=New South Wales dal lettore vecchio non contano
    g = geografia_export("Annapolis Junction, Maryland", "US", "New South Wales", "Maryland")
    assert (g["country"], g["state"]) == ("US", "Maryland")


@pytest.mark.parametrize("state,db,atteso", [
    ("FR", "FR", "FR"), ("Alba", "IT", "IT"), ("Bavaria", "US", "DE")])
def test_localita_vuota(state, db, atteso):
    g = geografia_export(None, db, state, None)
    assert g["country"] == atteso
    assert _regione_nel_paese(g)


def test_mai_regione_fuori_dal_paese():
    for loc, db in [("Lombardia", "MX"), ("Freiburg im Breisgau", "CH"), ("Georgia", "US"),
                    ("Columbia", "CO"), ("Newcastle", "AU")]:
        g = geografia_export(loc, db, None, None)
        assert _regione_nel_paese(g), (loc, g)


@pytest.mark.parametrize("loc,db,atteso", [
    ("Cologne, NR, Germany", "DE", "DE"),          # sigla in mezzo non e' un altro paese
    ("Gdańsk, PG, Poland", "PL", "PL"),
    ("Tianjin, TJ, CN", "CN", "CN"),
    ("Zhuhai, GD, CN, 519080", "CN", "CN"),
    ("Columbia, Maryland, United States", "US", "US"),
    ("Salvador, BR", "BR", "BR"),
    ("Jersey, United Kingdom", "GB", "GB"),        # DB = paese nominato nel testo
    ("United States, RW, US", "US", "US"),
    ("Dover, DE", "US", "US"),                     # negativo: Delaware resta
])
def test_paese_esplicito_in_coda(loc, db, atteso):
    g = geografia_export(loc, db, None, None)
    assert g["country"] == atteso
    assert _regione_nel_paese(g)


def test_sigla_regione_di_altro_paese_resta_multi():
    # «Athens, GA»: GA e' la Georgia US con Athens dentro: il lettore non la
    # scavalca col GR in coda (resta multi-paese, nessun paese).
    from nivult.ats.geonames import risolvi_con_evidenza
    res, _ev = risolvi_con_evidenza("Athens, GA, GR")
    assert res is None or res.country is None


@pytest.mark.parametrize("loc,state,atteso,citta", [
    ("Remote job", "New York", "US", None),
    ("Not Specified", "Wien", "AT", None),
    ("Hartheim", "Baden-Württemberg", "DE", "Hartheim"),
    ("Gosier", "Guadeloupe", "GP", None),
    ("Remote", "Georgia", None, None),             # negativo: stato US e paese GE
])
def test_db_vuoto_usa_lo_state(loc, state, atteso, citta):
    g = geografia_export(loc, None, state, None)
    assert g["country"] == atteso
    assert g["city"] == citta
    assert _regione_nel_paese(g)


@pytest.mark.parametrize("loc,state,db,atteso", [
    # veto: un solo toponimo, state regione riconoscibile di un altro paese
    ("Santa Clara", "California", "CU", None),
    ("Dover", "NH", "GB", None),
    ("Richmond", "BC", "US", None),
    ("Warsaw", "IN", "PL", None),
    ("Lincoln", "England", "US", None),
    ("Saint Pierre", "La Réunion", "MU", None),
    # nessun veto: state del paese DB, o non riconoscibile
    ("Bolton", "Manchester", "GB", "GB"),
    ("Langenfeld", "NRW", "DE", "DE"),
    ("Paris", "IDF", "FR", "FR"),
    ("Paris", "FR", "FR", "FR"),
    # state non riconoscibile + toponimo con omonime estere rilevanti: vuoto
    ("Coventry", "Warwickshire", "GB", None),
    ("Halifax", "Calderdale", "CA", None),
    ("Brentwood", "Essex", "US", None),
    ("Olney", "Buckinghamshire", "US", None),
    # ... ma non se l'omonima estera e' minuscola (Sheffield, Alabama)
    ("Sheffield", "Yorkshire", "GB", "GB"),
    # ... ne' senza prova di citta' o senza state
    ("Not Specified", "Renfrewshire", "GB", "GB"),
    # nessun veto: state che ripete il toponimo (lettore vecchio) o sigla
    # coerente con la regione della citta' nel paese DB
    ("Portland", "Portland Parish", "US", "US"),
    ("Freiburg", "Fribourg", "DE", "DE"),
    ("Bernburg (Saale)", "SA", "DE", "DE"),
    # nessun veto: due o piu' prove nel testo
    ("Nürnberg, DE, 90403", "Delaware", "DE", "DE"),
    ("York, NE", "Georgia", "US", "US"),
])
def test_veto_dello_state(loc, state, db, atteso):
    g = geografia_export(loc, db, state, None)
    assert g["country"] == atteso
    if atteso is None:
        assert g["state"] is None and g["city"] is None
    assert _regione_nel_paese(g)


def test_toponimo_ambiguo_senza_state_resta_db():
    g = geografia_export("Halifax", "CA", None, None)
    assert g["country"] == "CA"


# ── Revisione 18/12 sera: percorso crawler identico al ramo dei paesi ──────

@pytest.mark.parametrize("loc,cc,atteso", [
    ("BR, ES", None, (None, None)),
    ("PE, BR", None, (None, None)),
    ("Mexico, United States", None, (None, None)),
    ("Lebanon, United States", None, (None, None)),
    ("AR, Malvern", "CA", ("CA", "Ontario")),
    ("IN, Lebanon", None, ("LB", None)),
])
def test_percorso_crawler_come_ramo_paesi(loc, cc, atteso):
    from nivult.ats.normalizzazione import geografia_pubblica
    g = geografia_pubblica(loc, cc, None, None, raw=None)
    assert (g["country"], g["state"]) == atteso


@pytest.mark.parametrize("loc,atteso", [
    ("BR, ES", None),                  # sigla tolta solo con citta' accanto
    ("PE, BR", None),
    ("Mexico, United States", None),   # il nome-citta' cancellato non fa da prova
    ("Lebanon, United States", None),
    ("IN, Lebanon", "LB"),             # regione-citta' saltato se il token e' un paese
])
def test_export_negativi_lettore(loc, atteso):
    g = geografia_export(loc, None, None, None)
    assert g["country"] == atteso


@pytest.mark.parametrize("loc,state,city", [
    (None, None, None), ("", None, None), ("!!!", None, None), ("서울", None, None),
    ("دبي", None, None), ("," * 5000, None, None), ("a, " * 2000, None, None),
    ("Paris", "Île-de-France, France", None), ("   ", None, "Lyon"),
])
def test_input_strani(loc, state, city):
    for db in (None, "FR", "US"):
        g = geografia_export(loc, db, state, city)
        assert _regione_nel_paese(g)


def test_location_di_spazi_usa_la_city():
    g = geografia_export("   ", "FR", None, "Lyon")
    assert g["country"] == "FR" and g["city"] == "Lyon"


def test_errore_snapshot_ripiega_senza_snapshot(monkeypatch):
    import sqlite3

    import nivult.ats.normalizzazione as n

    def rotto(*_a, **_k):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(n, "_geografia_export_decisa", rotto)
    g = n.geografia_export("Ortsname-unico-xyz", "DE", "Bayern", "Ortsname-unico-xyz")
    assert g["geo_status"] == "legacy" and g["country"] == "DE"
