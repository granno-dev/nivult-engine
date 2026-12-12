"""Banco della riga di registro senza identificativo (12/12/2026).

Caso reale: scheda borme_openmercantil entrata in aziende_registro con
registro_id NULL (la risposta openmercantil non esponeva il 'cif') e
website vuota. Il ramo "registry" dei claim le assegnava entity_key NULL —
'registry-invalid:' || NULL e' NULL — e il COPY su tmp_company_claims*
cadeva su entity_key NOT NULL: build shadow abortito 09-11/12.

Senza DB e senza rete. Copre:
(i)   `_create_sources` esclude dal ramo registry/gleif le righe senza
      chiave derivabile (registro_id NULL o vuoto, nessun dominio) e
      nessun claim finisce con entity_key NULL;
(ii)  il conteggio `registro_senza_id` e' ritornato, loggato e riflette le
      righe escluse (NULL e stringa vuota);
(iii) la riga senza id MA con dominio resta agganciata per altra via
      (entity_key dal dominio: ripiego legittimo, non inventa chiavi);
(iv)  le righe con identificativo sono invariate (parita': stesse chiavi);
(v)   `registri_imprese.scrivi_scheda` non scrive la riga senza
      identificativo e la conta in `stats['senza_id']`.
"""
from __future__ import annotations

import csv
import socket
from pathlib import Path

import duckdb
import pytest

from nivult.ats.company_outcore import (
    _create_priority_rules,
    _create_sources,
    _create_uuid5,
)
from nivult.ats.company_shadow import DuckDBConfig, configure_duckdb
from nivult.ats.registri_imprese import scrivi_scheda


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


def valid_lei(base: str) -> str:
    assert len(base) == 18
    expanded = "".join(
        str(ord(char) - 55) if char.isalpha() else char for char in base
    ) + "00"
    return base + f"{98 - int(expanded) % 97:02d}"


LEI_ONE = valid_lei("ABCDEFGHIJKLMNOPQR")
ATS_ONE = "11111111-1111-4111-8111-111111111111"
CID_NULL = "22222222-2222-4222-8222-222222222222"
CID_VUOTO = "33333333-3333-4333-8333-333333333333"
CID_DOMINIO = "44444444-4444-4444-8444-444444444444"

# company_id, source, country, registro_id, website, legal_name, region,
# city, founded, observed_at, evidence — forma identica agli export
# (`company_shadow.EXPORT_QUERIES`). None = NULL Postgres, "" = ''.
REGISTRO = [
    (ATS_ONE, "borme_openmercantil", "ES", "A12345678", None, "Acme Vale SL",
     None, None, None, "2026-12-01T00:00:00Z", None),
    (CID_NULL, "borme_openmercantil", "ES", None, None, "Senza Cif SL",
     None, None, None, "2026-12-01T00:00:00Z", None),
    (CID_VUOTO, "borme_openmercantil", "ES", "", None, "Cif Vuoto SL",
     None, None, None, "2026-12-01T00:00:00Z", None),
    (CID_DOMINIO, "borme_openmercantil", "ES", None, "example.com",
     "Con Dominio SL", None, None, None, "2026-12-01T00:00:00Z", None),
    (ATS_ONE, "gleif", "US", LEI_ONE, None, "Amgen Inc",
     None, None, None, "2026-12-01T00:00:00Z", None),
]


def _scrivi_csv(percorso: Path, colonne: tuple[str, ...], righe: list[tuple]) -> None:
    with percorso.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(colonne)
        writer.writerows(righe)


def _apri_sorgenti(tmp_path: Path):
    """Le 6 tabelle sorgente come CSV di forma identica agli export del
    build, poi la vera `_create_sources`. Chiude la connessione nel test."""
    ats_cols = ("company_id", "platform_id", "slug", "company_name", "site_domain",
                "logo_domain", "country", "industry", "employees_wd", "pdl_founded",
                "linkedin_url", "logo_url", "lei", "employees_site", "industry_site",
                "site_description", "source_type", "observed_at")
    _scrivi_csv(tmp_path / "ats_companies.csv", ats_cols,
                [(ATS_ONE, "greenhouse", "acme", "Acme", None, None, "US",
                  None, None, None, None, None, None, None, None, None, "direct",
                  "2026-12-01T00:00:00Z")])
    reg_cols = ("company_id", "source", "country", "registro_id", "website",
                "legal_name", "region", "city", "founded", "observed_at", "evidence")
    _scrivi_csv(tmp_path / "aziende_registro.csv", reg_cols, REGISTRO)
    _scrivi_csv(tmp_path / "company_domains.csv",
                ("domain_id", "domain", "company_name", "country", "lei",
                 "source", "checked_at", "created_at"), [])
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
    con = duckdb.connect()
    configure_duckdb(con, DuckDBConfig(temp_dir=str(tmp_path / "duckdb-tmp")))
    _create_uuid5(con)
    _create_priority_rules(con)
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
        "organizations", "bilanci")}
    return con, paths


def test_righe_senza_id_escluse_contate_nessuna_chiave_null(tmp_path):
    con, paths = _apri_sorgenti(tmp_path)
    fasi = []

    def log(phase, rows=None):
        fasi.append((phase, rows))

    try:
        senza_id = _create_sources(con, paths, "all", log=log)
        assert senza_id == 2
        assert ("registro_senza_id", 2) in fasi
        # (i): nessun claim con chiave NULL — prima il COPY cadeva qui
        nulle = con.execute(
            "SELECT count(*) FROM company_claims WHERE entity_key IS NULL"
        ).fetchone()[0]
        assert nulle == 0
        # (ii): NULL e stringa vuota escluse dal ramo, non solo dalla chiave
        escluse = con.execute(
            "SELECT count(*) FROM company_claims "
            "WHERE value_text IN ('Senza Cif SL', 'Cif Vuoto SL')"
        ).fetchone()[0]
        assert escluse == 0
        # (iv): la riga con CIF valida e' invariata, chiave di registro
        chiave_valida = con.execute(
            "SELECT count(*) FROM company_claims "
            "WHERE entity_key='registry:ES:A12345678'"
        ).fetchone()[0]
        assert chiave_valida == 3  # registry_key, legal_name, hq_country
        # (iii): senza id ma con dominio resta agganciata via dominio
        chiave_dominio = con.execute(
            "SELECT count(*) FROM company_claims "
            "WHERE entity_key='domain:example.com'"
        ).fetchone()[0]
        assert chiave_dominio == 3  # primary_domain, legal_name, hq_country
        # (iv): il ramo gleif con LEI valido non cambia
        chiave_lei = con.execute(
            "SELECT count(*) FROM company_claims WHERE entity_key=?",
            [f"lei:{LEI_ONE}"],
        ).fetchone()[0]
        assert chiave_lei == 3  # lei, legal_name, hq_country
    finally:
        con.close()


class _CursoreFinto:
    """Registra le execute: la guardia nuova deve impedire la scrittura."""

    def __init__(self):
        self.chiamate = []

    def execute(self, sql, params=None):
        self.chiamate.append((sql, params))


def test_scrivi_scheda_senza_identificativo_non_scrive_e_conta():
    cursore = _CursoreFinto()
    # scheda nulla: come prima
    assert scrivi_scheda(cursore, "cid", "borme_openmercantil", None) is False
    # il caso dell'incidente: openmercantil ha matchato per nome ma senza
    # 'cif' — legal_name e legal_form bastavano a far scrivere la riga
    scheda = {"legal_name": "Senza Cif SL", "legal_form": "SL",
              "country": "ES", "status": "active"}
    stats = {"schede": 0}
    assert scrivi_scheda(cursore, "cid", "borme_openmercantil", scheda, stats) is False
    assert stats["senza_id"] == 1
    assert cursore.chiamate == []
    # stringa vuota: identico trattamento
    scheda_vuota = {"registro_id": "", "legal_name": "Cif Vuoto SL",
                    "legal_form": "SL", "country": "ES"}
    assert scrivi_scheda(cursore, "cid", "borme_openmercantil", scheda_vuota, stats) is False
    assert stats["senza_id"] == 2
    assert cursore.chiamate == []
    # con identificativo si scrive come prima, senza toccare il contatore
    scheda_ok = {"registro_id": "A12345678", "legal_name": "Acme Vale SL",
                 "legal_form": "SL", "country": "ES"}
    assert scrivi_scheda(cursore, "cid", "borme_openmercantil", scheda_ok, stats) is True
    assert stats["senza_id"] == 2
    assert len(cursore.chiamate) == 1
    # scheda con id ma senza altri campi descrittivi: guardia preesistente,
    # non conta come senza_id
    assert scrivi_scheda(cursore, "cid", "borme_openmercantil",
                         {"registro_id": "B87654321"}, stats) is False
    assert stats["senza_id"] == 2
    assert len(cursore.chiamate) == 1
