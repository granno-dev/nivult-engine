import json

from nivult.ats.backfill_wave3c import golden_wave3c
from nivult.ats.esporta import _riga_attiva
from nivult.ats.fx import valuta_benchmark
from test_esporta_v2 import _row


def test_lookup_benchmark_sempre_per_valuta():
    row = _row()
    bench = {
        ("US", "USD", "Data & Analytics", "mid"): (
            "USD", 40000, 50000, 60000, 20),
        ("US", "EUR", "Data & Analytics", "mid"): (
            "EUR", 30000, 35000, 40000, 20),
    }
    record = _riga_attiva(row, bench)
    assert record["salary_estimate_currency"] == "USD"
    assert record["salary_estimate_median"] == 50000


def test_nessuna_stima_se_esiste_un_estremo_osservato():
    record = _riga_attiva(_row(salary_max=90000), {})
    assert record["has_salary"] is True
    assert "salary_is_estimate" not in record


def test_valuta_benchmark_e_golden_completo():
    assert valuta_benchmark("US") == "USD"
    assert valuta_benchmark("IT") == "EUR"
    assert valuta_benchmark("ZZ") is None
    assert golden_wave3c()["passed"] is True


def test_manifesto_licenze_dichiara_lingua_apache_non_mit():
    with open("vetrina/licenses.json") as handle:
        payload = json.load(handle)
    lingua = next(s for s in payload["sources"] if "lingua-language-detector" in s["name"])
    assert lingua["license"] == "Apache-2.0"
    assert len(payload["sources"]) == 10
    assert any("European Central Bank" in s["name"] for s in payload["sources"])
