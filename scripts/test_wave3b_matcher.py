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

    assert matcher.extract("Go and Python") == ["go", "python"]
    assert sensitive.iter_calls == 1
    assert insensitive.iter_calls == 1

    testo = "xx Node.js"
    match = next(item for item in matcher.find_matches(testo) if item.slug == "nodejs")
    assert (match.start, match.end) == (3, 9)
    assert match.span == (3, 10)
    assert testo[match.start:match.end + 1] == "Node.js"


def test_match_corto_sotto_overlap_non_salta_boundary_e_controlli():
    matcher = TechMatcher()
    matches = matcher.find_matches("JavaScript, Java, C++, C#, Node.js")
    assert [(m.slug, m.start, m.end) for m in matches] == [
        ("javascript", 0, 9),
        ("java", 12, 15),
        ("cpp", 18, 20),
        ("csharp", 23, 24),
        ("nodejs", 27, 33),
    ]
    assert matcher.extract("Google Go Golang") == ["go"]
    assert matcher.extract("C+++ C## ..NET Node.jsx") == []


def test_ascii_fold_una_a_una_e_anti_drift_unicode():
    testo = "İstanbul, Go, Rust, C++, .NET, JavaScript"
    piegato = ascii_fold(testo)
    assert len(piegato) == len(testo)
    assert piegato[0] == "İ"
    assert piegato == "İstanbul, go, rust, c++, .net, javascript"
    assert set(estrai(testo)) == {"go", "rust", "cpp", "dotnet", "javascript"}
    assert "java" not in estrai(testo)
    assert all(testo[m.start:m.end + 1] for m in trova(testo))


def test_spark_joy_e_contesto_tecnico():
    matcher = TechMatcher()
    assert matcher.extract("Spark joy") == []
    assert matcher.extract("Spark joy with Python") == ["python"]
    assert matcher.extract("Apache Spark") == ["spark"]
    assert "spark" in matcher.extract("Spark SQL")


def test_rust_prevention_e_chef_de_partie_hanno_precedenza_dei_negativi():
    matcher = TechMatcher()
    assert matcher.extract("Rust prevention with Go") == []
    assert matcher.extract("Rust prevention with Go programming") == ["go"]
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
    assert matcher.extract("R, Python, C, C++, Go, Rust, SAS, SAP") == [
        "c", "cpp", "go", "python", "r", "rust", "sap", "sas"]
    assert matcher.extract("r c go sas sap") == []
    assert matcher.extract("C") == []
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


@pytest.mark.parametrize(
    ("slug", "positivo", "negativo"),
    [
        ("airflow", "Apache Airflow DAG scheduler", "HVAC airflow in the room"),
        ("alpine", "Alpine Linux", "Alpine mountains"),
        ("android", "Android SDK", "android robot"),
        ("angular", "Angular framework", "angular momentum"),
        ("apache", "Apache HTTP Server", "Apache helicopter"),
        ("aurora", "AWS Aurora", "Aurora borealis"),
        ("azure", "Microsoft Azure", "azure sky"),
        ("bash", "Bash shell", "birthday bash"),
        ("c", "Embedded C", "Vitamin C"),
        ("cassandra", "Apache Cassandra", "Cassandra mythology"),
        ("chef", "Chef Infra", "Sushi Chef"),
        ("claude", "Claude AI", "Claude Monet"),
        ("confluence", "Atlassian Confluence", "confluence of rivers"),
        ("copilot", "GitHub Copilot", "airline copilot"),
        ("cursor", "Cursor IDE", "database cursor"),
        ("cypress", "Cypress testing", "Cypress tree"),
        ("delphi", "Embarcadero Delphi", "Delphi method"),
        ("docker", "Docker container", "docker at the dock"),
        ("excel", "Microsoft Excel", "excel at"),
        ("express", "Express.js", "express yourself"),
        ("flask", "Flask Python", "flask of"),
        ("flutter", "Flutter Dart", "flutter in the wind"),
        ("git", "Git repository", "old git"),
        ("go", "Golang", "Go to"),
        ("helm", "Helm chart", "at the helm"),
        ("intercom", "Intercom CRM", "intercom system"),
        ("ios", "iOS Swift", "Ios, Greece"),
        ("java", "Java developer", "Java, Indonesia"),
        ("looker", "Looker LookML", "good looker"),
        ("nodejs", "Node.js", "network node"),
        ("oracle", "Oracle Database", "Oracle, Arizona"),
        ("microsoft-outlook", "Microsoft Outlook", "economic outlook"),
        ("packer", "HashiCorp Packer", "warehouse packer"),
        ("phoenix", "Apache Phoenix", "Phoenix, Arizona"),
        ("playwright", "Playwright testing", "playwright theatre"),
        ("presto", "Presto SQL", "a presto"),
        ("prometheus", "Prometheus monitoring", "Prometheus mythology"),
        ("puppet", "Puppet configuration", "puppet show"),
        ("python", "Python", "ball python"),
        ("r", "RStudio", "R&D"),
        ("react", "React.js", "react to"),
        ("redshift", "Amazon Redshift", "gravitational redshift"),
        ("ruby", "Ruby on Rails", "ruby gemstone"),
        ("rust", "Rust developer", "rust prevention"),
        ("sass", "SCSS", "sass back"),
        ("scala", "Scala JVM", "scala salariale"),
        ("selenium", "Selenium WebDriver", "selenium supplement"),
        ("slack", "Slack channel", "slack off"),
        ("snowflake", "Snowflake SQL", "a snowflake in winter"),
        ("spark", "Apache Spark", "Spark joy"),
        ("spring", "Spring Boot", "spring cleaning"),
        ("stripe", "Stripe payments", "stripe shirt"),
        ("superset", "Apache Superset", "superset workout"),
        ("swift", "Swift UIKit", "Taylor Swift"),
        ("tableau", "Tableau Desktop", "tableau de bord"),
        ("tailwind-css", "Tailwind CSS", "tailwind cycling"),
        ("teams", "Microsoft Teams", "facility teams"),
        ("vault", "HashiCorp Vault", "bank vault"),
        ("vue", "Vue.js", "vue sur"),
        ("microsoft-word", "Microsoft Word", "word of mouth"),
        ("workday", "Workday HCM", "typical workday"),
        ("zoom", "Zoom Meetings", "zoom in"),
    ],
)
def test_regole_contestuali_positive_negative_e_span(slug, positivo, negativo):
    matcher = TechMatcher()
    assert slug in matcher.extract(positivo)
    assert slug not in matcher.extract(negativo)
    if slug != "python":
        assert slug not in matcher.extract(f"{negativo} with Python")
    combinato = f"{negativo}; {positivo}"
    matches = [m for m in matcher.find_matches(combinato) if m.slug == slug]
    assert len(matches) == 1
    inizio_positivo = combinato.find(positivo)
    assert matches[0].start == inizio_positivo + positivo.casefold().find(
        matches[0].alias.casefold())


@pytest.mark.parametrize("negativo", [
    "C'est", "C-Level", "C-suite", "D.C.", "P&C", "PP&C", "C.N.A.",
    "Vitamin C", "C-section", "grade C", "option C", "C major",
])
def test_c_blocca_sigle_e_usi_non_tecnici(negativo):
    assert "c" not in TechMatcher().extract(f"{negativo} with Python")


@pytest.mark.parametrize("positivo", [
    "C/C++", "C or C++", "C language", "embedded C", "ANSI C", "C and Python",
])
def test_c_richiede_contesto_di_programmazione(positivo):
    assert "c" in TechMatcher().extract(positivo)


@pytest.mark.parametrize("negativo", [
    "facility teams", "maintenance teams", "cross-functional teams", "our teams",
])
def test_teams_non_riconosce_squadre(negativo):
    assert "teams" not in TechMatcher().extract(f"{negativo} with Python")


@pytest.mark.parametrize("positivo", [
    "Spring Boot", "Spring Framework", "Spring MVC", "Spring Cloud",
    "Spring Security", "Java backend with Spring",
])
def test_spring_solo_framework_o_contesto_java(positivo):
    assert "spring" in TechMatcher().extract(positivo)


@pytest.mark.parametrize("negativo", [
    "spring cleaning", "spring in your step", "spring break", "spring collection",
    "spring and summer", "spring water", "spring mattress",
])
def test_spring_blocca_stagioni_e_usi_comuni(negativo):
    assert "spring" not in TechMatcher().extract(f"{negativo} with Python")


@pytest.mark.parametrize("negativo", [
    "Sushi Chef", "Chef de partie", "Chef de secteur", "Sous Chef",
    "Executive Chef", "Head Chef", "Line Chef", "der Chef",
])
def test_chef_blocca_ruoli_culinari_e_manageriali(negativo):
    assert "chef" not in TechMatcher().extract(f"{negativo} with Python")


@pytest.mark.parametrize("positivo", ["Chef Infra", "Chef Habitat", "Opscode Chef", "Terraform with Chef"])
def test_chef_richiede_prodotto_o_contesto_devops(positivo):
    assert "chef" in TechMatcher().extract(positivo)


@pytest.mark.parametrize("negativo", ["excel at", "excel in", "to excel", "will excel"])
def test_excel_blocca_il_verbo(negativo):
    assert "excel" not in TechMatcher().extract(f"{negativo} with Python")


@pytest.mark.parametrize("positivo", [
    "Microsoft Excel", "MS Excel", "Excel spreadsheet", "Excel VBA",
    "Excel, PowerPoint", "Microsoft Office with Excel",
])
def test_excel_richiede_prodotto_o_contesto_office(positivo):
    assert "excel" in TechMatcher().extract(positivo)


def test_catalogo_v1_prodotti_alias_ed_esclusioni():
    matcher = TechMatcher()
    assert len(CATALOGO) == 173
    testo = (
        "MS Office, MS-Office, Microsoft Office Suite, MS Word, Microsoft PowerPoint, "
        "Outlook email, Windows Server, Microsoft Windows, Active Directory, Azure DevOps, "
        "Google Workspace, Google Sheets, Google Analytics, Photoshop, Illustrator, Canva, "
        "Claude Code, Zoom Meetings, Cursor IDE, Microsoft Azure, MS Excel"
    )
    assert set(matcher.extract(testo)) == {
        "microsoft-office", "microsoft-word", "powerpoint", "microsoft-outlook",
        "windows-server", "microsoft-windows", "active-directory", "azure-devops",
        "google-workspace", "google-sheets", "google-analytics", "adobe-photoshop",
        "adobe-illustrator", "canva", "claude-code", "zoom", "cursor", "azure", "excel",
    }
    esclusi = (
        "CRM ERP HACCP HVAC Scrum REST ISO ITIL Microsoft Google Sony iPhone CAD POS "
        "EMR EHR BIM VPN DNS TCP/IP NoSQL XML JSON PLC CNC LinkedIn Instagram TikTok "
        "Facebook YouTube Office Windows net"
    )
    assert matcher.extract(esclusi) == []
    assert matcher.extract(".NET") == ["dotnet"]
    assert matcher.extract("Word Outlook Windows Zoom Cursor Teams Excel") == []
    assert matcher.extract("word processing with Python") == ["python"]


@pytest.mark.parametrize(("slug", "testo"), [
    ("azure", "Multi-cloud environments (AWS, Azure, GCP)"),
    ("java", "Strong hands-on expertise in Go and/or Java"),
    ("docker", "Hands-on experience with Docker and Kubernetes"),
    ("react", "TypeScript, React, and LLM provider APIs"),
    ("git", "Experience with Git and modern source-control workflows"),
    ("workday", "Coordinate implementation of Workday platform"),
    ("tableau", "BI tools such as Tableau, Power BI"),
    ("slack", "Technology tools such as Slack and Google Workspace"),
    ("stripe", "About Stripe Stripe is a financial infrastructure platform"),
])
def test_recall_fase2_su_contesti_reali(slug, testo):
    assert slug in TechMatcher().extract(testo)


@pytest.mark.parametrize(("slug", "testo"), [
    ("workday", "up to the duration of a workday"),
    ("react", "ability to react fast and efficiently"),
    ("tableau", "Tableau de service"),
    ("slack", "Slack off"),
    ("azure", "azure sky"),
    ("java", "cup of Java"),
])
def test_recall_fase2_non_riapre_falsi_positivi(slug, testo):
    assert slug not in TechMatcher().extract(testo)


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
    assert metriche["pattern_case_sensitive"] == 9
    assert metriche["frozenset_voci"] == len(CATALOGO)
    assert metriche["frozenset_shallow_bytes"] < 2 * 1024 * 1024
