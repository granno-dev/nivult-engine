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
def snap(monkeypatch):
    if not os.path.exists(REALE):
        pytest.skip("snapshot GeoNames non disponibile")
    # niente cache dei risultati: ogni chiamata entra davvero in sqlite
    monkeypatch.setattr(geonames, "CACHE_MAX", 0)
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
            # la cache dei risultati sopravvive al fork: serve una query nuova
            # per provare che il figlio ha la sua connessione
            r._cache.clear()
            ok = ok and _uno(CASI[1]) == base
            ok = ok and r._pid == os.getpid()
        except Exception:  # noqa: BLE001
            ok = False
        os._exit(0 if ok else 1)
    _, st = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(st) == 0


def test_programming_error_diventa_unresolved_e_log_limitato(snap, caplog):
    r = geonames.resolver_globale()
    r._connection()

    class Rotta:
        def execute(self, *a, **k):
            raise sqlite3.ProgrammingError("x")
    r._conn = Rotta()
    Rotta.close = lambda self: None
    r._ultimo_log = -1e9
    with caplog.at_level("ERROR", logger=geonames.log.name):
        assert r.country("Germany").status == "unresolved"
        assert r.resolve("Milan, Italy").status == "unresolved"
        for _ in range(50):
            r.country("Germany")
    assert len([x for x in caplog.records if "ProgrammingError" in x.getMessage()]) == 1


def test_nessuna_programming_error_dai_thread(snap):
    r = geonames.resolver_globale()
    errori = []
    orig = r._errore_programmazione
    r._errore_programmazione = lambda: (errori.append(1), orig())
    lavoro = CASI * 2000
    with ThreadPoolExecutor(32) as ex:
        ris = list(ex.map(_uno, lavoro))
    assert not errori
    assert all(x[0] == "resolved" for x in ris)


def test_errore_apertura_si_riprova_dopo_60s(snap, monkeypatch):
    r = geonames.GeoNamesResolver(snap)
    t = [1000.0]
    monkeypatch.setattr(geonames, "_ora", lambda: t[0])
    vero = sqlite3.connect
    chiamate = []

    def connect(*a, **k):
        chiamate.append(1)
        if len(chiamate) == 1:
            raise sqlite3.OperationalError("unable to open (EMFILE simulato)")
        return vero(*a, **k)
    monkeypatch.setattr(geonames.sqlite3, "connect", connect)
    assert r.country("Germany").status == "unresolved"
    t[0] += 30
    assert r.country("Germany").status == "unresolved"
    assert len(chiamate) == 1  # niente nuovo tentativo prima di 60 s
    t[0] += 31
    assert r.country("Germany").status == "resolved"
    assert len(chiamate) == 2
    r.close()


def _fd():
    return len(os.listdir("/proc/self/fd"))


def _rss_mb():
    with open("/proc/self/statm") as f:
        return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1e6


def test_200_pool_creati_e_distrutti_non_perdono_risorse(snap):
    _uno(CASI[1])  # apre la connessione unica prima della misura
    for _ in range(3):
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(_uno, CASI * 4))
    fd0, rss0 = _fd(), _rss_mb()
    for _ in range(200):
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(_uno, CASI * 4))
    assert abs(_fd() - fd0) <= 2
    assert _rss_mb() - rss0 <= 20


def test_fork_con_thread_attivi_non_blocca(snap):
    import signal
    import threading
    import time
    r = geonames.resolver_globale()
    r.resolve("Milan, Italy")
    stop = threading.Event()

    def ciclo():
        while not stop.is_set():
            r.resolve("Berlin, Germany")

    ths = [threading.Thread(target=ciclo, daemon=True) for _ in range(8)]
    for t in ths:
        t.start()
    bloccati = 0
    try:
        for _ in range(50):
            pid = os.fork()
            if pid == 0:
                ok = False
                try:
                    ok = r.resolve("Milan, Italy").status == "resolved"
                finally:
                    os._exit(0 if ok else 3)
            fine = time.monotonic() + 5
            esito = None
            while time.monotonic() < fine:
                p, st = os.waitpid(pid, os.WNOHANG)
                if p:
                    esito = st
                    break
                time.sleep(0.005)
            if esito is None:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                bloccati += 1
            else:
                assert os.WIFEXITED(esito) and os.WEXITSTATUS(esito) == 0
    finally:
        stop.set()
        for t in ths:
            t.join()
    assert bloccati == 0


def test_fork_con_thread_su_percorso_globale(snap):
    """Gli 8 thread passano da resolver_globale() (tiene _lock_globale e
    _lock_log): il figlio deve poter risolvere comunque."""
    import signal
    import threading
    import time
    geonames.risolvi("Milan, Italy")
    stop = threading.Event()

    def ciclo():
        while not stop.is_set():
            geonames.risolvi("Berlin, Germany")
            geonames.risolvi_paese("Germany")

    ths = [threading.Thread(target=ciclo, daemon=True) for _ in range(8)]
    for t in ths:
        t.start()
    bloccati = 0
    try:
        for _ in range(50):
            pid = os.fork()
            if pid == 0:
                ok = False
                try:
                    r = geonames.risolvi("Milan, Italy")
                    ok = r is not None and r.status == "resolved"
                finally:
                    os._exit(0 if ok else 3)
            fine = time.monotonic() + 5
            esito = None
            while time.monotonic() < fine:
                p, st = os.waitpid(pid, os.WNOHANG)
                if p:
                    esito = st
                    break
                time.sleep(0.005)
            if esito is None:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                bloccati += 1
            else:
                assert os.WIFEXITED(esito) and os.WEXITSTATUS(esito) == 0
    finally:
        stop.set()
        for t in ths:
            t.join()
    assert bloccati == 0


def test_resolver_globale_32_thread_un_solo_oggetto(snap):
    import threading
    geonames.configura_snapshot(snap)
    barriera = threading.Barrier(32)

    def prendi(_):
        barriera.wait()
        return id(geonames.resolver_globale())

    with ThreadPoolExecutor(32) as ex:
        ids = set(ex.map(prendi, range(32)))
    assert len(ids) == 1


def test_figlio_vede_lo_snapshot_ripubblicato(tmp_path):
    """Dopo costruisci_snapshot su un percorso gia' aperto, il figlio non usa
    cache ne' connessione del padre: risponde coi dati nuovi."""
    from test_wave3a_geonames import _city, scrivi_fixture
    raw = scrivi_fixture(tmp_path / "raw")
    percorso = tmp_path / "cur" / "geonames.sqlite3"
    geonames.costruisci_snapshot(raw, percorso)
    r = geonames.GeoNamesResolver(percorso)
    assert r.resolve("Zoltania, Italy").city is None  # entra in cache
    assert r.resolve("Rome, Italy").city == "Rome"
    cities = raw / "cities1000.txt"
    cities.write_text(cities.read_text() + _city(1099, "Zoltania", "IT", "72", 5000) + "\n")
    geonames.costruisci_snapshot(raw, percorso)
    pid = os.fork()
    if pid == 0:
        try:
            ok = r.resolve("Zoltania, Italy").city == "Zoltania"
        except Exception:  # noqa: BLE001
            ok = False
        os._exit(0 if ok else 1)
    _, st = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(st) == 0
    r.close()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
