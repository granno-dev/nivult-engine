#!/usr/bin/env python3
"""Banco di gleif_bulk: fixture sintetica in DuckDB in memoria, nessun DB
esterno e nessuna rete. Copre normalizzazione, T0, T1, T2, T3, ambiguita'
e disambiguazione T4, esclusione FUND, nomi generici, LAPSED/BRANCH,
vincolo 1:1, conflitti N:1 e invarianti globali. Poi gleif_merge: export
dei soli accettati (T3 mai esportato, T4 con n_lei>=5 escluso), rifiuto
senza backup, piano di applicazione puro (guardie canonical/LEI/conflitti,
fill-only di sede/fondazione con disaccordo in evidenza, regione mai
scritta, idempotenza al secondo giro), rollback chirurgico (--annulla) e
le quattro guardie di qualita' QC (10-11/12/2026: registry-id, sede
legale, entita' non ordinarie, dominio non corrobora) con i 7 casi
sbagliati del campione55, 7 positivi e gli esempi dello STOP QC 11/12."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sys
import tempfile
import zipfile
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nivult.ats import gleif_bulk, gleif_merge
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
    # T4 con n_lei >= 5: «Innova» con 5 omonimi in Italia — fuori dal set
    _entita("LEI-IN1", "Innova S.r.l.", "IT", "Roma"),
    _entita("LEI-IN2", "Innova SpA", "IT", "Milano"),
    _entita("LEI-IN3", "Innova S.n.c.", "IT", "Torino"),
    _entita("LEI-IN4", "Innova S.a.s.", "IT", "Napoli"),
    _entita("LEI-IN5", "Innova", "IT", "Bologna"),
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
    # T4 con 5 LEI omonimi: la citta' disambigua ma n_lei >= 5 -> fuori dal set
    _golden("g23", "Innova", paese="IT", citta="Roma"),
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


def _match_finto(lei="LEI-X", tier="T2"):
    return {"golden_id": "g1", "lei": lei, "tier": tier, "confidence": 0.95,
            "evidence": {"nome": "acme"},
            "gleif": {"legal_name": "Acme Ltd", "elf_code": "D1", "entity_category": "GENERAL",
                      "entity_status": "ACTIVE", "registration_status": "ISSUED",
                      "jurisdiction": "GB", "creation_date": "2010-05-01",
                      "hq": {"street": "1 Way", "city": "London", "region": None,
                             "postal_code": "E1", "country": "GB"},
                      "legal": {"street": None, "city": "London", "region": None,
                                "postal_code": None, "country": "GB"}}}


def _stato_base():
    # hq_country GB: le guardie di qualita' (sede legale) richiedono che il
    # paese del Golden coincida col paese legale GLEIF della fixture (GB);
    # i test sul fill-only con Golden vuoto usano _stato_vuoto() + tier T1
    return {"golden_lei": None, "canonical_key": "domain:acme.example",
            "founded_date": None, "hq_country": "GB", "hq_city": None,
            "registry_country": None, "registry_id": None,
            "primary_domain": "acme.example",
            "tenants": [{"id": "t1", "lei": None, "site_domain": "acme.example",
                         "logo_domain": None}],
            "domini_membri": [], "domini_conflitto": set(),
            "altri_golden_con_lei": set(), "lei_in_bilanci": False,
            "schede_esistenti": set(), "elf_nome": "Limited"}


def _stato_vuoto():
    # Golden senza paese/citta'/fondazione: con tier T1 le guardie di
    # qualita' non si applicano e il fill-only resta osservabile
    s = _stato_base()
    s["hq_country"] = None
    return s


def prova_merge(con) -> None:
    print("== export accettati ==")
    righe = gleif_merge.righe_export(con, {"publish_date": "2026-12-08", "sha256": "abc"})
    check("export grezzo: solo accettati (incluso il T4 con n_lei=5)", len(righe) == 8)
    check("export: T3 mai esportato", all(r["tier"] != "T3" for r in righe))
    check("export: solo tier ammessi",
          {r["tier"] for r in righe} <= set(gleif_merge.TIER_AMMESSI))
    check("export: nessun borderline/conflitto nel set",
          all(r["tier"] in ("T1", "T2", "T4") for r in righe))
    r1 = next(r for r in righe if r["golden_id"] == "g1")
    check("export: evidenza e provenienza presenti",
          r1["evidence"].get("reg_id_norm") == "05393282"
          and r1["provenienza"]["sha256"] == "abc")
    check("export: blocchi golden/gleif completi",
          r1["golden"]["canonical_key"] == "domain:g1.example"
          and r1["gleif"]["hq"]["city"] == "London"
          and r1["gleif"]["legal"]["country"] == "GB")
    r23 = next(r for r in righe if r["golden_id"] == "g23")
    check("export grezzo: T4 con n_lei=5 presente e marcato",
          r23["tier"] == "T4" and r23["evidence"].get("n_lei") == 5)
    check("guardia T4: n_lei>=5 riconosciuto, n_lei=2 no",
          gleif_merge.t4_n_lei_alto(r23) is True
          and gleif_merge.t4_n_lei_alto(next(r for r in righe if r["golden_id"] == "g5")) is False
          and gleif_merge.t4_n_lei_alto(r1) is False)

    print("== rifiuto senza backup ==")
    with tempfile.TemporaryDirectory() as tmp:
        vuoto = Path(tmp) / "vuoto.dump"
        vuoto.touch()
        pieno = Path(tmp) / "pieno.dump"
        pieno.write_text("backup")
        for label, percorso in (("mancante", None), ("vuoto", str(vuoto))):
            try:
                gleif_merge.verifica_backup(percorso)
                check(f"backup {label}: rifiutato", False)
            except SystemExit:
                check(f"backup {label}: rifiutato", True)
        check("backup valido accettato",
              gleif_merge.verifica_backup(str(pieno)) == pieno)
        try:
            gleif_merge.applica(Path(tmp), "postgresql://127.0.0.1:1/inesistente",
                                conferma=True, backup_file=None)
            check("--conferma senza backup: rifiutato prima di connessione", False)
        except SystemExit as exc:
            check("--conferma senza backup: rifiutato prima di connessione",
                  "backup" in str(exc).lower())
        try:
            gleif_merge.applica(Path(tmp), "postgresql://127.0.0.1:1/inesistente")
            check("dry-run senza export: rifiutato senza toccare il DB", False)
        except SystemExit as exc:
            check("dry-run senza export: rifiutato senza toccare il DB",
                  "export" in str(exc).lower())
        try:
            gleif_merge.annulla(Path(tmp), "postgresql://127.0.0.1:1/inesistente",
                                conferma=True, backup_file=None)
            check("--annulla --conferma senza backup: rifiutato prima di connessione", False)
        except SystemExit as exc:
            check("--annulla --conferma senza backup: rifiutato prima di connessione",
                  "backup" in str(exc).lower())
        check("annulla: DELETE chirurgica sul marcatore del merge",
              "fonte = 'gleif'" in gleif_merge._SQL_ANNULLA_SCHEDE
              and "evidence ->> 'merge'" in gleif_merge._SQL_ANNULLA_SCHEDE)
        check("annulla: azzera solo lei/lei_source marcati gleif:bulk",
              all("lei_source = %s" in sql and "lei = NULL" in sql
                  for sql in (gleif_merge._SQL_ANNULLA_ATS, gleif_merge._SQL_ANNULLA_DOMINI)))

    print("== piano di applicazione ==")
    p = gleif_merge.piano_match(_match_finto(), _stato_base())
    check("piano base: applica via tenant", p["esito"] == "applica" and p["via"] == "tenant")
    check("piano base: set lei + scheda",
          p["set_lei"] == ("ats", "t1") and p["scheda"]["registro_id"] == "LEI-X")
    p = gleif_merge.piano_match(_match_finto(tier="T1"), _stato_vuoto())
    check("scheda: Golden NULL -> sede HQ e founded riempiti, website mai",
          p["scheda"]["city"] == "London" and p["scheda"]["country"] == "GB"
          and p["scheda"]["founded"] == "2010-05-01"
          and p["scheda"]["website"] is None and p["scheda"]["status"] == "active")
    check("scheda: campi 'riempito' e marcatore del merge in evidenza",
          p["campi"]["hq_country"] == "riempito" and p["campi"]["hq_city"] == "riempito"
          and p["campi"]["founded_date"] == "riempito"
          and p["scheda"]["evidence"]["merge"] == "gleif:bulk"
          and "gleif_disaccordi" not in p["scheda"]["evidence"])
    p = gleif_merge.piano_match(_match_finto(), _stato_base())
    check("scheda: anagrafica di registro sempre da GLEIF (decisione 3)",
          p["scheda"]["legal_name"] == "Acme Ltd"
          and p["scheda"]["legal_form_code"] == "D1"
          and p["scheda"]["legal_form"] == "Limited")
    s2 = _stato_base()
    s2["founded_date"] = "1999-01-01"
    p2 = gleif_merge.piano_match(_match_finto(), s2)
    check("scheda: founded diversa NON scritta, disaccordo in evidenza",
          p2["scheda"]["founded"] is None
          and p2["campi"]["founded_date"] == "omesso_disaccordo"
          and p2["scheda"]["evidence"]["gleif_disaccordi"]["founded_date"]
          == {"golden": "1999-01-01", "gleif": "2010-05-01"})

    print("== regole fase B: fill-only, disaccordi, regione ==")
    s = _stato_base()
    s["hq_country"] = "gb"
    p = gleif_merge.piano_match(_match_finto(), s)
    check("paese uguale (case-insensitive): confermato e riscritto",
          p["scheda"]["country"] == "GB" and p["campi"]["hq_country"] == "confermato")
    s = _stato_base()
    s["hq_country"] = "KY"
    # cross-country sede operativa vs legale: il fill-only e' osservabile
    # solo via T1 — un T2 con questa forma oggi cade per la guardia QC 2
    p = gleif_merge.piano_match(_match_finto(tier="T1"), s)
    check("paese diverso (sede operativa GB vs legale KY): omesso + disaccordo",
          p["scheda"]["country"] is None
          and p["campi"]["hq_country"] == "omesso_disaccordo"
          and p["scheda"]["evidence"]["gleif_disaccordi"]["hq_country"]
          == {"golden": "KY", "gleif": "GB"})
    s = _stato_base()
    s["hq_city"] = "LONDON"
    p = gleif_merge.piano_match(_match_finto(), s)
    check("citta' uguale normalizzata: confermata",
          p["scheda"]["city"] == "London" and p["campi"]["hq_city"] == "confermato")
    s = _stato_base()
    s["hq_city"] = "Manchester"
    p = gleif_merge.piano_match(_match_finto(), s)
    check("citta' diversa: omessa + disaccordo, il paese NULL si riempie lo stesso",
          p["scheda"]["city"] is None and p["scheda"]["country"] == "GB"
          and "hq_city" in p["scheda"]["evidence"]["gleif_disaccordi"])
    check("solo citta' omessa: via/CAP restano (il paese e' scritto)",
          p["scheda"]["street"] == "1 Way" and p["scheda"]["postal_code"] == "E1")
    s = _stato_base()
    s["founded_date"] = "2010-05-01"
    p = gleif_merge.piano_match(_match_finto(), s)
    check("fondazione stesso giorno: confermata",
          p["scheda"]["founded"] == "2010-05-01"
          and p["campi"]["founded_date"] == "confermato")
    m = _match_finto()
    m["gleif"]["hq"]["region"] = "GB-ENG"
    p = gleif_merge.piano_match(m, _stato_base())
    check("regione GLEIF (ISO-3166-2) mai scritta",
          p["scheda"]["region"] is None and p["campi"]["hq_region"] == "omesso_regione")
    s = _stato_base()
    s["hq_country"] = "KY"
    s["hq_city"] = "Manchester"
    p = gleif_merge.piano_match(_match_finto(tier="T1"), s)
    check("paese+citta' omessi: anche via/CAP omessi, tutto in evidenza",
          p["scheda"]["street"] is None and p["scheda"]["postal_code"] is None
          and set(p["scheda"]["evidence"]["gleif_disaccordi"]) == {"hq_country", "hq_city"})

    print("== stretta T4 (decisione 4) ==")
    m = _match_finto()
    m["tier"] = "T4"
    m["evidence"] = {"nome": "innova", "n_lei": 15}
    check("T4 con n_lei>=5: salta anche se tutto il resto e' pulito",
          gleif_merge.piano_match(m, _stato_base())["motivo"] == "t4_n_lei_alto")
    m["evidence"]["n_lei"] = 4
    s_innova = _stato_base()
    s_innova["primary_domain"] = "innova.example"
    check("T4 con n_lei<5: passa",
          gleif_merge.piano_match(m, s_innova)["esito"] == "applica")

    print("== idempotenza della scheda (decisione 1) ==")
    s = _stato_base()
    s["hq_country"] = "GB"
    s["hq_city"] = "London"
    s["founded_date"] = "2010-05-01"
    p1 = gleif_merge.piano_match(_match_finto(), _stato_base())
    p2 = gleif_merge.piano_match(_match_finto(), s)
    check("secondo giro (Golden gia' coi valori GLEIF): stessa scheda, zero disaccordi",
          p2["esito"] == "applica"
          and all(p2["scheda"][k] == p1["scheda"][k]
                  for k in ("country", "city", "founded", "street", "postal_code",
                            "legal_name", "registro_id", "legal_form_code"))
          and "gleif_disaccordi" not in p2["scheda"]["evidence"]
          and all(v == "confermato" for k, v in p2["campi"].items() if k != "hq_region"))

    s = _stato_base()
    s["golden_lei"] = "LEI-ALTRO"
    check("salta: LEI diverso sul Golden",
          gleif_merge.piano_match(_match_finto(), s)["motivo"] == "lei_diverso_sul_golden")
    s = _stato_base()
    s["canonical_key"] = "registry:GB:05393282"
    check("salta: canonical non di dominio (golden_id cambierebbe)",
          gleif_merge.piano_match(_match_finto(), s)["motivo"] == "canonical_non_domain")
    s = _stato_base()
    s["canonical_key"] = "lei:LEI-X"
    check("canonical lei:<LEI> gia' presente: applica",
          gleif_merge.piano_match(_match_finto(), s)["esito"] == "applica")
    s = _stato_base()
    s["altri_golden_con_lei"] = {"g-altro"}
    check("salta: LEI gia' su un altro Golden",
          gleif_merge.piano_match(_match_finto(), s)["motivo"] == "lei_su_altro_golden")
    s = _stato_base()
    s["lei_in_bilanci"] = True
    check("salta: LEI in bilanci (claims ESEF si attaccherebbero)",
          gleif_merge.piano_match(_match_finto(), s)["motivo"] == "lei_in_bilanci")
    s["golden_lei"] = "LEI-X"
    check("LEI in bilanci ma gia' nel build via ATS: non blocca",
          gleif_merge.piano_match(_match_finto(), s)["esito"] == "applica")
    s["bilanci_da_fuori"] = True
    check("salta: riga ESEF fuori dal build entrerebbe col nostro LEI",
          gleif_merge.piano_match(_match_finto(), s)["motivo"] == "lei_in_bilanci")
    s = _stato_base()
    s["altri_senza_golden"] = True
    check("salta: LEI su righe senza Golden (entrerebbero nel build)",
          gleif_merge.piano_match(_match_finto(), s)["motivo"] == "lei_altrove_non_risolta")
    s = _stato_base()
    s["domini_conflitto"] = {"acme.example"}
    check("salta: dominio del tenant in conflitto LEI",
          gleif_merge.piano_match(_match_finto(), s)["motivo"] == "conflitto_dominio_lei")

    s = _stato_base()
    s["tenants"] = [{"id": "t1", "lei": "LEI-ALTRO", "site_domain": "acme.example",
                     "logo_domain": None},
                    {"id": "t2", "lei": None, "site_domain": "acme2.example",
                     "logo_domain": None}]
    p = gleif_merge.piano_match(_match_finto(), s)
    check("tenant con LEI diverso mai toccato: scelto l'altro",
          p["esito"] == "applica" and p["tenant_id"] == "t2")
    s["domini_conflitto"] = {"acme2.example"}
    p = gleif_merge.piano_match(_match_finto(), s)
    check("tutti i tenant sporchi: salta", p["esito"] == "salta")

    s = _stato_base()
    s["tenants"] = []
    s["domini_membri"] = [{"domain": "acme.example", "lei": None}]
    p = gleif_merge.piano_match(_match_finto(), s)
    check("golden senza tenant: solo LEI sul dominio, niente scheda",
          p["esito"] == "applica" and p["via"] == "dominio"
          and p["set_lei"] == ("dominio", "acme.example") and p["scheda"] is None)

    print("== idempotenza ==")
    s = _stato_base()
    s["tenants"] = [{"id": "t1", "lei": "LEI-X", "site_domain": "acme.example",
                     "logo_domain": None}]
    s["schede_esistenti"] = {"t1"}
    check("secondo giro: invariato, zero azioni",
          gleif_merge.piano_match(_match_finto(), s)["esito"] == "invariato")
    s["schede_esistenti"] = set()
    p = gleif_merge.piano_match(_match_finto(), s)
    check("lei gia' sul tenant: solo la scheda mancante",
          p["esito"] == "applica" and p["set_lei"] is None and p["scheda"] is not None)
    s = _stato_base()
    s["tenants"] = [{"id": "t1", "lei": None, "site_domain": "a.example", "logo_domain": None},
                    {"id": "t2", "lei": "LEI-X", "site_domain": "b.example", "logo_domain": None}]
    s["schede_esistenti"] = {"t2"}
    check("il tenant col LEI vince sempre (stessa scelta al secondo giro)",
          gleif_merge.piano_match(_match_finto(), s)["esito"] == "invariato")

    print("== export su file (workdir finto) ==")
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        (workdir / "meta").mkdir()
        (workdir / "meta" / "download-meta.json").write_text(
            json.dumps({"publish_date": "2026-12-08", "url": "https://example.test/x.zip"}))
        (workdir / "meta" / "sha256.txt").write_text("deadbeef  gleif-lei2.csv.zip\n")
        con_file = duckdb.connect(str(workdir / "gleif.duckdb"))
        _fixture(con_file)
        gleif_bulk.esegui_match(con_file)
        con_file.close()
        meta = gleif_merge.esporta_accettati(workdir)
        check("export file: 7 righe, 1:1", meta["righe"] == 7)
        check("export file: il T4 con n_lei=5 e' escluso e contato",
              meta["esclusi_t4_n_lei"] == 1)
        scritte = [json.loads(x) for x in (workdir / "export-accettati.jsonl")
                   .read_text().splitlines()]
        check("export file: T3 mai esportato",
              all(r["tier"] in ("T1", "T2", "T4") for r in scritte))
        check("export file: g23 (Innova, 5 omonimi) non nel set",
              all(r["golden_id"] != "g23" for r in scritte))
        check("export file: provenienza da meta",
              scritte[0]["provenienza"]["sha256"] == "deadbeef"
              and scritte[0]["provenienza"]["publish_date"] == "2026-12-08")


def prova_guardie() -> None:
    """Ridisegno 09/12/2026: LEI solo chiave forte + guardie della prova a
    secco. Senza DB."""
    print("== ridisegno: scheda gleif:bulk e guardie ==")
    check("scheda_gleif_bulk: marcatore json (dict e testo)",
          gleif_merge.scheda_gleif_bulk("gleif", {"merge": "gleif:bulk"}) is True
          and gleif_merge.scheda_gleif_bulk("gleif", '{"merge": "gleif:bulk"}') is True)
    check("scheda_gleif_bulk: no per altre fonti/evidenze",
          gleif_merge.scheda_gleif_bulk("edgar", {"merge": "gleif:bulk"}) is False
          and gleif_merge.scheda_gleif_bulk("gleif", None) is False
          and gleif_merge.scheda_gleif_bulk("gleif", "rotto") is False)
    check("marcatore unico fra modulo e risoluzione",
          gleif_merge.LEI_SOURCE == gleif_merge.GLEIF_BULK_MARKER == "gleif:bulk")
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        export = workdir / gleif_merge.EXPORT_NOME
        export.write_text("{}\n")
        try:
            gleif_merge.verifica_report_prova(workdir, export)
            check("guardia --applica: report mancante rifiutato", False)
        except SystemExit:
            check("guardia --applica: report mancante rifiutato", True)
        # generato_at relativo a ORA: la guardia dell'eta' (24h) si applica
        # al report buono; quello "vecchio" sotto resta fuori eta' comunque
        report = {"generato_at": (dt.datetime.now(dt.UTC)
                                  - dt.timedelta(hours=1)).isoformat(),
                  "disegno": "nuovo",
                  "completo": True, "invarianti_zero": True,
                  "export_sha256": gleif_merge._sha256_file(export)}
        for label, modifica in (
                ("disegno vecchio", {"disegno": "vecchio"}),
                ("su campione", {"completo": False}),
                ("invarianti non zero", {"invarianti_zero": False}),
                ("export diverso", {"export_sha256": "0" * 64}),
                ("vecchio report", {"generato_at": "2026-11-01T00:00:00+00:00"})):
            (workdir / gleif_merge.REPORT_PROVA_NOME).write_text(
                json.dumps({**report, **modifica}))
            try:
                gleif_merge.verifica_report_prova(workdir, export)
                check(f"guardia --applica: {label} rifiutato", False)
            except SystemExit:
                check(f"guardia --applica: {label} rifiutato", True)
        (workdir / gleif_merge.REPORT_PROVA_NOME).write_text(json.dumps(report))
        check("guardia --applica: report valido accettato",
              gleif_merge.verifica_report_prova(workdir, export)["disegno"] == "nuovo")
        # applica si rifiuta prima di connettersi: export presente, no report
        (workdir / gleif_merge.REPORT_PROVA_NOME).unlink()
        try:
            gleif_merge.applica(workdir, "postgresql://127.0.0.1:1/inesistente")
            check("applica senza report: rifiutata prima della connessione", False)
        except SystemExit as exc:
            check("applica senza report: rifiutata prima della connessione",
                  "prova-risoluzione" in str(exc))


def _match_caso(*, tier="T2", categoria="GENERAL", paese_legale, paese_hq=None):
    """Un match tipo riga del campione55: stessa forma di _match_finto con
    paese legale/HQ e categoria GLEIF del caso in esame."""
    m = _match_finto(tier=tier)
    m["gleif"]["entity_category"] = categoria
    m["gleif"]["legal"]["country"] = paese_legale
    m["gleif"]["hq"]["country"] = paese_legale if paese_hq is None else paese_hq
    return m


def _stato_caso(*, paese="GB", reg=None, dominio="acme.example", tenants=None):
    # dominio di default che corrobora il nome della fixture («acme»): le
    # guardie 1-3 si testano da sole, la 4 non deve interferire
    s = _stato_base()
    s["hq_country"] = paese
    s["canonical_key"] = "domain:caso.example"
    if reg:
        s["registry_country"], s["registry_id"] = reg
    if tenants is not None:
        s["tenants"] = tenants
    elif dominio is not None:
        s["primary_domain"] = dominio
        s["tenants"] = [{"id": "t1", "lei": None, "site_domain": dominio,
                         "logo_domain": None}]
    return s


def prova_guardie_qualita() -> None:
    """Le tre guardie QC (STOP 10/12/2026): i 7 match chiaramente sbagliati
    del campione55 cadono per la guardia giusta, 7 dei 47 giusti passano."""
    print("== guardie di qualita' QC 10/12/2026 ==")
    gm = gleif_merge
    # i 7 match SBAGLIATI del campione55 (verdetti-campione55.md): ognuno
    # deve essere scartato dalla guardia prevista
    casi = [
        ("Air Products: controllata PL, HQ globale US, golden US (T4)",
         _match_caso(tier="T4", paese_legale="PL", paese_hq="US"),
         _stato_caso(paese="US"), gm.MOTIVO_SEDE_LEGALE),
        ("Browns: golden gia' registrato GB:LP005426, capogruppo KY (T2)",
         _match_caso(paese_legale="KY", paese_hq="GB"),
         _stato_caso(reg=("GB", "LP005426")), gm.MOTIVO_GOLDIA_REGISTRATO),
        ("AVEVA: golden gia' registrato GB:05249855, 'group' omonimo (T2)",
         _match_caso(paese_legale="GB"),
         _stato_caso(reg=("GB", "05249855")), gm.MOTIVO_GOLDIA_REGISTRATO),
        ("Sanbruno: ca.gov sporco su ente statale (T2)",
         _match_caso(paese_legale="US", categoria="RESIDENT_GOVERNMENT_ENTITY"),
         _stato_caso(paese="US", dominio="ca.gov"), gm.MOTIVO_ENTITA_NON_ORDINARIA),
        ("Petroineos: golden gia' registrato GB:05310655, Jersey (T2)",
         _match_caso(paese_legale="JE"),
         _stato_caso(reg=("GB", "05310655")), gm.MOTIVO_GOLDIA_REGISTRATO),
        ("LayerZero: golden gia' registrato CA:13558479, BVI (T2)",
         _match_caso(paese_legale="VG"),
         _stato_caso(reg=("CA", "13558479")), gm.MOTIVO_GOLDIA_REGISTRATO),
        ("Zimmer PT: sede legale BE su golden US/Warsaw (T2)",
         _match_caso(paese_legale="BE", paese_hq="US"),
         _stato_caso(paese="US"), gm.MOTIVO_SEDE_LEGALE),
    ]
    for label, m, s, atteso in casi:
        p = gm.piano_match(m, s)
        check(f"guardia negativa: {label}",
              p["esito"] == "salta" and p["motivo"] == atteso)

    # positivi: 7 dei 47 GIUSTI del campione55 devono continuare a passare
    positivi = [
        ("random40_01 Maximind (T2 US/US)",
         _match_caso(paese_legale="US"), _stato_caso(paese="US")),
        ("random40_05 netzsch (T2 DE/DE)",
         _match_caso(paese_legale="DE"), _stato_caso(paese="DE")),
        ("random40_23 Keyrus (T2 FR/FR)",
         _match_caso(paese_legale="FR"), _stato_caso(paese="FR")),
        ("random40_02 urbanchain (T1 su registro GB)",
         _match_caso(tier="T1", paese_legale="GB"),
         _stato_caso(paese="GB", reg=("GB", "10771684"))),
        ("random40_09 Paddle (T1 su registro GB)",
         _match_caso(tier="T1", paese_legale="GB"),
         _stato_caso(paese="GB", reg=("GB", "05734810"))),
        ("borderline_05 1PACT (T1 su registro FR)",
         _match_caso(tier="T1", paese_legale="FR"),
         _stato_caso(paese="FR", reg=("FR", "817786395"))),
        ("random40_38 growmodo (T2 DE/DE)",
         _match_caso(paese_legale="DE"), _stato_caso(paese="DE")),
    ]
    for label, m, s in positivi:
        p = gm.piano_match(m, s)
        check(f"guardia positiva: {label} resta applica",
              p["esito"] == "applica" and p.get("via") == "tenant")

    # T1 passa anche senza registry: il match di registro resta l'unico
    # canale sempre ammesso (giurisdizione verificata dal matcher T1)
    p = gm.piano_match(_match_caso(tier="T1", paese_legale="GB"),
                       _stato_caso(paese="GB"))
    check("guardia: T1 senza registry sul golden resta applica",
          p["esito"] == "applica")
    # Golden senza paese: nessun match per nome (nemmeno same-country)
    p = gm.piano_match(_match_caso(paese_legale="US"),
                       _stato_caso(paese=None))
    check("guardia: golden senza paese -> nessun match per nome",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_SEDE_LEGALE)
    # entita' GLEIF senza paese legale: non verificabile, scartata
    p = gm.piano_match(_match_caso(paese_legale=None), _stato_caso(paese="US"))
    check("guardia: entita' GLEIF senza paese legale -> scartata",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_SEDE_LEGALE)
    # paesi normalizzati (case/spazi) coincidono
    p = gm.piano_match(_match_caso(paese_legale="us"), _stato_caso(paese=" US "))
    check("guardia: paesi normalizzati coincidono",
          p["esito"] == "applica")
    # altre categorie non ordinarie e domini istituzionali
    for cat in ("BRANCH", "FUND", "SOLE_PROPRIETOR", "INTERNATIONAL_ORGANIZATION"):
        p = gm.piano_match(_match_caso(paese_legale="GB", categoria=cat),
                           _stato_caso(paese="GB"))
        check(f"guardia: categoria {cat} esclusa dal match per nome",
              p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_ENTITA_NON_ORDINARIA)
    m = _match_caso(paese_legale="US")
    s = _stato_caso(paese="US",
                    tenants=[{"id": "t1", "lei": None, "site_domain": None,
                              "logo_domain": "uni.example.edu"}])
    check("guardia: logo_domain .edu -> entita' non ordinaria",
          gm.piano_match(m, s)["motivo"] == gm.MOTIVO_ENTITA_NON_ORDINARIA)
    m = _match_caso(paese_legale="GB")
    s = _stato_caso(paese="GB", dominio="dwp.gov.uk")
    check("guardia: dominio gov.uk -> entita' non ordinaria",
          gm.piano_match(m, s)["motivo"] == gm.MOTIVO_ENTITA_NON_ORDINARIA)
    m = _match_caso(paese_legale="FR")
    s = _stato_caso(paese="FR", dominio="impots.gouv.fr")
    check("guardia: dominio .gouv.fr -> entita' non ordinaria",
          gm.piano_match(m, s)["motivo"] == gm.MOTIVO_ENTITA_NON_ORDINARIA)


def prova_guardia_dominio() -> None:
    """Guardia 4 «dominio non corrobora» (STOP QC 11/12/2026: «Connect»
    mheducation.com -> Connect Holding LLC). Sempre sui T4, sui T2 a un
    solo token; la SLD deve contenere un token >= 4 del nome agganciato,
    esserne contenuta nel nome compattato, o iniziarne l'acronimo (>= 3).
    Solo restrittiva: senza di essa l'insieme applica non si riduce."""
    print("== guardia 4: dominio non corrobora (QC 11/12/2026) ==")
    gm = gleif_merge

    def match_nome(*, tier="T2", nome, paese_legale="US"):
        m = _match_caso(tier=tier, paese_legale=paese_legale)
        m["evidence"]["nome"] = nome
        return m

    # esempi attesi dal capocantiere: tutti passano
    passano = [
        ("ticket.se", "ticket privatresor", "T2"),      # SLD contiene «ticket»
        ("sglcarbon.com", "sgl carbon", "T4"),          # SLD contiene «carbon»
        ("nexus-ag.de", "nexus", "T2"),                 # trattino: nexusag ⊇ nexus
        ("wsschaefer.com", "schaefer", "T2"),           # SLD contiene «schaefer»
        ("fricke.de", "fricke", "T2"),                  # holding gia' tolto da _norm
        ("attainoutcomes.com", "attain", "T2"),         # other: Attain
        ("codev.com", "codev", "T2"),                   # other: CoDev
        ("aac-usa.com", "advanced automation corporation", "T4"),  # acronimo aac
        ("usfoods.com", "us foods", "T2"),              # SLD contiene «foods»
    ]
    for dominio, nome, tier in passano:
        p = gm.piano_match(match_nome(tier=tier, nome=nome),
                           _stato_caso(paese="US", dominio=dominio))
        check(f"guardia dominio: {dominio} <- {nome} ({tier}) resta applica",
              p["esito"] == "applica" and p.get("via") == "tenant")

    # il difetto del QC: nome generico monoparola, dominio che non c'entra
    p = gm.piano_match(match_nome(tier="T4", nome="connect"),
                       _stato_caso(paese="US", dominio="mheducation.com"))
    check("guardia dominio: mheducation.com <- connect (T4) escluso",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_DOMINIO_NON_CORROBORA)
    p = gm.piano_match(match_nome(nome="connect"),
                       _stato_caso(paese="US", dominio="mheducation.com"))
    check("guardia dominio: mheducation.com <- connect (T2 1 token) escluso",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_DOMINIO_NON_CORROBORA)
    # T2 a piu' token: la guardia non si applica, anche col dominio strano
    p = gm.piano_match(match_nome(nome="connect learning"),
                       _stato_caso(paese="US", dominio="mheducation.com"))
    check("guardia dominio: T2 multi-token non toccato",
          p["esito"] == "applica")
    # stopword: «the connect» e' un token solo dopo aver tolto «the»
    p = gm.piano_match(match_nome(nome="the connect"),
                       _stato_caso(paese="US", dominio="caso.example"))
    check("guardia dominio: stopword tolte (the connect = 1 token) escluso",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_DOMINIO_NON_CORROBORA)
    # Golden senza dominio: escluso quando la guardia si applica
    def stato_senza_dominio():
        s = _stato_caso(paese="US", dominio=None)
        s["primary_domain"] = None
        s["tenants"] = []
        return s

    p = gm.piano_match(match_nome(tier="T4", nome="connect"),
                       stato_senza_dominio())
    check("guardia dominio: T4 senza dominio del Golden escluso",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_DOMINIO_NON_CORROBORA)
    p = gm.piano_match(match_nome(nome="nexus"), stato_senza_dominio())
    check("guardia dominio: T2 1 token senza dominio escluso",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_DOMINIO_NON_CORROBORA)
    # T1: mai toccato dalla guardia (canale registry-id)
    p = gm.piano_match(match_nome(tier="T1", nome="connect"),
                       _stato_caso(paese="US", dominio="mheducation.com"))
    check("guardia dominio: T1 mai toccato",
          p["esito"] == "applica")

    # monotonia (solo restrittiva): togliendo la guardia 4 ogni applica
    # nuovo resta applica vecchio — su una griglia tier x nome x dominio
    griglia = [
        ("T1", "connect", "mheducation.com"), ("T1", "sirio", "caso.example"),
        ("T2", "connect", "mheducation.com"), ("T2", "connect", "connect.com"),
        ("T2", "sirio", "caso.example"), ("T2", "nexus", "nexus-ag.de"),
        ("T2", "the hulk", "hulk.example"), ("T2", "us foods", "usfoods.com"),
        ("T4", "connect", "mheducation.com"), ("T4", "connect", "connect.com"),
        ("T4", "sirio", "caso.example"), ("T4", "aac", "aac-usa.com"),
        ("T4", "delta", None),
        ("T4", "hdfc bank", "bank.in"), ("T4", "hdfc bank", "hdfc.bank.in"),
        ("T2", "mechanics bank", "mechanicsbank.com"),
        ("T4", "first american bank", "firstambank.com"),
        ("T4", "first bank trust", "bankeasy.com"),
        ("T2", "seokratie", "seokratie.de"),
        ("T2", "abercrombie fitch", "abercrombie.com"),
    ]

    def _piano_griglia(con_guardia):
        originale = gm.guardie_qualita_nome
        if not con_guardia:
            gm.guardie_qualita_nome = (
                lambda m, s: originale(m, s, guardia_dominio=False))
        try:
            esiti = {}
            for tier, nome, dominio in griglia:
                m = match_nome(tier=tier, nome=nome)
                if nome == "seokratie":
                    m["evidence"].update(match_su="other",
                                         tipo_altro_nome="PREVIOUS_LEGAL_NAME")
                    m["gleif"]["legal_name"] = "Dziki Investment GmbH"
                if nome == "abercrombie fitch":
                    m["evidence"].update(match_su="other",
                                         tipo_altro_nome="PREVIOUS_LEGAL_NAME")
                    m["gleif"]["legal_name"] = "ABERCROMBIE & FITCH MANAGEMENT CO."
                if dominio is None:
                    s = stato_senza_dominio()
                else:
                    s = _stato_caso(paese="US", dominio=dominio)
                esiti[(tier, nome, dominio)] = gm.piano_match(m, s)["esito"]
            return esiti
        finally:
            gm.guardie_qualita_nome = originale

    con_guardia = _piano_griglia(True)
    senza_guardia = _piano_griglia(False)
    check("monotonia guardia dominio: applica nuovo ⊆ applica vecchio",
          {k for k, v in con_guardia.items() if v == "applica"}
          <= {k for k, v in senza_guardia.items() if v == "applica"})


def prova_stretta_generici_ed_ex_nome() -> None:
    """Seconda stretta QC 11/12/2026: token generici non corroborano (a) e
    match su ex ragione sociale PREVIOUS_LEGAL_NAME (b). Solo restrittiva."""
    print("== seconda stretta: token generici ed ex ragione sociale ==")
    gm = gleif_merge

    def match_nome(*, tier="T2", nome, legale, dominio_paese="US",
                   match_su=None, tipo_altro=None):
        m = _match_caso(tier=tier, paese_legale=dominio_paese)
        m["evidence"]["nome"] = nome
        m["gleif"]["legal_name"] = legale
        if match_su:
            m["evidence"]["match_su"] = match_su
        if tipo_altro:
            m["evidence"]["tipo_altro_nome"] = tipo_altro
        return m

    # (a) token generici: bank.in non corrobora HDFC BANK; mechanicsbank si'
    p = gm.piano_match(
        match_nome(tier="T4", nome="hdfc bank", legale="HDFC BANK LIMITED"),
        _stato_caso(paese="US", dominio="bank.in"))
    check("generici: bank.in <- HDFC BANK LIMITED (T4) escluso",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_DOMINIO_NON_CORROBORA)
    p = gm.piano_match(
        match_nome(tier="T2", nome="hdfc bank", legale="HDFC BANK LIMITED"),
        _stato_caso(paese="US", dominio="bank.in"))
    check("generici: bank.in <- HDFC BANK (T2 multi-token) resta applica",
          p["esito"] == "applica")
    p = gm.piano_match(
        match_nome(tier="T4", nome="hdfc bank", legale="HDFC BANK LIMITED"),
        _stato_caso(paese="US", dominio="hdfc.bank.in"))
    check("generici: hdfc.bank.in <- HDFC BANK LIMITED (T4) escluso (SLD bank condivisa)",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_DOMINIO_NON_CORROBORA)
    p = gm.piano_match(
        match_nome(tier="T4", nome="mechanics bank", legale="Mechanics Bank"),
        _stato_caso(paese="US", dominio="mechanicsbank.com"))
    check("generici: mechanicsbank.com <- Mechanics Bank passa (token mechanics)",
          p["esito"] == "applica")
    # firstambank.com: «first», «american», «bank» sono tutti generici; la
    # SLD «firstambank» non e' contenuta in «firstamericanbank» e non inizia
    # con l'acronimo «fab» -> l'esito prodotto dalla regola e' ESCLUSO.
    p = gm.piano_match(
        match_nome(tier="T4", nome="first american bank", legale="First American Bank"),
        _stato_caso(paese="US", dominio="firstambank.com"))
    check("generici: firstambank.com <- First American Bank escluso (esito regola)",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_DOMINIO_NON_CORROBORA)
    p = gm.piano_match(
        match_nome(tier="T4", nome="first bank trust", legale="FIRST BANK & TRUST"),
        _stato_caso(paese="US", dominio="bankeasy.com"))
    check("generici: bankeasy.com <- FIRST BANK & TRUST escluso (sacrificio accettato)",
          p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_DOMINIO_NON_CORROBORA)
    check("generici: token distintivo e SLD >= 5 non generica",
          gm.dominio_corrobora_nome("acme", ["acme", "software"]) is True
          and gm.dominio_corrobora_nome("acmesoftware", ["software"]) is False
          and gm.dominio_corrobora_nome("myacme", ["acme", "software"]) is True
          and gm.dominio_corrobora_nome("software", ["acme", "software"]) is False)

    # (b) match su ex ragione sociale (PREVIOUS_LEGAL_NAME): il dominio deve
    # corroborare il nome legale ATTUALE (T2 e T4)
    esclusi_ex = [
        ("Seokratie", "seokratie", "seokratie.de", "Dziki Investment GmbH", "T2"),
        ("Seokratie", "seokratie", "seokratie.de", "Dziki Investment GmbH", "T4"),
        ("Harklinikken", "h rklinikken", "harklinikken.com", "MH-Investment 1 ApS", "T4"),
        ("Boardtalk", "boardtalk", "boardtalk.se", "AB SoLiamo", "T2"),
        ("Prepaypower", "prepaypower", "prepaypower.ie", "Yuno LIMITED", "T2"),
        ("Eurail", "eurail b v", "eurail.com", "Interrail B.V.", "T2"),
        ("Tbibank", "tbi bank", "tbibank.bg", "ТИ БИ АЙ Банк", "T2"),
        ("T2 multi-token ex nome", "seokratie holdings", "seokratie.de",
         "Dziki Investment GmbH", "T2"),
    ]
    for label, nome, dominio, legale, tier in esclusi_ex:
        p = gm.piano_match(
            match_nome(tier=tier, nome=nome, legale=legale,
                       match_su="other", tipo_altro="PREVIOUS_LEGAL_NAME"),
            _stato_caso(paese="US", dominio=dominio))
        check(f"ex nome: {label} ({tier}, {dominio} -> {legale}) escluso",
              p["esito"] == "salta" and p["motivo"] == gm.MOTIVO_EX_NOME_NON_CORROBORA)

    salvi_ex = [
        ("Abercrombie & Fitch", "abercrombie fitch", "abercrombie.com",
         "ABERCROMBIE & FITCH MANAGEMENT CO.", "T4"),
        ("GE Healthcare", "ge healthcare", "gehealthcare.com",
         "GE HEALTHCARE TECHNOLOGIES INC.", "T4"),
        ("Väsbyhem", "v sbyhem", "vasbyhem.se", "Aktiebolaget Väsbyhem", "T2"),
    ]
    for label, nome, dominio, legale, tier in salvi_ex:
        p = gm.piano_match(
            match_nome(tier=tier, nome=nome, legale=legale,
                       match_su="other", tipo_altro="PREVIOUS_LEGAL_NAME"),
            _stato_caso(paese="US", dominio=dominio))
        check(f"ex nome: {label} ({tier}, {dominio}) resta applica",
              p["esito"] == "applica")

    # un nome d'uso (TRADING_OR_OPERATING_NAME) o un match sul legale attuale
    # non sono ex ragioni sociali: non scatta ex_nome_non_corrobora
    p = gm.piano_match(
        match_nome(tier="T2", nome="nome storico", legale="Dziki Investment GmbH",
                   match_su="other", tipo_altro="TRADING_OR_OPERATING_NAME"),
        _stato_caso(paese="US", dominio="dziki.pl"))
    check("ex nome: TRADING_OR_OPERATING_NAME non attiva la guardia 4b",
          p["esito"] == "applica")
    p = gm.piano_match(
        match_nome(tier="T2", nome="acme", legale="Acme GmbH",
                   match_su="legal", tipo_altro="PREVIOUS_LEGAL_NAME"),
        _stato_caso(paese="US", dominio="acme.de"))
    check("ex nome: match_su=legal non attiva la guardia 4b",
          p["esito"] == "applica")

    # arricchimento da zip GLEIF in streaming: legal vs previous vs trading
    # (precedenza al nome d'uso) e LEI fuori export ignorati
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        header = ["lei", "Entity.LegalName",
                  "Entity.OtherEntityNames.OtherEntityName.1",
                  "Entity.OtherEntityNames.OtherEntityName.1.type",
                  "Entity.OtherEntityNames.OtherEntityName.2",
                  "Entity.OtherEntityNames.OtherEntityName.2.type"]
        dati = [
            ["LEI-1", "Dziki Investment GmbH", "Seokratie GmbH", "PREVIOUS_LEGAL_NAME", "", ""],
            ["LEI-2", "SoLiamo AB", "Boardtalk AB", "PREVIOUS_LEGAL_NAME",
             "Boardtalk AB", "TRADING_OR_OPERATING_NAME"],
            ["LEI-3", "Acme GmbH", "Acme AG", "PREVIOUS_LEGAL_NAME", "", ""],
            ["LEI-FUORI", "Altro SpA", "Seokratie", "PREVIOUS_LEGAL_NAME", "", ""],
        ]
        with zipfile.ZipFile(workdir / gm.ZIP_GLEIF_NOME, "w") as zf:
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(header)
            w.writerows(dati)
            zf.writestr("gleif.csv", buf.getvalue())
        righe = [
            {"lei": "LEI-1", "tier": "T2",
             "evidence": {"nome": "seokratie"},
             "gleif": {"legal_name": "Dziki Investment GmbH"}},
            {"lei": "LEI-2", "tier": "T2",
             "evidence": {"nome": "boardtalk"},
             "gleif": {"legal_name": "SoLiamo AB"}},
            {"lei": "LEI-3", "tier": "T2",
             "evidence": {"nome": "acme"},
             "gleif": {"legal_name": "Acme GmbH"}},
            {"lei": "LEI-1", "tier": "T1", "evidence": {}, "gleif": {}},
        ]
        gm._arricchisci_match_su(workdir, righe)
        check("zip streaming: Seokratie e' other/PREVIOUS_LEGAL_NAME",
              righe[0]["evidence"].get("match_su") == "other"
              and righe[0]["evidence"].get("tipo_altro_nome") == "PREVIOUS_LEGAL_NAME")
        check("zip streaming: precedenza TRADING su PREVIOUS a parita' di norm",
              righe[1]["evidence"].get("match_su") == "other"
              and righe[1]["evidence"].get("tipo_altro_nome") == "TRADING_OR_OPERATING_NAME")
        check("zip streaming: stesso nome normalizzato del legale -> match_su=legal",
              righe[2]["evidence"].get("match_su") == "legal"
              and "tipo_altro_nome" not in righe[2]["evidence"])
        check("zip streaming: T1 senza nome non toccato",
              righe[3]["evidence"] == {})


def main() -> int:
    prova_guardie()
    prova_guardie_qualita()
    prova_guardia_dominio()
    prova_stretta_generici_ed_ex_nome()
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
    check("T4 con 5 omonimi: il matcher accetta (n_lei=5), l'export esclude",
          uno("g23", "LEI-IN1") == ("T4", "accettato"))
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

    prova_merge(con)

    print(f"\n{len(PASSED)} ok, {len(FAILED)} falliti")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())