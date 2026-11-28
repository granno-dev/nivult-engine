"""Gate deterministico mensile per nuove tecnologie auto-scoperte."""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from .geonames import risolvi, snapshot_configurato

_COMMON_WORDS = frozenset({
    "notion", "linear", "cursor", "loom", "slack", "zoom", "teams", "excel",
    "sage", "prisma", "make", "helm", "ray", "spark", "rust", "chef", "go",
})
_POSITIVE = re.compile(
    r"\b(?:software|saas|developer|engineer|programming|framework|platform|cloud|"
    r"database|api|sdk|devops|deploy|deployment|infrastructure|backend|frontend|"
    r"experience\s+(?:with|in)|using|use[sd]?\s+(?:with|in)|tech\s+stack|"
    r"integrat\w+|automate|automation|kubernetes|docker)\b", re.IGNORECASE)
_NEGATIVE = re.compile(
    r"\b(?:spark\s+joy|rust\s+prevention|chef\s+de\s+partie|weather|island|"
    r"city\s+of|reggio\s+emilia|videogame|video\s+game)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Candidate:
    mention: str
    distinct_companies: int
    sample_sentences: tuple[str, ...]
    official_url: str | None = None
    sitelinks: int = 0


@dataclass(frozen=True, slots=True)
class CandidateResult:
    candidate: Candidate
    accepted: bool
    score: float
    common_word: bool
    geo_blocked: bool
    reason: str


def _geo_blocked(mention: str) -> bool:
    if not snapshot_configurato():
        return False
    risultato = risolvi(mention)
    return bool(risultato and risultato.status == "resolved" and risultato.city)


def evaluate_candidate(candidate: Candidate) -> CandidateResult:
    mention = candidate.mention.strip()
    common = mention.casefold() in _COMMON_WORDS
    geo = _geo_blocked(mention)
    if len(mention) < 4:
        return CandidateResult(candidate, False, 0.0, common, geo, "lunghezza<4")
    if candidate.distinct_companies < 5:
        return CandidateResult(candidate, False, 0.0, common, geo, "aziende<5")
    if geo:
        return CandidateResult(candidate, False, 0.0, common, geo, "geo")
    if not 3 <= len(candidate.sample_sentences) <= 5:
        return CandidateResult(candidate, False, 0.0, common, geo, "campioni!=3-5")
    positive = sum(bool(_POSITIVE.search(frase)) for frase in candidate.sample_sentences)
    negative = sum(bool(_NEGATIVE.search(frase)) for frase in candidate.sample_sentences)
    score = 0.5 + 0.2 + 0.3 * positive / len(candidate.sample_sentences)
    if candidate.official_url or candidate.sitelinks >= 3:
        score += 0.1
    if common:
        score -= 0.1
    score -= 0.3 * negative
    score = max(0.0, min(1.0, score))
    accepted = positive >= 2 and negative == 0 and score >= 0.65
    return CandidateResult(candidate, accepted, score, common, geo, "ok" if accepted else "contesto")


def evaluate_cycle(candidates: Iterable[Candidate], *, cap: int = 40) -> list[CandidateResult]:
    if not 1 <= cap <= 40:
        raise ValueError("cap deve essere fra 1 e 40")
    ordinati = sorted(
        candidates, key=lambda c: (-c.distinct_companies, c.mention.casefold()))
    return [evaluate_candidate(candidate) for candidate in ordinati[:cap]]
