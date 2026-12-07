import socket
import uuid

import pytest

from nivult.ats.company_resolution import (
    Subject,
    domain_key,
    linkedin_url,
    normalize_lei,
    normalize_linkedin_slug,
    normalize_registry_key,
    normalize_wikidata_qid,
    resolve_subjects,
    stable_uuid,
)
from nivult.domain_guard import DomainReject, inspect_domain


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


def valid_lei(base: str) -> str:
    assert len(base) == 18
    expanded = "".join(
        str(ord(char) - 55) if char.isalpha() else char for char in base
    ) + "00"
    return base + f"{98 - int(expanded) % 97:02d}"


LEI_ONE = valid_lei("ABCDEFGHIJKLMNOPQR")
LEI_TWO = valid_lei("ZYXWVUTSRQPONMLKJI")


def test_domain_guard_valid_and_rejected_with_evidence():
    key, evidence = domain_key("https://careers.example.co.uk/jobs")
    assert key == "domain:example.co.uk"
    assert evidence == {"host": "careers.example.co.uk"}

    rejected, evidence = domain_key("https://acme.myworkdayjobs.com/en-US/job")
    assert rejected is None
    assert evidence["reject"] == "hosted_ats"
    result = resolve_subjects([
        Subject("tenant:workday:a", domain="acme.myworkdayjobs.com"),
        Subject("tenant:workday:b", domain="acme.myworkdayjobs.com"),
    ])
    assert len(result.entities) == 2
    assert all(
        member.evidence["domain"]["reject"] == "hosted_ats"
        for member in result.members
    )


@pytest.mark.parametrize("domain", [
    "adp.com", "applicantstack.com", "catsone.com", "crelate.com", "csod.com",
    "freshteam.com", "greenhouse.io", "heavenhr.com", "hirehive.com",
    "hiringthing.com", "homerun.co", "hr4you.org", "inhire.app", "intervieweb.it",
    "jobbnorge.no", "jobscore.com", "jobsoid.com", "pinpointhq.com", "pyjamahr.com",
    "rippling.com", "softgarden.de", "softgarden.io", "taleez.com", "traffit.com",
    "trakstar.com", "ultipro.com", "zohorecruit.eu",
])
def test_platform_domains_never_merge_tenants(domain):
    result = inspect_domain(domain)
    assert result.domain is None
    assert result.reject == (
        DomainReject.JOB_BOARD if domain == "jobbnorge.no" else DomainReject.HOSTED_ATS
    )


def test_hiringthing_tenants_stay_separate():
    result = resolve_subjects([
        Subject("tenant:hiringthing:sharon-cutwell", domain="hiringthing.com"),
        Subject("tenant:hiringthing:carefieldpleasanton", domain="hiringthing.com"),
    ])
    assert len(result.entities) == 2
    assert {entity.canonical_key for entity in result.entities} == {
        "tenant:hiringthing:sharon-cutwell", "tenant:hiringthing:carefieldpleasanton",
    }


def test_real_lei_mod_97_10_does_not_require_00_in_positions_5_6():
    real = "7LTWFZYICNSX8D621K86"
    assert real[4:6] != "00"
    assert normalize_lei(real) == real
    assert normalize_lei(real[:-1] + "0") is None
    assert normalize_lei("not-a-lei") is None
    assert LEI_ONE[4:6] != "00"
    assert normalize_lei(LEI_ONE) == LEI_ONE


def test_linkedin_only_company_and_qid_exact():
    for value in (
        "https://www.linkedin.com/company/Acme/",
        "linkedin.com/company/acme",
        "www.linkedin.com/company/acme/?trk=test",
        "https://linkedin.com/company/acme#about",
    ):
        assert normalize_linkedin_slug(value) == "acme"
    assert linkedin_url("acme") == "https://www.linkedin.com/company/acme"
    for path in ("school", "jobs", "showcase"):
        assert normalize_linkedin_slug(f"https://www.linkedin.com/{path}/acme") is None
    assert normalize_linkedin_slug("https://linkedin.com.evil.test/company/acme") is None
    assert normalize_wikidata_qid("Q42") == "Q42"
    assert normalize_wikidata_qid("Q0") is None
    assert normalize_wikidata_qid("q42") is None


def test_registry_normalization_by_country():
    assert normalize_registry_key("fr", "123 456 789") == "registry:FR:123456789"
    assert normalize_registry_key("FR", "1234") is None
    assert normalize_registry_key("US", "320193") == "registry:US:0000320193"
    assert normalize_registry_key("GB", "ab 123456") == "registry:GB:AB123456"


def test_transitive_component_conflict_quarantines_all_members():
    result = resolve_subjects([
        Subject("tenant:ats:a", domain="shared.com", lei=LEI_ONE),
        Subject(
            "tenant:ats:b",
            domain="shared.com",
            linkedin="https://www.linkedin.com/company/acme",
        ),
        Subject(
            "tenant:ats:c",
            linkedin="https://www.linkedin.com/company/acme",
            lei=LEI_TWO,
        ),
    ])
    assert len(result.entities) == 1
    entity = result.entities[0]
    assert entity.status == "quarantined"
    assert entity.entity_kind == "unresolved"
    assert set(entity.conflict_evidence["conflicts"]["lei"]) == {LEI_ONE, LEI_TWO}
    assert len(result.members) == 3
    assert {member.golden_id for member in result.members} == {entity.golden_id}
    assert {member.link_status for member in result.members} == {"quarantined"}
    assert result.domain_policies[0].policy == "holding"
    assert not result.domain_policies[0].merge_allowed


def test_qid_conflict_and_multibrand_policy():
    conflict = resolve_subjects([
        Subject("tenant:ats:a", domain="brands.com", wikidata_qid="Q1"),
        Subject("tenant:ats:b", domain="brands.com", wikidata_qid="Q2"),
    ])
    assert conflict.entities[0].status == "quarantined"
    assert conflict.domain_policies[0].policy == "shared"

    multibrand = resolve_subjects([
        Subject(
            "tenant:ats:a",
            domain="brands.com",
            domain_policy="multibrand",
            merge_allowed=False,
        ),
        Subject(
            "tenant:ats:b",
            domain="brands.com",
            domain_policy="multibrand",
            merge_allowed=False,
        ),
    ])
    assert len(multibrand.entities) == 2
    assert multibrand.domain_policies[0].policy == "multibrand"
    assert not multibrand.domain_policies[0].merge_allowed


def test_registry_conflict_on_whole_domain_component():
    result = resolve_subjects([
        Subject("tenant:ats:a", domain="registry.com", registries=(("FR", "123456789"),)),
        Subject("tenant:ats:b", domain="registry.com", registries=(("FR", "987654321"),)),
    ])
    assert result.entities[0].status == "quarantined"
    assert result.entities[0].conflict_evidence["conflicts"]["registries"] == {
        "FR": ["123456789", "987654321"]
    }


def test_no_domain_never_merges_by_name_and_country():
    evidence = {"name": "Acme", "country": "IT"}
    result = resolve_subjects([
        Subject("tenant:ats:a", evidence=evidence),
        Subject("tenant:ats:b", evidence=evidence),
    ])
    assert len(result.entities) == 2

    strong = resolve_subjects([
        Subject("tenant:ats:a", lei=LEI_ONE),
        Subject("tenant:ats:b", lei=LEI_ONE),
    ])
    assert len(strong.entities) == 1
    assert strong.entities[0].canonical_key == f"lei:{LEI_ONE}"


def test_input_permutation_preserves_ids_and_rows():
    subjects = [
        Subject("tenant:ats:b", domain="example.com", wikidata_qid="Q42"),
        Subject("tenant:ats:a", domain="https://www.example.com/careers"),
        Subject("tenant:ats:c", linkedin="https://www.linkedin.com/company/acme"),
    ]
    first = resolve_subjects(subjects)
    second = resolve_subjects(reversed(subjects))
    assert first == second
    assert stable_uuid("golden", "domain:example.com") == first.entities[0].golden_id
    assert uuid.UUID(first.entities[0].golden_id).version == 5


def test_non_mergeable_domains_have_unique_ids_and_claim_keys():
    subjects = [
        Subject("tenant:direct:acme", domain="HTTPS://WWW.EXAMPLE.COM/careers"),
        Subject(
            "tenant:platform:acme", domain="example.com", domain_policy="platform",
            merge_allowed=False, entity_kind="platform",
        ),
        Subject(
            "tenant:holding:acme", domain="example.com", domain_policy="holding",
            merge_allowed=False, entity_kind="holding", lei=LEI_ONE,
        ),
    ]
    first = resolve_subjects(subjects)
    second = resolve_subjects(reversed(subjects))
    assert first == second
    assert len(first.entities) == 3
    assert len({entity.golden_id for entity in first.entities}) == 3
    by_subject = {
        entity.subject_keys[0]: entity
        for entity in first.entities
    }
    assert by_subject["tenant:direct:acme"].canonical_key == "domain:example.com"
    assert by_subject["tenant:platform:acme"].canonical_key == "tenant:platform:acme"
    assert by_subject["tenant:holding:acme"].canonical_key == f"lei:{LEI_ONE}"
    assert "domain:example.com" in by_subject["tenant:direct:acme"].entity_keys
    assert "domain:example.com" not in by_subject["tenant:platform:acme"].entity_keys
    assert "domain:example.com" not in by_subject["tenant:holding:acme"].entity_keys


def test_many_ats_members_map_to_one_golden():
    first_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "ats-a"))
    second_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "ats-b"))
    result = resolve_subjects([
        Subject(
            "tenant:greenhouse:acme",
            domain="example.com",
            member_key=f"ats:{first_id}",
            ats_company_id=first_id,
        ),
        Subject(
            "tenant:lever:acme",
            domain="example.com",
            member_key=f"ats:{second_id}",
            ats_company_id=second_id,
        ),
    ])
    assert len(result.entities) == 1
    assert len(result.members) == 2
    assert {member.golden_id for member in result.members} == {
        result.entities[0].golden_id
    }
