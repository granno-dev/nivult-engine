from __future__ import annotations

import datetime as dt
import json
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import mock_open

from nivult.api_clienti import dati
from nivult.ats import esporta, runner, salute
from nivult.ats.adapters import AtsJob
from nivult.ats.company_names import nome_da_url
from nivult.ats.qualita_dati import normalizza_qualita_record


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
    monkeypatch.setattr(esporta, "sorgente_tecnologie", lambda _conn:
                        esporta.SorgenteTecnologie("tecnologie_v1", "schema JT assente"))
    monkeypatch.setattr(esporta, "_benchmark", lambda _c: {})
    monkeypatch.setattr(esporta, "carica_proiezione_sicura", lambda _c: None)
    monkeypatch.setattr(esporta, "_chiusure_massive_delta", lambda *_args: [])
    finestre = []
    selects = []

    def blocchi(_conn, _select, _where, params, **_kwargs):
        finestre.append(params)
        selects.append(_select)
        return iter(())

    monkeypatch.setattr(esporta, "_blocchi_delta_keyset", blocchi)
    stats = esporta.flusso("dsn", dry_run=True)

    assert catturato == {"autocommit": True}
    assert stats["nuove"] == stats["aggiornate"] == stats["chiuse"] == 0
    assert stats["technology_source"] == "tecnologie_v1"
    assert stats["technology_fallback"] is True
    assert stats["technology_fallback_reason"] == "schema JT assente"
    assert len(finestre) == 3
    assert all("LEFT JOIN tecnologie_v1 t" in select for select in selects[:2])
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

    assert stats["companies"] == 42
    assert stats["new_24h"] == 45
    assert stats["changes_24h"] == 50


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
    assert not any("nivult.ats.runner --schema" in line for line in attive)
    assert not any("--thread 6 --limite 5000" in line for line in attive)


def test_runner_schema_rimanda_al_migrator(capsys):
    try:
        runner.main(["--schema"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("runner --schema non e' fallito")

    assert "python -m nivult.migrate up --scope ats" in capsys.readouterr().err


def test_guardrail_ingresso_titolo_e_citta():
    job = AtsJob("greenhouse", "acme", "1", "  Engineer  ", "https://example.test/j/1",
                 city="Milano 20100")
    assert runner._normalizza_ingresso(job)
    assert job.title == "Engineer"
    assert job.city is None
    altro = AtsJob("greenhouse", "acme", "2", "Engineer", "https://example.test/j/2",
                   city="x" * 51)
    assert runner._normalizza_ingresso(altro)
    assert altro.city is None
    vuoto = AtsJob("greenhouse", "acme", "3", " ", "https://example.test/j/3")
    assert not runner._normalizza_ingresso(vuoto)
    assert runner._citta_o_none("6th of October City") is None
    assert runner._citta_o_none("100 Mile House") is None
    assert runner._citta_o_none("Milano") == "Milano"


def test_guardrail_record_salario_date_titolo_e_company_url():
    first = dt.datetime(2026, 12, 3, tzinfo=dt.UTC)
    last = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    record = normalizza_qualita_record({
        "title": "", "first_seen": first, "last_seen": last,
        "salary_min": 3800, "salary_max": 3200, "salary_currency": "USD",
        "city": "12345", "source_type": "direct", "company": "https://www.acme.com/careers",
    })
    assert record["title"] is None
    assert record["first_seen"] == last
    assert record["salary_min"] is None and record["salary_max"] is None
    assert record["has_salary"] is False
    assert record["city"] is None
    assert record["company"] == "Acme"
    assert nome_da_url("https://careers.example.com/jobs") == "Example"


def test_backoff_distingue_rate_limit_waf_ed_errori_permanenti():
    assert runner._backoff_seconds(429, 1) == 1800
    assert runner._backoff_seconds(429, 2) == 3600
    assert runner._backoff_seconds(403, 1) == 3600
    assert runner._backoff_seconds(404, 1) == 30 * 86400
    assert runner._backoff_seconds(410, 4) == 30 * 86400
    assert runner._backoff_seconds("dns", 2) == 30 * 86400
    assert runner._backoff_seconds(500, 20) == 6 * 3600


def test_dns_e_riconosciuto_nella_causa_annidata():
    try:
        try:
            raise socket.gaierror(-2, "Name or service not known")
        except socket.gaierror as exc:
            raise RuntimeError("connect failed") from exc
    except RuntimeError as exc:
        assert runner._errore_dns(exc)


def test_ukg_metadata_usa_leggi_board_esistente(monkeypatch):
    adapter = SimpleNamespace(client=object())
    calls = []

    def fake_leggi_board(client, slug):
        calls.append((client, slug))
        return {"company_name": "Acme", "site_domain": "acme.com"}

    monkeypatch.setattr("nivult.ats.ukg_nomi.leggi_board", fake_leggi_board)
    assert runner._leggi_meta_ukg(adapter, "board-guid") == {
        "company_name": "Acme", "site_domain": "acme.com", "company_name_source": "board"}
    assert calls == [(adapter.client, "board-guid")]


def test_ukg_bacheca_senza_nome_non_si_rilegge_in_errore_si(monkeypatch):
    adapter = SimpleNamespace(client=object())

    def senza_nome(client, slug):
        return {"company_name": None, "site_domain": None, "board_name": None}

    def in_errore(client, slug):
        raise RuntimeError("503")

    # 5xx/429/timeout: nessun marcatore, si riprova al giro dopo
    monkeypatch.setattr("nivult.ats.ukg_nomi.leggi_board", in_errore)
    assert runner._leggi_meta_ukg(adapter, "board-guid") is None
    for fn in (senza_nome,):
        monkeypatch.setattr("nivult.ats.ukg_nomi.leggi_board", fn)
        meta = runner._leggi_meta_ukg(adapter, "board-guid")
        assert meta["company_name"] is None and meta["company_name_source"] == "unresolved"
        # col marcatore scritto il giro dopo non rilegge, ne' sporco ne' senza dominio
        az = {"company_name": None, "site_domain": None,
              "company_name_source": meta["company_name_source"]}
        assert runner._ukg_da_leggere(az, True) is False
    # prima del tentativo si legge; una riparazione rivista non si rimette
    assert runner._ukg_da_leggere({"company_name": None, "company_name_source": None}, True)
    assert not runner._ukg_da_leggere({"company_name_source": "ripara:nomi7"}, True)
