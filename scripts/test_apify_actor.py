import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[1]
ACTOR_DIRS = [
    ROOT / "apify",
    ROOT / "apify" / "greenhouse-jobs-dataset",
    ROOT / "apify" / "jobs-by-technology",
    ROOT / "apify" / "workday-jobs-dataset",
]
ITALIAN_KEYS = {"tipo", "limite", "dal", "righe", "filtri", "piattaforma"}


def load_actor_module(actor_dir: Path):
    spec = importlib.util.spec_from_file_location(
        f"nivult_apify_actor_{actor_dir.name.replace('-', '_')}", actor_dir / "src" / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeLog:
    def __init__(self):
        self.warnings = []

    def info(self, *args):
        pass

    def warning(self, *args):
        self.warnings.append(args[0] % args[1:] if len(args) > 1 else args[0])


class FakeActor:
    def __init__(self, inp, events, budget_at=None):
        self.inp = inp
        self.events = events
        self.budget_at = budget_at
        self.rows = []
        self.push_calls = []
        self.values = {}
        self.summary = None
        self.log = FakeLog()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def get_input(self):
        return self.inp

    def get_charging_manager(self):
        return self

    def get_pricing_info(self):
        return SimpleNamespace(per_event_prices=self.events)

    async def push_data(self, data, *, charged_event_name=None):
        self.push_calls.append((data, charged_event_name))
        if charged_event_name is None:
            self.rows.extend(data)
            return None
        self.rows.append(data)
        reached = self.budget_at is not None and len(self.rows) >= self.budget_at
        return SimpleNamespace(charged_count=1, event_charge_limit_reached=reached)

    async def set_value(self, key, value):
        self.values[key] = value
        if key == "SUMMARY":
            self.summary = value


class FakeResponse:
    def __init__(self, rows, next_cursor):
        self.payload = {"data": rows, "next_cursor": next_cursor, "count_page": len(rows)}

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeClient:
    def __init__(self, page_size, always_next):
        self.page_size = page_size
        self.always_next = always_next
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def get(self, url, *, params, headers):
        assert not (ITALIAN_KEYS & set(params)), f"parametri italiani inviati: {params}"
        assert "X-Api-Key" in headers
        self.calls.append((url, params, headers))
        rows = [{"id": str(len(self.calls)), "index": i, "source_type": "direct",
                 "has_salary": False}
                for i in range(params["limit"])]
        return FakeResponse(rows, "next" if self.always_next else None)


def run_actor(monkeypatch, actor_dir, inp, events, *, budget_at=None, page_size=2,
              always_next=False, preset=None):
    module = load_actor_module(actor_dir)
    actor = FakeActor(inp, events, budget_at)
    client = FakeClient(page_size, always_next)
    monkeypatch.setattr(module, "Actor", actor)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda *args, **kwargs: client)
    monkeypatch.setenv("NIVULT_API_KEY", "test-only")
    if preset is not None:
        monkeypatch.setenv("NIVULT_PRESET", json.dumps(preset))
    else:
        monkeypatch.delenv("NIVULT_PRESET", raising=False)
    asyncio.run(module.main())
    return actor, client


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_english_only_input_filters_and_summary(monkeypatch, actor_dir):
    actor, client = run_actor(
        monkeypatch, actor_dir,
        {"type": "jobs", "country": "DE", "posted_after": "2026-12-01", "limit": 3},
        {"job-result": 1})
    assert len(actor.rows) == 3
    assert set(actor.values) == {"SUMMARY", "RIEPILOGO"}
    assert actor.summary == {
        "rows": 3, "type": "jobs", "filters": {"country": "DE", "posted_after": "2026-12-01"}}
    assert actor.values["RIEPILOGO"] == {
        "righe": 3, "tipo": "jobs",
        "filtri": {"country": "DE", "posted_after": "2026-12-01"},
        "deprecation": "RIEPILOGO is deprecated and will be removed in a "
                       "future release; read SUMMARY instead."}
    assert actor.log.warnings == []
    _, params, _ = client.calls[0]
    assert params["posted_after"] == "2026-12-01"
    assert params["limit"] == 3


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS[1:], ids=lambda p: p.name)
def test_niche_preset_applies_and_user_filter_wins(monkeypatch, actor_dir):
    actor_json = json.loads((actor_dir / ".actor" / "actor.json").read_text())
    preset = json.loads(next(
        (e["value"] for e in actor_json["envVars"] if e["name"] == "NIVULT_PRESET"), "{}"))
    actor, client = run_actor(
        monkeypatch, actor_dir, {"type": "jobs", "limit": 2}, {}, preset=preset)
    assert actor.summary["rows"] == 2
    _, params, _ = client.calls[0]
    for key, value in preset.items():
        assert params[key] == value
    assert not (ITALIAN_KEYS & set(actor.summary))


def test_legacy_dataset_item_enforces_cap_without_custom_event(monkeypatch):
    actor, client = run_actor(
        monkeypatch, ACTOR_DIRS[0], {"type": "jobs", "limit": 10_000},
        {"apify-default-dataset-item": 1}, page_size=500, always_next=True)
    assert len(actor.rows) == 5_000
    assert actor.summary["rows"] == 5_000
    assert len(client.calls) == 10
    assert all(event is None for _, event in actor.push_calls)


def test_custom_job_event_charges_each_item(monkeypatch):
    actor, _ = run_actor(monkeypatch, ACTOR_DIRS[0], {"type": "jobs", "limit": 2},
                         {"job-result": 1})
    assert len(actor.rows) == 2
    assert [event for _, event in actor.push_calls] == ["job-result"] * 2
    assert all(isinstance(data, dict) for data, _ in actor.push_calls)


def test_custom_job_event_enforces_cap(monkeypatch):
    actor, client = run_actor(
        monkeypatch, ACTOR_DIRS[0], {"type": "jobs", "limit": 10_000},
        {"job-result": 1}, page_size=500, always_next=True)
    assert len(actor.rows) == 5_000
    assert actor.summary["rows"] == 5_000
    assert len(client.calls) == 10


def test_custom_company_event_stops_cleanly_at_user_budget(monkeypatch):
    actor, client = run_actor(monkeypatch, ACTOR_DIRS[0], {"type": "companies", "limit": 3},
                              {"company-result": 1}, budget_at=2, page_size=3)
    assert len(actor.rows) == 2
    assert actor.summary["rows"] == 2
    assert [event for _, event in actor.push_calls] == ["company-result"] * 2
    assert len(client.calls) == 1


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_actor_schemas_declare_english_keys_only(actor_dir):
    inp = json.loads((actor_dir / ".actor" / "input_schema.json").read_text())
    props = set(inp["properties"])
    assert not (ITALIAN_KEYS & props)
    assert {"type", "limit"} <= props
    out = json.loads((actor_dir / ".actor" / "output_schema.json").read_text())
    out_props = out["properties"]
    assert set(out_props) == {"results", "summary"}
    assert out_props["results"]["template"] == "{{links.apiDefaultDatasetUrl}}/items"
    assert out_props["summary"]["template"] == (
        "{{links.apiDefaultKeyValueStoreUrl}}/records/SUMMARY")


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_deprecated_italian_keys_still_drive_type_limit_and_date(monkeypatch, actor_dir):
    actor, client = run_actor(
        monkeypatch, actor_dir,
        {"tipo": "jobs", "limite": 2, "dal": "2026-11-01"}, {})
    assert len(actor.rows) == 2
    assert actor.summary["type"] == "jobs"
    url, params, _ = client.calls[0]
    assert url.endswith("/v1/jobs")
    assert params["posted_after"] == "2026-11-01"
    assert params["limit"] == 2
    assert actor.summary["filters"]["posted_after"] == "2026-11-01"
    legacy = actor.values["RIEPILOGO"]
    assert legacy["righe"] == 2 and legacy["tipo"] == "jobs"
    assert legacy["filtri"] == actor.summary["filters"]
    assert "deprecation" in legacy
    warnings = " ".join(actor.log.warnings)
    for old, new in (("tipo", "type"), ("limite", "limit"), ("dal", "posted_after")):
        assert f"'{old}' is deprecated, use '{new}' instead" in warnings


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_date_filter_never_reaches_companies_request_or_summary(monkeypatch, actor_dir):
    # In modalita' companies il vecchio `dal` e il nuovo `posted_after` non
    # finiscono in `filters`: ne' nella richiesta ne' nel SUMMARY/RIEPILOGO.
    for chiavi in ({"dal": "2026-11-01"},
                   {"posted_after": "2026-12-01"},
                   {"tipo": "companies", "dal": "2026-11-01",
                    "posted_after": "2026-12-01"}):
        actor, client = run_actor(
            monkeypatch, actor_dir, {**chiavi, "type": "companies", "limit": 2}, {})
        url, params, _ = client.calls[0]
        assert url.endswith("/v1/companies")
        assert "posted_after" not in params
        assert actor.summary["type"] == "companies"
        assert actor.summary["filters"] == {}
        legacy = actor.values["RIEPILOGO"]
        assert legacy["filtri"] == {}
        assert "posted_after" not in legacy["filtri"]


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_explicit_new_keys_win_over_deprecated_italian_keys(monkeypatch, actor_dir):
    actor, client = run_actor(
        monkeypatch, actor_dir,
        {"tipo": "jobs", "type": "companies", "limite": 9, "limit": 3,
         "dal": "2026-10-01", "posted_after": "2026-12-01"}, {})
    assert actor.summary["type"] == "companies"
    assert actor.summary["rows"] == 3
    url, params, _ = client.calls[0]
    assert url.endswith("/v1/companies")
    # il filtro data vale solo per le offerte: esplicito ma in modalita'
    # companies non raggiunge ne' la richiesta ne' il SUMMARY
    assert "posted_after" not in params
    assert actor.summary["filters"] == {}
    assert params["limit"] == 3
    warnings = " ".join(actor.log.warnings)
    for old in ("tipo", "limite", "dal"):
        assert f"'{old}' is deprecated and was ignored" in warnings


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_deprecated_keys_win_against_injected_schema_defaults(monkeypatch, actor_dir):
    # Apify inietta i default dello schema (type=jobs, limit=100) quando il
    # chiamante omette i nomi nuovi: l'input che conta e' solo quello italiano
    actor, client = run_actor(
        monkeypatch, actor_dir,
        {"tipo": "companies", "limite": 250, "type": "jobs", "limit": 100}, {})
    assert actor.summary["type"] == "companies"
    assert actor.summary["rows"] == 250
    url, params, _ = client.calls[0]
    assert url.endswith("/v1/companies")
    assert params["limit"] == 250


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_deprecated_keys_win_against_injected_schema_prefill(monkeypatch, actor_dir):
    # Oltre ai default, la console Apify mostra i prefill e li persiste nello
    # input salvato (greenhouse/workday/jobs-by-technology: limit=10;
    # jobs-by-technology anche technology="Snowflake"): nuovo == prefill non
    # dimostra una scelta esplicita, vince il vecchio nome; il prefill resta
    # il valore della run quando l'utente non ha mai scelto quel campo.
    schema = json.loads((actor_dir / ".actor" / "input_schema.json").read_text())
    props = schema["properties"]
    prefill_limit = props.get("limit", {}).get("prefill")
    if prefill_limit is None:
        pytest.skip("attore senza prefill su limit")
    inp = {"tipo": "companies", "limite": 250, "type": "jobs",
           "limit": prefill_limit}
    prefill_tech = props.get("technology", {}).get("prefill")
    if prefill_tech:
        inp["technology"] = prefill_tech
    actor, client = run_actor(monkeypatch, actor_dir, inp, {})
    assert actor.summary["type"] == "companies"
    assert actor.summary["rows"] == 250
    _, params, _ = client.calls[0]
    assert params["limit"] == 250
    if prefill_tech:
        assert params["technology"] == prefill_tech
    # prefill senza scelta dell'utente: resta il valore effettivo della run
    actor, client = run_actor(
        monkeypatch, actor_dir, {"type": "jobs", "limit": prefill_limit}, {})
    assert actor.summary["rows"] == prefill_limit
    _, params, _ = client.calls[0]
    assert params["limit"] == prefill_limit


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_deprecated_limite_beyond_cap_is_capped(monkeypatch, actor_dir):
    module = load_actor_module(actor_dir)
    actor, client = run_actor(
        monkeypatch, actor_dir, {"limite": 10**7}, {}, always_next=True)
    assert actor.summary["rows"] == module.MAX_ROWS
    assert actor.summary["type"] == "jobs"
    assert all(params["limit"] == 500 for _, params, _ in client.calls)


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_empty_values_fall_back_and_never_reach_the_api(monkeypatch, actor_dir):
    actor, client = run_actor(
        monkeypatch, actor_dir,
        {"tipo": "", "limite": "", "dal": ""}, {})
    assert actor.summary["type"] == "jobs"
    assert actor.summary["filters"] == {}
    assert actor.summary["rows"] == 100
    _, params, _ = client.calls[0]
    assert params["limit"] == 100
    assert "posted_after" not in params
    assert actor.log.warnings == []


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_empty_deprecated_dal_yields_to_explicit_new_key_and_back(monkeypatch, actor_dir):
    _actor, client = run_actor(
        monkeypatch, actor_dir,
        {"posted_after": "", "dal": "2026-11-01", "limite": 1}, {})
    _, params, _ = client.calls[0]
    assert params["posted_after"] == "2026-11-01"
    _actor, client = run_actor(
        monkeypatch, actor_dir,
        {"dal": "", "posted_after": "2026-12-01", "limit": 1}, {})
    _, params, _ = client.calls[0]
    assert params["posted_after"] == "2026-12-01"


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_explicit_posted_after_beats_deprecated_dal_in_jobs_mode(monkeypatch, actor_dir):
    # In modalita' jobs il nome nuovo esplicito vince sul vecchio e il
    # valore scelto arriva alla richiesta e al SUMMARY
    actor, client = run_actor(
        monkeypatch, actor_dir,
        {"type": "jobs", "dal": "2026-10-01", "posted_after": "2026-12-01",
         "limit": 1}, {})
    _, params, _ = client.calls[0]
    assert params["posted_after"] == "2026-12-01"
    assert actor.summary["filters"]["posted_after"] == "2026-12-01"
    warnings = " ".join(actor.log.warnings)
    assert "'dal' is deprecated and was ignored" in warnings


@pytest.mark.parametrize("actor_dir", ACTOR_DIRS, ids=lambda p: p.name)
def test_deprecated_limite_invalid_falls_back_with_warning(monkeypatch, actor_dir):
    # `limite` non e' nello schema, quindi nessuna validazione di piattaforma:
    # un valore non numerico non deve far fallire la run
    actor, _client = run_actor(monkeypatch, actor_dir, {"limite": "abc"}, {})
    assert actor.summary["rows"] == 100
    assert any("invalid 'abc' for input key 'limit'" in w for w in actor.log.warnings)
