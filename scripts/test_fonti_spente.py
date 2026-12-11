"""Banco senza DB per l'interruttore delle fonti spente (LinkedIn, 11/12/2026)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nivult import report
from nivult.ingestion import runner
from nivult.ingestion.sources.linkedin import LinkedInClient


class CursoreFinto:
    def __init__(self):
        self.chiamate: list[tuple[str, tuple]] = []

    def execute(self, sql, params=()):
        self.chiamate.append((sql, params))

    def fetchall(self):
        return []


def test_linkedin_spento_di_default():
    with mock.patch.dict("os.environ", {}, clear=False):
        os.environ.pop("NIVULT_LINKEDIN_ATTIVO", None)
        assert runner.fonti_spente() == frozenset({"linkedin"})
        assert "linkedin" not in [c.source for c in runner.clients_for("IT")]
        assert "linkedin" not in [c.source for c in runner.clients_for("FR")]
        assert "linkedin" not in [c.source for c in runner.clients_for("SE")]
        assert "indeed" in [c.source for c in runner.clients_for("IT")]
        assert "france_travail" in [c.source for c in runner.clients_for("FR")]
        assert "arbetsformedlingen" in [c.source for c in runner.clients_for("SE")]


def test_linkedin_riaccendibile_da_ambiente():
    with mock.patch.dict("os.environ", {"NIVULT_LINKEDIN_ATTIVO": "1"}):
        assert runner.fonti_spente() == frozenset()
        clienti = runner.clients_for("IT")
        assert LinkedInClient in clienti


def test_report_tace_sulle_fonti_spente_ma_non_nasconde_le_attive():
    with mock.patch.dict("os.environ", {}, clear=False):
        os.environ.pop("NIVULT_LINKEDIN_ATTIVO", None)
        cur = CursoreFinto()
        assert report.allarmi(cur) == []
        query_run = [(sql, params) for sql, params in cur.chiamate
                     if "FROM ingestion_runs" in sql]
        assert len(query_run) == 2
        for sql, params in query_run:
            assert "NOT (source = ANY(%s))" in sql
            assert params[0] == ["fantastic", "linkedin"]

    with mock.patch.dict("os.environ", {"NIVULT_LINKEDIN_ATTIVO": "1"}):
        cur = CursoreFinto()
        report.allarmi(cur)
        query_run = [(sql, params) for sql, params in cur.chiamate
                     if "FROM ingestion_runs" in sql]
        for _, params in query_run:
            assert params[0] == ["fantastic"]
