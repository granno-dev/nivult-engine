import pytest

from nivult.api_clienti import vivo
from nivult.api_clienti.vivo import _riga_export
from nivult.ats.backfill_wave3b import _golden
from nivult.ats.esporta import _riga_attiva
from nivult.ats.pii import sanitize_record
from nivult.ats.tech_candidates import Candidate, evaluate_candidate, evaluate_cycle
from nivult.ats.tech_matcher import CATALOGO, TechMatcher, Technology
from nivult.ats.tech_projection import (
    carica_proiezione,
    filtra_skills,
    filtra_tecnologie,
    normalizza_filtro_tecnologie,
    statica,
)
from test_esporta_v2 import _row
from test_wave3a_projection import _live


@pytest.fixture(autouse=True)
def nessun_benchmark(monkeypatch):
    monkeypatch.setattr(vivo, "_bench_stipendi", dict)


def _candidato(nome="Notion", aziende=5, frasi=None):
    return Candidate(
        nome, aziende,
        tuple(frasi or [
            "We use Notion as our SaaS documentation platform",
            "Experience with Notion API and software automation",
            "Our tech stack includes Notion and other cloud software",
        ]), official_url=f"https://{nome.lower()}.example")


def test_saas_nome_comune_ha_un_percorso_automatico_pulito():
    for nome in ("Notion", "Linear", "Cursor", "Loom", "Slack", "Zoom", "Teams",
                 "Excel", "Sage", "Prisma", "Make", "Helm"):
        risultato = evaluate_candidate(_candidato(nome))
        assert risultato.accepted, (nome, risultato)
        assert risultato.common_word
    assert Technology("ray", "Ray").published


def test_candidati_rifiutati_fail_closed_e_cap_40():
    assert not evaluate_candidate(_candidato("Go", aziende=4)).accepted
    assert not evaluate_candidate(_candidato("Reggio Emilia", frasi=[
        "Reggio Emilia office", "Reggio Emilia city", "Reggio Emilia location"])).accepted
    assert not evaluate_candidate(_candidato("Spark", frasi=[
        "Spark joy", "Spark joy again", "Spark joy every day"])).accepted
    ciclo = evaluate_cycle([_candidato(f"Tech{i}", aziende=100) for i in range(45)])
    assert len(ciclo) == 40


def test_golden_blocca_reggio_emilia_e_conserva_omonimi_curati():
    assert not _golden(TechMatcher([Technology("reggio-emilia", "Reggio Emilia")]),
                       "reggio-emilia", 1).passed
    assert _golden(TechMatcher(CATALOGO), "snowflake", 1).passed


def test_proiezione_statica_elimina_valori_legacy_non_pubblicati():
    assert filtra_tecnologie(["Reggio Emilia", "Python", "Snowflake"]) == [
        "Python", "Snowflake"]
    assert filtra_skills([
        "Reggio Emilia", "Python", "develop software prototypes", "Kubernetes"]) == [
            "python", "kubernetes"]
    assert "reggio emilia" not in statica().technologies
    assert "reggio emilia" not in statica().skills


def test_carica_proiezione_usa_solo_pubblicati_e_alias():
    class Conn:
        def execute(self, sql, params=None):
            if "technology_catalog" in sql:
                return [("python", "Python", "Python"),
                        ("snowflake", "Snowflake", "Snowflake Data Cloud")]
            return [("skill_python", "Python", "Python", "python")]

    proiezione = carica_proiezione(Conn())
    assert filtra_tecnologie(["Snowflake Data Cloud", "Segreto"], proiezione) == [
        "Snowflake"]
    assert filtra_skills(["Python", "Reggio Emilia"], proiezione) == ["Python"]


def test_catalogo_vuoto_preserva_tecnologie_statiche_in_export():
    class Conn:
        def execute(self, sql, params=None):
            return []

    r = _row()
    r[30] = ["SAP", "Salesforce", "Workday", "Reggio Emilia"]
    record = _riga_attiva(r, {}, carica_proiezione(Conn()))

    assert record["technologies"] == ["SAP", "Salesforce", "Workday"]


def test_skill_catalog_vuoto_usa_fallback_conservativo():
    class Conn:
        def execute(self, sql, params=None):
            if "technology_catalog" in sql:
                return [("rumore", "Reggio Emilia", "Reggio Emilia")]
            return []

    proiezione = carica_proiezione(Conn())
    assert filtra_tecnologie(["Reggio Emilia", "GCP"], proiezione) == ["GCP"]
    assert filtra_skills([
        "Python", "Stakeholder Management", "Reggio Emilia", "<b>Java</b>",
        "12345", "$1.2m robot", "x" * 61,
    ], proiezione) == ["python", "Stakeholder Management"]


def test_serializer_e_filtro_condividono_whitelist_e_alias():
    record = sanitize_record({"technologies": [
        "Google Cloud Platform", "Microsoft Power BI", "Reggio Emilia", "CRM"]})
    assert record["technologies"] == ["GCP", "Power BI"]
    assert normalizza_filtro_tecnologie("Google Cloud,SAP S/4HANA") == ("GCP,SAP", True)
    assert normalizza_filtro_tecnologie("reggio emilia") == (None, False)


def test_riga_legacy_sporca_non_esce_da_bulk_ne_api_live(monkeypatch):
    r = _row(site_domain=None)
    r[12] = ["Reggio Emilia", "Python", "develop software prototypes"]
    r[30] = ["Reggio Emilia", "Snowflake"]
    monkeypatch.setattr(vivo, "_proiezione", lambda: None)
    bulk = _riga_attiva(r, {})
    live = _riga_export(_live(r))
    for record in (bulk, live):
        assert "Reggio Emilia" not in record["skills"]
        assert "Reggio Emilia" not in record["technologies"]
        assert record["skills"] == ["python"]
        assert record["technologies"] == ["Snowflake"]
