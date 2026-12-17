"""Classi A (QID Wikidata) e B (titolo di pagina/segnaposto) dei nomi datore."""
from __future__ import annotations

import datetime as dt
import inspect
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
    nome_uscita,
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


@pytest.mark.parametrize("titolo,piattaforma,slug", [
    ("iCIMS Careers Portal", "icims", "careers-peraton"),
    ("Career", "ukg", "stu1002stoa/jobboard/958c452d-0402-4b87-aa52-a9d851f56c1f"),
    ("Job", "icims", "careers-feeltheadvantage"),
    ("Current", "ukg", "par1042park/jobboard/4b9bf704-3a52-48d5-aa53-5e8b4708ba4b"),
    ("Current", "icims", "careers-acme"),
    ("Careers", "greenhouse", "acme"),
    ("Jobs", "lever", "acme"),
    ("Täglich aktuelle Stellenangebote für die Jobsuche", "successfactors", "www.jobzueri.ch"),
    ("Internationale Einstiegsmöglichkeiten", "successfactors", "jobs.kaufland.com"),
    ("hallokarriere! recruiting ohne bla bla.", "jsonld", "hallokarriere.de"),
    ("My Job Search", "icims", "careers-emcorgroup"),
    ("Welcome, Employees", "icims", "internal-gentivahs"),
    ("Candidate Experience Site", "workday", "acme.wd1.myworkdayjobs.com"),
    ("أي وظيفة", "jsonld", "sullamjobs.com"),
    ("Workday", "workday", "acme.wd1.myworkdayjobs.com"),
    ("SuccessFactors", "successfactors", "jobs.acme.com"),
    ("Workable", "workable", "27partners-1"),
    ("Greenhouse", "greenhouse", "acme"),
    ("iCIMS", "icims", "careers-acme"),
    ("confidential", "jsonld", "laenk.de"),
    ("Confidential Company", "jsonld", "afriqueemplois.com"),
    ("Confidential Wisintl", "icims", "confidential-wisintl"),
])
def test_classe_b_segnaposto_rifiutati(titolo, piattaforma, slug):
    assert not nome_valido(titolo, piattaforma, slug), titolo
    assert pulisci(titolo, piattaforma, slug) is None, titolo


@pytest.mark.parametrize("nome,piattaforma,slug", [
    ("UKG", "eightfold", "apply.ukg.com"),
    ("Ashby", "ashby", "ashby"),
    ("BambooHR", "greenhouse", "bamboohr17"),
    ("Current", "greenhouse", "current81"),
    ("Current", "greenhouse", "current"),
    ("Greenhouse", "greenhouse", "greenhouse"),
    ("Lavoro", "catsone", "lavoro"),
    ("Teamtailor", "teamtailor", "career"),
    ("APPLY", "lever", "applydigital"),
    ("Cornerstone", "bamboohr", "cornerstone"),
    ("Paradox", "ashby", "paradox"),
    ("Beamery", "ashby", "beamery"),
    ("Hirevue", "smartrecruiters", "hirevue"),
    ("Smartrecruiters", "smartrecruiters", "smartrecruiters"),
    ("Jobscore", "jobscore", "jobscore"),
    ("Workday", "workday", "workday.wd1.myworkdayjobs.com"),
    ("Workday", None, None),
    ("Greenhouse", None, None),
    ("Current", None, None),
    ("Rippling", "pdl", None),
])
def test_fornitori_ats_e_nomi_ambigui_sul_proprio_tenant(nome, piattaforma, slug):
    assert nome_valido(nome, piattaforma, slug), (nome, piattaforma, slug)
    assert pulisci(nome, piattaforma, slug) == nome


@pytest.mark.parametrize("nome", [
    "bet365", "Bet3651", "Life360", "WORD360 Language Services", "Ivet360",
    "Raso360", "Tv413456789", "Ibew520", "Jump450", "Ld2021", "Hc360",
    "Mind247", "Home365", "Now100", "Sai360", "By433", "Tag360", "Tes2000Web",
    "Fcsn1996", "Talk360", "Team200Gmbh2", "Real1884", "Hos247Llc", "Werk2030",
    "Epro360", "Mvp360 Management", "Keen360", "Ctm360", "The360Group",
    "Sc811", "Go360Cloud", "Most2414", "Lms365", "Utah2034", "Zero100",
    "Ps210", "Hyb890", "Isba46726", "Mmv77988", "Ac780", "Nag444", "Nhc247",
    "LRE4762 ApS", "DK2015&SK2018 FUNDACJA RODZINNA", "SE520",
    "TGR100 Holding ApS", "ADAM1981, S.L", "ALZ199 SCR SA",
    "HERO1208 Beheer B.V.", "NW852 SCHOLAR LIMITED", "OVK500639 ApS",
    "Nowi2025 ApS", "MWV2025 e.V.", "EG360 Consulting Limited", "BFI247 GmbH",
    "MC2020 SOCIETA' A RESPONSABILITA' LIMITATA", "DC360 B.V.",
    "Flex2000 (Portugal)",
])
def test_sporco_non_respinge_aziende_vere_con_cifre(nome):
    assert nome_valido(nome, "greenhouse", "tenant"), nome


@pytest.mark.parametrize("nome", [
    "https://dev.bg/company/ebrd-the-european-bank-for-reconstruction-and-development/",
    "03f11305-5c91-481b-80cb-3440d91858c9",
    "Avajobboard", "Externaljobboards", "Internalrehirejobboard", "Nonjobboard Dunbia",
    "Tbd040918Iac", "Tbd14102022Ludia", "Tbd31102018Infotreeservice1",
    "Tbd20221110Humanus", "Tbd20250929Verisk", "Xyz123", "Test5694", "Test1",
    "Test1234", "Nor1054Nabc/Jobboard/532Ac6E4 B22C 4A5D 880B 8C6Ae2Ad0A88",
])
def test_sporco_respinge_solo_sporchi_veri(nome):
    assert not nome_valido(nome, "greenhouse", "tenant"), nome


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
    ctx = ("icims", "careers-peraton")
    assert nome_da_html("<html><title>iCIMS Careers Portal</title></html>", *ctx) is None
    assert nome_da_html("<title>Careers Portal | Peraton</title>", *ctx) == "Peraton"
    assert nome_da_html("<title>Peraton - Careers Portal</title>", *ctx) == "Peraton"
    assert nome_da_html("<title>hallokarriere! recruiting ohne bla bla.</title>") is None
    assert nome_da_html(
        '<meta property="og:site_name" content="Career">'
        "<title> Careers at H&amp;M Group </title>", "ukg", "stu1002stoa/jobboard/x") == "H&M Group"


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


def _cr(*a):
    return export_fast._complete_row(*a)


def _u(row):
    """Il candidato lo sceglie come COMPANY_SQL (senza contesto), il giudizio
    con l'account lo da' nome_uscita (nomi7): stessa regola dell'export classico."""
    return nome_uscita(row[4], row[2], row[3])


def test_parita_export_fast_rifiuta_qid_e_segnaposto_come_sql():
    companies = {("smartrecruiters", "boschgroup"): ("Q129567265", "direct", None)}
    misses = {"job": ("Bosch Group", None, "d" * 100, None, None)}
    row, _ = _cr(_row_fast(clean=False), misses, companies, {}, {})
    assert _u(row) == "Bosch Group"

    companies[("smartrecruiters", "boschgroup")] = ("iCIMS Careers Portal", "direct", None)
    row, _ = _cr(_row_fast(clean=False), misses, companies, {}, {})
    # nomi9: come COMPANY_SQL il candidato si sceglie col contesto dell'account:
    # «iCIMS Careers Portal» su un account altrui non copre «Bosch Group».
    assert _u(row) == "Bosch Group"

    misses["job"] = ("Q2649115", "iCIMS Careers Portal", "d" * 100, None, None)
    row, _ = _cr(_row_fast(clean=False), misses, companies, {}, {})
    assert _u(row) is None

    companies[("smartrecruiters", "boschgroup")] = ("Ashby", "direct", None)
    row, _ = _cr(_row_fast(clean=False), misses, companies, {}, {})
    assert _u(row) is None

    companies[("ashby", "ashby")] = ("Ashby", "direct", None)
    row_fast_ashby = _row_fast(clean=False)
    row_fast_ashby[2], row_fast_ashby[3] = "ashby", "ashby"
    row, _ = _cr(row_fast_ashby, misses, companies, {}, {})
    assert _u(row) == "Ashby"

    companies[("smartrecruiters", "boschgroup")] = ("Q42", "direct", None)
    row, _ = _cr(_row_fast(clean=False), misses, companies, {}, {})
    assert _u(row) == "Q42"


def test_company_sql_e_leggero_e_usa_il_guardiano_su_ogni_candidato():
    assert COMPANY_SQL.count("!~ '^Q[0-9]{4,}$'") == 10
    assert COMPANY_SQL.count("jobboard") >= 10
    # nomi9: col contesto dell'account i rami rari (fornitori, portali) usano
    # regexp_replace dentro CASE WHEN <lista>: solo sui pochi nomi in lista.
    assert "translate(" not in COMPANY_SQL and "EXISTS" not in COMPANY_SQL
    assert len(COMPANY_SQL) < 60_000, len(COMPANY_SQL)


def test_sql_e_sempre_piu_permissivo_di_python_nei_rami_di_testo():
    # SQL con contesto: solo i rami rari portano il controllo vendor.
    sql = sql_nome_valido("v", "p", "s")
    assert "'^Q[0-9]{4,}$'" in sql and "translate(" not in sql
    assert "icims careers portal" in sql
    # Ogni voce della lista breve SQL e' anche un generico Python.
    from nivult.ats import company_names as cn
    # «home» e' in _GENERICI_AMBIGUI (segnaposto solo con piattaforma), non piu'
    # in _GENERICI: il SQL senza contesto resta comunque il piu' severo ma mai
    # piu' del Python con contesto.
    assert set(cn._GENERICI_SQL) <= cn._GENERICI | cn._GENERICI_AMBIGUI


def test_qid_forma_decisa_q_cifre_4_o_piu():
    for qid in ("Q1234", "Q0000", "Q12345"):
        assert e_qid(qid) and not nome_valido(qid), qid
    for nome in ("Q42", "Q123", "Q8"):
        assert not e_qid(nome) and nome_valido(nome), nome


@pytest.mark.parametrize("nome,piattaforma,slug,atteso", [
    # vendor sul proprio account: mai segnaposto, ne' il nome ne' il titolo
    ("Workday", "cornerstone", "workday", True),
    ("Rippling", "lever", "rippling", True),
    ("Rippling", "rippling", "rippling", True),
    ("Rippling", "rippling", "rippling-inc", True),
    ("Rippling", "rippling", "WWW.Rippling.com/jobs", True),
    ("Workday", "workday", "workday", True),
    ("Greenhouse", "greenhouse", "greenhouse", True),
    ("iCIMS", "icims", "careers-icims", True),
    ("iCIMS Careers Portal", "icims", "careers-icims", True),
    ("iCIMS Careers Portal", "icims", "careers-peraton", False),
    ("Jobs Portal", "greenhouse", "acme", False),
    ("Candidate Experience Site", "workday", "acme.wd1.myworkdayjobs.com", False),
    ("Candidate Experience Site", "workday", "workday.wd1.myworkdayjobs.com", True),
    ("Careers Portal", "rippling", "acme", False),
    ("Careers Portal", "rippling", "rippling", True),
    # su domini propri dei datori o senza contesto: non si svuota
    ("iCIMS Careers Portal", "jsonld", "acme.com", True),
    ("Careers Portal", None, None, True),
    ("Careers Portal", "icims", None, True),
    # parole nude che sono anche marchi
    ("Praca", "jsonld", "praca.pl", True),
    # nomi7: una parola sola contenuta nello slug dell'account e' il datore stesso
    ("Kariera", "personio", "kariera", True),
    ("Hiring", "greenhouse", "acme", False),
    ("Application", "smartrecruiters", "acme", False),
    ("Application", "jsonld", "application.com", True),
    ("Carriere", "icims", "careers-acme", False),
    ("Trabajo", "lever", "acme", False),
    # «apply» non e' piu' un fornitore
    ("Apply", "lever", "acme", True),
    ("Apply", None, None, True),
])
def test_contesto_vendor_e_portali(nome, piattaforma, slug, atteso):
    assert nome_valido(nome, piattaforma, slug) is atteso, (nome, piattaforma, slug)
    if not atteso:
        assert pulisci(nome, piattaforma, slug) is None


def test_portale_nelle_pagine_generate_dal_runner_non_scrive_nulla_sopra_un_nome():
    from nivult.ats import runner

    class Client:
        richieste = 0

        def get(self, url):
            Client.richieste += 1
            return SimpleNamespace(status_code=200, text="<title>Careers Portal</title>")

    az = {"platform_id": "icims", "slug": "careers-acme", "company_name": "Acme Spa",
          "company_name_source": None}
    # nome valido esistente: nessuna richiesta, nessun marcatore
    assert runner._meta_nome_azienda(az, [], Client()) is None
    assert Client.richieste == 0
    # nome sporco, bacheca muta: UNA richiesta, marcatore «unresolved», nome NULL = non toccare
    az2 = {"platform_id": "icims", "slug": "careers-acme", "company_name": "Careers Portal",
           "company_name_source": None}
    meta = runner._meta_nome_azienda(az2, [], Client())
    assert meta == {"company_name": None, "company_name_source": "unresolved"}
    assert Client.richieste == 1
    # secondo giro, marcatore presente: nessuna seconda richiesta, niente da scrivere
    az2["company_name_source"] = "unresolved"
    assert runner._meta_nome_azienda(az2, [], Client()) is None
    assert Client.richieste == 1
    src = inspect.getsource(runner.scrape)
    assert src.count("company_name=COALESCE(%s, company_name)") == 2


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
        for brutto in ("Q129567265", "https://x.example/jobboard/1"):
            with pytest.raises(ValueError):
                claim(brutto, "ats", "ats-bosch")
        with pytest.raises(ValueError):
            Claim.create(
                entity_key="domain:bosch.com", attribute="trade_name", value="Career",
                source="ats", source_record_id="ats-bosch",
                platform_id="icims", slug="careers-bosch",
            )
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


def test_company_claims_riga_cattiva_non_ferma_il_giro_golden(tmp_path):
    from nivult.ats.company_claims import (
        claims_from_bilanci,
        claims_from_gleif,
        claims_from_pdl,
        claims_from_registry,
        claims_from_wikidata,
        claims_from_wikidata_merge,
        load_pdl_parquet,
        stream_claims_to_duckdb,
    )
    from nivult.ats.company_shadow import _company_domain_inputs

    def nomi_emessi(claims):
        return [c.value_text for c in claims if c.attribute in ("trade_name", "legal_name")]

    ats = claims_from_ats([
        {"company_id": "1", "platform_id": "smartrecruiters", "slug": "boschgroup",
         "company_name": "Q129567265", "site_domain": "bosch.com"},
        {"company_id": "2", "platform_id": "icims", "slug": "careers-acme",
         "company_name": "iCIMS Careers Portal", "site_domain": "acme.com"},
        {"company_id": "3", "platform_id": "workday", "slug": "acme.wd1.myworkdayjobs.com",
         "company_name": "Workday", "site_domain": "acme.com"},
        {"company_id": "4", "platform_id": "workday", "slug": "workday.wd1.myworkdayjobs.com",
         "company_name": "Workday", "site_domain": "workday.com"},
        {"company_id": "5", "platform_id": "greenhouse", "slug": "current81",
         "company_name": "Current", "site_domain": "current.com"},
        {"company_id": "6", "platform_id": "ukg", "slug": "par1042park/jobboard/x",
         "company_name": "Current", "site_domain": "parkerskitchen.com"},
        {"company_id": "7", "platform_id": "greenhouse", "slug": "life360",
         "company_name": "Life360", "site_domain": "life360.com"},
    ])
    assert sorted(nomi_emessi(ats)) == ["Current", "Life360", "Workday"]

    pdl = claims_from_pdl([
        {"id": "p1", "dominio": "bad.com", "nome": "Q129567265"},
        {"id": "p2", "dominio": "workday.com", "nome": "workday"},
        {"id": "p3", "dominio": "life360.com", "nome": "Life360"},
    ])
    assert sorted(nomi_emessi(pdl)) == ["Life360", "workday"]

    wd = claims_from_wikidata([
        {"qid": "Q1", "website": "bad.com", "label": "https://bad.com"},
        {"qid": "Q2", "website": "greenhouse.com", "label": "Greenhouse"},
    ])
    assert nomi_emessi(wd) == ["Greenhouse"]

    gleif = claims_from_gleif([
        {"lei": "529900T8BM49AURSDO55", "website": "bad.com", "legal_name": "Q2649115"},
        {"lei": "984500A1B2C3D4E5F607", "website": "lre.dk", "legal_name": "LRE4762 ApS"},
    ])
    assert nomi_emessi(gleif) == ["LRE4762 ApS"]

    reg = claims_from_registry([
        {"registro_id": "1", "country": "DK", "website": "bad.dk", "legal_name": "Q129567265"},
        {"registro_id": "2", "country": "PL", "website": "f.pl",
         "legal_name": "DK2015&SK2018 FUNDACJA RODZINNA"},
    ])
    assert nomi_emessi(reg) == ["DK2015&SK2018 FUNDACJA RODZINNA"]

    bil = claims_from_bilanci([
        {"fxo_id": "1", "nome": "Q115915015", "periodo_fine": "2025-12-31"},
        {"fxo_id": "2", "nome": "Bosch Group", "periodo_fine": "2025-12-31"},
    ])
    assert nomi_emessi(bil) == ["Bosch Group"]

    wd_merge = claims_from_wikidata_merge([
        {"golden_id": "11111111-1111-1111-1111-111111111111", "qid": "Q129567265",
         "nome": "Q129567265"},
        {"golden_id": "11111111-1111-1111-1111-111111111111", "qid": "Q259985",
         "nome": "Bosch Group"},
    ])
    assert nomi_emessi(wd_merge) == ["Bosch Group"]

    _, dom_claims = _company_domain_inputs([
        {"domain_id": "d1", "domain": "bad.com", "company_name": "Q129567265"},
        {"domain_id": "d2", "domain": "workday.com", "company_name": "Workday"},
    ])
    assert nomi_emessi(dom_claims) == ["Workday"]

    parquet = tmp_path / "pdl.parquet"
    con = duckdb.connect()
    try:
        con.execute(
            "COPY (SELECT * FROM (VALUES "
            "('bad.com', 'Q129567265'), ('workday.com', 'workday'), ('life360.com', 'Life360')"
            ") AS t(dominio, nome)) TO ? (FORMAT PARQUET)", [str(parquet)])
        n = load_pdl_parquet(con, parquet, output_table="claims_parquet")
        assert n == 5
        assert con.execute(
            "SELECT count(*) FROM claims_parquet WHERE attribute='trade_name'").fetchone()[0] == 2
        n_stream = stream_claims_to_duckdb(
            con, [{"id": "s1", "dominio": "bad.com", "nome": "Q129567265"},
                  {"id": "s2", "dominio": "beamery.com", "nome": "Beamery"}],
            lambda batch: claims_from_pdl(batch), "claims_stream")
        assert n_stream == 3
        assert con.execute(
            "SELECT value_text FROM claims_stream WHERE attribute='trade_name'").fetchall() == [("Beamery",)]

        risoluzione = resolve_subjects([Subject("tenant:ats:bosch", domain="bosch.com")])
        golden_atteso = risoluzione.entities[0].golden_id
        con.execute("CREATE TABLE map (entity_key VARCHAR, golden_id UUID)")
        con.executemany("INSERT INTO map VALUES (?, ?)", [
            (k, golden_atteso) for e in risoluzione.entities for k in e.entity_keys])
        build = GoldenBuilder(con).build(
            [c for c in ats + pdl if c.entity_key == "domain:bosch.com"]
            + claims_from_pdl([{"id": "pb", "dominio": "bosch.com", "nome": "Bosch Group"}]),
            risoluzione)
        assert len(build.golden) == 1
        assert str(build.golden[0]["golden_id"]) == str(golden_atteso)
        assert build.golden[0]["trade_name"] == "Bosch Group"
    finally:
        con.close()


_FORNITORI_DATORI_VERI = ["Rippling", "UKG", "Workday", "Ashby", "BambooHR", "Greenhouse",
                          "Teamtailor", "Personio", "Workable", "iCIMS", "Eightfold",
                          "HireVue", "Beamery", "Cornerstone", "SmartRecruiters",
                          "Pinpoint", "Softgarden", "Paradox", "radancy", "Manatal"]


@pytest.mark.parametrize("piattaforma,slug", [
    ("jsonld", "experimentationjobs.com"), ("jsonld", "olibr.com"),
    ("niceboard", "acme-board"), ("francetravail", "it"), ("nav", "no"),
    ("arbetsformedlingen", "se"), ("agenzie", "randstad"), ("eures", "eu"),
    ("pdl", "x"), ("altra-fonte", "acme"),
])
def test_fornitore_su_fonte_multi_datore_e_un_datore_vero(piattaforma, slug):
    for nome in _FORNITORI_DATORI_VERI:
        assert nome_valido(nome, piattaforma, slug), (nome, piattaforma)
        assert pulisci(nome, piattaforma, slug) == nome, (nome, piattaforma)
    # titoli di portale, URL, UUID, QID restano rifiutati ovunque
    for brutto in ("Confidential", "https://acme.com/jobs", "Q123456",
                   "123e4567-e89b-12d3-a456-426614174000", "Careers"):
        assert not nome_valido(brutto, piattaforma, slug), brutto


def test_fornitore_su_ats_condiviso_non_suo_resta_segnaposto():
    for nome, piatt, slug in [("Rippling", "greenhouse", "acme"), ("UKG", "lever", "acme"),
                              ("Workday", "icims", "careers-acme"), ("Ashby", "ashby", "acme")]:
        assert not nome_valido(nome, piatt, slug), (nome, piatt)


def test_sql_fornitore_solo_su_piattaforma_condivisa():
    sql = sql_nome_valido("v", "p", "s")
    # il ramo fornitori e' condizionato alla piattaforma condivisa
    assert sql.count("lower(btrim(p)) IN (") >= 2
