"""Classi A (QID Wikidata) e B (titolo di pagina/segnaposto) dei nomi datore."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import duckdb
import pytest

from nivult.ats import detector, export_fast
from nivult.ats.company_claims import Claim, claims_from_ats
from nivult.ats.company_golden import GoldenBuilder
from nivult.ats.company_names import (
    e_qid,
    nome_da_html,
    nome_unico,
    nome_valido,
    pulisci,
    sql_nome_valido,
)
from nivult.ats.company_resolution import Subject, resolve_subjects
from nivult.ats.source_type import COMPANY_SQL


@pytest.mark.parametrize("qid", [
    "Q129567265", "Q2649115", "Q115915015", "Q248645", "Q129328745",
    "Q1741953", "Q137674099", "Q120030051", " Q9295231 ",
])
def test_classe_a_qid_rifiutati(qid):
    assert e_qid(qid)
    assert not nome_valido(qid)
    assert pulisci(qid) is None


def test_classe_a_q42_e_nomi_simili_restano_validi():
    for nome in ("Q42", "Q8", "Q100", "Q2 Holdings", "Adecco", "Randstad4you"):
        assert not e_qid(nome)
        assert nome_valido(nome), nome


def test_classe_a_sparql_chiede_altre_lingue():
    for query in (detector.QUERY_WIKIDATA, detector.QUERY_WIKIDATA_ESTESA):
        assert 'wikibase:language "en,de,fr,it,es,nl,pt,pl,sv,da,nb,fi"' in query


def test_classe_a_carica_wikidata_mai_qid_ne_cancella_nome_esistente(monkeypatch):
    eseguite = []

    class _Cur:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def execute(self, sql, params=()):
            eseguite.append((sql, params))

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def cursor(self):
            return _Cur()

        def commit(self):
            pass

    def _fake_get(_url, *, params=None, **_kw):
        bindings = []
        if "wd:Q183" in (params or {}).get("query", ""):
            bindings = [
                {"cLabel": {"value": "Q129567265"},
                 "sito": {"value": "https://www.bosch.com/"},
                 "paese": {"value": "http://www.wikidata.org/entity/Q183"}},
                {"cLabel": {"value": "Allianz"},
                 "sito": {"value": "https://www.allianz.com/"},
                 "paese": {"value": "http://www.wikidata.org/entity/Q183"}},
            ]
        return SimpleNamespace(
            status_code=200,
            raise_for_status=lambda: None,
            json=lambda: {"results": {"bindings": bindings}},
        )
    monkeypatch.setattr(detector.httpx, "get", _fake_get)
    monkeypatch.setattr(detector.psycopg, "connect", lambda *a, **k: _Conn())
    detector.carica_wikidata("dsn-finto", limite=2, estesa=True)
    assert len(eseguite) == 2
    for sql, params in eseguite:
        assert "COALESCE(EXCLUDED.company_name" in sql
        assert params[1] != "Q129567265"
    assert eseguite[0][1][1] is None
    assert eseguite[1][1][1] == "Allianz"


@pytest.mark.parametrize("titolo", [
    "iCIMS Careers Portal",
    "Career",
    "Careers",
    "Jobs",
    "Täglich aktuelle Stellenangebote für die Jobsuche",
    "Internationale Einstiegsmöglichkeiten",
    "hallokarriere! recruiting ohne bla bla.",
    "My Job Search",
    "Welcome, Employees",
    "Current",
    "Candidate Experience Site",
    "أي وظيفة",
    "Workday",
    "SuccessFactors",
    "confidential",
    "Confidential Company",
    "Confidential Wisintl",
])
def test_classe_b_segnaposto_rifiutati(titolo):
    assert not nome_valido(titolo), titolo
    assert pulisci(titolo) is None, titolo


@pytest.mark.parametrize("nome,atteso", [
    ("Q42", "Q42"),
    ("Bosch Group", "Bosch Group"),
    ("Turner & Townsend", "Turner & Townsend"),
    ("Adeeba e Services Pvt. Ltd.", "Adeeba e Services Pvt. Ltd."),
    ("H&M Group", "H&M Group"),
    ("BoxLunch & Hot Topic", "BoxLunch & Hot Topic"),
    ("Groupement Mousquetaires", "Groupement Mousquetaires"),
    ("EssilorLuxottica", "EssilorLuxottica"),
    ("MediaMarktSaturn Retail Group", "MediaMarktSaturn Retail Group"),
    ("BAYADA Home Health Care", "BAYADA Home Health Care"),
    ("METRO/MAKRO", "METRO/MAKRO"),
    ("Kuehne + Nagel", "Kuehne + Nagel"),
    ("EōS Fitness", "EōS Fitness"),
    ("Careerplus", "Careerplus"),
    ("Careers International", "Careers International"),
    ("Estée Lauder Companies", "Estée Lauder Companies"),
    ("  Bosch   Group  ", "Bosch Group"),
    ("Jobs at Bosch Group", "Bosch Group"),
    ("Careers at H&M Group", "H&M Group"),
    ("Peraton Careers Portal", "Peraton"),
    ("Job Listings at Vancouver Coastal Health", "Vancouver Coastal Health"),
    ("Acme &amp; Co", "Acme & Co"),
])
def test_nomi_veri_non_rifiutati(nome, atteso):
    assert nome_valido(nome), nome
    assert pulisci(nome) == atteso, nome


def test_classe_b_html_salta_titolo_segnaposto_e_prende_azienda():
    assert nome_da_html("<html><title>iCIMS Careers Portal</title></html>") is None
    assert nome_da_html("<title>Careers Portal | Peraton</title>") == "Peraton"
    assert nome_da_html("<title>Peraton - Careers Portal</title>") == "Peraton"
    assert nome_da_html("<title>hallokarriere! recruiting ohne bla bla.</title>") is None
    assert nome_da_html(
        '<meta property="og:site_name" content="Career">'
        "<title> Careers at H&amp;M Group </title>") == "H&M Group"


def test_classe_b_ripiego_sul_nome_dichiarato_dalla_fonte():
    raws = [
        {"company": {"name": "HalloKarriere.de"}},
        {"company": {"name": "hallokarriere! recruiting ohne bla bla."}},
    ]
    assert nome_unico(raws) == "HalloKarriere.de"


def _row_fast(*, clean=True):
    values = [None] * 62
    values[0] = "job"
    values[2], values[3] = "smartrecruiters", "boschgroup"
    if clean:
        values[52] = "Bosch Group"
        values[54] = "descrizione lunga " * 10
        values[58] = export_fast.CLEANER_VERSION
        values[61] = "hash"
        values[59] = "hash"
    return values


def test_parita_export_fast_rifiuta_qid_e_segnaposto_come_sql():
    companies = {("smartrecruiters", "boschgroup"): ("Q129567265", "direct", None)}
    misses = {"job": ("Bosch Group", None, "d" * 100, None, None)}
    row, _ = export_fast._complete_row(_row_fast(clean=False), misses, companies, {}, {})
    assert row[4] == "Bosch Group"

    companies[("smartrecruiters", "boschgroup")] = ("iCIMS Careers Portal", "direct", None)
    row, _ = export_fast._complete_row(_row_fast(clean=False), misses, companies, {}, {})
    assert row[4] == "Bosch Group"

    misses["job"] = ("Q2649115", "Career", "d" * 100, None, None)
    row, _ = export_fast._complete_row(_row_fast(clean=False), misses, companies, {}, {})
    assert row[4] is None

    companies[("smartrecruiters", "boschgroup")] = ("Q42", "direct", None)
    row, _ = export_fast._complete_row(_row_fast(clean=False), misses, companies, {}, {})
    assert row[4] == "Q42"


def test_company_sql_usa_il_guardiano_su_ogni_candidato():
    assert COMPANY_SQL.count("NOT (btrim(") >= 10
    assert COMPANY_SQL.count("~ '^Q[1-9][0-9]{4,}$'") == 10
    assert "icims careers portal" in COMPANY_SQL
    assert "internationale einstiegsmöglichkeiten" in COMPANY_SQL


def test_predicato_sql_parita_duckdb_su_casi_reali():
    casi = [
        ("Bosch Group", True), ("Q129567265", False), ("Q42", True),
        ("iCIMS Careers Portal", False), ("Career", False),
        ("Täglich aktuelle Stellenangebote für die Jobsuche", False),
        ("Internationale Einstiegsmöglichkeiten", False),
        ("hallokarriere! recruiting ohne bla bla.", False),
        ("Turner & Townsend", True), ("Adeeba e Services Pvt. Ltd.", True),
        ("H&M Group", True), ("METRO/MAKRO", True), ("أي وظيفة", False),
        ("", False), (None, False),
    ]
    con = duckdb.connect()
    con.execute("CREATE TABLE t (v VARCHAR)")
    con.executemany("INSERT INTO t VALUES (?)", [(v,) for v, _ in casi])
    righe = con.execute(
        f"SELECT v, {sql_nome_valido('v').replace('btrim(', 'trim(')} AS ok FROM t").fetchall()
    con.close()
    ottenuto = {v: bool(ok) for v, ok in righe}
    for valore, atteso in casi:
        assert ottenuto[valore] is atteso, valore
        assert nome_valido(valore) is atteso, valore


def test_golden_rifiuta_qid_e_segnaposto_senza_cambiare_golden_id():
    risoluzione = resolve_subjects([Subject("tenant:ats:bosch", domain="bosch.com")])
    golden_atteso = risoluzione.entities[0].golden_id

    def claim(valore, source, record):
        return Claim.create(
            entity_key="domain:bosch.com", attribute="trade_name", value=valore,
            source=source, source_record_id=record,
            observed_at=dt.datetime(2026, 12, 17, tzinfo=dt.UTC),
        )

    puliti = claims_from_ats([{
        "company_id": "c1", "platform_id": "smartrecruiters", "slug": "boschgroup",
        "company_name": "Q129567265", "site_domain": "bosch.com",
    }])
    assert [c for c in puliti if c.attribute == "trade_name"] == []

    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE map (entity_key VARCHAR, golden_id UUID)")
        con.executemany("INSERT INTO map VALUES (?, ?)", [
            (k, golden_atteso) for e in risoluzione.entities for k in e.entity_keys])
        for brutto in ("Q129567265", "iCIMS Careers Portal", "Career"):
            with pytest.raises(ValueError):
                claim(brutto, "ats", "ats-bosch")
        from nivult.ats.company_claims import _emit
        emessi = []
        _emit(emessi, entity_key="domain:bosch.com", source="ats", record_id="ats-bosch",
              snapshot=None, status="active", evidence={}, row={},
              values=(("trade_name", "Q129567265", None),))
        assert emessi == []
        build = GoldenBuilder(con).build([claim("Bosch", "pdl", "pdl-bosch")], risoluzione)
        assert len(build.golden) == 1
        assert str(build.golden[0]["golden_id"]) == str(golden_atteso)
        assert build.golden[0]["trade_name"] == "Bosch"
    finally:
        con.close()


def test_scrittori_non_toccano_mai_slug_ne_golden_id():
    import inspect

    from nivult.ats import censimento_cc, feed_globale, scoperta_archivi
    for modulo in (scoperta_archivi, censimento_cc):
        src = inspect.getsource(modulo)
        assert "nome_da_slug" not in src
    src_feed = inspect.getsource(feed_globale)
    assert "SET slug" not in src_feed and "golden_id" not in src_feed
