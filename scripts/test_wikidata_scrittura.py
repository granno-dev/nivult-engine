"""Banco cablaggio scrittura Wikidata -> Golden (13/12/2026), SENZA DB e senza rete.

Copre i 5 requisiti del verbo di scrittura:
  1. aggancio per golden_id (mai join per dominio) con parita' fra i due
     motori reali (`run_shadow` outcore e `run_shadow_python` GoldenBuilder);
  2. un solo QID per Golden (LEI > dominio, poi piu' campi, poi QID numerico),
     con scelte manuali versionate che vincono sullo spareggio e validazione
     fail-closed (QID scelto fra gli accettati del Golden);
  3. lista di esclusione manuale versionata (Goldbelt e AfterShip non si
     scrivono);
  4. rollback chirurgico (`--annulla`) che ripulisce candidati, valori E
     claim pubblicati `wikidata-merge:%` in company_claims in un'unica
     transazione, e dry-run che conta tutte e tre le impronte senza scrivere;
  5. Golden fuso, spezzato o sparito al giro successivo: il claim cade, non
     migra mai su un'altra azienda;
  6. decisioni Giuseppe 13/12/2026: headcount solo con dato recente
     (dipendenti_anno > ANNO_LIMITE_WD=2023) e mai sulle filiali (indizi
     deterministici); hq_country = paese della sede P159 quando presente,
     mai contraddetto se ESEF (soppresso solo se divergente o ESEF discordi,
     emesso se concorde) ne' sulle filiali con paese gia' presente;
     industry senza token grezzi ^Q\\d+$ (scartati, non resta nulla -> niente
     claim);
  7. regola sede multipla (13/12, Fix 4 — caso Sanity Oslo NO + San
     Francisco US): piu' P159 dell'item in paesi DIVERSI = sede ambigua,
     il claim hq_country non si emette (né riempire né sovrascrivere);
     piu' P159 concordi si emettono. L'export la ricalcola su tutte le
     P159 dalla cache grezza e marca 'paese_sede_ambiguo'.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import shutil
import socket
import uuid
from pathlib import Path

import duckdb
import pytest

from nivult import migrate
from nivult.ats import company_shadow, wikidata_merge
from nivult.ats.company_claims import (
    claims_from_wikidata_merge,
    integra_wikidata_merge_nel_build,
)
from nivult.ats.company_outcore import (
    _create_golden,
    _create_priority_rules,
    _create_sources,
    _create_uuid5,
    _insert_resolution,
    _resolution,
)
from nivult.ats.company_resolution import (
    Subject,
    resolve_subjects,
    subjects_from_ats_rows,
    wikidata_merge_entity_key,
    wikidata_merge_entity_links,
)
from nivult.ats.company_shadow import DuckDBConfig, configure_duckdb


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


@pytest.fixture(autouse=True)
def no_scelte_file(monkeypatch):
    """I test sintetici non usano il file reale delle scelte manuali (i suoi
    Golden non esistono nei dati finti e la validazione e' fail-closed): le
    scelte sono coperte dal test dedicato con mappa esplicita."""
    monkeypatch.setattr(wikidata_merge, "carica_scelte", lambda *a, **k: {})


GID_ACME = str(uuid.uuid5(uuid.NAMESPACE_DNS, "acme.test"))
GID_BETA = str(uuid.uuid5(uuid.NAMESPACE_DNS, "beta.test"))
GID_GOLDBELT = "fb79a932-1ec9-5e11-b413-6180a46aee2e"
GID_AFTERSHIP = "8df2360d-5051-5ca9-9f9e-192afd2c3ffe"
GID_CECE = "5dfe1ec6-195c-5eb2-852a-b586fcd26560"
CID_ACME = "11111111-1111-4111-8111-111111111111"


def valid_lei(base: str) -> str:
    assert len(base) == 18
    expanded = "".join(
        str(ord(char) - 55) if char.isalpha() else char for char in base
    ) + "00"
    return base + f"{98 - int(expanded) % 97:02d}"


LEI_ACME = valid_lei("ABCDEFGHIJKLMNOPQR")


def _scrivi_csv(percorso: Path, colonne, righe) -> None:
    with percorso.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(colonne)
        writer.writerows(righe)


def _export_jsonl(percorso: Path, righe: list[dict]) -> Path:
    percorso.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in righe),
        encoding="utf-8",
    )
    return percorso


def _item_export(gid: str, qid: str, chiave: str, *, dominio: str,
                 lei: str | None = None, **wd) -> dict:
    base_wd = {c: None for c in wikidata_merge.CAMPI_ITEM}
    base_wd.update(wd)
    return {
        "golden_id": gid, "qid": qid, "chiave": chiave,
        "wikidata": base_wd,
        "golden": {"trade_name": base_wd.get("nome"), "legal_name": None,
                   "primary_domain": dominio, "hq_country": None,
                   "founded_date": None},
        "evidence": {"chiave": chiave, "lei_golden": lei},
        "provenienza": {"fonte": wikidata_merge.FONTE},
    }


def _snapshot_paths(root: Path, *, dominio: str = "acme.com",
                    country: str = "IT", lei: str | None = None,
                    valori: list[dict] | None = None) -> dict[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    _scrivi_csv(root / "ats_companies.csv", (
        "company_id", "platform_id", "slug", "company_name", "site_domain",
        "logo_domain", "country", "industry", "employees_wd", "pdl_founded",
        "linkedin_url", "logo_url", "lei", "employees_site", "industry_site",
        "site_description", "source_type", "observed_at",
    ), [(CID_ACME, "greenhouse", "acme", "Acme ATS", dominio, None, country,
         None, None, None, None, None, lei, None, None, None, "direct",
         "2026-12-01T00:00:00Z")])
    _scrivi_csv(root / "company_domains.csv", (
        "domain_id", "domain", "company_name", "country", "lei",
        "source", "checked_at", "created_at"), [])
    _scrivi_csv(root / "aziende_pdl.csv", (
        "id", "dominio", "nome", "fondata", "fascia", "localita", "regione",
        "paese", "paese_nome", "settore", "linkedin_url", "observed_at"), [])
    _scrivi_csv(root / "aziende_registro.csv", (
        "company_id", "source", "country", "registro_id", "website",
        "legal_name", "region", "city", "founded", "observed_at", "evidence"), [])
    _scrivi_csv(root / "aziende_dettagli.csv", (
        "company_id", "legal_name", "hq_country", "hq_city", "founded",
        "description"), [])
    _scrivi_csv(root / "organizations.csv", (
        "name", "wikidata_qid", "website", "industry", "employees",
        "country", "logo_url", "observed_at"), [])
    _scrivi_csv(root / "bilanci.csv", (
        "lei", "periodo_fine", "fonte", "nome", "paese", "dipendenti",
        "dominio", "fxo_id", "observed_at"), [])
    _scrivi_csv(root / "aziende_vendibili.csv", (
        "company_id", "nome", "dominio", "paese", "settore", "dipendenti",
        "lei"), [])
    paths = {nome: str(root / f"{nome}.csv") for nome in (
        "ats_companies", "company_domains", "aziende_pdl", "aziende_registro",
        "aziende_dettagli", "organizations", "bilanci", "aziende_vendibili")}
    if valori is not None:
        _scrivi_csv(root / "wikidata_merge_values.csv",
                    wikidata_merge.VALORI_COLONNE, [
                        tuple(
                            json.dumps(v[c], ensure_ascii=False)
                            if c == "evidence" else v[c]
                            for c in wikidata_merge.VALORI_COLONNE
                        )
                        for v in valori
                    ])
        paths["wikidata_merge_values"] = str(root / "wikidata_merge_values.csv")
    return paths


def _golden_reale(paths: dict[str, str], tmp_path: Path) -> dict:
    """Esegue la pipeline outcore reale (senza sync Postgres) e restituisce
    l'unica riga companies_golden prodotta."""
    con = duckdb.connect(":memory:")
    try:
        configure_duckdb(con, DuckDBConfig(
            memory_limit="512MB", threads=1, temp_dir=str(tmp_path / "duck")))
        _create_uuid5(con)
        _create_priority_rules(con)
        con.execute("""CREATE TABLE company_claims (
          claim_id UUID,entity_key VARCHAR,attribute VARCHAR,value_type VARCHAR,
          value_json JSON,value_text VARCHAR,value_num DOUBLE,value_date DATE,
          value_bool BOOLEAN,source VARCHAR,source_record_id VARCHAR,source_snapshot VARCHAR,
          status VARCHAR,verification VARCHAR,priority SMALLINT,confidence REAL,
          completeness SMALLINT,observed_at TIMESTAMP,ingested_at TIMESTAMP,
          normalization_version VARCHAR,value_hash VARCHAR,evidence JSON)""")
        _create_sources(con, paths, "ats-linked")
        resolution = _resolution(con, "ats-linked")
        extra = None
        if "wikidata_merge_values" in paths:
            extra, _ = integra_wikidata_merge_nel_build(
                con, paths["wikidata_merge_values"], resolution.entities)
        _insert_resolution(con, resolution, extra)
        _create_golden(con, golden_batch_size=10)
        cur = con.execute("SELECT * FROM companies_golden")
        colonne = [d[0] for d in cur.description]
        righe = [dict(zip(colonne, r, strict=True)) for r in cur.fetchall()]
        assert len(righe) == 1
        return righe[0]
    finally:
        con.close()


# ── 1. aggancio per golden_id su entrambi i motori reali ──────────────


def test_aggancio_per_golden_id_parita_motori_e_nessun_join_dominio(tmp_path, monkeypatch):
    res = resolve_subjects(subjects_from_ats_rows([{
        "company_id": CID_ACME, "platform_id": "greenhouse", "slug": "acme",
        "company_name": "Acme ATS", "site_domain": "acme.com", "country": "IT",
        "source_type": "direct",
    }]))
    gid = res.entities[0].golden_id
    valori, selezione = wikidata_merge.prepara_valori_scelta([_item_export(
        gid, "Q42", "dominio", dominio="acme.com",
        nome="Acme Wikidata", paese="DE", fondata="1998", dipendenti=1250,
        dipendenti_anno=2025, settore="software", descrizione="German software company",
        linkedin="acme-wd", sito="https://sito-diverso-gruppo.example/",
    )], aggiornato="2026-12-13T10:00:00+00:00")
    assert selezione["abbinamenti"] == 1
    paths = _snapshot_paths(tmp_path / "snap", valori=valori)
    monkeypatch.setattr(
        company_shadow, "extract_postgres_to_disk",
        lambda dsn, directory, limit_tenants=None: paths,
    )
    dsn_finto = "postgresql://127.0.0.1:1/mai_usato"
    rep_out = company_shadow.run_shadow(
        dsn_finto, dry_run=True, scope="ats-linked", golden_batch_size=10,
        duckdb_memory_limit="512MB", duckdb_threads=1,
        duckdb_temp_dir=str(tmp_path / "tmp-out"),
    )
    (tmp_path / "tmp-py").mkdir()
    rep_py = company_shadow.run_shadow_python(
        dsn_finto, dry_run=True, scope="ats-linked",
        duckdb_memory_limit="512MB", duckdb_threads=1,
        duckdb_temp_dir=str(tmp_path / "tmp-py"),
    )
    for rep in (rep_out, rep_py):
        assert rep["input"]["wikidata_merge"]["agganciati"] == 1
        assert rep["input"]["wikidata_merge"]["scartati"] == 0
        assert rep["writes"]["golden"]["written"] == 0
    assert rep_out["input"]["claims"] == rep_py["input"]["claims"]
    assert rep_out["coverage"] == rep_py["coverage"]

    g = _golden_reale(paths, tmp_path)
    assert g["golden_id"] == uuid.UUID(gid)
    assert g["primary_domain"] == "acme.com"  # mai sito-diverso-gruppo.example
    # hq_country su Golden: wikidata (980) batte ats (950), come da SURVIVORSHIP
    assert g["hq_country"] == "DE"
    assert g["industry"] == "software"
    assert g["headcount"] == 1250
    assert g["headcount_scope"] == "group"
    assert g["founded_date"] == dt.date(1998, 1, 1)
    assert g["founded_precision"] == "year"
    assert g["description"] == "German software company"
    assert g["linkedin_url"] == "https://www.linkedin.com/company/acme-wd"
    assert g["wikidata_qid"] == "Q42"
    lineage = json.loads(g["lineage"])
    assert lineage["industry"]["source"] == "wikidata"
    assert lineage["industry"]["evidence"]["merge"] == "wikidata:merge"


def test_senza_tabella_merge_il_build_resta_identico(tmp_path):
    paths = _snapshot_paths(tmp_path / "snap")
    g = _golden_reale(paths, tmp_path)
    assert g["hq_country"] == "IT"
    assert g["industry"] is None
    assert g["wikidata_qid"] is None


def test_claim_non_emette_primary_domain_e_filtra_paese_non_iso():
    righe = [
        {"golden_id": GID_ACME, "qid": "Q5412861", "chiave": "lei",
         "ancora": f"lei:{LEI_ACME}", "nome": "Applus+",
         "paese": "ES;DK", "fondata": "1996", "dipendenti": "100",
         "dipendenti_anno": "2024", "settore": "inspection",
         "linkedin": "applus", "sito": "https://applus.com/", "merge": "wikidata:merge"},
        {"golden_id": GID_BETA, "qid": "Q1", "chiave": "dominio",
         "ancora": "domain:beta.example", "nome": "Beta", "paese": "Q52062",
         "merge": "wikidata:merge"},
    ]
    claims = claims_from_wikidata_merge(righe)
    per_g = {}
    for c in claims:
        per_g.setdefault(c.entity_key, {})[c.attribute] = c
    acme = per_g[wikidata_merge_entity_key(GID_ACME)]
    assert "primary_domain" not in acme
    assert "hq_country" not in acme
    assert "size_range" not in acme
    assert json.loads(acme["headcount"].evidence)["scope"] == "group"
    assert json.loads(acme["headcount"].evidence)["dipendenti_anno"] == 2024
    assert acme["founded_date"].value_date == dt.date(1996, 1, 1)
    assert json.loads(acme["founded_date"].evidence)["precision"] == "year"
    assert acme["linkedin_url"].value_text == "https://www.linkedin.com/company/applus"
    assert json.loads(acme["trade_name"].evidence)["paese_non_iso"] == "ES;DK"
    beta = per_g[wikidata_merge_entity_key(GID_BETA)]
    assert "hq_country" not in beta


# ── 2. un solo QID per Golden ──────────────────────────────────────────


def test_un_qid_per_golden_precedenza_lei_poi_campi_poi_qid_numerico():
    scelti, _ = wikidata_merge.seleziona_un_qid_per_golden([
        _item_export(GID_ACME, "Q99999999", "dominio", dominio="acme.com",
                     nome="Acme", paese="IT", fondata="2000", settore="tech",
                     descrizione="desc", sito="https://acme.com"),
        _item_export(GID_ACME, "Q500", "lei", dominio="acme.com",
                     lei=LEI_ACME, nome="Acme Holding", paese="IT"),
    ], esclusioni={})
    assert [r["qid"] for r in scelti] == ["Q500"]

    scelti, _ = wikidata_merge.seleziona_un_qid_per_golden([
        _item_export(GID_ACME, "Q10", "dominio", dominio="acme.com", nome="A", paese="IT"),
        _item_export(GID_ACME, "Q20", "dominio", dominio="acme.com", nome="B",
                     paese="IT", fondata="2010"),
    ], esclusioni={})
    assert [r["qid"] for r in scelti] == ["Q20"]

    scelti, stats = wikidata_merge.seleziona_un_qid_per_golden([
        _item_export(GID_CECE, "Q142285894", "dominio", dominio="ceceyara.org",
                     nome="CeCe Yara Child Advocacy Centre", paese="NG", fondata="2016"),
        _item_export(GID_CECE, "Q142075040", "dominio", dominio="ceceyara.org",
                     nome="Cece Yara Foundation", paese="NG", fondata="2016"),
    ], esclusioni={})
    assert [r["qid"] for r in scelti] == ["Q142075040"]
    assert len(stats["multi_qid"]) == 1
    assert stats["multi_qid"][0]["scartati"] == ["Q142285894"]


# ── 3. lista di esclusione versionata (Goldbelt) ───────────────────────


def test_lista_esclusione_versionata_goldbelt_non_si_scrive(tmp_path, monkeypatch):
    esclusioni = wikidata_merge.carica_esclusioni()
    assert (GID_GOLDBELT, "Q142215912") in esclusioni
    export = _export_jsonl(tmp_path / wikidata_merge.EXPORT_NOME, [
        _item_export(GID_GOLDBELT, "Q142215912", "dominio",
                     dominio="goldbeltheritage.org", nome="Goldbelt Heritage Foundation",
                     paese="US", fondata="2001"),
        _item_export(GID_ACME, "Q42", "dominio", dominio="acme.com",
                     nome="Acme", paese="IT"),
    ])
    valori, selezione = wikidata_merge.prepara_valori_scelta(
        wikidata_merge._itera_export(export))
    assert [v["golden_id"] for v in valori] == [GID_ACME]
    assert len(selezione["esclusi"]) == 1
    assert selezione["esclusi"][0]["qid"] == "Q142215912"

    def connessione_vietata(*args, **kwargs):
        raise AssertionError("il dry-run di --applica non deve aprire connessioni DB")

    monkeypatch.setattr(wikidata_merge.psycopg, "connect", connessione_vietata)
    rep = wikidata_merge.applica(
        tmp_path, "postgresql://127.0.0.1:1/mai_usato", conferma=False)
    assert rep["da_scrivere"] == {"candidati": 1}
    assert rep["valori"] == 1
    assert len(rep["selezione"]["esclusi"]) == 1


def test_lista_esclusione_versionata_aftership_non_si_scrive(tmp_path, monkeypatch):
    esclusioni = wikidata_merge.carica_esclusioni()
    assert (GID_AFTERSHIP, "Q18712095") in esclusioni
    assert esclusioni[(GID_AFTERSHIP, "Q18712095")]["motivo"] == (
        "P159 Shenzhen ≠ HQ ufficiale Singapore — decisione Giuseppe 13/12")
    export = _export_jsonl(tmp_path / wikidata_merge.EXPORT_NOME, [
        _item_export(GID_AFTERSHIP, "Q18712095", "dominio",
                     dominio="aftership.com", nome="AfterShip",
                     paese="SG", sede="Hong Kong", paese_sede="CN", fondata="2012"),
        _item_export(GID_ACME, "Q42", "dominio", dominio="acme.com",
                     nome="Acme", paese="IT"),
    ])
    valori, selezione = wikidata_merge.prepara_valori_scelta(
        wikidata_merge._itera_export(export))
    assert [v["golden_id"] for v in valori] == [GID_ACME]
    assert [e["golden_id"] for e in selezione["esclusi"]] == [GID_AFTERSHIP]
    assert selezione["abbinamenti"] == 1
    assert selezione["golden"] == 1

    def connessione_vietata(*args, **kwargs):
        raise AssertionError("il dry-run di --applica non deve aprire connessioni DB")

    monkeypatch.setattr(wikidata_merge.psycopg, "connect", connessione_vietata)
    rep = wikidata_merge.applica(
        tmp_path, "postgresql://127.0.0.1:1/mai_usato", conferma=False)
    assert rep["da_scrivere"] == {"candidati": 1}
    assert rep["valori"] == 1
    assert [e["qid"] for e in rep["selezione"]["esclusi"]] == ["Q18712095"]


# ── 4. rollback chirurgico su candidati E valori ──────────────────────


class _CursoreFinto:
    def __init__(self, fetchone_results):
        self._results = list(fetchone_results)
        self.sql: list[tuple[str, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        return self

    def fetchone(self):
        return self._results.pop(0)


class _TransazioneFinta:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.transazioni += 1
        return self

    def __exit__(self, *exc):
        return False


class _ConnFinta:
    def __init__(self, cur):
        self._cur = cur
        self.transazioni = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self._cur

    def transaction(self):
        return _TransazioneFinta(self)


def test_annulla_dry_run_non_scrive_e_conferma_pulisce_tabelle_e_claim(tmp_path, monkeypatch):
    cur = _CursoreFinto([(3,), (True,), (2,), (4866,)])
    conn = _ConnFinta(cur)
    monkeypatch.setattr(wikidata_merge.psycopg, "connect", lambda *a, **k: conn)
    rep = wikidata_merge.annulla(
        tmp_path, "postgresql://127.0.0.1:1/mai_usato", conferma=False)
    assert rep["impronte_prima"] == {
        "candidati": 3, "valori": 2, "claim_pubblicati": 4866}
    assert rep["eseguito"] is None
    assert not any(sql.lstrip().upper().startswith("DELETE") for sql, _ in cur.sql)
    assert conn.transazioni == 0
    count_claims = [p for s, p in cur.sql if "FROM company_claims" in s]
    assert count_claims == [("wikidata", "wikidata-merge:%")]

    cur2 = _CursoreFinto([
        (3,), (True,), (2,), (4866,),  # impronte_prima
        (True, True),  # _verifica_schema_merge
        (0,), (False,), (0,), (0,),  # impronte_dopo
    ])
    cur2.execute = _wrap_rowcount(cur2.execute, [3, 2, 4866])
    conn2 = _ConnFinta(cur2)
    monkeypatch.setattr(wikidata_merge.psycopg, "connect", lambda *a, **k: conn2)
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"pg_dump finto non vuoto")
    rep2 = wikidata_merge.annulla(
        tmp_path, "postgresql://127.0.0.1:1/mai_usato",
        conferma=True, backup_file=str(backup))
    deletes = [(sql, p) for sql, p in cur2.sql if sql.lstrip().upper().startswith("DELETE")]
    assert len(deletes) == 3
    assert any("wikidata_match_candidates" in s and "merge = %s" in s for s, _ in deletes)
    assert any("wikidata_merge_values" in s and "merge = %s" in s for s, _ in deletes)
    del_claims = [(s, p) for s, p in deletes if "company_claims" in s]
    assert del_claims == [(
        "DELETE FROM company_claims WHERE source = %s AND entity_key LIKE %s",
        ("wikidata", "wikidata-merge:%"),
    )]
    # i 13 claim del vecchio canale organizations hanno entity_key domain:...
    # e non corrispondono mai al predicato wikidata-merge:% del merge
    assert all("domain:" not in s and not (p and "domain:" in str(p)) for s, p in deletes)
    assert conn2.transazioni == 1
    assert rep2["eseguito"] == {
        "candidati": 3, "valori": 2, "claim_pubblicati": 4866}
    assert rep2["impronte_dopo"] == {
        "candidati": 0, "valori": 0, "claim_pubblicati": 0}


def test_annulla_se_delete_claim_fallisce_non_ignora_errore(tmp_path, monkeypatch):
    class _CursoreSenzaDeleteClaim(_CursoreFinto):
        def execute(self, sql, params=None):
            if sql.lstrip().upper().startswith("DELETE FROM COMPANY_CLAIMS"):
                raise RuntimeError("permission denied for table company_claims")
            return super().execute(sql, params)

    cur = _CursoreSenzaDeleteClaim([
        (1,), (True,), (1,), (4,),  # impronte_prima
        (True, True),  # _verifica_schema_merge
    ])
    cur.execute = _wrap_rowcount(cur.execute, [1, 1, 1, 1])
    conn = _ConnFinta(cur)
    monkeypatch.setattr(wikidata_merge.psycopg, "connect", lambda *a, **k: conn)
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"pg_dump finto non vuoto")
    with pytest.raises(RuntimeError, match="permission denied"):
        wikidata_merge.annulla(
            tmp_path, "postgresql://127.0.0.1:1/mai_usato",
            conferma=True, backup_file=str(backup))
    assert not (tmp_path / "annulla-wikidata-report.json").exists()


def _wrap_rowcount(execute, rowcounts):
    def inner(sql, params=None):
        res = execute(sql, params)
        if sql.lstrip().upper().startswith("DELETE"):
            res.rowcount = rowcounts.pop(0) if rowcounts else 0
        return res
    return inner


def test_applica_conferma_richiede_backup_prima_di_connettersi(tmp_path, monkeypatch):
    _export_jsonl(tmp_path / wikidata_merge.EXPORT_NOME, [
        _item_export(GID_ACME, "Q42", "dominio", dominio="acme.com", nome="Acme"),
    ])
    monkeypatch.setattr(
        wikidata_merge.psycopg, "connect",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("connessione senza backup")),
    )
    with pytest.raises(SystemExit, match="backup"):
        wikidata_merge.applica(
            tmp_path, "postgresql://127.0.0.1:1/mai_usato", conferma=True)


# ── 5. Golden fuso / spezzato / sparito al giro successivo ─────────────


def test_golden_sparito_al_giro_dopo_il_claim_cade():
    r1 = resolve_subjects([
        Subject(subject_key="tenant:gh:z", domain="zebra-test.com", member_key="ats:z",
                domain_policy="normal", merge_allowed=True),
    ])
    gid = r1.entities[0].golden_id
    valori, _ = wikidata_merge.prepara_valori_scelta([_item_export(
        gid, "Q10", "dominio", dominio="zebra-test.com", nome="Zebra", paese="US",
    )], aggiornato="2026-12-13T10:00:00+00:00")
    links, scarti = wikidata_merge_entity_links(r1.entities, valori)
    assert len(links) == 1 and scarti == []

    r2 = resolve_subjects([
        Subject(subject_key="tenant:gh:a", domain="alfa-test.com", member_key="ats:a",
                domain_policy="normal", merge_allowed=True),
    ])
    links, scarti = wikidata_merge_entity_links(r2.entities, valori)
    assert links == []
    assert scarti == [{"golden_id": gid, "qid": "Q10", "motivo": "golden_non_attivo"}]


def test_golden_fuso_canonical_cambia_il_claim_non_migra_sul_fuso():
    # T1: zebra-test.com e' da solo -> golden_id = uuid5('golden', 'domain:zebra-test.com')
    r1 = resolve_subjects([
        Subject(subject_key="tenant:gh:z", domain="zebra-test.com", member_key="ats:z",
                domain_policy="normal", merge_allowed=True),
    ])
    gid_vecchio = r1.entities[0].golden_id
    valori, _ = wikidata_merge.prepara_valori_scelta([_item_export(
        gid_vecchio, "Q10", "dominio", dominio="zebra-test.com", nome="Zebra", paese="US",
    )], aggiornato="2026-12-13T10:00:00+00:00")

    # T2: un secondo dominio alfa-test.com entra nello STESSO componente (stesso
    # LEI su un altro tenant). canonical_key diventa domain:alfa-test.com e il
    # golden_id cambia, pur essendo zebra-test.com ancora fra le entity_keys!
    r2 = resolve_subjects([
        Subject(subject_key="tenant:gh:z", domain="zebra-test.com", member_key="ats:z",
                lei=LEI_ACME, domain_policy="normal", merge_allowed=True),
        Subject(subject_key="tenant:gh:a", domain="alfa-test.com", member_key="ats:a",
                lei=LEI_ACME, domain_policy="normal", merge_allowed=True),
    ])
    assert len(r2.entities) == 1
    fuso = r2.entities[0]
    assert fuso.canonical_key == "domain:alfa-test.com"
    assert fuso.golden_id != gid_vecchio
    assert "domain:zebra-test.com" in fuso.entity_keys
    links, scarti = wikidata_merge_entity_links(r2.entities, valori)
    assert links == []
    assert scarti[0]["motivo"] == "golden_non_attivo"


def test_golden_spezzato_ancora_migra_su_altro_golden_il_claim_cade():
    # T1: alfa-test.com (canonical) + zebra-test.com (ancora del match) fusi via LEI
    r1 = resolve_subjects([
        Subject(subject_key="tenant:gh:a", domain="alfa-test.com", member_key="ats:a",
                lei=LEI_ACME, domain_policy="normal", merge_allowed=True),
        Subject(subject_key="tenant:gh:z", domain="zebra-test.com", member_key="ats:z",
                lei=LEI_ACME, domain_policy="normal", merge_allowed=True),
    ])
    gid_alfa = r1.entities[0].golden_id
    assert r1.entities[0].canonical_key == "domain:alfa-test.com"
    valori, _ = wikidata_merge.prepara_valori_scelta([_item_export(
        gid_alfa, "Q10", "dominio", dominio="zebra-test.com", nome="Zebra", paese="US",
    )], aggiornato="2026-12-13T10:00:00+00:00")
    links, scarti = wikidata_merge_entity_links(r1.entities, valori)
    assert len(links) == 1 and scarti == []

    # T2: il tenant che legava zebra-test.com sparisce; alfa-test.com resta con
    # lo STESSO golden_id, mentre zebra-test.com diventa un Golden nuovo.
    # Il claim non deve restare su alfa ne' finire su zebra: deve cadere.
    r2 = resolve_subjects([
        Subject(subject_key="tenant:gh:a", domain="alfa-test.com", member_key="ats:a",
                domain_policy="normal", merge_allowed=True),
        Subject(subject_key="tenant:gh:z2", domain="zebra-test.com", member_key="ats:z2",
                domain_policy="normal", merge_allowed=True),
    ])
    alfa = next(e for e in r2.entities if e.canonical_key == "domain:alfa-test.com")
    zebra = next(e for e in r2.entities if e.canonical_key == "domain:zebra-test.com")
    assert alfa.golden_id == gid_alfa
    assert "domain:zebra-test.com" not in alfa.entity_keys
    assert "domain:zebra-test.com" in zebra.entity_keys
    links, scarti = wikidata_merge_entity_links(r2.entities, valori)
    assert links == []
    assert scarti[0]["motivo"] == "ancora_non_piu_sul_golden"


def test_migrazioni_wikidata_0134_0135_scope_ats_lock_e_nessuna_fk():
    """Le due migrazioni Wikidata (audit candidati + valori letti dal build):
    scope ats, lock_timeout 5s, nessun vincolo FOREIGN KEY/REFERENCES verso
    tabelle esistenti, numerazione contigua 0133->0134->0135."""
    import re

    percorso = Path(migrate.MIGRATIONS_DIR)
    m134 = (percorso / "0134_wikidata_match_candidates.sql").read_text(encoding="utf-8")
    m135 = (percorso / "0135_wikidata_merge_values.sql").read_text(encoding="utf-8")
    for testo, tabella in ((m134, "wikidata_match_candidates"),
                           (m135, "wikidata_merge_values")):
        assert testo.startswith("-- nivult:scope ats")
        assert f"CREATE TABLE IF NOT EXISTS {tabella}" in testo
        assert "SET LOCAL lock_timeout = '5s'" in testo
        assert not re.search(r"\bFOREIGN\s+KEY\b|\bREFERENCES\b", testo,
                             re.IGNORECASE)
    assert "PRIMARY KEY (golden_id, qid)" in m134
    assert "golden_id UUID PRIMARY KEY" in m135


# ── 6. decisioni Giuseppe 13/12/2026 ────────────────────────────────────


def _riga_valore_minima(golden=None, **wd):
    m = _item_export(GID_ACME, "Q42", "dominio", dominio="acme.com", **wd)
    if golden:
        m["golden"].update(golden)
    return wikidata_merge.riga_valore_da_export(m, aggiornato="2026-12-13T10:00:00+00:00")


def test_headcount_solo_con_dato_recente():
    """Claim headcount solo se dipendenti_anno > ANNO_LIMITE_WD (2023):
    2024+ si scrive; 2023, anni vecchi e anno assente non emettono claim
    (l'evidence spiega il motivo)."""
    recente = claims_from_wikidata_merge([{
        "golden_id": GID_ACME, "qid": "Q1", "chiave": "dominio",
        "ancora": "domain:acme.example", "dipendenti": "100",
        "dipendenti_anno": "2024", "merge": "wikidata:merge"}])
    head = [c for c in recente if c.attribute == "headcount"]
    assert len(head) == 1 and head[0].value_num == 100

    for anno in ("2023", "2019", None, ""):
        riga = {"golden_id": GID_ACME, "qid": "Q1", "chiave": "dominio",
                "ancora": "domain:acme.example", "dipendenti": "100",
                "merge": "wikidata:merge"}
        if anno is not None:
            riga["dipendenti_anno"] = anno
        claims = claims_from_wikidata_merge([riga])
        assert not [c for c in claims if c.attribute == "headcount"], anno
        traccia = [json.loads(c.evidence).get("headcount_omesso")
                   for c in claims]
        assert "dato_non_recente" in traccia


def test_headcount_mai_sulle_filiale_e_indizi_deterministici():
    """Nessun headcount quando la riga valore porta evidence `filiale`
    (indizi: nome con unita' nazionale, paese item diverso dall'hq, item con
    capogruppo diverso da se' stesso)."""
    riga = {"golden_id": GID_ACME, "qid": "Q1", "chiave": "dominio",
            "ancora": "domain:acme.example", "dipendenti": "500",
            "dipendenti_anno": "2025", "merge": "wikidata:merge",
            "evidence": {"filiale": ["nome_unita_nazionale"]}}
    claims = claims_from_wikidata_merge([riga])
    assert not [c for c in claims if c.attribute == "headcount"]
    assert "filiale" in [json.loads(c.evidence).get("headcount_omesso")
                         for c in claims]

    # il criterio: marcatori geografici nel nome, mismatch di paese, P749
    motivi = wikidata_merge.indizi_filiale(
        {"trade_name": "Tenneco (Belgium)", "hq_country": "US"},
        {"nome": "Tenneco", "paese": "US", "capogruppo": None})
    assert motivi == ["nome_unita_nazionale"]
    motivi = wikidata_merge.indizi_filiale(
        {"trade_name": "Zumtobel Group", "hq_country": "BE"},
        {"nome": "Zumtobel", "paese": "AT", "capogruppo": None})
    assert motivi == ["paese_item_diverso"]
    motivi = wikidata_merge.indizi_filiale(
        {"trade_name": "Carlsberg", "hq_country": "DK"},
        {"nome": "Carlsberg", "paese": "DK", "capogruppo": "Carlsberg Foundation"})
    assert motivi == ["item_con_capogruppo"]
    # P749 che punta all'item stesso NON e' indizio di filiale
    assert wikidata_merge.indizi_filiale(
        {"trade_name": "WS Audiology", "hq_country": "DK"},
        {"nome": "WS Audiology", "paese": "DK", "capogruppo": "WS Audiology"}) == []
    # regola stretta per hq_country: solo nome marcato oppure
    # capogruppo+diverso insieme; il solo mismatch NON blocca (fix voluto)
    assert wikidata_merge.filiale_blocca_hq_country(["paese_item_diverso"]) is False
    assert wikidata_merge.filiale_blocca_hq_country(
        ["nome_unita_nazionale"]) is True
    assert wikidata_merge.filiale_blocca_hq_country(
        ["item_con_capogruppo", "paese_item_diverso"]) is True


def test_riga_valore_filiale_evidence_e_paese_p159():
    """Riga valore: evidence filiale con la regola hq; paese = ISO della
    sede P159 quando dichiarata (P17 resta in evidence), P17 quando la
    sede manca; settore pulito dai token ^Q\\d+$ con il grezzo in evidence."""
    riga = _riga_valore_minima(
        nome="Zebra", paese="SE", sede="Stockholm", paese_sede="SE",
        settore="software;Q112165238", capogruppo="Zebra Holding",
        golden={"trade_name": "Zebra (Sweden)", "hq_country": "US",
                "legal_name": None, "primary_domain": "acme.com"})
    assert riga["evidence"]["filiale"] == [
        "nome_unita_nazionale", "paese_item_diverso", "item_con_capogruppo"]
    assert riga["evidence"]["filiale_blocca_hq_country"] is True
    assert riga["evidence"]["paese_regola"] == "p159"
    assert riga["paese"] == "SE"
    assert riga["evidence"]["paese_item_p17"] == "SE"
    assert riga["settore"] == "software"
    assert riga["evidence"]["settore_raw"] == "software;Q112165238"

    senza_sede = _riga_valore_minima(nome="Zebra", paese="FI",
                                     sede=None, paese_sede=None)
    assert senza_sede["evidence"]["paese_regola"] == "p17"
    assert senza_sede["paese"] == "FI"

    sede_non_risolta = _riga_valore_minima(nome="Zebra", paese="SE",
                                           sede="Q25797", paese_sede=None)
    assert sede_non_risolta["evidence"]["paese_regola"] == "p159"
    assert sede_non_risolta["paese"] is None
    assert sede_non_risolta["evidence"]["paese_p159_non_risolto"] is True

    solo_qid = _riga_valore_minima(nome="Zebra", paese="SE",
                                   settore="Q112165913")
    assert solo_qid["settore"] is None
    assert solo_qid["evidence"]["settore_raw"] == "Q112165913"


def test_paese_da_sede_catena_p159_p17_p297():
    catalogo = {
        "Q1000": {"claims": {"P17": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q1001"}}}}]}},
        "Q1001": {"claims": {"P297": [
            {"mainsnak": {"datavalue": {"value": "fi"}}}]}},
    }
    assert wikidata_merge.paese_da_sede("Q1000", catalogo) == "FI"
    assert wikidata_merge.paese_da_sede("Q1000;Q9999", catalogo) == "FI"
    assert wikidata_merge.paese_da_sede("Q9999", catalogo) is None
    assert wikidata_merge.paese_da_sede(None, catalogo) is None
    # sede presente ma senza P17/paese senza P297: non risolve
    assert wikidata_merge.paese_da_sede("Q1002", {"Q1002": {"claims": {}}}) is None


def test_industry_token_qid_grezzi_scartati_a_livello_claim():
    claims = claims_from_wikidata_merge([
        {"golden_id": GID_ACME, "qid": "Q1", "chiave": "dominio",
         "ancora": "domain:acme.example", "settore": "paper;Q112165238",
         "merge": "wikidata:merge"},
        {"golden_id": GID_BETA, "qid": "Q2", "chiave": "dominio",
         "ancora": "domain:beta.example", "settore": "Q112165913",
         "merge": "wikidata:merge"},
    ])
    per_g = {}
    for c in claims:
        per_g.setdefault(c.entity_key, {})[c.attribute] = c
    acme = per_g[wikidata_merge_entity_key(GID_ACME)]
    assert acme["industry"].value_text == "paper"
    assert json.loads(acme["industry"].evidence)["industry_qid_scartati"] == "paper;Q112165238"
    beta = per_g[wikidata_merge_entity_key(GID_BETA)]
    assert "industry" not in beta


def test_hq_country_esef_non_sovrascritto_e_filiale_con_paese_resta(tmp_path):
    """Build reale outcore: un bilancio (fonte family esef) che scrive
    hq_country non viene sovrascritto dal merge Wikidata; una filiale con
    paese ATS dichiarato non viene sovrascritta; un Golden non filiale con
    paese ATS viene invece corretto (regola generale invariata)."""
    (tmp_path / "run2").mkdir()
    (tmp_path / "run3").mkdir()
    # ── caso ESEF: ATS senza paese, bilancio con paese FR, wikidata DE.
    # Il LEI e' condiviso cosi' il claim del bilancio aggancia lo stesso
    # Golden; senza la soppressione wikidata (980) batterebbe esef (0).
    res = resolve_subjects(subjects_from_ats_rows([{
        "company_id": CID_ACME, "platform_id": "greenhouse", "slug": "acme",
        "company_name": "Acme ATS", "site_domain": "acme.com", "country": "",
        "lei": LEI_ACME, "source_type": "direct",
    }]))
    gid = res.entities[0].golden_id
    valori, _ = wikidata_merge.prepara_valori_scelta([_item_export(
        gid, "Q42", "dominio", dominio="acme.com",
        nome="Acme Wikidata", paese="DE", dipendenti=1250, dipendenti_anno=2025,
    )], aggiornato="2026-12-13T10:00:00+00:00")
    paths = _snapshot_paths(tmp_path / "snap", valori=valori, lei=LEI_ACME,
                            country="")
    _scrivi_csv(Path(paths["bilanci"]), (
        "lei", "periodo_fine", "fonte", "nome", "paese", "dipendenti",
        "dominio", "fxo_id", "observed_at"),
        [(LEI_ACME, "2025-12-31", "bilanci", "Acme SE", "FR", None,
          None, None, "2026-06-01T00:00:00Z")])
    g = _golden_reale(paths, tmp_path)
    # DE (wikidata, 980) vs FR (esef): il claim esef resta — mai sovrascritto
    assert g["hq_country"] == "FR"
    lineage = json.loads(g["lineage"])
    assert lineage["hq_country"]["source"] == "esef"

    # ── filiale (evidence filiale_blocca_hq_country) con paese ATS
    # presente: il claim wikidata NON si emette e il paese ATS resta
    res2 = resolve_subjects(subjects_from_ats_rows([{
        "company_id": CID_ACME, "platform_id": "greenhouse", "slug": "acme",
        "company_name": "Acme ATS", "site_domain": "acme.com", "country": "IT",
        "source_type": "direct",
    }]))
    gid2 = res2.entities[0].golden_id
    valori2, _ = wikidata_merge.prepara_valori_scelta([_item_export(
        gid2, "Q42", "dominio", dominio="acme.com",
        nome="Acme Wikidata", paese="DE",
    )], aggiornato="2026-12-13T10:00:00+00:00")
    for v in valori2:
        v["evidence"]["filiale"] = ["nome_unita_nazionale"]
        v["evidence"]["filiale_blocca_hq_country"] = True
    paths2 = _snapshot_paths(tmp_path / "snap2", valori=valori2)
    g2 = _golden_reale(paths2, tmp_path / "run2")
    assert g2["hq_country"] == "IT"
    assert json.loads(g2["lineage"])["hq_country"]["source"] == "ats"

    # ── controllo positivo: senza filiale e senza esef, wikidata corregge
    paths3 = _snapshot_paths(tmp_path / "snap3", valori=valori)
    g3 = _golden_reale(paths3, tmp_path / "run3")
    assert g3["hq_country"] == "DE"
    assert json.loads(g3["lineage"])["hq_country"]["source"] == "wikidata"


def test_hq_country_esef_divergente_soppresso_concorde_emesso_discorde_soppresso(tmp_path):
    """Regola ESEF raffinata (13/12 secco 2c): il claim Wikidata hq_country
    si sopprime SOLO se diverge dall'unico valore ESEF o se gli ESEF
    discordano fra loro; se concorda si emette (e corregge un eventuale
    paese ATS/PDL errato)."""
    res = resolve_subjects(subjects_from_ats_rows([{
        "company_id": CID_ACME, "platform_id": "greenhouse", "slug": "acme",
        "company_name": "Acme ATS", "site_domain": "acme.com", "country": "BE",
        "lei": LEI_ACME, "source_type": "direct",
    }]))
    gid = res.entities[0].golden_id

    def _build_con_bilanci(nome_dir: str, paesi_esef: list[str], paese_wd: str):
        valori, _ = wikidata_merge.prepara_valori_scelta([_item_export(
            gid, "Q42", "dominio", dominio="acme.com",
            nome="Acme Wikidata", paese=paese_wd,
        )], aggiornato="2026-12-13T10:00:00+00:00")
        paths = _snapshot_paths(tmp_path / nome_dir, valori=valori, lei=LEI_ACME,
                                country="BE")
        _scrivi_csv(Path(paths["bilanci"]), (
            "lei", "periodo_fine", "fonte", "nome", "paese", "dipendenti",
            "dominio", "fxo_id", "observed_at"),
            [(LEI_ACME, f"202{4 + i}-12-31", "bilanci", "Acme SE", p, None,
              None, None, "2026-06-01T00:00:00Z")
             for i, p in enumerate(paesi_esef)])
        con = duckdb.connect(":memory:")
        try:
            configure_duckdb(con, DuckDBConfig(
                memory_limit="512MB", threads=1,
                temp_dir=str(tmp_path / nome_dir / "duck")))
            _create_uuid5(con)
            _create_priority_rules(con)
            con.execute("""CREATE TABLE company_claims (
              claim_id UUID,entity_key VARCHAR,attribute VARCHAR,value_type VARCHAR,
              value_json JSON,value_text VARCHAR,value_num DOUBLE,value_date DATE,
              value_bool BOOLEAN,source VARCHAR,source_record_id VARCHAR,source_snapshot VARCHAR,
              status VARCHAR,verification VARCHAR,priority SMALLINT,confidence REAL,
              completeness SMALLINT,observed_at TIMESTAMP,ingested_at TIMESTAMP,
              normalization_version VARCHAR,value_hash VARCHAR,evidence JSON)""")
            _create_sources(con, paths, "ats-linked")
            resolution = _resolution(con, "ats-linked")
            extra, stats = integra_wikidata_merge_nel_build(
                con, paths["wikidata_merge_values"], resolution.entities)
            _insert_resolution(con, resolution, extra)
            _create_golden(con, golden_batch_size=10)
            row = con.execute("SELECT hq_country, lineage FROM companies_golden").fetchone()
            n_claim_wd = con.execute(
                "SELECT count(*) FROM company_claims "
                "WHERE entity_key LIKE 'wikidata-merge:%' AND attribute='hq_country' "
                "AND status='active'").fetchone()[0]
            return row[0], json.loads(row[1]), n_claim_wd, stats
        finally:
            con.close()

    # 1) Divergente: ESEF FR vs Wikidata DE -> soppresso (0 claim wikidata);
    #    fra gli altri claim resta la gerarchia invariata (ats BE 950 > esef 0)
    paese, lineage, n_wd, stats = _build_con_bilanci("esef_div", ["FR"], "DE")
    assert (paese, lineage["hq_country"]["source"], n_wd) == ("BE", "ats", 0)
    assert stats["hq_country_soppressi_esef"] == 1
    assert stats["hq_country_concordi_esef"] == 0

    # 2) Concorde: ESEF AT (due periodi, stesso valore) + ATS BE + Wikidata AT
    #    -> claim emesso, batte ATS (980 > 950) e porta AT
    paese, lineage, n_wd, stats = _build_con_bilanci("esef_conc", ["AT", "AT"], "AT")
    assert (paese, lineage["hq_country"]["source"], n_wd) == ("AT", "wikidata", 1)
    assert stats["hq_country_soppressi_esef"] == 0
    assert stats["hq_country_concordi_esef"] == 1

    # 3) Discordi: ESEF AT e DE + Wikidata AT (coincide con uno dei due)
    #    -> comunque soppresso (fra gli altri vince ats BE, gerarchia invariata)
    paese, lineage, n_wd, stats = _build_con_bilanci("esef_disc", ["AT", "DE"], "AT")
    assert (paese, lineage["hq_country"]["source"], n_wd) == ("BE", "ats", 0)
    assert stats["hq_country_soppressi_esef"] == 1
    assert stats["hq_country_soppressi_esef_discordi"] == 1
    assert stats["hq_country_concordi_esef"] == 0


# ── 7. regola sede multipla (Fix 4, caso Sanity: Oslo NO + SF US) ───────


def test_paesi_da_sede_regola_multipla_ambigua_e_concordi():
    """Piu' P159 che portano a paesi DIVERSI = sede ambigua -> (None, True),
    nessun hq_country; piu' P159 nello stesso paese -> (paese, False); una
    sola risolvibile fra piu' P159 -> quella, non ambigua."""
    catalogo = {
        "Q1000": {"claims": {"P17": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q1001"}}}}]}},
        "Q1001": {"claims": {"P297": [
            {"mainsnak": {"datavalue": {"value": "fi"}}}]}},
        "Q1002": {"claims": {"P17": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q1003"}}}}]}},
        "Q1003": {"claims": {"P297": [
            {"mainsnak": {"datavalue": {"value": "NO"}}}]}},
        "Q1004": {"claims": {"P17": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q1005"}}}}]}},
        "Q1005": {"claims": {"P297": [
            {"mainsnak": {"datavalue": {"value": "FI"}}}]}},
    }
    # singola P159
    assert wikidata_merge.paesi_da_sede("Q1000", catalogo) == ("FI", False)
    # piu' P159 concordi (stesso paese, case diverso): si emette
    assert wikidata_merge.paesi_da_sede("Q1000;Q1004", catalogo) == ("FI", False)
    # Sanity: Oslo NO + San Francisco US -> ambigua
    assert wikidata_merge.paesi_da_sede("Q1002;Q1004", catalogo) == (None, True)
    assert wikidata_merge.paesi_da_sede("Q1004;Q1002", catalogo) == (None, True)
    # una non risolvibile fra piu' P159: vale l'unica risolta, non ambigua
    assert wikidata_merge.paesi_da_sede("Q1000;Q9999", catalogo) == ("FI", False)
    # nessuna risolvibile
    assert wikidata_merge.paesi_da_sede("Q9999", catalogo) == (None, False)
    assert wikidata_merge.paesi_da_sede(None, catalogo) == (None, False)
    # wrapper a singolo valore: stessa semantica di prima
    assert wikidata_merge.paese_da_sede("Q1000;Q1004", catalogo) == "FI"
    assert wikidata_merge.paese_da_sede("Q1002;Q1004", catalogo) is None


def test_riga_valore_sede_multipla_ambigua_nessun_paese():
    """Riga valore con flag 'paese_sede_ambiguo' (dall'export): paese None,
    evidence dedicata, nessun claim hq_country ne' a riempire ne' a
    sovrascrivere; il caso concorde resta invariato."""
    ambigua = _riga_valore_minima(nome="Sanity", paese=None, sede="Oslo",
                                  paese_sede=None, paese_sede_ambiguo=True)
    assert ambigua["paese"] is None
    assert ambigua["evidence"]["paese_regola"] == "p159"
    assert ambigua["evidence"]["paese_p159_ambiguo"] is True
    assert "paese_p159_non_risolto" not in ambigua["evidence"]
    # il claim hq_country NON si emette dalla riga ambigua (gli altri campi si)
    claim = claims_from_wikidata_merge([{**ambigua, "merge": "wikidata:merge"}])
    assert [c.attribute for c in claim if c.attribute == "hq_country"] == []
    assert [c.attribute for c in claim] == ["wikidata_qid", "trade_name"]

    # export senza il flag (cache assente): comportamento del giro 2
    legacy = _riga_valore_minima(nome="Sanity", paese=None, sede="Oslo",
                                 paese_sede="NO")
    assert legacy["paese"] == "NO"
    assert "paese_p159_ambiguo" not in legacy["evidence"]


def test_export_accettati_ricomputa_sede_multipla_dalla_cache(tmp_path):
    """L'export ricalcola paese_sede su TUTTE le P159 della cache grezza:
    item a P159 multi-paese esce con paese_sede None + flag; item a P159
    singola/concorde esce col paese, flag assente; senza cache restano le
    colonne DuckDB del match."""
    (tmp_path / "entita.json").write_text(json.dumps({
        "Q42": {"claims": {"P159": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q1000"}}}},
            {"mainsnak": {"datavalue": {"value": {"id": "Q1002"}}}},
        ]}},
        "Q43": {"claims": {"P159": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q1000"}}}},
        ]}},
    }), encoding="utf-8")
    (tmp_path / "ausiliarie.json").write_text(json.dumps({
        "Q1000": {"claims": {"P17": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q1001"}}}}]}},
        "Q1001": {"claims": {"P297": [
            {"mainsnak": {"datavalue": {"value": "NO"}}}]}},
        "Q1002": {"claims": {"P17": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q1003"}}}}]}},
        "Q1003": {"claims": {"P297": [
            {"mainsnak": {"datavalue": {"value": "US"}}}]}},
    }), encoding="utf-8")
    con = duckdb.connect(str(tmp_path / "wikidata.duckdb"))
    con.execute("""CREATE TABLE wikidata_match_candidates (
        golden_id VARCHAR, qid VARCHAR, chiave VARCHAR, status VARCHAR,
        nome VARCHAR, sito VARCHAR, p31 VARCHAR, settore VARCHAR,
        dipendenti VARCHAR, dipendenti_anno VARCHAR, fondata VARCHAR,
        paese VARCHAR, capogruppo VARCHAR, isin VARCHAR, linkedin VARCHAR,
        sede VARCHAR, descrizione VARCHAR, provenienza VARCHAR,
        paese_sede VARCHAR, evidence VARCHAR, trade_name VARCHAR,
        legal_name VARCHAR, primary_domain VARCHAR, hq_country VARCHAR,
        founded_date VARCHAR, industry VARCHAR, size_range VARCHAR,
        linkedin_url VARCHAR)""")
    con.executemany("""INSERT INTO wikidata_match_candidates VALUES
        (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", [
        (GID_ACME, "Q42", "dominio", "accettato", "Sanity", None, None, None,
         None, None, None, None, None, None, None, "Oslo", None, None,
         "NO", None, "Sanity", None, "sanity.io", "US", None, None, None, None),
        (GID_BETA, "Q43", "dominio", "accettato", "Norsk", None, None, None,
         None, None, None, None, None, None, None, "Oslo", None, None,
         "NO", None, "Norsk", None, "norsk.no", "NO", None, None, None, None),
    ])
    con.close()
    meta = wikidata_merge.esporta_accettati(tmp_path)
    assert meta["righe"] == 2
    righe = {r["qid"]: r for r in (
        json.loads(x) for x in (tmp_path / wikidata_merge.EXPORT_NOME)
        .read_text(encoding="utf-8").splitlines())}
    # P159 multi-paese: sede ambigua, nessun paese, flag presente
    assert righe["Q42"]["wikidata"]["paese_sede"] is None
    assert righe["Q42"]["wikidata"]["paese_sede_ambiguo"] is True
    # P159 singola: paese ricomputato concorde col vecchio, flag assente
    assert righe["Q43"]["wikidata"]["paese_sede"] == "NO"
    assert "paese_sede_ambiguo" not in righe["Q43"]["wikidata"]

    # senza cache nel workdir: fallback alle colonne del match (giro 2)
    senza_cache = tmp_path / "senza_cache"
    senza_cache.mkdir()
    shutil.copy(tmp_path / "wikidata.duckdb", senza_cache / "wikidata.duckdb")
    meta2 = wikidata_merge.esporta_accettati(senza_cache)
    assert meta2["righe"] == 2
    righe2 = {r["qid"]: r for r in (
        json.loads(x) for x in (senza_cache / wikidata_merge.EXPORT_NOME)
        .read_text(encoding="utf-8").splitlines())}
    assert righe2["Q42"]["wikidata"]["paese_sede"] == "NO"
    assert "paese_sede_ambiguo" not in righe2["Q42"]["wikidata"]


def test_hq_country_sede_multipla_ambigua_nel_build(tmp_path):
    """Build reale outcore (caso Sanity): Golden con paese ATS US e riga
    valore a sede multipla ambigua -> hq_country resta US (il claim
    wikidata non si emette); col valore p159 non ambiguo invece US->NO."""
    res = resolve_subjects(subjects_from_ats_rows([{
        "company_id": CID_ACME, "platform_id": "greenhouse", "slug": "acme",
        "company_name": "Acme ATS", "site_domain": "acme.com", "country": "US",
        "source_type": "direct",
    }]))
    gid = res.entities[0].golden_id

    # 1) sede multipla ambigua: nessun claim hq_country wikidata, US resta
    valori, _ = wikidata_merge.prepara_valori_scelta([_item_export(
        gid, "Q42", "dominio", dominio="acme.com",
        nome="Acme Wikidata", paese=None, sede="Oslo", paese_sede=None,
        paese_sede_ambiguo=True,
    )], aggiornato="2026-12-13T10:00:00+00:00")
    assert valori[0]["paese"] is None
    paths = _snapshot_paths(tmp_path / "snap_amb", valori=valori, country="US")
    g = _golden_reale(paths, tmp_path / "run_amb")
    assert g["hq_country"] == "US"
    assert json.loads(g["lineage"])["hq_country"]["source"] == "ats"

    # 2) controllo: stesso item col paese della prima P159 (giro 2):
    # il claim wikidata si emette e corregge US -> NO
    valori2, _ = wikidata_merge.prepara_valori_scelta([_item_export(
        gid, "Q42", "dominio", dominio="acme.com",
        nome="Acme Wikidata", paese=None, sede="Oslo", paese_sede="NO",
    )], aggiornato="2026-12-13T10:00:00+00:00")
    paths2 = _snapshot_paths(tmp_path / "snap_conc", valori=valori2,
                             country="US")
    g2 = _golden_reale(paths2, tmp_path / "run_conc")
    assert g2["hq_country"] == "NO"
    assert json.loads(g2["lineage"])["hq_country"]["source"] == "wikidata"


def test_scelte_manuali_vincono_e_validazione_fail_closed():
    righe = [
        _item_export(GID_ACME, "Q19653299", "lei", dominio="acme.com",
                     lei=LEI_ACME, nome="Microgen", paese="GB"),
        _item_export(GID_ACME, "Q115167612", "lei", dominio="acme.com",
                     lei=LEI_ACME, nome="Aptitude Software Group", paese="GB"),
    ]
    scelti, stats = wikidata_merge.seleziona_un_qid_per_golden(
        righe, esclusioni={}, scelte={GID_ACME: {
            "qid": "Q115167612",
            "motivo": "voce attuale, ex ragione sociale scartata"}})
    assert [r["qid"] for r in scelti] == ["Q115167612"]
    assert stats["scelte_manuali"][0]["qid"] == "Q115167612"

    # fail-closed: il QID scelto non e' fra gli accettati del Golden
    with pytest.raises(SystemExit, match="scelta manuale"):
        wikidata_merge.seleziona_un_qid_per_golden(
            righe, esclusioni={},
            scelte={GID_ACME: {"qid": "Q999", "motivo": "inesistente"}})


def test_scelte_file_versionato_contiene_i_tre_casi_giuseppe():
    # legge il file direttamente: la fixture autouse isola carica_scelte()
    voci = json.loads(wikidata_merge.SCELTE_DEFAULT.read_text(encoding="utf-8"))
    scelte = {str(uuid.UUID(v["golden_id"])): str(v["qid"]) for v in voci}
    attese = {
        "e6aee201-0938-5861-b72e-d95f45fc0c36": "Q4698227",   # ATSG capogruppo
        "1e411d37-76a3-5cee-9e46-2053e454f3c2": "Q115167612",  # Aptitude
        "a5d635b0-6996-5b67-8745-c5ad4e5c2468": "Q6496310",   # Santander
    }
    assert scelte == attese
    assert all(str(v.get("motivo") or "").strip() for v in voci)
