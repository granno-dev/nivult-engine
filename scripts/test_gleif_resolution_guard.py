"""Banco del ridisegno GLEIF (09/12/2026): LEI solo come chiave forte.

Senza DB e senza rete. Copre:
(i)  la scheda `gleif:bulk` NON produce registry-id (chiave `lei:` sola) —
     attraverso la pipeline vera `company_outcore._resolution`;
(ii) il LEI unisce i componenti come `lei:<LEI>`;
(iii) EDGAR+GLEIF stesso paese: nessuna quarantena col disegno nuovo,
     quarantena col vecchio (scheda senza marcatore = comportamento del
     modulo API, congelato) — replica dell'incidente dell'8/12;
(iv) i match che fonderebbero/cambierebbero componenti sono esclusi
     (`gleif_merge._viola` + attributione);
(v)  fill-only: gia' coperto dal banco di check_gleif_bulk (piano_match);
(vi) la guardia di `--applica` (`verifica_report_prova`) e il sim in
     memoria (`gleif_merge._risolvi`) su entrambi i disegni.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import socket
from pathlib import Path

import duckdb
import pytest

from nivult.ats import gleif_merge
from nivult.ats.company_outcore import _create_lookups, _resolution
from nivult.ats.company_resolution import (
    GLEIF_BULK_MARKER,
    scheda_gleif_bulk,
)
from nivult.ats.company_shadow import DuckDBConfig, configure_duckdb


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
LEI_TWO = valid_lei("ZYXWVUTSRQPONMLKJI")
EDGAR_CIK = "0000318154"


def _scrivi_csv(percorso: Path, colonne: tuple[str, ...], righe: list[tuple]) -> None:
    with percorso.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(colonne)
        writer.writerows(righe)


def _apri_fixture(tmp_path: Path, registro: list[tuple], ats_lei: str | None = None):
    """La pipeline vera outcore su CSV di forma identica agli export del
    build (`company_shadow.EXPORT_QUERIES`, con la colonna evidence).
    Chiude la connessione con `.close()` nel test."""
    ats_cols = ("company_id", "platform_id", "slug", "company_name", "site_domain",
                "logo_domain", "country", "industry", "employees_wd", "pdl_founded",
                "linkedin_url", "logo_url", "lei", "employees_site", "industry_site",
                "site_description", "source_type", "observed_at")
    _scrivi_csv(tmp_path / "ats_companies.csv", ats_cols,
                [("11111111-1111-4111-8111-111111111111", "greenhouse", "acme",
                  "Acme", "amgen.brand-a.com", None, "US", None, None, None,
                  None, None, ats_lei, None, None, None, "direct",
                  "2026-12-01T00:00:00Z")])
    reg_cols = ("company_id", "source", "country", "registro_id", "website",
                "legal_name", "region", "city", "founded", "observed_at", "evidence")
    _scrivi_csv(tmp_path / "aziende_registro.csv", reg_cols, registro)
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
    paths = {nome: str(tmp_path / f"{nome}.csv") for nome in (
        "ats_companies", "company_domains", "aziende_pdl", "aziende_registro",
        "organizations", "bilanci")}
    for nome, path in paths.items():
        con.execute(f"CREATE TABLE src_{nome} AS SELECT * FROM read_csv("
                    f"'{path}', header=true, all_varchar=true)")
    _create_lookups(con, "all")
    return con


def _entita_di_tenant(result, tenant_id: str):
    gid = next((m.golden_id for m in result.members
                if m.ats_company_id == tenant_id), None)
    entita = next((e for e in result.entities if e.golden_id == gid), None)
    return entita


REG_EDGAR = ("11111111-1111-4111-8111-111111111111", "edgar", "US", EDGAR_CIK,
             None, "Amgen Inc", None, None, None, "2026-12-01T00:00:00Z", None)


def test_scheda_bulk_nuovo_mai_registry_id_niente_quarantena(tmp_path):
    registro = [REG_EDGAR,
                ("11111111-1111-4111-8111-111111111111", "gleif", "US", LEI_ONE,
                 None, "Amgen Inc", None, None, None, "2026-12-01T00:00:00Z",
                 json.dumps({"merge": GLEIF_BULK_MARKER}))]
    con = _apri_fixture(tmp_path, registro, ats_lei=LEI_ONE)
    try:
        result = _resolution(con, "all")
    finally:
        con.close()
    entita = _entita_di_tenant(result, "11111111-1111-4111-8111-111111111111")
    assert entita is not None
    # (i)+(iii): attiva, lei: presente, registry:US:<LEI> assente, EDGAR presente
    assert entita.status == "active"
    assert f"lei:{LEI_ONE}" in entita.entity_keys
    assert "registry:US:0000318154" in entita.entity_keys
    le_digits = "".join(ch for ch in LEI_ONE if ch.isdigit())
    assert f"registry:US:{le_digits.zfill(10)}" not in entita.entity_keys
    assert all(e.status == "active" for e in result.entities)
    # il LEI e' la chiave che tiene insieme tenant e scheda (ii)
    assert len(entita.subject_keys) == 3  # tenant + scheda edgar + scheda gleif


def test_scheda_gleif_vecchia_congelata_quarantena_regressione(tmp_path):
    # stessa scena ma scheda senza marcatore (modulo API): comportamento
    # vecchio = quarantena, identico a prima del ridisegno
    registro = [REG_EDGAR,
                ("11111111-1111-4111-8111-111111111111", "gleif", "US", LEI_ONE,
                 None, "Amgen Inc", None, None, None, "2026-12-01T00:00:00Z", None)]
    con = _apri_fixture(tmp_path, registro, ats_lei=LEI_ONE)
    try:
        result = _resolution(con, "all")
    finally:
        con.close()
    entita = _entita_di_tenant(result, "11111111-1111-4111-8111-111111111111")
    assert entita.status == "quarantined"
    assert entita.canonical_key.startswith("quarantined:")
    conflitti = entita.conflict_evidence["conflicts"]
    assert "US" in conflitti["registries"]
    le_digits = "".join(ch for ch in LEI_ONE if ch.isdigit()).zfill(10)
    assert sorted(conflitti["registries"]["US"]) == sorted([EDGAR_CIK, le_digits])


def test_scheda_gleif_bulk_riconoscimento():
    assert scheda_gleif_bulk("gleif", {"merge": "gleif:bulk"}) is True
    assert scheda_gleif_bulk("gleif", '{"merge": "gleif:bulk"}') is True
    assert scheda_gleif_bulk("gleif", '{"merge": "altro"}') is False
    assert scheda_gleif_bulk("gleif", "non json") is False
    assert scheda_gleif_bulk("gleif", None) is False
    assert scheda_gleif_bulk("edgar", {"merge": "gleif:bulk"}) is False
    assert scheda_gleif_bulk("gleif", {}) is False


def _righe_sim(evidenza_scheda):
    return {
        "ats": [("t1", "greenhouse", "acme", "amgen.brand-a.com", None,
                 LEI_ONE, None, "direct")],
        "domini": [],
        "registro": [("t1", "edgar", "US", EDGAR_CIK, None, None),
                     ("t1", "gleif", "US", LEI_ONE, None, evidenza_scheda)],
        "bilanci": [],
    }


def _simula(righe, *, escludi_bulk):
    lookup: dict = {}
    dom_leis, target_d, target_l = gleif_merge._prepara(righe, lookup)
    reg_tuples, reg_chiavi = gleif_merge._reg_indici(righe)
    ats_ids = {r[0] for r in righe["ats"]}
    chiavi = gleif_merge._chiavi_unione(righe, lookup, dom_leis, target_d,
                                        target_l, ats_ids, reg_chiavi)
    chiusura = gleif_merge._bfs_chiusura(chiavi, [("ats", 0)])
    return gleif_merge._risolvi(righe, chiusura, lookup=lookup, dom_leis=dom_leis,
                                reg_tuples_per_azienda=reg_tuples,
                                escludi_bulk=escludi_bulk, salta_registro=set())


def test_sim_disegni_nuovo_e_vecchio():
    # nuovo: la chiave d'unione della scheda e' lei: sola -> nessun conflitto
    nuovo = _simula(_righe_sim(json.dumps({"merge": GLEIF_BULK_MARKER})),
                    escludi_bulk=True)
    entita = _entita_di_tenant(nuovo, "t1")
    assert entita.status == "active"
    assert f"lei:{LEI_ONE}" in entita.entity_keys
    # la scheda EDGAR si unisce al tenant via chiave registry condivisa
    assert "registry:edgar:US:0000318154" in entita.subject_keys
    assert len(entita.subject_keys) == 3
    le_digits = "".join(ch for ch in LEI_ONE if ch.isdigit()).zfill(10)
    assert f"registry:US:{le_digits}" not in entita.entity_keys
    # vecchio (controprova): la scheda entra come registry-id -> quarantena
    vecchio = _simula(_righe_sim(json.dumps({"merge": GLEIF_BULK_MARKER})),
                      escludi_bulk=False)
    entita_v = _entita_di_tenant(vecchio, "t1")
    assert entita_v.status == "quarantined"
    assert "registries" in entita_v.conflict_evidence["conflicts"]


def test_sim_due_lei_diversi_stesso_componente_conflitto():
    # stesso registry-id (scheda duplicata), LEI diversi: il componente
    # unificato dalla chiave registry ha due LEI -> conflitto -> quarantena
    righe = {
        "ats": [("t1", "greenhouse", "acme", "a.brand-a.com", None,
                 LEI_ONE, None, "direct"),
                ("t2", "lever", "acme2", "b.brand-b.com", None,
                 LEI_TWO, None, "direct")],
        "domini": [],
        "registro": [("t1", "edgar", "US", EDGAR_CIK, None, None),
                     ("t2", "edgar", "US", EDGAR_CIK, None, None)],
        "bilanci": [],
    }
    result = _simula(righe, escludi_bulk=True)
    entita = _entita_di_tenant(result, "t1")
    assert _entita_di_tenant(result, "t2").golden_id == entita.golden_id
    assert entita.status == "quarantined"
    assert "lei" in entita.conflict_evidence["conflicts"]


def test_viola_invarianti():
    prima = {"golden_id": "g1", "status": "active", "entity_kind": "company"}
    dopo_quar = {"golden_id": "gq", "status": "quarantined", "entity_kind": "unresolved"}
    assert "quarantina_nuova" in gleif_merge._viola(
        "t1", prima, dopo_quar, {"t1"}, {}, {}, {})
    assert "golden_cambiato" in gleif_merge._viola(
        "t1", prima, {**prima, "golden_id": "g2"}, {"t1"}, {}, {"t1": "g2"}, {})
    # fusione: nel componente dopo c'e' un tenant con golden prima diverso
    assert "fusione_componenti" in gleif_merge._viola(
        "t1", prima, prima, {"t1", "t2"}, {"t2": "g9"}, {"t1": "g1", "t2": "g1"},
        {"g1": {"t1", "t2"}})
    # split: i membri del golden prima finiscono in due componenti dopo
    assert "componente_spezzato" in gleif_merge._viola(
        "t1", prima, prima, {"t1"}, {"t1": "g1", "t2": "g1"},
        {"t1": "g1", "t2": "gX"}, {"g1": {"t1", "t2"}})
    assert gleif_merge._viola("t1", prima, prima, {"t1"}, {"t1": "g1"},
                              {"t1": "g1"}, {"g1": {"t1"}}) == []


def test_overlay_da_piani_solo_applica():
    piani = [
        {"esito": "applica", "set_lei": ("ats", "t1"), "lei": LEI_ONE,
         "tenant_id": "t1", "scheda": {"country": "US"}},
        {"esito": "applica", "set_lei": ("dominio", "acme.example"),
         "lei": LEI_TWO, "dominio": "acme.example", "scheda": None},
        {"esito": "salta", "motivo": "x", "lei": LEI_TWO},
        {"esito": "invariato", "lei": LEI_ONE},
    ]
    overlay = gleif_merge._overlay_da_piani(piani)
    assert overlay["ats_lei"] == {"t1": LEI_ONE}
    assert overlay["dominio_lei"] == {"acme.example": LEI_TWO}
    assert overlay["schede"] == [{"tenant_id": "t1", "lei": LEI_ONE,
                                  "country": "US"}]


def _report_finto(percorso: Path, **override) -> dict:
    # generato_at relativo a ORA: la guardia dell'eta' (24h) si applica ai
    # report difettosi sotto, quello buono deve essere accettato sempre
    report = {
        "generato_at": (dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)).isoformat(),
        "disegno": "nuovo",
        "completo": True,
        "invarianti_zero": True,
        "export_sha256": gleif_merge._sha256_file(percorso),
        "violazioni": {},
    }
    report.update(override)
    return report


def test_verifica_report_prova_guardie(tmp_path):
    export = tmp_path / gleif_merge.EXPORT_NOME
    export.write_text('{"riga": 1}\n')
    # mancante
    with pytest.raises(SystemExit):
        gleif_merge.verifica_report_prova(tmp_path, export)
    # serie di report difettosi
    difettosi = [
        _report_finto(export, disegno="vecchio"),
        _report_finto(export, completo=False),
        _report_finto(export, invarianti_zero=False, violazioni={"quarantina_nuova": 3}),
        _report_finto(export, export_sha256="0" * 64),
        _report_finto(export, generato_at="2026-12-01T00:00:00+00:00"),
        _report_finto(export, generato_at="2027-01-01T00:00:00+00:00"),
    ]
    for report in difettosi:
        (tmp_path / gleif_merge.REPORT_PROVA_NOME).write_text(json.dumps(report))
        with pytest.raises(SystemExit):
            gleif_merge.verifica_report_prova(tmp_path, export)
    # valido
    (tmp_path / gleif_merge.REPORT_PROVA_NOME).write_text(
        json.dumps(_report_finto(export)))
    assert gleif_merge.verifica_report_prova(tmp_path, export)["disegno"] == "nuovo"
