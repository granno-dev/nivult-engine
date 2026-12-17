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
   (nome, claim, company_domains) si salta e si conta. Un errore del DB su una
   riga (lock, deadlock, timeout) salta e conta quella riga, mai l'uscita.
   Il registro si scrive riga per riga con fsync: `intenzione` prima del commit,
   `applicata` dopo; `<registro>.meta.json` (sha, righe) solo a fine giro.
3. `--annulla --registro R --sha256 H --attese N [--conferma]` (N = righe del
   registro): rimette il «prima» solo dove il valore vivo e' ancora il «dopo»;
   un'`intenzione` senza `applicata` (giro interrotto fra commit e registro) si
   decide sul valore vivo: se e' ancora il «prima» non e' mai stata committata.
   Riattiva SOLO i claim revocati da quel giro. A secco conta davvero.
`--raw` (estratto account -> nomi grezzi) toglie dal piano le righe svuotate il
cui raw porta un nome valido per la regola: il crawler lo rimetterebbe.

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
from nivult.ats.company_names import nome_valido, pulisci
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


def carica_verificato(percorso: str, sha: str, attese: int,
                      meta_obbligatoria: bool = True) -> list[dict]:
    """sha256 e conteggio (argomento e meta) devono combaciare: niente DB prima.
    Il registro di un giro interrotto non ha meta: valgono sha e righe date."""
    if not percorso or not os.path.isfile(percorso):
        raise SystemExit(f"STOP: file assente {percorso!r}")
    vero = sha256_file(percorso)
    if vero != sha:
        raise SystemExit(f"STOP: sha256 {vero} diverso da quello approvato {sha}")
    with open(percorso, encoding="utf-8") as f:
        righe = [json.loads(x) for x in f if x.strip()]
    meta_p = percorso + ".meta.json"
    meta = json.loads(Path(meta_p).read_text(encoding="utf-8")) if os.path.isfile(meta_p) else {}
    meta_ok = (not meta and not meta_obbligatoria) or (
        meta.get("righe") == attese and meta.get("sha256") == sha)
    if len(righe) != attese or not meta_ok:
        raise SystemExit(f"STOP: conteggio {len(righe)}/meta {meta.get('righe')} "
                         f"diverso dalle {attese} attese")
    return righe


# ---------------------------------------------------------------- 1. piano
def _raw_validi(raw_jsonl: str | None) -> dict[str, list]:
    if not raw_jsonl:
        return {}
    out = {}
    for linea in Path(raw_jsonl).read_text(encoding="utf-8").split("\n"):
        if linea.strip():
            r = json.loads(linea)
            out[r["account"]] = r.get("raw") or []
    return out


def genera_piano(azioni_csv: str, stato_jsonl: str,
                 raw_jsonl: str | None = None) -> tuple[list[dict], dict]:
    raw = _raw_validi(raw_jsonl)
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
        if nome_prima and not nome_dopo and any(
                pulisci(x, pid, slug) for x in raw.get(acc, []) if isinstance(x, str)):
            scarti[acc] = "nome_valido_nel_raw"
            continue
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


def _annota(registro, voce: dict) -> None:
    """Una voce del registro, resa durevole subito (fsync)."""
    if registro is None:
        return
    registro.write(json.dumps(voce, ensure_ascii=False, sort_keys=True) + "\n")
    registro.flush()
    os.fsync(registro.fileno())


def righe_da_registro(voci: list[dict]) -> list[dict]:
    """Le `intenzione` in ordine; quelle senza `applicata` portano
    `solo_intenzione`: si decidono sul valore vivo."""
    applicate = {x["account"] for x in voci if x.get("tipo") == "applicata"}
    out = []
    for x in voci:
        if x.get("tipo") == "intenzione":
            v = dict(x["riga"])
            if v["account"] not in applicate:
                v["solo_intenzione"] = True
            out.append(v)
    return out


def _ancora_prima(conn, v: dict) -> bool:
    try:
        _passo(conn, v, "prima", "dopo", "active", "revoked", False)
    except Salta:
        return False
    return True


def esegui(conn, righe: list[dict], *, verso: str, scrivi: bool,
           registro=None) -> tuple[list[dict], dict]:
    """verso 'applica' (prima->dopo) o 'annulla' (dopo->prima). Una riga = una
    transazione; un errore del DB su una riga la salta e la conta. Ritorna le
    righe davvero committate (o, a secco, eseguibili)."""
    import psycopg
    if conn.info.transaction_status != 0:
        raise SystemExit("STOP: connessione con transazione aperta")
    da, a = ("prima", "dopo") if verso == "applica" else ("dopo", "prima")
    sc_da, sc_a = ("active", "revoked") if verso == "applica" else ("revoked", "active")
    fatte = []
    stats = {"fatte": 0, "saltate": {}, "errori_db": {}, "non_committate": 0,
             "a_secco": not scrivi}
    sequenza = righe if verso == "applica" else list(reversed(righe))
    for v in sequenza:
        if conn.closed:
            stats["connessione_persa"] = stats.get("connessione_persa", 0) + 1
            continue
        try:
            if verso == "annulla" and v.get("solo_intenzione") and _ancora_prima(conn, v):
                stats["non_committate"] += 1
                continue
            with conn.transaction():
                _passo(conn, v, da, a, sc_da, sc_a, scrivi)
                if scrivi:
                    _annota(registro, {"tipo": "intenzione", "riga": v})
            if scrivi:
                _annota(registro, {"tipo": "applicata", "account": v["account"]})
        except Salta as e:
            stats["saltate"][str(e)] = stats["saltate"].get(str(e), 0) + 1
            continue
        except psycopg.Error as e:
            nome = type(e).__name__
            stats["errori_db"][nome] = stats["errori_db"].get(nome, 0) + 1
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
    ap.add_argument("--raw")
    ap.add_argument("--piano")
    ap.add_argument("--registro")
    ap.add_argument("--sha256")
    ap.add_argument("--attese", type=int)
    ap.add_argument("--annulla", action="store_true")
    ap.add_argument("--conferma", action="store_true")
    a = ap.parse_args(argv)
    if a.genera_piano:
        piano, scarti = genera_piano(a.azioni, a.stato, a.raw)
        meta = _scrivi_con_meta(a.piano, piano, {"azioni": a.azioni, "stato": a.stato,
                                                 "raw": a.raw, "fuori_piano": scarti})
        print(json.dumps({k: meta[k] for k in ("righe", "sha256")} | {"fuori_piano": len(scarti)}))
        return 0
    if a.sha256 is None or a.attese is None:
        print("STOP: servono --sha256 e --attese", file=sys.stderr)
        return 2
    if a.conferma and not a.registro:
        print("STOP: --conferma richiede --registro", file=sys.stderr)
        return 2
    sorgente = a.registro if a.annulla else a.piano
    righe = carica_verificato(sorgente, a.sha256, a.attese,   # prima del DB
                              meta_obbligatoria=not a.annulla)
    if a.annulla:
        righe = righe_da_registro(righe)
    if a.conferma and not a.annulla and os.path.exists(a.registro):
        print("STOP: il registro esiste gia'", file=sys.stderr)
        return 2
    dsn = os.environ.get("ATS_DATABASE_URL")
    if not dsn:
        print("STOP: ATS_DATABASE_URL non impostata", file=sys.stderr)
        return 2
    registro = None
    if a.conferma and not a.annulla:
        fd = os.open(a.registro, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        registro = os.fdopen(fd, "w", encoding="utf-8")
    try:
        with _connetti(dsn, a.conferma) as conn:
            _fatte, stats = esegui(conn, righe, verso="annulla" if a.annulla else "applica",
                                   scrivi=a.conferma, registro=registro)
    finally:
        if registro is not None:
            registro.close()
    if registro is not None:
        with open(a.registro, encoding="utf-8") as f:
            n = sum(1 for x in f if x.strip())
        meta = {"piano_sha256": a.sha256, "righe": n, "sha256": sha256_file(a.registro)}
        Path(a.registro + ".meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
        stats["registro"] = meta
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
