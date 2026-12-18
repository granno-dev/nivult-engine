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
