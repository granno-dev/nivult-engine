#!/usr/bin/env python3
"""Riparazione nomi/domini datori (classi A/B/D e C/E con prova) — 17/12/2026.

Default: DRY-RUN in SOLA LETTURA su Postgres (`default_transaction_read_only=on`).
Nessuna scrittura senza `--applica --conferma --backup-file <path>`.
Non tocca MAI `ats_companies.id`, `platform_id`, `slug` ne' `golden_id` /
`company_slug`: aggiorna solo `company_name`, `company_name_source`,
`site_domain`, `site_domain_source` e revoca i claim Golden (`company_claims`)
col nome respinto, cosi' il rebuild notturno non lo riscrive.

Uso:
  PYTHONPATH=src .venv/bin/python scripts/migrazioni/2026-12-17/ripara_nomi_datori.py \
      --proposte proposte.tsv --dry-run
  ... --applica --conferma --backup-file backup-nomi.jsonl
  ... --annulla --backup-file backup-nomi.jsonl            # dry-run dell'annulla
  ... --annulla --backup-file backup-nomi.jsonl --conferma # esegue l'annulla
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))
from nivult.ats.company_names import e_qid, nome_valido
from nivult.domain_guard import normalize_company_domain

COLONNE_ATTESE = (
    "tenant", "piattaforma", "offerte", "nome attuale", "dominio attuale",
    "nome proposto", "dominio proposto", "prova con fonte", "classe",
)
COLONNE_OPZIONALI = ("esito", "esito_mio")
CLASSI = frozenset({"A", "B", "C", "D", "E", "A/B", "A/C", "A/D", "A/E",
                    "B/C", "B/D", "B/E", "C/D", "C/E", "D/E", "anomalia"})
ESITI_VALIDI = frozenset({"", "proposta", "invariato", "lasciato_da_parte"})
ESITI_MANUALI = frozenset({"needs_manual_decision", "da_parte"})
_ALIAS_COLONNE = {"prova": "prova con fonte"}


def _normalizza_riga(riga: dict) -> dict:
    """Intestazioni con `_` o spazi (TSV storico e CSV rivisto) -> chiavi canoniche."""
    out = {}
    for k, v in riga.items():
        chiave = (k or "").strip().replace("_", " ").lower()
        chiave = _ALIAS_COLONNE.get(chiave, chiave)
        out[chiave] = v
    return out


def carica_proposte(percorso: str, saltate: list | None = None,
                    ignorate: dict | None = None) -> list[dict]:
    """Legge TSV (storico) o CSV con virgole (elenco rivisto). Le righe con
    `needs_manual_decision` valorizzato o esito manuale NON entrano mai: se
    `saltate` e' una lista, ci finiscono (tenant, piattaforma) per il report.
    Se il file ha la colonna `esito`, agiscono SOLO le righe `proposta`: le altre
    (invariato, lasciato_da_parte, ...) non producono nessuna scrittura, nemmeno
    uno svuotamento, e vengono contate in `ignorate` (dict esito -> n). Senza la
    colonna (TSV storico) ogni riga e' una proposta. Lo stesso account due volte
    fra le righe che agiscono ferma lo script prima di leggere il DB."""
    with open(percorso, encoding="utf-8", newline="") as f:
        testo = f.read()
    primo = testo.split("\n", 1)[0]
    delim = "\t" if "\t" in primo else ","
    righe = [_normalizza_riga(r) for r in csv.DictReader(testo.splitlines(), delimiter=delim)]
    if righe:
        chiavi = tuple(righe[0].keys())
        if chiavi[:len(COLONNE_ATTESE)] != COLONNE_ATTESE and not all(
                c in chiavi for c in COLONNE_ATTESE):
            raise SystemExit(f"intestazione non valida: {chiavi}")
    valide = []
    ha_esito = bool(righe) and "esito" in righe[0]
    viste: dict = {}
    for n, r in enumerate(righe, 2):
        esito_tsv = (r.get("esito") or "").strip()
        manuale = (r.get("needs manual decision") or "").strip().lower()
        if manuale in ("si", "sì", "yes", "true", "1") or esito_tsv in ESITI_MANUALI:
            if saltate is not None:
                saltate.append((r["tenant"].strip(), r["piattaforma"].strip()))
            continue
        if ha_esito and esito_tsv != "proposta":
            if esito_tsv not in ESITI_VALIDI:
                raise SystemExit(f"riga {n}: esito sconosciuto {esito_tsv!r}")
            if ignorate is not None:
                ignorate[esito_tsv or "(vuoto)"] = ignorate.get(esito_tsv or "(vuoto)", 0) + 1
            continue
        classe = (r["classe"] or "").strip()
        if esito_tsv in ("invariato", "lasciato_da_parte") and classe not in CLASSI:
            classe = "-"   # righe senza classe di riparazione: nessun nome da scrivere
        if classe != "-" and classe not in CLASSI:
            raise SystemExit(f"riga {n}: classe sconosciuta {classe!r}")
        pid = r["piattaforma"].strip()
        slug = r["tenant"].strip()
        if (slug, pid) in viste:
            raise SystemExit(f"riga {n}: account {pid}/{slug} gia' alla riga {viste[(slug, pid)]}: "
                             "due proposte sullo stesso dato, correggere il file")
        viste[(slug, pid)] = n
        if esito_tsv not in ESITI_VALIDI:
            raise SystemExit(f"riga {n}: esito sconosciuto {esito_tsv!r}")
        nome_att = (r["nome attuale"] or "").strip() or None
        dom_att = (r["dominio attuale"] or "").strip() or None
        nome_nuovo = (r["nome proposto"] or "").strip() or None
        dom_nuovo = (r["dominio proposto"] or "").strip() or None
        if esito_tsv in ("invariato", "lasciato_da_parte"):
            nome_nuovo = nome_att if esito_tsv == "invariato" else None
            dom_nuovo = dom_att if esito_tsv == "invariato" else dom_nuovo
        if dom_nuovo:
            dom_nuovo = normalize_company_domain(dom_nuovo)
            if not dom_nuovo:
                raise SystemExit(f"riga {n}: dominio proposto non valido {r['dominio proposto']!r}")
        if nome_nuovo and not nome_valido(nome_nuovo, pid, slug):
            raise SystemExit(f"riga {n}: nome proposto respinto (QID/segnaposto): {nome_nuovo!r}")
        if "D" in classe and not (nome_nuovo or dom_nuovo) and esito_tsv != "lasciato_da_parte":
            raise SystemExit(f"riga {n}: classe {classe} senza fonte dichiarata non si ripara")
        if ("C" in classe or "E" in classe) and not (r["prova con fonte"] or "").strip():
            raise SystemExit(f"riga {n}: classe {classe} senza prova indipendente")
        valide.append({
            "tenant": slug,
            "piattaforma": pid,
            "offerte": int(r["offerte"] or 0),
            "nome_attuale": nome_att,
            "dominio_attuale": dom_att,
            "nome_nuovo": nome_nuovo,
            "dominio_nuovo": dom_nuovo,
            "fonte": (r["prova con fonte"] or "").strip(),
            "classe": classe,
            "esito_tsv": esito_tsv,
        })
    return valide


def _connetti(dsn: str, *, scrittura: bool):
    import psycopg
    opzioni = "-c statement_timeout=60000" + ("" if scrittura else " -c default_transaction_read_only=on")
    return psycopg.connect(dsn, autocommit=True, options=opzioni)


def pianifica(conn, proposte: list[dict]) -> list[dict]:
    """Legge lo stato attuale e calcola il delta senza scrivere nulla."""
    piano = []
    for p in proposte:
        riga = conn.execute("""
            SELECT id::text, company_name, company_name_source, site_domain, site_domain_source
              FROM ats_companies WHERE platform_id=%s AND slug=%s
        """, (p["piattaforma"], p["tenant"])).fetchone()
        if not riga:
            piano.append({**p, "esito": "assente"})
            continue
        cid, nome_db, nome_src, dom_db, dom_src = riga
        if p.get("esito_tsv") == "lasciato_da_parte":
            piano.append({**p, "esito": "lasciato_da_parte"})
            continue
        pid, slug = p["piattaforma"], p["tenant"]
        # Se il nome attuale e' cambiato da quando e' stata letta la proposta
        # e non era un QID/segnaposto, non lo sovrascriviamo alla cieca.
        if (nome_db != p["nome_attuale"] and nome_valido(nome_db, pid, slug)
                and p["nome_nuovo"] is not None and classe_solo_nome(p["classe"])):
            piano.append({**p, "esito": "conflitto_nome_nuovo", "nome_db": nome_db})
            continue
        nuovo_nome = p["nome_nuovo"] if nome_db != p["nome_nuovo"] else nome_db
        nuovo_dom = p["dominio_nuovo"] if "dominio_nuovo" in p and p["dominio_nuovo"] != dom_db else dom_db
        cambia_nome = nuovo_nome != nome_db
        cambia_dom = nuovo_dom != dom_db
        claims = []
        if nome_db and (e_qid(nome_db) or not nome_valido(nome_db, pid, slug)
                        or ("C" in p["classe"] and cambia_nome)):
            domini = sorted({d for d in (dom_db, nuovo_dom) if d})
            claims = [r[0] for r in conn.execute("""
                SELECT claim_id::text FROM company_claims
                 WHERE source IN ('ats', 'company_domains') AND attribute IN ('trade_name', 'legal_name')
                   AND value_text = %s AND status = 'active'
                   AND ((source = 'ats' AND source_record_id = %s)
                        OR entity_key = ANY(%s::text[]))
            """, (nome_db, cid, [f"domain:{d}" for d in domini])).fetchall()]
        domini_da_ripulire = []
        for d in sorted({d for d in (dom_db, nuovo_dom) if d}):
            cd = conn.execute("SELECT company_name FROM company_domains WHERE domain=%s", (d,)).fetchone()
            if not cd:
                continue
            nome_cd = cd[0]
            if not nome_cd:
                continue
            if (e_qid(nome_cd) or not nome_valido(nome_cd, pid, slug)
                    or (nome_cd == nome_db and "C" in p["classe"])):
                nuovo_cd = nuovo_nome if (nuovo_dom == d or d in (dom_db, nuovo_dom)) else None
                if nuovo_cd != nome_cd:
                    domini_da_ripulire.append({"domain": d, "nome_db": nome_cd, "nuovo_nome": nuovo_cd})
        piano.append({
            **p, "company_id": cid, "nome_db": nome_db, "nome_src": nome_src,
            "dom_db": dom_db, "dom_src": dom_src, "nuovo_nome": nuovo_nome,
            "nuovo_dom": nuovo_dom, "cambia_nome": cambia_nome, "cambia_dom": cambia_dom,
            "claim_ids": claims, "company_domains": domini_da_ripulire,
            "esito": "da_riparare" if (cambia_nome or cambia_dom or claims or domini_da_ripulire) else "invariato",
        })
    _deduplica_condivisi(piano)
    return piano


def _deduplica_condivisi(piano: list[dict]) -> None:
    """Dati toccati da piu' account (stesso dominio in `company_domains`, stesso claim):
    si scrivono UNA volta sola. Se due account vogliono per lo stesso dominio nomi
    diversi, nessuno dei due lo scrive (campo intatto meglio di un valore scelto a
    caso) e il conflitto resta nel piano come `conflitto_domini`."""
    per_dominio: dict[str, set] = {}
    for v in piano:
        for cd in v.get("company_domains") or []:
            per_dominio.setdefault(cd["domain"], set()).add(cd["nuovo_nome"])
    proprietari: dict[str, int] = {}
    claim_visti: set = set()
    for i, v in enumerate(piano):
        if "company_id" not in v:
            continue
        v["conflitto_domini"] = []
        tenuti = []
        for cd in v.get("company_domains") or []:
            d = cd["domain"]
            if len(per_dominio[d]) > 1:
                v["conflitto_domini"].append(d)
            elif d not in proprietari:
                proprietari[d] = i
                tenuti.append(cd)
        v["company_domains"] = tenuti
        v["claim_ids"] = [c for c in v["claim_ids"] if c not in claim_visti]
        claim_visti.update(v["claim_ids"])
        v["esito"] = ("da_riparare" if (v["cambia_nome"] or v["cambia_dom"] or v["claim_ids"]
                                         or v["company_domains"]) else "invariato")


def classe_solo_nome(classe: str) -> bool:
    return classe in {"A", "B", "D", "anomalia"}


def _scrivi_backup(fp, voce: dict) -> None:
    fp.write(json.dumps(voce, ensure_ascii=False) + "\n")
    fp.flush()
    os.fsync(fp.fileno())


def applica(conn, piano: list[dict], backup_path: str, lotto: int = 100) -> dict:
    da_fare = [v for v in piano if v["esito"] == "da_riparare"]
    fd = os.open(backup_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    stats = {"aggiornate": 0, "claim_revocati": 0, "company_domains": 0, "backup": backup_path}
    with os.fdopen(fd, "w", encoding="utf-8") as fp:
        for i in range(0, len(da_fare), lotto):
            blocco = da_fare[i:i + lotto]
            with conn.transaction():
                for v in blocco:
                    _scrivi_backup(fp, {"tipo": "ats_companies", **v})
                    cur = conn.execute("""
                        UPDATE ats_companies
                           SET company_name = %s,
                               company_name_source = CASE WHEN %s THEN %s ELSE company_name_source END,
                               site_domain = %s,
                               site_domain_source = CASE WHEN %s THEN 'ripara:nomi-1217' ELSE site_domain_source END
                         WHERE id = %s::uuid
                           AND company_name IS NOT DISTINCT FROM %s
                           AND site_domain IS NOT DISTINCT FROM %s
                    """, (v["nuovo_nome"], v["cambia_nome"], f"ripara:{v['classe'].lower()}-1217",
                          v["nuovo_dom"], v["cambia_dom"], v["company_id"],
                          v["nome_db"], v["dom_db"]))
                    stats["aggiornate"] += cur.rowcount
                    if v["claim_ids"]:
                        cur = conn.execute("""
                            UPDATE company_claims SET status='revoked'
                             WHERE claim_id = ANY(%s::uuid[]) AND status='active'
                        """, (v["claim_ids"],))
                        stats["claim_revocati"] += cur.rowcount
                        _scrivi_backup(fp, {"tipo": "company_claims", "company_id": v["company_id"],
                                            "claim_ids": v["claim_ids"]})
                    for cd in v.get("company_domains") or []:
                        _scrivi_backup(fp, {"tipo": "company_domains", "company_id": v["company_id"], **cd})
                        cur = conn.execute("""
                            UPDATE company_domains SET company_name = %s
                             WHERE domain = %s AND company_name IS NOT DISTINCT FROM %s
                        """, (cd["nuovo_nome"], cd["domain"], cd["nome_db"]))
                        stats["company_domains"] += cur.rowcount
    return stats


def annulla(conn, backup_path: str, *, conferma: bool) -> dict:
    with open(backup_path, encoding="utf-8") as f:
        voci = [json.loads(linea) for linea in f if linea.strip()]
    stats = {"ripristinate": 0, "saltate_per_modifiche_successive": 0, "dry_run": not conferma}
    for v in reversed(voci):
        if v["tipo"] == "company_claims":
            if conferma:
                conn.execute("UPDATE company_claims SET status='active' WHERE claim_id = ANY(%s::uuid[]) AND status='revoked'",
                             (v["claim_ids"],))
            continue
        if v["tipo"] == "company_domains":
            if conferma:
                cur = conn.execute("""
                    UPDATE company_domains SET company_name = %s
                     WHERE domain = %s AND company_name IS NOT DISTINCT FROM %s
                """, (v["nome_db"], v["domain"], v["nuovo_nome"]))
                stats["ripristinate" if cur.rowcount else "saltate_per_modifiche_successive"] += 1
            continue
        if not conferma:
            stats["ripristinate"] += 1
            continue
        cur = conn.execute("""
            UPDATE ats_companies
               SET company_name = %s, company_name_source = %s,
                   site_domain = %s, site_domain_source = %s
             WHERE id = %s::uuid
               AND company_name IS NOT DISTINCT FROM %s
               AND site_domain IS NOT DISTINCT FROM %s
        """, (v["nome_db"], v["nome_src"], v["dom_db"], v["dom_src"], v["company_id"],
              v["nuovo_nome"], v["nuovo_dom"]))
        if cur.rowcount:
            stats["ripristinate"] += 1
        else:
            stats["saltate_per_modifiche_successive"] += 1
    return stats


def riepilogo(piano: list[dict]) -> dict:
    out = {"totale": len(piano), "per_classe": {}, "esiti": {}}
    for v in piano:
        c = v["classe"]
        out["per_classe"].setdefault(c, {"tenant": 0, "offerte": 0, "con_nome": 0, "con_dominio": 0, "senza_nome": 0})
        out["per_classe"][c]["tenant"] += 1
        out["per_classe"][c]["offerte"] += v["offerte"]
        out["per_classe"][c]["con_nome"] += bool(v.get("nuovo_nome"))
        out["per_classe"][c]["con_dominio"] += bool(v.get("nuovo_dom"))
        out["per_classe"][c]["senza_nome"] += not v.get("nuovo_nome")
        out["esiti"][v["esito"]] = out["esiti"].get(v["esito"], 0) + 1
        for d in v.get("conflitto_domini") or []:
            out.setdefault("conflitti_domini", {}).setdefault(d, []).append(v["tenant"])
    out["azioni"] = {
        "nome_cambiato": sum(1 for v in piano if v.get("cambia_nome")),
        "nome_svuotato": sum(1 for v in piano if v.get("cambia_nome") and v.get("nuovo_nome") is None),
        "dominio_cambiato": sum(1 for v in piano if v.get("cambia_dom")),
        "dominio_svuotato": sum(1 for v in piano if v.get("cambia_dom") and v.get("nuovo_dom") is None),
        "claim_da_revocare": sum(len(v.get("claim_ids") or []) for v in piano),
        "company_domains_da_pulire": sum(len(v.get("company_domains") or []) for v in piano),
    }
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--proposte", help="TSV/CSV delle proposte (max 400 righe attive)")
    ap.add_argument("--dry-run", action="store_true", help="default: sola lettura")
    ap.add_argument("--applica", action="store_true")
    ap.add_argument("--annulla", action="store_true")
    ap.add_argument("--conferma", action="store_true")
    ap.add_argument("--backup-file")
    ap.add_argument("--lotto", type=int, default=100)
    args = ap.parse_args(argv)
    dsn = os.environ.get("ATS_DATABASE_URL")
    if not dsn:
        print("STOP: ATS_DATABASE_URL non impostata", file=sys.stderr)
        return 2
    if args.annulla:
        if not args.backup_file or not os.path.isfile(args.backup_file):
            print("STOP: --annulla richiede --backup-file esistente", file=sys.stderr)
            return 2
        with _connetti(dsn, scrittura=args.conferma) as conn:
            res = annulla(conn, args.backup_file, conferma=args.conferma)
            if not args.conferma:
                conn.rollback()
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if not args.proposte:
        print("STOP: serve --proposte", file=sys.stderr)
        return 2
    if args.applica and (not args.conferma or not args.backup_file):
        print("STOP: --applica richiede --conferma e --backup-file (inesistente)", file=sys.stderr)
        return 2
    if args.applica and os.path.exists(args.backup_file):
        print("STOP: --backup-file esiste gia': non lo sovrascrivo", file=sys.stderr)
        return 2
    t0 = time.time()
    saltate: list = []
    ignorate: dict = {}
    proposte = carica_proposte(args.proposte, saltate, ignorate)
    with _connetti(dsn, scrittura=args.applica) as conn:
        piano = pianifica(conn, proposte)
        if args.applica:
            res = applica(conn, piano, args.backup_file, args.lotto)
        else:
            conn.rollback()
            res = {"dry_run": True, "scritture_db": 0}
    print(json.dumps({"riepilogo": riepilogo(piano), "risultato": res,
                      "saltate_needs_manual_decision": len(saltate),
                      "righe_ignorate_per_esito": ignorate,
                      "secondi": round(time.time() - t0, 1)}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
