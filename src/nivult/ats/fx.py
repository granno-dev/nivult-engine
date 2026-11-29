"""Cambi valuta offline, con manifest verificabile e fallback incorporato.

Il modulo non scarica dati: un eventuale manifest aggiornato viene letto da
un file locale, mentre il fallback qui sotto rende i worker riproducibili e
indipendenti dalla rete. I tassi sono espressi come unita' di valuta per EUR.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

MANIFEST_VERSION = 1

# ISO 4217 alfabetici attivi. Servono a non accettare tre lettere qualunque
# come valuta; non implicano che esista un tasso nel fallback offline.
ISO4217 = frozenset({
    "AED", "AFN", "ALL", "AMD", "AOA", "ARS", "AUD", "AWG", "AZN",
    "BAM", "BBD", "BDT", "BGN", "BHD", "BIF", "BMD", "BND", "BOB", "BOV",
    "BRL", "BSD", "BTN", "BWP", "BYN", "BZD", "CAD", "CDF", "CHE", "CHF",
    "CHW", "CLF", "CLP", "CNY", "COP", "COU", "CRC", "CUP", "CVE", "CZK",
    "DJF", "DKK", "DOP", "DZD", "EGP", "ERN", "ETB", "EUR", "FJD", "FKP",
    "GBP", "GEL", "GHS", "GIP", "GMD", "GNF", "GTQ", "GYD", "HKD", "HNL",
    "HTG", "HUF", "IDR", "ILS", "INR", "IQD", "IRR", "ISK", "JMD", "JOD",
    "JPY", "KES", "KGS", "KHR", "KMF", "KPW", "KRW", "KWD", "KYD", "KZT",
    "LAK", "LBP", "LKR", "LRD", "LSL", "LYD", "MAD", "MDL", "MGA", "MKD",
    "MMK", "MNT", "MOP", "MRU", "MUR", "MVR", "MWK", "MXN", "MXV", "MYR",
    "MZN", "NAD", "NGN", "NIO", "NOK", "NPR", "NZD", "OMR", "PAB", "PEN",
    "PGK", "PHP", "PKR", "PLN", "PYG", "QAR", "RON", "RSD", "RUB", "RWF",
    "SAR", "SBD", "SCR", "SDG", "SEK", "SGD", "SHP", "SLE", "SOS", "SRD",
    "SSP", "STN", "SVC", "SYP", "SZL", "THB", "TJS", "TMT", "TND", "TOP",
    "TRY", "TTD", "TWD", "TZS", "UAH", "UGX", "USD", "USN", "UYI", "UYU",
    "UYW", "UZS", "VES", "VND", "VUV", "WST", "XAF", "XAG", "XAU", "XBA",
    "XBB", "XBC", "XBD", "XCD", "XCG", "XDR", "XOF", "XPD", "XPF", "XPT",
    "XSU", "XTS", "XUA", "XXX", "YER", "ZAR", "ZMW", "ZWG",
})

_SIMBOLI = {
    "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY", "zł": "PLN",
    "us$": "USD", "c$": "CAD", "a$": "AUD", "r$": "BRL", "mx$": "MXN",
    "nz$": "NZD", "s$": "SGD", "hk$": "HKD",
}
_DOLLARI_PAESE = {
    "US": "USD", "CA": "CAD", "AU": "AUD", "NZ": "NZD", "SG": "SGD",
    "HK": "HKD", "MX": "MXN", "BR": "BRL",
}
_BENCHMARK_PAESE = _DOLLARI_PAESE | {
    "GB": "GBP", "CH": "CHF", "SE": "SEK", "NO": "NOK", "DK": "DKK",
    "PL": "PLN", "CZ": "CZK", "HU": "HUF", "RO": "RON", "IN": "INR",
    "AE": "AED", "IT": "EUR", "FR": "EUR", "DE": "EUR", "ES": "EUR",
    "NL": "EUR", "BE": "EUR", "PT": "EUR", "IE": "EUR", "AT": "EUR",
    "FI": "EUR",
}


def valuta_benchmark(country: str | None, observed: str | None = None) -> str | None:
    valuta = normalizza_valuta(observed)
    if valuta:
        return valuta
    return _BENCHMARK_PAESE.get((country or "").strip().upper())


class FXManifestError(ValueError):
    """Manifest FX assente, malformato o con checksum non valido."""


def normalizza_valuta(value: Any) -> str | None:
    """Un codice ISO 4217 maiuscolo, oppure None per codici sconosciuti."""
    if not isinstance(value, str):
        return None
    code = value.strip().upper()
    return code if code in ISO4217 else None


def valuta_per_simbolo(symbol: Any, country: str | None = None) -> str | None:
    """Risolve simboli e prefissi; il dollaro nudo richiede il paese."""
    if not isinstance(symbol, str):
        return None
    value = symbol.strip()
    iso = normalizza_valuta(value)
    if iso:
        return iso
    key = value.casefold()
    if key == "$":
        return _DOLLARI_PAESE.get((country or "").strip().upper())
    return _SIMBOLI.get(key)


def _checksum(payload: dict[str, Any]) -> str:
    signed = {
        "manifest_version": payload["manifest_version"],
        "version": payload["version"],
        "date": payload["date"],
        "source": payload["source"],
        "base": payload["base"],
        "rates": payload["rates"],
    }
    canonical = json.dumps(signed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _new_manifest(rates: dict[str, float]) -> dict[str, Any]:
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "version": "offline-2026-11-29-v1",
        "date": "2026-11-29",
        "source": "European Central Bank (ECB) euro foreign exchange reference rates; bundled offline snapshot",
        "base": "EUR",
        "rates": rates,
        "fallback": True,
    }
    manifest["checksum"] = _checksum(manifest)
    return manifest


# Snapshot deliberatamente conservativo: serve per controlli di ordine di
# grandezza e conversioni offline dichiarate, mai come quotazione in tempo reale.
FALLBACK_MANIFEST = _new_manifest({
    "EUR": 1.0, "USD": 1.08, "GBP": 0.85, "CHF": 0.95,
    "CAD": 1.47, "AUD": 1.65, "BRL": 5.40, "MXN": 18.50,
    "NZD": 1.78, "SGD": 1.45, "HKD": 8.45, "JPY": 160.0,
    "INR": 90.0, "SEK": 11.40, "NOK": 11.70, "DKK": 7.46,
    "PLN": 4.32, "CZK": 25.20, "HUF": 395.0, "RON": 4.97,
    "BGN": 1.955, "AED": 3.97, "ZAR": 19.80, "CNY": 7.80,
    "KRW": 1470.0, "TWD": 34.50, "THB": 38.50, "ILS": 4.00,
})


def verifica_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Valida metadati, tassi e checksum; non legge file e non usa la rete."""
    try:
        if not isinstance(manifest, dict):
            raise FXManifestError("manifest FX non e' un oggetto")
        if manifest["manifest_version"] != MANIFEST_VERSION:
            raise FXManifestError("versione manifest FX non supportata")
        for key in ("version", "date", "source", "checksum"):
            if not isinstance(manifest[key], str) or not manifest[key].strip():
                raise FXManifestError(f"metadato FX mancante: {key}")
        date.fromisoformat(manifest["date"])
        base = normalizza_valuta(manifest["base"])
        rates = manifest["rates"]
        if base is None or not isinstance(rates, dict) or rates.get(base) != 1:
            raise FXManifestError("base FX non valida")
        normalized_rates = {}
        for code, rate in rates.items():
            code = normalizza_valuta(code)
            if code is None or isinstance(rate, bool) or not isinstance(rate, (int, float)):
                raise FXManifestError("tasso FX non valido")
            if not math.isfinite(rate) or rate <= 0:
                raise FXManifestError("tasso FX non positivo o non finito")
            normalized_rates[code] = float(rate)
        if not re.fullmatch(r"[0-9a-f]{64}", manifest["checksum"]):
            raise FXManifestError("checksum FX malformato")
        signed = dict(manifest, base=base, rates=normalized_rates)
        if manifest["checksum"] != _checksum(signed):
            raise FXManifestError("checksum FX diverso dal contenuto")
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, FXManifestError):
            raise
        raise FXManifestError("manifest FX malformato") from exc
    result = copy.deepcopy(manifest)
    result["base"] = base
    result["rates"] = normalized_rates
    result["fallback"] = bool(manifest.get("fallback", False))
    return result


def manifest_offline() -> dict[str, Any]:
    """Una copia indipendente del fallback, gia' verificata all'uso."""
    return verifica_manifest(copy.deepcopy(FALLBACK_MANIFEST))


def carica_manifest(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Carica solo da filesystem locale; su errore usa il fallback incorporato."""
    if path is None:
        return manifest_offline()
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        result = verifica_manifest(payload)
        result["fallback"] = False
        return result
    except (OSError, json.JSONDecodeError, FXManifestError, TypeError):
        return manifest_offline()


@dataclass(frozen=True, slots=True)
class ConversioneFX:
    importo_originale: float
    valuta_originale: str
    importo_convertito: float
    valuta_destinazione: str
    tasso: float
    data: str
    fonte: str
    versione: str
    fallback: bool


def tasso(da: str, a: str, *, manifest: dict[str, Any] | None = None) -> float:
    """Tasso da/a dal solo manifest locale; fallisce se una valuta manca."""
    source = verifica_manifest(manifest) if manifest is not None else manifest_offline()
    origin = normalizza_valuta(da)
    target = normalizza_valuta(a)
    if origin is None or target is None:
        raise ValueError("valuta FX non valida")
    try:
        return source["rates"][target] / source["rates"][origin]
    except KeyError as exc:
        raise ValueError(f"tasso FX offline assente: {origin}/{target}") from exc


def conversione(
    importo: float,
    da: str,
    a: str = "EUR",
    *,
    manifest: dict[str, Any] | None = None,
) -> ConversioneFX:
    """Conversione con provenance completa e importo/valuta originali conservati."""
    if isinstance(importo, bool) or not isinstance(importo, (int, float)):
        raise TypeError("importo FX non numerico")
    if not math.isfinite(importo):
        raise ValueError("importo FX non finito")
    source = verifica_manifest(manifest) if manifest is not None else manifest_offline()
    origin = normalizza_valuta(da)
    target = normalizza_valuta(a)
    if origin is None or target is None:
        raise ValueError("valuta FX non valida")
    rate = tasso(origin, target, manifest=source)
    return ConversioneFX(
        importo_originale=float(importo),
        valuta_originale=origin,
        importo_convertito=float(importo) * rate,
        valuta_destinazione=target,
        tasso=rate,
        data=source["date"],
        fonte=source["source"],
        versione=source["version"],
        fallback=source["fallback"],
    )


def converti(
    importo: float,
    da: str,
    a: str = "EUR",
    *,
    manifest: dict[str, Any] | None = None,
) -> float:
    """Solo importo convertito; `conversione` espone anche i dati originali."""
    return conversione(importo, da, a, manifest=manifest).importo_convertito


def converti_o_none(
    importo: float,
    da: str,
    a: str = "EUR",
    *,
    manifest: dict[str, Any] | None = None,
) -> float | None:
    """NULL fail-closed quando la BCE non copre la coppia richiesta."""
    try:
        return converti(importo, da, a, manifest=manifest)
    except (ValueError, TypeError):
        return None
