import gzip
import importlib.util
import json
from pathlib import Path

import duckdb
import pytest

from nivult.api_clienti.aggiorna import costruisci
from nivult.ats import esporta
from nivult.ats.export_quality import (
    InvariantError,
    _guardrail_coverage,
    _integrita_file,
    aggiorna_indice,
    indice_nuovo,
    scrivi_indice,
    verifica_export,
)

_spec = importlib.util.spec_from_file_location(
    "wp13_fixture", Path(__file__).with_name("test_wp13_shadow_cutover.py")
)
wp13 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wp13)


class _Connection:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, *args, **kwargs):
        pass


def _jobs(legacy):
    rows = []
    for tenant in legacy:
        for index in range(tenant["active_jobs"]):
            rows.append(wp13._job(f"{tenant['company_slug']}-{index}", tenant))
    return rows


def _write_generation(tmp_path, with_index):
    legacy = wp13._legacy_rows()
    jobs = _jobs(legacy)
    jobs_name = "offerte-attive-2026-12-07-abcdef123456.jsonl.gz"
    companies_name = "aziende-segnali-2026-12-07-abcdef123456.jsonl.gz"
    wp13._write_jsonl(tmp_path / jobs_name, jobs)
    wp13._write_jsonl(tmp_path / companies_name, legacy)
    files = {"jobs": jobs_name, "companies": companies_name}
    if with_index:
        indice = indice_nuovo()
        for row in jobs:
            aggiorna_indice(indice, row)
        index_name = jobs_name + ".indice.json.gz"
        scrivi_indice(str(tmp_path / index_name), indice)
        files["job_index"] = index_name
    manifest = {
        "state": "ready", "date": "2026-12-07", "rows": len(jobs),
        "companies_rows": len(legacy),
        "coverage_aziende": {"country": 100.0, "domain": 0.0, "website": 0.0},
        "coverage": {
            "technologies": 0.0, "country": 0.0, "salary_estimate": 0.0,
            "remote": 0.0, "seniority": 0.0,
        },
        "technology_source": "job_technologies", "has_catalog": False,
        "catalog_count": 0, "files": files,
        "job_integrity": _integrita_file(str(tmp_path / jobs_name)),
    }
    (tmp_path / "manifest-ultimo.json").write_text(json.dumps(manifest))
    return jobs_name, jobs


def test_midnight_uses_frozen_run_date_and_real_index_path(monkeypatch, tmp_path):
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))
    monkeypatch.setattr(esporta, "RUN_DATE", "2026-12-07")
    monkeypatch.setattr(esporta, "RUN_ID", "abcdef123456")
    monkeypatch.setattr(esporta.psycopg, "connect", lambda *args, **kwargs: _Connection())
    monkeypatch.setattr(
        esporta, "_blocchi_keyset",
        lambda *args, **kwargs: [[object()]] if kwargs.get("chiave") == "j.id" else [],
    )
    monkeypatch.setattr(esporta, "_benchmark", lambda _conn: {})
    monkeypatch.setattr(esporta, "sorgente_tecnologie", lambda _conn:
                        esporta.SorgenteTecnologie("tecnologie_v1", "schema JT assente"))
    monkeypatch.setattr(esporta, "carica_proiezione_sicura", lambda _conn: None)
    monkeypatch.setattr(esporta, "_riga_attiva", lambda *_args, **_kwargs: {
        "country": "IT", "ats": "greenhouse", "company_slug": "acme", "first_seen": None,
        "has_salary": False, "description": "", "salary_text": None,
    })
    monkeypatch.setattr(esporta, "valida_job_sample", lambda *_args: None)
    monkeypatch.setattr(esporta, "_vetrina_merge", lambda _campi: None)
    n, index_path = esporta.attive("test", campione=1, return_index=True)
    assert n == 1
    assert "2026-12-07" in index_path
    monkeypatch.setattr(esporta.dt, "date", type(
        "Date", (), {"today": staticmethod(lambda: esporta.dt.date(2026, 12, 8))}))
    assert esporta.aziende("test", indice_path=index_path) == 1
    companies = list(tmp_path.glob("aziende-segnali-2026-12-07-abcdef123456.jsonl.gz"))
    assert companies
    manifest = json.loads((tmp_path / "manifest-campione.json").read_text())
    assert manifest["date"] == "2026-12-07"
    assert manifest["job_index"].endswith("2026-12-07-abcdef123456.jsonl.gz.indice.json.gz")


def test_companies_only_reuses_ready_index_and_publishes_all_tables(monkeypatch, tmp_path):
    _run_companies_only(monkeypatch, tmp_path, with_index=True)


def test_companies_only_streams_jobs_when_index_missing(monkeypatch, tmp_path):
    _run_companies_only(monkeypatch, tmp_path, with_index=False)


def _run_companies_only(monkeypatch, tmp_path, with_index, prepared=False):
    if prepared:
        manifest = json.loads((tmp_path / "manifest-ultimo.json").read_text())
        jobs_name = manifest["files"]["jobs"]
    else:
        jobs_name, _ = _write_generation(tmp_path, with_index)
    jobs_before = (tmp_path / jobs_name).read_bytes()
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))
    monkeypatch.setattr(esporta, "RUN_DATE", "2026-12-08")
    monkeypatch.setattr(esporta, "RUN_ID", "fedcba654321")
    monkeypatch.setattr(esporta.psycopg, "connect", lambda *args, **kwargs: _Connection())
    monkeypatch.setattr(esporta, "_blocchi_keyset", lambda *args, **kwargs: [])
    monkeypatch.setattr(esporta, "_vetrina_merge", lambda _campi: None)
    projection = wp13._projection(
        tmp_path / "aziende-segnali-2026-12-07-abcdef123456.jsonl.gz")
    def fake_projection(_dsn):
        wp13._write_jsonl(
            Path(esporta.CARTELLA) / "golden.jsonl.gz", projection["golden"])
        wp13._write_jsonl(
            Path(esporta.CARTELLA) / "aliases.jsonl.gz", projection["aliases"])
        return ({"golden_companies": "golden.jsonl.gz", "aliases": "aliases.jsonl.gz"},
                projection["summary"], projection["coverage_shadow"], set())
    monkeypatch.setattr(esporta, "proiezione_shadow", fake_projection)

    assert esporta.companies_only("test") == 6
    assert (tmp_path / jobs_name).read_bytes() == jobs_before
    manifest = json.loads((tmp_path / "manifest-ultimo.json").read_text())
    assert manifest["files"]["jobs"] == jobs_name
    # chiavi nuove additive: coverage_shadow/companies_rows restano, e le righe
    # golden pubblicate sono quelle della proiezione, senza campi nuovi
    assert manifest["companies_total"] == len(projection["golden"])
    assert 0 < manifest["companies_hiring"] <= manifest["companies_total"]
    assert set(manifest["coverage_shadow_hiring"]) == set(manifest["coverage_shadow"])
    assert manifest["coverage_shadow"] == projection["coverage_shadow"]
    assert "hiring" not in manifest["legacy_vs_shadow"]
    with gzip.open(tmp_path / manifest["files"]["golden_companies"], "rt") as g:
        pubblicate = [json.loads(r) for r in g]
    assert pubblicate == json.loads(json.dumps(projection["golden"], default=str))
    assert "job_index" in manifest["files"]
    assert (tmp_path / manifest["files"]["job_index"]).is_file()
    db = tmp_path / "api.duckdb"
    costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    with duckdb.connect(str(db), read_only=True) as con:
        row = con.execute(
            "SELECT ats,company_slug,raw FROM aziende_golden WHERE ats='workday' AND company_slug='acme-a'"
        ).fetchone()
        golden = json.loads(row[2])
        assert golden["golden_id"] == wp13.GOLDEN
        assert golden["open_jobs_count"] == golden["active_jobs"] == 4
        alias = con.execute(
            "SELECT target_company_slug,golden_id FROM aziende_aliases "
            "WHERE ats='workday' AND company_slug='acme-old'"
        ).fetchone()
        assert alias == ("acme-a", wp13.GOLDEN)
        secondary = con.execute(
            "SELECT target_ats,target_company_slug,golden_id FROM aziende_aliases "
            "WHERE ats='greenhouse' AND company_slug='acme-b'"
        ).fetchone()
        assert secondary == ("workday", "acme-a", wp13.GOLDEN)
        quarantine = con.execute(
            "SELECT golden_id FROM aziende_aliases WHERE company_slug='quarantine-a'"
        ).fetchone()[0]
        assert quarantine is None
        coverage = con.execute(
            "SELECT valore FROM copertura_shadow WHERE chiave='az:golden_id'"
        ).fetchone()[0]
        assert coverage == 25.0
    return jobs_name, manifest


def test_full_still_requires_live_jt_catalog(tmp_path):
    jobs_name, _ = _write_generation(tmp_path, with_index=True)
    companies_name = "aziende-segnali-2026-12-07-abcdef123456.jsonl.gz"
    with pytest.raises(InvariantError, match="catalogo published mancante"):
        verifica_export(str(tmp_path / jobs_name), str(tmp_path / companies_name),
                        technology_source="job_technologies", mode="full")


def test_companies_only_preserves_jobs_metadata_without_live_catalog(monkeypatch, tmp_path):
    jobs_name, _ = _run_companies_only(monkeypatch, tmp_path, with_index=True)
    manifest = json.loads((tmp_path / "manifest-ultimo.json").read_text())
    assert manifest["publish_mode"] == "companies_only"
    assert manifest["technology_source"] == "job_technologies"
    assert manifest["has_catalog"] is False
    assert manifest["job_integrity"] == _integrita_file(str(tmp_path / jobs_name))
    assert manifest["invariants"]["unknown_catalog_technologies"] == "skipped"


@pytest.mark.parametrize("failure", ["tampered", "not_ready"])
def test_companies_only_rejects_invalid_reused_artifact(monkeypatch, tmp_path, failure):
    jobs_name, _ = _write_generation(tmp_path, with_index=True)
    if failure == "tampered":
        with (tmp_path / jobs_name).open("ab") as output:
            output.write(b"alterato")
    else:
        path = tmp_path / "manifest-ultimo.json"
        manifest = json.loads(path.read_text())
        manifest["state"] = "publishing"
        path.write_text(json.dumps(manifest))
    with pytest.raises(InvariantError):
        _run_companies_only(monkeypatch, tmp_path, with_index=True, prepared=True)


def _coverage_manifest(tmp_path, current):
    previous = {
        "state": "ready", "date": "2026-12-07",
        "coverage": {"technologies": 90.0, "country": 95.0, "salary_estimate": 30.0,
                     "remote": 80.0, "seniority": 85.0},
        "coverage_aziende": {"domain": 80.0, "website": 70.0},
    }
    (tmp_path / "manifest-ultimo.json").write_text(json.dumps(previous))
    manifest = json.loads(json.dumps(previous))
    manifest["coverage_aziende"]["domain"] = current
    return manifest


def test_domain_rebaseline_not_implicit(tmp_path):
    with pytest.raises(InvariantError, match="calo oltre 4.0pp"):
        _guardrail_coverage(str(tmp_path), "manifest-ultimo.json",
                            _coverage_manifest(tmp_path, 73.9))


def test_domain_rebaseline_is_audited(tmp_path):
    manifest = _coverage_manifest(tmp_path, 73.9)
    _guardrail_coverage(str(tmp_path), "manifest-ultimo.json", manifest,
                        ["domain"], "WP 1.2 ATS platform denylist")
    assert manifest["coverage_rebaseline"] == [{
        "field": "coverage_aziende.domain", "previous": 80.0, "current": 73.9,
        "floor": 65.0, "reason": "WP 1.2 ATS platform denylist",
    }]


def test_domain_rebaseline_absolute_floor(tmp_path):
    with pytest.raises(InvariantError, match="sotto floor"):
        _guardrail_coverage(str(tmp_path), "manifest-ultimo.json",
                            _coverage_manifest(tmp_path, 50.0),
                            ["domain"], "test floor")
