"""Banco Wikidata merge (12/12/2026): match LEI/dominio + 5 guardie GLEIF
ereditate + guardie specifiche (item_impresa positiva, sito_condiviso) + policy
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
    "qid", "lei", "sito", "nome", "p31", "settore", "dipendenti",
    "dipendenti_anno", "fondata", "paese", "capogruppo", "isin", "linkedin",
    "sede", "descrizione", "provenienza", "p31_label", "impresa_collegata",
    "via_collegato", "paese_sede",
)


@pytest.fixture(autouse=True)
def _reset_classe_impresa():
    # la chiusura P31 e' globale di modulo: ogni test parte da quella vuota
    # (tabelle dirette) e la lascia vuota (nessuna fuga fra test)
    wikidata_merge.imposta_classe_impresa(None)
    yield
    wikidata_merge.imposta_classe_impresa(None)


@pytest.fixture(autouse=True)
def _no_scelte_file(monkeypatch):
    """I test sintetici non usano il file reale delle scelte manuali (i suoi
    Golden non esistono nei dati finti e la validazione e' fail-closed)."""
    monkeypatch.setattr(wikidata_merge, "carica_scelte", lambda *a, **k: {})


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
        paese: str | None = "IT", impresa_collegata: str | None = None,
        dipendenti_anno: str | None = None, fondata: str | None = None,
        via_collegato: str | None = None) -> tuple:
    return (qid, lei, sito, nome, p31, None, None, dipendenti_anno, fondata,
            paese, None, None, None, None, None, "test", None,
            impresa_collegata, via_collegato, None)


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


def test_guardia_item_non_impresa(con_banco):
    # Q5 = umano: un item «persona» con dominio che combacia non e' un match
    con = con_banco(
        [_golden("g-qc", "queen.com", trade="Queen", paese="GB")],
        [_wd("Q2", sito="https://queen.com", nome="Freddie Mercury",
             p31="Q5", paese="GB")])
    assert _esiti(con)["g-qc/Q2"] == ("scartato", "item_non_impresa")
    con.close()


def test_guardia_item_non_impresa_software():
    # Q7397 = software: i prodotti non sono imprese (la vecchia denylist
    # resta dentro le esclusioni esplicite)
    assert wikidata_merge.item_impresa("Q7397") is False
    assert wikidata_merge.item_impresa("Q5") is False
    assert wikidata_merge.item_impresa("Q4167410") is False
    assert wikidata_merge.item_impresa("Q431289") is False
    assert wikidata_merge.item_impresa("Q7889") is False
    assert wikidata_merge.item_impresa("Q2221906") is False
    # le ancore passano alla distanza 0
    assert wikidata_merge.item_impresa("Q783794") is True
    assert wikidata_merge.item_impresa("Q4830453") is True
    assert wikidata_merge.item_impresa("Q6881511") is True
    # i rami mirati passano (university subordinata a entita_non_ordinaria)
    assert wikidata_merge.item_impresa("Q163740") is True
    assert wikidata_merge.item_impresa("Q79913") is True
    assert wikidata_merge.item_impresa("Q16917") is True
    assert wikidata_merge.item_impresa("Q3918") is True


def test_guardia_item_impresa_esclusioni_esplicite():
    # WWNC del NO-GO: radio station NON passa, anche se la sua chiusura
    # tocca Q43229 (che NON e' ancora) — e le esclusioni esplicite (tab. 3b)
    # vincono sempre, anche discendendo da un'ancora (decisione Giuseppe)
    assert wikidata_merge.item_impresa("Q14350") is False
    assert wikidata_merge.item_impresa("Q1616075") is False
    assert wikidata_merge.item_impresa("Q2001305") is False
    assert wikidata_merge.item_impresa("Q15265344") is False
    assert wikidata_merge.item_impresa("Q327333") is False
    assert wikidata_merge.item_impresa("Q12973014") is False
    assert wikidata_merge.item_impresa("Q11032") is False
    assert wikidata_merge.item_impresa("Q41298") is False
    # esclusione in chiusura verso un'ANCORA: una classe ESCLUSA non passa
    # anche se la sua chiusura tocca company
    wikidata_merge.imposta_classe_impresa(
        {"Q14350": {"Q14350", "Q43229"},
         "Q11032": {"Q11032", "Q43229", "Q783794"}})
    assert wikidata_merge.item_impresa("Q14350") is False
    assert wikidata_merge.item_impresa("Q11032") is False


def test_guardia_item_impresa_veto_diretto_vs_chiusura():
    # la vecchia denylist (tab. 3a) vale sulla P31 DIRETTA, non in chiusura:
    # hospital Q16917 e' un RAMO AMMESSO e la sua chiusura reale tocca
    # Q2221906 (medical facility -> facility -> luogo geografico): deve
    # PASSARE (bug trovato col campione D del 12/12: 52 classi veto-spurie).
    # Stesso per le classi software (web application -> software Q7397)
    # quando l'item e' l'impresa, e per car brand -> brand Q431289 quando
    # c'e' anche una classe impresa (Deutz AG: enterprise + tractor brand)
    wikidata_merge.imposta_classe_impresa(
        {"Q16917": {"Q16917", "Q4260475", "Q13226383", "Q2221906"},
         "Q189210": {"Q189210", "Q7397"},
         "Q98579904": {"Q98579904", "Q431289"},
         "Q786820": {"Q786820", "Q13235160", "Q783794"},
         "Q658255": {"Q658255", "Q783794"}})
    assert wikidata_merge.item_impresa("Q16917") is True       # hospital
    assert wikidata_merge.item_impresa("Q786820;Q658255") is True   # Polestar
    assert wikidata_merge.item_impresa("Q6881511;Q98579904") is True  # Deutz
    # il veto DIRETTO resta: l'item dichiarato marchio/luogo/software/persona
    assert wikidata_merge.item_impresa("Q431289") is False
    assert wikidata_merge.item_impresa("Q2221906") is False
    assert wikidata_merge.item_impresa("Q16917;Q2221906") is False
    # central bank: discende DA government agency e da business — le
    # esclusioni in chiusura vincono sull'ancora (conseguenza misurata e
    # accettata della decisione: Bank of France esclusa)
    wikidata_merge.imposta_classe_impresa(
        {"Q66344": {"Q66344", "Q327333", "Q4830453"}})
    assert wikidata_merge.item_impresa("Q66344") is False


def test_guardia_item_impresa_chiusura_p279():
    # la guardia e' positiva: una sottoclasse (via P279, chiusura cachata)
    # di un'ancora passa; una sottoclasse di organization Q43229 NO —
    # e' il motivo per cui Q43229 non e' un'ancora (NO-GO WWNC)
    wikidata_merge.imposta_classe_impresa(
        {"Q270791": {"Q270791", "Q783794"},      # public company -> company
         "Q48264": {"Q48264", "Q43229"},         # (es.) sottoclasse di org
         "Q15265344": {"Q15265344", "Q43229"}})  # broadcast station -> org
    assert wikidata_merge.item_impresa("Q270791") is True
    assert wikidata_merge.item_impresa("Q48264") is False
    assert wikidata_merge.item_impresa("Q15265344") is False


def test_guardia_item_senza_p31_escluso_sul_dominio(con_banco):
    # item SENZA P31 = escluso sulla chiave dominio (requisito positivo)
    con = con_banco(
        [_golden("g1", "acme.com", trade="Acme Srl")],
        [_wd("Q1", sito="https://acme.com", p31=None)])
    assert _esiti(con)["g1/Q1"] == ("scartato", "item_non_impresa")
    con.close()


def test_controllo_negativo_lei(con_banco):
    # sulla chiave LEI il controllo e' solo negativo: si respinge l'item
    # che NON e' un'impresa affatto (persona/luogo/opera/prodotto SOLI) —
    # le aziende con classi extra (Husqvarna: enterprise+brand; Zuora:
    # business+software) restano accettate: identita' certa del LEI
    assert wikidata_merge.item_non_impresa_lei("Q5") is True
    assert wikidata_merge.item_non_impresa_lei("Q2221906") is True
    assert wikidata_merge.item_non_impresa_lei("Q431289") is True
    assert wikidata_merge.item_non_impresa_lei("Q783794") is False
    assert wikidata_merge.item_non_impresa_lei("Q14350") is False  # no chiusura
    assert wikidata_merge.item_non_impresa_lei(None) is False
    # caso reale 12/12: item impresa che porta ANCHE una classe esclusa
    wikidata_merge.imposta_classe_impresa(
        {"Q6881511": {"Q6881511", "Q783794"}})
    assert wikidata_merge.item_non_impresa_lei("Q6881511;Q431289;Q4830453") is False
    wikidata_merge.imposta_classe_impresa(None)
    con = con_banco(
        [_golden("g1", "acme.com", trade="Acme Srl", lei=LEI_GOLDEN)],
        [_wd("Q1", lei=LEI_GOLDEN)])
    assert _esiti(con)["g1/Q1"] == ("accettato", None)
    con.close()


def test_guardia_caso_figma_prodotto_escluso(con_banco):
    # Figma del NO-GO: le classi del PRODOTTO (website/web application/
    # vector graphics editor/distributed collaboration software/prototype
    # software) non toccano nessuna ancora -> escluso sulla chiave dominio,
    # con via_item_collegato che propone l'item-impresa nella evidence
    p31_figma = "Q35127;Q1155404;Q189210;Q105557478;Q105558035"
    assert wikidata_merge.item_impresa(p31_figma) is False
    con = con_banco(
        [_golden("g-figma", "figma.com", trade="Figma", paese="US")],
        [_wd("Q96186334", sito="https://figma.com", nome="Figma",
             p31=p31_figma, paese="US", impresa_collegata="Q138548226")])
    esiti = _esiti(con)
    assert esiti["g-figma/Q96186334"] == ("scartato", "item_non_impresa")
    ev = con.execute(
        "SELECT json_extract_string(evidence, '$.guardie.via_item_collegato') "
        "FROM wikidata_match_candidates WHERE qid='Q96186334'").fetchone()[0]
    assert ev == "Q138548226"
    con.close()


def test_risolvi_classe_impresa_via_item_collegato():
    # risoluzione offline: chiusura P31 da entita'/ausiliarie in cache,
    # item-prodotto con P178 verso item-impresa con lo stesso dominio
    candidati = [
        {"qid": "Q96186334", "sito": "https://figma.com",
         "p31": "Q35127;Q189210"},
        {"qid": "Q1", "sito": "https://acme.com", "p31": "Q783794"},
    ]
    entita = {
        "Q96186334": {"claims": {
            "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q35127"}}}},
                    {"mainsnak": {"datavalue": {"value": {"id": "Q189210"}}}}],
            "P178": [{"mainsnak": {"datavalue": {"value": {"id": "Q138548226"}}}}]}},
        "Q138548226": {"claims": {
            "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q4830453"}}}}],
            "P856": [{"mainsnak": {"datavalue": {"value": "https://figma.com"}}}]}},
    }
    ausiliarie = {
        "Q35127": {"claims": {"P279": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q466825"}}}}]}},
        "Q189210": {"claims": {"P279": [
            {"mainsnak": {"datavalue": {"value": {"id": "Q7397"}}}}]}},
        "Q466825": {"claims": {}},
    }
    chiusura, collegati = wikidata_merge.risolvi_classe_impresa(
        candidati, entita, ausiliarie)
    assert chiusura["Q35127"] >= {"Q35127", "Q466825"}
    assert chiusura["Q189210"] >= {"Q189210", "Q7397"}
    # il prodotto non e' impresa neanche via chiusura, l'azienda linkata si
    assert wikidata_merge.item_impresa("Q35127;Q189210") is False
    assert wikidata_merge.item_impresa("Q4830453") is True
    # dimostrato: P178 -> impresa con lo stesso eTLD+1
    assert collegati == {"Q96186334": "Q138548226"}


def test_risolvi_via_item_collegato_domini_diversi_non_prova():
    # link verso un'impresa il cui P856 ha eTLD+1 DIVERSO: non dimostrabile
    candidati = [{"qid": "Q9", "sito": "https://udio.com", "p31": "Q189210"}]
    entita = {"Q9": {"claims": {
        "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q189210"}}}}],
        "P749": [{"mainsnak": {"datavalue": {"value": {"id": "Q10"}}}}]}}}
    _, collegati = wikidata_merge.risolvi_classe_impresa(candidati, entita, {})
    assert collegati == {}


def test_news_aggregator_ponte_service_provider_non_impresa(con_banco):
    # NewsBreak: Q128164716 (news aggregator) arriva a enterprise SOLO via
    # aggregator -> service provider -> enterprise: NON deve passare.
    # Q133869882 (website;mobile app;technology company) ha technology company
    # -> enterprise diretto: e' l'item-impresa che vince sullo stesso Golden.
    # Le scuole (educational institution -> service provider -> enterprise)
    # NON devono essere danneggiate dal blocco del ponte.
    def q(qid):
        return _st(value={"entity-type": "item", "id": qid})

    entita = {
        "Q128164716": {"claims": {"P31": [q("Q498267")],
                                  "P856": [_st(value="https://www.newsbreak.com/")]}},
        "Q133869882": {"claims": {"P31": [q("Q35127"), q("Q620615"), q("Q18388277")],
                                   "P856": [_st(value="https://www.newsbreak.com/")]}},
    }
    ausiliarie = {
        "Q498267": {"claims": {"P279": [q("Q393351"), q("Q166142")]}},
        "Q393351": {"claims": {"P279": [q("Q2169973")]}},
        "Q2169973": {"claims": {"P279": [q("Q6881511")]}},
        "Q166142": {"claims": {"P279": [q("Q7397")]}},
        "Q35127": {"claims": {"P279": [q("Q7397")]}},
        "Q620615": {"claims": {"P279": [q("Q166142")]}},
        "Q18388277": {"claims": {"P279": [q("Q6881511")]}},
        "Q2385804": {"claims": {"P279": [q("Q2169973")]}},
    }
    entita["Q_school"] = {"claims": {"P31": [q("Q2385804")]}}
    candidati = [wikidata_merge.arricchisci_candidato(
        wikidata_merge.candidato_da_entita(k, v), {**ausiliarie, **entita})
        for k, v in entita.items()]
    chiusura, _ = wikidata_merge.risolvi_classe_impresa(
        candidati, entita, ausiliarie)
    assert "Q6881511" not in chiusura["Q498267"]
    assert wikidata_merge.item_impresa("Q498267") is False
    assert wikidata_merge.item_impresa("Q35127;Q620615") is False
    assert wikidata_merge.item_impresa("Q35127;Q620615;Q18388277") is True
    # scuole/istituti via service provider restano ammesse
    assert "Q6881511" in chiusura["Q2385804"]
    assert wikidata_merge.item_impresa("Q2385804") is True

    con = con_banco(
        [_golden("g-nb", "newsbreak.com", trade="Newsbreak", paese="US")],
        [_wd("Q128164716", sito="https://www.newsbreak.com/", nome="NewsBreak",
             p31="Q498267", paese=None),
         _wd("Q133869882", sito="https://www.newsbreak.com/", nome="NewsBreak",
             p31="Q35127;Q620615;Q18388277", paese="US")])
    esiti = _esiti(con)
    assert esiti["g-nb/Q128164716"] == ("scartato", "item_non_impresa")
    assert esiti["g-nb/Q133869882"] == ("accettato", None)
    con.close()


def _catalogo_stoxx(paese_impresa="Q39", nome_impresa="Stoxx Limited"):
    def q(qid):
        return _st(value={"entity-type": "item", "id": qid})

    entita = {
        "Q981010": {
            "labels": {"en": {"value": "EURO STOXX 50"}},
            "claims": {
                "P31": [q("Q223371"), q("Q135236673")],
                "P1278": [_st(value="529900G27B01O3PYWN37")],
                "P856": [_st(value="https://www.stoxx.com/index-details?symbol=sx5e")],
                "P127": [q("Q681317")],
                "P137": [q("Q681317")],
                "P17": [q("Q183")],
                "P571": [_st(value={"time": "+1998-02-26T00:00:00Z", "precision": 11})],
            },
        },
        "Q681317": {
            "labels": {"en": {"value": nome_impresa}},
            "claims": {
                "P31": [q("Q4830453"), q("Q11691")],
                "P856": [_st(value="https://www.stoxx.com/")],
                "P17": [q(paese_impresa)],
                "P571": [_st(value={"time": "+1997-00-00T00:00:00Z", "precision": 9})],
            },
        },
    }
    ausiliarie = {
        "Q39": {"labels": {"en": {"value": "Switzerland"}},
                "claims": {"P297": [_st(value="CH")]}},
        "Q183": {"labels": {"en": {"value": "Germany"}},
                 "claims": {"P297": [_st(value="DE")]}},
        "Q223371": {"labels": {"en": {"value": "stock market index"}},
                    "claims": {"P279": [q("Q1167393")]}},
        "Q1167393": {"labels": {"en": {"value": "economic indicator"}},
                     "claims": {"P279": [q("Q25351891")]}},
        "Q25351891": {"labels": {"en": {"value": "business service"}},
                      "claims": {"P279": [q("Q7406919")]}},
        "Q7406919": {"labels": {"en": {"value": "service"}}, "claims": {}},
        "Q135236673": {"labels": {"en": {"value": "Pentacontad"}}, "claims": {}},
        "Q11691": {"labels": {"en": {"value": "stock exchange"}},
                   "claims": {"P279": [q("Q4830453")]}},
        "Q4830453": {"labels": {"en": {"value": "business"}}, "claims": {}},
    }
    return entita, ausiliarie


def test_euro_stoxx_50_indice_scartato_impresa_collegata_autonoma(tmp_path):
    # Caso reale 13/12: Q981010 (indice EURO STOXX 50) porta il LEI di STOXX AG
    # e vinceva sulla chiave LEI scrivendo paese=DE e fondata=1998 dell'INDICE.
    # Regola: il prodotto/indice e' SEMPRE scartato con rinvio; l'impresa
    # Q681317 (Stoxx Limited) e' candidato autonomo e scrive CH/1997 solo se
    # supera da sola dominio eTLD+1 + nome + paese.
    entita, ausiliarie = _catalogo_stoxx()
    catalogo = {**ausiliarie, **entita}
    candidati = [wikidata_merge.arricchisci_candidato(
        wikidata_merge.candidato_da_entita("Q981010", entita["Q981010"]), catalogo)]
    _, collegati = wikidata_merge.risolvi_classe_impresa(
        candidati, entita, ausiliarie)
    assert collegati == {"Q981010": "Q681317"}
    for c in candidati:
        c["impresa_collegata"] = collegati.get(c["qid"])
    candidati = wikidata_merge.materializza_imprese_collegate(
        candidati, entita, ausiliarie, collegati)
    assert {c["qid"] for c in candidati} == {"Q981010", "Q681317"}
    imp = next(c for c in candidati if c["qid"] == "Q681317")
    assert imp["via_collegato"] == "true" and imp["paese"] == "CH"

    colonne = list(wikidata_merge.CANDIDATI_COLONNE[:7]) + ["dipendenti_anno"] + \
        list(wikidata_merge.CANDIDATI_COLONNE[7:]) + ["lei_ambiguo"]
    (tmp_path / "snapshot").mkdir(parents=True, exist_ok=True)
    _scrivi_csv(tmp_path / "snapshot" / "golden.csv", GOLDEN_COLS, [
        _golden("g-stoxx", "stoxx.com", trade="Stoxx Limited", paese="CH",
                lei="529900G27B01O3PYWN37")])
    _scrivi_csv(tmp_path / "snapshot" / "domini_membri.csv",
                ("golden_id", "dominio"), [])
    cand_path = tmp_path / "snapshot" / "cand.csv"
    with cand_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=colonne)
        w.writeheader()
        for c in candidati:
            w.writerow({k: ("" if c.get(k) is None else c.get(k)) for k in colonne})
    wikidata_merge.staging(tmp_path, "", candidati=cand_path)
    esiti = wikidata_merge.match(tmp_path)
    assert esiti["scartato/item_non_impresa"] == 1
    assert esiti["accettato/-"] == 1
    con = wikidata_merge._apri_duckdb(tmp_path)
    righe = {q: (ch, st, mo, vc) for g, q, ch, st, mo, vc in con.execute(
        "SELECT golden_id, qid, chiave, status, motivo, "
        "json_extract_string(evidence, '$.guardie.via_collegato') "
        "FROM wikidata_match_candidates").fetchall()}
    con.close()
    assert righe["Q981010"] == ("lei", "scartato", "item_non_impresa", "false")
    assert righe["Q681317"] == ("dominio", "accettato", None, "true")
    meta = wikidata_merge.esporta_accettati(tmp_path)
    assert meta["righe"] == 1
    scritto = json.loads(
        (tmp_path / wikidata_merge.EXPORT_NOME).read_text().strip())
    assert scritto["qid"] == "Q681317"
    assert scritto["wikidata"]["paese"] == "CH"
    assert scritto["wikidata"]["fondata"] == "1997"
    assert scritto["wikidata"]["nome"] == "Stoxx Limited"


def test_euro_stoxx_50_impresa_collegata_fallisce_le_proprie_guardie(con_banco):
    # Se l'impresa collegata NON supera da sola le guardie (qui paese DE != CH,
    # oppure nome diverso), NESSUNA delle due righe si scrive: mai ripiegare
    # sull'indice o sulla scorciatoia LEI.
    entita, ausiliarie = _catalogo_stoxx(paese_impresa="Q183", nome_impresa="Altra")
    catalogo = {**ausiliarie, **entita}
    candidati = [wikidata_merge.arricchisci_candidato(
        wikidata_merge.candidato_da_entita("Q981010", entita["Q981010"]), catalogo)]
    _, collegati = wikidata_merge.risolvi_classe_impresa(
        candidati, entita, ausiliarie)
    for c in candidati:
        c["impresa_collegata"] = collegati.get(c["qid"])
    candidati = wikidata_merge.materializza_imprese_collegate(
        candidati, entita, ausiliarie, collegati)
    # anche se l'impresa collegata avesse il LEI dell'indice, via_collegato
    # le vieta la scorciatoia LEI: deve passare dalle guardie dominio
    for c in candidati:
        if c["qid"] == "Q681317":
            c["lei"] = "529900G27B01O3PYWN37"
    con = con_banco(
        [_golden("g-stoxx", "stoxx.com", trade="Stoxx Limited", paese="CH",
                 lei="529900G27B01O3PYWN37")],
        [tuple(c.get(k) for k in CANDIDATI_COLS) for c in candidati])
    esiti = _esiti(con)
    assert esiti["g-stoxx/Q981010"] == ("scartato", "item_non_impresa")
    assert esiti["g-stoxx/Q681317"] == ("scartato", "paese_non_coincide")
    con.close()


def test_figma_rinvio_coerente_prodotto_scartato_impresa_accettata(con_banco):
    # Coerenza di lettura del campione: la riga del PRODOTTO e' scartata con
    # rinvio; la riga dell'IMPRESA (stesso dominio, nome, paese) e' accettata.
    con = con_banco(
        [_golden("g-figma", "figma.com", trade="Figma", paese="US")],
        [_wd("Q96186334", sito="https://figma.com", nome="Figma",
             p31="Q35127;Q1155404", paese="US", impresa_collegata="Q138548226"),
         _wd("Q138548226", sito="https://figma.com", nome="Figma Inc",
             p31="Q4830453", paese="US", fondata="2012", via_collegato="true")])
    esiti = _esiti(con)
    assert esiti["g-figma/Q96186334"] == ("scartato", "item_non_impresa")
    assert esiti["g-figma/Q138548226"] == ("accettato", None)
    con.close()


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


def test_nomi_schiacciati_accettati_decisione3_pdl(con_banco):
    # la lezione del gruppo D della prova a secco 12/12 (8 falsi rifiuti
    # conservativi): nomi schiacciati «Pure Storage» <-> purestorage,
    # «Aimo Park» <-> aimopark, «The State News» <-> statenews. Le forme
    # compatte sono quelle PDL (decisione 3, merge del ramo pdl-preparazione
    # 14a4b53): RIUSATE, non riscritte; attive perche' il dominio eTLD+1
    # coincide gia' esattamente (e' la chiave di match)
    casi = [
        ("purestorage.com", "Pure Storage", "purestorage"),
        ("aimopark.com", "Aimo Park", "aimopark"),
        ("statenews.com", "The State News", "statenews"),
        ("jellybelly.com", "Jelly Belly", "jellybelly"),
        ("researchtrianglehighschool.com", "Research Triangle High School",
         "researchtrianglehighschool"),
    ]
    golden = [_golden(f"g-{i}", d, trade=t, paese="US")
              for i, (d, _n, t) in enumerate(casi)]
    candidati = [_wd(f"Q{i}", sito=f"https://{d}", nome=n, paese="US")
                 for i, (d, n, _t) in enumerate(casi)]
    esiti = _esiti(con_banco(golden, candidati))
    assert all(esiti[f"g-{i}/Q{i}"] == ("accettato", None)
               for i in range(len(casi)))


def test_forme_compatte_sono_quelle_pdl():
    # la parita' e' sulle FUNZIONI PDL, non su copie: i wrapper wikidata
    # delegano ai `_*_esteso_udf` di pdl_merge (decisione 3, merge 14a4b53)
    import inspect
    assert "pdl_merge" in inspect.getsource(
        wikidata_merge._nome_combacia_esteso_wd)
    assert "pdl_merge" in inspect.getsource(
        wikidata_merge._corrobora_esteso_wd)
    assert "pdl_merge" in inspect.getsource(
        wikidata_merge._gia_registrato_esteso_wd)
    assert wikidata_merge._nome_combacia_esteso_wd(
        "Pure Storage", "purestorage", None, True, "purestorage.com") is True
    assert wikidata_merge._corrobora_esteso_wd(
        "purestorage.com", "Pure Storage", "purestorage", None, True) is True
    # dominio NON esatto: niente forme compatte (soglie non abbassate)
    assert wikidata_merge._nome_combacia_esteso_wd(
        "Pure Storage", "Other Co", None, False, "unrelated.example.com") is False


def test_survivorship_hq_country_ha_wikidata():
    # Parte 4 (13/12/2026): wikidata (P17) entra in SURVIVORSHIP per
    # hq_country — prima era assente => priorita' 0, mai vincente (prova a
    # secco 12/12). Posizione: dopo gleif/registry (sede legale
    # autoritativa), prima di pdl/site/ats — priorita' 980, la stessa
    # fascia di founded_date (wikidata dopo i registri li' pure)
    from nivult.ats import company_claims
    ordine = company_claims.SURVIVORSHIP["hq_country"]
    assert ordine.index("wikidata") == 2
    assert ordine.index("gleif") < ordine.index("wikidata") < ordine.index("pdl")
    assert company_claims.priority_for("hq_country", "gleif") == 1000
    assert company_claims.priority_for("hq_country", "wikidata") == 980
    assert company_claims.priority_for("hq_country", "pdl") == 970


def test_provenienza_wikidata_valore_e_fonte_stesso_passo():
    # la provenienza «atomica» e' quella dello shadow export (decisione 4
    # PDL, merge 14a4b53): RIUSATA, non duplicata. La fonte wikidata non si
    # etichetta mai come pdl e viceversa; valore+fonte escono insieme da
    # campo_golden_con_fonte. Il merge Wikidata esce gia' con provenienza
    # per riga (FONTE accanto ai valori nell'export JSONL)
    from nivult.ats import shadow_export
    assert shadow_export.fonte_label("wikidata") == "wikidata"
    assert shadow_export.fonte_label("pdl") == "pdl (free dataset)"
    golden = {"trade_name": "Acme"}
    lineage = {"trade_name": {"source": "wikidata"}}
    assert shadow_export.campo_golden_con_fonte(
        golden, lineage, "trade_name") == ("Acme", "wikidata")
    # senza lineage la fonte e' NULL, non inventata
    assert shadow_export.campo_golden_con_fonte(
        golden, {}, "trade_name") == ("Acme", None)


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
    assert (wikidata_merge.P31_ESCLUSI_NON_IMPRESA &
            {"Q5", "Q4167410", "Q431289", "Q7889", "Q7397", "Q2221906"})
    # le 6 della denylist originale restano anche nel controllo negativo LEI
    assert (wikidata_merge.P31_LEI_ESCLUSI ==
            frozenset({"Q5", "Q4167410", "Q431289", "Q7889", "Q7397",
                       "Q2221906"}))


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


# ── parser dei claim: le regole di selezione sui valori (Sprint 2) ──────
# Statement finti nel formato reale di wbgetentities/SPARQL che il modulo
# usa: {rank, mainsnak.datavalue.value, qualifiers}. Un test per regola.

def _st(rank="normal", value=None, qualifiers=None):
    return {
        "id": "Q1$00000000-0000-0000-0000-000000000000",
        "rank": rank,
        "mainsnak": {"snaktype": "value",
                     "datatype": "string",
                     "datavalue": {"value": value, "type": "string"}},
        "qualifiers": qualifiers or {},
    }


def _q_time(anno):
    return [{"snaktype": "value",
             "datavalue": {"value": {
                 "time": f"+{anno}-01-01T00:00:00Z", "precision": 11,
                 "calendarmodel":
                     "http://www.wikidata.org/entity/Q1985727"}}}]


def _amount(n):
    return {"amount": f"+{n}", "unit": "1"}


def test_rank_deprecated_scartato_per_tutte_le_proprieta():
    # un deprecated NON vince mai sul valido, per ogni proprieta' usata
    claims = {
        "P856": [_st("deprecated", "https://vecchio.example.com"),
                 _st(value="https://acme.example.com")],
        "P1128": [_st("deprecated", _amount(999999)), _st(value=_amount(120))],
        "P1278": [_st("deprecated", LEI_GOLDEN)],
    }
    assert wikidata_merge.sito_da_claims(claims) == "https://acme.example.com"
    assert wikidata_merge.dipendenti_da_claims(claims) == (120, None)
    # solo un LEI deprecated = come non averlo
    assert wikidata_merge.lei_da_claims(claims) == (None, False)


def test_p856_p582_scartato_e_preferenza_rank():
    # P582 (end time) = sito chiuso: scartato, anche se e' l'unico
    chiuso = {"P856": [_st(value="https://acme.example.com",
                            qualifiers={"P582": _q_time(2020)})]}
    assert wikidata_merge.sito_da_claims(chiuso) is None
    # rank 'preferred' batte anche un sito piu' recente
    preferito = {"P856": [
        _st(value="https://nuovo.example.com", qualifiers={"P580": _q_time(2023)}),
        _st("preferred", "https://ufficiale.example.com",
            qualifiers={"P580": _q_time(2019)}),
    ]}
    assert wikidata_merge.sito_da_claims(preferito) == "https://ufficiale.example.com"
    # senza preferiti: il piu' recente per P580 (start time)
    start = {"P856": [
        _st(value="https://vecchio.example.com", qualifiers={"P580": _q_time(2010)}),
        _st(value="https://recente.example.com", qualifiers={"P580": _q_time(2022)}),
    ]}
    assert wikidata_merge.sito_da_claims(start) == "https://recente.example.com"


def test_p1128_preferred_poi_p585_piu_recente():
    # senza preferiti: il valore con P585 (point in time) piu' recente,
    # e l'anno resta conservato accanto al numero
    claims = {"P1128": [
        _st(value=_amount(50), qualifiers={"P585": _q_time(2018)}),
        _st(value=_amount(80), qualifiers={"P585": _q_time(2022)}),
    ]}
    assert wikidata_merge.dipendenti_da_claims(claims) == (80, 2022)
    # 'preferred' batte anche un P585 piu' recente
    preferito = {"P1128": [
        _st(value=_amount(80), qualifiers={"P585": _q_time(2022)}),
        _st("preferred", _amount(55), qualifiers={"P585": _q_time(2015)}),
    ]}
    assert wikidata_merge.dipendenti_da_claims(preferito) == (55, 2015)
    # deprecated da solo: niente (non un valore, non un anno)
    solo_dep = {"P1128": [_st("deprecated", _amount(700))]}
    assert wikidata_merge.dipendenti_da_claims(solo_dep) == (None, None)


def test_p1278_multipli_niente_match_ambiguo():
    # un LEI valido: match certo
    assert wikidata_merge.lei_da_claims({"P1278": [_st(value=LEI_GOLDEN)]}) == \
        (LEI_GOLDEN, False)
    # piu' LEI validi: NIENTE match LEI ambiguo, esito esplicito (None, True)
    due = {"P1278": [_st(value=LEI_GOLDEN), _st(value=LEI_ITEM_DIVERSO)]}
    assert wikidata_merge.lei_da_claims(due) == (None, True)
    # il deprecated non rende ambiguo un LEI unico
    dep_e_valido = {"P1278": [_st("deprecated", LEI_ITEM_DIVERSO),
                              _st(value=LEI_GOLDEN)]}
    assert wikidata_merge.lei_da_claims(dep_e_valido) == (LEI_GOLDEN, False)
    # nessun LEI: (None, False) — non ambiguo, semplicemente assente
    assert wikidata_merge.lei_da_claims({"P1278": []}) == (None, False)


def test_candidato_da_entita_formato_riga():
    ent = {
        "labels": {"en": {"language": "en", "value": "Acme Corporation"}},
        "descriptions": {"en": {"language": "en", "value": "test entity"}},
        "claims": {
            "P31": [_st(value={"entity-type": "item", "numeric-id": 43229,
                               "id": "Q43229"})],
            "P856": [_st(value="https://acme.example.com",
                         qualifiers={"P580": _q_time(2015)})],
            "P1128": [_st(value=_amount(120), qualifiers={"P585": _q_time(2021)})],
            "P1278": [_st(value=LEI_GOLDEN)],
            "P571": [_st(value={"time": "+1994-06-01T00:00:00Z",
                                "precision": 11,
                                "calendarmodel":
                                    "http://www.wikidata.org/entity/Q1985727"})],
            "P452": [_st(value={"entity-type": "item", "numeric-id": 380334,
                               "id": "Q380334"})],
            "P17": [_st(value={"entity-type": "item", "numeric-id": 38,
                              "id": "Q38"})],
        },
    }
    c = wikidata_merge.candidato_da_entita("Q1", ent)
    assert c["qid"] == "Q1" and c["nome"] == "Acme Corporation"
    assert c["sito"] == "https://acme.example.com"
    assert c["lei"] == LEI_GOLDEN and c["lei_ambiguo"] is False
    assert c["dipendenti"] == 120 and c["dipendenti_anno"] == 2021
    assert c["fondata"] == "1994"
    assert c["p31"] == "Q43229" and c["settore"] == "Q380334"
    assert c["paese"] == "Q38"  # il fetch risolve il QID in ISO alpha-2
    assert c["provenienza"] == wikidata_merge.FONTE
    assert c["descrizione"] == "test entity"
    # 17 chiavi: le 15 originarie + dipendenti_anno + lei_ambiguo
    assert len(c) == 17


def test_qid_primo_formato_reale_p749_p159():
    """P749/P159 hanno valori item (dict {'id': ...}) nel JSON reale:
    capogruppo e sede devono uscire come QID, non None."""
    ent = {
        "labels": {"en": {"language": "en", "value": "Acme Subsidiary"}},
        "claims": {
            "P749": [_st(value={"entity-type": "item", "numeric-id": 1054692,
                                "id": "Q1054692"})],
            "P159": [_st(value={"entity-type": "item", "numeric-id": 84,
                               "id": "Q84"})],
        },
    }
    c = wikidata_merge.candidato_da_entita("Q2", ent)
    assert c["capogruppo"] == "Q1054692"
    assert c["sede"] == "Q84"
