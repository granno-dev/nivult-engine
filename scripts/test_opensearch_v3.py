import importlib.util
import json
from contextlib import nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _cutover():
    spec = importlib.util.spec_from_file_location(
        "nivult_cutover_v3", ROOT / "deploy/opensearch/cutover_v3.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_mapping_v3_copre_tutti_i_campi_del_reader():
    body = json.loads((ROOT / "deploy/opensearch/jobs-index-v3.json").read_text())
    properties = body["mappings"]["properties"]
    expected = {
        "id": "keyword", "title": "text", "description": "text",
        "country": "keyword", "category": "keyword", "ats": "keyword",
        "seniority": "keyword", "language": "keyword", "remote": "keyword",
        "technologies": "keyword", "source_type": "keyword", "company_slug": "keyword",
        "city": "keyword", "state": "keyword", "employment_type": "keyword",
        "department": "keyword", "skills": "keyword", "salary_currency": "keyword",
        "company_domain": "keyword", "company": "text", "has_salary": "boolean",
        "salary_min": "double", "salary_max": "double", "posted_at": "date",
        "applicants_count": "long", "first_seen": "date", "last_seen": "date",
        "updated_at": "date", "valid_through": "date",
    }
    assert body["mappings"]["dynamic"] is False
    assert "aliases" not in body
    assert body["settings"]["index"]["number_of_shards"] == 2
    assert body["settings"]["index"]["codec"] == "zstd_no_dict"
    for field, kind in expected.items():
        assert properties[field]["type"] == kind
    assert properties["geo"]["properties"]["latitude"]["type"] == "double"
    assert properties["geo"]["properties"]["longitude"]["type"] == "double"


def test_create_disabilita_refresh_e_swap_e_atomico(monkeypatch):
    cutover = _cutover()

    class Response:
        def raise_for_status(self):
            pass

    class Client:
        def __init__(self):
            self.calls = []

        def put(self, path, *, json):
            self.calls.append(("put", path, json))
            return Response()

        def post(self, path, *, json=None):
            self.calls.append(("post", path, json))
            return Response()

    client = Client()
    monkeypatch.setattr(cutover.opensearch_sync, "client", lambda: nullcontext(client))
    cutover.create()
    method, path, body = client.calls[0]
    assert (method, path) == ("put", "/nivult_jobs_v3")
    assert body["settings"]["index"]["refresh_interval"] == "-1"
    assert "aliases" not in body

    class Conn:
        def execute(self, sql):
            class Result:
                def fetchone(self):
                    return (0,)
            return Result()

    monkeypatch.setattr(cutover.psycopg, "connect", lambda *args, **kwargs: nullcontext(Conn()))
    client.calls.clear()
    cutover.swap()
    assert [call[:2] for call in client.calls] == [
        ("put", "/nivult_jobs_v3/_settings"),
        ("post", "/nivult_jobs_v3/_refresh"),
        ("post", "/_aliases"),
    ]
    actions = client.calls[-1][2]["actions"]
    assert actions == [
        {"remove": {"index": "nivult_jobs_v2", "alias": "nivult_jobs_active"}},
        {"add": {"index": "nivult_jobs_v3", "alias": "nivult_jobs_active"}},
    ]
