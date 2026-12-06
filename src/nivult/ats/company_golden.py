"""Golden Record Builder deterministico su DuckDB."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .company_claims import (
    CLAIM_COLUMNS,
    VERIFICATION_RANK,
    Claim,
    claims_to_duckdb,
    priority_for,
    source_family,
)
from .company_resolution import ResolutionResult, stable_uuid

BUILDER_VERSION = "1.2.0"
GOLDEN_ATTRIBUTES = (
    "primary_domain", "trade_name", "legal_name", "hq_country", "hq_region",
    "hq_city", "industry", "headcount", "size_range", "founded_date",
    "description", "linkedin_url", "lei", "wikidata_qid", "registry_key", "logo_url",
)
GOLDEN_COLUMNS = (
    "golden_id", "canonical_key", "status", "entity_kind", "merged_into",
    "primary_domain", "trade_name", "legal_name", "hq_country", "hq_region",
    "hq_city", "industry", "headcount", "headcount_scope", "size_range",
    "founded_date", "founded_precision", "description", "linkedin_url", "lei",
    "wikidata_qid", "registry_country", "registry_id", "logo_url", "lineage",
    "builder_version", "content_hash", "built_at",
)
MEMBER_COLUMNS = (
    "member_key", "golden_id", "entity_key", "ats_company_id", "domain_id",
    "link_method", "link_status", "confidence", "evidence", "linked_at",
)
POLICY_COLUMNS = (
    "domain", "policy", "merge_allowed", "status", "reason", "source",
    "evidence", "updated_at",
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return json.loads(value or "{}")


def _value(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _scope(source: str, evidence: Mapping[str, Any]) -> str:
    scope = evidence.get("scope")
    if scope in {"group", "legal_entity", "self_declared", "derived", "unknown"}:
        return str(scope)
    family = source_family(source)
    if family == "registry":
        return "legal_entity"
    if family == "ats":
        return "self_declared"
    if family == "jobs":
        return "derived"
    return "group" if family in {"esef", "wikidata", "site", "pdl"} else "unknown"


def _priority(attribute: str, source: str, stored: int) -> int:
    if source_family(source) == "steward":
        return 32767
    return stored or priority_for(attribute, source)


@dataclass(frozen=True, slots=True)
class BuildResult:
    golden: tuple[Mapping[str, Any], ...]
    members: tuple[Mapping[str, Any], ...]
    domain_policies: tuple[Mapping[str, Any], ...]
    merges: Mapping[str, str]


class GoldenBuilder:
    def __init__(self, con, *, builder_version: str = BUILDER_VERSION):
        self.con = con
        self.builder_version = builder_version

    def build(
        self,
        claims: Iterable[Claim | Mapping[str, Any]],
        resolution: ResolutionResult,
        *,
        changed_entity_keys: Iterable[str] | None = None,
        claims_table: str | None = None,
    ) -> BuildResult:
        if changed_entity_keys is None:
            affected = {entity.golden_id for entity in resolution.entities}
        else:
            affected = resolution.affected_golden_ids(changed_entity_keys)
        if not affected:
            return BuildResult((), (), (), {})
        entities = [entity for entity in resolution.entities if entity.golden_id in affected]
        mapping = {
            key: entity.golden_id
            for entity in entities
            for key in entity.entity_keys
        }
        suffix = uuid.uuid4().hex
        temporary_claims = claims_table is None
        if temporary_claims:
            claims_table = f"wp12_claims_{suffix}"
        map_table = f"wp12_map_{suffix}"
        priority_fn = f"wp12_priority_{suffix}"
        try:
            if temporary_claims:
                claims_to_duckdb(self.con, claims, claims_table)
            self.con.execute(f"CREATE TEMP TABLE {map_table} (entity_key VARCHAR, golden_id UUID)")
            self.con.executemany(
                f"INSERT INTO {map_table} VALUES (?, ?)",
                sorted(mapping.items()),
            )
            self.con.create_function(
                priority_fn,
                _priority,
                parameters=["VARCHAR", "VARCHAR", "SMALLINT"],
                return_type=int,
                null_handling="SPECIAL",
            )
            winners_sql = f"""
                WITH eligible AS (
                  SELECT c.*, m.golden_id,
                         {priority_fn}(c.attribute, c.source, c.priority) AS effective_priority
                    FROM {claims_table} c
                    JOIN {map_table} m USING (entity_key)
                   WHERE c.status = 'active'
                     AND c.verification <> 'rejected'
                     AND c.normalization_version = ?
                     AND c.value_type <> 'null'
                     AND (c.value_text IS NULL OR trim(c.value_text) <> '')
                )
                SELECT {', '.join(CLAIM_COLUMNS)}, golden_id, effective_priority
                  FROM eligible e
                 QUALIFY row_number() OVER (
                   PARTITION BY golden_id, attribute
                   ORDER BY effective_priority DESC,
                            CASE verification
                              WHEN 'steward' THEN {VERIFICATION_RANK['steward']}
                              WHEN 'registry_verified' THEN {VERIFICATION_RANK['registry_verified']}
                              WHEN 'domain_verified' THEN {VERIFICATION_RANK['domain_verified']}
                              WHEN 'source_verified' THEN {VERIFICATION_RANK['source_verified']}
                              ELSE {VERIFICATION_RANK['unverified']}
                            END DESC,
                            completeness DESC,
                            observed_at DESC NULLS LAST,
                            source_record_id ASC,
                            value_hash ASC
                 ) = 1
            """
            cursor = self.con.execute(winners_sql, [self.builder_version])
            columns = [item[0] for item in cursor.description]
            winners = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
        finally:
            if temporary_claims:
                self.con.execute(f"DROP TABLE IF EXISTS {claims_table}")
            self.con.execute(f"DROP TABLE IF EXISTS {map_table}")
        return self._assemble(entities, resolution, winners)

    def _assemble(
        self,
        entities,
        resolution: ResolutionResult,
        winners: list[dict[str, Any]],
    ) -> BuildResult:
        by_golden: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for winner in winners:
            by_golden[str(winner["golden_id"])].append(winner)
        golden_rows = []
        built_by_golden = {}
        for entity in sorted(entities, key=lambda item: item.canonical_key):
            row: dict[str, Any] = {
                "golden_id": entity.golden_id,
                "canonical_key": entity.canonical_key,
                "status": entity.status,
                "entity_kind": entity.entity_kind,
                "merged_into": None,
                "primary_domain": None,
                "trade_name": None,
                "legal_name": None,
                "hq_country": None,
                "hq_region": None,
                "hq_city": None,
                "industry": None,
                "headcount": None,
                "headcount_scope": None,
                "size_range": None,
                "founded_date": None,
                "founded_precision": None,
                "description": None,
                "linkedin_url": None,
                "lei": None,
                "wikidata_qid": None,
                "registry_country": None,
                "registry_id": None,
                "logo_url": None,
                "builder_version": self.builder_version,
            }
            lineage = {}
            observed = []
            for claim in sorted(
                by_golden.get(entity.golden_id, []),
                key=lambda item: item["attribute"],
            ):
                attribute = claim["attribute"]
                value = _value(claim["value_json"])
                evidence = _object(claim["evidence"])
                if attribute == "headcount":
                    row["headcount"] = int(value)
                    row["headcount_scope"] = _scope(claim["source"], evidence)
                elif attribute == "founded_date":
                    row["founded_date"] = value
                    row["founded_precision"] = evidence.get("precision") or (
                        "year" if source_family(claim["source"]) == "pdl" else "day"
                    )
                elif attribute == "registry_key":
                    row["registry_country"], row["registry_id"] = str(value).split(":", 1)
                elif attribute in GOLDEN_ATTRIBUTES:
                    row[attribute] = value
                if claim["observed_at"] is not None:
                    observed.append(claim["observed_at"])
                lineage[attribute] = {
                    "claim_id": str(claim["claim_id"]),
                    "source": claim["source"],
                    "source_record_id": claim["source_record_id"],
                    "observed_at": _iso(claim["observed_at"]),
                    "priority": int(claim["effective_priority"]),
                    "verification": claim["verification"],
                    "completeness": int(claim["completeness"]),
                    "value_hash": claim["value_hash"],
                    "evidence": evidence,
                }
            built_at = max(observed) if observed else dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
            built_at = (
                built_at.replace(tzinfo=dt.UTC)
                if built_at.tzinfo is None else built_at.astimezone(dt.UTC)
            )
            built_by_golden[entity.golden_id] = built_at
            row["lineage"] = _json(lineage)
            row["built_at"] = built_at
            hash_payload = {
                **{key: _iso(value) for key, value in row.items() if key != "content_hash"},
                "lineage_object": lineage,
            }
            row["content_hash"] = hashlib.sha256(_json(hash_payload).encode()).hexdigest()
            golden_rows.append({key: row.get(key) for key in GOLDEN_COLUMNS})

        members = []
        for member in resolution.members:
            if member.golden_id not in built_by_golden:
                continue
            members.append({
                "member_key": member.member_key,
                "golden_id": member.golden_id,
                "entity_key": member.entity_key,
                "ats_company_id": member.ats_company_id,
                "domain_id": member.domain_id,
                "link_method": member.link_method,
                "link_status": member.link_status,
                "confidence": member.confidence,
                "evidence": _json(dict(member.evidence)),
                "linked_at": built_by_golden[member.golden_id],
            })
        affected_keys = {
            key for entity in entities for key in entity.entity_keys
        }
        policies = []
        for policy in resolution.domain_policies:
            if f"domain:{policy.domain}" not in affected_keys:
                continue
            policies.append({
                "domain": policy.domain,
                "policy": policy.policy,
                "merge_allowed": policy.merge_allowed,
                "status": policy.status,
                "reason": policy.reason,
                "source": policy.source,
                "evidence": _json(dict(policy.evidence)),
                "updated_at": max(built_by_golden.values()),
            })
        return BuildResult(
            golden=tuple(golden_rows),
            members=tuple(members),
            domain_policies=tuple(policies),
            merges={},
        )


def build_golden(
    con,
    claims: Iterable[Claim | Mapping[str, Any]],
    resolution: ResolutionResult,
    *,
    changed_entity_keys: Iterable[str] | None = None,
    builder_version: str = BUILDER_VERSION,
) -> BuildResult:
    return GoldenBuilder(con, builder_version=builder_version).build(
        claims,
        resolution,
        changed_entity_keys=changed_entity_keys,
    )


def deterministic_golden_id(canonical_key: str) -> str:
    return stable_uuid("golden", canonical_key)
