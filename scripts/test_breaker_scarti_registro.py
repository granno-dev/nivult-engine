"""Circuit breaker sugli scarti di registro (13/12/2026).

Il conteggio `registro_senza_id` (fix a15a8c7) dichiara il buco ma non lo
ferma: il 09-12/12/2026 il build e' caduto TRE notti per una riga senza
identificativo e nessuno ha chiamato. Rete a due soglie:

  oltre 50 righe OPPURE l'1% delle candidate -> il build PROSEGUE (le righe
    sono gia' escluse) ma il report dichiara `registro_senza_id_allarme`
    con top 5 fonti — l'incidente lo apre la sentinella sul report;
  oltre il 20% delle candidate -> il registro si e' svuotato: il build si
    ferma PRIMA di pubblicare (sync_build_csv e' l'unica scrittura
    Postgres) e lo shadow precedente resta intatto.

Senza DB e senza rete. Copre:
(i)   le soglie pure: 50 righe, 1%, 20% (dentro/fuori, stretto);
(ii)  il report: `registro_candidati` sempre, allarme e per_fonte solo oltre
      soglia di allarme (e mai sulla soglia di stop, che non pubblica);
(iii) `_scarti_registro` su DuckDB: candidate, percentuale e top fonti;
(iv)  end-to-end dry-run: il report dell'allarme arriva col nuovo campo;
(v)   end-to-end stop: `run_outcore` si ferma e NESSUN passo successivo —
      risoluzione, golden, export, sync su Postgres — viene raggiunto.
"""
from __future__ import annotations

import csv
import socket
from pathlib import Path

import duckdb
import pytest

from nivult.ats import company_outcore as co
from nivult.ats.company_shadow import DuckDBConfig, configure_duckdb

ATS_ONE = "11111111-1111-4111-8111-111111111111"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


# ── (i) soglie pure ───────────────────────────────────────────────────

@pytest.mark.parametrize("scarti,atteso", [
    ({"senza_id": 0, "candidati": 0, "pct": 0.0, "per_fonte": {}}, "ok"),
    # soglia «50 righe»: il valore ESATTO della soglia e' fermo
    ({"senza_id": 50, "candidati": 100000, "pct": 0.05, "per_fonte": {}}, "ok"),
    ({"senza_id": 51, "candidati": 100000, "pct": 0.05, "per_fonte": {}}, "allarme"),
    # soglia «1%»: 1.00% e' fermo, 1.01% no
    ({"senza_id": 10, "candidati": 1000, "pct": 1.0, "per_fonte": {}}, "ok"),
    ({"senza_id": 11, "candidati": 1000, "pct": 1.1, "per_fonte": {}}, "allarme"),
    # la soglia assoluta vale anche sotto l'1% e viceversa (sono in OR)
    ({"senza_id": 60, "candidati": 100000, "pct": 0.06, "per_fonte": {}}, "allarme"),
    ({"senza_id": 5, "candidati": 100, "pct": 5.0, "per_fonte": {}}, "allarme"),
    # soglia «20%»: il valore ESATTO ferma? No — «supera» il 20%
    ({"senza_id": 200, "candidati": 1000, "pct": 20.0, "per_fonte": {}}, "allarme"),
    ({"senza_id": 201, "candidati": 1000, "pct": 20.1, "per_fonte": {}}, "stop"),
    ({"senza_id": 300, "candidati": 1000, "pct": 30.0, "per_fonte": {}}, "stop"),
    # stop vince sull'allarme
    ({"senza_id": 400, "candidati": 1000, "pct": 40.0, "per_fonte": {}}, "stop"),
])
def test_verdict_soglie(scarti, atteso):
    assert co._verdict_scarti(scarti) == atteso


def test_soglie_override_env(monkeypatch):
    monkeypatch.setattr(co, "REGISTRO_SENZA_ID_ALLARME_MIN", 2)
    monkeypatch.setattr(co, "REGISTRO_SENZA_ID_ALLARME_PCT", 0.5)
    monkeypatch.setattr(co, "REGISTRO_SENZA_ID_STOP_PCT", 5.0)
    assert co._verdict_scarti({"senza_id": 3, "candidati": 1000,
                               "pct": 0.3, "per_fonte": {}}) == "allarme"
    assert co._verdict_scarti({"senza_id": 60, "candidati": 1000,
                               "pct": 6.0, "per_fonte": {}}) == "stop"


# ── (ii) il report dichiara ───────────────────────────────────────────

def _report_vuoto() -> dict:
    return {"input": {}}


def test_dichiara_candidati_sempre_allarme_solo_oltre_soglia():
    report = _report_vuoto()
    co._dichiara_scarti(report, {"senza_id": 10, "candidati": 1000,
                                 "pct": 1.0, "per_fonte": {"sirene": 10}})
    assert report["input"]["registro_candidati"] == 1000
    assert "registro_senza_id_allarme" not in report["input"]
    assert "registro_senza_id_per_fonte" not in report["input"]

    report = _report_vuoto()
    co._dichiara_scarti(report, {"senza_id": 51, "candidati": 1000,
                                 "pct": 5.1, "per_fonte": {"borme_openmercantil": 40,
                                                           "ares": 11}})
    assert report["input"]["registro_candidati"] == 1000
    assert report["input"]["registro_senza_id_allarme"] is True
    assert report["input"]["registro_senza_id_per_fonte"] == \
        {"borme_openmercantil": 40, "ares": 11}

    # sulla soglia di stop NON si pubblica: niente report da dichiarare
    report = _report_vuoto()
    co._dichiara_scarti(report, {"senza_id": 300, "candidati": 1000,
                                 "pct": 30.0, "per_fonte": {"borme_openmercantil": 300}})
    assert "registro_senza_id_allarme" not in report["input"]


# ── fixture DuckDB (forma identica agli export del build) ─────────────

def _scrivi_csv(percorso: Path, colonne: tuple[str, ...], righe) -> None:
    with percorso.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(colonne)
        writer.writerows(righe)


def _righe_registro(n_ok: int, n_senza_id: int) -> list[tuple]:
    """n_ok righe con identificativo (candidate, derivabili) + n_senza_id
    righe prive di chiave (registro_id NULL/'' e website vuota), fra le
    fonti borme_openmercantil e ares."""
    fonte_ok = ("sirene", "brreg", "companies_house", "kbo")
    righe = []
    for i in range(n_ok):
        righe.append((ATS_ONE, fonte_ok[i % len(fonte_ok)], "FR", f"OK{i:08d}",
                      None, f"Vale {i} SA", None, None, None,
                      "2026-12-01T00:00:00Z", None))
    for i in range(n_senza_id):
        fonte = "borme_openmercantil" if i % 12 else "ares"
        registro_id = None if i % 2 else ""
        # country diversa per riga: le righe senza chiave hanno aziende
        # diverse (il PK reale e' company_id+fonte) e la risoluzione li
        # distingue; qui la company e' unica nel fixture
        righe.append((ATS_ONE, fonte, f"{i:02d}", registro_id, None,
                      f"Senza Cif {i} SL", None, None, None,
                      "2026-12-01T00:00:00Z", None))
    return righe


def _sorgenti(tmp_path: Path, righe_registro: list[tuple]):
    _scrivi_csv(tmp_path / "ats_companies.csv",
                ("company_id", "platform_id", "slug", "company_name", "site_domain",
                 "logo_domain", "country", "industry", "employees_wd", "pdl_founded",
                 "linkedin_url", "logo_url", "lei", "employees_site", "industry_site",
                 "site_description", "source_type", "observed_at"),
                [(ATS_ONE, "greenhouse", "acme", "Acme", "example.com", None, "US",
                  None, None, None, None, None, None, None, None, None, "direct",
                  "2026-12-01T00:00:00Z")])
    # un dominio reale: con zero domini `policies` resterebbe vuota e
    # `_insert_batches` non digerisce il CSV vuoto (edge noto, fuori scope)
    _scrivi_csv(tmp_path / "company_domains.csv",
                ("domain_id", "domain", "company_name", "country", "lei",
                 "source", "checked_at", "created_at"),
                [("33333333-3333-4333-8333-333333333333", "example.com", "Acme",
                  "US", None, "fixture", "2026-12-01T00:00:00Z",
                  "2026-12-01T00:00:00Z")])
    _scrivi_csv(tmp_path / "aziende_registro.csv",
                ("company_id", "source", "country", "registro_id", "website",
                 "legal_name", "region", "city", "founded", "observed_at", "evidence"),
                righe_registro)
    _scrivi_csv(tmp_path / "aziende_pdl.csv",
                ("id", "dominio", "nome", "fondata", "fascia", "localita",
                 "regione", "paese", "paese_nome", "settore", "linkedin_url",
                 "observed_at"), [])
    _scrivi_csv(tmp_path / "organizations.csv",
                ("name", "wikidata_qid", "website", "industry", "employees",
                 "country", "logo_url", "observed_at"), [])
    _scrivi_csv(tmp_path / "bilanci.csv",
                ("lei", "periodo_fine", "fonte", "nome", "paese", "dipendenti",
                 "dominio", "fxo_id", "observed_at"), [])
    _scrivi_csv(tmp_path / "aziende_vendibili.csv",
                ("company_id", "nome", "dominio", "paese", "settore",
                 "dipendenti", "lei"), [])
    _scrivi_csv(tmp_path / "aziende_dettagli.csv",
                ("company_id", "legal_name", "hq_country", "hq_city", "founded",
                 "description"), [])
    con = duckdb.connect()
    configure_duckdb(con, DuckDBConfig(temp_dir=str(tmp_path / "duckdb-tmp")))
    co._create_uuid5(con)
    co._create_priority_rules(con)
    con.execute("""
        CREATE TABLE company_claims (
          claim_id UUID,entity_key VARCHAR,attribute VARCHAR,value_type VARCHAR,
          value_json JSON,value_text VARCHAR,value_num DOUBLE,value_date DATE,
          value_bool BOOLEAN,source VARCHAR,source_record_id VARCHAR,source_snapshot VARCHAR,
          status VARCHAR,verification VARCHAR,priority SMALLINT,confidence REAL,
          completeness SMALLINT,observed_at TIMESTAMP,ingested_at TIMESTAMP,
          normalization_version VARCHAR,value_hash VARCHAR,evidence JSON
        )
    """)
    paths = {nome: str(tmp_path / f"{nome}.csv") for nome in (
        "ats_companies", "company_domains", "aziende_pdl", "aziende_registro",
        "organizations", "bilanci", "aziende_vendibili", "aziende_dettagli")}
    return con, paths


# ── (iii) _scarti_registro su DuckDB ──────────────────────────────────

def test_scarti_registro_conteggio_e_top_fonti(tmp_path):
    righe = _righe_registro(540, 60)   # 600 candidate, 60 scarti = 10%
    con, paths = _sorgenti(tmp_path, righe)
    try:
        senza_id = co._create_sources(con, paths, "all")
        assert senza_id == 60
        scarti = co._scarti_registro(con, "all", senza_id)
        assert scarti["candidati"] == 600
        assert scarti["senza_id"] == 60
        assert scarti["pct"] == 10.0
        # 60 scarti: 55 borme (i % 12 != 0 per i=1..59 -> 55) + 5 ares
        assert scarti["per_fonte"] == {"borme_openmercantil": 55, "ares": 5}
        assert co._verdict_scarti(scarti) == "allarme"
    finally:
        con.close()


# ── (iv) end-to-end: il report col nuovo campo ────────────────────────

def test_run_outcore_dry_run_dichiara_allarme_nel_report(tmp_path):
    # 60 scarti su 600 candidate = 10%: oltre l'1%, sotto il 20% —
    # il build completa e il report dichiara.
    con, paths = _sorgenti(tmp_path, _righe_registro(540, 60))
    con.close()
    lavoro = tmp_path / "work"
    lavoro.mkdir()
    report = co.run_outcore(
        "postgresql://unused-sotto-dry-run", paths=paths, work=lavoro,
        pdl_parquet=None, dry_run=True, scope="all",
        config=DuckDBConfig(threads=1, temp_dir=str(tmp_path / "duckdb-tmp")),
    )
    assert report["input"]["registro_senza_id"] == 60
    assert report["input"]["registro_candidati"] == 600
    assert report["input"]["registro_senza_id_allarme"] is True
    assert report["input"]["registro_senza_id_per_fonte"] == \
        {"borme_openmercantil": 55, "ares": 5}
    assert report["dry_run"] is True


# ── (v) end-to-end: lo stop e' PRIMA di ogni scrittura/publish ────────

def test_run_outcore_stop_prima_di_qualunque_passo_successivo(tmp_path, monkeypatch):
    con, paths = _sorgenti(tmp_path, _righe_registro(700, 300))  # 300/1000 = 30%
    con.close()
    raggiunti: list[str] = []

    def _vietato(nome):
        def _fn(*args, **kwargs):
            raggiunti.append(nome)
            raise AssertionError(f"{nome} non deve essere raggiunto col breaker stop")
        return _fn

    # tutto cio' che sta dopo _create_sources/_scarti_registro: se lo stop
    # e' davvero prima di ogni scrittura, nessuno di questi parte
    for nome in ("_create_parquet_claims", "_dedupe_claims", "_resolution",
                 "_insert_resolution", "_create_golden", "_report", "_export"):
        monkeypatch.setattr(co, nome, _vietato(nome))
    monkeypatch.setattr(co, "sync_build_csv", _vietato("sync_build_csv"))
    lavoro = tmp_path / "work"
    lavoro.mkdir()
    with pytest.raises(co.ScartiRegistroEccessivi) as excinfo:
        co.run_outcore(
            "postgresql://unused-sotto-stop", paths=paths, work=lavoro,
            pdl_parquet=None, dry_run=False, scope="all",
            config=DuckDBConfig(threads=1, temp_dir=str(tmp_path / "duckdb-tmp")),
        )
    messaggio = str(excinfo.value)
    assert "30.0%" in messaggio and "stop" in messaggio
    assert raggiunti == []
