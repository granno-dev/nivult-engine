"""Banco senza DB per l'interruttore delle fonti spente (LinkedIn 11/12/2026,
Bundesagentur/MyCareersFuture/ePraca 16/12/2026)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nivult import report
from nivult.ats import descrizioni, servizi_pubblici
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


@pytest.mark.parametrize("flag,funzione", [
    ("--bundesanstellung", "scarica_bundesagentur"),
    ("--mycareersfuture", "scarica_mycareersfuture"),
    ("--epraca", "scarica_epraca"),
])
def test_servizi_pubblici_rifiuta_le_tre_fonti_escluse(flag, funzione, capsys):
    with mock.patch.dict("os.environ", {
        "NIVULT_BUNDESAGENTUR_ATTIVO": "1",
        "NIVULT_MYCAREERSFUTURE_ATTIVO": "1",
        "NIVULT_EPRACA_ATTIVO": "1",
    }), mock.patch.object(servizi_pubblici, funzione) as scarica, \
            mock.patch.object(servizi_pubblici.psycopg, "connect") as connect:
        with pytest.raises(SystemExit) as exc:
            servizi_pubblici.main([flag])
        assert exc.value.code != 0
        err = capsys.readouterr().err
        assert flag.lstrip("-") in err
        assert "16/12/2026" in err
        scarica.assert_not_called()
        connect.assert_not_called()


@pytest.mark.parametrize("funzione,piattaforma", [
    (servizi_pubblici.scarica_bundesagentur, "bundesanstellung"),
    (servizi_pubblici.scarica_mycareersfuture, "mycareersfuture"),
    (servizi_pubblici.scarica_epraca, "epraca"),
])
def test_funzioni_scarica_delle_fonti_escluse_non_toccano_rete_ne_db(funzione, piattaforma):
    with mock.patch.object(servizi_pubblici.httpx, "Client") as http, \
            mock.patch.object(servizi_pubblici.psycopg, "connect") as connect:
        with pytest.raises(RuntimeError, match=piattaforma):
            funzione("postgresql://non-usato")
        http.assert_not_called()
        connect.assert_not_called()


def test_descrizioni_rifiuta_bundesanstellung(capsys):
    with mock.patch.object(descrizioni.httpx, "Client") as http, \
            mock.patch.object(descrizioni.psycopg, "connect") as connect:
        with pytest.raises(SystemExit) as exc:
            descrizioni.main(["--bundesanstellung"])
        assert exc.value.code != 0
        assert "bundesanstellung" in capsys.readouterr().err
        http.assert_not_called()
        connect.assert_not_called()


def test_nightly_non_raccoglie_le_tre_fonti_escluse_ma_tiene_le_altre():
    for rel in ("deploy/ats-nightly.sh", "src/nivult/ats/ats-nightly.sh",
                "deploy/arricchisci-continua.sh"):
        righe = (ROOT / rel).read_text().splitlines()
        attive = [r for r in righe if not r.lstrip().startswith("#")]
        for flag in ("--bundesanstellung", "--mycareersfuture", "--epraca"):
            assert not any(flag in r for r in attive), f"{rel}: {flag} ancora attivo"
    nightly = (ROOT / "deploy/ats-nightly.sh").read_text().splitlines()
    attive = "\n".join(r for r in nightly if not r.lstrip().startswith("#"))
    for flag in ("--arbetsformedlingen", "--francetravail", "--eures", "--nva"):
        assert flag in attive
