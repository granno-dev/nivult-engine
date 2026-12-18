"""Ripristino delle 57 unita' legali SIRENE rimosse per errore il 16/12/2026.

Selettore (solo queste): nel backup della rimozione, `fonte='sirene'`,
`status` NULL e `legal_form_code` che NON inizia per '1' o '2'. Le altre 17
righe del backup (5 KBO, 12 SIRENE 1000/2900) restano escluse.

Default DRY-RUN (sola lettura). Con `--conferma`, in UNA transazione:
1. reinserisce `aziende_registro` coi valori del backup (`ON CONFLICT DO
   NOTHING`: riporta quante righe erano gia' tornate per mano dell'arricchimento);
2. reinserisce i `company_claims` delle sole 57 chiavi
   `registry:<country>:<registro_id>` (`ON CONFLICT DO NOTHING`), dopo aver
   verificato che non siano condivise con le 17 escluse;
3. in `aziende_dettagli` ripristina SOLO i campi azzerati dalla rimozione
   (`legal_name`, `legal_form`, `legal_form_code`, `registration_id`,
   `hq_street`, `hq_full_address`, `hq_zipcode`, `hq_latitude`, `hq_longitude`)
   e solo dove oggi sono ancora NULL; `hq_da` torna `'sirene'` solo se oggi e'
   NULL o `'offerte'` e si sta ripristinando una `hq_street` NULL dalla SIRENE.
   `status` in `aziende_registro` resta NULL com'era nel backup;
4. da una SECONDA connessione verifica 57/57 e confronta campo per campo col
   backup. Mai stampare nomi o indirizzi nei log: solo conteggi e id.

    PYTHONPATH=src python scripts/migrazioni/2026-12-16/ripristina_sirene_57.py
    PYTHONPATH=src python scripts/migrazioni/2026-12-16/ripristina_sirene_57.py --conferma
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

ATTESO = 57
BACKUP_DEFAULT = "/mnt/HC_Volume_106941692/baseline/rimozione-pf-registro-20261216-180232.json"

COLONNE_REGISTRO = (
    "company_id", "fonte", "legal_name", "registro_id", "legal_form_code",
    "legal_form", "street", "postal_code", "city", "region", "country",
    "latitude", "longitude", "founded", "website", "categoria", "status",
    "fetched_at", "evidence",
)
COLONNE_CLAIM = (
    "claim_id", "entity_key", "attribute", "value_type", "value_json",
    "value_text", "value_num", "value_date", "value_bool", "source",
    "source_record_id", "source_snapshot", "status", "verification",
    "priority", "confidence", "completeness", "observed_at", "ingested_at",
    "normalization_version", "value_hash", "evidence",
)
CAMPI_DETTAGLI = (
    "legal_name", "legal_form", "legal_form_code", "registration_id",
    "hq_street", "hq_full_address", "hq_zipcode", "hq_latitude", "hq_longitude",
)


def carica_backup(percorso: str) -> dict:
    with open(percorso, encoding="utf-8") as f:
        raw = json.load(f)
    target = [r for r in raw["registro"]
              if r.get("fonte") == "sirene"
              and r.get("status") is None
              and not (r.get("legal_form_code") or "").startswith(("1", "2"))]
    escluse = [r for r in raw["registro"] if r not in target]
    if len(target) != ATTESO:
        raise RuntimeError(f"righe target {len(target)} != {ATTESO} — stop")
    t_cids = {str(r["company_id"]) for r in target}
    e_cids = {str(r["company_id"]) for r in escluse}
    t_keys = {chiave_entita(r) for r in target}
    e_keys = {chiave_entita(r) for r in escluse}
    if len(t_cids) != ATTESO or (t_cids & e_cids) or (t_keys & e_keys):
        raise RuntimeError("company_id o entity_key duplicati/condivisi con le 17 escluse — stop")
    claims = [c for c in raw["claims"] if c["entity_key"] in t_keys]
    dettagli = {str(d["company_id"]): d for d in raw["dettagli"] if str(d["company_id"]) in t_cids}
    if set(dettagli) != t_cids:
        raise RuntimeError("dettagli mancanti nel backup per alcune delle 57 — stop")
    return {"registro": target, "claims": claims, "dettagli": dettagli,
            "entity_keys": sorted(t_keys), "company_ids": sorted(t_cids)}


def chiave_entita(r: dict) -> str:
    return f"registry:{r['country']}:{r['registro_id']}"


def _uguale(attuale, atteso) -> bool:
    if attuale is None or atteso is None:
        return attuale is None and atteso is None
    if isinstance(attuale, UUID):
        return str(attuale) == str(atteso)
    if isinstance(attuale, datetime):
        return attuale == datetime.fromisoformat(str(atteso))
    if isinstance(attuale, date):
        return attuale == date.fromisoformat(str(atteso))
    if isinstance(attuale, Decimal):
        return attuale == Decimal(str(atteso))
    if isinstance(attuale, float):
        return attuale == float(atteso)
    if isinstance(attuale, (dict, list)):
        return attuale == atteso
    return attuale == atteso


def _diff_riga(attuale: dict, atteso: dict, colonne) -> list[str]:
    return [c for c in colonne if not _uguale(attuale.get(c), atteso.get(c))]


def _valore_registro(r: dict, col: str):
    v = r.get(col)
    if col == "evidence" and v is not None:
        return Jsonb(v)
    return v


def _valore_claim(c: dict, col: str):
    v = c.get(col)
    if col in ("value_json", "evidence") and v is not None:
        return Jsonb(v)
    if col == "value_num" and v is not None:
        return Decimal(str(v))
    return v


def pianifica(conn, dati: dict) -> dict:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""
            SELECT count(*) FROM aziende_registro
             WHERE company_id = ANY(%s::uuid[]) AND fonte = 'sirene'
        """, (dati["company_ids"],))
        reg_presenti = cur.fetchone()["count"]
        cur.execute("""
            SELECT count(*) FROM aziende_registro
             WHERE fonte = 'sirene' AND registro_id = ANY(%s)
        """, ([r["registro_id"] for r in dati["registro"]],))
        sirene_per_regid = cur.fetchone()["count"]
        cur.execute("SELECT count(*) FROM ats_companies WHERE id = ANY(%s::uuid[])",
                    (dati["company_ids"],))
        ats_presenti = cur.fetchone()["count"]
        cur.execute("SELECT count(*) FROM company_claims WHERE entity_key = ANY(%s)",
                    (dati["entity_keys"],))
        claims_presenti = cur.fetchone()["count"]
        cur.execute("""
            SELECT count(*) FROM aziende_dettagli
             WHERE company_id = ANY(%s::uuid[])
               AND (legal_name IS NOT NULL OR legal_form IS NOT NULL
                    OR legal_form_code IS NOT NULL OR registration_id IS NOT NULL
                    OR hq_street IS NOT NULL OR hq_full_address IS NOT NULL
                    OR hq_zipcode IS NOT NULL OR hq_latitude IS NOT NULL
                    OR hq_longitude IS NOT NULL)
        """, (dati["company_ids"],))
        dettagli_gia_valorizzati = cur.fetchone()["count"]
    return {
        "aziende_registro": len(dati["registro"]),
        "registro_gia_presenti": reg_presenti,
        "registro_da_inserire": len(dati["registro"]) - reg_presenti,
        "sirene_stesso_registro_id": sirene_per_regid,
        "ats_companies_presenti": ats_presenti,
        "company_claims_backup": len(dati["claims"]),
        "claims_gia_presenti": claims_presenti,
        "claims_da_inserire": len(dati["claims"]) - claims_presenti,
        "dettagli_righe": len(dati["dettagli"]),
        "dettagli_con_campi_gia_valorizzati": dettagli_gia_valorizzati,
    }


def applica(dsn: str, dati: dict) -> dict:
    inseriti_reg = 0
    inseriti_claims = 0
    dettagli_aggiornati = 0
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout = '10s'")
        cur.execute("SET LOCAL statement_timeout = '120s'")
        piano = pianifica(conn, dati)
        if piano["ats_companies_presenti"] != ATTESO or piano["sirene_stesso_registro_id"] != piano["registro_gia_presenti"]:
            raise RuntimeError(f"stato inatteso prima del ripristino: {piano}")
        for r in dati["registro"]:
            cur.execute(
                "INSERT INTO aziende_registro (" + ", ".join(COLONNE_REGISTRO) + ") VALUES ("
                + ", ".join(["%s"] * len(COLONNE_REGISTRO)) + ") ON CONFLICT DO NOTHING",
                tuple(_valore_registro(r, c) for c in COLONNE_REGISTRO))
            inseriti_reg += cur.rowcount
        for c in dati["claims"]:
            cur.execute(
                "INSERT INTO company_claims (" + ", ".join(COLONNE_CLAIM) + ") VALUES ("
                + ", ".join(["%s"] * len(COLONNE_CLAIM)) + ") ON CONFLICT DO NOTHING",
                tuple(_valore_claim(c, k) for k in COLONNE_CLAIM))
            inseriti_claims += cur.rowcount
        for cid in dati["company_ids"]:
            d = dati["dettagli"][cid]
            cur.execute("""
                UPDATE aziende_dettagli
                   SET legal_name = CASE WHEN legal_name IS NULL THEN %s ELSE legal_name END,
                       legal_form = CASE WHEN legal_form IS NULL THEN %s ELSE legal_form END,
                       legal_form_code = CASE WHEN legal_form_code IS NULL THEN %s ELSE legal_form_code END,
                       registration_id = CASE WHEN registration_id IS NULL THEN %s ELSE registration_id END,
                       hq_street = CASE WHEN hq_street IS NULL THEN %s ELSE hq_street END,
                       hq_full_address = CASE WHEN hq_full_address IS NULL THEN %s ELSE hq_full_address END,
                       hq_zipcode = CASE WHEN hq_zipcode IS NULL THEN %s ELSE hq_zipcode END,
                       hq_latitude = CASE WHEN hq_latitude IS NULL THEN %s ELSE hq_latitude END,
                       hq_longitude = CASE WHEN hq_longitude IS NULL THEN %s ELSE hq_longitude END,
                       hq_da = CASE WHEN (hq_da IS NULL OR hq_da = 'offerte')
                                    AND hq_street IS NULL AND %s::text IS NOT NULL
                                   THEN %s ELSE hq_da END
                 WHERE company_id = %s::uuid
            """, (
                d["legal_name"], d["legal_form"], d["legal_form_code"], d["registration_id"],
                d["hq_street"], d["hq_full_address"], d["hq_zipcode"],
                d["hq_latitude"], d["hq_longitude"],
                d["hq_street"], d["hq_da"], cid,
            ))
            if cur.rowcount != 1:
                raise RuntimeError("riga aziende_dettagli mancante — rollback")
            dettagli_aggiornati += cur.rowcount
        conn.commit()

    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as verifica:
        verifica.execute("SET TRANSACTION READ ONLY")
        reg_ora = {str(r["company_id"]): r for r in verifica.execute("""
            SELECT * FROM aziende_registro
             WHERE company_id = ANY(%s::uuid[]) AND fonte = 'sirene'
        """, (dati["company_ids"],)).fetchall()}
        claims_ora = {str(r["claim_id"]): r for r in verifica.execute("""
            SELECT * FROM company_claims WHERE entity_key = ANY(%s)
        """, (dati["entity_keys"],)).fetchall()}
        det_ora = {str(r["company_id"]): r for r in verifica.execute("""
            SELECT * FROM aziende_dettagli WHERE company_id = ANY(%s::uuid[])
        """, (dati["company_ids"],)).fetchall()}

    diff_reg = {}
    for r in dati["registro"]:
        cid = str(r["company_id"])
        if cid not in reg_ora:
            diff_reg[cid] = ["<riga mancante>"]
            continue
        d = _diff_riga(reg_ora[cid], r, COLONNE_REGISTRO)
        if d:
            diff_reg[cid] = d
    diff_claims = {}
    for c in dati["claims"]:
        cid = str(c["claim_id"])
        if cid not in claims_ora:
            diff_claims[cid] = ["<claim mancante>"]
            continue
        d = _diff_riga(claims_ora[cid], c, COLONNE_CLAIM)
        if d:
            diff_claims[cid] = d
    diff_det = {}
    for cid, d in dati["dettagli"].items():
        if cid not in det_ora:
            diff_det[cid] = ["<dettaglio mancante>"]
            continue
        campi = list(CAMPI_DETTAGLI) + ["hq_da"]
        diff = _diff_riga(det_ora[cid], d, campi)
        if diff:
            diff_det[cid] = diff

    esito = {
        "registro_inseriti": inseriti_reg,
        "registro_gia_presenti": piano["registro_gia_presenti"],
        "claims_inseriti": inseriti_claims,
        "claims_gia_presenti": piano["claims_gia_presenti"],
        "dettagli_aggiornati": dettagli_aggiornati,
        "verifica_seconda_connessione": {
            "registro_uguali": ATTESO - len(diff_reg),
            "registro_attesi": ATTESO,
            "claims_uguali": len(dati["claims"]) - len(diff_claims),
            "claims_attesi": len(dati["claims"]),
            "dettagli_uguali": ATTESO - len(diff_det),
            "dettagli_attesi": ATTESO,
        },
    }
    if diff_reg or diff_claims or diff_det:
        esito["diff_registro_ids"] = sorted(diff_reg)
        esito["diff_claims_ids"] = sorted(diff_claims)
        esito["diff_dettagli"] = {k: v for k, v in sorted(diff_det.items())}
        raise RuntimeError("verifica post-commit con differenze: " + json.dumps(esito))
    return esito


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--conferma", action="store_true",
                    help="scrive davvero (default: dry-run in sola lettura)")
    ap.add_argument("--backup", default=BACKUP_DEFAULT)
    ap.add_argument("--dsn", default=os.environ.get("ATS_DATABASE_URL"))
    args = ap.parse_args(argv)
    if not args.dsn:
        ap.error("ATS_DATABASE_URL o --dsn obbligatorio")

    dati = carica_backup(args.backup)
    with psycopg.connect(args.dsn, row_factory=dict_row) as conn:
        if not args.conferma:
            conn.execute("SET TRANSACTION READ ONLY")
        piano = pianifica(conn, dati)
    print(json.dumps({
        "modalita": "CONFERMA" if args.conferma else "DRY-RUN",
        **piano,
        "company_ids": dati["company_ids"],
    }, ensure_ascii=False))
    if not args.conferma:
        return 0
    esito = applica(args.dsn, dati)
    print(json.dumps(esito, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
