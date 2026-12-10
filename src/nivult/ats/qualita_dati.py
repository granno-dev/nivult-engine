"""Regole deterministiche per il ciclo di vita e il Delta delle offerte."""

from __future__ import annotations

import hashlib
import json
import math
import os
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

DATA_MINIMA = datetime(2020, 1, 1, tzinfo=UTC)
FUTURO_MASSIMO = timedelta(days=2)
GIORNI_LAST_SEEN = 7
CONFERME_ASSENZA = 2
GIORNI_ZOMBIE = 365
RIFIUTO_TENANT_MINIMO = 100
RIFIUTO_TENANT_QUOTA = 0.30
HASH_VERSION_LEGACY = 1
HASH_VERSION = 2
HASH_VERSION_ENV = "NIVULT_DELTA_HASH_VERSION"


def sana_data(value: Any, *, adesso: datetime | None = None) -> datetime | None:
    """Accetta solo date di pubblicazione plausibili e le normalizza in UTC."""
    if value is None or isinstance(value, bool):
        return None
    ora = adesso or datetime.now(UTC)
    if ora.tzinfo is None:
        ora = ora.replace(tzinfo=UTC)
    try:
        if isinstance(value, (int, float)):
            timestamp = float(value)
            if not math.isfinite(timestamp):
                return None
            if timestamp > 1e12:
                timestamp /= 1000
            parsed = datetime.fromtimestamp(timestamp, tz=UTC)
        else:
            parsed = datetime.fromisoformat(str(value))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None
    parsed = parsed.astimezone(UTC)
    if parsed < DATA_MINIMA or parsed > ora + FUTURO_MASSIMO:
        return None
    return parsed


def crollo_sospetto(
    attive_prima: int,
    trovate: int,
    *,
    minimo: int = RIFIUTO_TENANT_MINIMO,
    quota: float = RIFIUTO_TENANT_QUOTA,
) -> bool:
    """Un crollo grande di un singolo tenant non è una fotografia affidabile."""
    if attive_prima <= 0 or trovate < 0 or trovate >= attive_prima:
        return False
    mancanti = attive_prima - trovate
    return mancanti >= minimo and mancanti > attive_prima * quota


def decisione_ciclo_vita(
    *,
    last_seen: datetime,
    active_since: datetime,
    adesso: datetime,
    assenze_consecutive: int,
    prima_assenza: datetime | None,
) -> Literal["attiva", "grace_last_seen", "chiusura_assenza", "chiusura_zombie"]:
    """Applica prima il tetto zombie, poi il grace sulle assenze."""
    if active_since < adesso - timedelta(days=GIORNI_ZOMBIE):
        return "chiusura_zombie"
    if last_seen < adesso - timedelta(days=GIORNI_LAST_SEEN):
        if (
            assenze_consecutive >= CONFERME_ASSENZA
            and prima_assenza is not None
            and prima_assenza < adesso - timedelta(days=GIORNI_LAST_SEEN)
        ):
            return "chiusura_assenza"
        return "grace_last_seen"
    return "attiva"


_METADATI_HASH = frozenset(
    {
        "id",
        "first_seen",
        "last_seen",
        "updated_at",
        "closed_at",
        "content_updated_at",
        "created_at",
        "fetched_at",
        "ingested_at",
        "classified_at",
        "normalized_at",
        "profiled_at",
        "calcolato_at",
        "creato_at",
        "ripassata_at",
        "dettaglio_letto",
    }
)

_STIMA_SALARIALE_HASH = frozenset(
    {
        "salary_estimate_basis",
        "salary_estimate_min",
        "salary_estimate_median",
        "salary_estimate_max",
        "salary_estimate_currency",
        "salary_is_estimate",
    }
)
_METADATI_HASH_V2 = _METADATI_HASH | _STIMA_SALARIALE_HASH


def _canonico(value: Any, esclusi: frozenset[str] = _METADATI_HASH) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _canonico(item, esclusi)
            for key, item in value.items()
            if str(key) not in esclusi
        }
    if isinstance(value, str):
        return " ".join(unicodedata.normalize("NFC", value).split())
    if isinstance(value, datetime):
        normalized = value if value.tzinfo else value.replace(tzinfo=UTC)
        return normalized.astimezone(UTC).isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        elementi = [_canonico(item, esclusi) for item in value]
        return sorted(
            elementi,
            key=lambda item: json.dumps(
                item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
            ),
        )
    if isinstance(value, (set, frozenset)):
        elementi = [_canonico(item, esclusi) for item in value]
        return sorted(
            elementi,
            key=lambda item: json.dumps(
                item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
            ),
        )
    return value


def normalizza_qualita_record(record: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(record)
    first, last = out.get("first_seen"), out.get("last_seen")
    try:
        if first is not None and last is not None and last < first:
            out["first_seen"] = last
    except TypeError:
        pass
    salary_min, salary_max = out.get("salary_min"), out.get("salary_max")
    try:
        invalid_salary = (salary_min is not None and salary_max is not None
                          and salary_min > salary_max)
    except TypeError:
        invalid_salary = True
    if invalid_salary or ((salary_min is not None or salary_max is not None)
                          and not out.get("salary_currency")):
        for key in ("salary_min", "salary_max", "salary_currency", "salary_period",
                    "salary_source", "salary_da"):
            out[key] = None
        out["has_salary"] = False
    city = out.get("city")
    if isinstance(city, str) and (len(city) > 50 or any(c.isdigit() for c in city)):
        out["city"] = None
    if not str(out.get("title") or "").strip():
        out["title"] = None
    company = out.get("company")
    if (out.get("source_type") == "direct" and isinstance(company, str)
            and company.strip().lower().startswith(("http://", "https://"))):
        from .company_names import nome_da_url
        out["company"] = nome_da_url(company)
    return out


def campi_esportati(record: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in normalizza_qualita_record(record).items()
            if value not in (None, [], "")}


def hash_version_attiva() -> int:
    raw = os.environ.get(HASH_VERSION_ENV, "").strip()
    if not raw:
        return HASH_VERSION
    try:
        versione = int(raw)
    except ValueError as exc:
        raise ValueError(f"{HASH_VERSION_ENV} non valida: {raw!r}") from exc
    return _versione_valida(versione)


def _versione_valida(versione: int) -> int:
    if versione not in (HASH_VERSION_LEGACY, HASH_VERSION):
        raise ValueError(f"versione hash non valida: {versione}")
    return versione


def versione_digest(digest: str) -> int:
    if digest.startswith(f"v{HASH_VERSION}:"):
        return HASH_VERSION
    return HASH_VERSION_LEGACY


def content_hash(record: Mapping[str, Any], *, versione: int | None = None) -> str:
    """SHA-256 della sola fotografia pubblica e sostanziale dell'offerta."""
    attiva = hash_version_attiva() if versione is None else _versione_valida(versione)
    esclusi = _METADATI_HASH if attiva == HASH_VERSION_LEGACY else _METADATI_HASH_V2
    payload = json.dumps(
        _canonico(campi_esportati(record), esclusi),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return digest if attiva == HASH_VERSION_LEGACY else f"v{attiva}:{digest}"


@dataclass(frozen=True, slots=True)
class DecisioneUpdated:
    digest: str
    emetti: bool
    motivo: Literal["baseline", "immutato", "cambiato", "ribaseline"]


def valuta_updated(
    hash_precedente: str | None,
    record: Mapping[str, Any],
    *,
    versione: int | None = None,
) -> DecisioneUpdated:
    """Baseline e cambio di formula sono silenziosi; i cambi veri emettono."""
    attiva = hash_version_attiva() if versione is None else _versione_valida(versione)
    digest = content_hash(record, versione=attiva)
    if hash_precedente is None:
        return DecisioneUpdated(digest, False, "baseline")
    if hash_precedente == digest:
        return DecisioneUpdated(digest, False, "immutato")
    precedente_versione = versione_digest(hash_precedente)
    if precedente_versione != attiva and content_hash(
        record, versione=precedente_versione
    ) == hash_precedente:
        return DecisioneUpdated(digest, False, "ribaseline")
    return DecisioneUpdated(digest, True, "cambiato")
