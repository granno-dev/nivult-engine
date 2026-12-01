"""Importatori di tecnologie con snapshot locali verificati e fetch espliciti."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

IMPORTER_VERSION = "1"
MANIFEST_VERSION = 1
ONET_VERSION = "31"
ONET_PROVENANCE = "O*NET 31 Software Skills, U.S. Department of Labor"
ONET_LICENSE = "CC BY 4.0"
WIKIDATA_PROVENANCE = "Wikidata Query Service, direct P31 and direct labels"
WIKIDATA_LICENSE = "CC0 1.0"
CNCF_PROVENANCE = "CNCF landscape.yml"
CNCF_LICENSE = "Apache-2.0"

WIKIDATA_ENDPOINT = "https://query.wikidata.org/sparql"
WIKIDATA_HEADERS = {
    "User-Agent": "NivultSync/1.0 (https://nivult.com; info@nivult.com)",
    "Accept-Encoding": "gzip,deflate",
}
WIKIDATA_TIMEOUT = 55.0
WIKIDATA_CLASSES = {
    "languages": "Q9143",
    "dbms": "Q176165",
    "framework": "Q271680",
    "saas": "Q1254596",
    "cloud_devops": "Q483639",
}
WIKIDATA_EXCLUDED_CLASSES = (
    "Q7889",
    "Q4167410",
    "Q5",
    "Q4830453",
    "Q43229",
)


class TechSourceError(ValueError):
    pass


class LicenseError(TechSourceError):
    pass


class SnapshotError(TechSourceError):
    pass


def validate_license(value: str) -> str:
    key = re.sub(r"[\s_.-]+", "", value or "").casefold()
    if "gpl" in key or "bysa" in key:
        raise LicenseError(f"licenza non ammessa: {value}")
    licenses = {
        "ccby4": "CC BY 4.0",
        "ccby40": "CC BY 4.0",
        "creativecommonsattribution40": "CC BY 4.0",
        "cc0": "CC0 1.0",
        "cc010": "CC0 1.0",
        "creativecommonszero10": "CC0 1.0",
        "apache2": "Apache-2.0",
        "apache20": "Apache-2.0",
        "apachesolicense20": "Apache-2.0",
        "apachesolicense": "Apache-2.0",
    }
    try:
        return licenses[key]
    except KeyError as exc:
        raise LicenseError(f"licenza sconosciuta o non ammessa: {value}") from exc


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | os.PathLike[str]) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso_date(value: datetime | str | None) -> str:
    if value is None:
        return _utc_now().isoformat()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("la data del manifest deve avere un fuso orario")
        return value.astimezone(UTC).isoformat()
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("la data del manifest deve avere un fuso orario")
    return parsed.astimezone(UTC).isoformat()


def build_manifest(
    snapshot_path: str | os.PathLike[str],
    *,
    source: str,
    source_version: str,
    provenance: str,
    license: str,
    created_at: datetime | str | None = None,
) -> dict[str, Any]:
    path = Path(snapshot_path)
    if not source.strip() or not source_version.strip() or not provenance.strip():
        raise ValueError("source, source_version e provenance sono obbligatori")
    return {
        "manifest_version": MANIFEST_VERSION,
        "importer_version": IMPORTER_VERSION,
        "source": source,
        "source_version": source_version,
        "created_at": _iso_date(created_at),
        "provenance": provenance,
        "license": validate_license(license),
        "snapshot": {
            "file": path.name,
            "sha256": sha256_file(path),
            "bytes": path.stat().st_size,
        },
    }


def _write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def verify_manifest(manifest_path: str | os.PathLike[str]) -> dict[str, Any]:
    path = Path(manifest_path)
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest["manifest_version"] != MANIFEST_VERSION:
            raise SnapshotError("versione manifest non supportata")
        if not manifest["source"] or not manifest["source_version"]:
            raise SnapshotError("manifest senza fonte o versione")
        _iso_date(manifest["created_at"])
        if not manifest["provenance"]:
            raise SnapshotError("manifest senza provenance")
        validate_license(manifest["license"])
        info = manifest["snapshot"]
        if Path(info["file"]).name != info["file"]:
            raise SnapshotError("nome snapshot non valido")
        stored_path = path.parent.parent / "snapshots" / info["file"]
        snapshot_path = stored_path if stored_path.is_file() else path.parent / info["file"]
        if snapshot_path.stat().st_size != info["bytes"]:
            raise SnapshotError("dimensione snapshot diversa dal manifest")
        if sha256_file(snapshot_path) != info["sha256"]:
            raise SnapshotError("checksum snapshot diverso dal manifest")
    except SnapshotError:
        raise
    except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
        raise SnapshotError(f"manifest invalido: {path}") from exc
    return manifest


@dataclass(frozen=True, slots=True)
class LoadedSnapshot:
    source: str
    source_version: str
    records: list[dict[str, Any]]
    manifest: dict[str, Any]
    path: Path
    fallback: bool = False


class SnapshotStore:
    """Pubblica snapshot immutabili; il caricamento non usa mai la rete."""

    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root)

    def _source_dir(self, source: str) -> Path:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", source):
            raise ValueError("nome fonte non valido")
        return self.root / source

    def publish(
        self,
        source: str,
        records: Iterable[Mapping[str, Any]],
        *,
        source_version: str,
        provenance: str,
        license: str,
        created_at: datetime | str | None = None,
    ) -> Path:
        directory = self._source_dir(source)
        snapshots = directory / "snapshots"
        manifests = directory / "manifests"
        snapshots.mkdir(parents=True, exist_ok=True)
        manifests.mkdir(parents=True, exist_ok=True)
        date = _iso_date(created_at)
        payload = {
            "source": source,
            "source_version": source_version,
            "records": [dict(record) for record in records],
        }
        body = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode()
        stamp = re.sub(r"[^0-9A-Za-z]+", "", date)
        snapshot_id = f"{stamp}-{sha256_bytes(body)[:16]}"
        snapshot_path = snapshots / f"{snapshot_id}.json"
        manifest_path = manifests / f"{snapshot_id}.json"
        temporary = snapshot_path.with_suffix(".tmp")
        temporary.write_bytes(body)
        os.replace(temporary, snapshot_path)
        manifest = build_manifest(
            snapshot_path,
            source=source,
            source_version=source_version,
            provenance=provenance,
            license=license,
            created_at=date,
        )
        _write_json_atomic(manifest_path, manifest)
        _write_json_atomic(directory / "current.json", {"manifest": manifest_path.name})
        return manifest_path

    def _candidates(self, source: str) -> list[tuple[Path, bool]]:
        directory = self._source_dir(source)
        current = directory / "current.json"
        candidates: list[tuple[Path, bool]] = []
        pointed: Path | None = None
        try:
            pointer = json.loads(current.read_text(encoding="utf-8"))
            name = pointer["manifest"]
            if Path(name).name != name:
                raise SnapshotError("puntatore snapshot non valido")
            pointed = directory / "manifests" / name
            candidates.append((pointed, False))
        except (OSError, KeyError, TypeError, json.JSONDecodeError, SnapshotError):
            pass
        manifests = directory / "manifests"
        for path in sorted(manifests.glob("*.json"), reverse=True):
            if path != pointed:
                candidates.append((path, True))
        return candidates

    def load(self, source: str) -> LoadedSnapshot:
        found = False
        for manifest_path, fallback in self._candidates(source):
            found = True
            try:
                manifest = verify_manifest(manifest_path)
                if manifest["source"] != source:
                    raise SnapshotError("fonte diversa nel manifest")
                snapshot_path = manifest_path.parent.parent / "snapshots" / manifest[
                    "snapshot"
                ]["file"]
                payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
                if payload["source"] != source or payload["source_version"] != manifest[
                    "source_version"
                ]:
                    raise SnapshotError("metadati snapshot incoerenti")
                records = payload["records"]
                if not isinstance(records, list):
                    raise SnapshotError("records snapshot non validi")
                return LoadedSnapshot(
                    source=source,
                    source_version=manifest["source_version"],
                    records=records,
                    manifest=manifest,
                    path=snapshot_path,
                    fallback=fallback,
                )
            except (OSError, KeyError, TypeError, json.JSONDecodeError, SnapshotError):
                continue
        if found:
            raise SnapshotError(f"nessuno snapshot integro per {source}")
        raise FileNotFoundError(f"nessuno snapshot pubblicato per {source}")


def load_snapshot(root: str | os.PathLike[str], source: str) -> LoadedSnapshot:
    return SnapshotStore(root).load(source)


def _read_text(source: Any) -> str:
    if hasattr(source, "read"):
        data = source.read()
    elif isinstance(source, bytes):
        data = source
    elif isinstance(source, os.PathLike):
        data = Path(source).read_bytes()
    elif isinstance(source, str) and ("\n" in source or "\r" in source):
        return source.lstrip("\ufeff")
    elif isinstance(source, str):
        data = Path(source).read_bytes()
    else:
        raise TypeError("sorgente testuale non supportata")
    if isinstance(data, str):
        return data.lstrip("\ufeff")
    return bytes(data).decode("utf-8-sig")


def _header(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lstrip("\ufeff")).casefold()


def _cell(row: Mapping[str, Any], *names: str) -> str:
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


_ONET_GENERIC = frozenset({
    "all",
    "application software",
    "applications",
    "computer software",
    "general",
    "miscellaneous",
    "n/a",
    "none",
    "not otherwise classified",
    "not specified",
    "other",
    "software",
    "technology",
    "various",
    "various software",
})


def _flag(value: str) -> bool:
    return value.strip().casefold() in {"1", "true", "y", "yes"}


def parse_onet_rows(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    normalized = [{_header(key): value for key, value in row.items()} for row in rows]
    if not normalized:
        return []
    columns = set().union(*(row.keys() for row in normalized))
    if "element name" not in columns:
        raise ValueError("O*NET: manca la colonna Element Name")
    if "element id" not in columns and "commodity code" not in columns:
        raise ValueError("O*NET: manca la colonna Element ID")
    examples = {"workplace example", "example", "commodity title"}
    if not columns & examples:
        raise ValueError("O*NET: manca Workplace Example/Example/Commodity Title")
    imported: dict[tuple[str, str], dict[str, Any]] = {}
    for row in normalized:
        element_id = _cell(row, "element id", "commodity code")
        element_name = _cell(row, "element name")
        example = _cell(row, "workplace example")
        source_column = "Workplace Example"
        if not example:
            example = _cell(row, "example")
            source_column = "Example"
        if not example:
            example = _cell(row, "commodity title")
            source_column = "Commodity Title"
        key_name = example.casefold()
        if (
            not example
            or key_name in _ONET_GENERIC
            or (element_name and key_name == element_name.casefold())
        ):
            continue
        key = (element_id, key_name)
        record = imported.get(key)
        if record is None:
            imported[key] = {
                "name": example,
                "workplace_example": example,
                "element_id": element_id,
                "element_name": element_name,
                "hot_technology": _flag(_cell(row, "hot technology")),
                "in_demand": _flag(_cell(row, "in demand")),
                "source_column": source_column,
            }
        else:
            record["hot_technology"] |= _flag(_cell(row, "hot technology"))
            record["in_demand"] |= _flag(_cell(row, "in demand"))
    return list(imported.values())


def import_onet_software_skills(source: Any) -> list[dict[str, Any]]:
    text = _read_text(source)
    first_line = text.splitlines()[0] if text.splitlines() else ""
    delimiter = "\t" if "\t" in first_line else ","
    return parse_onet_rows(csv.DictReader(io.StringIO(text), delimiter=delimiter))


importa_onet = import_onet_software_skills
parse_onet = import_onet_software_skills


def build_wikidata_query(class_qid: str, *, limit: int | None = None) -> str:
    if not re.fullmatch(r"Q[1-9][0-9]*", class_qid):
        raise ValueError("class_qid deve essere un QID Wikidata")
    if limit is not None and (not isinstance(limit, int) or limit <= 0):
        raise ValueError("limit deve essere positivo")
    exclusions = "\n".join(
        f"  FILTER NOT EXISTS {{ ?item wdt:P31 wd:{qid} . }}"
        for qid in WIKIDATA_EXCLUDED_CLASSES
    )
    suffix = f"\nLIMIT {limit}" if limit is not None else ""
    return f"""PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
SELECT DISTINCT ?item ?label ?alias ?homepage ?sitelinks WHERE {{
  ?item wdt:P31 wd:{class_qid} .
  OPTIONAL {{
    ?item rdfs:label ?label .
    FILTER(LANG(?label) IN ("en", "mul"))
  }}
  OPTIONAL {{
    ?item skos:altLabel ?alias .
    FILTER(LANG(?alias) IN ("en", "mul"))
  }}
  OPTIONAL {{ ?item wdt:P856 ?homepage . }}
  OPTIONAL {{ ?item wikibase:sitelinks ?sitelinks . }}
  FILTER(BOUND(?homepage) || (BOUND(?sitelinks) && ?sitelinks > 0))
{exclusions}
}}{suffix}"""


def iter_wikidata_queries() -> Iterable[tuple[str, str]]:
    for category, qid in WIKIDATA_CLASSES.items():
        yield category, build_wikidata_query(qid)


def wikidata_client(timeout: float = WIKIDATA_TIMEOUT) -> httpx.Client:
    if not 0 < timeout <= WIKIDATA_TIMEOUT:
        raise ValueError("timeout Wikidata deve essere fra 0 e 55 secondi")
    return httpx.Client(headers=WIKIDATA_HEADERS, timeout=timeout)


def execute_wikidata_query(
    query: str,
    *,
    client: Any | None = None,
    timeout: float = WIKIDATA_TIMEOUT,
) -> dict[str, Any]:
    if not 0 < timeout <= WIKIDATA_TIMEOUT:
        raise ValueError("timeout Wikidata deve essere fra 0 e 55 secondi")
    if client is None:
        with wikidata_client(timeout) as owned:
            return execute_wikidata_query(query, client=owned, timeout=timeout)
    response = client.post(
        WIKIDATA_ENDPOINT,
        data={"query": query, "format": "json"},
        headers=WIKIDATA_HEADERS,
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), dict):
        raise TechSourceError("risposta SPARQL non valida")
    return payload


wikidata_sparql = execute_wikidata_query


def _binding_value(row: Mapping[str, Any], name: str) -> str:
    value = row.get(name) or {}
    return str(value.get("value") or "").strip()


def _binding_lang(row: Mapping[str, Any], name: str) -> str:
    value = row.get(name) or {}
    return str(value.get("xml:lang") or value.get("lang") or "").casefold()


def parse_wikidata_bindings(
    bindings: Iterable[Mapping[str, Any]],
    category: str,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in bindings:
        uri = _binding_value(row, "item")
        if not uri:
            continue
        qid = uri.rsplit("/", 1)[-1]
        item = grouped.setdefault(qid, {"labels": {}, "aliases": {}, "rows": []})
        item["rows"].append(row)
        label = _binding_value(row, "label")
        alias = _binding_value(row, "alias")
        label_lang = _binding_lang(row, "label")
        alias_lang = _binding_lang(row, "alias")
        if label and label_lang in {"en", "mul"}:
            item["labels"].setdefault(label_lang, label)
        if alias and alias_lang in {"en", "mul"}:
            item["aliases"].setdefault(alias_lang, alias)
    records = []
    for qid, item in grouped.items():
        labels = item["labels"]
        name = labels.get("en") or labels.get("mul")
        if not name:
            continue
        rows = item["rows"]
        homepage = next(
            (value for row in rows if (value := _binding_value(row, "homepage"))),
            None,
        )
        sitelinks = 0
        for row in rows:
            try:
                sitelinks = max(sitelinks, int(_binding_value(row, "sitelinks") or 0))
            except ValueError:
                continue
        if not homepage and sitelinks <= 0:
            continue
        aliases = item["aliases"]
        alias = aliases.get("en") or aliases.get("mul")
        records.append({
            "id": qid,
            "name": name,
            "label_language": "en" if labels.get("en") else "mul",
            "aliases": [alias] if alias and alias != name else [],
            "category": category,
            "homepage_url": homepage,
            "sitelinks": sitelinks,
        })
    return records


def import_wikidata_result(payload: Mapping[str, Any], category: str) -> list[dict[str, Any]]:
    bindings = payload.get("results", {}).get("bindings", [])
    return parse_wikidata_bindings(bindings, category)


def fetch_wikidata_sources(
    *,
    fetcher: Callable[[str], Mapping[str, Any]] = execute_wikidata_query,
    pause_seconds: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, list[dict[str, Any]]]:
    if pause_seconds < 0:
        raise ValueError("pause_seconds non può essere negativo")
    queries = list(iter_wikidata_queries())
    imported = {}
    for index, (category, query) in enumerate(queries):
        imported[category] = import_wikidata_result(fetcher(query), category)
        if index + 1 < len(queries):
            sleep(pause_seconds)
    return imported


def _strip_yaml_comment(value: str) -> str:
    quote = None
    for index, char in enumerate(value):
        if char in {"'", '"'}:
            if quote == char:
                quote = None
            elif quote is None:
                quote = char
        elif char == "#" and quote is None and (index == 0 or value[index - 1].isspace()):
            return value[:index].rstrip()
    return value.rstrip()


def _yaml_scalar(value: str) -> Any:
    value = value.strip()
    if not value:
        return None
    if value.startswith('"') and value.endswith('"'):
        return json.loads(value)
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    lowered = value.casefold()
    if lowered in {"null", "~"}:
        return None
    if lowered in {"true", "false"}:
        return lowered == "true"
    if value.startswith(("[", "{")):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            pass
    return value


def _split_yaml_pair(text: str) -> tuple[str, str]:
    quote = None
    for index, char in enumerate(text):
        if char in {"'", '"'}:
            if quote == char:
                quote = None
            elif quote is None:
                quote = char
        elif char == ":" and quote is None:
            return text[:index].strip(), text[index + 1 :].strip()
    raise ValueError(f"riga YAML non supportata: {text}")


def _minimal_yaml_load(text: str) -> Any:
    lines = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith(("#", "---")):
            continue
        body = _strip_yaml_comment(raw.lstrip())
        if body:
            lines.append((len(raw) - len(raw.lstrip()), body))

    def parse_node(index: int, indent: int) -> tuple[Any, int]:
        is_list = lines[index][1].startswith("-")
        container: Any = [] if is_list else {}
        while index < len(lines):
            current_indent, body = lines[index]
            if current_indent < indent:
                break
            if current_indent > indent:
                raise ValueError("indentazione YAML non supportata")
            if body.startswith("-") != is_list:
                break
            if is_list:
                rest = body[1:].strip()
                if not rest:
                    index += 1
                    value, index = parse_node(index, lines[index][0])
                    container.append(value)
                    continue
                if ":" not in rest:
                    container.append(_yaml_scalar(rest))
                    index += 1
                    continue
                key, raw_value = _split_yaml_pair(rest)
                item = {}
                index += 1
                if raw_value:
                    item[key] = _yaml_scalar(raw_value)
                elif index < len(lines) and lines[index][0] > indent:
                    item[key], index = parse_node(index, lines[index][0])
                else:
                    item[key] = None
                if index < len(lines) and lines[index][0] > indent:
                    continuation_indent = lines[index][0]
                    continuation, index = parse_node(index, continuation_indent)
                    if not isinstance(continuation, dict):
                        raise ValueError("continuazione YAML non supportata")
                    item.update(continuation)
                container.append(item)
            else:
                key, raw_value = _split_yaml_pair(body)
                index += 1
                if raw_value in {"|", ">", "|-", ">-", "|+", ">+"}:
                    chunks = []
                    while index < len(lines) and lines[index][0] > indent:
                        chunks.append(lines[index][1])
                        index += 1
                    container[key] = " ".join(chunks)
                elif raw_value:
                    container[key] = _yaml_scalar(raw_value)
                elif index < len(lines) and lines[index][0] > indent:
                    container[key], index = parse_node(index, lines[index][0])
                else:
                    container[key] = None
        return container, index

    if not lines:
        return None
    result, final_index = parse_node(0, lines[0][0])
    if final_index != len(lines):
        raise ValueError("documento YAML non interamente supportato")
    return result


def _yaml_load(text: str) -> Any:
    try:
        import yaml
    except ImportError:
        return _minimal_yaml_load(text)
    return yaml.safe_load(text)


_CNCF_EXCLUDED_EXACT = frozenset({
    "certification",
    "cncf members",
    "community",
    "consulting",
    "education",
    "events",
    "foundation",
    "marketing",
    "media",
    "members",
    "non software",
    "research",
    "service provider",
    "special",
    "training",
})
_CNCF_EXCLUDED_PARTS = (
    "certification",
    "certified",
    "cncf member",
    "consulting",
    "service provider",
    "training",
)


def _cncf_excluded(value: Any) -> bool:
    normalized = re.sub(r"\s+", " ", str(value or "").strip()).casefold()
    return normalized in _CNCF_EXCLUDED_EXACT or any(
        part in normalized for part in _CNCF_EXCLUDED_PARTS
    )


def import_cncf_landscape(source: Any, *, audit: dict | None = None) -> list[dict[str, Any]]:
    source_name = source if isinstance(source, (str, os.PathLike)) else getattr(source, "name", None)
    if source_name is not None and not isinstance(source, Mapping):
        if isinstance(source_name, str) and ("\n" in source_name or "\r" in source_name):
            source_name = None
        if source_name is not None and Path(source_name).name != "landscape.yml":
            raise ValueError("CNCF: è consentito soltanto landscape.yml")
    document = _yaml_load(_read_text(source)) if not isinstance(source, Mapping) else source
    if not isinstance(document, Mapping):
        raise TypeError("CNCF landscape.yml non valido")
    categories = document.get("landscape")
    if not isinstance(categories, list):
        raise TypeError("CNCF landscape.yml senza landscape")
    if audit is not None:
        audit.update({
            "included_categories": set(), "excluded_categories": set(),
            "included_subcategories": set(), "excluded_subcategories": set(),
            "imported": [], "discarded": [],
        })

    def audit_value(field: str, value: str, included: bool) -> None:
        if audit is not None and value:
            audit[field].add(value)

    def audit_items(nodes, included: bool) -> None:
        if audit is None:
            return
        for node in nodes or []:
            if isinstance(node, Mapping):
                if node.get("items"):
                    audit_items(node["items"], included)
                    continue
                item = node.get("item") or node
                if isinstance(item, Mapping) and item.get("name"):
                    audit["imported" if included else "discarded"].append(str(item["name"]))

    records = []
    seen = set()
    for category_node in categories:
        if not isinstance(category_node, Mapping):
            continue
        category = str(category_node.get("category") or category_node.get("name") or "").strip()
        category_ok = bool(category) and not _cncf_excluded(category)
        audit_value("included_categories" if category_ok else "excluded_categories", category, category_ok)
        if not category_ok:
            audit_items(category_node.get("subcategories"), False)
            continue
        for subcategory_node in category_node.get("subcategories") or []:
            if not isinstance(subcategory_node, Mapping):
                continue
            subcategory = str(
                subcategory_node.get("subcategory") or subcategory_node.get("name") or "").strip()
            subcategory_ok = not _cncf_excluded(subcategory)
            audit_value(
                "included_subcategories" if subcategory_ok else "excluded_subcategories",
                subcategory, subcategory_ok)
            if not subcategory_ok:
                audit_items(subcategory_node.get("items"), False)
                continue
            for wrapper in subcategory_node.get("items") or []:
                if not isinstance(wrapper, Mapping):
                    continue
                item = wrapper.get("item") or wrapper
                if not isinstance(item, Mapping):
                    continue
                name = str(item.get("name") or "").strip()
                homepage = str(item.get("homepage_url") or "").strip() or None
                repository = str(item.get("repo_url") or "").strip() or None
                key = name.casefold()
                if not name or (not homepage and not repository) or key in seen:
                    if audit is not None and name:
                        audit["discarded"].append(name)
                    continue
                seen.add(key)
                if audit is not None:
                    audit["imported"].append(name)
                records.append({
                    "name": name,
                    "category": category,
                    "subcategory": subcategory,
                    "homepage_url": homepage,
                    "repo_url": repository,
                })
    return records


importa_cncf = import_cncf_landscape
parse_cncf = import_cncf_landscape
