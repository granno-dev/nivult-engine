"""Svuotamento chirurgico delle schede UK/FR SMENTITA_FORTE (17/12/2026, v4).

Accetta SOLO la lista esplicita `registri-ukfr-dati/svuota_ukfr4_lista.tsv`
(191 golden_id = SMENTITA_FORTE meno i 19 campione v4 e i 4 golden tenuti
dopo lettura del capocantiere: Legami France, Nardello & Co., C.E.I HOLDING,
OTELZ UK LTD; i 18 S... v3 sono gia' SMENTITA_DEBOLE in v4).

Regole:
- NIENTE ipotesi B: SENZA_FONDAMENTO, SOLO_ANNO, SMENTITA_DEBOLE, PLAUSIBILE,
  CONFERMATA e SUCCURSALE_ESTERA non si toccano mai. Rifiuta censimenti v1/v3.
- Se un golden e' sia nella lista sia fra i risolti (candidati/omonimi
  CONFERMATA di scrivi_registri_ukfr.py), vince la sostituzione: lo svuotamento
  lo salta e lascia la scheda nuova.
- Cancella SOLO la riga `aziende_registro` `(company_id, fonte, registro_id)`
  con il numero smentito (mai altri numeri sullo stesso golden, come Faculty
  17397891 o le altre SARL Daniel Moquet) e i `company_claims` emessi da
  quella specifica scheda (`source_record_id = fonte:registro_id:company_id`).
- Azzera `ats_companies` (reg_source, industry_reg, employees_reg*,
  reg_checked_at) solo se non resta un'altra scheda per quel reg_source, e
  rinfresca i campi di registro in `aziende_dettagli`.

DEFAULT: dry-run. Per scrivere: `--esegui --attese N`. Prima di scrivere salva
un backup compresso 0600 su /mnt/HC_Volume_106941692/ delle righe toccate.
`--annulla <backup.jsonl.gz>` ripristina lo stato precedente.

Uso:
  python scripts/svuota_registri_ukfr.py --attese 180
  python scripts/svuota_registri_ukfr.py --attese 180 --esegui
  python scripts/svuota_registri_ukfr.py --annulla /mnt/HC_Volume_106941692/backups/registri-ukfr/svuota-....jsonl.gz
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
    LOTTO,
    annulla_backup,
    carica_risolti,
    leggi_tsv,
    mappa_tenant,
    normalize_registry_id,
    rinfresca_dettagli_registro,
    risolvi_file,
    salva_backup,
)

FILE_VIETATI = ("censimento_ukfr.tsv", "censimento_ukfr3.tsv")
CLASSI_VIETATE = {"SMENTITA", "NON_PROVABILE", "SENZA_FONDAMENTO"}


def carica_lista(percorso) -> list[dict]:
    if percorso.name in FILE_VIETATI:
        raise SystemExit(f"RIFIUTATO: {percorso.name} e' un censimento v1/v3, non la lista esplicita")
    righe = leggi_tsv(percorso)
    if not righe:
        raise SystemExit(f"lista vuota: {percorso}")
    obbligatorie = {"golden_id", "paese", "fonte", "registro_id", "classe_origine"}
    if not obbligatorie <= set(righe[0]):
        raise SystemExit(f"colonne mancanti in {percorso.name}: {sorted(obbligatorie - set(righe[0]))}")
    out = {}
    for r in righe:
        classe = (r.get("classe_origine") or r.get("classe") or "").strip()
        if classe in CLASSI_VIETATE or classe != "SMENTITA_FORTE":
            raise SystemExit(f"RIFIUTATO: classe {classe!r} non ammessa (solo SMENTITA_FORTE)")
        if r["fonte"] not in ("companies_house", "sirene"):
            raise SystemExit(f"fonte non ammessa: {r['fonte']!r}")
        norm = normalize_registry_id(r["paese"], r["registro_id"])
        if not norm:
            raise SystemExit(f"registro_id non valido: {r['registro_id']!r}")
        r["reg_norm"] = norm[1]
        out[(r["golden_id"], r["fonte"], r["reg_norm"])] = r
    return sorted(out.values(), key=lambda r: (r["golden_id"], r["fonte"], r["reg_norm"]))


def raccogli(c, lista: list[dict]) -> dict:
    risolti, info_risolti = carica_risolti(
        risolvi_file("candidati_ukfr4.tsv"), risolvi_file("omonimi_ukfr4.tsv"),
        risolvi_file("stock_confermati_ukfr4.tsv"))
    saltati = [r for r in lista if r["golden_id"] in risolti]
    effettiva = [r for r in lista if r["golden_id"] not in risolti]
    gids = sorted({r["golden_id"] for r in effettiva})
    g2c, comp = mappa_tenant(c, gids)
    cids = sorted({cid for v in g2c.values() for cid, _ in v})

    reg_presenti: list[dict] = []
    if cids:
        fonti = sorted({r["fonte"] for r in effettiva})
        attese_per_c: dict[str, set[tuple[str, str]]] = {}
        for r in effettiva:
            for cid, _stato in g2c.get(r["golden_id"], []):
                attese_per_c.setdefault(cid, set()).add((r["fonte"], r["reg_norm"]))
        cur = c.cursor()
        cur.execute(
            "SELECT * FROM aziende_registro WHERE company_id::text = ANY(%s) "
            "AND fonte = ANY(%s) ORDER BY company_id, fonte", (cids, fonti))
        colonne = [d.name for d in cur.description]
        for raw in cur.fetchall():
            row = dict(zip(colonne, raw))
            norm = normalize_registry_id(row["country"] or "", row["registro_id"] or "")
            if norm and (row["fonte"], norm[1]) in attese_per_c.get(str(row["company_id"]), set()):
                reg_presenti.append(row)

    claim_keys = sorted({f"{r['fonte']}:{r['registro_id']}:{r['company_id']}"
                         for r in reg_presenti})
    claims_presenti: list[dict] = []
    for i in range(0, len(claim_keys), 500):
        blocco = claim_keys[i:i + 500]
        cur = c.cursor()
        cur.execute("SELECT * FROM company_claims WHERE source IN ('companies_house','sirene') "
                    "AND source_record_id = ANY(%s) ORDER BY claim_id", (blocco,))
        colonne = [d.name for d in cur.description]
        claims_presenti.extend(dict(zip(colonne, raw)) for raw in cur.fetchall())

    comp_da_azzerrare: list[dict] = []
    for r in reg_presenti:
        cid = str(r["company_id"])
        ac = comp.get(cid)
        if not ac or ac["reg_source"] != r["fonte"]:
            continue
        altra = c.execute(
            "SELECT 1 FROM aziende_registro WHERE company_id = %s::uuid AND fonte = %s "
            "AND registro_id IS DISTINCT FROM %s LIMIT 1",
            (cid, r["fonte"], r["registro_id"])).fetchone()
        if not altra and not any(x["id"] == cid for x in comp_da_azzerrare):
            comp_da_azzerrare.append(ac)

    dettagli_presenti: list[dict] = []
    det_cids = sorted({str(r["company_id"]) for r in reg_presenti}
                      | {x["id"] for x in comp_da_azzerrare})
    if det_cids:
        cur = c.cursor()
        cur.execute("SELECT * FROM aziende_dettagli WHERE company_id::text = ANY(%s) "
                    "ORDER BY company_id", (det_cids,))
        colonne = [d.name for d in cur.description]
        dettagli_presenti = [dict(zip(colonne, raw)) for raw in cur.fetchall()]
    comp_rows = [comp[cid] for cid in det_cids if cid in comp]

    return {
        "lista_righe": len(lista),
        "saltati_risolti": len(saltati),
        "golden_effettivi": len(gids),
        "registro": reg_presenti,
        "claims": claims_presenti,
        "companies": comp_da_azzerrare,
        "comp_rows": comp_rows,
        "dettagli": dettagli_presenti,
        "det_cids": det_cids,
        "info_risolti": info_risolti,
    }


def applica_lotti(dsn: str, dati: dict, attese: int, lock_timeout: str) -> dict:
    import psycopg

    reg = dati["registro"]
    comp_per_id = {x["id"]: x for x in dati["companies"]}

    tot = {"registro": 0, "claims": 0, "companies": 0, "dettagli": 0}
    with psycopg.connect(dsn, autocommit=False) as c:
        for i in range(0, len(reg), LOTTO):
            blocco = reg[i:i + LOTTO]
            c.execute("BEGIN")
            c.execute(f"SET LOCAL lock_timeout = '{lock_timeout}'")
            c.execute("SET LOCAL statement_timeout = '60s'")
            for r in blocco:
                cid = str(r["company_id"])
                cur = c.execute(
                    "DELETE FROM company_claims WHERE source = %s AND source_record_id = %s",
                    (r["fonte"], f"{r['fonte']}:{r['registro_id']}:{cid}"))
                tot["claims"] += cur.rowcount
                cur = c.execute(
                    "DELETE FROM aziende_registro WHERE company_id = %s::uuid "
                    "AND fonte = %s AND registro_id = %s",
                    (cid, r["fonte"], r["registro_id"]))
                tot["registro"] += cur.rowcount
                if cid in comp_per_id:
                    cur = c.execute(
                        "UPDATE ats_companies SET reg_source = NULL, industry_reg = NULL, "
                        "employees_reg = NULL, employees_reg_band = NULL, reg_checked_at = NULL, "
                        "dettagli_at = NULL WHERE id = %s::uuid AND reg_source = %s "
                        "AND NOT EXISTS (SELECT 1 FROM aziende_registro ar "
                        "WHERE ar.company_id = ats_companies.id AND ar.fonte = %s)",
                        (cid, r["fonte"], r["fonte"]))
                    tot["companies"] += cur.rowcount
            tot["dettagli"] += rinfresca_dettagli_registro(
                c, sorted({str(r["company_id"]) for r in blocco}))
            if tot["registro"] > attese:
                raise RuntimeError(f"delete oltre --attese ({tot['registro']} > {attese}): rollback")
            c.commit()
    return tot


def verifica_residui(dsn: str, dati: dict) -> dict:
    import psycopg

    coppie = [(str(r["company_id"]), r["fonte"], r["registro_id"]) for r in dati["registro"]]
    residui_reg = residui_claims = 0
    with psycopg.connect(dsn, autocommit=True, options="-c statement_timeout=60s") as c:
        for cid, fonte, rid in coppie:
            residui_reg += c.execute(
                "SELECT count(*) FROM aziende_registro WHERE company_id = %s::uuid "
                "AND fonte = %s AND registro_id = %s", (cid, fonte, rid)).fetchone()[0]
            residui_claims += c.execute(
                "SELECT count(*) FROM company_claims WHERE source = %s AND source_record_id = %s",
                (fonte, f"{fonte}:{rid}:{cid}")).fetchone()[0]
    if residui_reg or residui_claims:
        raise RuntimeError(f"verifica post-commit fallita: reg={residui_reg} claims={residui_claims}")
    return {"residui_registro": residui_reg, "residui_claims": residui_claims}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="svuota_registri_ukfr", description=__doc__)
    ap.add_argument("--lista", help="TSV esplicito svuota_ukfr4_lista.tsv")
    ap.add_argument("--dati-dir", help="directory dati UK/FR alternativa")
    ap.add_argument("--attese", type=int,
                    help="numero atteso di righe aziende_registro da rimuovere (obbligatorio senza --annulla)")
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
    with open("/tmp/svuota_registri_ukfr.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _run(a, dsn)


def _run(a, dsn: str) -> int:
    if a.annulla:
        print(json.dumps(annulla_backup(dsn, a.annulla, a.lock_timeout), ensure_ascii=False))
        return 0

    lista_path = risolvi_file("svuota_ukfr4_lista.tsv", a.lista, a.dati_dir)
    lista = carica_lista(lista_path)
    sha = hashlib.sha256(lista_path.read_bytes()).hexdigest()

    import psycopg
    with psycopg.connect(dsn, autocommit=True,
                         options="-c statement_timeout=60s -c default_transaction_read_only=on") as c:
        dati = raccogli(c, lista)

    n_reg = len(dati["registro"])
    gia_pulito = (n_reg == 0 and not dati["claims"] and not dati["companies"])
    riepilogo = {
        "modalita": "ESEGUI" if a.esegui else "DRY-RUN",
        "lista": str(lista_path),
        "lista_sha256": sha,
        "lista_golden": dati["lista_righe"],
        "saltati_per_sostituzione": dati["saltati_risolti"],
        "golden_effettivi": dati["golden_effettivi"],
        "aziende_registro_da_rimuovere": n_reg,
        "company_claims_da_rimuovere": len(dati["claims"]),
        "ats_companies_da_azzerrare": len(dati["companies"]),
        "aziende_dettagli_da_rinfrescare": len(dati["dettagli"]),
        "attese": a.attese,
    }
    print(json.dumps(riepilogo, ensure_ascii=False))
    if n_reg > a.attese or (n_reg < a.attese and not gia_pulito):
        print(f"STOP: righe registro {n_reg} != attese {a.attese}", file=sys.stderr)
        return 2
    if not a.esegui:
        return 0
    if gia_pulito:
        print("idempotente: gia' svuotato, nessuna scrittura.")
        return 0

    backup = salva_backup(
        {"aziende_registro": [{"azione": "delete", "prima": r} for r in dati["registro"]],
         "company_claims": [{"azione": "delete", "prima": r} for r in dati["claims"]],
         "ats_companies": [{"azione": "update", "prima": r} for r in dati["comp_rows"]],
         "aziende_dettagli": [{"azione": "update", "prima": r} for r in dati["dettagli"]]},
        a.backup_dir, "svuota-ukfr4",
        {"lista": str(lista_path), "lista_sha256": sha, "attese": a.attese,
         "conteggi": {k: riepilogo[k] for k in ("aziende_registro_da_rimuovere",
                                                "company_claims_da_rimuovere",
                                                "ats_companies_da_azzerrare")}})
    os.chmod(backup, 0o600)
    print(f"backup: {backup}")
    esito = applica_lotti(dsn, dati, a.attese, a.lock_timeout)
    verifica = verifica_residui(dsn, dati)
    print(json.dumps({**esito, **verifica, "annulla": backup}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
