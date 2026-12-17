"""Il resolver GeoNames e' usabile da qualunque thread e dopo un fork."""
import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from nivult.ats import geonames
from nivult.ats.normalizzazione import geografia_pubblica

REALE = "/opt/nivult/wave3-snapshots/geonames.sqlite3"
CASI = [("p", "Germany"), ("r", "Milan, Italy"), ("g", "Berlin, Germany")]


@pytest.fixture
def snap():
    if not os.path.exists(REALE):
        pytest.skip("snapshot GeoNames non disponibile")
    geonames.configura_snapshot(REALE)
    yield REALE
    geonames.configura_snapshot(None)


def _uno(caso):
    tipo, v = caso
    if tipo == "p":
        r = geonames.risolvi_paese(v)
        return (r.status, r.country)
    if tipo == "r":
        r = geonames.risolvi(v)
        return (r.status, r.country, r.city)
    g = geografia_pubblica(location=v)
    return (g["geo_status"], g["country"], g["city"])


def test_principale_poi_pool(snap):
    base = [_uno(c) for c in CASI]
    assert all(b[0] == "resolved" for b in base)
    with ThreadPoolExecutor(8) as ex:
        ris = list(ex.map(_uno, CASI * 40))
    assert ris == base * 40


def test_worker_poi_principale(snap):
    with ThreadPoolExecutor(1) as ex:
        w = ex.submit(_uno, CASI[1]).result()
    assert w[0] == "resolved"
    assert _uno(CASI[1]) == w


def test_version_da_altro_thread(snap):
    r = geonames.resolver_globale()
    v = r.version
    with ThreadPoolExecutor(4) as ex:
        assert set(ex.map(lambda _: r.version, range(16))) == {v}


def test_80_thread_20000_chiamate(snap):
    lavoro = CASI * 6667
    atteso = {c: _uno(c) for c in CASI}
    with ThreadPoolExecutor(80) as ex:
        ris = list(ex.map(_uno, lavoro))
    assert all(r == atteso[c] for r, c in zip(ris, lavoro, strict=True))


def test_figlio_dopo_fork(snap):
    if not hasattr(os, "fork"):
        pytest.skip("niente fork")
    base = _uno(CASI[1])
    pid = os.fork()
    if pid == 0:
        try:
            ok = _uno(CASI[1]) == base
            r = geonames.resolver_globale()
            ok = ok and getattr(r._locale, "pid", None) == os.getpid()
        except Exception:  # noqa: BLE001
            ok = False
        os._exit(0 if ok else 1)
    _, st = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(st) == 0


def test_programming_error_non_diventa_unresolved(snap):
    r = geonames.resolver_globale()
    r._connection()

    class Rotta:
        def execute(self, *a, **k):
            raise sqlite3.ProgrammingError("x")
    r._locale.conn = Rotta()
    with pytest.raises(sqlite3.ProgrammingError):
        r.country("Germany")
    with pytest.raises(sqlite3.ProgrammingError):
        r.resolve("Milan, Italy")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
