"""Rimozione delle persone fisiche finite in `aziende_registro` (KBO, SIRENE).

Contesto (16/12/2026, `.kimi-logs/gennaio/compliance-fonti-20261216.md`,
filtri rivisti la sera stessa):
- KBO: persone fisiche senza forma giuridica (la virgola nel nome da sola
  non basta: una Societe anonyme 014 puo' averla);
- SIRENE: entrepreneur individuel / indivisioni (`nature_juridique` 1*/2*,
  es. 1000/2900). Le unita' legali con `status` NULL restano: lo stato non
  e' un criterio di rimozione.

Default DRY-RUN (nessuna scrittura). Con `--conferma`:
1. salva un backup JSON completo delle righe in `/mnt/HC_Volume_106941692/baseline/`
   con permessi 0600 (mai stampare nomi o indirizzi nei log: solo id e conteggi);
2. verifica che le righe `aziende_registro` siano <= 100 e pari a `--atteso`
   (obbligatorio);
3. in UNA transazione elimina `company_claims` (source kbo/sirene) e
   `aziende_registro` interessate e azzera in `aziende_dettagli` i campi derivati
   (`legal_name`, `legal_form*`, `registration_id`, `hq_street`, `hq_full_address`, …)
   senza toccare le sedi derivate da GLEIF o dalle offerte;
4. verifica da una SECONDA connessione che non resti nulla.

    PYTHONPATH=src python scripts/migrazioni/2026-12-16/rimuovi_persone_fisiche_registro.py --atteso 17
    PYTHONPATH=src python scripts/migrazioni/2026-12-16/rimuovi_persone_fisiche_registro.py --atteso 17 --conferma
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime

import psycopg
from psycopg.rows import dict_row

_PREDICATO = """
    (ar.fonte = 'kbo' AND (
        nullif(ar.legal_form_code, '') IS NULL
        OR (ki.numero IS NOT NULL AND nullif(ki.forma_codice, '') IS NULL)))
    OR (ar.fonte = 'sirene' AND (
        SUBSTR(ar.legal_form_code, 1, 1) IN ('1', '2')
        OR ar.legal_form = 'Entrepreneur individuel'))
"""


def raccogli(conn) -> dict:
    with conn.cursor(row_factory=dict_row) as cur:
        registro = cur.execute(f"""
            SELECT ar.* FROM aziende_registro ar
              LEFT JOIN kbo_imprese ki ON ki.numero = ar.registro_id
             WHERE {_PREDICATO}
             ORDER BY ar.company_id, ar.fonte
        """).fetchall()
        coppie = [(r["company_id"], r["fonte"]) for r in registro]
        claim_keys = [f"registry:{r['country']}:{r['registro_id']}"
                      for r in registro if r.get("country") and r.get("registro_id")]
        claims = cur.execute("""
            SELECT * FROM company_claims
             WHERE source IN ('kbo', 'sirene') AND entity_key = ANY(%s)
             ORDER BY claim_id
        """, (claim_keys,)).fetchall() if claim_keys else []
        dettagli = cur.execute("""
            SELECT ad.* FROM aziende_dettagli ad
             WHERE ad.company_id = ANY(%s::uuid[])
               AND (ad.legal_name IS NOT NULL OR ad.hq_street IS NOT NULL
                    OR ad.hq_full_address IS NOT NULL OR ad.registration_id IS NOT NULL)
             ORDER BY ad.company_id
        """, ([c for c, _ in coppie],)).fetchall() if coppie else []
    return {"registro": registro, "claims": claims, "dettagli": dettagli,
            "claim_keys": claim_keys}


def salva_backup(dati: dict, cartella: str) -> str:
    os.makedirs(cartella, exist_ok=True)
    marca = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    percorso = os.path.join(cartella, f"rimozione-pf-registro-{marca}.json")
    payload = {k: dati[k] for k in ("registro", "claims", "dettagli")}
    fd = os.open(percorso, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1, default=str)
        os.chmod(percorso, 0o600)
    except Exception:
        try:
            os.remove(percorso)
        except OSError:
            pass
        raise
    return percorso


def applica(dsn: str, dati: dict) -> dict:
    coppie = [(r["company_id"], r["fonte"]) for r in dati["registro"]]
    company_ids = [c for c, _ in coppie]
    fonti = list({f for _, f in coppie})
    reg_ids = [r["registro_id"] for r in dati["registro"] if r.get("registro_id")]
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout = '10s'")
        cur.execute("SET LOCAL statement_timeout = '120s'")
        cur.execute("""
            DELETE FROM company_claims
             WHERE source IN ('kbo', 'sirene') AND entity_key = ANY(%s)
        """, (dati["claim_keys"],))
        n_claims = cur.rowcount
        cur.execute("""
            DELETE FROM aziende_registro ar
             WHERE ar.company_id = ANY(%s::uuid[]) AND ar.fonte = ANY(%s)
               AND EXISTS (
                   SELECT 1 FROM aziende_registro x
                     LEFT JOIN kbo_imprese ki ON ki.numero = x.registro_id
                    WHERE x.company_id = ar.company_id AND x.fonte = ar.fonte
                      AND ((x.fonte = 'kbo' AND (
                              nullif(x.legal_form_code, '') IS NULL
                              OR (ki.numero IS NOT NULL AND nullif(ki.forma_codice, '') IS NULL)))
                        OR (x.fonte = 'sirene' AND (
                              SUBSTR(x.legal_form_code, 1, 1) IN ('1', '2')
                              OR x.legal_form = 'Entrepreneur individuel'))))
        """, (company_ids, fonti))
        n_reg = cur.rowcount
        cur.execute("""
            UPDATE aziende_dettagli
               SET legal_name = NULL, legal_form = NULL, legal_form_code = NULL,
                   registration_id = NULL
             WHERE company_id = ANY(%s::uuid[]) AND registration_id = ANY(%s)
        """, (company_ids, reg_ids))
        n_legali = cur.rowcount
        cur.execute("""
            UPDATE aziende_dettagli
               SET hq_street = NULL, hq_full_address = NULL, hq_zipcode = NULL,
                   hq_latitude = NULL, hq_longitude = NULL,
                   hq_da = CASE WHEN hq_city IS NOT NULL THEN 'offerte' ELSE NULL END
             WHERE company_id = ANY(%s::uuid[]) AND hq_da = ANY(%s)
        """, (company_ids, fonti))
        n_sedi = cur.rowcount
        if n_reg != len(dati["registro"]) or n_claims != len(dati["claims"]):
            raise RuntimeError(
                f"conteggio cambiato durante la transazione: registro {n_reg}/{len(dati['registro'])}, "
                f"claims {n_claims}/{len(dati['claims'])} — rollback")
        conn.commit()

    with psycopg.connect(dsn, autocommit=True) as verifica, verifica.cursor() as cur:
        cur.execute(f"""
            SELECT count(*) FROM aziende_registro ar
              LEFT JOIN kbo_imprese ki ON ki.numero = ar.registro_id
             WHERE {_PREDICATO}
        """)
        rimasti_reg = cur.fetchone()[0]
        cur.execute("""
            SELECT count(*) FROM company_claims
             WHERE source IN ('kbo', 'sirene') AND entity_key = ANY(%s)
        """, (dati["claim_keys"],))
        rimasti_claims = cur.fetchone()[0]
        cur.execute("""
            SELECT count(*) FROM aziende_dettagli
             WHERE company_id = ANY(%s::uuid[]) AND (
                 hq_da = ANY(%s)
                 OR (registration_id = ANY(%s) AND (legal_name IS NOT NULL OR hq_street IS NOT NULL)))
        """, (company_ids, fonti, reg_ids))
        rimasti_dettagli = cur.fetchone()[0]
    if rimasti_reg or rimasti_claims or rimasti_dettagli:
        raise RuntimeError(
            f"verifica post-commit fallita: reg={rimasti_reg} claims={rimasti_claims} "
            f"dettagli={rimasti_dettagli}")
    return {"registro_rimossi": n_reg, "claims_rimossi": n_claims,
            "legali_azzerrati": n_legali, "sedi_azzerrate": n_sedi,
            "verifica_seconda_connessione": "0 residui"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--conferma", action="store_true",
                    help="scrive davvero (default: dry-run in sola lettura)")
    ap.add_argument("--atteso", type=int, required=True,
                    help="numero atteso di righe aziende_registro (obbligatorio)")
    ap.add_argument("--backup-dir", default="/mnt/HC_Volume_106941692/baseline")
    ap.add_argument("--dsn", default=os.environ.get("ATS_DATABASE_URL"))
    args = ap.parse_args(argv)
    if not args.dsn:
        ap.error("ATS_DATABASE_URL o --dsn obbligatorio")

    with psycopg.connect(args.dsn) as conn:
        if not args.conferma:
            conn.execute("SET TRANSACTION READ ONLY")
        dati = raccogli(conn)
    n_reg = len(dati["registro"])
    per_fonte: dict[str, int] = {}
    for r in dati["registro"]:
        per_fonte[r["fonte"]] = per_fonte.get(r["fonte"], 0) + 1
    print(json.dumps({
        "modalita": "CONFERMA" if args.conferma else "DRY-RUN",
        "aziende_registro": n_reg,
        "per_fonte": per_fonte,
        "company_claims": len(dati["claims"]),
        "aziende_dettagli_candidati": len(dati["dettagli"]),
        "company_ids": sorted({str(r["company_id"]) for r in dati["registro"]}),
    }, ensure_ascii=False))
    if not args.conferma:
        return 0
    if n_reg > 100 or n_reg != args.atteso:
        print(f"STOP: righe registro {n_reg} (atteso {args.atteso}, tetto 100)", file=sys.stderr)
        return 2
    backup = salva_backup(dati, args.backup_dir)
    modo = oct(os.stat(backup).st_mode & 0o777)
    print(f"backup: {backup} (permessi {modo})")
    esito = applica(args.dsn, dati)
    print(json.dumps(esito, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
