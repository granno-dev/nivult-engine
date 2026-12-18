"""Ogni query sulla connessione sqlite del resolver parte col lucchetto posseduto."""
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from nivult.ats import geonames

REALE = "/opt/nivult/wave3-snapshots/geonames.sqlite3"
LOCALITA = [
    "Milan, Italy", "Berlin, Germany", "Vancouver, CA", "Austin, TX 78701", "Gotha, DE, 99867",
    "Springfield, IL", "701 South Sixth Street, TN", "Nederland, CO", "Paris, FR / London, UK",
    "District of Columbia", "Maryland Heights, MO", "Hilton Head Island, SC", "Remote",
]


class CursoreSpia:
    """Cursore che verifica il lucchetto anche su fetch e iterazione."""

    def __init__(self, cur, lock, violazioni):
        self._cur, self._l, self._v = cur, lock, violazioni

    def _chk(self, cosa):
        if not self._l._is_owned():
            self._v.append(cosa)

    def fetchone(self):
        self._chk("fetchone")
        return self._cur.fetchone()

    def fetchall(self):
        self._chk("fetchall")
        return self._cur.fetchall()

    def fetchmany(self, *a):
        self._chk("fetchmany")
        return self._cur.fetchmany(*a)

    def __iter__(self):
        self._chk("iter")
        return iter(self._cur)

    def __getattr__(self, nome):
        return getattr(self._cur, nome)


class Spia:
    """Proxy della connessione: execute e fetch verificano il lucchetto."""

    def __init__(self, conn, lock, violazioni):
        object.__setattr__(self, "_c", conn)
        object.__setattr__(self, "_l", lock)
        object.__setattr__(self, "_v", violazioni)

    def execute(self, *a, **k):
        if not self._l._is_owned():
            self._v.append(a[0][:60] if a else "?")
        return CursoreSpia(self._c.execute(*a, **k), self._l, self._v)

    def __getattr__(self, nome):
        if nome in ("executemany", "executescript", "cursor"):
            self._v.append(nome)
        return getattr(self._c, nome)

    def __setattr__(self, nome, valore):
        setattr(self._c, nome, valore)


@pytest.fixture
def resolver(monkeypatch):
    if not os.path.exists(REALE):
        pytest.skip("snapshot GeoNames non disponibile")
    monkeypatch.setattr(geonames, "CACHE_MAX", 0)  # ogni chiamata entra in sqlite
    r = geonames.GeoNamesResolver(REALE)
    violazioni: list = []
    with r._lock:
        r._conn = Spia(r._connection(), r._lock, violazioni)
    r.violazioni = violazioni
    yield r
    r.close()


def test_nessuna_query_senza_lucchetto(resolver):
    for loc in LOCALITA:
        resolver.resolve(loc)
        resolver.resolve(loc, country="US")
        resolver.resolve(None, country="Germany", city="Berlin")
    for nome in ("Germany", "Nederland", "Deutschland", "Italia", "xx"):
        resolver.country(nome)
    assert resolver.version
    with ThreadPoolExecutor(16) as ex:
        list(ex.map(resolver.resolve, LOCALITA * 20))
    assert resolver.violazioni == []


def test_la_spia_vede_una_query_senza_lucchetto(resolver):
    resolver._conn.execute("SELECT 1")  # senza lock: la spia deve segnalarlo
    assert resolver.violazioni, "la spia non funziona"
    resolver.violazioni.clear()
    cur = resolver._conn.execute("SELECT 1")
    resolver.violazioni.clear()
    cur.fetchone()  # fetch senza lock
    assert resolver.violazioni == ["fetchone"]


def test_nessun_hook_sulla_connessione():
    with open(geonames.__file__) as f:
        sorgente = f.read()
    for vietato in ("create_function", "create_aggregate", "create_collation",
                    "set_trace_callback", "set_authorizer", "set_progress_handler"):
        assert vietato not in sorgente
    assert sqlite3  # il modulo e' quello standard
