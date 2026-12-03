"""Proiezione leggera dei soli valori pubblicati, senza automi nei processi API."""
from __future__ import annotations

from dataclasses import dataclass

import psycopg

from .skills_catalog import normalizza, pulisci_vocabolario
from .tech_matcher import CATALOGO, ascii_fold


@dataclass(frozen=True, slots=True)
class Projection:
    technologies: dict[str, tuple[str, str]]
    skills: dict[str, str]


def _technology_mapping(catalogo) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for voce in catalogo:
        if not voce.published:
            continue
        for alias in voce.patterns:
            out[ascii_fold(alias)] = (voce.slug, voce.name)
    return out


def proiezione_statica() -> Projection:
    skills = {}
    for skill in pulisci_vocabolario():
        skills[skill["normalized"]] = skill["label"]
        for alias in skill.get("aliases", []):
            skills[alias["normalized"]] = skill["label"]
    return Projection(_technology_mapping(CATALOGO), skills)


_STATICA: Projection | None = None


def statica() -> Projection:
    global _STATICA
    if _STATICA is None:
        _STATICA = proiezione_statica()
    return _STATICA


def carica_proiezione(conn) -> Projection:
    technologies: dict[str, tuple[str, str]] = {}
    for slug, name, alias in conn.execute("""
        SELECT c.public_slug, c.canonical_name, COALESCE(a.alias, c.canonical_name)
        FROM technology_catalog c
        LEFT JOIN technology_aliases a ON a.technology_id=c.technology_id
        WHERE c.status='published'
    """):
        technologies[ascii_fold(alias)] = (slug, name)
    skills = {}
    for skill_id, name, alias, normalized in conn.execute("""
        SELECT c.skill_id, c.canonical_name, COALESCE(a.alias, c.canonical_name),
               COALESCE(a.alias_normalized, lower(c.canonical_name))
        FROM skill_catalog c
        LEFT JOIN skill_aliases a ON a.skill_id=c.skill_id
    """):
        skills[normalized] = name
    if not technologies:
        technologies = statica().technologies
    return Projection(technologies, skills)


def carica_proiezione_sicura(conn) -> Projection | None:
    try:
        return carica_proiezione(conn)
    except (AttributeError, psycopg.Error):
        return None


def filtra_tecnologie(valori, proiezione: Projection | None = None) -> list[str]:
    proiezione = proiezione or statica()
    out = set()
    for valore in valori or []:
        if isinstance(valore, str):
            canonica = proiezione.technologies.get(ascii_fold(valore.strip()))
            if canonica:
                out.add(canonica[1])
    return sorted(out)


def filtra_skills(valori, proiezione: Projection | None = None) -> list[str]:
    proiezione = proiezione or statica()
    out = []
    viste = set()
    for valore in valori or []:
        if not isinstance(valore, str):
            continue
        canonica = proiezione.skills.get(normalizza(valore))
        if canonica and canonica not in viste:
            viste.add(canonica)
            out.append(canonica)
    return out[:20]
