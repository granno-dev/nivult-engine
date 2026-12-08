import datetime as dt
import json

import orjson
import pytest

from nivult.ats import export_fast
from nivult.ats.export_io import PigzWriter, riga_orjson
from nivult.ats.export_quality import aggiorna_indice
from nivult.ats.export_sidecar import CONTENT_HASH_SQL, RAW_DESCRIPTION_SQL, backfill_ctid
from nivult.ats.qualita_dati import campi_esportati
from nivult.ats.testo import CHIAVI


def test_strict_live_hash_has_no_raw_or_live_columns():
    assert "jsonb_build_array" in CONTENT_HASH_SQL
    for expected in ("j.platform_id", "j.slug", "d.salary_text", "sf.sintesi"):
        assert expected in CONTENT_HASH_SQL
    for forbidden in ("j.raw", "fetched_at", "expired_at", "j.country", "j.city",
                      "salary_min", "salary_max", "x.family", "d.benefits",
                      "content_updated_at"):
        assert forbidden not in CONTENT_HASH_SQL
    for key in (*CHIAVI, "_jobposting", "ShortDescriptionStr"):
        assert key in RAW_DESCRIPTION_SQL


def _row(clean=False):
    values = [None] * 62
    values[0] = "job"
    values[2:5] = ["jsonld", "tenant", None]
    values[19] = None
    values[31] = None
    values[39] = None
    values[52:62] = ["Clean Co", "Clean fallback", "clean description", "clean salary",
                     "clean summary", "job" if clean else None, "pulito-v1", "hash",
                     False, "hash"]
    return values


def test_fallback_and_clean_company_resolution():
    companies = {("jsonld", "tenant"): ("Live Co", "direct", "example.com")}
    misses = {"job": ("Raw Co", "Fallback", "raw description", "raw salary", "raw summary")}
    row, clean = export_fast._complete_row(_row(False), misses, companies, {}, {})
    assert clean and row[4] == "Live Co" and row[19] == "raw description"
    row, clean = export_fast._complete_row(
        _row(True), misses, companies, {"job": [{"id": "source"}]}, {"job": ["Python"]})
    assert clean and row[4] == "Live Co" and row[19] == "clean description"
    assert row[31] == "clean summary" and row[39] == "clean salary"
    assert row[30] == ["Python"] and row[48] == [{"id": "source"}]


def test_aggregator_uses_raw_company_only():
    companies = {("jsonld", "tenant"): ("Live Co", "aggregator", "example.com")}
    row, clean = export_fast._complete_row(_row(True), {}, companies, {}, {})
    assert clean and row[4] == "Clean Co"


def test_outbox_forces_micro_query_fallback():
    row = _row(True)
    row[60] = True
    assert not export_fast._valid(row)
    misses = {"job": ("Raw Co", None, "fallback description", None, None)}
    row, _ = export_fast._complete_row(row, misses, {}, {}, {})
    assert row[19] == "fallback description"


def test_miss_query_returns_all_five_clean_fields():
    class Result:
        def fetchall(self):
            return [("job", "hash", "Co", "Fallback", "Description", "Salary", "Summary")]

    class Conn:
        def execute(self, *args):
            return Result()
    misses = export_fast._resolve_misses(Conn(), [_row(False)])
    assert misses["job"] == ("Co", "Fallback", "Description", "Salary", "Summary")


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


def test_tsv_unescape_null_empty_unicode_and_controls():
    assert export_fast._unescape_cell(b"\\N") is None
    assert export_fast._unescape_cell(b"") == ""
    assert export_fast._unescape_cell("città".encode()) == "città"
    assert export_fast._unescape_cell(b"a\\\\b") == "a\\b"
    assert export_fast._unescape_cell(b"a\\tb") == "a\tb"
    assert export_fast._unescape_cell(b"a\\nb") == "a\nb"
    assert export_fast._unescape_cell(b"a\\rb") == "a\rb"
    assert export_fast._unescape_cell(b"a\\053b") == "a+b"


def test_tsv_array_and_typed_fields():
    cells = [b"\\N"] * 62
    cells[0] = b"job"
    cells[12] = b'{"SQL","a,b",NULL,"NULL"}'
    cells[22] = b"{}"
    cells[13] = b"12.50"
    cells[38] = b'["remote"]'
    cells[46] = b"7"
    cells[60] = b"t"
    row = export_fast.parse_tsv_line(b"\t".join(cells))
    assert row[12] == ["SQL", "a,b", None, "NULL"]
    assert row[22] == [] and row[13] == 12.5 and row[38] == ["remote"]
    assert row[46] == 7 and row[60] is True and row[14] is None


def test_copy_buffers_preserve_complete_lines():
    buffers = list(export_fast._copy_buffers(iter([b"a\nb", b"\nc\n"]), size=2))
    assert buffers == [b"a\nb\n", b"c\n"]


def test_fast_query_has_no_raw_and_live_maps():
    assert "j.raw" not in export_fast._MAIN_SELECT
    assert "NOT EXISTS" not in export_fast._MAIN_SELECT
    assert "ORDER BY j.id" not in export_fast._MAIN_SELECT
    assert "ORDER BY k.posted_at DESC NULLS LAST,k.id" in export_fast._DUP_SQL
    assert "array_agg(DISTINCT c.canonical_name" in export_fast._TECH_SQL
    assert callable(backfill_ctid)


def test_merge_indice_matches_single_process():
    rows = [
        {"id": "1", "ats": "greenhouse", "company_slug": "acme", "company": "Acme",
         "country": "IT", "company_domain": "acme.it", "language": "it",
         "skills": ["SQL"], "technologies": ["DuckDB"], "active_jobs": 1,
         "posted_at": "2026-12-08T10:00:00+00:00"},
        {"id": "2", "ats": "greenhouse", "company_slug": "acme", "company": "Acme",
         "country": "IT", "company_domain": "acme.it", "language": "en",
         "skills": ["SQL", "Python"], "technologies": ["DuckDB", "Python"],
         "active_jobs": 1, "posted_at": "2026-12-08T11:00:00+00:00"},
    ]
    single = {}
    first = {}
    second = {}
    aggiorna_indice(first, rows[0])
    aggiorna_indice(second, rows[1])
    for row in rows:
        aggiorna_indice(single, row)
    merged = {}
    export_fast.merge_indice(merged, first)
    export_fast.merge_indice(merged, second)
    assert merged == single
