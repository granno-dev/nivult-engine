"""Banco cablaggio scrittura Wikidata -> Golden (13/12/2026), SENZA DB e senza rete.

Copre i 5 requisiti del verbo di scrittura:
  1. aggancio per golden_id (mai join per dominio) con parita' fra i due
     motori reali (`run_shadow` outcore e `run_shadow_python` GoldenBuilder);
  2. un solo QID per Golden (LEI > dominio, poi piu' campi, poi QID numerico);
  3. lista di esclusione manuale versionata (Goldbelt non si scrive);
  4. rollback chirurgico (`--annulla`) che ripulisce candidati E valori in
     un'unica transazione, e dry-run che non apre alcuna connessione;
  5. Golden fuso, spezzato o sparito al giro successivo: il claim cade, non
     migra mai su un'altra azienda.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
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


GID_ACME = str(uuid.uuid5(uuid.NAMESPACE_DNS, "acme.test"))
GID_BETA = str(uuid.uuid5(uuid.NAMESPACE_DNS, "beta.test"))
GID_GOLDBELT = "fb79a932-1ec9-5e11-b413-6180a46aee2e"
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


def test_annulla_dry_run_non_scrive_e_conferma_pulisce_entrambe_le_tabelle(tmp_path, monkeypatch):
    cur = _CursoreFinto([(3,), (True,), (2,)])
    conn = _ConnFinta(cur)
    monkeypatch.setattr(wikidata_merge.psycopg, "connect", lambda *a, **k: conn)
    rep = wikidata_merge.annulla(
        tmp_path, "postgresql://127.0.0.1:1/mai_usato", conferma=False)
    assert rep["impronte_prima"] == {"candidati": 3, "valori": 2}
    assert rep["eseguito"] is None
    assert not any(sql.lstrip().upper().startswith("DELETE") for sql, _ in cur.sql)
    assert conn.transazioni == 0

    cur2 = _CursoreFinto([
        (3,), (True,), (2,),  # impronte_prima
        (True, True),  # _verifica_schema_merge
        (0,), (False,), (0,),  # impronte_dopo
    ])
    cur2.execute = _wrap_rowcount(cur2.execute, [1, 1, 1, 1, 3, 2])
    conn2 = _ConnFinta(cur2)
    monkeypatch.setattr(wikidata_merge.psycopg, "connect", lambda *a, **k: conn2)
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"pg_dump finto non vuoto")
    rep2 = wikidata_merge.annulla(
        tmp_path, "postgresql://127.0.0.1:1/mai_usato",
        conferma=True, backup_file=str(backup))
    deletes = [sql for sql, _ in cur2.sql if sql.lstrip().upper().startswith("DELETE")]
    assert len(deletes) == 2
    assert any("wikidata_match_candidates" in s for s in deletes)
    assert any("wikidata_merge_values" in s for s in deletes)
    assert all("merge = %s" in s for s in deletes)
    assert conn2.transazioni == 1
    assert rep2["eseguito"] == {"candidati": 3, "valori": 2}
    assert rep2["impronte_dopo"] == {"candidati": 0, "valori": 0}


def _wrap_rowcount(execute, rowcounts):
    def inner(sql, params=None):
        res = execute(sql, params)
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


def test_migrazione_0136_scope_ats_e_numerazione_valida():
    migrazioni = migrate.discover(Path(migrate.MIGRATIONS_DIR))
    versioni = [m.version for m in migrazioni]
    assert versioni == list(range(1, max(versioni) + 1))
    m136 = next(m for m in migrazioni if m.version == 136)
    assert m136.scope == "ats"
    assert m136.name == "wikidata_merge_values"
