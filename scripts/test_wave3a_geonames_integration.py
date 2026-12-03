import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from nivult.ats.geonames import ENV_SNAPSHOT, GeoNamesResolver, costruisci_snapshot
from test_wave3a_geonames import _city, scrivi_fixture


def test_input_zip_realpath_uri_immutable_e_readonly(tmp_path, monkeypatch):
    raw = scrivi_fixture(tmp_path / "raw-zip", zipped=True)
    path = costruisci_snapshot(raw, tmp_path / "current.sqlite3")
    resolver = GeoNamesResolver(path)
    originale = sqlite3.connect
    chiamate = []

    def tracciata(*args, **kwargs):
        chiamate.append((args, kwargs))
        return originale(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", tracciata)
    assert resolver.resolve("Napoli IT").country == "IT"
    args, kwargs = chiamate[0]
    assert args[0] == f"file:{os.path.realpath(path)}?mode=ro&immutable=1"
    assert kwargs["uri"] is True
    assert str(Path(os.path.realpath(path))) != str(path)
    with pytest.raises(sqlite3.OperationalError):
        resolver._connection().execute("CREATE TABLE non_permessa (id INTEGER)")


def test_symlink_swap_mantiene_reader_precedente_e_fallback_su_errore(tmp_path):
    raw = scrivi_fixture(tmp_path / "raw")
    current = tmp_path / "published" / "geonames.sqlite3"
    costruisci_snapshot(raw, current)
    vecchio_percorso = os.path.realpath(current)
    vecchio = GeoNamesResolver(current)
    assert vecchio.resolve("Napoli IT").country == "IT"
    with (raw / "cities1000.txt").open("a", encoding="utf-8") as f:
        f.write(_city(1100, "New Snapshot City", "GB", "", 1234) + "\n")
    costruisci_snapshot(raw, current)
    nuovo_percorso = os.path.realpath(current)
    assert nuovo_percorso != vecchio_percorso
    assert Path(vecchio_percorso).exists()
    assert vecchio.resolve("New Snapshot City").status == "unresolved"
    nuovo = GeoNamesResolver(current)
    assert nuovo.resolve("New Snapshot City").country == "GB"
    (raw / "alternateNamesV2.txt").unlink()
    with pytest.raises(FileNotFoundError):
        costruisci_snapshot(raw, current)
    assert os.path.realpath(current) == nuovo_percorso
    assert nuovo.resolve("New Snapshot City").country == "GB"


def test_import_modulo_con_snapshot_assente_non_sollevante(tmp_path):
    codice = """
from nivult.ats.geonames import risolvi
from nivult.ats.geografia import paese_da_localita
r = risolvi('Napoli IT')
assert r.status == 'unresolved'
assert paese_da_localita('Napoli IT') is None
"""
    env = os.environ.copy()
    env[ENV_SNAPSHOT] = str(tmp_path / "inesistente.sqlite3")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(root / "src")
    subprocess.run([sys.executable, "-c", codice], cwd=root, env=env, check=True)


_RSS_SNIPPET = """
def _rss_bytes():
    if sys.platform.startswith('linux'):
        with open('/proc/self/status') as status:
            for line in status:
                if line.startswith('VmHWM:'):
                    return int(line.split()[1]) * 1024
    import resource
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss if sys.platform == 'darwin' else rss * 1024
"""


def test_rss_importer_e_resolver_in_processi_isolati(tmp_path):
    raw = scrivi_fixture(tmp_path / "raw")
    snapshot = tmp_path / "geo.sqlite3"
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    importer = _RSS_SNIPPET + """
import sys, tracemalloc
from nivult.ats.geonames import costruisci_snapshot
tracemalloc.start()
path = costruisci_snapshot(sys.argv[1], sys.argv[2])
current, peak = tracemalloc.get_traced_memory()
rss = _rss_bytes()
assert peak < 8_000_000 and rss < 64_000_000
print('GEONAMES_IMPORTER_ISOLATED', {'sqlite_bytes': path.stat().st_size,
      'tracemalloc_peak_bytes': peak, 'rss_bytes': rss})
"""
    resolver = _RSS_SNIPPET + """
import sys, tracemalloc
from nivult.ats.geonames import GeoNamesResolver
tracemalloc.start()
r = GeoNamesResolver(sys.argv[1])
for text in ('Napoli IT', 'Naples FL', 'California US', 'Greater London'):
    assert r.resolve(text).status == 'resolved'
current, peak = tracemalloc.get_traced_memory()
rss = _rss_bytes()
assert peak < 4_000_000 and rss < 64_000_000
print('GEONAMES_RESOLVER_ISOLATED', {'tracemalloc_peak_bytes': peak,
      'rss_bytes': rss})
"""
    first = subprocess.run([sys.executable, "-c", importer, str(raw), str(snapshot)],
                           cwd=root, env=env, check=True, capture_output=True, text=True)
    second = subprocess.run([sys.executable, "-c", resolver, str(snapshot)],
                            cwd=root, env=env, check=True, capture_output=True, text=True)
    print(first.stdout.strip())
    print(second.stdout.strip())
