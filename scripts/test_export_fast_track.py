import datetime as dt
import json

import orjson
import pytest

from nivult.ats import export_fast
from nivult.ats.export_io import PigzWriter, riga_orjson
from nivult.ats.export_sidecar import CONTENT_HASH_SQL, RAW_DESCRIPTION_SQL
from nivult.ats.qualita_dati import campi_esportati
from nivult.ats.testo import CHIAVI


def test_strict_hash_only_sidecar_inputs():
    assert "jsonb_build_array" in CONTENT_HASH_SQL
    assert "d.salary_text" in CONTENT_HASH_SQL
    assert "sf.sintesi" in CONTENT_HASH_SQL
    for forbidden in ("fetched_at", "expired_at", "j.country", "j.city", "salary_min",
                      "salary_max", "x.family", "d.benefits", "content_updated_at"):
        assert forbidden not in CONTENT_HASH_SQL
    for key in (*CHIAVI, "_jobposting", "ShortDescriptionStr"):
        assert key in RAW_DESCRIPTION_SQL


def _row(clean=False):
    values = [None] * 60
    values[2:5] = ["jsonld", "tenant", "Raw & Co"]
    values[19] = "raw description"
    values[31] = "raw summary"
    values[39] = "raw salary"
    values[52:60] = ["Raw & Co", "Fallback", "Clean Co", "Clean fallback",
                     "clean description", "clean salary", "clean summary", clean]
    return values


def test_fallback_and_clean_company_resolution():
    companies = {("jsonld", "tenant"): ("Live Co", "direct", "example.com")}
    row, clean = export_fast._complete_row(_row(False), companies)
    assert not clean and row[4] == "Live Co" and row[19] == "raw description"
    row, clean = export_fast._complete_row(_row(True), companies)
    assert clean and row[4] == "Live Co" and row[19] == "clean description"
    assert row[31] == "clean summary" and row[39] == "clean salary"


def test_aggregator_uses_raw_company_only():
    companies = {("jsonld", "tenant"): ("Live Co", "aggregator", "example.com")}
    row, clean = export_fast._complete_row(_row(True), companies)
    assert clean and row[4] == "Clean Co"


def test_orjson_preserves_stdlib_types_and_datetime_strings():
    record = {
        "id": "x", "posted_at": dt.datetime(2026, 12, 8, 1, 2, 3, 456000,
                                            tzinfo=dt.UTC),
        "valid_through": dt.date(2027, 1, 2), "empty": None, "empty_list": [],
        "empty_text": "", "zero": 0, "false": False,
        "job_sources": [{"posted_at": "2026-12-08T01:02:03+00:00", "status": "active"}],
        "tecnologie": ["PostgreSQL", "DuckDB"],
    }
    actual = json.loads(riga_orjson(record))
    expected = json.loads(json.dumps(campi_esportati(record), default=str))
    assert actual == expected
    assert actual["posted_at"] == "2026-12-08 01:02:03.456000+00:00"
    assert "empty" not in actual and "empty_list" not in actual and "empty_text" not in actual
    assert actual["zero"] == 0 and actual["false"] is False
    assert orjson.dumps(actual) == orjson.dumps(expected)


class _Process:
    def __init__(self, returncode=0):
        self.returncode = returncode
        self.stdin = self

    def write(self, data):
        return len(data)

    def close(self):
        pass

    def wait(self):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


def test_pigz_exit_code(monkeypatch, tmp_path):
    process = _Process(2)
    monkeypatch.setattr("nivult.ats.export_io.subprocess.Popen", lambda *a, **k: process)
    writer = PigzWriter(str(tmp_path / "out.gz"))
    with pytest.raises(RuntimeError, match="exit code 2"):
        writer.close()


def test_pigz_success(monkeypatch, tmp_path):
    process = _Process()
    monkeypatch.setattr("nivult.ats.export_io.subprocess.Popen", lambda *a, **k: process)
    writer = PigzWriter(str(tmp_path / "out.gz"))
    writer.write(b"{}\n")
    writer.close()
    assert (tmp_path / "out.gz").is_file()


def test_fast_query_live_jt_sources_and_outbox():
    assert "JOIN job_technologies" in export_fast._PAGE_SQL
    assert "JOIN ats_jobs k ON k.duplicate_key=p.duplicate_key" in export_fast._PAGE_SQL
    assert "o.job_id IS NULL" in export_fast._PAGE_SQL
    assert "enable_mergejoin" not in export_fast._PAGE_SQL
