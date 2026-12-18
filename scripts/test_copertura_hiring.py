"""Copertura aziende sulle sole aziende con offerte aperte (18/12/2026)."""
import copy
import json

import duckdb

from nivult.api_clienti import dati
from nivult.ats import esporta
from nivult.ats.shadow_export import _coverage, coverage_hiring

ROWS = [
    {"open_jobs_count": 3, "country": "IT", "domain": "a.it"},
    {"open_jobs_count": 1, "country": "DE"},
    {"open_jobs_count": 0, "country": "FR", "domain": "c.fr"},
    {"open_jobs_count": 0},
]


def test_coverage_hiring_denominatore_e_righe_intatte():
    prima = copy.deepcopy(ROWS)
    h = coverage_hiring(ROWS)
    assert ROWS == prima                      # nessuna riga esportata toccata
    assert (h["companies_total"], h["companies_hiring"]) == (4, 2)
    assert h["coverage_shadow_hiring"]["country"] == 100.0
    assert h["coverage_shadow_hiring"]["domain"] == 50.0
    assert h["coverage_shadow_hiring"].keys() == _coverage(ROWS).keys()
    assert _coverage(ROWS)["country"] == 75.0  # coverage_shadow invariata


def test_coverage_hiring_senza_offerte():
    h = coverage_hiring([{"open_jobs_count": 0}])
    assert h["companies_hiring"] == 0
    assert coverage_hiring([])["companies_total"] == 0


def test_chiavi_hiring_manifest_additive():
    m = {"coverage_shadow": {"country": 35.3}, "companies_rows": 7}
    esporta._chiavi_hiring(m, coverage_hiring(ROWS))
    assert m["coverage_shadow"] == {"country": 35.3} and m["companies_rows"] == 7
    assert m["companies_total"] == 4 and m["companies_hiring"] == 2
    assert "coverage_shadow_hiring" in m
    m2 = {"a": 1}
    esporta._chiavi_hiring(m2, None)          # manifest vecchio/senza shadow
    assert m2 == {"a": 1}


def _db(tmp_path, hiring):
    db = tmp_path / "t.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE TABLE copertura(chiave VARCHAR, valore DOUBLE)")
        con.execute("INSERT INTO copertura VALUES ('country', 90.0), ('az:country', 96.4)")
        con.execute("CREATE TABLE copertura_shadow(chiave VARCHAR, valore DOUBLE)")
        con.execute("INSERT INTO copertura_shadow VALUES ('country', 90.0), ('az:country', 35.3)")
        con.execute("CREATE TABLE meta(chiave VARCHAR, valore VARCHAR)")
        if hiring:
            con.executemany("INSERT INTO meta VALUES (?, ?)", [
                ("coverage_shadow_hiring", json.dumps({"country": 99.0})),
                ("companies_total", "221766"), ("companies_hiring", "71200")])
    return str(db)


def _chiudi():
    if dati._con is not None:
        dati._con.close()
    dati._con = None
    dati._con_mtime = None


def test_api_shadow_usa_hiring_e_ripiega(tmp_path, monkeypatch):
    for modo, hiring, attesa in (("shadow", True, 35.3), ("shadow", False, 35.3),
                                 ("legacy", True, 96.4)):
        d = tmp_path / f"{modo}-{hiring}"
        d.mkdir()
        dati.apri(_db(d, hiring))
        monkeypatch.setenv("NIVULT_COMPANY_SOURCE", modo)
        monkeypatch.delenv("NIVULT_COMPANY_SOURCE_FILE", raising=False)
        try:
            r = dati._copertura_calcola(modo)
            assert r["companies"]["country"] == attesa
            assert r["country"] == 90.0
            if modo == "shadow" and hiring:
                assert r["companies_with_open_jobs"] == {"country": 99.0}
                assert r["companies_total"] == 221766
                assert r["companies_hiring"] == 71200
                assert r["companies_coverage_base"] == "companies_with_open_jobs"
            else:
                assert "companies_total" not in r
                assert "companies_with_open_jobs" not in r
                assert "companies_coverage_base" not in r
        finally:
            _chiudi()


def test_api_compare_non_cambia_risposta(tmp_path, monkeypatch):
    dati.apri(_db(tmp_path, True))
    try:
        r = dati._copertura_calcola("compare")
        assert r["companies"]["country"] == 96.4 and "companies_total" not in r
    finally:
        _chiudi()


def test_api_rifiuta_hiring_incoerente(tmp_path, monkeypatch):
    casi = {
        "hiring_maggiore_del_totale": ({"country": 99.0}, "100", "200"),
        "hiring_zero": ({"country": 99.0}, "100", "0"),
        "meta_None": ({"country": 99.0}, "None", "None"),
        "json_rotto": ("{rotto", "100", "50"),
    }
    monkeypatch.setenv("NIVULT_COMPANY_SOURCE", "shadow")
    monkeypatch.delenv("NIVULT_COMPANY_SOURCE_FILE", raising=False)
    for nome, (cop, tot, hir) in casi.items():
        d = tmp_path / nome
        d.mkdir()
        db = _db(d, False)
        with duckdb.connect(db) as con:
            con.executemany("INSERT INTO meta VALUES (?, ?)", [
                ("coverage_shadow_hiring", cop if isinstance(cop, str) else json.dumps(cop)),
                ("companies_total", tot), ("companies_hiring", hir)])
        dati.apri(db)
        try:
            r = dati._copertura_calcola("shadow")
            assert "companies_with_open_jobs" not in r, nome
            assert "companies_coverage_base" not in r, nome
            assert r["companies"]["country"] == 35.3, nome
        finally:
            _chiudi()


def test_stato_export_non_espone_chiavi_hiring(tmp_path):
    dati.apri(_db(tmp_path, True))
    try:
        out = dati.stato_export()
        for k in ("coverage_shadow_hiring", "companies_total", "companies_hiring"):
            assert k not in out
    finally:
        _chiudi()


def test_chiavi_hiring_vecchie_rimosse_senza_summary():
    m = {"companies_total": 1, "companies_hiring": 1, "coverage_shadow_hiring": {"a": 1},
         "companies_rows": 7}
    esporta._chiavi_hiring(m, None)
    assert m == {"companies_rows": 7}
