import csv
import json

import pytest

from nivult.ats.skills_catalog import (
    alias_id,
    ancora_onet,
    carica_esco,
    costruisci_catalogo,
    materializza_snapshot,
    normalizza,
    pulisci_vocabolario,
    skill_id,
)

SKILLS_FIELDS = [
    "conceptType",
    "conceptUri",
    "skillType",
    "reuseLevel",
    "preferredLabel",
    "altLabels",
    "hiddenLabels",
    "status",
    "modifiedDate",
    "scopeNote",
    "definition",
]
COLLECTION_FIELDS = [
    "conceptType",
    "conceptUri",
    "preferredLabel",
    "altLabels",
    "description",
]


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def skill(uri, label, reuse="occupation-specific", aliases="", **extra):
    return {
        "conceptType": "SkillCompetence",
        "conceptUri": uri,
        "skillType": "skill/competence",
        "reuseLevel": reuse,
        "preferredLabel": label,
        "altLabels": aliases,
        "hiddenLabels": "",
        "status": "released",
        "modifiedDate": "2024-05-15",
        "scopeNote": "",
        "definition": "",
        **extra,
    }


def collection(uri, label="Teamwork"):
    return {
        "conceptType": "SkillCompetence",
        "conceptUri": uri,
        "preferredLabel": label,
        "altLabels": "",
        "description": "Transversal skill",
    }


def esco_files(tmp_path, rows, transversal=None):
    skills_path = tmp_path / "skills_en.csv"
    transversal_path = tmp_path / "transversalSkillsCollection_en.csv"
    write_csv(skills_path, SKILLS_FIELDS, rows)
    write_csv(
        transversal_path,
        COLLECTION_FIELDS,
        transversal if transversal is not None else [collection("urn:transversal")],
    )
    return skills_path, transversal_path


def labels(skills):
    return {skill["normalized"] for skill in skills}


def test_solo_reuse_level_legali_transversal_e_vuoto_esclusi(tmp_path):
    paths = esco_files(tmp_path, [
        skill("urn:python", "Python", "occupation-specific"),
        skill("urn:java", "Java", "sector-specific"),
        skill("urn:sql", "SQL", "cross-sector"),
        skill("urn:teamwork", "Teamwork", "transversal"),
        skill("urn:empty", "Empty reuse", ""),
        skill("urn:unknown", "Unknown reuse", "not-a-reuse-level"),
    ])

    result = carica_esco(*paths)

    assert labels(result) == {"python", "java", "sql"}
    assert {level for skill in result for level in skill["reuse_levels"]} == {
        "occupation-specific", "sector-specific", "cross-sector"
    }


def test_tutti_gli_uri_della_collection_trasversale_sono_esclusi(tmp_path):
    paths = esco_files(
        tmp_path,
        [
            skill("urn:communication", "Communication", "cross-sector"),
            skill("urn:python", "Python"),
        ],
        [collection("urn:communication", "Communication")],
    )

    result = carica_esco(*paths)

    assert labels(result) == {"python"}
    assert "urn:communication" not in json.dumps(result)


def test_altlabels_split_su_newline_reale_e_sinonimi_puliti(tmp_path):
    paths = esco_files(tmp_path, [skill(
        "urn:python",
        "Python",
        aliases=(
            "Python programming\nCPython\npython programming\nPython\n"
            "develop software prototypes\napply health and safety standards\n"
            "one two three four\nPython 3\\nCPython\n;"
        ),
    )])

    result = carica_esco(*paths)

    assert len(result) == 1
    aliases = result[0]["aliases"]
    assert [alias["normalized"] for alias in aliases] == ["cpython", "python programming"]
    assert aliases[0]["id"] == alias_id(skill_id("Python"), " CPYTHON ")
    assert all("\\n" not in alias["label"] for alias in aliases)


@pytest.mark.parametrize(
    ("label", "accepted"),
    [
        ("Python", True),
        ("machine learning", True),
        ("quality assurance systems", True),
        ("lead generation", True),
        ("", False),
        ("one two three four", False),
        ("develop software prototypes", False),
        ("lead others", False),
        ("apply health and safety standards", False),
        ("apply safety rules", False),
        ("health and safety", False),
        ("safety standards", False),
    ],
)
def test_tag_una_tre_parole_e_frasi_procedurali_burocratiche(tmp_path, label, accepted):
    paths = esco_files(tmp_path, [skill("urn:skill", label)])
    assert labels(carica_esco(*paths)) == ({normalizza(label)} if accepted else set())


def test_normalizzazione_deduplica_e_id_stabili_indipendenti_dall_ordine(tmp_path):
    rows = [
        skill("urn:one", " Python ", aliases="CPYTHON"),
        skill("urn:two", "python", "cross-sector", "CPython\nPython language"),
    ]
    first = carica_esco(*esco_files(tmp_path, rows))
    second = carica_esco(*esco_files(tmp_path, list(reversed(rows))))

    assert first == second
    assert len(first) == 1
    assert first[0]["id"] == skill_id(" PYTHON ")
    assert first[0]["normalized"] == "python"
    assert first[0]["esco_uris"] == ["urn:one", "urn:two"]
    assert first[0]["reuse_levels"] == ["cross-sector", "occupation-specific"]
    assert [a["normalized"] for a in first[0]["aliases"]] == ["cpython", "python language"]


def test_sinonimi_uguali_a_canonici_o_ambigui_non_restano(tmp_path):
    paths = esco_files(tmp_path, [
        skill("urn:python", "Python", aliases="Java\nCoding"),
        skill("urn:java", "Java", aliases="Coding"),
    ])

    result = carica_esco(*paths)

    assert all(skill["aliases"] == [] for skill in result)


def test_vocabolario_granulare_filtrato_e_integrato_senza_import(tmp_path):
    cleaned = pulisci_vocabolario([
        " Python ", "python", "C++", "develop software prototypes", "", "one two three four"
    ])
    assert labels(cleaned) == {"python", "c++"}

    paths = esco_files(tmp_path, [skill("urn:python", "Python")])
    result = costruisci_catalogo(*paths, vocabolario=["python", "Rust"])
    by_label = {skill["normalized"]: skill for skill in result}

    assert set(by_label) == {"python", "rust"}
    assert by_label["python"]["sources"] == ["esco", "vocabulary"]
    assert by_label["python"]["id"] == skill_id("python")
    assert by_label["rust"]["id"] == skill_id("rust")


def test_header_realistici_errati_e_collection_vuota_non_fanno_fallback(tmp_path):
    skills_path, transversal_path = esco_files(
        tmp_path, [skill("urn:python", "Python")]
    )
    bad_skills = tmp_path / "bad-skills.csv"
    bad_fields = [field for field in SKILLS_FIELDS if field != "reuseLevel"]
    write_csv(bad_skills, bad_fields, [])
    with pytest.raises(ValueError, match="reuseLevel"):
        carica_esco(bad_skills, transversal_path)

    bad_collection = tmp_path / "bad-collection.csv"
    write_csv(bad_collection, ["preferredLabel"], [{"preferredLabel": "Teamwork"}])
    with pytest.raises(ValueError, match="conceptUri"):
        carica_esco(skills_path, bad_collection)

    empty_collection = tmp_path / "empty-collection.csv"
    write_csv(empty_collection, COLLECTION_FIELDS, [])
    with pytest.raises(ValueError, match="fail-closed"):
        carica_esco(skills_path, empty_collection)

    with pytest.raises(FileNotFoundError):
        carica_esco(skills_path, tmp_path / "missing.csv")


def test_onet_solo_anchor_opzionale_su_voci_esistenti(tmp_path):
    paths = esco_files(tmp_path, [skill("urn:python", "Python", aliases="CPython")])
    original = carica_esco(*paths)
    anchors = [
        {"name": "CPYTHON", "type": "Essential", "id": "2.B.1"},
        {"name": "Python", "type": "Knowledge", "id": "2.B.2"},
        {"name": "Python", "type": "Unsupported", "id": "2.B.3"},
        {"name": "Not present", "type": "Transferable", "id": "2.B.4"},
        *[
            {"name": f"Unknown {index}", "type": "Essential", "id": str(index)}
            for index in range(1000)
        ],
    ]

    result = ancora_onet(original, anchors)

    assert len(result) == 1
    assert result[0]["onet"] == [
        {"id": "2.B.1", "type": "essential"},
        {"id": "2.B.2", "type": "knowledge"},
    ]


def test_snapshot_json_conciso_deterministico_e_metriche_dimensione(tmp_path):
    paths = esco_files(tmp_path, [skill("urn:python", "Python", aliases="CPython")])
    first_path = tmp_path / "skills-concise.json"
    second_path = tmp_path / "skills-concise-2.json"

    metrics = materializza_snapshot(
        first_path,
        *paths,
        vocabolario=["python", "Rust"],
        onet_anchors=[{"name": "Python", "type": "Essential", "id": "2.B.1"}],
    )
    second_metrics = materializza_snapshot(
        second_path,
        *paths,
        vocabolario=["python", "Rust"],
        onet_anchors=[{"name": "Python", "type": "Essential", "id": "2.B.1"}],
    )

    data = first_path.read_bytes()
    payload = json.loads(data)
    assert metrics["json_bytes"] == len(data) == first_path.stat().st_size
    assert metrics["skills"] == 2
    assert metrics["aliases"] == 1
    assert metrics["onet_anchors"] == 1
    assert metrics["bytes_per_skill"] == round(len(data) / 2, 2)
    assert payload["esco_version"] == "1.2.1"
    assert payload["transversal_excluded"] is True
    assert payload["metrics"] == {"skills": 2, "aliases": 1, "onet_anchors": 1}
    assert b"\n" not in data
    assert b": " not in data
    assert second_path.read_bytes() == data
    assert second_metrics["json_bytes"] == metrics["json_bytes"]
