import resource
import sqlite3
import stat
import sys
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from nivult.ats.dettagli import _coordinate, dettagli
from nivult.ats.geografia import iso_da_nome_paese, paese_da_localita
from nivult.ats.geonames import (
    GeoNamesResolver,
    configura_snapshot,
    costruisci_snapshot,
    risolvi,
)
from nivult.ats.jobposting import _luogo


def _country(iso2, iso3, name, geonameid):
    c = [""] * 19
    c[0], c[2], c[4], c[7], c[16] = iso2, iso3, name, "1000", str(geonameid)
    return "\t".join(c)


def _city(geonameid, name, country, admin1, population, lat=45.0, lon=9.0):
    c = [""] * 19
    c[0], c[1], c[2] = str(geonameid), name, name
    c[4], c[5], c[6], c[7], c[8], c[10], c[14] = (
        str(lat), str(lon), "P", "PPL", country, admin1, str(population))
    return "\t".join(c)


def _alias(alternate_id, geonameid, language, name, preferred=0, historic=0):
    return "\t".join((str(alternate_id), str(geonameid), language, name,
                      str(preferred), "0", "0", str(historic), "", ""))


def scrivi_fixture(directory: Path, zipped=False) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    countries = [
        "# ISO\tISO3\tISO-Numeric\tfips\tCountry",
        _country("US", "USA", "United States", 3001),
        _country("IT", "ITA", "Italy", 3002),
        _country("GB", "GBR", "United Kingdom", 3003),
        _country("DE", "DEU", "Germany", 3004),
        _country("NL", "NLD", "Netherlands", 3005),
        _country("GR", "GRC", "Greece", 3006),
        _country("XK", "XKS", "Kosovo", 3007),
        _country("ZZ", "ZZZ", "Invalid Zero", 0),
        _country("", "", "Invalid Empty", 3008),
    ]
    admin = [
        "US.FL\tFlorida\tFlorida\t2001",
        "US.CA\tCalifornia\tCalifornia\t2002",
        "IT.04\tLombardy\tLombardia\t2003",
        "IT.72\tCampania\tCampania\t2005",
        "DE.BY\tBavaria\tBayern\t2004",
        "XK.01\tKosovo Region\tKosovo Region\t2006",
    ]
    cities = [
        _city(1001, "Naples", "US", "FL", 22000, 26.14, -81.79),
        _city(1002, "Naples", "IT", "72", 959470, 40.85, 14.26),
        _city(1003, "California", "US", "CA", 5000),
        _city(1004, "Rome", "IT", "72", 2300000, 41.9, 12.5),
        _city(1005, "London", "GB", "", 8800000, 51.5, -0.12),
        _city(1006, "Munich", "DE", "BY", 1500000, 48.13, 11.57),
        _city(1007, "Remote", "US", "FL", 900000),
        _city(1008, "Pristina", "XK", "01", 200000),
        _city(1009, "Twin", "US", "CA", 1000),
        _city(1010, "Twin", "US", "FL", 2000),
        _city(1011, "Twin", "IT", "72", 999999),
        _city(1012, "Amsterdam", "NL", "", 900000),
    ]
    aliases = [
        _alias(1, 1001, "it", "Napoli"), _alias(2, 1002, "it", "Napoli"),
        _alias(3, 2001, "en", "Florida"), _alias(4, 2002, "en", "California"),
        _alias(5, 2003, "it", "Lombardia"), _alias(6, 2004, "de", "Bayern"),
        _alias(7, 3004, "de", "Deutschland"), _alias(8, 3005, "it", "Paesi Bassi"),
        _alias(9, 3003, "it", "Regno Unito"), _alias(10, 3001, "it", "Stati Uniti"),
        _alias(11, 3006, "it", "Ellada"), _alias(12, 1001, "en", "Old Naples", historic=1),
        _alias(13, 1001, "iata", "Naples IATA"), _alias(14, 1001, "icao", "Naples ICAO"),
        _alias(15, 1001, "post", "Naples Post"), _alias(16, 1001, "abbr", "Naples Abbr"),
        _alias(17, 1001, "link", "Naples Link"),
        _alias(18, 1002, "sv", "Napoli Preferred", preferred=1),
        _alias(19, 999999, "en", "Ghost Alias"), _alias(20, 1008, "en", "Kosovo City"),
        _alias(21, 1005, "fr", "Londres"), _alias(22, 1005, "es", "Londres"),
        _alias(23, 1005, "pt", "Londres"), _alias(24, 1005, "nl", "Londen"),
        _alias(25, 1005, "pl", "Londyn"),
    ]
    files = {
        "countryInfo": "\n".join(countries) + "\n",
        "admin1CodesASCII": "\n".join(admin) + "\n",
        "cities1000": "\n".join(cities) + "\n",
        "cities5000": "\n".join(cities + [
            _city(1013, "Five Thousand", "GB", "", 6000)]) + "\n",
        "alternateNamesV2": "\n".join(aliases) + "\n",
    }
    for name, body in files.items():
        if zipped:
            with zipfile.ZipFile(directory / f"{name}.zip", "w") as zf:
                zf.writestr(f"dump/{name}.txt", body)
        else:
            (directory / f"{name}.txt").write_text(body, encoding="utf-8")
    return directory


@pytest.fixture
def snapshot(tmp_path):
    raw = scrivi_fixture(tmp_path / "raw")
    path = costruisci_snapshot(raw, tmp_path / "current" / "geonames.sqlite3")
    configura_snapshot(path)
    yield path
    configura_snapshot(None)


def test_import_alias_union_lingue_esclusioni_e_sqlite(snapshot):
    mode = stat.S_IMODE(snapshot.stat().st_mode)
    assert mode == 0o444
    assert snapshot.is_symlink()
    conn = sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert conn.execute("SELECT count(*) FROM sqlite_stat1").fetchone()[0] > 0
    assert conn.execute("SELECT count(*) FROM luoghi WHERE geonameid=3008").fetchone()[0] == 0
    resolver = GeoNamesResolver(snapshot)
    assert resolver.resolve("Napoli Preferred").country == "IT"
    for localized in ("Londres", "Londen", "Londyn"):
        assert resolver.resolve(localized).country == "GB"
    for excluded in ("Old Naples", "Naples IATA", "Naples ICAO", "Naples Post",
                     "Naples Abbr", "Naples Link", "Ghost Alias"):
        assert resolver.resolve(excluded).status == "unresolved"


def test_kosovo_policy_default_e_optin(tmp_path):
    raw = scrivi_fixture(tmp_path / "raw")
    excluded = costruisci_snapshot(raw, tmp_path / "excluded.sqlite3")
    included = costruisci_snapshot(raw, tmp_path / "included.sqlite3", kosovo="includi")
    assert GeoNamesResolver(excluded).resolve("Kosovo").status == "unresolved"
    assert GeoNamesResolver(excluded).resolve("Kosovo City").status == "unresolved"
    assert GeoNamesResolver(included).resolve("Kosovo").country == "XK"
    assert GeoNamesResolver(included).resolve("Kosovo City").country == "XK"


def test_cities5000_opzionale(tmp_path):
    raw = scrivi_fixture(tmp_path / "raw")
    default = costruisci_snapshot(raw, tmp_path / "default.sqlite3")
    large = costruisci_snapshot(raw, tmp_path / "large.sqlite3", cities="cities5000")
    assert GeoNamesResolver(default).resolve("Five Thousand").status == "unresolved"
    assert GeoNamesResolver(large).resolve("Five Thousand").country == "GB"


def test_naples_omonimi_stati_e_popolazione_solo_intra_paese(snapshot):
    resolver = GeoNamesResolver(snapshot)
    for text in ("Naples FL", "naples,fl", "Napoli Florida"):
        result = resolver.resolve(text)
        assert (result.country, result.state, result.city, result.geonameid) == (
            "US", "Florida", "Naples", 1001)
    result = resolver.resolve("Napoli IT")
    assert (result.country, result.state, result.city, result.geonameid) == (
        "IT", "Campania", "Naples", 1002)
    assert resolver.resolve("Naples").status == "unresolved"
    assert resolver.resolve("Naples").country is None
    assert resolver.resolve("Twin").status == "unresolved"
    assert resolver.resolve("Twin US").state == "Florida"
    assert resolver.resolve("Twin US").geonameid == 1010


def test_solo_regione_non_diventa_citta_e_prefissi(snapshot):
    resolver = GeoNamesResolver(snapshot)
    for text, country, state in (("California US", "US", "California"),
                                 ("Lombardia Italia", "IT", "Lombardy"),
                                 ("Bavaria Germany", "DE", "Bavaria")):
        result = resolver.resolve(text)
        assert (result.country, result.state, result.city) == (country, state, None)
    result = resolver.resolve("Greater London")
    assert (result.country, result.city) == ("GB", "London")
    result = resolver.resolve("Metropolitan London, UK")
    assert (result.country, result.city) == ("GB", "London")


@pytest.mark.parametrize("text,scope,country", [
    ("Remote", "unknown", None), ("Hybrid", "unknown", None),
    ("Worldwide", "worldwide", None), ("Multiple locations", "worldwide", None),
    ("Remote US", "country", "US"), ("Hybrid California US", "state", "US"),
])
def test_remote_prefilter(snapshot, text, scope, country):
    result = risolvi(text)
    assert result.remote_scope == scope
    assert result.country == country
    assert result.city is None


def test_geografia_usa_solo_resolver_configurato(snapshot):
    assert paese_da_localita("Napoli IT") == "IT"
    assert paese_da_localita("Naples FL") == "US"
    assert paese_da_localita("Naples") is None
    assert iso_da_nome_paese("Deutschland") == "DE"
    assert iso_da_nome_paese("Paesi Bassi") == "NL"
    assert iso_da_nome_paese("UK") == "GB"
    assert iso_da_nome_paese("EL") == "GR"


@pytest.mark.parametrize("value,expected", [
    ("USA", "US"), ("GBR", "GB"), ("NLD", "NL"), ("DEU", "DE"), ("ITA", "IT"),
    ("UK", "GB"), ("EL", "GR"), ("Deutschland", "DE"), ("Paesi Bassi", "NL"),
])
def test_luogo_dict_iso3_e_multilingua(snapshot, value, expected):
    jp = {"jobLocation": {"address": {
        "addressLocality": "Naples", "addressRegion": "FL",
        "addressCountry": {"name": value},
    }}}
    assert _luogo(jp) == ("Naples, FL", expected)


def test_dettagli_condividono_resolver(snapshot):
    result = dettagli(("id", "Role", {}, "Napoli", "IT", None, None, ""))
    assert result["state"] == "Campania"
    assert (result["latitude"], result["longitude"], result["geo_da"]) == (
        40.85, 14.26, "geonames")
    assert _coordinate("Naples, FL", "US")[:2] == (26.14, -81.79)
    raw = {"jobLocation": {"address": {"addressRegion": "FL"}}}
    repeated = dettagli(("id2", "Role", raw, "Naples, FL", "US", None, None, ""))
    assert (repeated["state"], repeated["latitude"], repeated["longitude"]) == (
        "Florida", 26.14, -81.79)


def test_fail_closed_snapshot_mancante_e_corrotto(tmp_path):
    configura_snapshot(tmp_path / "missing.sqlite3")
    try:
        assert risolvi("Napoli IT").status == "unresolved"
        assert paese_da_localita("Napoli IT") is None
        assert iso_da_nome_paese("Italy") is None
        bad = tmp_path / "bad.sqlite3"
        bad.write_bytes(b"not a sqlite database")
        configura_snapshot(bad)
        assert risolvi("Napoli IT").status == "unresolved"
        assert paese_da_localita("Napoli IT") is None
    finally:
        configura_snapshot(None)
    assert iso_da_nome_paese("USA") == "US"
    legacy = {"jobLocation": {"address": {
        "addressLocality": "Naples", "addressRegion": "FL",
        "addressCountry": {"name": "USA"},
    }}}
    assert _luogo(legacy) == ("Naples", "US")


def test_misura_memoria_e_dimensione_sulla_fixture(tmp_path):
    raw = scrivi_fixture(tmp_path / "raw")
    tracemalloc.start()
    before = tracemalloc.get_traced_memory()[0]
    path = costruisci_snapshot(raw, tmp_path / "geo.sqlite3")
    import_current, import_peak = tracemalloc.get_traced_memory()
    import_current -= before
    import_peak -= before
    tracemalloc.stop()
    tracemalloc.start()
    resolver = GeoNamesResolver(path)
    for text in ("Napoli IT", "Naples FL", "California US", "Greater London"):
        resolver.resolve(text)
    resolve_current, resolve_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_bytes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != "darwin":
        rss_bytes *= 1024
    metrics = {
        "sqlite_bytes": path.stat().st_size,
        "importer_tracemalloc_current_bytes": import_current,
        "importer_tracemalloc_peak_bytes": import_peak,
        "resolver_tracemalloc_current_bytes": resolve_current,
        "resolver_tracemalloc_peak_bytes": resolve_peak,
        "process_ru_maxrss_bytes": rss_bytes,
    }
    print("GEONAMES_METRICS", metrics)
    assert path.stat().st_size < 2_000_000
    assert import_peak < 8_000_000
    assert resolve_peak < 4_000_000
