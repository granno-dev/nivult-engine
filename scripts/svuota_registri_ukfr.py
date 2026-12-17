"""Svuotamento dei numeri di registro UK/FR falsi (17/12/2026, classi v4).

Rimuove dalle tabelle ATS le schede `aziende_registro` con fonte
companies_house/sirene appartenenti alle classi del censimento v4
(regole R1-R4, bonifica-ukfr4): SMENTITA_FORTE (ipotesi a) o
SMENTITA_FORTE+SENZA_FONDAMENTO (ipotesi b), e azzera i campi derivati su
ats_companies cosi' il passo con la regola esatta (nome normalizzato
identico, mai piu' sottostringa) puo' riprocessarle.

NON tocca MAI: CONFERMATE, SOLO_ANNO (perde la conferma per R1 ma e'
pubblicato: si conserva), SMENTITA_DEBOLE e PLAUSIBILE (si conservano),
SUCCURSALE_ESTERA.

RIFIUTA i censimenti v1 (`censimento_ukfr.tsv`) e v3 (`censimento_ukfr3.tsv`):
classi obsolete (SMENTITA/NON_PROVABILE non splitte). Vuole il censimento v4
(`censimento_ukfr4.tsv`) con le colonne classe nuove.

DEFAULT: dry-run. Scrive solo con --esegui. Ogni esecuzione crea un
backup (righe + manifest) e --annulla DIR lo ripristina.

PREPARATO, NON ESEGUITO: richiede la lettura del censimento v4 e il via
esplicito di Giuseppe dopo la scelta A/B.

Uso:
  python scripts/svuota_registri_ukfr.py --ipotesi a            # dry-run
  python scripts/svuota_registri_ukfr.py --ipotesi b --esegui   # scrive
  python scripts/svuota_registri_ukfr.py --annulla backup/...   # ripristina
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import sys

FONTI = ("companies_house", "sirene")
CENSIMENTO = ("/root/nivult-work/.kimi-logs/gennaio/registri-ukfr-dati/"
              "censimento_ukfr4.tsv")
ALIAS_GZ = ("/mnt/HC_Volume_106941692/exports-live/"
            "aziende-aliases-2026-12-16-e39a427edecc.jsonl.gz")
CAMPI_COMPANY = ("reg_source", "industry_reg", "employees_reg",
                 "employees_reg_band", "reg_checked_at")

# Classi v4 (R1-R4). Segnali obbligatori: se NESSUNA riga del censimento le
# contiene, il file e' un censimento v1/v3 e va rifiutato.
CLASSI_V4 = frozenset({"SMENTITA_FORTE", "SMENTITA_DEBOLE", "SENZA_FONDAMENTO",
                       "PLAUSIBILE", "SOLO_ANNO", "CONFERMATA",
                       "SUCCURSALE_ESTERA"})
FILE_CENSIMENTO_RIFIUTATI = ("censimento_ukfr.tsv", "censimento_ukfr3.tsv")


def sha256(percorso: str) -> str:
    h = hashlib.sha256()
    with open(percorso, "rb") as f:
        for blocco in iter(lambda: f.read(1 << 20), b""):
            h.update(blocco)
    return h.hexdigest()


COLONNE_REG = ("company_id", "fonte", "legal_name", "registro_id",
               "legal_form_code", "legal_form", "street", "postal_code", "city",
               "region", "country", "latitude", "longitude", "founded",
               "website", "categoria", "status", "fetched_at", "evidence")


def carica_scope(censimento: str, ipotesi: str):
    classi = (("SMENTITA_FORTE",) if ipotesi == "a"
              else ("SMENTITA_FORTE", "SENZA_FONDAMENTO"))
    base = os.path.basename(censimento)
    if base in FILE_CENSIMENTO_RIFIUTATI:
        raise SystemExit(
            f"RIFIUTATO: {base} e' un censimento v1/v3 (classi obsolete "
            f"SMENTITA/NON_PROVABILE). Usa censimento_ukfr4.tsv.")
    scope = {}
    classi_presenti = set()
    with open(censimento) as f:
        for r in csv.DictReader(f, delimiter="\t"):
            classi_presenti.add(r["classe"])
            if r["classe"] in classi:
                scope[r["golden_id"]] = r["classe"]
    if not (classi_presenti & CLASSI_V4):
        raise SystemExit(
            f"RIFIUTATO: {base} non contiene classi v4 (R1-R4): "
            f"classi trovate {sorted(classi_presenti)[:6]}... "
            f"Usa il censimento v4 (censimento_ukfr4.tsv).")
    return scope, classi


def tenant_da_alias(scope: dict) -> dict:
    """golden_id -> insieme di (platform_id, slug) dagli alias 16/12."""
    import gzip
    out: dict[str, set[tuple[str, str]]] = {g: set() for g in scope}
    with gzip.open(ALIAS_GZ, "rt", encoding="utf-8") as f:
        for linea in f:
            o = json.loads(linea)
            gid = o.get("golden_id")
            if gid in scope:
                for a, s in ((o.get("ats"), o.get("company_slug")),
                             (o.get("target_ats"), o.get("target_company_slug"))):
                    if a and s:
                        out[gid].add((a, s))
    return out


def company_ids(c, tenant: dict) -> dict:
    """(platform_id, slug) -> id ats_companies."""
    coppie = {t for ts in tenant.values() for t in ts}
    out = {}
    lotto = list(coppie)
    for i in range(0, len(lotto), 500):
        blocco = lotto[i:i + 500]
        righe = c.execute(
            "SELECT id, platform_id, slug FROM ats_companies "
            f"WHERE (platform_id, slug) IN ({','.join(['(%s,%s)'] * len(blocco))})",
            [v for t in blocco for v in t]).fetchall()
        for cid, p, s in righe:
            out[(p, s)] = cid
    return out


def main() -> int:
    ap = argparse.ArgumentParser(prog="svuota_registri_ukfr")
    ap.add_argument("--ipotesi", choices=("a", "b"), default="a")
    ap.add_argument("--esegui", action="store_true",
                    help="esegue le scritture (default: dry-run)")
    ap.add_argument("--annulla", metavar="DIR",
                    help="ripristina il backup nella directory indicata")
    ap.add_argument("--censimento", default=CENSIMENTO)
    ap.add_argument("--backup-dir",
                    default="/root/nivult-work/.kimi-logs/gennaio/registri-ukfr-dati")
    a = ap.parse_args()

    import fcntl

    import psycopg

    from nivult.ats.runner import ATS_DSN

    lock = open("/tmp/svuota_registri_ukfr.lock", "w")  # noqa: SIM115
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # un giro alla volta; fd aperto fino all'uscita

    print("database ATS:", __import__("re").sub(
        r"://([^:]+):[^@]*@", r"://\1:***@", ATS_DSN))
    modo = "ESEGUI" if a.esegui else "DRY-RUN"

    if a.annulla:
        return annulla(ATS_DSN, a.annulla)

    scope, classi = carica_scope(a.censimento, a.ipotesi)
    print(f"[{modo}] ipotesi {a.ipotesi} classi={classi} golden in scope: {len(scope)}")
    if len(scope) < 10:
        print("ERRORE: scope anomalo (troppo piccolo), non proseguo", file=sys.stderr)
        return 2

    with psycopg.connect(ATS_DSN, autocommit=True, options="-c statement_timeout=60s") as c:
        tenant = tenant_da_alias(scope)
        ids = company_ids(c, tenant)
        gid_a_id = {g: {ids[t] for t in ts if t in ids} for g, ts in tenant.items()}
        id_voluti = sorted({i for ts in gid_a_id.values() for i in ts})
        print(f"tenant risolti: {sum(bool(v) for v in gid_a_id.values())}/{len(scope)}; "
              f"company_id unici: {len(id_voluti)}")
        if not id_voluti:
            print("ERRORE: nessuna company risolta", file=sys.stderr)
            return 2
        segnaposto = ",".join(["%s"] * len(id_voluti))
        reg = c.execute(
            f"SELECT {', '.join(COLONNE_REG)} FROM aziende_registro "
            f"WHERE fonte IN ('companies_house','sirene') "
            f"AND company_id IN ({segnaposto})", id_voluti).fetchall()
        comp = c.execute(
            f"SELECT id, {', '.join(CAMPI_COMPANY)} FROM ats_companies "
            f"WHERE id IN ({segnaposto})", id_voluti).fetchall()
        print(f"righe aziende_registro da rimuovere: {len(reg)}")
        print(f"righe ats_companies da azzerare: {len(comp)}")

    if not a.esegui:
        print("dry-run: nessuna scrittura. Aggiungere --esegui per proseguire "
              "(verra' creato il backup prima delle scritture).")
        return 0

    stampa = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = os.path.join(a.backup_dir, f"backup-svuotamento-ukfr-{a.ipotesi}-{stampa}")
    os.makedirs(backup, exist_ok=False)
    with open(os.path.join(backup, "aziende_registro.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLONNE_REG)
        w.writerows(reg)
    with open(os.path.join(backup, "ats_companies.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(("id",) + CAMPI_COMPANY)
        w.writerows(comp)
    with open(os.path.join(backup, "manifest.json"), "w") as f:
        json.dump({"ipotesi": a.ipotesi, "classi": list(classi),
                   "censimento": a.censimento,
                   "censimento_sha256": sha256(a.censimento),
                   "n_scope": len(scope), "n_company": len(id_voluti),
                   "n_registro": len(reg), "n_companies": len(comp),
                   "eseguito_at": stampa}, f, indent=2)
    print(f"backup scritto in {backup}")

    segnaposto = ",".join(["%s"] * len(id_voluti))
    with psycopg.connect(ATS_DSN, autocommit=False,
                         options="-c statement_timeout=300s") as c:
        c.execute(f"DELETE FROM aziende_registro WHERE fonte IN "
                  f"('companies_house','sirene') AND company_id IN ({segnaposto})",
                  id_voluti)
        c.execute(f"UPDATE ats_companies SET reg_source = NULL, industry_reg = NULL, "
                  f"employees_reg = NULL, employees_reg_band = NULL, "
                  f"reg_checked_at = NULL "
                  f"WHERE id IN ({segnaposto}) AND reg_source IN "
                  f"('companies_house','sirene')", id_voluti)
        c.commit()
    print("svuotamento completato. --annulla", backup, "per ripristinare.")
    return 0


def annulla(dsn: str, directory: str) -> int:
    import psycopg
    with open(os.path.join(directory, "manifest.json")) as f:
        manifest = json.load(f)
    print(f"backup del {manifest.get('eseguito_at')} ipotesi {manifest.get('ipotesi')} "
          f"(censimento sha256 {manifest.get('censimento_sha256', '')[:12]}...)")
    with open(os.path.join(directory, "aziende_registro.csv")) as f:
        reg = [[None if v == "" else v for v in r] for r in list(csv.reader(f))[1:]]
    with open(os.path.join(directory, "ats_companies.csv")) as f:
        comp = [[None if v == "" else v for v in r] for r in list(csv.reader(f))[1:]]
    print(f"annullo backup {directory}: {len(reg)} righe registro, {len(comp)} companies")
    with psycopg.connect(dsn, autocommit=False,
                         options="-c statement_timeout=300s") as c:
        if reg:
            colonne = ", ".join(COLONNE_REG)
            aggiorna = ", ".join(f"{k} = EXCLUDED.{k}" for k in COLONNE_REG
                                 if k not in ("company_id", "fonte"))
            c.executemany(
                f"INSERT INTO aziende_registro ({colonne}) "
                f"VALUES ({','.join(['%s'] * len(COLONNE_REG))}) "
                f"ON CONFLICT (company_id, fonte) DO UPDATE SET {aggiorna}",
                reg)
        if comp:
            c.executemany(
                f"UPDATE ats_companies SET {', '.join(k + ' = %s' for k in CAMPI_COMPANY)} "
                "WHERE id = %s", [tuple(r[1:]) + (r[0],) for r in comp])
        c.commit()
    print("ripristino completato.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
