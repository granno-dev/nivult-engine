"""Scrittura delle schede UK/FR confermate dalla bonifica v4 (17/12/2026).

Perimetro: candidati CONFERMATA (944) + omonimi CONFERMATA (105) meno ARBURG
(98927eda-c46d-5fe5-9fcf-4b73a8012d40, escluso dopo lettura del capocantiere):
943 candidati + 104 omonimi, 69 in comune con lo stesso numero -> 978 golden
distinti.

Scrive `aziende_registro` e `ats_companies` con le stesse chiavi, colonne e
regola di selezione fra schede di `nivult.ats.registri_imprese` (PK
`(company_id, fonte)`; `aziende_dettagli.SQL_REGISTRO` con GLEIF primo e poi
`fetched_at DESC`), con `evidence` contenente le prove indipendenti e il
marcatore `bonifica_ukfr4`.

Regole:
- Riempie dove manca: scheda assente -> INSERT; stesso numero -> riempie solo
  i campi vuoti (mai sovrascrivere un valore non vuoto con uno diverso).
- Omonimi con scheda precedente a numero diverso: sostituisce SOLO se la
  vecchia scheda e' dello stesso registro (`companies_house` per GB, `sirene`
  per FR) e rimuove i claim emessi dal vecchio numero su quel tenant.
- Mai sovrascrivere numeri di altri paesi o di altre fonti (es. KBO belga di
  Eiffage, GLEIF) e mai toccare golden quarantined (es. McLaren Racing Ltd).
- Niente sede/CAP/via senza fonte di registro nello stock; niente website
  inventato (come `_gb`/`_fr`).
- Nessuna persona fisica / EI (`nature_juridique` 1*/2*, entrepreneur
  individuel): escluse e contate (0 nel perimetro v4).

DEFAULT: dry-run. Per scrivere: `--esegui --attese N`. Prima di scrivere salva
un backup compresso 0600 su /mnt/HC_Volume_106941692/ delle righe toccate.
`--annulla <backup.jsonl.gz>` ripristina lo stato precedente.

Uso:
  python scripts/scrivi_registri_ukfr.py --attese 1229
  python scripts/scrivi_registri_ukfr.py --attese 1229 --esegui
  python scripts/scrivi_registri_ukfr.py --annulla /mnt/HC_Volume_106941692/backups/registri-ukfr/scrivi-....jsonl.gz
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from registri_ukfr_comune import (
    BACKUP_DIR_DEFAULT,
    COLONNE_REG,
    LOTTO,
    MARCATORE,
    annulla_backup,
    carica_risolti,
    mappa_tenant,
    normalize_registry_id,
    rinfresca_dettagli_registro,
    risolvi_file,
    salva_backup,
)

CAMPI_RIEMPIMENTO = ("legal_name", "legal_form_code", "legal_form", "street",
                     "postal_code", "city", "region", "country", "founded",
                     "categoria", "status")


def _vuoto(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _scheda_cambiata(esistente: dict, nuova: dict) -> bool:
    for k in CAMPI_RIEMPIMENTO:
        if _vuoto(esistente.get(k)) and not _vuoto(nuova.get(k)):
            return True
    ev_vecchia = esistente.get("evidence") or {}
    if isinstance(ev_vecchia, str):
        ev_vecchia = json.loads(ev_vecchia)
    return not (ev_vecchia.get(MARCATORE) is True
                and len(ev_vecchia.get("prove") or []) >= len(nuova.get("prove") or []))


def piano_per_tenant(item: dict, esistenti: list[dict]) -> dict:
    """Decisione pura per un tenant: insert / riempi / sostituisci / invariato / salta."""
    fonte = item["fonte"]
    nuova = dict(item["scheda"])
    nuova_id = item["numero"]
    stessa = [r for r in esistenti if r["fonte"] == fonte]
    altra_con_stesso_id = [
        r for r in esistenti
        if r["fonte"] != fonte and r.get("country") == item["paese"]
        and normalize_registry_id(r.get("country"), r.get("registro_id") or "")
        and normalize_registry_id(r["country"], r["registro_id"])[1] == nuova_id
    ]
    if altra_con_stesso_id:
        return {"azione": "salta", "motivo": "stesso_numero_su_altra_fonte",
                "fonte_altra": altra_con_stesso_id[0]["fonte"]}

    if not stessa:
        if not any(nuova.get(k) for k in ("street", "city", "legal_form", "founded", "categoria")):
            return {"azione": "salta", "motivo": "scheda_senza_dati"}
        return {"azione": "insert", "scheda": nuova, "fonte": fonte}

    vecchia = stessa[0]
    vecchio_id = normalize_registry_id(vecchia.get("country") or item["paese"],
                                       vecchia.get("registro_id") or "")
    if vecchio_id and vecchio_id[1] == nuova_id:
        if not _scheda_cambiata(vecchia, nuova):
            return {"azione": "invariato", "fonte": fonte}
        merged = dict(vecchia)
        for k in CAMPI_RIEMPIMENTO:
            if _vuoto(merged.get(k)) and not _vuoto(nuova.get(k)):
                merged[k] = nuova[k]
        ev_prec = vecchia.get("evidence") or {}
        if isinstance(ev_prec, str):
            ev_prec = json.loads(ev_prec)
        merged["evidence"] = {**ev_prec, **item["evidence"]}
        return {"azione": "riempi", "scheda": merged, "prima": vecchia, "fonte": fonte}

    if not item["is_omonimo"]:
        return {"azione": "salta", "motivo": "numero_diverso_non_omonimo",
                "vecchio_id": vecchia.get("registro_id")}
    nuova["evidence"] = {**item["evidence"],
                         "sostituisce": {"fonte": fonte, "registro_id": vecchia.get("registro_id")}}
    return {"azione": "sostituisci", "scheda": nuova, "prima": vecchia, "fonte": fonte,
            "vecchio_id": vecchia.get("registro_id")}


def _sql_insert_registro() -> str:
    colonne = [c for c in COLONNE_REG if c != "fetched_at"]
    vals = ", ".join(f"%({k})s" for k in colonne)
    vals = vals.replace("%(company_id)s", "%(company_id)s::uuid")
    vals = vals.replace("%(evidence)s", "%(evidence)s::jsonb")
    return f"INSERT INTO aziende_registro ({', '.join(colonne)}) VALUES ({vals})"


def _sql_update_registro() -> str:
    colonne = [c for c in COLONNE_REG if c not in ("company_id", "fonte", "fetched_at")]
    sets = ", ".join(f"{k} = %({k})s" + ("::jsonb" if k == "evidence" else "")
                     for k in colonne)
    return (f"UPDATE aziende_registro SET {sets}, fetched_at = now() "
            "WHERE company_id = %(company_id)s::uuid AND fonte = %(fonte)s")


def _params_registro(company_id: str, fonte: str, scheda: dict, evidence: dict) -> dict:
    p = {k: scheda.get(k) for k in COLONNE_REG}
    p.update({"company_id": company_id, "fonte": fonte,
              "evidence": json.dumps(evidence, ensure_ascii=False)})
    return p


def raccogli(c, risolti: dict[str, dict]) -> dict:
    g2c, comp = mappa_tenant(c, list(risolti))
    stati_golden = {}
    if risolti:
        for gid, st in c.execute(
                "SELECT golden_id::text, status FROM companies_golden "
                "WHERE golden_id::text = ANY(%s)", (sorted(risolti),)).fetchall():
            stati_golden[gid] = st
    cids = sorted({cid for gid in risolti for cid, _ in g2c.get(gid, [])})
    reg_per_c: dict[str, list[dict]] = {}
    for i in range(0, len(cids), 500):
        blocco = cids[i:i + 500]
        cur = c.cursor()
        cur.execute("SELECT * FROM aziende_registro WHERE company_id::text = ANY(%s) "
                    "ORDER BY company_id, fonte", (blocco,))
        colonne = [d.name for d in cur.description]
        for raw in cur.fetchall():
            row = dict(zip(colonne, raw))
            reg_per_c.setdefault(str(row["company_id"]), []).append(row)

    operazioni: list[dict] = []
    saltati: list[dict] = []
    toccati: set[str] = set()
    for gid, item in sorted(risolti.items()):
        if stati_golden.get(gid) == "quarantined":
            saltati.append({"golden_id": gid, "company": item["company"],
                            "motivo": "golden_quarantined"})
            continue
        membri = [cid for cid, ls in g2c.get(gid, []) if ls == "active"]
        if not membri:
            saltati.append({"golden_id": gid, "company": item["company"],
                            "motivo": "nessun_tenant_attivo"})
            continue
        for cid in membri:
            ac = comp.get(cid)
            if ac is None:
                saltati.append({"golden_id": gid, "company": item["company"],
                                "motivo": "company_id_assente"})
                continue
            esito = piano_per_tenant(item, reg_per_c.get(cid, []))
            if esito["azione"] == "salta":
                saltati.append({"golden_id": gid, "company": item["company"],
                                "company_id": cid, "motivo": esito["motivo"]})
                continue
            if esito["azione"] != "invariato" or _company_da_aggiornare(ac, item, esito):
                toccati.add(cid)
            operazioni.append({"golden_id": gid, "company_id": cid, "item": item,
                               "ac": ac, **esito})
    dettagli = []
    if toccati:
        cur = c.cursor()
        cur.execute("SELECT * FROM aziende_dettagli WHERE company_id::text = ANY(%s) "
                    "ORDER BY company_id", (sorted(toccati),))
        colonne = [d.name for d in cur.description]
        dettagli = [dict(zip(colonne, raw)) for raw in cur.fetchall()]

    vecchi_claim_keys = sorted({
        f"{op['fonte']}:{op['vecchio_id']}:{op['company_id']}"
        for op in operazioni if op["azione"] == "sostituisci"
    })
    claims_vecchi: list[dict] = []
    for i in range(0, len(vecchi_claim_keys), 500):
        blocco = vecchi_claim_keys[i:i + 500]
        cur = c.cursor()
        cur.execute("SELECT * FROM company_claims WHERE source IN ('companies_house','sirene') "
                    "AND source_record_id = ANY(%s) ORDER BY claim_id", (blocco,))
        colonne = [d.name for d in cur.description]
        claims_vecchi.extend(dict(zip(colonne, raw)) for raw in cur.fetchall())

    return {"operazioni": operazioni, "saltati": saltati, "toccati": sorted(toccati),
            "ats_rows": [comp[cid] for cid in sorted(toccati) if cid in comp],
            "dettagli": dettagli, "claims_vecchi": claims_vecchi,
            "stati_golden": stati_golden}


def _company_da_aggiornare(ac: dict, item: dict, esito: dict) -> bool:
    if esito["azione"] == "sostituisci":
        return True
    if ac["reg_source"] not in (None, item["fonte"]):
        return False
    if ac["reg_source"] is None and (item["settore"] or item["dipendenti"] is not None):
        return True
    return ((ac["industry_reg"] is None and item["settore"] is not None)
            or (ac["employees_reg"] is None and item["dipendenti"] is not None)
            or (ac["employees_reg_band"] is None and item["fascia"] is not None)
            or ac["reg_checked_at"] is None)


def conta_azioni(operazioni: list[dict]) -> dict:
    out = {"insert": 0, "riempi": 0, "sostituisci": 0, "invariato": 0}
    for op in operazioni:
        out[op["azione"]] += 1
    out["totale_tenant"] = len(operazioni)
    return out


def applica_lotti(dsn: str, dati: dict, attese: int, lock_timeout: str) -> dict:
    import psycopg

    ops = dati["operazioni"]
    tot = {"insert": 0, "riempi": 0, "sostituisci": 0, "invariato": 0,
           "claims_vecchi_rimossi": 0, "dettagli": 0}
    sql_ins = _sql_insert_registro()
    sql_upd = _sql_update_registro()
    with psycopg.connect(dsn, autocommit=False) as c:
        for i in range(0, len(ops), LOTTO):
            blocco = ops[i:i + LOTTO]
            c.execute("BEGIN")
            c.execute(f"SET LOCAL lock_timeout = '{lock_timeout}'")
            c.execute("SET LOCAL statement_timeout = '60s'")
            for op in blocco:
                cid, fonte, item = op["company_id"], op["fonte"], op["item"]
                azione = op["azione"]
                tot[azione] += 1
                if azione == "insert":
                    c.execute(sql_ins, _params_registro(
                        cid, fonte, op["scheda"], item["evidence"]))
                elif azione in ("riempi", "sostituisci"):
                    c.execute(sql_upd, _params_registro(
                        cid, fonte, op["scheda"], op["scheda"]["evidence"]))
                if azione == "sostituisci":
                    cur = c.execute(
                        "DELETE FROM company_claims WHERE source = %s AND source_record_id = %s",
                        (fonte, f"{fonte}:{op['vecchio_id']}:{cid}"))
                    tot["claims_vecchi_rimossi"] += cur.rowcount
                ac = op["ac"]
                if azione == "sostituisci":
                    c.execute(
                        "UPDATE ats_companies SET reg_source = %s, industry_reg = %s, "
                        "employees_reg = %s, employees_reg_band = %s, reg_checked_at = now(), "
                        "dettagli_at = NULL WHERE id = %s::uuid",
                        (fonte, item["settore"], item["dipendenti"], item["fascia"], cid))
                elif ac["reg_source"] in (None, fonte):
                    c.execute(
                        "UPDATE ats_companies SET "
                        "industry_reg = COALESCE(industry_reg, %s), "
                        "employees_reg = COALESCE(employees_reg, %s), "
                        "employees_reg_band = COALESCE(employees_reg_band, %s), "
                        "reg_source = CASE WHEN %s::text IS NOT NULL OR %s::int IS NOT NULL "
                        "                  OR reg_source = %s THEN %s ELSE reg_source END, "
                        "reg_checked_at = now() "
                        "WHERE id = %s::uuid",
                        (item["settore"], item["dipendenti"], item["fascia"],
                         item["settore"], item["dipendenti"], fonte, fonte, cid))
            cids_blocco = sorted({op["company_id"] for op in blocco})
            tot["dettagli"] += rinfresca_dettagli_registro(c, cids_blocco)
            c.commit()
    return tot


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scrivi_registri_ukfr", description=__doc__)
    ap.add_argument("--dati-dir", help="directory dati UK/FR alternativa")
    ap.add_argument("--candidati", help="TSV candidati_ukfr4.tsv")
    ap.add_argument("--omonimi", help="TSV omonimi_ukfr4.tsv")
    ap.add_argument("--stock", help="TSV stock_confermati_ukfr4.tsv")
    ap.add_argument("--attese", type=int,
                    help="numero atteso di righe aziende_registro da scrivere, insert+riempi+sostituisci (obbligatorio senza --annulla)")
    ap.add_argument("--esegui", action="store_true", help="scrive davvero (default: dry-run)")
    ap.add_argument("--annulla", metavar="BACKUP_GZ", help="ripristina il backup compresso")
    ap.add_argument("--dsn", default=os.environ.get("ATS_DATABASE_URL"))
    ap.add_argument("--backup-dir", default=BACKUP_DIR_DEFAULT)
    ap.add_argument("--lock-timeout", default="3s")
    a = ap.parse_args(argv)

    if not a.annulla and a.attese is None:
        ap.error("--attese obbligatorio (tranne che con --annulla)")

    from nivult.ats.gleif_bulk import _dsn_ats
    dsn = a.dsn or _dsn_ats()
    with open("/tmp/scrivi_registri_ukfr.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _run(a, dsn)


def _run(a, dsn: str) -> int:
    if a.annulla:
        print(json.dumps(annulla_backup(dsn, a.annulla, a.lock_timeout), ensure_ascii=False))
        return 0

    cand_p = risolvi_file("candidati_ukfr4.tsv", a.candidati, a.dati_dir)
    omo_p = risolvi_file("omonimi_ukfr4.tsv", a.omonimi, a.dati_dir)
    stock_p = risolvi_file("stock_confermati_ukfr4.tsv", a.stock, a.dati_dir)
    risolti, info = carica_risolti(cand_p, omo_p, stock_p)

    import psycopg
    with psycopg.connect(dsn, autocommit=True,
                         options="-c statement_timeout=60s -c default_transaction_read_only=on") as c:
        dati = raccogli(c, risolti)

    conteggi = conta_azioni(dati["operazioni"])
    da_scrivere = conteggi["insert"] + conteggi["riempi"] + conteggi["sostituisci"]
    per_gruppo = {}
    for g in ("candidati", "omonimi", "candidati+omonimi"):
        sub = [op for op in dati["operazioni"] if op["item"]["gruppo"] == g]
        per_gruppo[g] = conta_azioni(sub)
    riepilogo = {
        "modalita": "ESEGUI" if a.esegui else "DRY-RUN",
        "golden_confermati": len(risolti),
        **{k: info[k] for k in ("candidati_confermati", "omonimi_confermati", "in_comune")},
        "escluse_persone_fisiche_o_r2": len(info["escluse_persone_fisiche_o_r2"]),
        "dettaglio_escluse": info["escluse_persone_fisiche_o_r2"],
        "conteggi_tenant": conteggi,
        "per_gruppo": per_gruppo,
        "righe_da_scrivere": da_scrivere,
        "attese": a.attese,
        "claims_vecchi_da_rimuovere": len(dati["claims_vecchi"]),
        "aziende_dettagli_da_rinfrescare": len(dati["dettagli"]),
        "saltati": dati["saltati"],
    }
    print(json.dumps(riepilogo, ensure_ascii=False, default=str))
    if da_scrivere > a.attese or (da_scrivere < a.attese and da_scrivere > 0):
        print(f"STOP: righe da scrivere {da_scrivere} != attese {a.attese}", file=sys.stderr)
        return 2
    if not a.esegui:
        return 0
    if da_scrivere == 0 and not dati["claims_vecchi"]:
        print("idempotente: nessuna modifica da applicare.")
        return 0

    backup_rows: dict[str, list[dict]] = {"aziende_registro": [], "ats_companies": [],
                                         "aziende_dettagli": [], "company_claims": []}
    for op in dati["operazioni"]:
        if op["azione"] == "insert":
            backup_rows["aziende_registro"].append({
                "azione": "insert",
                "dopo": {"company_id": op["company_id"], "fonte": op["fonte"]}})
        elif op["azione"] in ("riempi", "sostituisci"):
            backup_rows["aziende_registro"].append({"azione": "update", "prima": op["prima"]})
    det_per_c = {str(r["company_id"]): r for r in dati["dettagli"]}
    for cid in dati["toccati"]:
        if cid in det_per_c:
            backup_rows["aziende_dettagli"].append({"azione": "update", "prima": det_per_c[cid]})
    for ac in dati["ats_rows"]:
        backup_rows["ats_companies"].append({"azione": "update", "prima": ac})
    for cl in dati["claims_vecchi"]:
        backup_rows["company_claims"].append({"azione": "delete", "prima": cl})

    sha_input = hashlib.sha256(
        cand_p.read_bytes() + omo_p.read_bytes() + stock_p.read_bytes()).hexdigest()
    backup = salva_backup(
        backup_rows, a.backup_dir, "scrivi-ukfr4",
        {"input_sha256": sha_input, "attese": a.attese, "conteggi": conteggi})
    print(f"backup: {backup}")
    esito = applica_lotti(dsn, dati, a.attese, a.lock_timeout)
    print(json.dumps({**esito, "annulla": backup}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
