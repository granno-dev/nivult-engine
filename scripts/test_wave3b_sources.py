import builtins
import hashlib
import json

import pytest

from nivult.ats import tech_sources as ts


def _onet_text(header, rows):
    return "\t".join(header) + "\n" + "".join("\t".join(row) + "\n" for row in rows)


def test_onet31_usa_workplace_example_e_colonne_reali():
    text = _onet_text(
        ["Element ID", "Element Name", "Workplace Example", "Hot Technology", "In Demand"],
        [
            ["2.A.1", "Programming Languages", "Python", "Y", "Y"],
            ["2.A.1", "Programming Languages", "Programming Languages", "Y", "Y"],
            ["2.A.1", "Programming Languages", "Software", "N", "N"],
            ["2.B.1", "Database", "PostgreSQL", "N", "Y"],
            ["2.B.1", "Database", "PostgreSQL", "Y", "N"],
            ["2.C.1", "Cloud", "", "N", "N"],
        ],
    )

    records = ts.import_onet_software_skills(text)

    assert [record["name"] for record in records] == ["Python", "PostgreSQL"]
    python = records[0]
    assert python["element_id"] == "2.A.1"
    assert python["element_name"] == "Programming Languages"
    assert python["workplace_example"] == "Python"
    assert python["source_column"] == "Workplace Example"
    assert python["hot_technology"] is True
    assert python["in_demand"] is True
    postgres = records[1]
    assert postgres["hot_technology"] is True
    assert postgres["in_demand"] is True


def test_onet_fallback_example_e_commodity_title():
    text = _onet_text(
        ["Element ID", "Element Name", "Example", "Commodity Title", "Hot Technology"],
        [
            ["1", "Framework", "React", "Ignored", "Y"],
            ["2", "Platform", "", "Kubernetes", "N"],
            ["3", "Database", "", "", "N"],
        ],
    )

    records = ts.importa_onet(text)

    assert [(row["name"], row["source_column"]) for row in records] == [
        ("React", "Example"),
        ("Kubernetes", "Commodity Title"),
    ]
    assert records[0]["hot_technology"] is True
    assert records[1]["in_demand"] is False


def test_onet_legacy_commodity_code_e_file(tmp_path):
    path = tmp_path / "Technology Skills.txt"
    path.write_text(
        _onet_text(
            ["Commodity Code", "Element Name", "Example"],
            [["43231500", "Business software", "SAP S/4HANA"]],
        ),
        encoding="utf-8",
    )
    assert ts.parse_onet(path)[0]["element_id"] == "43231500"
    with pytest.raises(ValueError, match="Element Name"):
        ts.importa_onet("Element ID\tWorkplace Example\n1\tPython\n")


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("CC BY4", "CC BY 4.0"),
        ("CC-BY-4.0", "CC BY 4.0"),
        ("CC0", "CC0 1.0"),
        ("Apache2", "Apache-2.0"),
        ("Apache-2.0", "Apache-2.0"),
    ],
)
def test_licenze_ammesse(raw, canonical):
    assert ts.validate_license(raw) == canonical


@pytest.mark.parametrize("raw", ["GPL-3.0", "AGPL", "CC BY-SA 4.0", "MIT", "unknown"])
def test_licenze_non_ammesse(raw):
    with pytest.raises(ts.LicenseError):
        ts.validate_license(raw)


def test_manifest_versione_checksum_date_provenance_e_licenza(tmp_path):
    snapshot = tmp_path / "onet.json"
    body = b'{"records":[{"name":"Python"}]}\n'
    snapshot.write_bytes(body)

    manifest = ts.build_manifest(
        snapshot,
        source="onet",
        source_version="31.0",
        provenance=ts.ONET_PROVENANCE,
        license="CC BY4",
        created_at="2026-11-28T12:00:00Z",
    )

    assert manifest["manifest_version"] == ts.MANIFEST_VERSION
    assert manifest["importer_version"] == ts.IMPORTER_VERSION
    assert manifest["source_version"] == "31.0"
    assert manifest["created_at"] == "2026-11-28T12:00:00+00:00"
    assert manifest["provenance"] == ts.ONET_PROVENANCE
    assert manifest["license"] == "CC BY 4.0"
    assert manifest["snapshot"]["bytes"] == len(body)
    assert manifest["snapshot"]["sha256"] == hashlib.sha256(body).hexdigest()
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert ts.verify_manifest(manifest_path) == manifest


def test_snapshot_corrente_e_fallback_senza_fetch(tmp_path, monkeypatch):
    store = ts.SnapshotStore(tmp_path / "store")
    old_manifest = store.publish(
        "onet",
        [{"name": "Python"}],
        source_version="31.0",
        provenance=ts.ONET_PROVENANCE,
        license=ts.ONET_LICENSE,
        created_at="2026-11-01T00:00:00Z",
    )
    new_manifest = store.publish(
        "onet",
        [{"name": "Python 3"}],
        source_version="31.1",
        provenance=ts.ONET_PROVENANCE,
        license=ts.ONET_LICENSE,
        created_at="2026-11-02T00:00:00Z",
    )
    assert store.load("onet").records == [{"name": "Python 3"}]
    assert store.load("onet").fallback is False

    current_data = json.loads(new_manifest.read_text(encoding="utf-8"))
    current_snapshot = new_manifest.parent.parent / "snapshots" / current_data["snapshot"][
        "file"
    ]
    current_snapshot.write_bytes(b"corrotto")

    def rete_vietata(*args, **kwargs):
        raise AssertionError("il caricamento worker non deve fare fetch")

    monkeypatch.setattr(ts.httpx, "Client", rete_vietata)
    loaded = ts.load_snapshot(tmp_path / "store", "onet")
    assert loaded.records == [{"name": "Python"}]
    assert loaded.source_version == "31.0"
    assert loaded.fallback is True
    old_data = json.loads(old_manifest.read_text(encoding="utf-8"))
    assert loaded.path == old_manifest.parent.parent / "snapshots" / old_data["snapshot"][
        "file"
    ]


def test_snapshot_fallback_anche_con_licenza_corrente_non_ammessa(tmp_path):
    store = ts.SnapshotStore(tmp_path)
    store.publish(
        "cncf",
        [{"name": "Kubernetes"}],
        source_version="old",
        provenance=ts.CNCF_PROVENANCE,
        license=ts.CNCF_LICENSE,
        created_at="2026-11-01T00:00:00Z",
    )
    current = store.publish(
        "cncf",
        [{"name": "Non ammesso"}],
        source_version="new",
        provenance=ts.CNCF_PROVENANCE,
        license=ts.CNCF_LICENSE,
        created_at="2026-11-02T00:00:00Z",
    )
    manifest = json.loads(current.read_text(encoding="utf-8"))
    manifest["license"] = "GPL-3.0"
    current.write_text(json.dumps(manifest), encoding="utf-8")

    loaded = store.load("cncf")
    assert loaded.records == [{"name": "Kubernetes"}]
    assert loaded.fallback is True


CNCF_YAML = """landscape:
  - category: App Definition and Development
    subcategories:
      - subcategory: Database
        items:
          - item:
              name: PostgreSQL
              homepage_url: https://www.postgresql.org
              repo_url: https://github.com/postgres/postgres
              logo: postgres.svg
              crunchbase: https://www.crunchbase.com/organization/postgresql
          - item:
              name: Only Crunchbase
              crunchbase: https://www.crunchbase.com/organization/not-software
      - subcategory: Training
        items:
          - item:
              name: Training Product
              homepage_url: https://example.test/training
  - category: CNCF Members
    subcategories:
      - subcategory: Platinum
        items:
          - item:
              name: Member Company
              homepage_url: https://example.test/company
  - category: Special
    subcategories:
      - subcategory: Certification
        items:
          - item:
              name: Certified Product
              homepage_url: https://example.test/certified
  - category: Platforms
    subcategories:
      - subcategory: Service Provider
        items:
          - item:
              name: Consultant
              homepage_url: https://example.test/consultant
      - subcategory: Consulting
        items:
          - item:
              name: Consulting Company
              homepage_url: https://example.test/consulting
  - category: Events
    subcategories:
      - subcategory: Conference
        items:
          - item:
              name: Conference
              homepage_url: https://example.test/event
members:
  - name: Hidden Member
"""


def _assert_cncf_records(records):
    assert records == [
        {
            "name": "PostgreSQL",
            "category": "App Definition and Development",
            "subcategory": "Database",
            "homepage_url": "https://www.postgresql.org",
            "repo_url": "https://github.com/postgres/postgres",
        }
    ]
    assert "crunchbase" not in records[0]
    assert "logo" not in records[0]


def test_cncf_solo_landscape_ed_esclusioni(tmp_path):
    _assert_cncf_records(ts.import_cncf_landscape(CNCF_YAML))
    landscape = tmp_path / "landscape.yml"
    landscape.write_text(CNCF_YAML, encoding="utf-8")
    _assert_cncf_records(ts.importa_cncf(landscape))
    processed = tmp_path / "processed_landscape.yml"
    processed.write_text(CNCF_YAML, encoding="utf-8")
    with pytest.raises(ValueError, match="soltanto landscape.yml"):
        ts.importa_cncf(processed)
    with (
        processed.open(encoding="utf-8") as source,
        pytest.raises(ValueError, match="soltanto landscape.yml"),
    ):
        ts.importa_cncf(source)


def test_cncf_struttura_reale_sibling_name_e_audit():
    landscape = """landscape:
  - category:
    name: App Definition and Development
    subcategories:
      - subcategory:
        name: Database
        items:
          - item:
            name: PostgreSQL
            homepage_url: https://www.postgresql.org
            second_path: broken
          - item:
            name: PostgreSQL
            homepage_url: https://www.postgresql.org
  - category:
    name: CNCF Members
    subcategories:
      - subcategory:
        name: CNCF Members
        items:
          - item:
            name: Example Consulting
            homepage_url: https://consulting.example
"""
    audit = {}
    records = ts.import_cncf_landscape(landscape, audit=audit)
    assert [record["name"] for record in records] == ["PostgreSQL"]
    assert audit["included_categories"] == {"App Definition and Development"}
    assert audit["excluded_categories"] == {"CNCF Members"}
    assert audit["included_subcategories"] == {"Database"}
    assert "PostgreSQL" in audit["imported"]
    assert "PostgreSQL" in audit["discarded"]
    assert "crunchbase" not in records[0]
    assert "logo" not in records[0]


def test_cncf_parser_yaml_offline_senza_pyyaml(monkeypatch):
    original_import = builtins.__import__

    def senza_yaml(name, *args, **kwargs):
        if name == "yaml":
            raise ImportError("PyYAML assente")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", senza_yaml)
    _assert_cncf_records(ts.import_cncf_landscape(CNCF_YAML))


class _Response:
    def raise_for_status(self):
        return None

    def json(self):
        return {"results": {"bindings": []}}


class _Client:
    def __init__(self):
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _Response()


def test_wikidata_protocollo_headers_e_timeout():
    client = _Client()
    query = ts.build_wikidata_query("Q9143")

    payload = ts.execute_wikidata_query(query, client=client, timeout=55)

    assert payload == {"results": {"bindings": []}}
    assert len(client.calls) == 1
    url, kwargs = client.calls[0]
    assert url == ts.WIKIDATA_ENDPOINT
    assert kwargs["headers"] == {
        "User-Agent": "NivultSync/1.0 (https://nivult.com; info@nivult.com)",
        "Accept-Encoding": "gzip,deflate",
    }
    assert kwargs["timeout"] == 55
    assert kwargs["data"] == {"query": query, "format": "json"}
    with pytest.raises(ValueError, match="55"):
        ts.execute_wikidata_query(query, client=client, timeout=56)
    with pytest.raises(ValueError, match="55"):
        ts.wikidata_client(55.1)


def test_wikidata_query_dirette_classi_separate_e_senza_servizi():
    queries = list(ts.iter_wikidata_queries())
    assert [category for category, _ in queries] == [
        "languages",
        "dbms",
        "framework",
        "saas",
        "cloud_devops",
    ]
    assert len({query for _, query in queries}) == len(ts.WIKIDATA_CLASSES)
    for category, query in queries:
        qid = ts.WIKIDATA_CLASSES[category]
        assert f"?item wdt:P31 wd:{qid} ." in query
        assert query.count("?item wdt:P31 wd:") == 1 + len(ts.WIKIDATA_EXCLUDED_CLASSES)
        assert "?item rdfs:label ?label ." in query
        assert "?item skos:altLabel ?alias ." in query
        assert 'FILTER(LANG(?label) IN ("en", "mul"))' in query
        assert 'FILTER(LANG(?alias) IN ("en", "mul"))' in query
        assert "wdt:P856" in query
        assert "wikibase:sitelinks" in query
        assert "P31/P279*" not in query
        assert "wdt:P279*" not in query
        assert "SERVICE wikibase:label" not in query
        for excluded in ts.WIKIDATA_EXCLUDED_CLASSES:
            assert f"FILTER NOT EXISTS {{ ?item wdt:P31 wd:{excluded} . }}" in query


def _literal(value, language=None):
    result = {"value": value}
    if language is not None:
        result["xml:lang"] = language
    return result


def test_wikidata_label_mul_senza_en_e_preferenza_en():
    bindings = [
        {
            "item": _literal("http://www.wikidata.org/entity/Q1"),
            "label": _literal("Etichetta multilingua", "mul"),
            "alias": _literal("Alias mul", "mul"),
            "sitelinks": _literal("2"),
        },
        {
            "item": _literal("http://www.wikidata.org/entity/Q1"),
            "label": _literal("English preferred", "en"),
            "alias": _literal("English alias", "en"),
            "homepage": _literal("https://example.test"),
            "sitelinks": _literal("3"),
        },
        {
            "item": _literal("http://www.wikidata.org/entity/Q2"),
            "label": _literal("Solo mul", "mul"),
            "sitelinks": _literal("1"),
        },
        {
            "item": _literal("http://www.wikidata.org/entity/Q3"),
            "label": _literal("Sans liens", "mul"),
            "sitelinks": _literal("0"),
        },
    ]

    records = ts.parse_wikidata_bindings(bindings, "languages")

    assert [record["name"] for record in records] == ["English preferred", "Solo mul"]
    assert records[0]["label_language"] == "en"
    assert records[0]["aliases"] == ["English alias"]
    assert records[0]["homepage_url"] == "https://example.test"
    assert records[0]["sitelinks"] == 3
    assert records[1]["label_language"] == "mul"
    assert records[1]["name"] == "Solo mul"


def test_wikidata_fallback_alias_mul_e_import_risposta():
    payload = {
        "results": {
            "bindings": [
                {
                    "item": _literal("http://www.wikidata.org/entity/Q9"),
                    "label": _literal("Nombre multilingüe", "mul"),
                    "alias": _literal("Alias multilingüe", "mul"),
                    "sitelinks": _literal("4"),
                }
            ]
        }
    }
    record = ts.import_wikidata_result(payload, "dbms")[0]
    assert record["name"] == "Nombre multilingüe"
    assert record["aliases"] == ["Alias multilingüe"]
    assert record["label_language"] == "mul"


def test_wikidata_fetch_esplicito_una_query_per_classe_e_pausa():
    calls = []
    pauses = []

    def fetcher(query):
        calls.append(query)
        return {"results": {"bindings": []}}

    result = ts.fetch_wikidata_sources(
        fetcher=fetcher,
        pause_seconds=0.25,
        sleep=pauses.append,
    )

    assert len(calls) == len(ts.WIKIDATA_CLASSES)
    assert len(set(calls)) == len(calls)
    assert pauses == [0.25] * (len(calls) - 1)
    assert set(result) == set(ts.WIKIDATA_CLASSES)
    assert all(records == [] for records in result.values())
