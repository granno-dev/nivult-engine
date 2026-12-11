"""Banco Wikidata merge (12/12/2026): match LEI/dominio + 5 guardie GLEIF
ereditate + guardie specifiche (item_non_azienda, sito_condiviso) + policy
lei_non_coincide.

Senza DB e senza rete. Un test per guardia: ogni test costruisce un
candidato che la guardia DEVE respingere col motivo atteso — se la guardia
venisse rimossa dal percorso Wikidata il candidato risulterebbe 'accettato'
e il test cadrebbe. Piu': parità sulle funzioni condivise con GLEIF/PDL,
ordine delle guardie, precedenza LEI su dominio, conflitto N:1 su entrambe
le chiavi, e il dry-run end-to-end (come la prova a secco).
"""
from __future__ import annotations

import csv
import json
import socket
from pathlib import Path

import duckdb
import pytest

from nivult.ats import gleif_merge, pdl_merge, wikidata_merge
from nivult.ats.company_resolution import normalize_lei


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


LEI_GOLDEN = valid_lei("ABCDEFGHIJKLMNOPQR")
LEI_ITEM_DIVERSO = valid_lei("ZYXWVUTSRQPONMLKJI")

GOLDEN_COLS = (
    "golden_id", "canonical_key", "entity_kind", "trade_name", "legal_name",
    "primary_domain", "hq_country", "hq_region", "hq_city", "lei",
    "registry_country", "registry_id", "founded_date", "industry",
    "size_range", "linkedin_url",
)
CANDIDATI_COLS = (
    "qid", "lei", "sito", "nome", "p31", "settore", "dipendenti", "fondata",
    "paese", "capogruppo", "isin", "linkedin", "sede", "descrizione",
    "provenienza",
)


def _scrivi_csv(percorso: Path, colonne: tuple[str, ...], righe: list[tuple]) -> None:
    with percorso.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(colonne)
        w.writerows(righe)


def _golden(gid: str, dominio: str, trade: str | None = None,
            paese: str | None = "IT", lei: str | None = None,
            reg: tuple[str | None, str | None] = (None, None),
            kind: str = "company") -> tuple:
    rc, ri = reg
    return (gid, f"domain:{dominio}", kind, trade, trade, dominio, paese,
            None, None, lei, rc, ri, None, None, None, None)


def _wd(qid: str, sito: str | None = None, nome: str = "Acme",
        lei: str | None = None, p31: str = "Q783794",
        paese: str | None = "IT") -> tuple:
    return (qid, lei, sito, nome, p31, None, None, None,
            paese, None, None, None, None, None, "test")


@pytest.fixture
def con_banco(tmp_path):
    """DuckDB con le tabelle dello staging caricate da fixture sintetiche."""
    snap = tmp_path / "snapshot"
    snap.mkdir()

    def prepara(golden: list[tuple], candidati: list[tuple],
                membri: list[tuple] | None = None) -> duckdb.DuckDBPyConnection:
        _scrivi_csv(snap / "golden.csv", GOLDEN_COLS, golden)
        _scrivi_csv(snap / "wikidata_candidates.csv", CANDIDATI_COLS, candidati)
        _scrivi_csv(snap / "domini_membri.csv", ("golden_id", "dominio"),
                    membri or [])
        con = wikidata_merge._apri_duckdb(tmp_path)
        con.execute("CREATE OR REPLACE TABLE golden_snapshot AS "
                    f"SELECT * FROM read_csv('{snap / 'golden.csv'}', header=true, all_varchar=true)")
        con.execute("CREATE OR REPLACE TABLE wikidata_candidates AS "
                    f"SELECT * FROM read_csv('{snap / 'wikidata_candidates.csv'}', header=true, all_varchar=true)")
        con.execute("CREATE OR REPLACE TABLE domini_membri AS "
                    f"SELECT * FROM read_csv('{snap / 'domini_membri.csv'}', header=true, all_varchar=true)")
        return con

    return prepara


def _esiti(con: duckdb.DuckDBPyConnection) -> dict[str, tuple[str, str | None]]:
    wikidata_merge.esegui_match(con)
    return {f"{g}/{q}": (stato, motivo) for g, q, stato, motivo in con.execute(
        "SELECT golden_id, qid, status, motivo FROM wikidata_match_candidates"
    ).fetchall()}


def test_match_lei_esatto_accettato(con_banco):
    # la chiave 1 (P1278 == LEI) e' identita' certa: nessuna guardia QC
    con = con_banco(
        [_golden("g-lei", "acciona.com", trade="Acciona", paese="ES",
                 lei=LEI_GOLDEN)],
        [_wd("Q-acc", lei=LEI_GOLDEN)])
    assert _esiti(con)["g-lei/Q-acc"] == ("accettato", None)
    con.close()


def test_match_dominio_accettato(con_banco):
    con = con_banco(
        [_golden("g-acme", "acme.com", trade="Acme Srl")],
        [_wd("Q1", sito="https://acme.com")])
    assert _esiti(con)["g-acme/Q1"] == ("accettato", None)
    con.close()


def test_chiave_lei_vince_su_dominio(con_banco):
    # stessa coppia trovata da entrambe le chiavi: resta la riga 'lei'
    con = con_banco(
        [_golden("g1", "acme.com", trade="Acme Srl", lei=LEI_GOLDEN)],
        [_wd("Q1", sito="https://acme.com", lei=LEI_GOLDEN)])
    esiti = _esiti(con)
    assert esiti["g1/Q1"] == ("accettato", None)
    assert con.execute(
        "SELECT chiave FROM wikidata_match_candidates"
    ).fetchone()[0] == "lei"
    con.close()


def test_policy_lei_non_coincide(con_banco):
    # il dominio combacia ma il P1278 dell'item e' un LEI DIVERSO da quello
    # del Golden: il dominio non sposta la firma di registro
    con = con_banco(
        [_golden("g1", "diverso.com", trade="Diverso", lei=LEI_GOLDEN)],
        [_wd("Q1", sito="https://diverso.com", nome="Diverso",
             lei=LEI_ITEM_DIVERSO)])
    assert _esiti(con)["g1/Q1"] == ("scartato", "lei_non_coincide")
    con.close()


def test_guardia_item_non_azienda(con_banco):
    # Q5 = umano: un item «persona» con dominio che combacia non e' un match
    con = con_banco(
        [_golden("g-qc", "queen.com", trade="Queen", paese="GB")],
        [_wd("Q2", sito="https://queen.com", nome="Freddie Mercury",
             p31="Q5", paese="GB")])
    assert _esiti(con)["g-qc/Q2"] == ("scartato", "item_non_azienda")
    con.close()


def test_guardia_item_non_azienda_software(con_banco):
    # Q7397 = software: i prodotti non sono imprese
    assert wikidata_merge.item_non_azienda("Q7397") is True
    assert wikidata_merge.item_non_azienda("Q783794") is False
    assert wikidata_merge.item_non_azienda("Q783794;Q270791") is False
    assert wikidata_merge.item_non_azienda(None) is False


def test_guardia_sito_condiviso_social(con_banco):
    # il «sito ufficiale» dell'item e' social/piattaforma: non prova identita'
    con = con_banco(
        [_golden("g-li", "linkedin.com", trade="Acme Srl")],
        [_wd("Q3", sito="https://www.linkedin.com/company/acme")])
    assert _esiti(con)["g-li/Q3"] == ("scartato", "sito_condiviso")
    con.close()


def test_guardia_sito_condiviso_hosted_ats(con_banco):
    # hosted ATS: domain_guard respinge myworkdayjobs.com; l'host di
    # riserva aggancia, la guardia scarta con motivo (niente invisibili)
    con = con_banco(
        [_golden("g-wdj", "acme.myworkdayjobs.com", trade="Acme", paese="US")],
        [_wd("Q3", sito="https://acme.myworkdayjobs.com/en-US/job",
             paese="US")])
    assert _esiti(con)["g-wdj/Q3"] == ("scartato", "sito_condiviso")
    con.close()


def test_guardia_golden_gia_registrato(con_banco):
    # identificato di registro + nome item diverso: il dominio da solo non basta
    con = con_banco(
        [_golden("g-reg", "alpha.com", trade="Beta Srl",
                 reg=("IT", "123456"))],
        [_wd("Q1", sito="https://alpha.com", nome="Gamma Spa")])
    assert _esiti(con)["g-reg/Q1"] == ("scartato", "golden_gia_registrato")
    con.close()

    # ...ma se il nome item combacia (e il dominio lo corrobora), confermato
    con = con_banco(
        [_golden("g-reg2", "beta.com", trade="Beta Srl",
                 reg=("IT", "123456"))],
        [_wd("Q1", sito="https://beta.com", nome="Beta")])
    assert _esiti(con)["g-reg2/Q1"] == ("accettato", None)
    con.close()


def test_guardia_paese_non_coincide(con_banco):
    con = con_banco(
        [_golden("g-us", "acme.com", trade="Acme Inc", paese="US")],
        [_wd("Q1", sito="https://acme.com", nome="Acme", paese="IT")])
    assert _esiti(con)["g-us/Q1"] == ("scartato", "paese_non_coincide")
    con.close()

    # Golden senza paese: ammesso (come PDL: niente disaccordo dimostrabile),
    # marcato in evidence
    con = con_banco(
        [_golden("g-nopaese", "acme.com", trade="Acme", paese=None)],
        [_wd("Q1", sito="https://acme.com", nome="Acme", paese="IT")])
    assert _esiti(con)["g-nopaese/Q1"] == ("accettato", None)
    con.close()


def test_guardia_entita_non_ordinaria(con_banco):
    con = con_banco(
        [_golden("g-gov", "xyz.gov", trade="Xyz", paese="US")],
        [_wd("Q1", sito="https://xyz.gov", nome="Xyz", paese="US")])
    assert _esiti(con)["g-gov/Q1"] == ("scartato", "entita_non_ordinaria")
    con.close()

    # anche via dominio membro del Golden, non solo primary_domain
    con = con_banco(
        [_golden("g-mem", "clean.com", trade="Clean", paese="US")],
        [_wd("Q1", sito="https://clean.com", nome="Clean", paese="US")],
        membri=[("g-mem", "abc.gov")])
    assert _esiti(con)["g-mem/Q1"] == ("scartato", "entita_non_ordinaria")
    con.close()


def test_guardia_dominio_non_corrobora(con_banco):
    # il caso QC di gleif: «Connect» su mheducation.com non e' corroborato
    con = con_banco(
        [_golden("g-conn", "mheducation.com", trade="McGraw Hill", paese="US")],
        [_wd("Q1", sito="https://mheducation.com", nome="Connect", paese="US")])
    assert _esiti(con)["g-conn/Q1"] == ("scartato", "dominio_non_corrobora")
    con.close()


def test_guardia_nome_attuale_non_corrobora(con_banco):
    # societa' rinominata: il dominio corrobora il vecchio nome dell'item,
    # ma il Golden oggi si chiama diversamente -> il nome item non e' conferma
    con = con_banco(
        [_golden("g-rin", "alpha.com", trade="Gamma Systems", paese="US")],
        [_wd("Q1", sito="https://alpha.com", nome="Alpha Industries",
             paese="US")])
    assert _esiti(con)["g-rin/Q1"] == ("scartato", "nome_attuale_non_corrobora")
    con.close()


def test_ordine_guardie_primo_scatto(con_banco):
    # viola paese E nome attuale: vince la prima nella catena (paese)
    con = con_banco(
        [_golden("g-ord", "alpha.com", trade="Gamma Systems", paese="US")],
        [_wd("Q1", sito="https://alpha.com", nome="Alpha Industries",
             paese="IT")])
    assert _esiti(con)["g-ord/Q1"] == ("scartato", "paese_non_coincide")
    con.close()


def test_conflitto_n1_dominio_su_piu_golden(con_banco):
    con = con_banco(
        [_golden("g1", "shared.com", trade="Shared One"),
         _golden("g2", "shared.com", trade="Shared Two")],
        [_wd("Q1", sito="https://shared.com")])
    esiti = _esiti(con)
    assert esiti["g1/Q1"] == ("conflitto_n1", "dominio_su_piu_golden")
    assert esiti["g2/Q1"] == ("conflitto_n1", "dominio_su_piu_golden")
    con.close()


def test_conflitto_n1_lei_su_piu_golden(con_banco):
    # lo stesso P1278 aggancia due Golden: identita' ambigua, mai un match
    con = con_banco(
        [_golden("g1", "uno.com", trade="Uno Spa", lei=LEI_GOLDEN),
         _golden("g2", "due.com", trade="Due Spa", lei=LEI_GOLDEN)],
        [_wd("Q1", lei=LEI_GOLDEN)])
    esiti = _esiti(con)
    assert esiti["g1/Q1"] == ("conflitto_n1", "lei_su_piu_golden")
    assert esiti["g2/Q1"] == ("conflitto_n1", "lei_su_piu_golden")
    con.close()


def test_nome_mai_chiave_di_match(con_banco):
    # nome identico ma NE LEI NE dominio: nessuna riga di match
    con = con_banco(
        [_golden("g1", "acme.com", trade="Totally Different Ltd")],
        [_wd("Q1", nome="Totally Different Ltd")])
    assert _esiti(con) == {}
    con.close()


def test_gleif_pdl_parita_funzioni_condivise():
    # le guardie Wikidata usano le funzioni GLEIF/PDL, non copie: superficie
    # d'import invariata (gleif_merge e pdl_merge non sono toccati dal ramo)
    assert wikidata_merge.gleif_merge is gleif_merge
    assert wikidata_merge.pdl_merge is pdl_merge
    assert hasattr(gleif_merge, "guardie_qualita_nome")
    assert hasattr(gleif_merge, "dominio_corrobora_nome")
    assert hasattr(pdl_merge, "dominio_piattaforma")
    assert "bank" in gleif_merge.TOKEN_GENERICI_NOME
    assert pdl_merge.dominio_piattaforma("bank.in") is True
    assert wikidata_merge.sito_condiviso("https://www.linkedin.com/company/x") is True
    assert wikidata_merge.sito_condiviso("https://acme.com") is False
    assert (wikidata_merge.P31_ESCLUSI_NON_AZIENDA &
            {"Q5", "Q4167410", "Q431289", "Q7889", "Q7397", "Q2221906"})


def test_denylist_condivisa_con_pdl():
    # la guardia sito_condiviso e' la stessa denylist PDL (stessa base del
    # 09/12 + bank.in/hourly.io): niente liste duplicate
    assert "join.com" in pdl_merge.DENYLIST_PIATTAFORME_PDL
    assert wikidata_merge.sito_condiviso("join.com") is True
    assert wikidata_merge.sito_condiviso("bank.in") is True


def test_lei_normalizzato_mod97(con_banco):
    # LEI con checksum invalido = LEI assente (normalize_lei di
    # company_resolution): il match per LEI non parte, il dominio resta
    con = con_banco(
        [_golden("g1", "acme.com", trade="Acme Srl", lei="815600B7FD80E48C1897")],
        [_wd("Q1", sito="https://acme.com", nome="Acme", lei="NOT-A-LEI")])
    esiti = _esiti(con)
    assert esiti["g1/Q1"] == ("accettato", None)
    assert normalize_lei("NOT-A-LEI") is None
    con.close()


def test_end_to_end_dry_run(con_banco, tmp_path):
    # fixture -> match -> report -> esporta -> applica dry-run: nessun DB,
    # unici file scritti nel workdir (come la prova a secco)
    con = con_banco(
        [_golden("g-acme", "acme.com", trade="Acme Srl"),
         _golden("g-conn", "mheducation.com", trade="McGraw Hill", paese="US"),
         _golden("g-lei", "acciona.com", trade="Acciona", paese="ES",
                 lei=LEI_GOLDEN)],
        [_wd("Q1", sito="https://acme.com", nome="Acme"),
         _wd("Q2", sito="https://mheducation.com", nome="Connect", paese="US"),
         _wd("Q3", lei=LEI_GOLDEN, nome="Acciona", paese="ES")])
    wikidata_merge.esegui_match(con)
    con.close()
    risultato = wikidata_merge.report(tmp_path)
    assert (tmp_path / "report-wikidata.md").is_file()
    assert (tmp_path / "report-wikidata.json").is_file()
    assert risultato["copertura"]["match"] == 2  # g-acme + g-lei
    assert risultato["copertura"]["per_lei"] == 1
    assert any(c["strato"].startswith("C-escluso") for c in risultato["campione"])
    meta = wikidata_merge.esporta_accettati(tmp_path)
    assert meta["righe"] == 2
    dry = wikidata_merge.applica(tmp_path, "postgresql://127.0.0.1:1/inesistente")
    assert dry["conferma"] is False and dry["da_scrivere"] == {"candidati": 2}
    assert dry["scritti"] is None
    assert (tmp_path / "applica-wikidata-dryrun.json").is_file()
    righe = [json.loads(x) for x in
             (tmp_path / wikidata_merge.EXPORT_NOME).read_text().splitlines()]
    assert {r["qid"] for r in righe} == {"Q1", "Q3"}
    assert all(r["provenienza"]["fonte"] == wikidata_merge.FONTE for r in righe)
    assert next(r for r in righe if r["qid"] == "Q3")["chiave"] == "lei"
