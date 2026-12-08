#!/usr/bin/env python3
"""Banco di gleif_bulk: fixture sintetica in DuckDB in memoria, nessun DB
esterno e nessuna rete. Copre normalizzazione, T0, T1, T2, T3, ambiguita'
e disambiguazione T4, esclusione FUND, nomi generici, LAPSED/BRANCH,
vincolo 1:1, conflitti N:1 e invarianti globali."""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nivult.ats import gleif_bulk
from nivult.ats.registri_imprese import _norm

PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, condizione: bool) -> None:
    if condizione:
        PASSED.append(label)
        print(f"  ok    {label}")
    else:
        FAILED.append(label)
        print(f"  FAIL  {label}")


def _entita(lei, nome, paese, citta, *, categoria="GENERAL", status="ACTIVE",
            reg_status="ISSUED", jurisdiction=None, reg_id=None, reg_id_norm=None):
    return {
        "lei": lei, "legal_name": nome, "legal_name_lang": "en",
        "legal_addr1": None, "legal_city": citta, "legal_region": None,
        "legal_country": paese, "legal_postal": None,
        "hq_addr1": None, "hq_city": citta, "hq_region": None,
        "hq_country": paese, "hq_postal": None,
        "jurisdiction": jurisdiction or paese, "entity_category": categoria,
        "elf_code": None, "entity_status": status, "creation_date": "2010-01-01",
        "expiration_date": None, "expiration_reason": None,
        "successor_lei": None, "successor_name": None,
        "reg_authority_id": None, "reg_entity_id": reg_id,
        "reg_entity_id_norm": reg_id_norm,
        "registration_status": reg_status, "initial_reg_date": None,
        "last_update_date": None,
        "legal_city_norm": gleif_bulk.norm_citta(citta),
        "hq_city_norm": gleif_bulk.norm_citta(citta),
    }


def _golden(gid, nome, *, kind="company", paese=None, citta=None, lei=None,
            reg_country=None, reg_id=None):
    return {
        "golden_id": gid, "canonical_key": f"domain:{gid}.example",
        "entity_kind": kind, "trade_name": nome, "legal_name": None,
        "legal_name_norm": None, "primary_domain": f"{gid}.example",
        "hq_country": paese, "hq_region": None, "hq_city": citta,
        "hq_city_norm": gleif_bulk.norm_citta(citta), "lei": lei,
        "registry_country": reg_country, "registry_id": reg_id,
        "reg_id_norm": gleif_bulk.norm_reg_id(reg_country, reg_id),
        "founded_date": None,
    }


ENTITA = [
    # T1: registro GB
    _entita("LEI-T1", "Acme Manufacturing Ltd", "GB", "London",
            reg_id="05393282", reg_id_norm="05393282"),
    # T2: nome+paese+citta' unici
    _entita("LEI-T2", "Beta Software GmbH", "DE", "Berlin"),
    # T3: nome+paese unici, citta' diversa
    _entita("LEI-T3", "Gamma Consulting SA", "FR", "Paris"),
    # T4 ambiguo: due LEI stesso nome+paese, golden senza citta'
    _entita("LEI-T4A", "Delta Trasporti S.r.l.", "IT", "Roma"),
    _entita("LEI-T4B", "Delta Trasporti SpA", "IT", "Milano"),
    # T4 disambiguato dalla citta'
    _entita("LEI-T5A", "Epsilon Foods Ltd", "GB", "London"),
    _entita("LEI-T5B", "Epsilon Foods plc", "GB", "Manchester"),
    # FUND: escluso dal match per nome anche se tutto combacia
    _entita("LEI-FUND", "Zeta Fund", "LU", "Luxembourg", categoria="FUND"),
    # T5: nome globalmente unico, golden senza paese
    _entita("LEI-T7", "Omikron Biotek AB", "SE", "Stoccolma"),
    # conflitto N:1 per nome: un LEI, due golden identici
    _entita("LEI-T8", "Theta Robotics Inc", "US", "Austin"),
    # nome generico (1 token < 5 caratteri): escluso da T2-T6
    _entita("LEI-T10", "Xylo Ltd", "US", "Boston"),
    # T6 fuzzy: stesso paese+citta', jw >= 0.92, nomi non identici
    _entita("LEI-T14", "Kappa Logistica", "ES", "Madrid"),
    # superato: T1 e T2 dello stesso golden verso LEI diversi
    _entita("LEI-T15", "Iota Holdings Ltd", "GB", "Leeds",
            reg_id="99999999", reg_id_norm="99999999"),
    _entita("LEI-T16", "Iota Systems Ltd", "GB", "London"),
    # conflitto N:1 registro: due golden con la stessa chiave
    _entita("LEI-T17", "Rho Analytics Ltd", "GB", "York",
            reg_id="55555555", reg_id_norm="55555555"),
    # LAPSED ammesso ma marcato; BRANCH marcato
    _entita("LEI-T18", "Mu Textiles AG", "DE", "Berlin", reg_status="LAPSED"),
    _entita("LEI-T19", "Nu Paints SA", "FR", "Lille", categoria="BRANCH"),
    # non ACTIVE: mai candidato
    _entita("LEI-T20", "Xi Robotics GmbH", "DE", "Berlin", status="INACTIVE"),
]

GOLDEN = [
    _golden("g1", "Acme Manufacturing", paese="GB", citta="London",
            reg_country="GB", reg_id="05393282"),
    _golden("g2", "Beta Software", paese="DE", citta="Berlin"),
    _golden("g3", "Gamma Consulting", paese="FR", citta="Lyon"),
    _golden("g4", "Delta Trasporti", paese="IT"),
    _golden("g5", "Epsilon Foods", paese="GB", citta="London"),
    _golden("g6", "Zeta Fund", paese="LU", citta="Luxembourg"),
    _golden("g7", "Omikron Biotek"),
    _golden("g8", "Theta Robotics", paese="US", citta="Austin"),
    _golden("g9", "Theta Robotics LLC", paese="US", citta="Austin"),
    _golden("g10", "Xylo", paese="US", citta="Boston"),
    # unresolved: il T0 lo vede, il match per nome no
    _golden("g11", "Beta Software", kind="unresolved", paese="DE", citta="Berlin",
            lei="LEI-T2"),
    _golden("g12", "Gamma Consulting", paese="DE", lei="LEI-T3"),
    _golden("g13", "Qualcosa SRL", paese="IT", lei="LEI-ASSENTE"),
    _golden("g14", "Kappa Logistics", paese="ES", citta="Madrid"),
    _golden("g15", "Iota Systems", paese="GB", citta="London",
            reg_country="GB", reg_id="99999999"),
    _golden("g16", "Rho Analytics", paese="GB", citta="York",
            reg_country="GB", reg_id="55555555"),
    _golden("g17", "Rho Analytics", paese="GB", citta="York",
            reg_country="GB", reg_id="55555555"),
    _golden("g18", "Mu Textiles", paese="DE", citta="Berlin"),
    _golden("g19", "Nu Paints", paese="FR", citta="Lille"),
    _golden("g20", "Xi Robotics", paese="DE", citta="Berlin"),
    _golden("g21", "Beta Software", kind="unresolved", paese="DE", citta="Berlin"),
    _golden("g22", "Piattaforma Beta", kind="platform", paese="DE"),
]


def _fixture(con: duckdb.DuckDBPyConnection) -> None:
    tipi_e = ", ".join(f"{c} VARCHAR" for c in gleif_bulk.GLEIF_ENTITY_COLUMNS)
    con.execute(f"CREATE TABLE gleif_entities ({tipi_e})")
    con.execute("CREATE TABLE gleif_names (lei VARCHAR, name_norm VARCHAR, "
                "name_type VARCHAR, name_raw VARCHAR)")
    tipi_g = ", ".join(f"{c} VARCHAR" for c in gleif_bulk.GOLDEN_COLUMNS)
    con.execute(f"CREATE TABLE golden_snapshot ({tipi_g})")
    con.execute("CREATE TABLE golden_names (golden_id VARCHAR, name_norm VARCHAR, "
                "source VARCHAR)")
    colonne_e = list(gleif_bulk.GLEIF_ENTITY_COLUMNS)
    con.executemany(
        f"INSERT INTO gleif_entities VALUES ({', '.join('?' * len(colonne_e))})",
        [[e[c] for c in colonne_e] for e in ENTITA])
    con.executemany(
        "INSERT INTO gleif_names VALUES (?, ?, ?, ?)",
        [(e["lei"], gleif_bulk.norm_nome_gleif(e["legal_name"]), "legal", e["legal_name"])
         for e in ENTITA])
    colonne_g = list(gleif_bulk.GOLDEN_COLUMNS)
    con.executemany(
        f"INSERT INTO golden_snapshot VALUES ({', '.join('?' * len(colonne_g))})",
        [[g[c] for c in colonne_g] for g in GOLDEN])
    con.executemany(
        "INSERT INTO golden_names VALUES (?, ?, ?)",
        [(g["golden_id"], gleif_bulk.norm_nome_gleif(g["trade_name"]), "trade_name")
         for g in GOLDEN])


def main() -> int:
    print("== normalizzazione ==")
    check("norm riusa _norm dei registri", gleif_bulk.norm_nome is _norm)
    check("S.r.l. punteggiata tolta",
          gleif_bulk.norm_nome_gleif("Beta Software S.r.l.") == "beta software")
    check("S.A.S. punteggiata tolta", gleif_bulk.norm_nome_gleif("Acme S.A.S.") == "acme")
    check("Pty Ltd tolti", gleif_bulk.norm_nome_gleif("Qantas Airways Pty Ltd")
          == "qantas airways")
    check("sp. z o.o. tolto", gleif_bulk.norm_nome_gleif("Kruk Sp. z o.o.") == "kruk")
    check("caso coperto da _norm invariato",
          gleif_bulk.norm_nome_gleif("Sirio SpA") == _norm("Sirio SpA") == "sirio")
    check("SL senza punti NON tolto (SL Benfica)",
          gleif_bulk.norm_nome_gleif("SL Benfica") == _norm("SL Benfica"))
    check("nome senza forme invariato", gleif_bulk.norm_nome_gleif("Ferrero") == "ferrero")
    check("norm_citta maiuscole/spazi", gleif_bulk.norm_citta("  SAN   Marino ") == "san marino")
    check("norm_citta None", gleif_bulk.norm_citta(None) is None)
    check("reg_id prefisso paese con cifra",
          gleif_bulk.norm_reg_id("DE", "DE-123 456 789") == "123456789")
    check("reg_id CHE non toccato",
          gleif_bulk.norm_reg_id("CH", "CHE-123.456.789") == "CHE123456789")
    check("reg_id GB invariato", gleif_bulk.norm_reg_id("GB", "05393282") == "05393282")
    check("reg_id prefisso paese nel dato",
          gleif_bulk.norm_reg_id("GB", "gb05393282") == "05393282")
    check("generico 1 token < 5", gleif_bulk.nome_generico("xylo") is True)
    check("non generico 5 caratteri", gleif_bulk.nome_generico("acme1") is False)
    check("distintivo 2 token", gleif_bulk.nome_distintivo("beta software") is True)
    check("distintivo >= 8 caratteri", gleif_bulk.nome_distintivo("perugina") is True)
    check("non distintivo", gleif_bulk.nome_distintivo("acme") is False)

    con = duckdb.connect(":memory:")
    _fixture(con)
    esiti = gleif_bulk.esegui_match(con)
    print(f"  esiti: {esiti}")

    def righe(gid):
        return con.execute(
            "SELECT lei, tier, status FROM gleif_match_candidates "
            "WHERE golden_id = ? ORDER BY 1, 2", [gid]).fetchall()

    def uno(gid, lei):
        r = con.execute(
            "SELECT tier, status FROM gleif_match_candidates "
            "WHERE golden_id = ? AND lei = ?", [gid, lei]).fetchall()
        return (r[0][0], r[0][1]) if r else (None, None)

    def conta(where, params=None):
        return con.execute(
            f"SELECT count(*) FROM gleif_match_candidates WHERE {where}",
            params or []).fetchone()[0]

    print("== tier ==")
    check("T1 accettato", uno("g1", "LEI-T1") == ("T1", "accettato"))
    check("T1+T2 stessa coppia: una sola riga", len(righe("g1")) == 1)
    check("T2 accettato", uno("g2", "LEI-T2") == ("T2", "accettato"))
    check("T3 borderline alto", uno("g3", "LEI-T3") == ("T3", "borderline_alto"))
    check("T4 ambiguo: entrambe le coppie scartate",
          uno("g4", "LEI-T4A")[1] == "scartato_ambiguo"
          and uno("g4", "LEI-T4B")[1] == "scartato_ambiguo")
    check("T4 ambiguo: niente accettato", conta("golden_id = 'g4' AND status = 'accettato'") == 0)
    check("T4 disambiguato accettato", uno("g5", "LEI-T5A") == ("T4", "accettato"))
    check("T4 disambiguato: il perdente non e' ambiguo", uno("g5", "LEI-T5B") == (None, None))
    check("FUND escluso dal match per nome", righe("g6") == [])
    check("T5 borderline", uno("g7", "LEI-T7") == ("T5", "borderline"))
    check("conflitto N:1 nome: entrambi conflitto",
          uno("g8", "LEI-T8")[1] == "conflitto_n1" and uno("g9", "LEI-T8")[1] == "conflitto_n1")
    check("conflitto N:1 nome: nessun accettato",
          conta("lei = 'LEI-T8' AND status = 'accettato'") == 0)
    check("nome generico escluso", righe("g10") == [])
    check("T0 coerente", uno("g11", "LEI-T2") == ("T0", "t0_coerente"))
    check("T0 incoerente (paese)", uno("g12", "LEI-T3") == ("T0", "t0_incoerente"))
    check("T0 assente", uno("g13", "LEI-ASSENTE") == ("T0", "t0_assente"))
    check("T6 fuzzy borderline", uno("g14", "LEI-T14") == ("T6", "borderline"))
    check("superato: T1 vince su T2", uno("g15", "LEI-T15") == ("T1", "accettato")
          and uno("g15", "LEI-T16") == ("T2", "superato"))
    check("conflitto N:1 registro: un accettato e un conflitto",
          conta("lei = 'LEI-T17' AND status = 'accettato'") == 1
          and conta("lei = 'LEI-T17' AND tier = 'T1' AND status = 'conflitto_n1'") == 1)
    ev18 = con.execute("SELECT evidence FROM gleif_match_candidates "
                       "WHERE golden_id = 'g18'").fetchone()[0]
    check("LAPSED ammesso e marcato",
          uno("g18", "LEI-T18") == ("T2", "accettato") and "LAPSED" in (ev18 or ""))
    check("BRANCH marcato", uno("g19", "LEI-T19") == ("T2", "accettato"))
    check("non ACTIVE mai candidato", righe("g20") == [])
    check("unresolved escluso dal match per nome", righe("g21") == [])
    check("platform escluso", righe("g22") == [])

    print("== invarianti 1:1 ==")
    check("nessun golden con 2 accettati",
          con.execute("SELECT count(*) FROM (SELECT golden_id FROM gleif_match_candidates "
                      "WHERE status = 'accettato' GROUP BY 1 HAVING count(*) > 1)").fetchone()[0] == 0)
    check("nessun LEI con 2 accettati",
          con.execute("SELECT count(*) FROM (SELECT lei FROM gleif_match_candidates "
                      "WHERE status = 'accettato' GROUP BY 1 HAVING count(*) > 1)").fetchone()[0] == 0)
    check("FUND assente dai tier per nome",
          conta("lei = 'LEI-FUND' AND tier IN ('T2','T3','T4','T5','T6')") == 0)

    print(f"\n{len(PASSED)} ok, {len(FAILED)} falliti")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())