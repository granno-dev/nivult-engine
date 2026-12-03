import copy
import json
import socket

import pytest

from nivult.ats.fx import (
    FALLBACK_MANIFEST,
    FXManifestError,
    carica_manifest,
    conversione,
    converti,
    converti_o_none,
    manifest_offline,
    verifica_manifest,
)
from nivult.ats.salari import da_base_salary, estrai, parse_stringa, parse_testo


@pytest.mark.parametrize(
    ("prefix", "currency"),
    [("C$", "CAD"), ("A$", "AUD"), ("R$", "BRL"), ("MX$", "MXN"),
     ("NZ$", "NZD"), ("S$", "SGD"), ("HK$", "HKD")],
)
def test_prefissi_dollaro_non_sono_usd(prefix, currency):
    result = parse_stringa(f"{prefix}10,000 - {prefix}12,000 monthly")
    assert result == (10000, 12000, currency, "month")
    assert result[2] != "USD"


def test_iso_precede_dollaro_generico_e_importi_originali_restano_invariati():
    result = parse_stringa("CAD $60k CAD yearly")
    assert result == (60000, 60000, "CAD", "year")
    assert result[:2] != (60000 / 1.47, 60000 / 1.47)
    assert parse_testo("Salary CAD $60k CAD annually", "CA")[:4] == result


@pytest.mark.parametrize(
    ("country", "currency"),
    [("US", "USD"), ("CA", "CAD"), ("AU", "AUD"), ("NZ", "NZD"),
     ("SG", "SGD"), ("HK", "HKD"), ("MX", "MXN"), ("BR", "BRL")],
)
def test_dollaro_generico_risolto_dal_paese(country, currency):
    assert parse_stringa("$60k", country) == (60000, 60000, currency, None)


def test_dollaro_generico_ambiguo_e_valute_multiple_sono_null():
    assert parse_stringa("$60k yearly") is None
    assert parse_stringa("$60k yearly", "IT") is None
    assert parse_stringa("USD 60k CAD yearly") is None
    assert da_base_salary({
        "currency": "$", "value": {"minValue": 60000, "unitText": "YEAR"},
    }, None) is None


@pytest.mark.parametrize(
    ("text", "currency"),
    [("EUR 50,000 yearly", "EUR"), ("£50k yearly", "GBP"),
     ("CHF 60,000 yearly", "CHF"), ("USD 60,000 yearly", "USD"),
     ("ZAR 50,000 monthly", "ZAR")],
)
def test_simboli_e_iso4217(text, currency):
    result = parse_stringa(text)
    assert result[2] == currency
    assert result[3] == ("year" if currency != "ZAR" else "month")
    assert result[0] <= result[1]
    assert parse_stringa("ZZZ 50,000 yearly") is None


@pytest.mark.parametrize(
    ("text", "amount", "period"),
    [("USD 25 hourly", 25, "hour"), ("USD 200 daily", 200, "day"),
     ("USD 1,500 weekly", 1500, "week"), ("USD 5,000 monthly", 5000, "month"),
     ("USD 60,000 yearly", 60000, "year")],
)
def test_periodi_normalizzati(text, amount, period):
    assert parse_stringa(text) == (amount, amount, "USD", period)
    unit = {"hour": "HOURLY", "day": "DAILY", "week": "WEEKLY",
            "month": "MONTHLY", "year": "YEARLY"}[period]
    assert da_base_salary({
        "currency": "USD", "value": {"minValue": amount, "unitText": unit},
    }, "US") == (amount, amount, "USD", period)


def test_min_maggiore_di_max_viene_rifiutato_ovunque():
    assert parse_stringa("USD 70,000 - USD 60,000 yearly") is None
    assert da_base_salary({
        "currency": "USD",
        "value": {"minValue": 70000, "maxValue": 60000, "unitText": "YEAR"},
    }, "US") is None
    assert estrai({"salaryRange": {
        "min": 70000, "max": 60000, "currency": "USD", "interval": "yearly",
    }}, "US") is None
    assert parse_testo("Salary USD 70,000 - USD 60,000 per year", "US") is None
    assert estrai({"salaryRange": {
        "min": 1951000, "max": 2500, "currency": "USD", "interval": "yearly",
    }}, "US") is None


def test_migliaia_puntate_non_diventano_milioni_e_valuta_e_obbligatoria():
    assert parse_stringa("$1.951-$2.500/Week", "US") == (1951, 2500, "USD", "week")
    assert da_base_salary({
        "currency": "USD",
        "value": {"minValue": "1.951", "maxValue": "2.500", "unitText": "WEEK"},
    }, "US") == (1951, 2500, "USD", "week")
    assert parse_stringa("EUR 40.000 yearly") == (40000, 40000, "EUR", "year")
    assert da_base_salary({
        "value": {"minValue": 1951, "maxValue": 2500, "unitText": "WEEK"},
    }, None) is None


def test_base_salary_usa_paese_e_preserva_valuta_originale():
    assert da_base_salary({
        "currency": "$",
        "value": {"minValue": 60000, "maxValue": 70000, "unitText": "YEARLY"},
    }, "CA") == (60000, 70000, "CAD", "year")
    assert da_base_salary({"value": "C$60k yearly"}, None) == (
        60000, 60000, "CAD", "year")


@pytest.mark.parametrize(
    ("text", "expected"),
    [("JPY 1,500 hourly", (1500, 1500, "JPY", "hour")),
     ("USD 20 hourly", (20, 20, "USD", "hour")),
     ("JPY 20 hourly", None), ("USD 50,000 hourly", None),
     ("USD 1,000 yearly", None)],
)
def test_plausibilita_dipende_da_valuta_e_periodo(text, expected):
    assert parse_stringa(text) == expected
    dal_testo = parse_testo(f"Salary {text}")
    assert (dal_testo[:4] if dal_testo else None) == expected


def test_manifest_offline_versionato_fonte_data_checksum_e_copia_indipendente():
    manifest = carica_manifest()
    assert manifest["manifest_version"] == 1
    assert manifest["version"]
    assert manifest["date"] == "2026-11-29"
    assert manifest["source"]
    assert len(manifest["checksum"]) == 64
    assert manifest["fallback"] is True
    assert verifica_manifest(manifest)["rates"] == manifest["rates"]
    manifest["rates"]["USD"] = 999
    assert manifest_offline()["rates"]["USD"] == FALLBACK_MANIFEST["rates"]["USD"]


def test_manifest_locale_valido_e_checksum_errato_fa_fallback(tmp_path):
    valid = manifest_offline()
    path = tmp_path / "fx.json"
    path.write_text(json.dumps(valid), encoding="utf-8")
    loaded = carica_manifest(path)
    assert loaded["fallback"] is False
    assert loaded["checksum"] == valid["checksum"]

    corrupted = copy.deepcopy(valid)
    corrupted["rates"]["USD"] = 999
    path.write_text(json.dumps(corrupted), encoding="utf-8")
    assert carica_manifest(path)["fallback"] is True
    with pytest.raises(FXManifestError, match="checksum"):
        verifica_manifest(corrupted)
    assert carica_manifest(tmp_path / "missing.json")["fallback"] is True


def test_conversione_offline_conserva_originale_e_non_apre_socket(monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("il worker FX non deve usare la rete")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "socket", no_network)
    result = conversione(108, "USD", "EUR")
    assert result.importo_originale == 108
    assert result.valuta_originale == "USD"
    assert result.valuta_destinazione == "EUR"
    assert result.importo_convertito == pytest.approx(100)
    assert result.data and result.fonte and result.versione
    assert result.fallback is True
    assert converti(100, "EUR", "USD") == pytest.approx(108)
    assert parse_stringa("C$10,000 monthly") == (10000, 10000, "CAD", "month")


def test_valuta_non_coperta_bce_resta_null_e_preserva_originale():
    assert converti_o_none(1000, "AFN", "EUR") is None
    result = conversione(108, "USD", "EUR")
    assert result.importo_originale == 108
    assert result.valuta_originale == "USD"
    assert "European Central Bank" in manifest_offline()["source"]
