import gc
import os
import subprocess
import sys

import ahocorasick
import pytest

from nivult.ats import tech_matcher
from nivult.ats.tech_matcher import (
    CATALOGO,
    TechMatcher,
    Technology,
    ascii_fold,
    estrai,
    matcher_globale,
    proiezione_pubblica,
    trova,
)


class SpyAutomaton:
    def __init__(self, automaton):
        self.automaton = automaton
        self.iter_calls = 0

    def iter(self, text):
        self.iter_calls += 1
        return self.automaton.iter(text)

    def iter_long(self, text):
        raise AssertionError("iter_long non deve essere chiamato")


def _rss_bytes():
    if sys.platform == "darwin":
        output = subprocess.check_output(
            ["ps", "-o", "rss=", "-p", str(os.getpid())], text=True)
        return int(output.strip()) * 1024
    with open("/proc/self/statm", encoding="ascii") as statm:
        residenti = int(statm.read().split()[1])
    return residenti * os.sysconf("SC_PAGE_SIZE")


def test_due_automi_store_ints_usano_iter_e_indici_end_inclusivo():
    matcher = TechMatcher()
    assert matcher.case_sensitive.store == ahocorasick.STORE_INTS
    assert matcher.case_insensitive.store == ahocorasick.STORE_INTS
    sensitive = SpyAutomaton(matcher.case_sensitive)
    insensitive = SpyAutomaton(matcher.case_insensitive)
    matcher.case_sensitive = sensitive
    matcher.case_insensitive = insensitive

    assert matcher.extract("Go Python") == ["go", "python"]
    assert sensitive.iter_calls == 1
    assert insensitive.iter_calls == 1

    testo = "xx Node.js"
    match = next(item for item in matcher.find_matches(testo) if item.slug == "nodejs")
    assert (match.start, match.end) == (3, 9)
    assert match.span == (3, 10)
    assert testo[match.start:match.end + 1] == "Node.js"


def test_match_corto_sotto_overlap_non_salta_boundary_e_controlli():
    matcher = TechMatcher()
    matches = matcher.find_matches("JavaScript Java C++ C# Node.js")
    assert [(m.slug, m.start, m.end) for m in matches] == [
        ("javascript", 0, 9),
        ("java", 11, 14),
        ("cpp", 16, 18),
        ("csharp", 20, 21),
        ("nodejs", 23, 29),
    ]
    assert matcher.extract("Google Go Golang") == ["go"]
    assert matcher.extract("C+++ C## ..NET Node.jsx") == []


def test_ascii_fold_una_a_una_e_anti_drift_unicode():
    testo = "İstanbul ... Go ... Rust ... C++ ... .NET ... JavaScript"
    piegato = ascii_fold(testo)
    assert len(piegato) == len(testo)
    assert piegato[0] == "İ"
    assert piegato == "İstanbul ... go ... rust ... c++ ... .net ... javascript"
    assert set(estrai(testo)) == {"go", "rust", "cpp", "dotnet", "javascript"}
    assert "java" not in estrai(testo)
    assert all(testo[m.start:m.end + 1] for m in trova(testo))


def test_spark_joy_e_contesto_tecnico():
    matcher = TechMatcher()
    assert matcher.extract("Spark joy") == []
    assert matcher.extract("Spark joy with Python") == ["python"]
    assert matcher.extract("Apache Spark") == ["spark"]
    assert "spark" in matcher.extract("Spark SQL")


def test_rust_prevention_e_chef_de_partie_hanno_precedenza_sui_vicini():
    matcher = TechMatcher()
    assert matcher.extract("Rust prevention with Go") == ["go"]
    assert matcher.extract("Rust developer") == ["rust"]
    assert matcher.extract("Chef de Partie con Python") == ["python"]
    assert matcher.extract("Chef Infra") == ["chef"]


def test_reggio_emilia_non_catalogato_fallisce_chiuso():
    assert TechMatcher().extract("Reggio Emilia") == []
    assert TechMatcher().extract("Reggio nell'Emilia, IT") == []


@pytest.mark.parametrize(
    ("negativo", "positivo", "slug"),
    [
        ("Java, Indonesia", "Java developer", "java"),
        ("Oracle, Arizona", "Oracle Database", "oracle"),
        ("Oracle Park", "Oracle Cloud", "oracle"),
        ("A snowflake in winter", "Snowflake SQL", "snowflake"),
        ("Phoenix, Arizona", "Phoenix framework", "phoenix"),
        ("Cypress, California", "Cypress testing", "cypress"),
        ("Aurora borealis", "AWS Aurora", "aurora"),
        ("Delphi, Greece", "Delphi Object Pascal", "delphi"),
        ("Alpine mountains", "Alpine Linux", "alpine"),
    ],
)
def test_omonimi_curati_bloccano_solo_la_occorrenza_geo(negativo, positivo, slug):
    matcher = TechMatcher()
    assert matcher.extract(negativo) == []
    assert slug in matcher.extract(positivo)
    combinato = f"{negativo}; {positivo}"
    matches = [m for m in matcher.find_matches(combinato) if m.slug == slug]
    assert len(matches) == 1
    assert matches[0].start == len(negativo) + 2


@pytest.mark.parametrize(
    ("testo", "attese"),
    [
        ("C++", ["cpp"]),
        ("c++", ["cpp"]),
        ("C#", ["csharp"]),
        ("c#/.net", ["csharp", "dotnet"]),
        ("ASP.NET", ["dotnet"]),
        ("Node.js", ["nodejs"]),
        ("nodejs", ["nodejs"]),
    ],
)
def test_boundary_tech_aware(testo, attese):
    assert TechMatcher().extract(testo) == attese


def test_sigle_corte_sono_case_sensitive_e_r_richiede_contesto():
    matcher = TechMatcher()
    assert matcher.extract("R C Go SAS SAP") == ["c", "go", "r", "sap", "sas"]
    assert matcher.extract("r c go sas sap") == []
    assert matcher.extract("R") == []
    assert matcher.extract("Go") == []
    assert matcher.extract("R and Python") == ["python", "r"]
    assert matcher.extract("R&D") == []
    assert matcher.extract("Go to Python") == ["python"]
    assert matcher.extract("Go and Python") == ["go", "python"]


@pytest.mark.parametrize("testo", ["Go-Live", "go live", "go-to-market"])
def test_go_non_estrae_da_formule_di_rilascio_o_mercato(testo):
    assert TechMatcher().extract(testo) == []
    assert TechMatcher().extract(f"{testo} con Python") == ["python"]


def test_vocabolario_b2b_alias_e_canonizzazioni():
    matcher = TechMatcher()
    assert len(CATALOGO) >= 140
    assert matcher.extract("Google Cloud Platform e Microsoft Power BI") == ["gcp", "power-bi"]
    assert matcher.extract("SAP S/4HANA, Spring Boot e .NET Core") == [
        "dotnet", "sap", "spring"]
    assert matcher.extract("CRM ERP HACCP HVAC Scrum REST Microsoft Google") == []


def test_idempotenza_e_singleton_per_processo():
    primo = matcher_globale()
    secondo = matcher_globale()
    testo = "Go and Rust with C++, C#, .NET, Node.js and JavaScript"
    assert primo is secondo
    assert primo.case_sensitive is secondo.case_sensitive
    assert primo.case_insensitive is secondo.case_insensitive
    assert estrai(testo) == estrai(testo) == primo.extract(testo)
    assert trova(testo) == trova(testo)


def test_proiezione_api_non_costruisce_automi_e_esclude_non_pubblicati(monkeypatch):
    monkeypatch.setattr(tech_matcher, "_MATCHER", None)
    catalogo = (
        Technology("python", "Python"),
        Technology("interno", "Nome interno", published=False),
    )
    proiezione = proiezione_pubblica(catalogo)
    assert isinstance(proiezione, frozenset)
    assert proiezione == frozenset({("python", "Python")})
    assert tech_matcher._MATCHER is None
    assert TechMatcher(catalogo).extract("Nome interno Python") == ["python"]


def test_rss_su_fixture_realistica_piccola_stampa_metriche():
    gc.collect()
    prima = _rss_bytes()
    matcher = TechMatcher(CATALOGO)
    dopo_matcher = _rss_bytes()
    proiezione = proiezione_pubblica(CATALOGO)
    gc.collect()
    dopo_proiezione = _rss_bytes()
    metriche = {
        "fixture_tecnologie": len(CATALOGO),
        "pattern_case_sensitive": len(matcher.pattern_len_sensitive),
        "pattern_case_insensitive": len(matcher.pattern_len_insensitive),
        "rss_automi_matcher_delta_bytes": max(0, dopo_matcher - prima),
        "rss_matcher_totale_bytes": dopo_matcher,
        "rss_frozenset_delta_bytes": max(0, dopo_proiezione - dopo_matcher),
        "frozenset_voci": len(proiezione),
        "frozenset_shallow_bytes": sys.getsizeof(proiezione),
    }
    print(f"METRICHE_RSS_WAVE3B {metriche}")
    assert metriche["pattern_case_sensitive"] == 5
    assert metriche["frozenset_voci"] == len(CATALOGO)
    assert metriche["frozenset_shallow_bytes"] < 2 * 1024 * 1024
