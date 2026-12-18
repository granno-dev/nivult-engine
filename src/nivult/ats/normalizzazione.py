"""Proiezioni deterministiche condivise da backfill, export e API live."""
from __future__ import annotations

import re

from .classificatore_veloce import FAMIGLIE
from .domini import normalizza_dominio
from .enums import (
    normalizza_employment,
    normalizza_remote,
    normalizza_seniority,
    normalizza_source_type,
)
from .geonames import GeoResult, risolvi, snapshot_configurato
from .testo import pulito
from .titoli import pulisci as pulisci_titolo

_FAMIGLIE = {nome.casefold(): nome for nome in FAMIGLIE}
_PLACEHOLDER = re.compile(
    r"^\s*(?:remote|hybrid|worldwide|multiple\s+locations?|2\s+locations?)\s*$",
    re.IGNORECASE,
)


def titolo_pubblico(titolo, url) -> str:
    return pulito(pulisci_titolo(titolo, url))


def categoria_canonica(valore) -> str | None:
    if not isinstance(valore, str):
        return None
    return _FAMIGLIE.get(valore.strip().casefold())


def organico_valido(valore, *, massimo: int = 10_000_000) -> int | None:
    if isinstance(valore, bool) or valore is None:
        return None
    try:
        numero = int(valore)
    except (TypeError, ValueError, OverflowError):
        return None
    return numero if 1 <= numero <= massimo else None


def remote_da_localita(location, attuale=None) -> str | None:
    testo = str(location or "").casefold()
    if "hybrid" in testo:
        return "hybrid"
    if any(termine in testo for termine in ("remote", "worldwide", "multiple locations")):
        return "remote"
    return normalizza_remote(attuale)


def geografia_pubblica(
        location=None, country=None, state=None, city=None) -> dict[str, object]:
    if snapshot_configurato():
        evidenza = bool(location or city or state)
        risultato = risolvi(
            location or city, country=None if evidenza else country,
            state=None if location else state, city=city, paese_fonte=country)
        if (country or state) and (risultato is None or risultato.status != "resolved"):
            risultato = risolvi(location or city, country=country, state=state, city=city)
        if risultato is None:
            risultato = GeoResult()
        return {
            "country": risultato.country,
            "state": risultato.state,
            "city": risultato.city,
            "geoname_id": risultato.geonameid,
            "geo_status": risultato.status,
            "remote_scope": risultato.remote_scope,
            "latitude": risultato.lat,
            "longitude": risultato.lon,
        }
    return {
        "country": country,
        "state": state,
        "city": None if _PLACEHOLDER.fullmatch(str(city or location or "")) else city,
        "geoname_id": None,
        "geo_status": "legacy",
        "remote_scope": None,
        "latitude": None,
        "longitude": None,
    }


def geo_autorita_snapshot(geo_snapshot_version, geo_status) -> bool:
    """True se country/city della riga sono state scritte dal resolver con
    snapshot GeoNames (scrittore A). Gli scrittori senza snapshot riempiono
    i vuoti ma non sovrascrivono e non azzerano (regola «riempi, non azzera»
    di CLAUDE.md): e' il predicato di provenienza condiviso fra SQL e Python,
    i campi esistenti — nessuna colonna nuova."""
    return (geo_snapshot_version is not None
            and geo_snapshot_version != "pending"
            and geo_status == "resolved")


__all__ = [
    "categoria_canonica",
    "geo_autorita_snapshot",
    "geografia_pubblica",
    "normalizza_dominio",
    "normalizza_employment",
    "normalizza_remote",
    "normalizza_seniority",
    "normalizza_source_type",
    "organico_valido",
    "remote_da_localita",
    "titolo_pubblico",
]
