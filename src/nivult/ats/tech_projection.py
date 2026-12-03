"""Proiezione leggera dei soli valori pubblicati, senza automi nei processi API."""
from __future__ import annotations

import re
from dataclasses import dataclass

import psycopg

from .skills_catalog import normalizza, pulisci_vocabolario
from .tech_matcher import CATALOGO, PROIEZIONE_PUBBLICA, ascii_fold


@dataclass(frozen=True, slots=True)
class Projection:
    technologies: dict[str, tuple[str, str]]
    skills: dict[str, str]
    skills_fallback: bool = False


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
    technologies = dict(statica().technologies)
    for slug, name, alias in conn.execute("""
        SELECT c.public_slug, c.canonical_name, COALESCE(a.alias, c.canonical_name)
        FROM technology_catalog c
        LEFT JOIN technology_aliases a ON a.technology_id=c.technology_id
        WHERE c.status='published'
    """):
        if (slug, name) in PROIEZIONE_PUBBLICA:
            technologies[ascii_fold(alias)] = (slug, name)
    skills = {}
    for skill_id, name, alias, normalized in conn.execute("""
        SELECT c.skill_id, c.canonical_name, COALESCE(a.alias, c.canonical_name),
               COALESCE(a.alias_normalized, lower(c.canonical_name))
        FROM skill_catalog c
        LEFT JOIN skill_aliases a ON a.skill_id=c.skill_id
    """):
        skills[normalizza(normalized)] = name
    fallback = not skills
    if fallback:
        skills = dict(statica().skills)
    return Projection(technologies, skills, skills_fallback=fallback)


def carica_proiezione_sicura(conn) -> Projection | None:
    try:
        return carica_proiezione(conn)
    except (AttributeError, psycopg.Error):
        return None


def filtra_tecnologie(valori, proiezione: Projection | None = None, *,
                      preserve_order: bool = False) -> list[str]:
    proiezione = proiezione or statica()
    out = []
    viste = set()
    for valore in valori or []:
        if isinstance(valore, str):
            canonica = proiezione.technologies.get(ascii_fold(valore.strip()))
            if canonica and canonica[1] not in viste:
                viste.add(canonica[1])
                out.append(canonica[1])
    return out if preserve_order else sorted(out)


def normalizza_filtro_tecnologie(valore: str | None) -> tuple[str | None, bool]:
    if valore is None:
        return None, True
    canonico = []
    for token in valore.split(","):
        token = token.strip()
        if not token:
            continue
        tecnologia = statica().technologies.get(ascii_fold(token))
        if tecnologia is None:
            return None, False
        canonico.append(tecnologia[1])
    return ",".join(dict.fromkeys(canonico)) or None, True


_TOPONIMI = frozenset({
    "amsterdam", "bari", "berlin", "berlino", "bologna", "boston", "bruxelles",
    "cagliari", "chicago", "copenaghen", "dublino", "dubai", "firenze", "florence",
    "france", "francia", "frankfurt", "germany", "germania", "london", "londra",
    "los angeles", "madrid", "milan", "milano", "munich", "naples", "napoli",
    "new york", "padova", "parigi", "paris", "reggio emilia", "reggio nell'emilia",
    "roma", "rome", "san francisco", "seattle", "spagna", "spain", "torino",
    "turin", "uk", "united kingdom", "usa", "venezia", "verona", "zurich",
})
_HTML = re.compile(r"<[^>]*>|&(?:[a-z]+|#\d+);", re.IGNORECASE)
_NUMERO_PURO = re.compile(r"[\d\s.,:/+\-]+")


def _skill_conservativa(valore: str) -> str | None:
    testo = " ".join(valore.strip().split())
    if not 2 <= len(testo) <= 60 or len(testo.split()) > 6 or _HTML.search(testo):
        return None
    if _NUMERO_PURO.fullmatch(testo) or not any(c.isalpha() for c in testo):
        return None
    if any(not (c.isalnum() or c.isspace() or c in "+#./&()_-':") for c in testo):
        return None
    normalizzato = normalizza(testo)
    if any(normalizzato == geo or normalizzato.startswith(geo + " ")
           for geo in _TOPONIMI):
        return None
    return testo


def filtra_skills(valori, proiezione: Projection | None = None) -> list[str]:
    proiezione = proiezione or statica()
    out = []
    viste = set()
    for valore in valori or []:
        if not isinstance(valore, str):
            continue
        canonica = proiezione.skills.get(normalizza(valore))
        if canonica is None and proiezione.skills_fallback:
            canonica = _skill_conservativa(valore)
        if canonica and canonica not in viste:
            viste.add(canonica)
            out.append(canonica)
    return out[:20]
