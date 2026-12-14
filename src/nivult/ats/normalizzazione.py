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
from .geonames import (
    GeoNamesResolver,
    GeoResult,
    risolvi,
    risolvi_con_evidenza,
    risolvi_paese,
    snapshot_configurato,
)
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


def _testo_raw(valore) -> str | None:
    if isinstance(valore, str):
        v = valore.strip()
        return v or None
    if isinstance(valore, dict):
        for k in ("id", "code", "iso3166", "iso2", "name"):
            v = valore.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return None


def _da_indirizzo(addr) -> tuple[str | None, str | None, str | None]:
    if not isinstance(addr, dict):
        return None, None, None
    return (_testo_raw(addr.get("addressCountry")),
            _testo_raw(addr.get("addressRegion")) or _testo_raw(addr.get("addressState")),
            _testo_raw(addr.get("addressLocality")) or _testo_raw(addr.get("city")))


def geo_dichiarata_raw(raw) -> tuple[str | None, str | None, str | None]:
    """(paese, stato, citta') dichiarati dal feed nel payload grezzo, se presenti.

    Copre JSON-LD/microdata (`jobLocation`, `address.postalAddress`, `_jobposting`),
    BambooHR (`atsLocation`), Workable (`countryCode`/`country`, `state`, `locations`),
    SmartRecruiters/Breezy (`location.country`/`state`/`region`), Ashby (`address`),
    Oracle (`workLocation`), Recruiterbox/Lever (`country`, `state`, `city`).
    """
    if not isinstance(raw, dict):
        return None, None, None
    jp = raw.get("_jobposting")
    if isinstance(jp, dict):
        p, s, c = geo_dichiarata_raw(jp)
        if p or s or c:
            return p, s, c
    for chiave in ("jobLocation", "workLocation"):
        nodo = raw.get(chiave)
        if isinstance(nodo, dict):
            nodo = [nodo]
        if isinstance(nodo, list):
            for p in nodo:
                if not isinstance(p, dict):
                    continue
                if chiave == "workLocation":
                    paese = _testo_raw(p.get("Country"))
                    stato = _testo_raw(p.get("Region2")) or _testo_raw(p.get("Region1"))
                    citta = _testo_raw(p.get("TownOrCity"))
                    if paese or stato or citta:
                        return paese, stato, citta
                    continue
                addr = p.get("address") if isinstance(p.get("address"), dict) else p
                paese, stato, citta = _da_indirizzo(addr)
                if paese or stato or citta:
                    return paese, stato, citta
    addr = raw.get("address")
    if isinstance(addr, dict):
        postal = addr.get("postalAddress") if isinstance(addr.get("postalAddress"), dict) else addr
        paese, stato, citta = _da_indirizzo(postal)
        if paese or stato or citta:
            return paese, stato, citta
    ats_loc = raw.get("atsLocation")
    if isinstance(ats_loc, dict):
        paese = _testo_raw(ats_loc.get("country"))
        stato = _testo_raw(ats_loc.get("state")) or _testo_raw(ats_loc.get("province"))
        citta = _testo_raw(ats_loc.get("city"))
        if paese or stato or citta:
            return paese, stato, citta
    loc = raw.get("location")
    if isinstance(loc, dict):
        paese = _testo_raw(loc.get("country")) or _testo_raw(loc.get("countryCode"))
        stato = _testo_raw(loc.get("state")) or _testo_raw(loc.get("region"))
        citta = _testo_raw(loc.get("city"))
        if paese or stato or citta:
            return paese, stato, citta
    locs = raw.get("locations")
    if isinstance(locs, list) and locs and isinstance(locs[0], dict):
        primo = locs[0]
        paese = _testo_raw(primo.get("country")) or _testo_raw(primo.get("countryCode"))
        stato = _testo_raw(primo.get("region")) or _testo_raw(primo.get("state"))
        citta = _testo_raw(primo.get("city"))
        if paese or stato or citta:
            return paese, stato, citta
    paese = (_testo_raw(raw.get("countryCode")) or _testo_raw(raw.get("country"))
             or _testo_raw(raw.get("addressCountry")))
    stato = _testo_raw(raw.get("state")) or _testo_raw(raw.get("region"))
    citta = _testo_raw(raw.get("city"))
    return paese, stato, citta


def _paese_valido(valore: str | None) -> bool:
    if not valore:
        return False
    esito = risolvi_paese(valore)
    return esito is not None and esito.status == "resolved"


def geografia_pubblica(
        location=None, country=None, state=None, city=None, *,
        raw=None) -> dict[str, object]:
    if snapshot_configurato():
        feed_country, feed_state, feed_city = geo_dichiarata_raw(raw)
        if _paese_valido(feed_country):
            feed_cc = risolvi_paese(feed_country).country
            risultato, _ = risolvi_con_evidenza(
                location or feed_city or city, country=feed_country,
                state=feed_state or state, city=feed_city or city,
                country_dichiarato=True, state_dichiarato=bool(feed_state))
            if risultato is not None and risultato.status == "unresolved" and feed_state:
                senza_stato, _ = risolvi_con_evidenza(location or feed_city or city)
                if (senza_stato is not None and senza_stato.status == "resolved"
                        and senza_stato.country != feed_cc):
                    risultato, _ = risolvi_con_evidenza(
                        location or feed_city or city, state=feed_state,
                        city=feed_city or city)
                else:
                    risultato = risolvi(location or feed_city or city,
                                        country=feed_country, city=feed_city or city)
        else:
            segmenti = GeoNamesResolver._segmenti(str(location or "")) if location else []
            if _paese_valido(country) and len(segmenti) <= 1:
                # Un segmento solo («Lebanon», «Berlin») non scavalca il paese
                # gia' noto: prima si prova dentro quel paese, poi senza vincolo.
                risultato = risolvi(location or city, country=country, state=state, city=city)
                if risultato is None or risultato.status not in ("resolved", "remote"):
                    risultato, _ = risolvi_con_evidenza(
                        location or city, state=None if location else state, city=city)
            else:
                risultato, _ = risolvi_con_evidenza(
                    location or city, state=None if location else state, city=city)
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
    "geo_dichiarata_raw",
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
