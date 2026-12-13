"""Il canarino: il controllo grezzo sul company shadow (13/12/2026).

Una riga sola, senza duplicare le soglie della sentinella (26h di
freschezza, 2% di calo volumi): qui il controllo giornaliero piu' basso —
il dataset pubblicato non e' vuoto. Report assente/illeggibile: nota (la
freschezza urlata e' della sentinella), golden total assente o zero:
allarme.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path


def _carica():
    percorso = Path(__file__).resolve().parents[1] / "deploy" / "canarino.py"
    spec = importlib.util.spec_from_file_location("canarino_deploy", percorso)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def test_golden_zero_o_assente_allarme(tmp_path, monkeypatch):
    canarino = _carica()
    report = tmp_path / "company-shadow-report.json"
    monkeypatch.setattr(canarino, "REPORT_SHADOW", report)

    report.write_text(json.dumps({"golden": {"total": 0}}))
    canarino.check_company_shadow()
    assert any("company shadow" in a for a in canarino.ALLARMI)

    canarino.ALLARMI.clear()
    report.write_text(json.dumps({"golden": {}}))
    canarino.check_company_shadow()
    assert any("company shadow" in a for a in canarino.ALLARMI)


def test_report_sano_zitto(tmp_path, monkeypatch):
    canarino = _carica()
    report = tmp_path / "company-shadow-report.json"
    monkeypatch.setattr(canarino, "REPORT_SHADOW", report)
    report.write_text(json.dumps({"golden": {"total": 222738}}))
    canarino.check_company_shadow()
    assert canarino.ALLARMI == []


def test_report_mancante_o_rotto_nota_non_allarme(tmp_path, monkeypatch):
    canarino = _carica()
    report = tmp_path / "company-shadow-report.json"
    monkeypatch.setattr(canarino, "REPORT_SHADOW", report)

    canarino.check_company_shadow()
    assert canarino.ALLARMI == []
    assert len(canarino.NOTE) == 1

    canarino.NOTE.clear()
    report.write_text("{rotto")
    canarino.check_company_shadow()
    assert canarino.ALLARMI == []
    assert len(canarino.NOTE) == 1
