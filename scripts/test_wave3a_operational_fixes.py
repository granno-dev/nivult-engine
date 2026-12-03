from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import mock_open

from nivult.api_clienti import dati
from nivult.ats import esporta, salute


class CursorePagine:
    def __init__(self, conn):
        self.conn = conn
        self.righe = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def execute(self, sql, params):
        self.conn.calls.append((sql, params))
        self.righe = self.conn.pagine.pop(0)

    def fetchall(self):
        return self.righe


class ConnessionePagine:
    def __init__(self, pagine):
        self.pagine = pagine
        self.calls = []

    def cursor(self):
        return CursorePagine(self)


def test_delta_keyset_chiude_su_timestamp_e_id():
    ts = dt.datetime(2026, 12, 3, tzinfo=dt.UTC)
    prima = [(ts, f"id-{i}", f"riga-{i}") for i in range(2000)]
    seconda = [(ts, "id-finale", "riga-finale")]
    conn = ConnessionePagine([prima, seconda])

    blocchi = list(esporta._blocchi_delta_keyset(
        conn, "SELECT j.created_at, j.id, j.id FROM ats_jobs j",
        "WHERE j.created_at > %s AND j.created_at <= %s",
        ("precedente", ts), chiave="j.created_at"))

    assert len(blocchi) == 2
    assert blocchi[0][0] == ("riga-0",)
    assert blocchi[1] == [("riga-finale",)]
    assert len(conn.calls) == 2
    assert "ORDER BY j.created_at, j.id LIMIT %s" in conn.calls[0][0]
    assert "(j.created_at, j.id) > (%s, %s)" in conn.calls[1][0]
    assert conn.calls[1][1] == ("precedente", ts, ts, "id-1999", 2000)


class CursoreCutoff:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def execute(self, sql):
        assert sql == "SELECT now()"

    def fetchone(self):
        return (dt.datetime(2026, 12, 3, 8, tzinfo=dt.UTC),)


class ConnessioneCutoff:
    def cursor(self):
        return CursoreCutoff()

    def close(self):
        pass


def test_flusso_usa_autocommit_e_cutoff_db_per_tutti_i_flussi(monkeypatch, tmp_path):
    catturato = {}
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))

    def connect(_dsn, **kwargs):
        catturato.update(kwargs)
        return ConnessioneCutoff()

    monkeypatch.setattr(esporta.psycopg, "connect", connect)
    monkeypatch.setattr(esporta, "_leggi_cursore", lambda _c, fallback: fallback)
    monkeypatch.setattr(esporta, "_benchmark", lambda _c: {})
    monkeypatch.setattr(esporta, "carica_proiezione_sicura", lambda _c: None)
    monkeypatch.setattr(esporta, "_chiusure_massive_delta", lambda *_args: [])
    finestre = []

    def blocchi(_conn, _select, _where, params, **_kwargs):
        finestre.append(params)
        return iter(())

    monkeypatch.setattr(esporta, "_blocchi_delta_keyset", blocchi)
    stats = esporta.flusso("dsn", dry_run=True)

    assert catturato == {"autocommit": True}
    assert stats["nuove"] == stats["aggiornate"] == stats["chiuse"] == 0
    assert len(finestre) == 3
    cutoff = dt.datetime(2026, 12, 3, 8, tzinfo=dt.UTC)
    assert all(params[1] == cutoff for params in finestre)


def test_export_coppia_riparte_una_volta_dopo_admin_shutdown(monkeypatch):
    tentativi = []
    monkeypatch.setattr(esporta.time, "sleep", lambda _secondi: None)

    def export(_dsn, _campione):
        tentativi.append(1)
        if len(tentativi) == 1:
            raise esporta.psycopg.errors.AdminShutdown("synthetic restart")
        return 10, 2

    monkeypatch.setattr(esporta, "_esporta_coppia", export)

    assert esporta.esporta_coppia("dsn") == (10, 2)
    assert len(tentativi) == 2


def test_demo_stats_usa_manifest_con_companies_rows(monkeypatch):
    manifest = {
        "date": "2026-12-03", "companies_rows": 42,
        "vetrina": {"offerte": 1000, "paesi": 20, "nuove_24h": 45,
                    "chiuse_24h": 5},
    }
    monkeypatch.setattr("builtins.open", mock_open(read_data=json.dumps(manifest)))

    stats = dati.demo_stats()

    assert stats["aziende"] == 42
    assert stats["nuove_24h"] == 45
    assert stats["cambiamenti_24h"] == 50


class RispostaHttp:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class ClienteHttp:
    def __init__(self, *_args, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get(self, path):
        if path.startswith("/_cluster/health"):
            return RispostaHttp({"status": "green"})
        return RispostaHttp({"count": 100})


def test_salute_opensearch_green_e_worker_attivi(monkeypatch):
    monkeypatch.setattr(salute.httpx, "Client", ClienteHttp)
    monkeypatch.setattr(salute.subprocess, "run", lambda cmd, **_kwargs: SimpleNamespace(
        stdout=("nivult-opensearch-sync@1.service loaded active running worker\n"
                if "list-units" in cmd else "active\n")))

    assert salute._controlla_opensearch() == []


def test_nightly_non_ha_runner_generale_attivo():
    root = Path(__file__).resolve().parents[1]
    testo = (root / "deploy/ats-nightly.sh").read_text().splitlines()
    attive = [line for line in testo if not line.lstrip().startswith("#")]
    assert any("nivult.ats.runner --schema" in line for line in attive)
    assert not any("--thread 6 --limite 5000" in line for line in attive)
