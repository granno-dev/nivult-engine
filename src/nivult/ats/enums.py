"""Vocabolari chiusi condivisi dai dati ATS e dalle loro interfacce."""
from __future__ import annotations

import re

SENIORITIES = frozenset({"intern", "junior", "mid", "senior", "lead", "head"})
REMOTE_TYPES = frozenset({"remote", "hybrid", "onsite"})
EMPLOYMENT_TYPES = frozenset({
    "full_time", "part_time", "contract", "temporary", "internship", "apprenticeship",
})
SOURCE_TYPES = frozenset({"direct", "aggregator", "staffing", "public_board"})

_SENIORITY_ALIAS = {
    "internship": "intern",
    "entry_level": "junior",
    "mid_level": "mid",
    "experienced": "senior",
    "manager": "lead",
    "senior_manager": "head",
    "director": "head",
    "executive": "head",
}
_REMOTE_ALIAS = {
    "on_site": "onsite",
    "telecommute": "remote",
}
_EMPLOYMENT_ALIAS = {
    "fulltime": "full_time",
    "parttime": "part_time",
    "freelance": "contract",
    "intern": "internship",
    "trainee": "internship",
    "apprentice": "apprenticeship",
}
_SOURCE_TYPE_ALIAS = {
    "publicboard": "public_board",
}


def _normalizza(valore, vocabolario: frozenset[str], alias: dict[str, str]) -> str | None:
    if not isinstance(valore, str):
        return None
    chiave = re.sub(r"[\s-]+", "_", valore.strip().lower())
    chiave = alias.get(chiave, chiave)
    return chiave if chiave in vocabolario else None


def normalizza_seniority(valore) -> str | None:
    return _normalizza(valore, SENIORITIES, _SENIORITY_ALIAS)


def normalizza_remote(valore) -> str | None:
    return _normalizza(valore, REMOTE_TYPES, _REMOTE_ALIAS)


def normalizza_employment(valore) -> str | None:
    return _normalizza(valore, EMPLOYMENT_TYPES, _EMPLOYMENT_ALIAS)


def normalizza_source_type(valore) -> str | None:
    return _normalizza(valore, SOURCE_TYPES, _SOURCE_TYPE_ALIAS)
