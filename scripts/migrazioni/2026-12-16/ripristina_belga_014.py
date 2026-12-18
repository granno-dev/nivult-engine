"""Ripristino della sola unita' legale belga KBO 014 rimossa per errore il 16/12/2026.

Selettore (solo questa): nel backup della rimozione, `fonte='kbo'`,
`legal_form_code='014'` e `company_id` che inizia per `d19c7c9a`.
Devono essere esattamente 1 riga; le altre 16 escluse (4 KBO senza forma
giuridica, 12 SIRENE 1000/2900) restano fuori e vengono verificate assenti.

Riusa `ripristina_sirene_57`: default DRY-RUN (sola lettura), con `--conferma`
in UNA transazione reinserisce `aziende_registro` (`ON CONFLICT DO NOTHING`
sulla PK `(company_id, fonte)`: la riga `gleif` dello stesso `company_id` non
viene toccata) e i `company_claims` della chiave `registry:BE:<registro_id>`;
in `aziende_dettagli` ripristina SOLO campi oggi NULL (sede e forma GLEIF gia'
valorizzate restano intatte, `hq_da` non viene sovrascritto). Verifica campo
per campo da una SECONDA connessione. Mai stampare nomi o indirizzi.

    PYTHONPATH=src python scripts/migrazioni/2026-12-16/ripristina_belga_014.py
    PYTHONPATH=src python scripts/migrazioni/2026-12-16/ripristina_belga_014.py --conferma
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

ATTESO = 1
BACKUP_DEFAULT = "/mnt/HC_Volume_106941692/baseline/rimozione-pf-registro-20261216-180232.json"


def _base():
    spec = importlib.util.spec_from_file_location(
        "ripristina_sirene_57", Path(__file__).with_name("ripristina_sirene_57.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.ATTESO = ATTESO
    return mod


def carica_backup(percorso: str) -> dict:
    base = _base()
    with open(percorso, encoding="utf-8") as f:
        raw = json.load(f)
    target = [r for r in raw["registro"]
              if r.get("fonte") == "kbo"
              and r.get("legal_form_code") == "014"
              and str(r.get("company_id", "")).startswith("d19c7c9a")]
    if len(target) != ATTESO:
        raise RuntimeError(f"righe target {len(target)} != {ATTESO} — stop")
    escluse = [r for r in raw["registro"] if r not in target
               and (r.get("fonte") == "kbo"
                    or (r.get("legal_form_code") or "").startswith(("1", "2")))]
    if len(escluse) != 16:
        raise RuntimeError(f"escluse {len(escluse)} != 16 — stop")
    t_keys = {base.chiave_entita(r) for r in target}
    e_keys = {base.chiave_entita(r) for r in escluse}
    if t_keys & e_keys:
        raise RuntimeError("entity_key condivisa con le 16 escluse — stop")
    claims = [c for c in raw["claims"] if c["entity_key"] in t_keys]
    cid = str(target[0]["company_id"])
    dettagli = {cid: next(d for d in raw["dettagli"] if str(d["company_id"]) == cid)}
    return {"registro": target, "claims": claims, "dettagli": dettagli,
            "entity_keys": sorted(t_keys), "company_ids": [cid],
            "escluse": [(str(r["company_id"]), r["fonte"]) for r in escluse]}


def pianifica(conn, dati: dict) -> dict:
    base = _base()
    piano = base.pianifica(conn, dati)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""
            SELECT count(*) FROM aziende_registro
             WHERE company_id = ANY(%s::uuid[]) AND fonte = 'kbo'
        """, (dati["company_ids"],))
        reg_kbo = cur.fetchone()["count"]
        cur.execute("""
            SELECT count(*) FROM aziende_registro
             WHERE fonte = 'kbo' AND registro_id = ANY(%s)
        """, ([r["registro_id"] for r in dati["registro"]],))
        kbo_stesso_regid = cur.fetchone()["count"]
        cur.execute("""
            SELECT count(*) FROM aziende_registro ar
              JOIN unnest(%s::uuid[], %s::text[]) AS e(cid, fonte)
                ON ar.company_id = e.cid AND ar.fonte = e.fonte
        """, ([c for c, _ in dati["escluse"]], [f for _, f in dati["escluse"]]))
        escluse_presenti = cur.fetchone()["count"]
    piano["fonte"] = "kbo"
    piano["registro_gia_presenti"] = reg_kbo
    piano["registro_da_inserire"] = ATTESO - reg_kbo
    piano["kbo_stesso_registro_id"] = kbo_stesso_regid
    piano["escluse_16_presenti"] = escluse_presenti
    return piano


def applica(dsn: str, dati: dict) -> dict:
    base = _base()
    base.pianifica = pianifica
    inseriti_reg = 0
    inseriti_claims = 0
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout = '10s'")
        cur.execute("SET LOCAL statement_timeout = '120s'")
        piano = pianifica(conn, dati)
        if (piano["ats_companies_presenti"] != ATTESO
                or piano["kbo_stesso_registro_id"] != piano["registro_gia_presenti"]
                or piano["escluse_16_presenti"] != 0):
            raise RuntimeError(f"stato inatteso prima del ripristino: {piano}")
        for r in dati["registro"]:
            cur.execute(
                "INSERT INTO aziende_registro (" + ", ".join(base.COLONNE_REGISTRO) + ") VALUES ("
                + ", ".join(["%s"] * len(base.COLONNE_REGISTRO)) + ") ON CONFLICT DO NOTHING",
                tuple(base._valore_registro(r, c) for c in base.COLONNE_REGISTRO))
            inseriti_reg += cur.rowcount
        for c in dati["claims"]:
            cur.execute(
                "INSERT INTO company_claims (" + ", ".join(base.COLONNE_CLAIM) + ") VALUES ("
                + ", ".join(["%s"] * len(base.COLONNE_CLAIM)) + ") ON CONFLICT DO NOTHING",
                tuple(base._valore_claim(c, k) for k in base.COLONNE_CLAIM))
            inseriti_claims += cur.rowcount
        for cid in dati["company_ids"]:
            d = dati["dettagli"][cid]
            assegnazioni = ", ".join(
                f"{col} = COALESCE({col}, %s)" for col in base.CAMPI_DETTAGLI)
            cur.execute(
                f"UPDATE aziende_dettagli SET {assegnazioni} WHERE company_id = %s::uuid",
                tuple(d[col] for col in base.CAMPI_DETTAGLI) + (cid,))
            if cur.rowcount != 1:
                raise RuntimeError("riga aziende_dettagli mancante — rollback")
        conn.commit()

    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as verifica:
        verifica.execute("SET TRANSACTION READ ONLY")
        reg_ora = {r["fonte"]: r for r in verifica.execute(
            "SELECT * FROM aziende_registro WHERE company_id = %s::uuid",
            (dati["company_ids"][0],)).fetchall()}
        claims_ora = {str(r["claim_id"]): r for r in verifica.execute(
            "SELECT * FROM company_claims WHERE entity_key = ANY(%s)",
            (dati["entity_keys"],)).fetchall()}
        det_ora = verifica.execute(
            "SELECT * FROM aziende_dettagli WHERE company_id = %s::uuid",
            (dati["company_ids"][0],)).fetchone()
        cur = verifica.execute("""
            SELECT count(*) AS n FROM aziende_registro ar
              JOIN unnest(%s::uuid[], %s::text[]) AS e(cid, fonte)
                ON ar.company_id = e.cid AND ar.fonte = e.fonte
        """, ([c for c, _ in dati["escluse"]], [f for _, f in dati["escluse"]]))
        escluse_dopo = cur.fetchone()["n"]

    diff_reg = base._diff_riga(reg_ora.get("kbo", {}), dati["registro"][0], base.COLONNE_REGISTRO)
    if "kbo" not in reg_ora:
        diff_reg = ["<riga kbo mancante>"]
    diff_claims = {}
    for c in dati["claims"]:
        k = str(c["claim_id"])
        if k not in claims_ora:
            diff_claims[k] = ["<claim mancante>"]
        else:
            d = base._diff_riga(claims_ora[k], c, base.COLONNE_CLAIM)
            if d:
                diff_claims[k] = d
    diff_det = base._diff_riga(det_ora or {}, dati["dettagli"][dati["company_ids"][0]],
                               list(base.CAMPI_DETTAGLI) + ["hq_da"])
    esito = {
        "registro_inseriti": inseriti_reg,
        "registro_gia_presenti": piano["registro_gia_presenti"],
        "claims_inseriti": inseriti_claims,
        "claims_gia_presenti": piano["claims_gia_presenti"],
        "escluse_16_presenti_dopo": escluse_dopo,
        "verifica_seconda_connessione": {
            "registro_uguali": 0 if diff_reg else ATTESO,
            "registro_attesi": ATTESO,
            "claims_uguali": len(dati["claims"]) - len(diff_claims),
            "claims_attesi": len(dati["claims"]),
            "dettagli_campi_diversi": diff_det,
            "gleif_intatta": "gleif" in reg_ora,
        },
    }
    if diff_reg or diff_claims or diff_det or escluse_dopo != 0 or "gleif" not in reg_ora:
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
    print(json.dumps(applica(args.dsn, dati), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
