"""Risoluzione deterministica delle entità aziendali, senza match per nome."""
from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlsplit

from nivult.domain_guard import inspect_domain

NIVULT_UUID_NAMESPACE = uuid.UUID("6f3f52f4-81b1-5e62-b9b1-924fb72c6370")
# Marcatore (aziende_registro.evidence->>'merge') della scheda scritta dal
# merge GLEIF bulk: il suo registro_id e' un LEI, non un identificativo di
# registro nazionale.
GLEIF_BULK_MARKER = "gleif:bulk"
_LEI_RX = re.compile(r"^[A-Z0-9]{18}[0-9]{2}$")
_QID_RX = re.compile(r"^Q[1-9][0-9]*$")
_LINKEDIN_RX = re.compile(r"^/company/([a-z0-9][a-z0-9_-]{0,99})/?$", re.IGNORECASE)
_DIGITS = {
    "AU": {11},
    "BE": {10},
    "CZ": {8},
    "DK": {8},
    "FI": {8},
    "FR": {9, 14},
    "NO": {9},
    "SK": {8},
}


def stable_uuid(kind: str, *parts: str) -> str:
    natural = "\x1f".join((kind, *parts))
    return str(uuid.uuid5(NIVULT_UUID_NAMESPACE, natural))


def normalize_lei(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    lei = value.strip().upper()
    if not _LEI_RX.fullmatch(lei):
        return None
    digits = "".join(str(ord(char) - 55) if char.isalpha() else char for char in lei)
    return lei if int(digits) % 97 == 1 else None


def normalize_wikidata_qid(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    qid = value.strip()
    return qid if _QID_RX.fullmatch(qid) else None


def normalize_linkedin_slug(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    if candidate.lower().startswith(("linkedin.com/", "www.linkedin.com/")):
        candidate = "https://" + candidate
    parts = urlsplit(candidate)
    host = (parts.hostname or "").lower()
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return None
    match = _LINKEDIN_RX.fullmatch(unquote(parts.path))
    return match.group(1).lower() if match else None


def linkedin_url(slug: str) -> str:
    return f"https://www.linkedin.com/company/{slug}"


def normalize_registry_id(country: object, registry_id: object) -> tuple[str, str] | None:
    if not isinstance(country, str) or not isinstance(registry_id, str):
        return None
    cc = country.strip().upper()
    value = registry_id.strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", cc) or not value:
        return None
    if cc == "US":
        digits = re.sub(r"\D", "", value)
        return (cc, digits.zfill(10)) if digits else None
    if cc in _DIGITS:
        digits = re.sub(r"\D", "", value)
        return (cc, digits) if len(digits) in _DIGITS[cc] else None
    if cc == "GB":
        normalized = re.sub(r"[^A-Z0-9]", "", value)
        return (cc, normalized) if len(normalized) == 8 else None
    if cc == "ES":
        normalized = re.sub(r"[^A-Z0-9]", "", value)
        return (cc, normalized) if len(normalized) == 9 else None
    normalized = re.sub(r"[^A-Z0-9]", "", value)
    if not 2 <= len(normalized) <= 64:
        return None
    return cc, normalized


def normalize_registry_key(country: object, registry_id: object) -> str | None:
    normalized = normalize_registry_id(country, registry_id)
    return f"registry:{normalized[0]}:{normalized[1]}" if normalized else None


def scheda_gleif_bulk(fonte: object, evidence: object) -> bool:
    """True se la riga di `aziende_registro` e' la scheda scritta dal merge
    GLEIF bulk: fonte 'gleif' con marcatore `evidence->>'merge' =
    'gleif:bulk'`.

    Regola della risoluzione (09/12/2026): la scheda bulk ha registro_id =
    LEI ed entra SOLO come chiave forte `lei:<LEI>`, MAI come
    `registry:<cc>:<id>`. Le chiavi registry sono identificativi di registro
    NAZIONALI: due id diversi per lo stesso paese quarantenano il
    componente (`_component_conflicts`), anche quando descrivono la stessa
    entita' (LEI vs CIK — il merge bulk dell'8/12 ha quarantinato 376
    tenant cosi'). Le schede del modulo API `nivult.ats.gleif` (evidence
    NULL) generano ANCORA la chiave registry: difetto latente noto (18
    tenant quarantined oggi), congelato in questo commit per non cambiare i
    Golden esistenti — da rivedere a parte coi numeri.

    `evidence` puo' essere il testo JSON (export CSV) o un mapping."""
    if fonte != "gleif":
        return False
    if isinstance(evidence, Mapping):
        return evidence.get("merge") == GLEIF_BULK_MARKER
    if isinstance(evidence, str) and evidence.strip():
        try:
            parsed = json.loads(evidence)
        except ValueError:
            return False
        return isinstance(parsed, Mapping) and parsed.get("merge") == GLEIF_BULK_MARKER
    return False


def domain_key(value: object) -> tuple[str | None, dict[str, Any]]:
    result = inspect_domain(value)
    evidence: dict[str, Any] = {"host": result.host}
    if result.reject is not None:
        evidence["reject"] = result.reject.value
    if result.domain is None:
        return None, evidence
    return f"domain:{result.domain}", evidence


WIKIDATA_MERGE_MARKER = "wikidata:merge"
WIKIDATA_MERGE_PREFIX = "wikidata-merge:"


def wikidata_merge_entity_key(golden_id: object) -> str:
    return f"{WIKIDATA_MERGE_PREFIX}{golden_id}"


def wikidata_merge_ancora(
    chiave: object, *, lei: object = None, dominio: object = None,
) -> str | None:
    if chiave == "lei":
        normalized = normalize_lei(lei)
        return f"lei:{normalized}" if normalized else None
    if chiave == "dominio":
        key, _ = domain_key(dominio)
        return key
    return None


def wikidata_merge_entity_links(
    entities: Iterable[ResolvedEntity], rows: Iterable[Mapping[str, Any]],
) -> tuple[list[tuple[str, str]], list[dict[str, Any]]]:
    """Aggancia i valori Wikidata del merge SOLO al golden_id deciso dal merge
    guardato, e solo se l'ancora (domain:/lei:) appartiene ancora a quella
    stessa entita' attiva. Mai un join per dominio o per QID: se il Golden
    viene fuso/spezzato (golden_id cambiato) o l'ancora migra su un'altra
    entita', il claim cade invece di finire su un'altra azienda."""
    attive = {str(e.golden_id): e for e in entities if e.status == "active"}
    links: list[tuple[str, str]] = []
    scarti: list[dict[str, Any]] = []
    for row in rows:
        gid = str(row.get("golden_id") or "")
        qid = row.get("qid")
        ancora = row.get("ancora")
        entity = attive.get(gid)
        if entity is None:
            scarti.append({"golden_id": gid, "qid": qid, "motivo": "golden_non_attivo"})
            continue
        if not ancora or ancora not in entity.entity_keys:
            scarti.append({
                "golden_id": gid, "qid": qid, "motivo": "ancora_non_piu_sul_golden",
                "ancora": ancora,
            })
            continue
        links.append((wikidata_merge_entity_key(gid), gid))
    return links, scarti


PDL_MERGE_MARKER = "pdl:merge"
PDL_MERGE_PREFIX = "pdl-merge:"


def pdl_merge_entity_key(golden_id: object) -> str:
    return f"{PDL_MERGE_PREFIX}{golden_id}"


def pdl_merge_entity_links(
    entities: Iterable[ResolvedEntity], rows: Iterable[Mapping[str, Any]],
) -> tuple[list[tuple[str, str]], list[dict[str, Any]]]:
    """Aggancia i valori PDL del piano guardato SOLO al golden_id accettato,
    e solo se l'ancora `domain:<eTLD+1>` appartiene ancora a quell'entita'
    attiva. Mai un join libero per dominio: se il Golden viene fuso/spezzato
    (golden_id cambiato) o il dominio migra su un'altra entita', il claim
    cade invece di finire su un'altra azienda."""
    attive = {str(e.golden_id): e for e in entities if e.status == "active"}
    links: list[tuple[str, str]] = []
    scarti: list[dict[str, Any]] = []
    for row in rows:
        gid = str(row.get("golden_id") or "")
        dominio = row.get("dominio")
        ancora = row.get("ancora") or (
            domain_key(dominio)[0] if dominio else None
        )
        entity = attive.get(gid)
        if entity is None:
            scarti.append({"golden_id": gid, "dominio": dominio, "motivo": "golden_non_attivo"})
            continue
        if not ancora or ancora not in entity.entity_keys:
            scarti.append({
                "golden_id": gid, "dominio": dominio, "motivo": "ancora_non_piu_sul_golden",
                "ancora": ancora,
            })
            continue
        links.append((pdl_merge_entity_key(gid), gid))
    return links, scarti


@dataclass(frozen=True, slots=True)
class Subject:
    subject_key: str
    domain: str | None = None
    lei: str | None = None
    wikidata_qid: str | None = None
    linkedin: str | None = None
    registries: tuple[tuple[str, str], ...] = ()
    member_key: str | None = None
    ats_company_id: str | None = None
    domain_id: str | None = None
    domain_policy: str = "normal"
    merge_allowed: bool = True
    entity_kind: str = "company"
    evidence: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ResolvedEntity:
    golden_id: str
    canonical_key: str
    status: str
    entity_kind: str
    entity_keys: tuple[str, ...]
    subject_keys: tuple[str, ...]
    conflict_evidence: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EntityMember:
    member_key: str
    golden_id: str
    entity_key: str
    ats_company_id: str | None
    domain_id: str | None
    link_method: str
    link_status: str
    confidence: float
    evidence: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class DomainPolicy:
    domain: str
    policy: str
    merge_allowed: bool
    status: str
    reason: str | None
    source: str
    evidence: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ResolutionResult:
    entities: tuple[ResolvedEntity, ...]
    members: tuple[EntityMember, ...]
    domain_policies: tuple[DomainPolicy, ...]

    @property
    def entity_to_golden(self) -> dict[str, str]:
        return {
            key: entity.golden_id
            for entity in self.entities
            for key in entity.entity_keys
        }

    def affected_golden_ids(self, changed_entity_keys: Iterable[str]) -> set[str]:
        mapping = self.entity_to_golden
        return {mapping[key] for key in changed_entity_keys if key in mapping}


@dataclass(slots=True)
class _NormalizedSubject:
    source: Subject
    domain_key: str | None
    lei: str | None
    qid: str | None
    linkedin: str | None
    registries: tuple[str, ...]
    entity_key: str
    evidence: dict[str, Any]

    @property
    def domain_mergeable(self) -> bool:
        return bool(
            self.domain_key
            and self.source.merge_allowed
            and self.source.domain_policy == "normal"
        )

    @property
    def strong_keys(self) -> tuple[str, ...]:
        keys = []
        if self.lei:
            keys.append(f"lei:{self.lei}")
        if self.qid:
            keys.append(f"wikidata:{self.qid}")
        keys.extend(self.registries)
        if self.linkedin:
            keys.append(f"linkedin:{self.linkedin}")
        return tuple(keys)

    @property
    def all_keys(self) -> tuple[str, ...]:
        keys = [*self.strong_keys, self.source.subject_key, self.entity_key]
        if self.domain_mergeable:
            keys.append(self.domain_key)
        return tuple(sorted(set(keys)))


class _DisjointSet:
    def __init__(self, size: int):
        self.parent = list(range(size))

    def find(self, item: int) -> int:
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, left: int, right: int) -> None:
        left_root, right_root = self.find(left), self.find(right)
        if left_root == right_root:
            return
        if left_root > right_root:
            left_root, right_root = right_root, left_root
        self.parent[right_root] = left_root


def _normalize_subject(subject: Subject) -> _NormalizedSubject:
    if not subject.subject_key.strip():
        raise ValueError("subject_key vuota")
    evidence = dict(subject.evidence)
    d_key, domain_evidence = domain_key(subject.domain) if subject.domain else (None, {})
    if domain_evidence.get("reject"):
        evidence["domain"] = domain_evidence
    lei = normalize_lei(subject.lei)
    if subject.lei and not lei:
        evidence["invalid_lei"] = subject.lei
    qid = normalize_wikidata_qid(subject.wikidata_qid)
    if subject.wikidata_qid and not qid:
        evidence["invalid_wikidata_qid"] = subject.wikidata_qid
    linkedin = normalize_linkedin_slug(subject.linkedin)
    if subject.linkedin and not linkedin:
        evidence["invalid_linkedin"] = subject.linkedin
    registries = []
    invalid_registries = []
    for country, registry_id in subject.registries:
        key = normalize_registry_key(country, registry_id)
        if key:
            registries.append(key)
        else:
            invalid_registries.append([country, registry_id])
    if invalid_registries:
        evidence["invalid_registries"] = invalid_registries
    strong = (
        f"lei:{lei}" if lei else None,
        min(registries) if registries else None,
        f"wikidata:{qid}" if qid else None,
        f"linkedin:{linkedin}" if linkedin else None,
    )
    domain_is_mergeable = bool(
        d_key and subject.merge_allowed and subject.domain_policy == "normal"
    )
    entity_key = (
        d_key if domain_is_mergeable
        else next((key for key in strong if key), subject.subject_key)
    )
    return _NormalizedSubject(
        source=subject,
        domain_key=d_key,
        lei=lei,
        qid=qid,
        linkedin=linkedin,
        registries=tuple(sorted(set(registries))),
        entity_key=entity_key,
        evidence=evidence,
    )


def _component_conflicts(component: list[_NormalizedSubject]) -> dict[str, Any]:
    conflicts: dict[str, Any] = {}
    for name, values in (
        ("lei", {item.lei for item in component if item.lei}),
        ("wikidata_qid", {item.qid for item in component if item.qid}),
        ("linkedin", {item.linkedin for item in component if item.linkedin}),
    ):
        if len(values) > 1:
            conflicts[name] = sorted(values)
    registry_values: dict[str, set[str]] = defaultdict(set)
    for item in component:
        for key in item.registries:
            _, country, registry_id = key.split(":", 2)
            registry_values[country].add(registry_id)
    registry_conflicts = {
        country: sorted(values)
        for country, values in registry_values.items()
        if len(values) > 1
    }
    if registry_conflicts:
        conflicts["registries"] = registry_conflicts
    return conflicts


def _canonical_key(component: list[_NormalizedSubject]) -> str:
    domains = sorted({item.domain_key for item in component if item.domain_mergeable})
    if domains:
        return domains[0]
    for values in (
        sorted({f"lei:{item.lei}" for item in component if item.lei}),
        sorted({key for item in component for key in item.registries}),
        sorted({f"wikidata:{item.qid}" for item in component if item.qid}),
        sorted({f"linkedin:{item.linkedin}" for item in component if item.linkedin}),
    ):
        if values:
            return values[0]
    return min(item.source.subject_key for item in component)


def _entity_kind(component: list[_NormalizedSubject], status: str) -> str:
    if status == "quarantined":
        return "unresolved"
    kinds = {item.source.entity_kind for item in component}
    for kind in ("holding", "multibrand", "brand", "platform"):
        if kind in kinds:
            return "brand" if kind == "multibrand" else kind
    has_identity = any(item.domain_key or item.strong_keys for item in component)
    return "company" if has_identity else "unresolved"


def resolve_subjects(subjects: Iterable[Subject]) -> ResolutionResult:
    normalized = sorted(
        (_normalize_subject(subject) for subject in subjects),
        key=lambda item: item.source.subject_key,
    )
    if not normalized:
        return ResolutionResult((), (), ())
    dsu = _DisjointSet(len(normalized))
    by_key: dict[str, list[int]] = defaultdict(list)
    for index, item in enumerate(normalized):
        if item.domain_mergeable:
            by_key[item.domain_key].append(index)
        for key in item.strong_keys:
            by_key[key].append(index)
    for indexes in by_key.values():
        for other in indexes[1:]:
            dsu.union(indexes[0], other)
    components: dict[int, list[_NormalizedSubject]] = defaultdict(list)
    for index, item in enumerate(normalized):
        components[dsu.find(index)].append(item)

    entities: list[ResolvedEntity] = []
    members: list[EntityMember] = []
    policies: dict[str, DomainPolicy] = {}
    for component in sorted(components.values(), key=lambda c: c[0].source.subject_key):
        conflicts = _component_conflicts(component)
        status = "quarantined" if conflicts else "active"
        canonical = (
            f"quarantined:{min(item.source.subject_key for item in component)}"
            if conflicts else _canonical_key(component)
        )
        golden_id = stable_uuid("golden", canonical)
        entity_keys = tuple(sorted({key for item in component for key in item.all_keys}))
        subject_keys = tuple(item.source.subject_key for item in component)
        conflict_evidence = {
            "conflicts": conflicts,
            "subjects": list(subject_keys),
        } if conflicts else {}
        entities.append(ResolvedEntity(
            golden_id=golden_id,
            canonical_key=canonical,
            status=status,
            entity_kind=_entity_kind(component, status),
            entity_keys=entity_keys,
            subject_keys=subject_keys,
            conflict_evidence=conflict_evidence,
        ))
        for item in component:
            source = item.source
            if conflicts:
                method = "conflict"
            elif item.domain_key and len(component) > 1:
                method = "domain"
            elif item.strong_keys:
                method = "strong_id"
            else:
                method = "singleton"
            confidence = {
                "domain": 0.9, "strong_id": 1.0, "singleton": 0.0, "conflict": 0.0,
            }[method]
            members.append(EntityMember(
                member_key=source.member_key or f"subject:{source.subject_key}",
                golden_id=golden_id,
                entity_key=item.entity_key,
                ats_company_id=source.ats_company_id,
                domain_id=source.domain_id,
                link_method=method,
                link_status=status,
                confidence=confidence,
                evidence={**item.evidence, **conflict_evidence},
            ))
        for item in component:
            if not item.domain_key:
                continue
            domain = item.domain_key.removeprefix("domain:")
            source = item.source
            domain_leis = source.evidence.get("domain_leis", ())
            domain_conflict = len(domain_leis) > 1
            if conflicts or domain_conflict:
                policy = (
                    "holding"
                    if domain_conflict or "lei" in conflicts or "registries" in conflicts
                    else "shared"
                )
                evidence = conflict_evidence or {
                    "conflicts": {"lei": list(domain_leis)},
                    "subjects": [source.subject_key],
                }
                candidate = DomainPolicy(
                    domain=domain,
                    policy=policy,
                    merge_allowed=False,
                    status="quarantined",
                    reason="strong_id_conflict",
                    source="resolver",
                    evidence=evidence,
                )
            else:
                candidate = DomainPolicy(
                    domain=domain,
                    policy=source.domain_policy,
                    merge_allowed=source.merge_allowed and source.domain_policy == "normal",
                    status="active",
                    reason=None if source.merge_allowed else "domain_policy",
                    source="resolver",
                    evidence={"subjects": [source.subject_key]},
                )
            previous = policies.get(domain)
            if previous is None or (
                not candidate.merge_allowed
                and (
                    previous.merge_allowed
                    or candidate.status == "quarantined"
                    or candidate.policy != "normal"
                )
            ):
                policies[domain] = candidate
    return ResolutionResult(
        entities=tuple(sorted(entities, key=lambda item: item.canonical_key)),
        members=tuple(sorted(members, key=lambda item: item.member_key)),
        domain_policies=tuple(policies[domain] for domain in sorted(policies)),
    )


def replace_subject_registries(subject: Subject, registries,
                               domain_leis=()) -> Subject:
    """Ricostruisce il soggetto con il registro aggiornato e, se il dominio
    ha piu' LEI distinti (`domain_leis`), marcato 'holding'/non mergeabile:
    e' la politica 'dominio con LEI in conflitto' del build."""
    conflict = len(domain_leis) > 1
    evidence = dict(subject.evidence)
    if conflict:
        evidence["domain_leis"] = list(domain_leis)
    return Subject(
        subject_key=subject.subject_key, domain=subject.domain, lei=subject.lei,
        wikidata_qid=subject.wikidata_qid, linkedin=subject.linkedin,
        registries=tuple(registries), member_key=subject.member_key,
        ats_company_id=subject.ats_company_id, domain_id=subject.domain_id,
        domain_policy="holding" if conflict else subject.domain_policy,
        merge_allowed=False if conflict else subject.merge_allowed,
        entity_kind=subject.entity_kind, evidence=evidence,
    )


def subjects_from_ats_rows(rows: Iterable[Mapping[str, Any]]) -> list[Subject]:
    subjects = []
    for row in rows:
        platform = str(row["platform_id"])
        slug = str(row["slug"])
        company_id = str(row["company_id"])
        source_type = str(row.get("source_type") or "direct")
        registries = ()
        if row.get("registry_country") and row.get("registry_id"):
            registries = ((str(row["registry_country"]), str(row["registry_id"])),)
        subjects.append(Subject(
            subject_key=f"tenant:{platform}:{slug}",
            domain=row.get("site_domain") or row.get("logo_domain"),
            lei=row.get("lei"),
            wikidata_qid=row.get("wikidata_qid"),
            linkedin=row.get("linkedin_url"),
            registries=registries,
            member_key=f"ats:{company_id}",
            ats_company_id=company_id,
            domain_policy="normal" if source_type == "direct" else "platform",
            merge_allowed=source_type == "direct",
            entity_kind="company" if source_type == "direct" else "platform",
            evidence={"source_type": source_type},
        ))
    return subjects
