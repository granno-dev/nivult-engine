"""Banco PDL merge (12/12/2026): match per dominio + 5 guardie GLEIF ereditate
+ guardia specifica domini condivisi/piattaforma.

Senza DB e senza rete. Un test per guardia: ogni test costruisce un
candidato che la guardia DEVE respingere col motivo atteso — se la guardia
venisse rimossa dal percorso PDL il candidato risulterebbe 'accettato' e il
test cadrebbe. Piu': parità sulle funzioni condivise con GLEIF, ordine delle
guardie, conflitto N:1 sul dominio, e il test PSL su hdfc.bank.in (xfail
finche' la PSL bundled di tldextract non riconosce .bank.in).
"""
from __future__ import annotations

import csv
import json
import socket
from pathlib import Path

import duckdb
import pytest

from nivult.ats import aziende_pdl, gleif_merge, pdl_merge
from nivult.domain_guard import inspect_domain


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


GOLDEN_COLS = (
    "golden_id", "canonical_key", "entity_kind", "trade_name", "legal_name",
    "primary_domain", "hq_country", "hq_region", "hq_city", "lei", "lei_source",
    "registry_country", "registry_id", "founded_date", "industry",
    "size_range", "linkedin_url", "linkedin_url_source", "industry_source",
    "hq_country_source", "hq_city_source", "size_range_source",
    "industry_ats", "linkedin_url_ats",
    "size_range_non_pdl", "size_fonte_non_pdl",
)
PDL_COLS = (
    "dominio", "pdl_id", "nome", "fondata", "fascia", "localita", "regione",
    "paese", "paese_nome", "settore", "linkedin_url", "fonte", "aggiornato",
)


def _scrivi_csv(percorso: Path, colonne: tuple[str, ...], righe: list[tuple]) -> None:
    with percorso.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(colonne)
        w.writerows(righe)


def _golden(gid: str, dominio: str, trade: str | None = None,
            paese: str | None = "IT", reg: tuple[str | None, str | None] = (None, None),
            kind: str = "company", industry: str | None = None,
            li: str | None = None, li_source: str | None = None,
            industry_source: str | None = None,
            industry_ats: str | None = None,
            fascia: str | None = None, fascia_source: str | None = None,
            fascia_non_pdl: str | None = None,
            fascia_fonte_non_pdl: str | None = None,
            paese_source: str | None = None,
            citta: str | None = None, citta_source: str | None = None,
            lei: str | None = None, lei_source: str | None = None) -> tuple:
    rc, ri = reg
    return (gid, f"domain:{dominio}", kind, trade, trade, dominio, paese,
            None, citta, lei, lei_source, rc, ri, None, industry,
            fascia, li, li_source, industry_source,
            paese_source, citta_source, fascia_source,
            industry_ats, None, fascia_non_pdl, fascia_fonte_non_pdl)


def _pdl(dominio: str, nome: str, paese: str | None = "IT",
         settore: str | None = None, linkedin: str | None = None,
         fascia: str | None = None, citta: str | None = None,
         fondata: str | None = None) -> tuple:
    return (dominio, f"pdl-{dominio}", nome, fondata, fascia, citta, None,
            paese, None, settore, linkedin, pdl_merge.FONTE,
            "2026-12-11T00:00:00+00:00")


@pytest.fixture
def con_banco(tmp_path):
    """DuckDB con le tabelle dello staging caricate da fixture sintetiche."""
    snap = tmp_path / "snapshot"
    snap.mkdir()

    def prepara(golden: list[tuple], pdl: list[tuple],
                membri: list[tuple] | None = None,
                offerte: list[tuple] | None = None,
                linkedin_membri: list[tuple] | None = None) -> duckdb.DuckDBPyConnection:
        _scrivi_csv(snap / "golden.csv", GOLDEN_COLS, golden)
        _scrivi_csv(snap / "aziende_pdl.csv", PDL_COLS, pdl)
        _scrivi_csv(snap / "domini_membri.csv", ("golden_id", "dominio"),
                    membri or [])
        _scrivi_csv(snap / "offerte_paesi.csv",
                    ("golden_id", "paese", "n_offerte"), offerte or [])
        _scrivi_csv(snap / "linkedin_membri_pdl.csv",
                    ("golden_id", "linkedin_url"), linkedin_membri or [])
        con = pdl_merge._apri_duckdb(tmp_path)
        for tab, csv_nome in (
                ("golden_snapshot", "golden.csv"),
                ("aziende_pdl", "aziende_pdl.csv"),
                ("domini_membri", "domini_membri.csv"),
                ("offerte_paesi", "offerte_paesi.csv"),
                ("linkedin_membri_pdl", "linkedin_membri_pdl.csv")):
            con.execute(
                f"CREATE OR REPLACE TABLE {tab} AS "
                f"SELECT * FROM read_csv('{snap / csv_nome}', header=true, all_varchar=true)")
        return con

    return prepara


def _esiti(con: duckdb.DuckDBPyConnection) -> dict[str, tuple[str, str | None]]:
    # esclusioni=[]: qui si testano le singole guardie su fixture con domini
    # reali (pdshealth, addup, strategichr); la lista esclusioni versionata
    # che le scavalca e' coperta in test_pdl_strada2.py.
    pdl_merge.esegui_match(con, esclusioni=[])
    return {gid: (stato, motivo) for gid, stato, motivo in con.execute(
        "SELECT golden_id, status, motivo FROM pdl_match_candidates").fetchall()}


def test_match_base_accettato(con_banco):
    con = con_banco(
        [_golden("g-acme", "acme.com", trade="Acme Srl")],
        [_pdl("acme.com", "Acme")])
    assert _esiti(con)["g-acme"] == ("accettato", None)
    con.close()


def test_guardia_dominio_condiviso_piattaforma(con_banco):
    # hourly.io: denylist qualita (piattaforma Hourly, 6 tenant)
    con = con_banco(
        [_golden("g-hourly", "hourly.io", trade="Hourly Inc", paese="US")],
        [_pdl("hourly.io", "Hourly", paese="US")])
    assert _esiti(con)["g-hourly"] == ("scartato", "dominio_condiviso")
    con.close()

    con = con_banco(
        [_golden("g-hdfc", "bank.in", trade="HDFC Bank", paese="IN")],
        [_pdl("bank.in", "HDFC Bank", paese="IN")])
    assert _esiti(con)["g-hdfc"] == ("scartato", "dominio_condiviso")
    con.close()


def test_guardia_dominio_respinto_da_domain_guard(con_banco):
    # hosted ATS: domain_guard respinge myworkdayjobs.com come dominio aziendale
    con = con_banco(
        [_golden("g-wdj", "myworkdayjobs.com", trade="Acme", paese="US")],
        [_pdl("myworkdayjobs.com", "Acme", paese="US")])
    assert _esiti(con)["g-wdj"] == ("scartato", "dominio_condiviso")
    con.close()


def test_conflitto_n1_dominio_su_piu_golden(con_banco):
    con = con_banco(
        [_golden("g1", "shared.com", trade="Shared One"),
         _golden("g2", "shared.com", trade="Shared Two")],
        [_pdl("shared.com", "Shared")])
    esiti = _esiti(con)
    assert esiti["g1"] == ("conflitto_n1", "dominio_su_piu_golden")
    assert esiti["g2"] == ("conflitto_n1", "dominio_su_piu_golden")
    con.close()


def test_guardia_golden_gia_registrato(con_banco):
    # identificato di registro + nome PDL diverso: il dominio da solo non basta
    con = con_banco(
        [_golden("g-reg", "alpha.com", trade="Beta Srl", reg=("IT", "123456"))],
        [_pdl("alpha.com", "Gamma Spa")])
    assert _esiti(con)["g-reg"] == ("scartato", "golden_gia_registrato")
    con.close()

    # ...ma se il nome PDL combacia (e il dominio lo corrobora), il match
    # e' confermato
    con = con_banco(
        [_golden("g-reg2", "beta.com", trade="Beta Srl", reg=("IT", "123456"))],
        [_pdl("beta.com", "Beta")])
    assert _esiti(con)["g-reg2"] == ("accettato", None)
    con.close()


def test_guardia_paese_non_coincide(con_banco):
    con = con_banco(
        [_golden("g-us", "acme.com", trade="Acme Inc", paese="US")],
        [_pdl("acme.com", "Acme", paese="IT")])
    assert _esiti(con)["g-us"] == ("scartato", "paese_non_coincide")
    con.close()

    # Golden senza paese (decisione Giuseppe 11/12): ammesso quando dominio
    # E nome coincidono (la guardia 4 e' passata), marcato
    # 'senza_paese_dominio_nome': resta accettato, il motivo e' un
    # contrassegno da campionare a parte, non uno scarto
    con = con_banco(
        [_golden("g-nopaese", "acme.com", trade="Acme", paese=None)],
        [_pdl("acme.com", "Acme", paese="IT")])
    assert _esiti(con)["g-nopaese"] == ("accettato", "senza_paese_dominio_nome")
    con.close()

    # senza paese MA dominio che non parla col nome: la guardia 4 scarta
    # come per tutti gli altri — la marca non salva nessuno
    con = con_banco(
        [_golden("g-nopaese2", "mheducation.com", trade="McGraw Hill",
                 paese=None)],
        [_pdl("mheducation.com", "Connect", paese="US")])
    assert _esiti(con)["g-nopaese2"] == ("scartato", "dominio_non_corrobora")
    con.close()


def test_guardia_entita_non_ordinaria(con_banco):
    con = con_banco(
        [_golden("g-gov", "xyz.gov", trade="Xyz", paese="US")],
        [_pdl("xyz.gov", "Xyz", paese="US")])
    assert _esiti(con)["g-gov"] == ("scartato", "entita_non_ordinaria")
    con.close()

    # anche via dominio membro del Golden, non solo primary_domain
    con = con_banco(
        [_golden("g-mem", "clean.com", trade="Clean", paese="US")],
        [_pdl("clean.com", "Clean", paese="US")],
        membri=[("g-mem", "abc.gov")])
    assert _esiti(con)["g-mem"] == ("scartato", "entita_non_ordinaria")
    con.close()


def test_guardia_dominio_non_corrobora(con_banco):
    # il caso QC di gleif: «Connect» su mheducation.com non e' corroborato
    con = con_banco(
        [_golden("g-conn", "mheducation.com", trade="McGraw Hill", paese="US")],
        [_pdl("mheducation.com", "Connect", paese="US")])
    assert _esiti(con)["g-conn"] == ("scartato", "dominio_non_corrobora")
    con.close()


def test_guardia_nome_attuale_non_corrobora(con_banco):
    # societa' rinominata: il dominio corrobora il vecchio nome PDL, ma il
    # Golden oggi si chiama diversamente -> il nome PDL non e' conferma
    con = con_banco(
        [_golden("g-rin", "alpha.com", trade="Gamma Systems", paese="US")],
        [_pdl("alpha.com", "Alpha Industries", paese="US")])
    assert _esiti(con)["g-rin"] == ("scartato", "nome_attuale_non_corrobora")
    con.close()


def test_ordine_guardie_primo_scatto(con_banco):
    # viola paese E nome attuale: vince la prima nella catena (paese)
    con = con_banco(
        [_golden("g-ord", "alpha.com", trade="Gamma Systems", paese="US")],
        [_pdl("alpha.com", "Alpha Industries", paese="IT")])
    assert _esiti(con)["g-ord"] == ("scartato", "paese_non_coincide")
    con.close()


def test_token_generici_non_corroborano():
    # «bank» e' in TOKEN_GENERICI_NOME: «HDFC BANK» su SLD «banca» non basta
    assert pdl_merge.dominio_corrobora_nome_pdl("banca.example.com", "HDFC Bank") is False
    # parità GLEIF: le soglie sono quelle di gleif_merge.dominio_corrobora_nome
    assert gleif_merge.dominio_corrobora_nome(
        "acme", ["acme", "software"]) is True
    assert pdl_merge.dominio_corrobora_nome_pdl("acme.com", "Acme Software") is True
    assert pdl_merge.dominio_corrobora_nome_pdl("myacme.com", "Acme Software") is True
    assert pdl_merge.dominio_corrobora_nome_pdl("software.com", "Acme Software") is False


def test_gleif_parita_funzioni_condivise():
    # le guardie PDL usano le funzioni GLEIF, non copie: superficie d'import
    # invariata (gleif_merge non e' stato toccato dal ramo PDL)
    assert pdl_merge.gleif_merge is gleif_merge
    assert hasattr(gleif_merge, "guardie_qualita_nome")
    assert hasattr(gleif_merge, "dominio_corrobora_nome")
    assert hasattr(gleif_merge, "tokens_nome_agganciato")
    assert hasattr(gleif_merge, "etichetta_sld_dominio")
    assert "bank" in gleif_merge.TOKEN_GENERICI_NOME
    assert gleif_merge.MOTIVO_DOMINIO_NON_CORROBORA == "dominio_non_corrobora"


def test_denylist_pdl_estende_qualita():
    # bank.in e fin.in sono suffissi pubblici RBI assenti dallo snapshot PSL
    # della libreria; da togliere dopo l'aggiornamento controllato della PSL.
    # Il resto della lista arriva da qualita_golden.DENYLIST_PIATTAFORME
    # (stessa base del 09/12)
    assert "bank.in" in pdl_merge.DENYLIST_PIATTAFORME_PDL
    assert "fin.in" in pdl_merge.DENYLIST_PIATTAFORME_PDL
    assert "hourly.io" in pdl_merge.DENYLIST_PIATTAFORME_PDL
    assert "join.com" in pdl_merge.DENYLIST_PIATTAFORME_PDL
    assert pdl_merge.dominio_piattaforma("bank.in") is True
    assert pdl_merge.dominio_piattaforma("hdfc.bank.in") is True
    assert pdl_merge.dominio_piattaforma("x.fin.in") is True
    assert pdl_merge.dominio_piattaforma("acme.com") is False


@pytest.mark.xfail(
    reason="PSL bundled tldextract 5.3.0 senza .bank.in: riconosciuto 'bank.in'"
           " invece di 'hdfc.bank.in' — si sblocca aggiornando la PSL",
    strict=True)
def test_psl_bank_in_riconosciuto():
    assert inspect_domain("hdfc.bank.in").domain == "hdfc.bank.in"


def test_psl_bank_in_stato_attuale_documentato():    # documenta il comportamento attuale (bug noto, vedi test xfail sopra):
    # oggi hdfc.bank.in collassa su bank.in, suffisso condiviso -> denylist.
    # Idem x.fin.in -> fin.in (suffissi pubblici RBI non ancora nella PSL
    # bundled di tldextract): intercettato dalla denylist come bank.in
    assert inspect_domain("hdfc.bank.in").domain == "bank.in"
    assert pdl_merge.dominio_piattaforma("hdfc.bank.in") is True
    assert inspect_domain("x.fin.in").domain == "fin.in"
    assert pdl_merge.dominio_piattaforma("x.fin.in") is True


def test_forme_normalizzate_nome():
    # compatto [a-z0-9]: spazi/punteggiatura non contano
    assert gleif_merge.compatto_nome("Corebridge Solutions") == "corebridgesolutions"
    assert gleif_merge.compatto_nome("Corebridgesolutions") == "corebridgesolutions"
    assert gleif_merge.compatto_nome("Talent(h)ify Group AB") == "talenthifygroupab"
    # suffissi marketing dopo | o ' - ' e parentesi decorative
    assert gleif_merge.nome_senza_suffissi_estesi("Uniphar | Medical") == "Uniphar "
    assert gleif_merge.nome_senza_suffissi_estesi("Talent(h)ify Group AB") == "Talentify Group AB"
    assert gleif_merge.nome_senza_suffissi_estesi("The Oz | Agence") == "The Oz "
    # segnaposto ATS
    assert gleif_merge.nome_ats_segnaposto("iCIMS Careers Portal") is True
    assert gleif_merge.nome_ats_segnaposto("Careers Bestmsls") is True
    assert gleif_merge.nome_ats_segnaposto("Workday Careers") is True
    assert gleif_merge.nome_ats_segnaposto("Sistemaaccount") is False
    assert gleif_merge.nome_ats_segnaposto("Ferrero") is False
    assert gleif_merge.nome_ats_segnaposto(None) is False


def test_guardia_decisione3_forme_compatte(con_banco):
    # dominio eTLD+1 gia' esatto: «corebridgesolutions» = «corebridge solutions»
    con = con_banco(
        [_golden("g-core", "corebridgesolutions.com", trade="Corebridge Solutions",
                 paese="US")],
        [_pdl("corebridgesolutions.com", "Corebridgesolutions", paese="US")])
    assert _esiti(con)["g-core"] == ("accettato", None)
    con.close()
    # sigla coerente col dominio: hp-iq (trattino non spezza) + nome Hpiq
    con = con_banco(
        [_golden("g-hpiq", "hp-iq.com", trade="Hpiq", paese="US")],
        [_pdl("hp-iq.com", "hp iq", paese="US")])
    assert _esiti(con)["g-hpiq"] == ("accettato", None)
    con.close()
    # bkr: nome compatto == SLD, l'altro nome ha prefisso legale
    con = con_banco(
        [_golden("g-bkr", "bkr.nl", trade="Stichting BKR", paese="NL")],
        [_pdl("bkr.nl", "bkr", paese="NL")])
    assert _esiti(con)["g-bkr"] == ("accettato", None)
    con.close()
    # slug schiacciato su un lato: Sistemaaccount ↔ sistema.bio (prefisso >= 6)
    con = con_banco(
        [_golden("g-sistema", "sistema.bio", trade="Sistemaaccount", paese="MX")],
        [_pdl("sistema.bio", "sistema.bio", paese="MX")])
    assert _esiti(con)["g-sistema"] == ("accettato", None)
    con.close()
    # decorazioni e forma giuridica: talent(h)ify group ab ↔ Talentify
    con = con_banco(
        [_golden("g-talent", "talentify.se", trade="Talentify", paese="SE")],
        [_pdl("talentify.se", "talent(h)ify group ab", paese="SE")])
    assert _esiti(con)["g-talent"] == ("accettato", None)
    con.close()


def test_guardia_decisione3_segnaposto_ats(con_banco):
    # golden con nome segnaposto ATS: nome assente, non discordante
    con = con_banco(
        [_golden("g-redcap", "redcap.ge", trade="iCIMS Careers Portal", paese="GE")],
        [_pdl("redcap.ge", "Redcap Logistics", paese="GE")])
    assert _esiti(con)["g-redcap"] == ("accettato", None)
    con.close()
    # slug «Careers X» su dominio esatto: anche un nome PDL sporco della
    # capogruppo non fa scattare le guardie 4/5
    con = con_banco(
        [_golden("g-best", "bestmsls.com", trade="Careers Bestmsls", paese="US")],
        [_pdl("bestmsls.com", "uniphar | medical", paese="US")])
    assert _esiti(con)["g-best"] == ("accettato", None)
    con.close()
    # nome PDL segnaposto: vale come assente
    con = con_banco(
        [_golden("g-wit", "wittysw.com", trade="Witty Software", paese="US")],
        [_pdl("wittysw.com", "Greenhouse Careers Portal", paese="US")])
    assert _esiti(con)["g-wit"] == ("accettato", None)
    con.close()


def test_guardia_decisione3_resta_stretta(con_banco):
    # ex ragione sociale su dominio esatto: NON ammesso (le forme nuove non
    # devono abbassare la guardia 5: nessuna forma compatta in comune)
    con = con_banco(
        [_golden("g-rin", "alpha.com", trade="Gamma Systems", paese="US")],
        [_pdl("alpha.com", "Alpha Industries", paese="US")])
    assert _esiti(con)["g-rin"] == ("scartato", "nome_attuale_non_corrobora")
    con.close()
    # fuori dal caso «dominio esatto» (flag falso) le UDF estese applicano le
    # regole STRETTE: la forma compatta non basta
    assert pdl_merge._nome_combacia_esteso_udf(
        "Corebridgesolutions", "Corebridge Solutions", None, False, "x.example") is False
    assert pdl_merge._nome_combacia_esteso_udf(
        "Corebridgesolutions", "Corebridge Solutions", None, True,
        "corebridgesolutions.com") is True
    assert pdl_merge._corrobora_esteso_udf(
        "hp-iq.com", "hp iq", "Hpiq", None, False) is False
    assert pdl_merge._corrobora_esteso_udf(
        "hp-iq.com", "hp iq", "Hpiq", None, True) is True
    # azienda diversa, stesso dominio esatto, nomi che non parlano: passa
    # il nome (il caso addup.com lo fermano le guardie anti-conflitto Parte 3)
    con = con_banco(
        [_golden("g-addup", "addup.com", trade="Addup", paese=None)],
        [_pdl("addup.com", "addup", paese=None)])
    esito = _esiti(con)["g-addup"]
    assert esito[0] == "accettato" and esito[1] == "senza_paese_dominio_nome"
    con.close()


def test_norma_linkedin_guardia():
    n = pdl_merge.norma_linkedin_guardia
    assert n("https://www.linkedin.com/company/acme") == ("company", "acme")
    assert n("http://linkedin.com/company/acme/") == ("company", "acme")
    assert n("WWW.LINKEDIN.COM/COMPANY/ACME") == ("company", "acme")
    assert n("https://uk.linkedin.com/company/acme?trk=foo") == ("company", "acme")
    assert n("linkedin.com/company/acme?param=1#frag") == ("company", "acme")
    # /company/ vs /school/ vs /showcase/: pagine diverse a parita' di slug
    assert n("https://www.linkedin.com/school/acme") == ("school", "acme")
    assert n("https://www.linkedin.com/showcase/acme") == ("showcase", "acme")
    # id numerico vs slug: slug diversi
    assert n("https://www.linkedin.com/company/123456") == ("company", "123456")
    # non-pagina-azienda / non-linkedin
    assert n("https://www.linkedin.com/in/persona") is None
    assert n("https://example.com/company/acme") is None
    assert n(None) is None
    assert n("") is None


def test_guardia_linkedin_discorde_solo_campo(con_banco):
    # golden con slug da fonte migliore (ats) diverso da quello PDL: il
    # record resta ammesso, il campo LinkedIn di PDL si esclude (NULL)
    con = con_banco(
        [_golden("g-acme", "acme.com", trade="Acme Srl",
                 li="https://www.linkedin.com/company/acme", li_source="ats")],
        [_pdl("acme.com", "Acme", settore="computer software",
              linkedin="https://www.linkedin.com/company/acme-renamed")])
    pdl_merge.esegui_match(con, esclusioni=[])
    stato, motivo, li, ev = con.execute(
        "SELECT status, motivo, pdl_linkedin_url, evidence "
        "FROM pdl_match_candidates WHERE golden_id = 'g-acme'").fetchone()
    assert (stato, motivo) == ("accettato", None)
    assert li is None
    assert json.loads(ev)["linkedin_discorde"] is True
    con.close()


def test_guardia_linkedin_concordante(con_banco):
    # differenze solo di forma (schema/www/caso/slash/param): NON conflitto
    con = con_banco(
        [_golden("g-acme", "acme.com", trade="Acme Srl",
                 li="https://www.linkedin.com/company/acme", li_source="site")],
        [_pdl("acme.com", "Acme", linkedin="http://linkedin.com/COMPANY/acme/?x=1")])
    pdl_merge.esegui_match(con, esclusioni=[])
    stato, li, ev = con.execute(
        "SELECT status, pdl_linkedin_url, evidence "
        "FROM pdl_match_candidates WHERE golden_id = 'g-acme'").fetchone()
    assert stato == "accettato" and li is not None
    assert json.loads(ev)["linkedin_discorde"] is False
    con.close()
    # golden senza slug migliore (fonte pdl o assente): niente conflitto
    assert pdl_merge.linkedin_discorde(
        "https://www.linkedin.com/company/a", "pdl",
        "https://www.linkedin.com/company/b") is False
    assert pdl_merge.linkedin_discorde(
        "https://www.linkedin.com/company/a", None,
        "https://www.linkedin.com/company/b") is False


def test_guardia_settore_incompatibile_addup(con_banco):
    # il caso addup.com: il Golden LIVE e' gia' contaminato (industry
    # 'financial services' con fonte 'pdl' — il flusso live l'ha scritto);
    # l'ancora pre-PDL e' il tenant ATS ('engineering, technical studies').
    # Coppia dichiarata incompatibile finanza/manifattura: blocco.
    con = con_banco(
        [_golden("g-addup", "addup.com", trade="Addup", paese=None,
                 industry="Financial Services", industry_source="pdl",
                 industry_ats="Engineering, Technical Studies")],
        [_pdl("addup.com", "addup", paese=None, settore="Financial Services")])
    assert _esiti(con)["g-addup"] == ("scartato", "settore_incompatibile")
    con.close()
    # senza l'ancora ATS (tenant muto) e con fonte 'pdl': niente blocco —
    # non c'e' un valore migliore da difendere
    con = con_banco(
        [_golden("g-addup2", "addup.com", trade="Addup", paese=None,
                 industry="Financial Services", industry_source="pdl")],
        [_pdl("addup.com", "addup", paese=None, settore="Financial Services")])
    assert _esiti(con)["g-addup2"][0] == "accettato"
    con.close()


def test_guardia_settore_combinato_e_perimetro(con_banco):
    # macro diverse MA coppia non dichiarata: niente blocco da sola...
    con = con_banco(
        [_golden("g-sw", "swco.com", trade="Sw Co",
                 industry="Computer Software", industry_source="site")],
        [_pdl("swco.com", "Sw Co", settore="Hospitality")])
    assert _esiti(con)["g-sw"] == ("accettato", None)
    con.close()
    # ...ma COMBINATA col conflitto LinkedIn: blocco
    con = con_banco(
        [_golden("g-sw2", "swco.com", trade="Sw Co",
                 industry="Computer Software", industry_source="site",
                 li="https://www.linkedin.com/company/sw-co", li_source="site")],
        [_pdl("swco.com", "Sw Co", settore="Hospitality",
              linkedin="https://www.linkedin.com/company/altro")])
    assert _esiti(con)["g-sw2"] == ("scartato", "settore_incompatibile")
    con.close()
    # etichetta non mappata (es. 'wine and spirits' lo e', ma 'astrologia'
    # no): nessun blocco nemmeno con LinkedIn discorde
    con = con_banco(
        [_golden("g-nn", "nnco.com", trade="Nn Co",
                 industry="Computer Software", industry_source="site",
                 li="https://www.linkedin.com/company/nn", li_source="site")],
        [_pdl("nnco.com", "Nn Co", settore="Astrology Services",
              linkedin="https://www.linkedin.com/company/altro")])
    assert _esiti(con)["g-nn"] == ("accettato", None)
    con.close()
    # settore Golden gia' da PDL (stessa fonte): nessun conflitto
    con = con_banco(
        [_golden("g-pp", "ppco.com", trade="Pp Co",
                 industry="Computer Software", industry_source="pdl")],
        [_pdl("ppco.com", "Pp Co", settore="Financial Services")])
    assert _esiti(con)["g-pp"] == ("accettato", None)
    con.close()
    # macro uguali: niente blocco
    con = con_banco(
        [_golden("g-same", "sameco.com", trade="Same Co",
                 industry="Staffing And Recruiting", industry_source="site")],
        [_pdl("sameco.com", "Same Co", settore="Human Resources")])
    assert _esiti(con)["g-same"] == ("accettato", None)
    con.close()


def test_macro_settore_mappa():
    assert pdl_merge.macro_settore("Financial Services") == "finanza"
    assert pdl_merge.macro_settore("financial  services ") == "finanza"
    assert pdl_merge.macro_settore("Mechanical Or Industrial Engineering") == "manifattura"
    assert pdl_merge.macro_settore("Hospital & Health Care") == "sanita"
    assert pdl_merge.macro_settore("Information Technology And Services") == "software_it"
    assert pdl_merge.macro_settore("Astrology Services") is None
    assert pdl_merge.macro_settore(None) is None
    # la lista delle incompatibilita' e' corta e contiene il caso broker
    assert frozenset(("finanza", "manifattura")) in pdl_merge.COPPIE_MACRO_INCOMPATIBILI
    assert frozenset(("finanza", "sanita")) not in pdl_merge.COPPIE_MACRO_INCOMPATIBILI
    assert frozenset(("software_it", "manifattura")) not in pdl_merge.COPPIE_MACRO_INCOMPATIBILI
    assert len(pdl_merge.MACRO_SETTORI) == 12


def test_campione_gruppo_senza_paese(con_banco, tmp_path):
    # il campione ha un gruppo a parte (default 20) per i match accettati
    # marcati senza_paese_dominio_nome: Golden senza paese il cui dominio e
    # nome coincidono
    golden = [_golden(f"g-{i}", f"acme{i}.com", trade=f"Acme {i}", paese=None)
              for i in range(25)]
    pdl = [_pdl(f"acme{i}.com", f"Acme {i}", paese="IT") for i in range(25)]
    con = con_banco(golden, pdl)
    pdl_merge.esegui_match(con, esclusioni=[])
    con.close()
    risultato = pdl_merge.report(tmp_path)
    assert risultato["copertura"]["match"] == 25
    assert risultato["copertura"]["senza_paese"] == 25
    strati = [c["strato"] for c in risultato["campione"]]
    assert strati.count("D-senza_paese") == 20


# La forma originale della join _base (OR sulla UDF nivult_company_domain):
# reference semantica del test di equivalenza. Il 12/12/2026 questa forma su
# DuckDB sceglieva un BLOCKWISE_NL_JOIN (65 mld di coppie, UDF rivalutata
# nel loop): e' stata sostituita dalle due hash join su domini normalizzati
# precomputati (_p_dom/_g_cand + UNION ALL), senza alcun cambio semantico.
_SQL_BASE_STORICO = """
CREATE OR REPLACE TEMP TABLE _base_storico AS
   SELECT g.golden_id, g.canonical_key, g.trade_name, g.legal_name,
          g.primary_domain, g.hq_country, g.hq_city, g.hq_region,
          g.registry_country, g.registry_id, g.founded_date,
          g.industry, g.size_range, g.linkedin_url,
          p.dominio, p.pdl_id, p.nome, p.fondata, p.fascia, p.localita,
          p.regione, p.paese, p.settore, p.linkedin_url AS pdl_linkedin_url,
          p.fonte AS pdl_fonte,
          coalesce(nivult_company_domain(g.primary_domain),
                   lower(trim(g.primary_domain))) AS dom_norm,
          d.n_golden AS n_golden_dominio
     FROM golden_snapshot g
     JOIN aziende_pdl p
       ON nivult_company_domain(p.dominio) = nivult_company_domain(g.primary_domain)
       OR (nivult_company_domain(p.dominio) IS NULL
           AND nivult_company_domain(g.primary_domain) IS NULL
           AND lower(trim(p.dominio)) = lower(trim(g.primary_domain)))
     JOIN _dg d ON d.dom_norm = coalesce(nivult_company_domain(g.primary_domain),
                                         lower(trim(g.primary_domain)))
    WHERE g.entity_kind = 'company'
      AND g.primary_domain IS NOT NULL AND g.primary_domain <> ''
"""

# colonne dell'antenna confrontate fra forma storica e forma hash-join
_COLONNE_BASE = (
    "golden_id", "canonical_key", "trade_name", "legal_name", "primary_domain",
    "hq_country", "hq_city", "hq_region", "registry_country", "registry_id",
    "founded_date", "industry", "size_range", "linkedin_url",
    "dominio", "pdl_id", "nome", "fondata", "fascia", "localita", "regione",
    "paese", "settore", "pdl_linkedin_url", "pdl_fonte", "dom_norm",
    "n_golden_dominio",
)


def test_base_hash_join_equivalente_storico(con_banco):
    # edge case: eTLD+1 esatto (anche fra www e bare), normalizzazione NULL
    # da entrambi i lati su dominio grezzo, dominio pdl non normalizzabile
    # contro golden normalizzato (NO match), golden con primary_domain vuoto
    # (fuori perimetro), golden non-company (fuori perimetro), due golden
    # sullo stesso dominio (conflitto N:1, n_golden=2 su ogni riga).
    golden = [
        _golden("g-acme", "acme.com", trade="Acme Srl"),                      # match eTLD+1
        _golden("g-www", "www.base.com", trade="Base Spa"),                   # norm == base.com
        _golden("g-raw", "mail", trade="Mail Box", paese="US"),               # NULL+NULL grezzo
        _golden("g-vuoto", "", trade="Vuoto Spa"),                            # fuori perimetro
        _golden("g-kind", "kind.com", trade="Kind", kind="unresolved"),       # fuori perimetro
        _golden("g-n1a", "shared.com", trade="Shared One"),
        _golden("g-n1b", "shared.com", trade="Shared Two"),
        _golden("g-nonnorm", "nonnorm.com", trade="Nonnorm"),                 # nessun match pdl
        _golden("g-noreg", "reg-only.com", trade="Reg Only"),                 # nessun match pdl
    ]
    pdl = [
        _pdl("acme.com", "Acme"),                                             # esatto
        _pdl("www.acme.com", "Acme WWW"),                                     # stesso eTLD+1 (2 righe)
        _pdl("base.com", "Base"),                                             # esatto con www golden
        _pdl("mail", "Mail"),                                                 # NULL+NULL grezzo
        _pdl("kind.com", "Kind"),                                             # golden non-company: no
        _pdl("shared.com", "Shared"),                                         # N:1
        _pdl("nonnorm", "Nonnorm Squared"),                                   # pdl non normalizzabile
        _pdl("reg-only.com", "Reg"),                                          # match normale
    ]
    con = con_banco(golden, pdl)

    def stmt(tabella: str) -> str:
        return next(s for s in pdl_merge._SQL_MATCH_PDL
                    if f"TABLE {tabella} AS" in s)

    for tabella in ("_dg", "_p_dom", "_off_golden", "_li_pdl_norm"):
        con.execute(stmt(tabella))
    con.execute(_SQL_BASE_STORICO)
    con.execute(stmt("_g_cand"))
    con.execute(stmt("_base"))
    colonne = ", ".join(_COLONNE_BASE)
    verso_1 = con.execute(
        f"SELECT count(*) FROM (SELECT {colonne} FROM _base EXCEPT ALL "
        f"SELECT {colonne} FROM _base_storico)").fetchone()[0]
    verso_2 = con.execute(
        f"SELECT count(*) FROM (SELECT {colonne} FROM _base_storico EXCEPT ALL "
        f"SELECT {colonne} FROM _base)").fetchone()[0]
    n_nuovo = con.execute("SELECT count(*) FROM _base").fetchone()[0]
    n_storico = con.execute("SELECT count(*) FROM _base_storico").fetchone()[0]
    assert n_nuovo == n_storico > 0
    assert verso_1 == 0 and verso_2 == 0
    # i candidati attesi ci sono tutti e il flag dominio_esatto e' coerente
    attese = {("g-acme", "acme.com"), ("g-acme", "www.acme.com"),
              ("g-www", "base.com"), ("g-raw", "mail"),
              ("g-n1a", "shared.com"), ("g-n1b", "shared.com"),
              ("g-noreg", "reg-only.com")}
    ottenute = set(con.execute("SELECT golden_id, dominio FROM _base").fetchall())
    assert attese <= ottenute
    assert ("g-kind", "kind.com") not in ottenute
    assert ("g-vuoto", None) not in ottenute
    # dominio_esatto: vero sul ramo eTLD+1, falso sul ramo dominio grezzo
    assert con.execute(
        "SELECT count(*) FROM _base WHERE NOT dominio_esatto AND dominio <> 'mail'"
    ).fetchone()[0] == 0
    assert con.execute(
        "SELECT count(*) FROM _base WHERE dominio = 'mail' AND dominio_esatto"
    ).fetchone()[0] == 0
    assert con.execute(
        "SELECT bool_and(n_golden_dominio = 2) FROM _base WHERE dominio = 'shared.com'"
    ).fetchone()[0]
    con.close()


def test_copy_pdl_golden_usa_colonne_reali_ats_companies():
    con = duckdb.connect(":memory:")
    con.execute("""
        CREATE TABLE companies_golden (
            golden_id UUID, canonical_key VARCHAR, entity_kind VARCHAR,
            trade_name VARCHAR, legal_name VARCHAR, primary_domain VARCHAR,
            hq_country VARCHAR, hq_region VARCHAR, hq_city VARCHAR, lei VARCHAR,
            registry_country VARCHAR, registry_id VARCHAR, founded_date DATE,
            industry VARCHAR, size_range VARCHAR, linkedin_url VARCHAR,
            lineage JSON, status VARCHAR, merged_into UUID
        )
    """)
    con.execute("""
        CREATE TABLE company_entity_members (
            golden_id UUID, ats_company_id UUID, link_status VARCHAR
        )
    """)
    con.execute("""
        CREATE TABLE ats_companies (
            id UUID, job_count INTEGER, platform_id VARCHAR, slug VARCHAR,
            industry_reg VARCHAR, industry VARCHAR, industry_site VARCHAR,
            industry_mix VARCHAR, pdl_linkedin_url VARCHAR
        )
    """)
    con.execute("""
        CREATE TABLE aziende_dettagli (
            company_id UUID PRIMARY KEY, size_range VARCHAR, size_da VARCHAR
        )
    """)
    con.execute("""
        INSERT INTO companies_golden VALUES (
            '00000000-0000-0000-0000-000000000001', 'domain:acme.com', 'company',
            'Acme', NULL, 'acme.com', 'IT', NULL, 'Milano', NULL, NULL, NULL,
            NULL, 'software', '1-10', NULL,
            '{"linkedin_url": {"source": "pdl"}, "industry": {"source": "pdl"}}'::JSON,
            'active', NULL
        )
    """)
    con.execute("""
        INSERT INTO company_entity_members VALUES (
            '00000000-0000-0000-0000-000000000001',
            '00000000-0000-0000-0000-000000000002', 'active'
        )
    """)
    con.execute("""
        INSERT INTO ats_companies VALUES (
            '00000000-0000-0000-0000-000000000002', 5, 'greenhouse', 'acme',
            NULL, 'engineering, technical studies', NULL, NULL,
            'https://www.linkedin.com/company/acme-ats'
        )
    """)
    select_sql = pdl_merge._COPY_PDL_GOLDEN.strip().removeprefix("COPY (").removesuffix(
        ") TO STDOUT WITH (FORMAT csv, HEADER true)")
    cur = con.execute(select_sql)
    cols = [d[0] for d in cur.description]
    riga = dict(zip(cols, cur.fetchone(), strict=True))
    assert riga["linkedin_url_ats"] == "https://www.linkedin.com/company/acme-ats"
    assert riga["industry_ats"] == "engineering, technical studies"
    assert riga["linkedin_url_source"] == "pdl"
    assert riga["size_range_non_pdl"] is None
    con.close()


def test_fascia_idx_e_distanza():
    assert pdl_merge.fascia_idx("1-10") == 0
    assert pdl_merge.fascia_idx("10001+") == 7
    assert pdl_merge.fascia_idx("3000") == 5
    assert pdl_merge.fascia_idx("5001-10000") == 6
    assert pdl_merge.fascia_idx("sconosciuta") is None
    assert pdl_merge.fascia_idx(None) is None
    assert pdl_merge.distanza_fasce("51-200", "1001-5000") == 3
    assert pdl_merge.distanza_fasce("51-200", "201-500") == 1


def test_guardia_scheda_sospetta_fascia_pdshealth(con_banco, tmp_path):
    # caso pdshealth.com (B1): tenant USA dichiara 3.000 dipendenti
    # (1001-5000), la scheda PDL e' l'omonimo UK «pds health limited» di
    # Frome (51-200): 3 scaglioni -> scartato per intero, nessun riempimento
    con = con_banco(
        [_golden("ecd95ce1-2f9b-533a-8c35-e0b0cc4e03c2", "pdshealth.com",
                 trade="Pdshcareers Pdshealth", paese="GB", paese_source="pdl",
                 citta="frome", citta_source="pdl",
                 fascia="51-200", fascia_source="pdl",
                 fascia_non_pdl="1001-5000", fascia_fonte_non_pdl="dichiarato")],
        [_pdl("pdshealth.com", "pds health limited", paese="GB",
              fascia="51-200", citta="frome",
              linkedin="https://www.linkedin.com/company/pds-health")])
    pdl_merge.esegui_match(con, esclusioni=[])
    stato, motivo, ev = con.execute(
        "SELECT status, motivo, evidence FROM pdl_match_candidates "
        "WHERE dominio = 'pdshealth.com'").fetchone()
    assert (stato, motivo) == ("scartato", "scheda_sospetta_fascia")
    ev = json.loads(ev)
    assert ev["scheda_sospetta_fascia"] is True
    assert ev["distanza_fascia_scaglioni"] == -3
    con.close()
    assert pdl_merge.esporta_accettati(tmp_path)["righe"] == 0


def test_guardia_scheda_sospetta_fascia_dialysisclinic(con_banco):
    # caso dialysisclinic.com (B1): scheda PDL della clinica locale di
    # Gaffney SC (11-50) contro il gruppo da 5.000 dichiarati (1001-5000)
    con = con_banco(
        [_golden("6956b95b-446e-57da-a3a8-7ba4bd133dba", "dialysisclinic.com",
                 trade="Careers Dialysisclinic", paese="US", paese_source="pdl",
                 citta="gaffney", citta_source="pdl",
                 fascia="11-50", fascia_source="pdl",
                 fascia_non_pdl="1001-5000", fascia_fonte_non_pdl="dichiarato")],
        [_pdl("dialysisclinic.com", "dialysis clinic", paese="US",
              fascia="11-50", citta="gaffney")])
    assert _esiti(con)["6956b95b-446e-57da-a3a8-7ba4bd133dba"] == (
        "scartato", "scheda_sospetta_fascia")
    con.close()


def test_guardia_scheda_sospetta_fascia_uno_scaglione_ammesso(con_banco):
    # 1 solo scaglione di differenza (201-500 vs 51-200): resta ammesso
    con = con_banco(
        [_golden("g-1sc", "swedlock.com", trade="Swedlock", paese="SE",
                 fascia_non_pdl="51-200", fascia_fonte_non_pdl="dichiarato")],
        [_pdl("swedlock.com", "swedlock", paese="SE", fascia="201-500")])
    assert _esiti(con)["g-1sc"] == ("accettato", None)
    con.close()
    # anche 1 scaglione verso l'alto (dichiarato 310 = 201-500 vs PDL 51-200)
    con = con_banco(
        [_golden("g-1giu", "castle-employment.co.uk", trade="Castle Employment",
                 paese="GB", fascia_non_pdl="201-500", fascia_fonte_non_pdl="dichiarato")],
        [_pdl("castle-employment.co.uk", "castle employment", paese="GB", fascia="51-200")])
    assert _esiti(con)["g-1giu"] == ("accettato", None)
    con.close()


def test_guardia_scheda_sospetta_fascia_senza_fonte_non_pdl(con_banco):
    # nessuna fascia non-PDL: anche con fascia PDL 1-10 resta ammesso
    con = con_banco(
        [_golden("g-nob", "aristocrat.com", trade="Aristocrat", paese="AU",
                 fascia="1-10", fascia_source="pdl")],
        [_pdl("aristocrat.com", "aristocrat", paese="AU", fascia="1-10")])
    assert _esiti(con)["g-nob"] == ("accettato", None)
    con.close()


def test_guardia_scheda_sospetta_fascia_ignora_fascia_pdl_golden(con_banco):
    # l'unica fascia del Golden viene da PDL (anche 'pdl (free dataset)'):
    # la guardia NON scatta, per quanto distante dalla scheda PDL corrente
    con = con_banco(
        [_golden("g-pdl1", "acme.com", trade="Acme", paese="US",
                 fascia="1-10", fascia_source="pdl"),
         _golden("g-pdl2", "beta.com", trade="Beta", paese="US",
                 fascia="1-10", fascia_source="pdl (free dataset)")],
        [_pdl("acme.com", "Acme", paese="US", fascia="10001+"),
         _pdl("beta.com", "Beta", paese="US", fascia="5001-10000")])
    esiti = _esiti(con)
    assert esiti["g-pdl1"] == ("accettato", None)
    assert esiti["g-pdl2"] == ("accettato", None)
    # funzione pura: fonte vuota o con 'pdl' non scatta mai
    assert pdl_merge.scheda_sospetta_fascia("1-10", "pdl", "10001+") is False
    assert pdl_merge.scheda_sospetta_fascia("1-10", "pdl (free dataset)", "10001+") is False
    assert pdl_merge.scheda_sospetta_fascia("1-10", None, "10001+") is False
    assert pdl_merge.scheda_sospetta_fascia("1-10", "dichiarato", "10001+") is True
    assert pdl_merge.scheda_sospetta_fascia(
        "201-500", "INSEE catégorie ETI (impresa, non unità legale)", "51-200") is False
    assert pdl_merge.scheda_sospetta_fascia(
        "1-10", "INSEE catégorie GE (impresa, non unità legale)", "5001-10000") is True
    con.close()


def test_guardia_paese_pdl_fuori_dalle_offerte_strategichr(con_banco):
    # caso strategichr-me.com (NO-GO prova 3): tenant USA (65 offerte US,
    # 1 BZ, 0 LB), Golden LB scritto da PDL, fascia a 1 solo scaglione
    # (51-200 dichiarato vs 11-50 PDL): la nuova guardia paese lo ferma
    con = con_banco(
        [_golden("3c05dea8-0000-0000-0000-000000000000", "strategichr-me.com",
                 trade="Strategic HR Client Job Openings", paese="LB",
                 paese_source="pdl", fascia_non_pdl="51-200",
                 fascia_fonte_non_pdl="dichiarato",
                 li="https://www.linkedin.com/company/strategichr-human-resources-experts",
                 li_source="ats")],
        [_pdl("strategichr-me.com", "strategichr-human resources experts",
              paese="LB", fascia="11-50", citta="râs el metn",
              linkedin="linkedin.com/company/strategichr-human-resources-experts")],
        offerte=[("3c05dea8-0000-0000-0000-000000000000", "US", 65),
                 ("3c05dea8-0000-0000-0000-000000000000", "BZ", 1)],
        linkedin_membri=[
            ("3c05dea8-0000-0000-0000-000000000000",
             "https://www.linkedin.com/company/strategichr-human-resources-experts")])
    pdl_merge.esegui_match(con, esclusioni=[])
    stato, motivo, ev = con.execute(
        "SELECT status, motivo, evidence FROM pdl_match_candidates "
        "WHERE dominio = 'strategichr-me.com'").fetchone()
    assert (stato, motivo) == ("scartato", "paese_pdl_fuori_dalle_offerte")
    ev = json.loads(ev)
    assert ev["paese_pdl_fuori_dalle_offerte"] is True
    assert ev["paese_pdl_in_offerte"] is False
    assert ev["paesi_offerte"] == "BZ,US"
    assert ev["offerte_paesi_conteggi"] == "US:65, BZ:1"
    assert ev["controprova_identita"] is None
    # il LinkedIn 'ats' e' lo specchio di pdl_linkedin_url: niente contro-prova
    assert pdl_merge.controprova_linkedin(
        "https://www.linkedin.com/company/strategichr-human-resources-experts",
        "ats", "linkedin.com/company/strategichr-human-resources-experts",
        specchio_pdl=True) is False
    con.close()


def test_guardia_paese_pdl_fuori_dalle_offerte_precede_fascia(con_banco):
    # pdshealth.com con offerte US:480 e scheda PDL GB 51-200: scatta la
    # guardia paese (prima della fascia), nessun riempimento
    con = con_banco(
        [_golden("ecd95ce1-2f9b-533a-8c35-e0b0cc4e03c2", "pdshealth.com",
                 trade="Pdshcareers Pdshealth", paese="GB", paese_source="pdl",
                 fascia_non_pdl="1001-5000", fascia_fonte_non_pdl="dichiarato")],
        [_pdl("pdshealth.com", "pds health limited", paese="GB", fascia="51-200")],
        offerte=[("ecd95ce1-2f9b-533a-8c35-e0b0cc4e03c2", "US", 480)])
    assert _esiti(con)["ecd95ce1-2f9b-533a-8c35-e0b0cc4e03c2"] == (
        "scartato", "paese_pdl_fuori_dalle_offerte")
    con.close()


def test_guardia_paese_pdl_golden_senza_offerte_non_scatta(con_banco, tmp_path):
    # Golden senza offerte con paese: la guardia non scatta (niente
    # evidenza) e viene contato in report
    con = con_banco(
        [_golden("g-no-off", "remoteio.com", trade="Remoteio", paese=None)],
        [_pdl("remoteio.com", "Remoteio", paese="US")],
        offerte=[("g-no-off", "", 3)])
    assert _esiti(con)["g-no-off"] == ("accettato", "senza_paese_dominio_nome")
    con.close()
    rep = pdl_merge.report(tmp_path)
    assert rep["guardie_paese_fascia"]["ammessi_senza_offerte_con_paese"] == 1
    assert rep["guardie_paese_fascia"][
        "valutati_dalle_nuove_guardie_senza_offerte_con_paese"] == 1


def test_controprova_registro_e_lei_salvano_paese_e_fascia(con_banco):
    # (i) registry_id (CIK EDGAR) o LEI non-PDL: salvano sia dalla guardia
    # paese sia dalla fascia a >=2 scaglioni
    con = con_banco(
        [_golden("g-cik", "acme.com", trade="Acme", paese=None,
                 reg=("US", "0001327567"),
                 fascia_non_pdl="51-200", fascia_fonte_non_pdl="dichiarato"),
         _golden("g-lei", "beta.com", trade="Beta", paese=None,
                 lei="529900T8BM49AURSDO55", lei_source="gleif",
                 fascia_non_pdl="1-10", fascia_fonte_non_pdl="registro"),
         _golden("g-lei-pdl", "gamma.com", trade="Gamma", paese=None,
                 lei="529900T8BM49AURSDO56", lei_source="pdl")],
        [_pdl("acme.com", "Acme", paese="DE", fascia="1-10"),
         _pdl("beta.com", "Beta", paese="FR", fascia="501-1000"),
         _pdl("gamma.com", "Gamma", paese="FR")],
        offerte=[("g-cik", "US", 10), ("g-lei", "IT", 5), ("g-lei-pdl", "IT", 5)])
    esiti = _esiti(con)
    assert esiti["g-cik"] == ("accettato", "senza_paese_dominio_nome")
    assert esiti["g-lei"] == ("accettato", "senza_paese_dominio_nome")
    assert esiti["g-lei-pdl"] == ("scartato", "paese_pdl_fuori_dalle_offerte")
    rows = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT golden_id, fascia, controprova_identita FROM pdl_match_candidates"
    ).fetchall()}
    # PDL piu' piccola di >=2 scaglioni (1-10 vs 51-200): ammesso ma fascia esclusa
    assert rows["g-cik"] == (None, "registro_concorde")
    # PDL piu' grande (501-1000 vs 1-10): ammesso e fascia conservata
    assert rows["g-lei"] == ("501-1000", "registro_concorde")
    con.close()


def test_controprova_linkedin_non_pdl_e_circolarita(con_banco):
    # (ii) LinkedIn da fonte 'site' uguale dopo normalizzazione: salva;
    # 'ats' specchio di pdl_linkedin_url o fonte 'pdl': NON salva
    li = "https://www.linkedin.com/company/acme-corp/"
    con = con_banco(
        [_golden("g-site", "acme.com", trade="Acme", paese=None,
                 li="http://it.linkedin.com/company/acme-corp", li_source="site"),
         _golden("g-ats", "beta.com", trade="Beta", paese=None,
                 li=li, li_source="ats"),
         _golden("g-pdl", "gamma.com", trade="Gamma", paese=None,
                 li=li, li_source="pdl"),
         _golden("g-div", "delta.com", trade="Delta", paese=None,
                 li="https://www.linkedin.com/company/altra-societa", li_source="site")],
        [_pdl("acme.com", "Acme", paese="US", linkedin=li),
         _pdl("beta.com", "Beta", paese="US", linkedin=li),
         _pdl("gamma.com", "Gamma", paese="US", linkedin=li),
         _pdl("delta.com", "Delta", paese="US", linkedin=li)],
        offerte=[("g-site", "IT", 4), ("g-ats", "IT", 4),
                 ("g-pdl", "IT", 4), ("g-div", "IT", 4)],
        linkedin_membri=[("g-ats", li), ("g-pdl", li)])
    esiti = _esiti(con)
    assert esiti["g-site"] == ("accettato", "senza_paese_dominio_nome")
    assert esiti["g-ats"] == ("scartato", "paese_pdl_fuori_dalle_offerte")
    assert esiti["g-pdl"] == ("scartato", "paese_pdl_fuori_dalle_offerte")
    assert esiti["g-div"] == ("scartato", "paese_pdl_fuori_dalle_offerte")
    cp = dict(con.execute(
        "SELECT golden_id, controprova_identita FROM pdl_match_candidates").fetchall())
    assert cp["g-site"] == "linkedin_non_pdl"
    assert cp["g-ats"] is None
    con.close()


def test_controprova_linkedin_ripiego_ats_specchio_pdl(con_banco):
    # Golden senza linkedin_url proprio (source NULL): _g_cand ripiega su
    # linkedin_url_ats (= pdl_linkedin_url del tenant) -> resta circolare
    con = con_banco(
        [_golden("g-school", "warwick.ac.uk", trade="University of Warwick",
                 paese="GB", paese_source="pdl", li=None, li_source=None)],
        [_pdl("warwick.ac.uk", "university of warwick", paese="GB",
              linkedin="linkedin.com/school/university-of-warwick")],
        offerte=[("g-school", "US", 2)],
        linkedin_membri=[("g-school", "linkedin.com/school/university-of-warwick")])
    assert _esiti(con)["g-school"] == ("scartato", "paese_pdl_fuori_dalle_offerte")
    con.close()


def test_controprova_hq_country_non_pdl_e_circolarita(con_banco):
    # (iii) hq_country da gleif/registry/site concorde col paese PDL salva;
    # 'pdl', 'company_domains' o 'ats' (circolari/deboli) NON salvano
    con = con_banco(
        [_golden("g-gleif", "acme.com", trade="Acme", paese="US", paese_source="gleif"),
         _golden("g-site", "beta.com", trade="Beta", paese="US", paese_source="site"),
         _golden("g-pdl", "gamma.com", trade="Gamma", paese="US", paese_source="pdl"),
         _golden("g-cd", "delta.com", trade="Delta", paese="US", paese_source="company_domains"),
         _golden("g-ats", "epsilon.com", trade="Epsilon", paese="US", paese_source="ats")],
        [_pdl("acme.com", "Acme", paese="US"),
         _pdl("beta.com", "Beta", paese="US"),
         _pdl("gamma.com", "Gamma", paese="US"),
         _pdl("delta.com", "Delta", paese="US"),
         _pdl("epsilon.com", "Epsilon", paese="US")],
        offerte=[(g, "DE", 2) for g in ("g-gleif", "g-site", "g-pdl", "g-cd", "g-ats")])
    esiti = _esiti(con)
    assert esiti["g-gleif"] == ("accettato", None)
    assert esiti["g-site"] == ("accettato", None)
    for g in ("g-pdl", "g-cd", "g-ats"):
        assert esiti[g] == ("scartato", "paese_pdl_fuori_dalle_offerte")
    con.close()


def test_guardia_fascia_ammorbidita_dichiarato_e_paese_in_offerte(con_banco, tmp_path):
    # dialysisclinic.com: scheda sede locale US 11-50 vs gruppo 1001-5000
    # (dichiarato self_declared), paese PDL US nelle offerte -> ammesso,
    # ma fascia PDL esclusa perche' piu' piccola di >=2 scaglioni
    con = con_banco(
        [_golden("6956b95b-446e-57da-a3a8-7ba4bd133dba", "dialysisclinic.com",
                 trade="Careers Dialysisclinic", paese="US", paese_source="pdl",
                 fascia="11-50", fascia_source="pdl",
                 fascia_non_pdl="1001-5000", fascia_fonte_non_pdl="dichiarato")],
        [_pdl("dialysisclinic.com", "dialysis clinic", paese="US",
              fascia="11-50", citta="gaffney")],
        offerte=[("6956b95b-446e-57da-a3a8-7ba4bd133dba", "US", 284)])
    pdl_merge.esegui_match(con, esclusioni=[])
    stato, motivo, fascia, esclusa, ev = con.execute(
        "SELECT status, motivo, fascia, fascia_pdl_esclusa_flag, evidence "
        "FROM pdl_match_candidates WHERE dominio = 'dialysisclinic.com'").fetchone()
    assert (stato, motivo) == ("accettato", None)
    assert fascia is None and esclusa is True
    ev = json.loads(ev)
    assert ev["fascia_pdl_esclusa"] is True
    assert ev["fascia_pdl_originale"] == "11-50"
    assert ev["ammorbidimento_fascia"] == "dichiarato_e_paese_in_offerte"
    assert ev["scheda_sospetta_fascia"] is False
    con.close()
    assert pdl_merge.esporta_accettati(tmp_path)["righe"] == 1
    exp = json.loads((tmp_path / pdl_merge.EXPORT_NOME).read_text().strip())
    assert exp["pdl"]["fascia"] is None
    assert exp["fascia_pdl_esclusa"] is True
    assert exp["offerte_paesi"] == {
        "paesi": "US", "conteggi": "US:284", "paese_pdl_in_offerte": True}

    # stessa fascia PDL piu' grande (10001+ vs 51-200 dichiarato) con paese
    # nelle offerte: ammesso e fascia PDL conservata
    con = con_banco(
        [_golden("g-su", "grande.com", trade="Grande", paese="US",
                 fascia_non_pdl="51-200", fascia_fonte_non_pdl="dichiarato")],
        [_pdl("grande.com", "Grande", paese="US", fascia="10001+")],
        offerte=[("g-su", "US", 10)])
    pdl_merge.esegui_match(con, esclusioni=[])
    assert con.execute(
        "SELECT status, fascia, fascia_pdl_esclusa_flag FROM pdl_match_candidates"
    ).fetchone() == ("accettato", "10001+", False)
    con.close()

    # fascia Golden da 'sito' (non dichiarato) e senza contro-prova: resta scarto
    con = con_banco(
        [_golden("g-sito", "sito.com", trade="Sito", paese="US", paese_source="pdl",
                 fascia_non_pdl="1001-5000", fascia_fonte_non_pdl="sito")],
        [_pdl("sito.com", "Sito", paese="US", fascia="11-50")],
        offerte=[("g-sito", "US", 10)])
    assert _esiti(con)["g-sito"] == ("scartato", "scheda_sospetta_fascia")
    con.close()


def test_guardia_fascia_ammorbidita_paloalto_e_funzioni_pures():
    # paloaltonetworks.com: 10001+ PDL vs 51-200 dichiarato stantio, Golden
    # senza offerte con paese ma hq_country US da EDGAR + CIK -> ammesso
    assert pdl_merge.scheda_sospetta_fascia(
        "51-200", "dichiarato", "10001+", "hq_country_non_pdl", None) is False
    assert pdl_merge.fascia_pdl_da_escludere("1001-5000", "11-50") is True
    assert pdl_merge.fascia_pdl_da_escludere("51-200", "10001+") is False
    assert pdl_merge.fascia_pdl_da_escludere("201-500", "51-200") is False
    assert pdl_merge.paese_nelle_offerte("US", "US:65, BZ:1") is True
    assert pdl_merge.paese_nelle_offerte("LB", "US:65, BZ:1") is False
    assert pdl_merge.paese_nelle_offerte("US", None) is None
    assert pdl_merge.paese_pdl_fuori_dalle_offerte("LB", "US:65", None) is True
    assert pdl_merge.paese_pdl_fuori_dalle_offerte("LB", None, None) is False
    assert pdl_merge.paese_pdl_fuori_dalle_offerte("LB", "US:65", "hq_country_non_pdl") is False


def test_ordine_guardie_paese_offerte(con_banco):
    # paese_non_coincide (guardia 2) vince su paese_pdl_fuori_dalle_offerte
    con = con_banco(
        [_golden("g-ord1", "alpha.com", trade="Alpha", paese="US")],
        [_pdl("alpha.com", "Alpha", paese="IT")],
        offerte=[("g-ord1", "DE", 5)])
    assert _esiti(con)["g-ord1"] == ("scartato", "paese_non_coincide")
    con.close()
    # dominio_non_corrobora (guardia 4) resta prioritaria
    con = con_banco(
        [_golden("g-ord2", "mheducation.com", trade="McGraw Hill", paese=None)],
        [_pdl("mheducation.com", "Connect", paese="US")],
        offerte=[("g-ord2", "IT", 5)])
    assert _esiti(con)["g-ord2"] == ("scartato", "dominio_non_corrobora")
    con.close()


def test_end_to_end_dry_run(con_banco, tmp_path):
    # fixture -> match -> report -> esporta -> applica dry-run: nessun DB,
    # unici file scritti nel workdir (come la prova a secco di domani)
    con = con_banco(
        [_golden("g-acme", "acme.com", trade="Acme Srl"),
         _golden("g-conn", "mheducation.com", trade="McGraw Hill", paese="US"),
         _golden("g-us", "beta.com", trade="Beta Inc", paese="US")],
        [_pdl("acme.com", "Acme"),
         _pdl("beta.com", "Beta", paese="IT"),
         _pdl("mheducation.com", "Connect", paese="US")])
    pdl_merge.esegui_match(con, esclusioni=[])
    con.close()
    risultato = pdl_merge.report(tmp_path)
    assert (tmp_path / "report-pdl.md").is_file()
    assert (tmp_path / "report-pdl.json").is_file()
    assert risultato["copertura"]["match"] == 1  # solo g-acme
    assert any(c["strato"].startswith("C-escluso") for c in risultato["campione"])
    meta = pdl_merge.esporta_accettati(tmp_path)
    assert meta["righe"] == 1
    dry = pdl_merge.applica(tmp_path, "postgresql://127.0.0.1:1/inesistente")
    assert dry["conferma"] is False and dry["da_scrivere"] == {"candidati": 1}
    assert dry["scritti"] is None
    assert (tmp_path / "applica-pdl-dryrun.json").is_file()
    riga = json.loads((tmp_path / pdl_merge.EXPORT_NOME).read_text().strip())
    assert riga["golden_id"] == "g-acme"
    assert riga["provenienza"]["fonte"] == pdl_merge.FONTE
    # versione del dataset (file, byte, data di download) nella provenienza
    assert riga["provenienza"]["dataset"] == aziende_pdl.DATASET
    assert (tmp_path / "report-pdl.json").is_file()
    assert json.loads((tmp_path / "report-pdl.json").read_text())["dataset"] == aziende_pdl.DATASET
