"""Catalogo conciso di skill ESCO 1.2.1 e vocabolario granulare Nivult.

Sono ammessi soltanto i livelli di riuso ESCO occupation-specific,
sector-specific e cross-sector. Le skill transversali e gli URI della
transversalSkillsCollection (Bertelsmann CC BY-SA) restano sempre esclusi.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import Path

ESCO_VERSION = "1.2.1"
REUSE_LEVELS = frozenset({"occupation-specific", "sector-specific", "cross-sector"})
ONET_TYPES = frozenset({"essential", "transferable", "knowledge"})
MAX_WORDS = 3
MAX_LABEL_CHARS = 80

VOCABOLARIO_GRANULARE = (
    "python", "java", "javascript", "typescript", "react", "angular", "vue",
    "node.js", "c#", ".net", "c++", "golang", "rust", "php", "ruby", "swift",
    "kotlin", "sql", "postgresql", "mysql", "mongodb", "redis", "kafka",
    "aws", "azure", "gcp", "docker", "kubernetes", "terraform", "linux",
    "git", "ci/cd", "devops", "machine learning", "deep learning", "pytorch",
    "tensorflow", "data science", "power bi", "tableau", "excel", "sap",
    "salesforce", "etl", "spark", "hadoop", "api", "graphql", "microservices",
    "html", "css", "django", "flask", "spring", "laravel", "selenium",
    "cypress", "jira", "scrum", "agile", "kanban", "crm", "seo", "sem",
    "google ads", "facebook ads", "content marketing", "copywriting",
    "e-commerce", "shopify", "wordpress", "photoshop", "illustrator", "figma",
    "indesign", "autocad", "solidworks", "revit", "project management", "prince2",
    "pmp", "lean", "six sigma", "controlling", "contabilità", "accounting",
    "payroll", "recruiting", "customer service", "call center", "b2b", "b2c",
    "crm dynamics", "infermiere", "nursing", "oss", "physiotherapie",
    "fisioterapia", "pflege", "caregiver", "first aid", "plc", "siemens", "cnc",
    "saldatura", "welding", "elettricista", "electrician", "hvac", "forklift",
    "muletto", "cariste", "gru", "manutenzione", "maintenance",
    "quality assurance", "iso 9001", "haccp", "gmp", "logistics", "supply chain",
    "warehouse", "wms", "english", "inglese", "französisch", "deutsch", "tedesco",
    "français", "spagnolo", "español", "italiano", "dutch", "nederlands",
    "snowflake", "databricks", "dbt", "airflow", "elasticsearch", "redshift",
    "bigquery", "looker", "qlik", "sas", "matlab", "scala", "perl", "bash",
    "powershell", "vmware", "citrix", "active directory", "jenkins", "gitlab",
    "github actions", "ansible", "puppet", "prometheus", "grafana", "splunk",
    "datadog", "cybersecurity", "penetration testing", "siem", "firewall", "cisco",
    "voip", "intune", "jamf", "servicenow", "sharepoint", "dynamics 365",
    "netsuite", "peoplesoft", "abap", "fiori", "s/4hana", "next.js", "nuxt",
    "svelte", "tailwind", "sass", "redux", "fastapi", "unity", "unreal", "blender",
    "after effects", "embedded", "verilog", "vhdl", "fpga", "iot", "mqtt",
    "opencv", "nlp", "llm", "generative ai", "rag", "computer vision",
    "react native", "flutter", "ios", "android", "ifrs", "gaap", "sox", "kyc",
    "aml", "treasury", "audit", "quickbooks", "xero", "stripe", "hubspot",
    "marketo", "lead generation", "cold calling", "google analytics", "ga4",
    "linkedin ads", "tiktok ads", "mailchimp", "klaviyo", "icu", "phlebotomy",
    "cpr", "acls", "bls", "radiology", "pharmacy", "dental", "veterinary",
    "telemetry", "tig", "mig", "blueprint reading", "osha", "crane", "scaffolding",
    "plumbing", "carpentry", "solar", "refrigeration", "cdl", "catia", "ansys",
    "gd&t", "injection molding", "kaizen", "5s", "tpm", "fmea", "ppap", "barista",
    "food safety", "servsafe", "sommelier", "mandarin", "arabic", "português",
    "polski", "japanese", "korean", "svenska", "norsk", "dansk", "gdpr", "hris",
    "onboarding",
)

_SKILLS_FIELDS = frozenset({"conceptUri", "reuseLevel", "preferredLabel", "altLabels"})
_COLLECTION_FIELDS = frozenset({"conceptUri"})
_PROCEDURAL_STARTS = frozenset({
    "advise", "analyse", "analyze", "apply", "assess", "assist", "check", "clean",
    "communicate", "compile", "comply", "conduct", "coordinate", "create",
    "demonstrate", "design", "develop", "diagnose", "document", "drive", "ensure",
    "estimate", "evaluate", "execute", "follow", "handle", "identify", "implement",
    "inspect", "install", "interact", "interpret", "lead", "liaise", "maintain",
    "make", "manage", "monitor", "operate", "organise", "organize", "perform", "plan",
    "prepare", "process", "produce", "promote", "provide", "record", "repair",
    "report", "resolve", "review", "supervise", "support", "teach", "test", "train",
    "undertake", "use", "using", "utilise", "utilize", "verify", "work", "write",
})
_PROCEDURAL_PREFIXES = (
    "ability to ", "according to ", "compliance with ", "in accordance with ",
    "knowledge of ", "principles of ",
)
_BUREAUCRATIC_SUFFIXES = frozenset({
    "directives", "guidelines", "legislation", "policies", "procedures", "regulations",
    "requirements", "standards",
})
_SPACE = re.compile(r"\s+")


def normalizza(valore: str) -> str:
    """Forma Unicode stabile usata per deduplica, confronti e ID."""
    return _SPACE.sub(" ", unicodedata.normalize("NFKC", valore).casefold()).strip()


def _pulisci_etichetta(valore: object) -> str | None:
    if not isinstance(valore, str) or "\\n" in valore or "\\r" in valore:
        return None
    label = _SPACE.sub(" ", unicodedata.normalize("NFKC", valore)).strip(" \t\r\n;,")
    if not label or len(label) > MAX_LABEL_CHARS or not 1 <= len(label.split()) <= MAX_WORDS:
        return None
    normalized = normalizza(label)
    first = normalized.split(" ", 1)[0].strip(".,:;!?()[]{}")
    procedural = first in _PROCEDURAL_STARTS and normalized != "lead generation"
    if procedural or normalized.startswith(_PROCEDURAL_PREFIXES):
        return None
    words = normalized.split()
    if words[-1] in _BUREAUCRATIC_SUFFIXES or "health and safety" in normalized:
        return None
    return label


def _digest(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:20]
    return f"{prefix}_{digest}"


def skill_id(label: str) -> str:
    return _digest("skill", normalizza(label))


def alias_id(skill: str, label: str) -> str:
    return _digest("alias", skill, normalizza(label))


def _record(label: str, source: str) -> dict:
    return {
        "id": skill_id(label),
        "label": label,
        "normalized": normalizza(label),
        "aliases": [],
        "sources": [source],
    }


def _merge(records: Iterable[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for record in records:
        grouped.setdefault(record["normalized"], []).append(record)

    merged = []
    for normalized, versions in grouped.items():
        label = min((v["label"] for v in versions), key=lambda s: (s.casefold(), s))
        aliases: dict[str, set[str]] = {}
        for version in versions:
            for alias in version.get("aliases", []):
                aliases.setdefault(alias["normalized"], set()).add(alias["label"])
        result = _record(label, "esco")
        result.update({
            "esco_uris": sorted({u for v in versions for u in v.get("esco_uris", [])}),
            "reuse_levels": sorted({r for v in versions for r in v.get("reuse_levels", [])}),
            "sources": sorted({s for v in versions for s in v["sources"]}),
        })
        result["aliases"] = [
            {"id": alias_id(result["id"], label), "label": label, "normalized": norm}
            for norm, labels in aliases.items()
            if norm != normalized
            for label in [min(labels, key=lambda s: (s.casefold(), s))]
        ]
        merged.append(result)

    canonical = {skill["normalized"]: skill["id"] for skill in merged}
    alias_owners: dict[str, set[str]] = {}
    for skill in merged:
        for alias in skill["aliases"]:
            alias_owners.setdefault(alias["normalized"], set()).add(skill["id"])
    for skill in merged:
        skill["aliases"] = sorted(
            (
                alias for alias in skill["aliases"]
                if len(alias_owners[alias["normalized"]]) == 1
                and canonical.get(alias["normalized"], skill["id"]) == skill["id"]
            ),
            key=lambda alias: (alias["normalized"], alias["id"]),
        )
        for empty in ("esco_uris", "reuse_levels"):
            if not skill[empty]:
                del skill[empty]
    return sorted(merged, key=lambda skill: (skill["normalized"], skill["id"]))


def _rows(path: str | Path, required: frozenset[str], name: str) -> Iterable[dict[str, str]]:
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or ())
        missing = required - fields
        if missing:
            raise ValueError(f"{name}: colonne obbligatorie mancanti: {sorted(missing)}")
        yield from reader


def carica_esco(
    skills_csv: str | Path,
    transversal_csv: str | Path,
) -> list[dict]:
    """Legge i due CSV ESCO; errori di schema o esclusioni incomplete sono fatali."""
    transversal = {
        (row.get("conceptUri") or "").strip()
        for row in _rows(transversal_csv, _COLLECTION_FIELDS, "transversalSkillsCollection_en.csv")
    }
    transversal.discard("")
    if not transversal:
        raise ValueError("transversalSkillsCollection_en.csv vuota: caricamento fail-closed")

    records = []
    for row in _rows(skills_csv, _SKILLS_FIELDS, "skills_en.csv"):
        reuse = (row.get("reuseLevel") or "").strip().casefold()
        uri = (row.get("conceptUri") or "").strip()
        if reuse not in REUSE_LEVELS or not uri or uri in transversal:
            continue
        label = _pulisci_etichetta(row.get("preferredLabel"))
        if label is None:
            continue
        record = _record(label, "esco")
        record["esco_uris"] = [uri]
        record["reuse_levels"] = [reuse]
        seen = {record["normalized"]}
        for raw_alias in (row.get("altLabels") or "").split("\n"):
            alias = _pulisci_etichetta(raw_alias)
            if alias is None or normalizza(alias) in seen:
                continue
            seen.add(normalizza(alias))
            record["aliases"].append({
                "id": alias_id(record["id"], alias),
                "label": alias,
                "normalized": normalizza(alias),
            })
        records.append(record)
    return _merge(records)


def pulisci_vocabolario(
    vocabolario: Iterable[str] = VOCABOLARIO_GRANULARE,
) -> list[dict]:
    """Filtra e normalizza `_SKILLS` (o un vocabolario equivalente) senza importarlo."""
    records = []
    seen = set()
    for value in vocabolario:
        label = _pulisci_etichetta(value)
        if label is None or normalizza(label) in seen:
            continue
        seen.add(normalizza(label))
        records.append(_record(label, "vocabulary"))
    return _merge(records)


def costruisci_catalogo(
    skills_csv: str | Path,
    transversal_csv: str | Path,
    *,
    vocabolario: Iterable[str] = VOCABOLARIO_GRANULARE,
    onet_anchors: Iterable[Mapping[str, object]] = (),
) -> list[dict]:
    records = [*carica_esco(skills_csv, transversal_csv), *pulisci_vocabolario(vocabolario)]
    return ancora_onet(_merge(records), onet_anchors)


def ancora_onet(
    skills: list[dict],
    anchors: Iterable[Mapping[str, object]],
) -> list[dict]:
    """Aggiunge anchor O*NET a voci esistenti, senza creare alcuna nuova skill."""
    index = {}
    for skill in skills:
        index[skill["normalized"]] = skill
        for alias in skill.get("aliases", []):
            index[alias["normalized"]] = skill
    for anchor in anchors:
        raw_name = anchor.get("name") or anchor.get("label") or anchor.get("preferredLabel")
        raw_type = anchor.get("type") or anchor.get("category") or anchor.get("relation")
        raw_id = anchor.get("id") or anchor.get("uri") or anchor.get("conceptUri")
        if not isinstance(raw_name, str) or not isinstance(raw_type, str) or raw_id is None:
            continue
        kind = raw_type.strip().casefold()
        skill = index.get(normalizza(raw_name))
        if kind not in ONET_TYPES or skill is None or not str(raw_id).strip():
            continue
        item = {"id": str(raw_id).strip(), "type": kind}
        skill.setdefault("onet", [])
        if item not in skill["onet"]:
            skill["onet"].append(item)
            skill["onet"].sort(key=lambda value: (value["type"], value["id"]))
    return skills


def metriche_snapshot(skills: list[dict], json_bytes: int | None = None) -> dict:
    metrics = {
        "skills": len(skills),
        "aliases": sum(len(skill.get("aliases", [])) for skill in skills),
        "onet_anchors": sum(len(skill.get("onet", [])) for skill in skills),
    }
    if json_bytes is not None:
        metrics["json_bytes"] = json_bytes
        metrics["bytes_per_skill"] = round(json_bytes / len(skills), 2) if skills else 0
    return metrics


def materializza_snapshot(
    destinazione: str | Path,
    skills_csv: str | Path,
    transversal_csv: str | Path,
    *,
    vocabolario: Iterable[str] = VOCABOLARIO_GRANULARE,
    onet_anchors: Iterable[Mapping[str, object]] = (),
) -> dict:
    """Scrive JSON compatto e deterministico e restituisce conteggi e dimensione reale."""
    skills = costruisci_catalogo(
        skills_csv,
        transversal_csv,
        vocabolario=vocabolario,
        onet_anchors=onet_anchors,
    )
    payload = {
        "schema_version": 1,
        "esco_version": ESCO_VERSION,
        "transversal_excluded": True,
        "metrics": metriche_snapshot(skills),
        "skills": skills,
    }
    data = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    output = Path(destinazione)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data)
    return {"path": str(output), **metriche_snapshot(skills, len(data))}
