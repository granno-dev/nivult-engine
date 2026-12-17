#!/usr/bin/env python3
"""Riparazione nomi/domini datori da un PIANO approvato — 17/12/2026.

Tre passi, ognuno da riga di comando:

1. `--genera-piano`: offline, senza DB. Dalle righe riviste (`nomi6-azioni.csv`)
   e dall'estratto in sola lettura dello stato (`stato-*.jsonl`) scrive il piano:
   per riga account, valori prima/dopo di nome e dominio (con le sorgenti),
   claim da revocare, righe `company_domains` prima/dopo. Accanto `<piano>.meta.json`
   con sha256 e conteggio.
2. `--piano P --sha256 H --attese N [--conferma --registro R]`: sha e conteggio si
   verificano PRIMA di connettersi. Ogni riga e' una transazione: lock, rilettura,
   confronto col «prima»; se anche un solo valore e' diverso la riga intera
   (nome, claim, company_domains) si salta e si conta. Il registro dichiara solo
   le righe committate; `<registro>.meta.json` ne porta sha e conteggio.
3. `--annulla --registro R --sha256 H --attese N [--conferma]`: rimette il «prima»
   solo dove il valore vivo e' ancora il «dopo»; riattiva SOLO i claim revocati da
   quel giro. A secco conta davvero (stesse letture, nessuna scrittura).

Non tocca mai `id`, `platform_id`, `slug`, `golden_id`. Il nome nuovo non viene
mai scritto su un dominio vecchio giudicato sbagliato.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))
from nivult.ats.company_names import nome_valido
from nivult.domain_guard import normalize_company_domain

SORGENTE = "ripara:nomi-1217"


class Salta(Exception):
    """La riga viva non e' piu' quella del piano: si salta tutta."""


def sha256_file(percorso: str) -> str:
    with open(percorso, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _scrivi_con_meta(percorso: str, righe: list[dict], extra: dict) -> dict:
    fd = os.open(percorso, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for r in righe:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    meta = {**extra, "righe": len(righe), "sha256": sha256_file(percorso)}
    with open(percorso + ".meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    return meta


def carica_verificato(percorso: str, sha: str, attese: int) -> list[dict]:
    """sha256 e conteggio (argomento e meta) devono combaciare: niente DB prima."""
    if not percorso or not os.path.isfile(percorso):
        raise SystemExit(f"STOP: file assente {percorso!r}")
    vero = sha256_file(percorso)
    if vero != sha:
        raise SystemExit(f"STOP: sha256 {vero} diverso da quello approvato {sha}")
    with open(percorso, encoding="utf-8") as f:
        righe = [json.loads(x) for x in f if x.strip()]
    meta_p = percorso + ".meta.json"
    meta = json.loads(Path(meta_p).read_text(encoding="utf-8")) if os.path.isfile(meta_p) else {}
    if len(righe) != attese or meta.get("righe") != attese or meta.get("sha256") != sha:
        raise SystemExit(f"STOP: conteggio {len(righe)}/meta {meta.get('righe')} "
                         f"diverso dalle {attese} attese")
    return righe


# ---------------------------------------------------------------- 1. piano
def genera_piano(azioni_csv: str, stato_jsonl: str) -> tuple[list[dict], dict]:
    stato = {}
    for linea in Path(stato_jsonl).read_text(encoding="utf-8").split("\n"):
        if linea.strip():
            s = json.loads(linea)
            stato[s["account"]] = s
    piano, scarti = [], {}
    for r in csv.DictReader(io.StringIO(Path(azioni_csv).read_text(encoding="utf-8"), newline="")):
        acc = r["account"].strip()
        pid, slug = acc.split("/", 1)
        s = stato.get(acc)
        nome_prima = r["nome_prima"] or None
        dom_prima = r["dominio_prima"] or None
        if not s or not s.get("company_id"):
            scarti[acc] = "assente"
            continue
        if (s["company_name"], s["site_domain"]) != (nome_prima, dom_prima):
            scarti[acc] = "stato_diverso_dalla_revisione"
            continue
        nome_dopo = r["nome_dopo"] or None
        dom_dopo = normalize_company_domain(r["dominio_dopo"]) if r["dominio_dopo"] else None
        if r["dominio_dopo"] and not dom_dopo:
            raise SystemExit(f"{acc}: dominio dopo non valido {r['dominio_dopo']!r}")
        if nome_dopo and not nome_valido(nome_dopo, pid, slug):
            raise SystemExit(f"{acc}: nome dopo respinto {nome_dopo!r}")
        cambia_nome = nome_dopo != nome_prima
        cambia_dom = dom_dopo != dom_prima
        claim = sorted(c["claim_id"] for c in s["claims"]) if cambia_nome and nome_prima else []
        cd = []
        for d in s["company_domains"]:
            if d["company_name"] is None or d["company_name"] != nome_prima or not cambia_nome:
                continue
            if d["domain"] == dom_dopo:
                cd.append({"domain": d["domain"], "prima": d["company_name"], "dopo": nome_dopo})
            elif not nome_valido(d["company_name"], pid, slug):
                # dominio vecchio giudicato sbagliato: si toglie il segnaposto,
                # MAI si scrive il nome nuovo.
                cd.append({"domain": d["domain"], "prima": d["company_name"], "dopo": None})
        if not (cambia_nome or cambia_dom or claim or cd):
            scarti[acc] = "invariato"
            continue
        piano.append({
            "account": acc, "company_id": s["company_id"],
            "prima": {"company_name": nome_prima, "company_name_source": s["company_name_source"],
                      "site_domain": dom_prima, "site_domain_source": s["site_domain_source"]},
            "dopo": {"company_name": nome_dopo,
                     "company_name_source": SORGENTE if cambia_nome else s["company_name_source"],
                     "site_domain": dom_dopo,
                     "site_domain_source": SORGENTE if cambia_dom else s["site_domain_source"]},
            "claim_ids": claim, "company_domains": cd,
        })
    _condivisi(piano, scarti)
    piano.sort(key=lambda v: v["account"])
    return piano, scarti


def _condivisi(piano: list[dict], scarti: dict) -> None:
    """Un dominio o un claim condiviso si scrive una volta; due «dopo» diversi
    sullo stesso dominio: nessuno lo scrive."""
    voluti: dict[str, set] = {}
    for v in piano:
        for cd in v["company_domains"]:
            voluti.setdefault(cd["domain"], set()).add(cd["dopo"])
    presi_d, presi_c = set(), set()
    for v in piano:
        tenuti = []
        for cd in v["company_domains"]:
            if len(voluti[cd["domain"]]) > 1:
                scarti[f"{v['account']}#{cd['domain']}"] = "conflitto_dominio"
            elif cd["domain"] not in presi_d:
                presi_d.add(cd["domain"])
                tenuti.append(cd)
        v["company_domains"] = tenuti
        v["claim_ids"] = [c for c in v["claim_ids"] if c not in presi_c]
        presi_c.update(v["claim_ids"])


# ---------------------------------------------------------------- 2. applica / annulla
_LEGGI = """SELECT company_name, company_name_source, site_domain, site_domain_source
              FROM ats_companies WHERE id = %s::uuid"""


def _vivo(conn, cid: str, lock: bool) -> dict | None:
    r = conn.execute(_LEGGI + (" FOR UPDATE" if lock else ""), (cid,)).fetchone()
    return None if r is None else dict(zip(
        ("company_name", "company_name_source", "site_domain", "site_domain_source"), r))


def _claim_stati(conn, ids: list[str], lock: bool) -> dict:
    if not ids:
        return {}
    return dict(conn.execute(
        "SELECT claim_id::text, status FROM company_claims WHERE claim_id = ANY(%s::uuid[])"
        + (" FOR UPDATE" if lock else ""), (ids,)).fetchall())


def _cd_nome(conn, dominio: str, lock: bool):
    r = conn.execute("SELECT company_name FROM company_domains WHERE domain = %s"
                     + (" FOR UPDATE" if lock else ""), (dominio,)).fetchone()
    return ("<assente>",) if r is None else r


def _uno(cur) -> None:
    if cur.rowcount != 1:
        raise Salta("rowcount")


def _passo(conn, v: dict, da: str, a: str, stato_claim_da: str, stato_claim_a: str,
           scrivi: bool) -> None:
    """Porta la riga da `da` ad `a` (prima->dopo o dopo->prima). Verifica tutto
    prima di scrivere; qualunque differenza alza `Salta`."""
    if _vivo(conn, v["company_id"], scrivi) != v[da]:
        raise Salta("ats_companies")
    stati = _claim_stati(conn, v["claim_ids"], scrivi)
    if any(stati.get(c) != stato_claim_da for c in v["claim_ids"]):
        raise Salta("company_claims")
    for cd in v["company_domains"]:
        if _cd_nome(conn, cd["domain"], scrivi)[0] != cd[da]:
            raise Salta("company_domains")
    if not scrivi:
        return
    x = v[a]
    _uno(conn.execute("""
        UPDATE ats_companies SET company_name=%s, company_name_source=%s,
               site_domain=%s, site_domain_source=%s
         WHERE id=%s::uuid AND company_name IS NOT DISTINCT FROM %s
           AND site_domain IS NOT DISTINCT FROM %s""",
        (x["company_name"], x["company_name_source"], x["site_domain"], x["site_domain_source"],
         v["company_id"], v[da]["company_name"], v[da]["site_domain"])))
    if v["claim_ids"]:
        cur = conn.execute("UPDATE company_claims SET status=%s WHERE claim_id = ANY(%s::uuid[])"
                           " AND status=%s", (stato_claim_a, v["claim_ids"], stato_claim_da))
        if cur.rowcount != len(v["claim_ids"]):
            raise Salta("company_claims")
    for cd in v["company_domains"]:
        _uno(conn.execute("UPDATE company_domains SET company_name=%s WHERE domain=%s"
                          " AND company_name IS NOT DISTINCT FROM %s",
                          (cd[a], cd["domain"], cd[da])))


def esegui(conn, righe: list[dict], *, verso: str, scrivi: bool) -> tuple[list[dict], dict]:
    """verso 'applica' (prima->dopo) o 'annulla' (dopo->prima). Una riga = una
    transazione; ritorna le righe davvero committate (o, a secco, eseguibili)."""
    if conn.info.transaction_status != 0:
        raise SystemExit("STOP: connessione con transazione aperta")
    da, a = ("prima", "dopo") if verso == "applica" else ("dopo", "prima")
    sc_da, sc_a = ("active", "revoked") if verso == "applica" else ("revoked", "active")
    fatte, stats = [], {"fatte": 0, "saltate": {}, "a_secco": not scrivi}
    sequenza = righe if verso == "applica" else list(reversed(righe))
    for v in sequenza:
        try:
            with conn.transaction():
                _passo(conn, v, da, a, sc_da, sc_a, scrivi)
        except Salta as e:
            stats["saltate"][str(e)] = stats["saltate"].get(str(e), 0) + 1
            continue
        fatte.append(v)
        stats["fatte"] += 1
    return fatte, stats


def _connetti(dsn: str, scrittura: bool):
    import psycopg
    opz = "-c statement_timeout=60000 -c lock_timeout=5000"
    if not scrittura:
        opz += " -c default_transaction_read_only=on"
    return psycopg.connect(dsn, autocommit=True, options=opz)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--genera-piano", action="store_true")
    ap.add_argument("--azioni")
    ap.add_argument("--stato")
    ap.add_argument("--piano")
    ap.add_argument("--registro")
    ap.add_argument("--sha256")
    ap.add_argument("--attese", type=int)
    ap.add_argument("--annulla", action="store_true")
    ap.add_argument("--conferma", action="store_true")
    a = ap.parse_args(argv)
    if a.genera_piano:
        piano, scarti = genera_piano(a.azioni, a.stato)
        meta = _scrivi_con_meta(a.piano, piano, {"azioni": a.azioni, "stato": a.stato,
                                                 "fuori_piano": scarti})
        print(json.dumps({k: meta[k] for k in ("righe", "sha256")} | {"fuori_piano": len(scarti)}))
        return 0
    if a.sha256 is None or a.attese is None:
        print("STOP: servono --sha256 e --attese", file=sys.stderr)
        return 2
    if a.conferma and not a.registro:
        print("STOP: --conferma richiede --registro", file=sys.stderr)
        return 2
    sorgente = a.registro if a.annulla else a.piano
    righe = carica_verificato(sorgente, a.sha256, a.attese)   # prima del DB
    if a.conferma and not a.annulla and os.path.exists(a.registro):
        print("STOP: il registro esiste gia'", file=sys.stderr)
        return 2
    dsn = os.environ.get("ATS_DATABASE_URL")
    if not dsn:
        print("STOP: ATS_DATABASE_URL non impostata", file=sys.stderr)
        return 2
    with _connetti(dsn, a.conferma) as conn:
        fatte, stats = esegui(conn, righe, verso="annulla" if a.annulla else "applica",
                              scrivi=a.conferma)
    if a.conferma and not a.annulla:
        stats["registro"] = _scrivi_con_meta(a.registro, fatte, {"piano_sha256": a.sha256})
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
