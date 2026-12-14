"""Banco PDL «Strada 2» (13/12/2026), SENZA DB e senza rete.

Copre:
  1. cancello unico su entrambi i motori reali (`run_shadow` outcore e
     `run_shadow_python` GoldenBuilder): PDL contribuisce su TUTTI i campi
     (fascia e settore compresi) SOLO per coppie `(golden_id, dominio)`
     accettate in `pdl_match_candidates` e non in `pdl_esclusioni.json`;
  2. legame live non guardato -> nessun valore PDL su nessun campo (fascia e
     settore compresi), fail-closed anche a tabella assente o vuota;
  3. specchi `ats` (LinkedIn da `pdl_linkedin_url`, paese da
     `country_source='pdl (free dataset)'`) e `company_domains` (nome/paese
     copiati da `aziende_pdl`): non guardati -> soppressi; guardati ->
     etichetta `pdl` / `pdl (free dataset)` in lineage e nelle righe shadow;
     `company_domains` con valore non coincidente con PDL -> NON toccato;
  4. lista di esclusioni versionata (`delken.com` vince anche su un piano che
     la dichiara accettata; file malformato -> errore fail-closed) e
     validazione anti-esclusione in `pdl_merge.applica`;
  5. aggancio per golden_id + ancora dominio: Golden sparito, fuso o che ha
     perso il dominio -> il claim cade;
  6. rollback: `pdl_merge.annulla` dry-run senza scritture, con `--conferma`
     DELETE candidati + revoca claim `pdl-merge:%` in un'unica transazione;
  7. export legacy (`riga_azienda_da_record`): parità byte-per-byte con
     `cancello=None`, differenze SOLO sui campi PDL dei tenant non guardati,
     `headquarters.country` da registro/ccTLD/offerte mai confuso con PDL;
  8. migrazione 0136: scope ats, lock_timeout, nessuna FK.
"""
from __future__ import annotations

import csv
import json
import socket
from pathlib import Path

import duckdb
import pytest

from nivult import migrate
from nivult.ats import aziende_pdl, company_shadow, esporta, pdl_merge, shadow_export
from nivult.ats.company_claims import integra_pdl_merge_nel_build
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
    pdl_merge_entity_links,
    resolve_subjects,
    stable_uuid,
)
from nivult.ats.company_shadow import DuckDBConfig, configure_duckdb
from nivult.ats.pdl_gate import CancelloPdl, carica_esclusioni


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


GID_ACME = stable_uuid("golden", "domain:acme.com")
CID_ACME = "11111111-1111-4111-8111-111111111111"
GID_DELKEN = "d8eceacf-9b89-5cf4-b47c-ba6f85f2555d"
CID_DELKEN = "22222222-2222-4222-8222-222222222222"

ATS_COLS = (
    "company_id", "platform_id", "slug", "company_name", "site_domain",
    "logo_domain", "country", "country_source", "industry", "employees_wd",
    "pdl_founded", "linkedin_url", "pdl_linkedin_url", "pdl_country",
    "logo_url", "lei", "employees_site", "industry_site", "site_description",
    "source_type", "observed_at",
)
PDL_COLS = (
    "id", "dominio", "nome", "fondata", "fascia", "localita", "regione",
    "paese", "paese_nome", "settore", "linkedin_url", "observed_at",
)
GATE_COLS = (
    "golden_id", "dominio", "pdl_id", "nome", "status", "motivo", "confidence",
    "fascia_pdl_esclusa", "linkedin_escluso", "controprova_identita",
    "paesi_offerte", "hash_piano", "evidence", "fonte", "merge",
)


def _scrivi_csv(percorso: Path, colonne, righe) -> None:
    with percorso.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(colonne)
        writer.writerows(righe)


def _riga_ats(cid: str, slug: str, dominio: str, nome: str, **kw) -> tuple:
    base = {
        "company_id": cid, "platform_id": "greenhouse", "slug": slug,
        "company_name": nome, "site_domain": dominio, "logo_domain": None,
        "country": None, "country_source": None, "industry": None,
        "employees_wd": None, "pdl_founded": None, "linkedin_url": None,
        "pdl_linkedin_url": None, "pdl_country": None, "logo_url": None,
        "lei": None, "employees_site": None, "industry_site": None,
        "site_description": None, "source_type": "direct",
        "observed_at": "2026-12-13T00:00:00Z",
    }
    base.update(kw)
    return tuple(base[c] for c in ATS_COLS)


def _riga_pdl(pid: str, dominio: str, nome: str, **kw) -> tuple:
    base = {
        "id": pid, "dominio": dominio, "nome": nome, "fondata": "2001",
        "fascia": "51-200", "localita": "milano", "regione": "lombardia",
        "paese": "IT", "paese_nome": "italy", "settore": "software",
        "linkedin_url": "https://www.linkedin.com/company/acme-pdl",
        "observed_at": "2026-12-13T00:00:00Z",
    }
    base.update(kw)
    return tuple(base[c] for c in PDL_COLS)


def _riga_gate(gid: str, dominio: str, pid: str, nome: str, **kw) -> tuple:
    base = {
        "golden_id": gid, "dominio": dominio, "pdl_id": pid, "nome": nome,
        "status": "accettato", "motivo": None, "confidence": 1.0,
        "fascia_pdl_esclusa": False, "linkedin_escluso": False,
        "controprova_identita": None, "paesi_offerte": "IT",
        "hash_piano": "a" * 64, "evidence": "{}", "fonte": pdl_merge.FONTE,
        "merge": "pdl:merge",
    }
    base.update(kw)
    return tuple(base[c] for c in GATE_COLS)


def _dict_gate(gid: str, dominio: str, pid: str, nome: str, **kw) -> dict:
    return dict(zip(GATE_COLS, _riga_gate(gid, dominio, pid, nome, **kw), strict=True))


def _snapshot_paths(root: Path, *, ats=None, pdl=None, domini=None,
                    gate=None, con_tabella_gate: bool = True) -> dict[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    _scrivi_csv(root / "ats_companies.csv", ATS_COLS,
                ats if ats is not None else [_riga_ats(
                    CID_ACME, "acme", "acme.com", None,
                    linkedin_url="https://www.linkedin.com/company/acme-pdl",
                    pdl_linkedin_url="https://www.linkedin.com/company/acme-pdl",
                    country="IT", country_source="pdl (free dataset)",
                    pdl_country="italy")])
    _scrivi_csv(root / "company_domains.csv", (
        "domain_id", "domain", "company_name", "country", "lei",
        "source", "checked_at", "created_at"), domini or [])
    _scrivi_csv(root / "aziende_pdl.csv", PDL_COLS,
                pdl if pdl is not None else [_riga_pdl("pdl-1", "acme.com", "Acme PDL")])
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
    if con_tabella_gate:
        _scrivi_csv(root / "pdl_match_candidates.csv", GATE_COLS,
                    gate if gate is not None else [
                        _riga_gate(GID_ACME, "acme.com", "pdl-1", "Acme PDL")])
        paths["pdl_match_candidates"] = str(root / "pdl_match_candidates.csv")
    return paths


def _golden_outcore(paths: dict[str, str], tmp_path: Path) -> dict:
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
        extra, _ = integra_pdl_merge_nel_build(
            con, paths.get("pdl_match_candidates"), paths["aziende_pdl"],
            resolution.entities)
        _insert_resolution(con, resolution, extra or None)
        _create_golden(con, golden_batch_size=10)
        cur = con.execute("SELECT * FROM companies_golden ORDER BY golden_id")
        colonne = [d[0] for d in cur.description]
        return {str(r[0]): dict(zip(colonne, r, strict=True)) for r in cur.fetchall()}
    finally:
        con.close()


def _golden_entrambi(paths: dict[str, str], tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        company_shadow, "extract_postgres_to_disk",
        lambda dsn, directory, limit_tenants=None: paths,
    )
    dsn = "postgresql://127.0.0.1:1/mai_usato"
    rep_out = company_shadow.run_shadow(
        dsn, dry_run=True, scope="ats-linked", golden_batch_size=10,
        duckdb_memory_limit="512MB", duckdb_threads=1,
        duckdb_temp_dir=str(tmp_path / "tmp-out"),
    )
    (tmp_path / "tmp-py").mkdir(exist_ok=True)
    rep_py = company_shadow.run_shadow_python(
        dsn, dry_run=True, scope="ats-linked",
        duckdb_memory_limit="512MB", duckdb_threads=1,
        duckdb_temp_dir=str(tmp_path / "tmp-py"),
    )
    assert rep_out["input"]["claims"] == rep_py["input"]["claims"]
    assert rep_out["coverage"] == rep_py["coverage"]
    assert rep_out["input"]["pdl_merge"]["agganciati"] == \
        rep_py["input"]["pdl_merge"]["agganciati"]
    return _golden_outcore(paths, tmp_path), rep_out, rep_py


CAMPI_PDL = (
    "trade_name", "hq_country", "hq_region", "hq_city", "founded_date",
    "size_range", "industry", "linkedin_url",
)


def test_coppia_guardata_pdl_contribuisce_su_tutti_i_campi_con_fonte_pdl(tmp_path, monkeypatch):
    paths = _snapshot_paths(tmp_path / "snap")
    golden, rep_out, rep_py = _golden_entrambi(paths, tmp_path, monkeypatch)
    g = golden[GID_ACME]
    for campo in CAMPI_PDL:
        assert g[campo] is not None, campo
        voce = json.loads(g["lineage"])[campo]
        assert voce["source"] == "pdl", campo
        assert voce["evidence"]["merge"] == "pdl:merge"
        assert voce["evidence"]["fonte"] == pdl_merge.FONTE
    assert g["trade_name"] == "Acme PDL"
    assert g["hq_country"] == "IT"
    assert g["hq_city"] == "milano"
    assert g["hq_region"] == "lombardia"
    assert g["size_range"] == "51-200"
    assert g["industry"] == "software"
    assert g["linkedin_url"] == "https://www.linkedin.com/company/acme-pdl"
    # lo specchio ats LinkedIn non compare piu' come fonte 'ats'
    assert "ats" not in {json.loads(g["lineage"])[c]["source"] for c in ("hq_country", "linkedin_url")}
    for rep in (rep_out, rep_py):
        assert rep["input"]["pdl_merge"]["coppie_ammesse"] == 1
        assert rep["input"]["pdl_merge"]["scartati"] == 0

    # se invece ATS dichiara un nome proprio (non specchio PDL), quello vince
    paths_ats = _snapshot_paths(
        tmp_path / "snap_ats",
        ats=[_riga_ats(CID_ACME, "acme", "acme.com", "Acme ATS")])
    golden_ats, _, _ = _golden_entrambi(paths_ats, tmp_path / "ats", monkeypatch)
    assert golden_ats[GID_ACME]["trade_name"] == "Acme ATS"
    assert json.loads(golden_ats[GID_ACME]["lineage"])["trade_name"]["source"] == "ats"


@pytest.mark.parametrize("modo", ["scartato", "tabella_vuota", "tabella_assente"])
def test_legame_non_guardato_nessun_valore_pdl_neppure_fascia_e_settore(
        tmp_path, monkeypatch, modo):
    gate = [] if modo == "tabella_vuota" else [
        _riga_gate(GID_ACME, "acme.com", "pdl-1", "Acme PDL", status="scartato",
                   motivo="paese_pdl_fuori_dalle_offerte", confidence=0.0)
    ]
    paths = _snapshot_paths(
        tmp_path / "snap",
        ats=[_riga_ats(CID_ACME, "acme", "acme.com", "Acme ATS",
                       linkedin_url="https://www.linkedin.com/company/acme-pdl",
                       pdl_linkedin_url="https://www.linkedin.com/company/acme-pdl",
                       country="IT", country_source="pdl (free dataset)")],
        gate=gate, con_tabella_gate=(modo != "tabella_assente"))
    golden, rep_out, _ = _golden_entrambi(paths, tmp_path, monkeypatch)
    g = golden[GID_ACME]
    # restano SOLO i valori ATS non-PDL (nome ATS), mai fascia/settore/sede PDL
    assert g["trade_name"] == "Acme ATS"
    assert g["size_range"] is None
    assert g["industry"] is None
    assert g["hq_country"] is None
    assert g["hq_city"] is None
    assert g["hq_region"] is None
    assert g["founded_date"] is None
    assert g["linkedin_url"] is None
    assert rep_out["input"]["claims_by_source"].get("pdl", 0) == 0


def test_specchio_non_guardato_soppresso_e_company_domains_non_pdl_preservato(
        tmp_path, monkeypatch):
    # beta.com non e' nel piano: gli specchi ats (paese e LinkedIn da PDL)
    # spariscono; il paese company_domains "US" resta perche' la soppressione
    # dello specchio company_domains vale SOLO con coppia accettata (anomalia 2
    # del report Variante B: mai perdere un paese vero per una scheda scartata).
    # gamma.com (non PDL) ha un nome company_domains diverso dalla scheda PDL
    # omonima sul dominio -> NON viene toccato.
    ats = [
        _riga_ats(CID_ACME, "acme", "acme.com", "Acme ATS"),
        _riga_ats(CID_DELKEN, "beta", "beta.com", "Beta ATS",
                  country="US", country_source="pdl (free dataset)",
                  linkedin_url="https://www.linkedin.com/company/beta-pdl",
                  pdl_linkedin_url="https://www.linkedin.com/company/beta-pdl"),
        _riga_ats("33333333-3333-4333-8333-333333333333", "gamma", "gamma.com", "Gamma ATS"),
    ]
    pdl = [
        _riga_pdl("pdl-1", "acme.com", "Acme PDL"),
        _riga_pdl("pdl-2", "beta.com", "Beta PDL", paese="US", paese_nome="united states"),
        _riga_pdl("pdl-3", "gamma.com", "Gamma PDL", paese="DE", paese_nome="germany"),
    ]
    domini = [
        ("44444444-4444-4444-8444-444444444441", "beta.com", "Beta PDL", "US",
         None, "fixture", None, None),
        ("44444444-4444-4444-8444-444444444442", "gamma.com", "Gamma Reale", "FR",
         None, "fixture", None, None),
    ]
    gate = [_riga_gate(GID_ACME, "acme.com", "pdl-1", "Acme PDL")]
    paths = _snapshot_paths(tmp_path / "snap", ats=ats, pdl=pdl, domini=domini, gate=gate)
    golden, _, _ = _golden_entrambi(paths, tmp_path, monkeypatch)
    beta = next(g for g in golden.values() if g["primary_domain"] == "beta.com")
    assert beta["hq_country"] == "US"
    assert json.loads(beta["lineage"])["hq_country"]["source"] == "company_domains"
    assert beta["linkedin_url"] is None
    assert beta["trade_name"] == "Beta ATS"
    assert beta["size_range"] is None and beta["industry"] is None
    gamma = next(g for g in golden.values() if g["primary_domain"] == "gamma.com")
    assert gamma["hq_country"] == "FR"
    assert json.loads(gamma["lineage"])["hq_country"]["source"] == "company_domains"
    assert gamma["trade_name"] == "Gamma ATS"


def test_specchio_guardato_riallineato_a_pdl_anche_nellegacy_e_shadow(tmp_path, monkeypatch):
    paths = _snapshot_paths(
        tmp_path / "snap",
        ats=[_riga_ats(CID_ACME, "acme", "acme.com", None,
                       linkedin_url="https://www.linkedin.com/company/acme-pdl",
                       pdl_linkedin_url="https://www.linkedin.com/company/acme-pdl",
                       country="IT", country_source="pdl (free dataset)")])
    golden, _, _ = _golden_entrambi(paths, tmp_path, monkeypatch)
    g = golden[GID_ACME]
    lineage = json.loads(g["lineage"])
    row_legacy = {
        "ats": "greenhouse", "company_slug": "acme",
        "size_range_source": "pdl (free dataset)",
        "linkedin_url_source": "ats",
    }
    golden_export = {**g, "lineage": lineage}
    scritte = shadow_export.applica_campi_golden(row_legacy, golden_export, lineage)
    assert row_legacy["company_name_source"] == "pdl (free dataset)"
    assert row_legacy["size_range_source"] == "pdl (free dataset)"
    assert row_legacy["linkedin_url_source"] == "pdl (free dataset)"
    assert row_legacy["hq_country_source"] == "pdl (free dataset)"
    assert shadow_export.provenienze_da_riga(row_legacy) == {"pdl"}
    assert "pdl (free dataset)" in scritte
    # valore svuotato dal cancello -> etichetta azzerata, mai PDL stantio
    row_vuota = {"size_range": "51-200", "size_range_source": "pdl (free dataset)"}
    shadow_export.applica_campi_golden(
        row_vuota, {**golden_export, "size_range": None},
        {k: v for k, v in lineage.items() if k != "size_range"})
    assert row_vuota["size_range"] is None
    assert row_vuota["size_range_source"] is None


def test_dominio_pdl_sottodominio_normalizzato_non_si_perde(tmp_path, monkeypatch):
    # caso reale emerso nella prova a secco: aziende_pdl.dominio e'
    # 'research.eu.medical.canon', normalizzato eTLD+1 'medical.canon'
    gid = stable_uuid("golden", "domain:medical.canon")
    paths = _snapshot_paths(
        tmp_path / "snap",
        ats=[_riga_ats(CID_ACME, "canon", "research.eu.medical.canon", "Canon Medical",
                       country="GB", country_source="pdl (free dataset)")],
        pdl=[_riga_pdl("pdl-canon", "research.eu.medical.canon", "Canon Medical Research",
                       paese="GB", paese_nome="united kingdom")],
        gate=[_riga_gate(gid, "research.eu.medical.canon", "pdl-canon", "Canon Medical Research")],
    )
    golden, rep_out, _ = _golden_entrambi(paths, tmp_path, monkeypatch)
    assert rep_out["input"]["pdl_merge"]["agganciati"] == 1
    assert rep_out["input"]["pdl_merge"]["scartati"] == 0
    g = golden[gid]
    assert g["hq_country"] == "GB"
    assert json.loads(g["lineage"])["hq_country"]["source"] == "pdl"
    assert g["size_range"] == "51-200"
    cancello = CancelloPdl.da_righe(
        [_dict_gate(gid, "research.eu.medical.canon", "pdl-canon", "Canon")],
        membri=[{"ats_company_id": CID_ACME, "golden_id": gid}], esclusioni=[])
    assert cancello.per_tenant(CID_ACME, site_domain="research.eu.medical.canon").ammesso


def test_specchio_paese_ats_non_sopravanza_pdl_canonico_ma_riempie_se_vuoto(tmp_path, monkeypatch):
    # dump ATS pdl_country datato (FR) vs aziende_pdl.paese corrente (US):
    # sulla coppia accettata vince US, mai il vecchio specchio con observed_at piu' recente
    paths = _snapshot_paths(
        tmp_path / "snap",
        ats=[_riga_ats(CID_ACME, "acme", "acme.com", None,
                       country="FR", country_source="pdl (free dataset)",
                       pdl_country="france", observed_at="2026-12-08T00:00:00Z")],
        pdl=[_riga_pdl("pdl-1", "acme.com", "Acme PDL", paese="US",
                       paese_nome="united states", observed_at="2026-09-13T00:00:00Z")],
    )
    golden, _, _ = _golden_entrambi(paths, tmp_path, monkeypatch)
    g = golden[GID_ACME]
    assert g["hq_country"] == "US"
    assert json.loads(g["lineage"])["hq_country"]["source"] == "pdl"
    assert json.loads(g["lineage"])["hq_country"]["evidence"]["merge"] == "pdl:merge"
    assert not str(json.loads(g["lineage"])["hq_country"]["source_record_id"]).startswith("ats-mirror:")

    # se invece aziende_pdl.paese e' vuoto, lo specchio ATS guardato riempie il buco come 'pdl'
    paths_vuoto = _snapshot_paths(
        tmp_path / "snap_vuoto",
        ats=[_riga_ats(CID_ACME, "acme", "acme.com", None,
                       country="FR", country_source="pdl (free dataset)", pdl_country="france")],
        pdl=[_riga_pdl("pdl-1", "acme.com", "Acme PDL", paese=None, paese_nome=None)],
    )
    golden_v, _, _ = _golden_entrambi(paths_vuoto, tmp_path / "vuoto", monkeypatch)
    gv = golden_v[GID_ACME]
    assert gv["hq_country"] == "FR"
    assert json.loads(gv["lineage"])["hq_country"]["source"] == "pdl"


def test_fascia_esclusa_dal_piano_ammesso_ma_size_null(tmp_path, monkeypatch):
    paths = _snapshot_paths(
        tmp_path / "snap",
        gate=[_riga_gate(GID_ACME, "acme.com", "pdl-1", "Acme PDL",
                         fascia_pdl_esclusa=True)])
    golden, _, _ = _golden_entrambi(paths, tmp_path, monkeypatch)
    g = golden[GID_ACME]
    assert g["size_range"] is None
    assert g["industry"] == "software"
    assert g["hq_country"] == "IT"


def test_lista_esclusioni_delken_vince_sul_piano_e_fail_closed(tmp_path, monkeypatch):
    from nivult.ats.pdl_gate import coppia_ammessa

    esclusioni = carica_esclusioni()
    assert any(e["dominio"] == "delken.com" for e in esclusioni)
    for dom in ("delken.com", "strategichr-me.com", "pdshealth.com", "hawthorne.co",
                "satelliteoffice.de", "govtech.com.br", "addup.com", "siglifestyles.com"):
        ok, motivo = coppia_ammessa(
            status="accettato", merge="pdl:merge", confidence=1.0,
            dominio=dom, golden_id=GID_DELKEN, esclusioni=esclusioni)
        assert not ok and motivo == "esclusione_puntuale", dom
    paths = _snapshot_paths(
        tmp_path / "snap",
        ats=[_riga_ats(CID_DELKEN, "delken", "delken.com", "Delken")],
        pdl=[_riga_pdl("0a20GLRdttH9TYcuJnMKnQLiZQGW", "delken.com", "delken laundry",
                       paese="US", localita="north attleboro", fascia="1-10")],
        gate=[_riga_gate(GID_DELKEN, "delken.com", "0a20GLRdttH9TYcuJnMKnQLiZQGW",
                         "delken laundry")])
    golden, rep_out, _ = _golden_entrambi(paths, tmp_path, monkeypatch)
    g = golden[GID_DELKEN]
    assert g["trade_name"] == "Delken"
    for campo in ("hq_country", "hq_city", "size_range", "industry", "founded_date"):
        assert g[campo] is None, campo
    assert rep_out["input"]["pdl_merge"]["esclusioni_applicate"] == 1
    assert rep_out["input"]["pdl_merge"]["coppie_ammesse"] == 0

    rotto = tmp_path / "rotto.json"
    rotto.write_text('{"esclusioni": [{"motivo": "senza dominio"}]}', encoding="utf-8")
    with pytest.raises(ValueError, match="senza dominio"):
        carica_esclusioni(rotto)
    rotto.write_text('{"esclusioni": "no"}', encoding="utf-8")
    with pytest.raises(TypeError):
        carica_esclusioni(rotto)


def test_esclusione_puntuale_nel_match_e_blocco_in_applica(tmp_path):
    from test_pdl_merge import GOLDEN_COLS
    from test_pdl_merge import PDL_COLS as MATCH_PDL_COLS

    con = pdl_merge._apri_duckdb(tmp_path)
    try:
        con.execute(f"CREATE TABLE golden_snapshot ({', '.join(f'{c} VARCHAR' for c in GOLDEN_COLS)})")
        con.execute(
            f"INSERT INTO golden_snapshot VALUES ({', '.join('?' for _ in GOLDEN_COLS)})",
            [GID_DELKEN, "domain:delken.com", "company", "Delken", None, "delken.com",
             "HK", None, None, None, None, None, None, None, None, None, None,
             None, None, None, None, None, None, None, None, None],
        )
        con.execute(f"CREATE TABLE aziende_pdl ({', '.join(f'{c} VARCHAR' for c in MATCH_PDL_COLS)})")
        con.execute(
            f"INSERT INTO aziende_pdl VALUES ({', '.join('?' for _ in MATCH_PDL_COLS)})",
            ["delken.com", "0a20GLRdttH9TYcuJnMKnQLiZQGW", "delken laundry", "2010",
             "1-10", "north attleboro", None, "US", None, "consumer services",
             "https://www.linkedin.com/company/delken-laundry", pdl_merge.FONTE,
             "2026-12-13T00:00:00Z"],
        )
        con.execute("CREATE TABLE domini_membri (golden_id VARCHAR, dominio VARCHAR)")
        con.execute("INSERT INTO domini_membri VALUES (?, 'delken.com')", [GID_DELKEN])
        con.execute("CREATE TABLE offerte_paesi (golden_id VARCHAR, paese VARCHAR, n_offerte VARCHAR)")
        con.execute("INSERT INTO offerte_paesi VALUES (?, 'HK', '872'), (?, 'US', '19')",
                    [GID_DELKEN, GID_DELKEN])
        con.execute("CREATE TABLE linkedin_membri_pdl (golden_id VARCHAR, linkedin_url VARCHAR)")
        esiti = pdl_merge.esegui_match(con)
    finally:
        con.close()
    assert esiti == {"scartato/esclusione_puntuale": 1}

    export = tmp_path / pdl_merge.EXPORT_NOME
    export.write_text(json.dumps({
        "golden_id": GID_DELKEN, "dominio": "delken.com", "pdl_id": "pdl-delken",
        "pdl": {"nome": "delken laundry"},
    }) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="esclusione_puntuale"):
        pdl_merge.applica(tmp_path, "postgresql://127.0.0.1:1/mai_usato", conferma=False)
    assert not (tmp_path / "applica-pdl-dryrun.json").exists()


def test_ancora_persa_golden_sparito_fuso_o_dominio_migrato():
    from test_wikidata_scrittura import valid_lei

    r1 = resolve_subjects([
        Subject(subject_key="tenant:gh:z", domain="zebra-test.com", member_key="ats:z",
                domain_policy="normal", merge_allowed=True),
    ])
    gid = str(r1.entities[0].golden_id)
    righe = [{"golden_id": gid, "dominio": "zebra-test.com"}]
    links, scarti = pdl_merge_entity_links(r1.entities, righe)
    assert len(links) == 1 and scarti == []

    # golden sparito
    links, scarti = pdl_merge_entity_links([], righe)
    assert links == [] and scarti[0]["motivo"] == "golden_non_attivo"

    # dominio migrato su altro golden: alfa e zebra erano fusi via LEI; poi il
    # tenant di zebra sparisce e zebra diventa un golden nuovo
    lei = valid_lei("ABCDEFGHIJKLMNOPQR")
    r_fusi = resolve_subjects([
        Subject(subject_key="tenant:gh:a", domain="alfa-test.com", member_key="ats:a",
                lei=lei, domain_policy="normal", merge_allowed=True),
        Subject(subject_key="tenant:gh:z", domain="zebra-test.com", member_key="ats:z",
                lei=lei, domain_policy="normal", merge_allowed=True),
    ])
    alfa_fuso = r_fusi.entities[0]
    assert "domain:zebra-test.com" in alfa_fuso.entity_keys
    links, scarti = pdl_merge_entity_links(
        r_fusi.entities, [{"golden_id": str(alfa_fuso.golden_id), "dominio": "zebra-test.com"}])
    assert len(links) == 1 and scarti == []

    r2 = resolve_subjects([
        Subject(subject_key="tenant:gh:a", domain="alfa-test.com", member_key="ats:a",
                domain_policy="normal", merge_allowed=True),
        Subject(subject_key="tenant:gh:z2", domain="zebra-test.com", member_key="ats:z2",
                domain_policy="normal", merge_allowed=True),
    ])
    alfa = next(e for e in r2.entities if e.canonical_key == "domain:alfa-test.com")
    links, scarti = pdl_merge_entity_links(
        r2.entities, [{"golden_id": str(alfa.golden_id), "dominio": "zebra-test.com"}])
    assert links == [] and scarti[0]["motivo"] == "ancora_non_piu_sul_golden"


def test_cancello_da_righe_dominio_1_a_1_e_membri():
    cancello = CancelloPdl.da_righe(
        [_dict_gate(GID_ACME, "www.acme.com", "pdl-1", "Acme")],
        membri=[{"ats_company_id": CID_ACME, "golden_id": GID_ACME}],
        esclusioni=[])
    assert cancello.domini_ammessi == {"acme.com"}
    ok = cancello.per_tenant(CID_ACME, site_domain="https://acme.com/careers")
    assert ok.ammesso and ok.golden_id == GID_ACME
    assert not cancello.per_tenant(CID_ACME, site_domain="altro.com").ammesso
    assert not cancello.per_tenant("99999999-9999-4999-8999-999999999999",
                                   site_domain="acme.com").ammesso


# ── export legacy: parita' e perimetro delle differenze ───────────────

def _canon(ats="greenhouse", slug="acme", country="IT"):
    return {
        "ats": ats, "company_slug": slug, "company": "Acme",
        "country": country, "domain": "acme.com", "active_jobs": 3,
        "jobs_posted_30d": 1, "languages": ["it"], "top_skills": [],
        "technologies": [],
    }


def _record_legacy(cid=CID_ACME, slug="acme", dominio="acme.com", sostituisci=None):
    r = [None] * 54
    r[0], r[1], r[2], r[3] = "greenhouse", slug, "Acme", "IT"
    r[4], r[7], r[8] = dominio, 120, "software"
    r[9], r[11], r[12] = "11-50", "registro", "pdl (free dataset)"
    r[15], r[16], r[17] = dominio, None, "raw"
    r[18], r[19], r[20], r[21] = "51-200", "pdl (free dataset)", [], 0
    r[22], r[23], r[24], r[28] = "IT", None, None, "offerte"
    r[33], r[34] = 120, "self_declared"
    r[39], r[47], r[48], r[49] = "2010-01-01", "pdl (free dataset, solo anno)", "51-200", cid
    r[50] = "pdl (free dataset)"
    r[51], r[52], r[53] = "job mix settore", "job_mix", "IT"
    for k, v in (sostituisci or {}).items():
        r[k] = v
    return r


def test_parita_export_legacy_senza_cancello_e_differenze_solo_pdl():
    canon = _canon(country=None)
    rec = _record_legacy()
    base, fonti_base = esporta.riga_azienda_da_record(rec, canon, cancello=None)
    assert base["industry"] == "software"
    assert base["size_range"] == "51-200"
    assert base["founded"] == "2010-01-01"
    assert base["country"] == "IT"
    assert base["headquarters"]["country"] == "IT"
    assert fonti_base == {"pdl"}

    cancello_vuoto = CancelloPdl(presente=True)
    dopo, fonti_dopo = esporta.riga_azienda_da_record(rec, canon, cancello=cancello_vuoto)
    assert fonti_dopo == set()
    assert dopo["country"] is None
    assert dopo["industry"] == "job mix settore"
    assert dopo["industry_source"] == "job_mix"
    assert dopo["size_range"] is None and dopo["size_range_source"] is None
    assert dopo["founded"] is None and dopo["founded_source"] is None
    assert dopo["headquarters"]["country"] is None
    # campi non-PDL identici
    for chiave in base:
        if chiave not in {"country", "industry", "industry_source", "size_range",
                          "size_range_source", "founded", "founded_source", "headquarters"}:
            assert dopo[chiave] == base[chiave], chiave
    assert dopo["headquarters"]["source"] == "offerte"

    # tenant guardato: identico al baseline (eccetto eventuali campi esclusi)
    cancello_ok = CancelloPdl.da_righe(
        [_dict_gate(GID_ACME, "acme.com", "pdl-1", "Acme")],
        membri=[{"ats_company_id": CID_ACME, "golden_id": GID_ACME}], esclusioni=[])
    tenuto, fonti_tenuto = esporta.riga_azienda_da_record(rec, canon, cancello=cancello_ok)
    assert tenuto == base
    assert fonti_tenuto == {"pdl"}


def test_export_legacy_headquarters_registro_cctld_e_offerte_non_confusi_con_pdl():
    cancello_vuoto = CancelloPdl(presente=True)
    # registro concorde: hq_country viene dal registro, NON da PDL -> resta IT
    rec_reg = _record_legacy(sostituisci={28: "companies_house", 53: "IT"})
    riga_reg, _ = esporta.riga_azienda_da_record(rec_reg, _canon(country=None), cancello=cancello_vuoto)
    assert riga_reg["country"] is None
    assert riga_reg["headquarters"]["country"] == "IT"
    # ccTLD: hq_country dal dominio .it -> resta IT anche senza registro
    rec_cctld = _record_legacy(sostituisci={28: "dominio (cctld)", 53: None})
    riga_cc, _ = esporta.riga_azienda_da_record(rec_cctld, _canon(), cancello=cancello_vuoto)
    assert riga_cc["headquarters"]["country"] == "IT"
    # offerte con paese nelle locations: resta il paese delle offerte
    rec_off = _record_legacy(sostituisci={20: [{"city": "Roma", "country": "IT", "is_primary": True}]})
    riga_off, _ = esporta.riga_azienda_da_record(rec_off, _canon(), cancello=cancello_vuoto)
    assert riga_off["headquarters"]["country"] == "IT"


# ── rollback: dry-run senza scritture, conferma transazionale ──────────

class _TransazioneFinta:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.transazioni += 1
        return self

    def __exit__(self, *exc):
        return False


class _CursoreFinto:
    def __init__(self, risultati):
        self.risultati = list(risultati)
        self.sql = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        return self

    def fetchone(self):
        return self.risultati.pop(0) if self.risultati else (0,)

    def __enter__(self):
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


def test_annulla_dry_run_non_scrive_e_conferma_pulisce_e_revoca(tmp_path, monkeypatch):
    cur = _CursoreFinto([(3,), (5,)])
    conn = _ConnFinta(cur)
    monkeypatch.setattr(pdl_merge.psycopg, "connect", lambda *a, **k: conn)
    rep = pdl_merge.annulla(tmp_path, "postgresql://127.0.0.1:1/mai_usato", conferma=False)
    assert rep["impronte_prima"] == {"candidati": 3, "claim_pubblicati": 5}
    assert rep["eseguito"] is None
    assert not any(s.lstrip().upper().startswith(("DELETE", "UPDATE")) for s, _ in cur.sql)
    assert conn.transazioni == 0

    cur2 = _CursoreFinto([
        (3,), (5,), (1,), (0,), (0,),
    ])
    cur2.execute = _wrap_rowcount(cur2.execute, [3, 5])
    conn2 = _ConnFinta(cur2)
    monkeypatch.setattr(pdl_merge.psycopg, "connect", lambda *a, **k: conn2)
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"pg_dump finto")
    rep2 = pdl_merge.annulla(
        tmp_path, "postgresql://127.0.0.1:1/mai_usato",
        conferma=True, backup_file=str(backup))
    scritture = [(s, p) for s, p in cur2.sql if s.lstrip().upper().startswith(("DELETE", "UPDATE"))]
    assert len(scritture) == 2
    assert "DELETE FROM pdl_match_candidates WHERE merge = %s" in scritture[0][0]
    assert "UPDATE company_claims SET status = 'revoked'" in scritture[1][0]
    assert "pdl-merge:%" in scritture[1][0]
    assert conn2.transazioni == 1
    assert rep2["eseguito"] == {"candidati": 3, "claim_pubblicati": 5}
    assert rep2["impronte_dopo"] == {"candidati": 0, "claim_pubblicati": 0}


def _wrap_rowcount(execute, rowcounts):
    def inner(sql, params=None):
        res = execute(sql, params)
        if sql.lstrip().upper().startswith(("DELETE", "UPDATE")):
            res.rowcount = rowcounts.pop(0) if rowcounts else 0
        return res
    return inner


def test_annulla_richiede_backup_prima_di_connettersi(tmp_path, monkeypatch):
    monkeypatch.setattr(
        pdl_merge.psycopg, "connect",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("connessione senza backup")),
    )
    with pytest.raises(SystemExit, match="backup"):
        pdl_merge.annulla(tmp_path, "postgresql://127.0.0.1:1/mai_usato", conferma=True)


def test_migrazione_0136_scope_ats_lock_e_nessuna_fk():
    import re

    percorso = Path(migrate.MIGRATIONS_DIR)
    testo = (percorso / "0136_pdl_match_candidates.sql").read_text(encoding="utf-8")
    assert testo.startswith("-- nivult:scope ats")
    assert "CREATE TABLE IF NOT EXISTS pdl_match_candidates" in testo
    assert "SET LOCAL lock_timeout = '5s'" in testo
    assert not re.search(r"\bFOREIGN\s+KEY\b|\bREFERENCES\b", testo, re.IGNORECASE)
    assert "PRIMARY KEY (golden_id, dominio)" in testo
    assert (percorso / "0135_wikidata_merge_values.sql").is_file()


# ── --carica-schede / --annulla-schede (recupero orfani, Variante B) ─────

def _csv_schede(percorso: Path, righe, intestazione=None) -> Path:
    with percorso.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(intestazione or aziende_pdl._COLONNE_CARICA)
        w.writerows(righe)
    return percorso


def _righe_schede_esempio():
    f = aziende_pdl.FONTE
    return [
        ("ACME.COM", "pid1", "acme", "1990", "11-50", "london", "england",
         "GB", "united kingdom", "software", "linkedin.com/company/acme", f),
        ("beta.io", "pid2", "beta", "", "1-10", "", "", "", "", "", "", f),
    ]


class _CtxFinto:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _ConnCaricaFinta:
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
        self.transazioni += 1
        return _CtxFinto()


class _CurCaricaFinto:
    """SELECT dominio/fonte con due liste (prima/dopo); registra tutto il SQL."""

    def __init__(self, esistenti_prima, esistenti_dopo=None):
        self._liste = [list(esistenti_prima),
                       list(esistenti_prima if esistenti_dopo is None else esistenti_dopo)]
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        return self

    def fetchall(self):
        return self._liste.pop(0) if self._liste else []

    def executemany(self, sql, lotti):
        self.sql.append((sql, list(lotti)))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_carica_schede_csv_validato_normalizza_e_rifiuta(tmp_path):
    p = _csv_schede(tmp_path / "ok.csv", _righe_schede_esempio())
    schede = aziende_pdl._leggi_schede_csv(str(p))
    assert schede == [
        ("acme.com", "pid1", "acme", 1990, "11-50", "london", "england",
         "GB", "united kingdom", "software", "linkedin.com/company/acme"),
        ("beta.io", "pid2", "beta", None, "1-10", None, None, None, None,
         None, None),
    ]

    with pytest.raises(SystemExit, match="intestazione"):
        aziende_pdl._leggi_schede_csv(str(
            _csv_schede(tmp_path / "head.csv", [], intestazione=("dominio",))))
    with pytest.raises(SystemExit, match="fondata"):
        aziende_pdl._leggi_schede_csv(str(_csv_schede(
            tmp_path / "fondata.csv",
            [("x.com", "p", "n", "millenovantanove", "", "", "", "", "", "",
              "", aziende_pdl.FONTE)])))
    with pytest.raises(SystemExit, match="duplicato"):
        aziende_pdl._leggi_schede_csv(str(_csv_schede(
            tmp_path / "dup.csv",
            [("dup.com", "p1", "n", "", "", "", "", "", "", "", "",
              aziende_pdl.FONTE),
             ("dup.com", "p2", "n", "", "", "", "", "", "", "", "",
              aziende_pdl.FONTE)])))
    with pytest.raises(SystemExit, match="fonte inattesa"):
        aziende_pdl._leggi_schede_csv(str(_csv_schede(
            tmp_path / "fonte.csv",
            [("y.com", "p", "n", "", "", "", "", "", "", "", "", "altro")])))


def test_carica_schede_dry_run_readonly_e_conferma_transazione_unica(
        tmp_path, monkeypatch):
    p = _csv_schede(tmp_path / "schede.csv", _righe_schede_esempio())
    cur = _CurCaricaFinto(esistenti_prima=[], esistenti_dopo=[
        (d[0].lower(), aziende_pdl.MARCA_RECUPERO) for d in _righe_schede_esempio()])
    conn = _ConnCaricaFinta(cur)
    connessioni = []

    def _connect(dsn, **kw):
        connessioni.append(kw)
        return conn

    monkeypatch.setattr(aziende_pdl.psycopg, "connect", _connect)
    rep = aziende_pdl.carica_schede(str(p), "postgresql://127.0.0.1:1/mai_usato")
    assert rep["prima"]["da_inserire"] == 2
    assert rep["eseguito"] is None
    assert connessioni[0]["options"] == "-c default_transaction_read_only=on"
    assert not any(s.lstrip().upper().startswith("INSERT") for s, _ in cur.sql)
    assert conn.transazioni == 0
    assert (tmp_path / "schede.csv.report.json").is_file()

    cur2 = _CurCaricaFinto(esistenti_prima=[], esistenti_dopo=[
        (d[0].lower(), aziende_pdl.MARCA_RECUPERO) for d in _righe_schede_esempio()])
    conn2 = _ConnCaricaFinta(cur2)
    monkeypatch.setattr(aziende_pdl.psycopg, "connect",
                        lambda dsn, **kw: conn2)
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"pg_dump finto")
    rep2 = aziende_pdl.carica_schede(
        str(p), "postgresql://127.0.0.1:1/mai_usato",
        conferma=True, backup_file=str(backup))
    insert = [(s, par) for s, par in cur2.sql
              if s.lstrip().upper().startswith("INSERT")]
    assert len(insert) == 1
    assert "ON CONFLICT DO NOTHING" in insert[0][0]
    lotti = insert[0][1]
    assert len(lotti) == 2
    assert all(l["marcatore"] == aziende_pdl.MARCA_RECUPERO for l in lotti)
    assert all("fonte" not in l for l in lotti)
    assert conn2.transazioni == 1
    assert rep2["eseguito"] == {"inserite": 2}
    assert rep2["dopo"]["gia_marcate"] == 2
    assert rep2["dopo"]["da_inserire"] == 0


def test_carica_schede_idempotente_salta_marcate_e_presenti(tmp_path, monkeypatch):
    righe = _righe_schede_esempio() + [
        ("gamma.eu", "pid3", "gamma", "", "", "", "", "IT", "italy", "", "",
         aziende_pdl.FONTE)]
    p = _csv_schede(tmp_path / "schede.csv", righe)
    esistenti = [("acme.com", aziende_pdl.MARCA_RECUPERO),
                 ("beta.io", aziende_pdl.FONTE)]
    cur = _CurCaricaFinto(esistenti_prima=esistenti, esistenti_dopo=esistenti)
    conn = _ConnCaricaFinta(cur)
    monkeypatch.setattr(aziende_pdl.psycopg, "connect", lambda dsn, **kw: conn)
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"pg_dump finto")
    rep = aziende_pdl.carica_schede(
        str(p), "postgresql://127.0.0.1:1/mai_usato",
        conferma=True, backup_file=str(backup))
    assert rep["prima"] == {"righe_file": 3, "domini_file": 3,
                            "gia_marcate": 1, "gia_presenti_altro": 1,
                            "da_inserire": 1}
    insert = [(s, par) for s, par in cur.sql
              if s.lstrip().upper().startswith("INSERT")]
    assert len(insert[0][1]) == 1
    assert insert[0][1][0]["dominio"] == "gamma.eu"


def test_carica_schede_conferma_richiede_backup_prima_di_connettersi(
        tmp_path, monkeypatch):
    p = _csv_schede(tmp_path / "schede.csv", _righe_schede_esempio())
    monkeypatch.setattr(
        aziende_pdl.psycopg, "connect",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("connessione senza backup")))
    with pytest.raises(SystemExit, match="backup"):
        aziende_pdl.carica_schede(
            str(p), "postgresql://127.0.0.1:1/mai_usato", conferma=True)


def test_annulla_schede_cancella_solo_marcatore_in_transazione_unica(
        tmp_path, monkeypatch):
    cur = _CursoreFinto([(3,)])
    conn = _ConnFinta(cur)
    monkeypatch.setattr(aziende_pdl.psycopg, "connect", lambda *a, **k: conn)
    rep = aziende_pdl.annulla_schede("postgresql://127.0.0.1:1/mai_usato")
    assert rep["righe_prima"] == 3 and rep["eseguito"] is None
    assert not any(s.lstrip().upper().startswith("DELETE") for s, _ in cur.sql)
    assert conn.transazioni == 0

    cur2 = _CursoreFinto([(3,), (0,)])
    cur2.execute = _wrap_rowcount(cur2.execute, [3])
    conn2 = _ConnFinta(cur2)
    monkeypatch.setattr(aziende_pdl.psycopg, "connect", lambda *a, **k: conn2)
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"pg_dump finto")
    rep2 = aziende_pdl.annulla_schede(
        "postgresql://127.0.0.1:1/mai_usato", conferma=True,
        backup_file=str(backup))
    delete = [s for s, _ in cur2.sql if s.lstrip().upper().startswith("DELETE")]
    assert len(delete) == 1
    assert "DELETE FROM aziende_pdl WHERE fonte = %s" in delete[0]
    assert conn2.transazioni == 1
    assert rep2["eseguito"] == {"cancellate": 3}
    assert rep2["righe_dopo"] == 0


def test_specchio_ats_solo_per_golden_della_coppia_non_chi_condivide_dominio(
        tmp_path, monkeypatch):
    # anomalia 1 del report Variante B (14/12/2026): mirmigki.com, pinoyseo.ph,
    # generalist.world, caregiverjobsvictoria.ca — Golden «platform» con un
    # tenant aggregator che condivide il dominio con la coppia accettata di
    # un ALTRO Golden: il ripiego ats-mirror non deve valere per loro.
    gid_condiviso = stable_uuid("golden", "domain:condiviso.com")
    gate = [_riga_gate(gid_condiviso, "condiviso.com", "pdl-1", "Condiviso")]
    ats = [
        # tenant PLATFORM (aggregator, senza nome ne' LEI): entita' tenant:*,
        # condivide il dominio con la coppia accettata del Golden «company»
        _riga_ats("55555555-5555-4555-8555-555555555555", "plat", "condiviso.com",
                  None, source_type="aggregator", country="CY",
                  country_source="pdl (free dataset)"),
        # tenant DIRECT del dominio accettato, paese PDL e scheda senza paese:
        # per LUI il ripiego deve continuare a funzionare
        _riga_ats("66666666-6666-4666-8666-666666666666", "cond", "condiviso.com",
                  "Condiviso", country="CY", country_source="pdl (free dataset)"),
    ]
    pdl = [_riga_pdl("pdl-1", "condiviso.com", "Condiviso", paese=None,
                     paese_nome=None)]
    paths = _snapshot_paths(tmp_path / "snap", ats=ats, pdl=pdl, gate=gate)
    golden, _rep_out, _rep_py = _golden_entrambi(paths, tmp_path, monkeypatch)
    piattaforma = next(
        g for g in golden.values()
        if str(g["golden_id"]) != gid_condiviso and g["entity_kind"] == "platform")
    assert piattaforma["hq_country"] is None
    assert json.loads(piattaforma["lineage"]).get("hq_country") is None
    accettato = golden[gid_condiviso]
    assert accettato["hq_country"] == "CY"
    assert json.loads(accettato["lineage"])["hq_country"]["source"] == "pdl"
    assert json.loads(accettato["lineage"])["hq_country"]["source_record_id"] \
        .startswith("ats-mirror:")


def test_specchio_company_domains_solo_se_coppia_accettata(tmp_path, monkeypatch):
    # anomalia 2 del report Variante B (14/12/2026): 10 hq_country di
    # company_domains con fonte NON PDL (certificati/indeed_radar/wikidata)
    # soppressi da una scheda PDL scartata. La soppressione deve colpire solo
    # i valori di origine PDL: coppia accettata (il paese arriva dal claim
    # 'pdl') oppure backfill PDL vero.
    ats = [
        _riga_ats(CID_ACME, "scarto", "scarto.com", "Scarto"),
        _riga_ats("77777777-7777-4777-8777-777777777777", "ok", "ok.com", "Ok"),
    ]
    pdl = [
        # scheda SCARTATA (non nel cancello) con paese == company_domains:
        # prima del fix il paese GB vero spariva
        _riga_pdl("pdl-scarto", "scarto.com", "Scarto", paese="GB",
                  paese_nome="united kingdom"),
        # scheda ACCETTATA con paese == company_domains: il mirror resta
        # soppresso, il paese arriva dal claim 'pdl'
        _riga_pdl("pdl-ok", "ok.com", "Ok", paese="FR", paese_nome="france"),
    ]
    domini = [
        ("88888888-8888-4888-8888-888888888881", "scarto.com", "Scarto Ltd",
         "GB", None, "certificati", None, None),
        ("88888888-8888-4888-8888-888888888882", "ok.com", "Ok SARL",
         "FR", None, "indeed_radar", None, None),
    ]
    gid_ok = stable_uuid("golden", "domain:ok.com")
    gate = [_riga_gate(gid_ok, "ok.com", "pdl-ok", "Ok")]
    paths = _snapshot_paths(tmp_path / "snap", ats=ats, pdl=pdl, domini=domini,
                            gate=gate)
    golden, _, _ = _golden_entrambi(paths, tmp_path, monkeypatch)
    scarto = next(g for g in golden.values()
                  if g["primary_domain"] == "scarto.com")
    assert scarto["hq_country"] == "GB"
    assert json.loads(scarto["lineage"])["hq_country"]["source"] == "company_domains"
    ok = golden[gid_ok]
    assert ok["hq_country"] == "FR"
    assert json.loads(ok["lineage"])["hq_country"]["source"] == "pdl"
    assert json.loads(ok["lineage"])["hq_country"]["evidence"]["merge"] == "pdl:merge"
