from contextlib import contextmanager

import pytest

from nivult.api_clienti import opensearch_sync, vivo
from nivult.api_clienti.vivo import _riga_export
from nivult.ats import esporta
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
    assert filtra_tecnologie([
        "Python", "Snowflake Data Cloud", "GCP", "Segreto"], proiezione) == [
            "Python", "Snowflake"]
    assert filtra_skills(["Python", "Reggio Emilia"], proiezione) == ["Python"]


def test_carica_proiezione_accetta_tecnologia_presente_solo_nel_db():
    class Conn:
        def execute(self, sql, params=None):
            if "technology_catalog" in sql:
                return [("notion", "Notion", "Notion AI")]
            return [("skill_python", "Python", "Python", "python")]

    proiezione = carica_proiezione(Conn())
    assert filtra_tecnologie(["Notion AI", "Python"], proiezione) == ["Notion"]


def test_fallback_statico_esclude_tecnologia_non_pubblicata(monkeypatch):
    from nivult.ats import tech_projection

    class Conn:
        def execute(self, sql, params=None):
            return []

    monkeypatch.setattr(tech_projection, "CATALOGO", (
        Technology("visible", "Visible"),
        Technology("hidden", "Hidden", published=False),
    ))
    monkeypatch.setattr(tech_projection, "_STATICA", None)
    proiezione = carica_proiezione(Conn())
    assert filtra_tecnologie(["Visible", "Hidden"], proiezione) == ["Visible"]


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
    assert filtra_tecnologie(["Reggio Emilia", "GCP"], proiezione) == ["Reggio Emilia"]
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


def _jt():
    return esporta.SorgenteTecnologie(
        "job_technologies", canonici_pubblicati=frozenset({".NET", "GCP", "Solo DB"}))


def test_jt_non_riapplica_whitelist_a_gcp_dotnet_e_voci_solo_db(monkeypatch):
    r = _row(site_domain=None)
    r[30] = ["GCP", ".NET", "Solo DB"]
    monkeypatch.setattr(vivo, "_proiezione", lambda: None)
    bulk = _riga_attiva(r, {}, technology_source="job_technologies")
    live_row = {**_live(r), "technology_source": "job_technologies"}
    live = _riga_export(live_row)
    assert bulk["technologies"] == ["GCP", ".NET", "Solo DB"]
    assert live["technologies"] == bulk["technologies"]


def test_select_jt_esclude_pending_ordina_deduplica_e_mantiene_r30():
    select = esporta.select_tecnologie(esporta._ATTIVE_SELECT, _jt())
    delta = esporta.select_tecnologie(esporta._ATTIVE_SELECT_DELTA, _jt())
    for sql in (select, delta, vivo._colonne(_jt())):
        assert "array_agg(DISTINCT c.canonical_name ORDER BY c.canonical_name)" in sql
        assert "c.status = 'published'" in sql
        assert "LEFT JOIN tecnologie_v1 t" not in sql
        assert "LEFT JOIN LATERAL" in sql
    assert "t.tecnologie, sf.sintesi" in select
    r = _row()
    r[30] = [".NET", "GCP", ".NET"]
    assert _riga_attiva(r, {}, technology_source="job_technologies")["technologies"] == r[30]


class _Result:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _ReadinessConn:
    def __init__(self, schema, stato=None):
        self.schema = schema
        self.stato = stato
        self.calls = 0

    def execute(self, _sql):
        self.calls += 1
        if self.calls == 1:
            return _Result(self.schema)
        return _Result(self.stato)


@pytest.mark.parametrize(("schema", "stato", "motivo"), [
    ((None, None), None, "schema JT assente"),
    (("job_technologies", "technology_catalog"), (0, 0, []), "senza voci published"),
    (("job_technologies", "technology_catalog"), (1, 0, ["GCP"]), "job_technologies vuota"),
])
def test_readiness_fallback_globale_legacy_con_motivo(schema, stato, motivo, caplog):
    sorgente = esporta.sorgente_tecnologie(_ReadinessConn(schema, stato))
    assert sorgente.nome == "tecnologie_v1"
    assert motivo in sorgente.motivo_fallback
    assert "fallback globale" in caplog.text


def test_readiness_pronta_usa_solo_canonici_published():
    conn = _ReadinessConn(
        ("job_technologies", "technology_catalog"), (2, 3, ["GCP", ".NET"]))
    sorgente = esporta.sorgente_tecnologie(conn)
    assert sorgente.job_technologies
    assert sorgente.canonici_pubblicati == frozenset({"GCP", ".NET"})
    assert conn.calls == 2


def test_readiness_non_converte_errori_in_fallback():
    class Conn:
        def execute(self, _sql):
            raise RuntimeError("readiness fallita")

    with pytest.raises(RuntimeError, match="readiness fallita"):
        esporta.sorgente_tecnologie(Conn())


def test_filtro_e_ricerca_jt_traducono_slug_e_canonical_senza_statica():
    where, params = vivo._dove(
        {"technology": "gcp,.NET,Solo DB"}, technology_source="job_technologies")
    assert params["technology"] == ["gcp", ".net", "solo db"]
    assert "lower(cf.public_slug) = ANY" in where
    assert "lower(cf.canonical_name) = ANY" in where
    assert "tecnologie_ricerca" not in where
    where, params = vivo._dove(
        {"_demo_wave3": True, "q": "solo db"}, technology_source="job_technologies")
    assert "job_technologies tq" in where
    assert "technology_catalog cq" in where
    assert "tecnologie_v1 tq" not in where
    assert params["q_testo"] == "%solo db%"


def test_opensearch_eredita_select_jt_da_vivo(monkeypatch):
    captured = {}

    class Conn:
        def execute(self, sql, params):
            captured["sql"] = sql
            captured["params"] = params
            return self

        def fetchall(self):
            return []

    @contextmanager
    def conn():
        yield Conn()

    monkeypatch.setattr(vivo, "_conn", conn)
    monkeypatch.setattr(vivo, "_sorgente", _jt)
    assert opensearch_sync._righe(ids=["00000000-0000-0000-0000-000000000001"]) == []
    assert captured["sql"].startswith(f"SELECT {vivo._colonne(_jt())} WHERE ")
    assert "j.id = ANY(%(ids)s::uuid[])" in captured["sql"]
    assert "job_technologies jt" in captured["sql"]
    assert "LEFT JOIN tecnologie_v1 t" not in captured["sql"]
