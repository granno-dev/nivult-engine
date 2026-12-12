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
    "primary_domain", "hq_country", "hq_region", "hq_city", "lei",
    "registry_country", "registry_id", "founded_date", "industry",
    "size_range", "linkedin_url",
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
            kind: str = "company") -> tuple:
    rc, ri = reg
    return (gid, f"domain:{dominio}", kind, trade, trade, dominio, paese,
            None, None, None, rc, ri, None, None, None, None)


def _pdl(dominio: str, nome: str, paese: str | None = "IT") -> tuple:
    return (dominio, f"pdl-{dominio}", nome, None, None, None, None,
            paese, None, None, None, pdl_merge.FONTE, "2026-12-11T00:00:00+00:00")


@pytest.fixture
def con_banco(tmp_path):
    """DuckDB con le tabelle dello staging caricate da fixture sintetiche."""
    snap = tmp_path / "snapshot"
    snap.mkdir()

    def prepara(golden: list[tuple], pdl: list[tuple],
                membri: list[tuple] | None = None) -> duckdb.DuckDBPyConnection:
        _scrivi_csv(snap / "golden.csv", GOLDEN_COLS, golden)
        _scrivi_csv(snap / "aziende_pdl.csv", PDL_COLS, pdl)
        _scrivi_csv(snap / "domini_membri.csv", ("golden_id", "dominio"),
                    membri or [])
        con = pdl_merge._apri_duckdb(tmp_path)
        con.execute(f"CREATE OR REPLACE TABLE golden_snapshot AS "
                    f"SELECT * FROM read_csv('{snap / 'golden.csv'}', header=true, all_varchar=true)")
        con.execute(f"CREATE OR REPLACE TABLE aziende_pdl AS "
                    f"SELECT * FROM read_csv('{snap / 'aziende_pdl.csv'}', header=true, all_varchar=true)")
        con.execute(f"CREATE OR REPLACE TABLE domini_membri AS "
                    f"SELECT * FROM read_csv('{snap / 'domini_membri.csv'}', header=true, all_varchar=true)")
        return con

    return prepara


def _esiti(con: duckdb.DuckDBPyConnection) -> dict[str, tuple[str, str | None]]:
    pdl_merge.esegui_match(con)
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
        [_golden("g-wit", "witty.example.com", trade="Witty Software", paese="US")],
        [_pdl("witty.example.com", "Greenhouse Careers Portal", paese="US")])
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


def test_campione_gruppo_senza_paese(con_banco, tmp_path):
    # il campione ha un gruppo a parte (default 20) per i match accettati
    # marcati senza_paese_dominio_nome: Golden senza paese il cui dominio e
    # nome coincidono
    golden = [_golden(f"g-{i}", f"acme{i}.com", trade=f"Acme {i}", paese=None)
              for i in range(25)]
    pdl = [_pdl(f"acme{i}.com", f"Acme {i}", paese="IT") for i in range(25)]
    con = con_banco(golden, pdl)
    pdl_merge.esegui_match(con)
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
    con.execute(pdl_merge._SQL_MATCH_PDL[0])   # _dg
    con.execute(_SQL_BASE_STORICO)
    con.execute(pdl_merge._SQL_MATCH_PDL[1])   # _p_dom
    con.execute(pdl_merge._SQL_MATCH_PDL[2])   # _g_cand
    con.execute(pdl_merge._SQL_MATCH_PDL[3])   # _base (hash join)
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
    pdl_merge.esegui_match(con)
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
