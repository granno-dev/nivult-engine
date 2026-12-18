#!/usr/bin/env python3
"""Riparazione nomi/domini datori da un PIANO approvato — 17/12/2026.

Tre passi, ognuno da riga di comando:

1. `--genera-piano`: offline, senza DB. Dalle righe riviste (`nomi6-azioni.csv`)
   e dall'estratto in sola lettura dello stato (`stato-*.jsonl`) scrive il piano:
   per riga account, valori prima/dopo di nome e dominio (con le sorgenti),
   claim da revocare, righe `company_domains` prima/dopo. Accanto `<piano>.meta.json`
   con sha256 e conteggio.
2. `--piano P --sha256 H --attese N [--conferma]`: sha e conteggio si
   verificano PRIMA di connettersi; lo script rifiuta di partire senza la
   migrazione 0138. Ogni riga e' una transazione con
   `SET LOCAL nivult.ripara_nomi = 'on'` (sblocca i trigger di protezione):
   lock, rilettura, confronto col «prima»; se anche un solo valore e' diverso
   la riga intera (nome, claim, company_domains) si salta e si conta. La voce
   di undo va in `migration_undo_log` nella STESSA transazione: niente file di
   registro. Con --conferma stampa il `batch`. Exit 1 se anche una sola riga
   e' saltata per errore DB o connessione persa.
3. `--annulla` senza --batch/--conferma elenca i batch aperti;
   `--annulla --batch B [--conferma]` rimette il «prima» solo dove il valore
   vivo e' ancora il «dopo» e marca `rolled_back_at`. A secco conta davvero.
`--raw` (estratto account -> nomi grezzi) toglie dal piano le righe svuotate il
cui raw porta un nome valido per la regola: COMPANY_SQL legge il raw in uscita
e il nome tornerebbe comunque nell'export. Gli scrittori invece non possono
piu' rimetterlo (trigger della 0138): il piano non esclude righe per loro.

`--grandi-a-lotti [--soglia-grandi N] [--lotto K]` (solo applica): sugli account
con piu' di N righe `ats_jobs` (default 5000) il nome si scrive nella
transazione dell'account con `SET LOCAL nivult.skip_content_updated='on'`
(spegne la cascata dei trigger sulle offerte), e la voce di undo porta un
segnaposto `ats_jobs_propagazione` (stato `in_corso`, cursore). Poi, FUORI da
quella transazione, la cascata si rifa' a lotti di K righe (default 500,
ordinate per `external_id` COLLATE "C" come il crawler, lock_timeout 2 s, ritenta 3 volte): stesso effetto
dell'originale (`content_updated_at=now()` su TUTTE le righe del tenant,
outbox di ricerca `upsert` sulle sole non scadute), una transazione per lotto
con il cursore aggiornato nella stessa. `--riprendi-propagazione [--conferma]`
elenca (a secco) o completa i lotti mancanti; `--annulla` su un account grande
rimette il nome con la stessa tecnica e rifa' la propagazione.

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
SCRIPT = "ripara_nomi_datori"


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


def _cd_vivo(conn, dominio: str, lock: bool):
    r = conn.execute("SELECT company_name, company_name_source FROM company_domains WHERE domain = %s"
                     + (" FOR UPDATE" if lock else ""), (dominio,)).fetchone()
    return ("<assente>", None) if r is None else tuple(r)


def _uno(cur) -> None:
    if cur.rowcount != 1:
        raise Salta("rowcount")


def _passo(conn, v: dict, da: str, a: str, stato_claim_da: str, stato_claim_a: str,
           scrivi: bool) -> list[tuple]:
    """Porta la riga da `da` ad `a` (prima->dopo o dopo->prima). Verifica tutto
    prima di scrivere; qualunque differenza alza `Salta`. Ritorna le voci di
    undo (tabella, chiave, prima, dopo) delle scritture fatte."""
    if _vivo(conn, v["company_id"], scrivi) != v[da]:
        raise Salta("ats_companies")
    stati = _claim_stati(conn, v["claim_ids"], scrivi)
    if any(stati.get(c) != stato_claim_da for c in v["claim_ids"]):
        raise Salta("company_claims")
    fonti_cd = {}
    for cd in v["company_domains"]:
        nome, fonte = _cd_vivo(conn, cd["domain"], scrivi)
        # all'andata conta il nome; al ritorno anche la marcatura della riparazione
        if nome != cd[da] or (da == "dopo" and fonte != SORGENTE):
            raise Salta("company_domains")
        fonti_cd[cd["domain"]] = fonte
    if not scrivi:
        return []
    acc = v["account"]
    voci = [("ats_companies", {"account": acc, "id": v["company_id"]}, v["prima"], v["dopo"])]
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
        voci += [("company_claims", {"account": acc, "claim_id": c},
                  {"status": "active"}, {"status": "revoked"}) for c in v["claim_ids"]]
    for cd in v["company_domains"]:
        fonte_a = SORGENTE if a == "dopo" else cd.get("prima_fonte")
        _uno(conn.execute("UPDATE company_domains SET company_name=%s, company_name_source=%s"
                          " WHERE domain=%s AND company_name IS NOT DISTINCT FROM %s",
                          (cd[a], fonte_a, cd["domain"], cd[da])))
        voci.append(("company_domains", {"account": acc, "domain": cd["domain"]},
                     {"company_name": cd["prima"],
                      "company_name_source": fonti_cd[cd["domain"]] if a == "dopo" else fonte_a},
                     {"company_name": cd["dopo"], "company_name_source": SORGENTE}))
    return voci


def migrazione_presente(conn) -> bool:
    """Tabella di undo, colonna di marcatura e i due trigger della 0138."""
    r = conn.execute("""
        SELECT to_regclass('migration_undo_log') IS NOT NULL
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'company_domains'
                          AND column_name = 'company_name_source')
           AND (SELECT count(*) FROM pg_trigger WHERE tgname IN
                ('a0_ats_companies_conserva_ripara', 'a0_company_domains_conserva_ripara')) = 2
    """).fetchone()
    return bool(r and r[0])


def righe_da_undo(conn, batch: str) -> list[dict]:
    """Ricostruisce le righe del piano di un batch dalle voci non annullate."""
    per = {}
    for vid, tab, chiave, prima, dopo in conn.execute(
            "SELECT id, tabella, chiave, prima, dopo FROM migration_undo_log"
            " WHERE batch = %s::uuid AND script = %s AND rolled_back_at IS NULL ORDER BY id",
            (batch, SCRIPT)).fetchall():
        v = per.setdefault(chiave["account"], {"account": chiave["account"], "claim_ids": [],
                                               "company_domains": [], "undo_ids": []})
        v["undo_ids"].append(vid)
        if tab == "ats_companies":
            v.update(company_id=chiave["id"], prima=prima, dopo=dopo)
        elif tab == "company_claims":
            v["claim_ids"].append(chiave["claim_id"])
        elif tab == TAB_PROPAGAZIONE:
            v["grande"] = {"platform_id": chiave["platform_id"], "slug": chiave["slug"]}
        else:
            v["company_domains"].append({"domain": chiave["domain"], "prima": prima["company_name"],
                                         "prima_fonte": prima["company_name_source"],
                                         "dopo": dopo["company_name"]})
    return list(per.values())


def batch_aperti(conn) -> list[dict]:
    return [dict(zip(("batch", "script", "piano_sha256", "voci", "applied_at"), (str(b), s, h, n, str(t))))
            for b, s, h, n, t in conn.execute(
                "SELECT batch, script, piano_sha256, count(*), min(applied_at) FROM migration_undo_log"
                " WHERE rolled_back_at IS NULL GROUP BY 1, 2, 3 ORDER BY 5").fetchall()]


def rilascia(conn, account: str, *, scrivi: bool) -> dict:
    """Toglie la marca `ripara:%` da UNA azienda (lapide compresa) e dai suoi
    `company_domains` ancora marcati: `ripara:` diventa `rilasciato:`, cosi' la
    provenienza resta leggibile e il trigger non protegge piu' la riga. Una
    riga, una transazione, con la voce in `migration_undo_log`. `account` e'
    `platform/slug` oppure l'uuid di ats_companies."""
    import uuid
    r = conn.execute("SELECT id::text, company_name, company_name_source, site_domain,"
                     " site_domain_source FROM ats_companies WHERE platform_id || '/' || slug = %s"
                     " OR id::text = %s", (account, account)).fetchall()
    if len(r) != 1:
        return {"rilasciata": False, "motivo": "azienda_non_unica", "trovate": len(r)}
    cid, _nome, fn, _dom, fd = r[0]
    cds = [tuple(x) for x in conn.execute(
        "SELECT domain, company_name, company_name_source FROM company_domains"
        " WHERE company_name_source LIKE 'ripara:%%' AND domain IN"
        " (SELECT chiave->>'domain' FROM migration_undo_log WHERE tabella = 'company_domains'"
        "   AND chiave->>'account' IN (SELECT chiave->>'account' FROM migration_undo_log"
        "                               WHERE tabella = 'ats_companies' AND chiave->>'id' = %s))",
        (cid,)).fetchall()]
    marcata = (fn or "").startswith("ripara:") or (fd or "").startswith("ripara:")
    out = {"rilasciata": False, "account": account, "company_id": cid, "marcata": marcata,
           "company_domains_marcati": len(cds), "a_secco": not scrivi}
    if not marcata and not cds:
        out["motivo"] = "nessuna_marca"
        return out
    if not scrivi:
        return out
    with conn.transaction():
        conn.execute("SET LOCAL nivult.ripara_nomi = 'on'")
        batch = str(uuid.uuid4())
        cur = conn.execute(
            "UPDATE ats_companies SET"
            " company_name_source = regexp_replace(company_name_source, '^ripara:', 'rilasciato:'),"
            " site_domain_source = regexp_replace(site_domain_source, '^ripara:', 'rilasciato:')"
            " WHERE id = %s::uuid AND company_name_source IS NOT DISTINCT FROM %s"
            " AND site_domain_source IS NOT DISTINCT FROM %s", (cid, fn, fd))
        if cur.rowcount != 1:
            raise Salta("ats_companies")
        voci = [("ats_companies", {"account": account, "id": cid},
                 {"company_name_source": fn, "site_domain_source": fd},
                 {"company_name_source": (fn or "").replace("ripara:", "rilasciato:", 1) if fn else fn,
                  "site_domain_source": (fd or "").replace("ripara:", "rilasciato:", 1) if fd else fd})]
        for d, _n, f in cds:
            conn.execute("UPDATE company_domains SET company_name_source ="
                         " regexp_replace(company_name_source, '^ripara:', 'rilasciato:')"
                         " WHERE domain = %s AND company_name_source = %s", (d, f))
            voci.append(("company_domains", {"account": account, "domain": d},
                         {"company_name_source": f},
                         {"company_name_source": f.replace("ripara:", "rilasciato:", 1)}))
        with conn.cursor() as c2:
            c2.executemany(
                "INSERT INTO migration_undo_log (batch, script, piano_sha256, tabella, chiave,"
                " prima, dopo) VALUES (%s::uuid, %s, %s, %s, %s, %s, %s)",
                [(batch, SCRIPT + ":rilascia", "", t, Jsonb(k), Jsonb(p_), Jsonb(d_))
                 for t, k, p_, d_ in voci])
    out.update(rilasciata=True, batch=batch)
    return out


TAB_PROPAGAZIONE = "ats_jobs_propagazione"
_ERRORI_LOTTO = ("LockNotAvailable", "DeadlockDetected", "QueryCanceled", "SerializationFailure")
_LOTTO_SQL = """
    WITH l AS (SELECT id FROM ats_jobs WHERE platform_id = %s AND slug = %s
                  AND (%s::text IS NULL OR external_id COLLATE "C" > %s::text COLLATE "C")
                ORDER BY external_id COLLATE "C" LIMIT %s FOR NO KEY UPDATE),
         u AS (UPDATE ats_jobs j SET content_updated_at = now() FROM l WHERE j.id = l.id
               RETURNING j.id, j.expired_at)
    SELECT id, expired_at IS NULL FROM u"""


def _cambia_cascata(prima: dict, dopo: dict) -> bool:
    """La clausola WHEN dei trigger (0117:2522): solo nome o dominio scatenano la cascata."""
    return (prima["company_name"], prima["site_domain"]) != (dopo["company_name"], dopo["site_domain"])


def _tenant_di(conn, company_id: str):
    r = conn.execute("SELECT platform_id, slug FROM ats_companies WHERE id = %s::uuid",
                     (company_id,)).fetchone()
    return tuple(r) if r else None


def conta_offerte(conn, pid: str, slug: str) -> int:
    return conn.execute("SELECT count(*) FROM ats_jobs WHERE platform_id = %s AND slug = %s",
                        (pid, slug)).fetchone()[0]


def propagazioni_pendenti(conn) -> list[dict]:
    return [{"id": i, "account": k.get("account"), **d} for i, k, d in conn.execute(
        "SELECT id, chiave, dopo FROM migration_undo_log WHERE tabella = %s"
        " AND dopo->>'stato' = 'in_corso' ORDER BY id", (TAB_PROPAGAZIONE,)).fetchall()]


def propaga(conn, marker_id: int, *, lotto: int = 500, tentativi: int = 3,
            pausa: float = 0.2, max_lotti: int | None = None) -> dict:
    """Cascata dei trigger sulle offerte del tenant, a lotti, riprendibile dal
    cursore del segnaposto. Ogni lotto: una transazione con GUC di spegnimento
    (la cascata la facciamo noi: stesso effetto di `ats_tocca_azienda_collegata`
    + `ats_jobs_search_azienda`), lock_timeout 2 s, cursore nella stessa."""
    import time

    import psycopg
    out = {"lotti": 0, "righe": 0, "completa": False}
    while max_lotti is None or out["lotti"] < max_lotti:
        for tentativo in range(tentativi):
            try:
                with conn.transaction():
                    conn.execute("SET LOCAL nivult.skip_content_updated = 'on'")
                    conn.execute("SET LOCAL lock_timeout = '2s'")
                    m = conn.execute("SELECT chiave, dopo FROM migration_undo_log WHERE id = %s"
                                     " FOR NO KEY UPDATE", (marker_id,)).fetchone()
                    if m is None or m[1].get("stato") != "in_corso":
                        out["completa"] = True
                        return out
                    k, d = m
                    ids = conn.execute(_LOTTO_SQL, (k["platform_id"], k["slug"], d.get("cursore"),
                                                    d.get("cursore"), lotto)).fetchall()
                    attivi = [i for i, a in ids if a]
                    if attivi:
                        conn.execute(
                            "INSERT INTO ats_jobs_search_outbox (job_id, op)"
                            " SELECT unnest(%s::uuid[]), 'upsert'"
                            " ON CONFLICT (job_id) DO UPDATE SET op='upsert', queued_at=now()",
                            (attivi,))
                    fine = len(ids) < lotto
                    nuovo = dict(d, fatti=d.get("fatti", 0) + len(ids),
                                 stato="completa" if fine else "in_corso")
                    if ids:
                        nuovo["cursore"] = conn.execute(
                            'SELECT max(external_id COLLATE "C") FROM ats_jobs WHERE id = ANY(%s::uuid[])',
                            ([i for i, _ in ids],)).fetchone()[0]
                    conn.execute("UPDATE migration_undo_log SET dopo = %s WHERE id = %s",
                                 (Jsonb(nuovo), marker_id))
            except psycopg.Error as e:
                if type(e).__name__ not in _ERRORI_LOTTO or conn.closed:
                    raise
                time.sleep(pausa * (tentativo + 1))
                continue
            break
        else:
            out["errore"] = "lotto_non_riuscito"
            return out
        out["lotti"] += 1
        out["righe"] += len(ids)
        if fine:
            out["completa"] = True
            return out
        time.sleep(pausa)
    return out


def _marker_id(conn, batch: str, account: str) -> int | None:
    r = conn.execute("SELECT id FROM migration_undo_log WHERE batch = %s::uuid AND tabella = %s"
                     " AND chiave->>'account' = %s AND dopo->>'stato' = 'in_corso'",
                     (batch, TAB_PROPAGAZIONE, account)).fetchone()
    return r[0] if r else None


def riprendi(conn, *, scrivi: bool, lotto: int = 500) -> dict:
    """Completa (o, a secco, elenca) le propagazioni rimaste `in_corso`."""
    import psycopg
    pend = propagazioni_pendenti(conn)
    out = {"pendenti": [{k: p.get(k) for k in ("id", "account", "fatti", "totale", "direzione")}
                        for p in pend], "a_secco": not scrivi, "incomplete": 0, "righe": 0}
    if scrivi:
        for p in pend:
            try:
                r = propaga(conn, p["id"], lotto=lotto)
            except psycopg.Error:
                if conn.closed:
                    out["incomplete"] += 1
                    continue
                r = {"righe": 0, "completa": False}
            out["righe"] += r["righe"]
            out["incomplete"] += 0 if r["completa"] else 1
    return out


def esegui(conn, righe: list[dict], *, verso: str, scrivi: bool,
           batch: str | None = None, piano_sha: str = "",
           grandi_soglia: int | None = None, lotto: int = 500) -> tuple[list[dict], dict]:
    """verso 'applica' (prima->dopo) o 'annulla' (dopo->prima). Una riga = una
    transazione con `SET LOCAL nivult.ripara_nomi = 'on'` e la sua voce di undo
    nella stessa transazione. Un errore del DB su una riga la salta e la conta
    in `errori_db`; un valore vivo diverso la salta e la conta in `saltate`."""
    import psycopg
    if conn.info.transaction_status != 0:
        raise SystemExit("STOP: connessione con transazione aperta")
    if scrivi and not batch:
        raise SystemExit("STOP: scrittura senza batch")
    da, a = ("prima", "dopo") if verso == "applica" else ("dopo", "prima")
    sc_da, sc_a = ("active", "revoked") if verso == "applica" else ("revoked", "active")
    fatte = []
    stats = {"fatte": 0, "saltate": {}, "errori_db": {}, "a_secco": not scrivi, "batch": batch,
             "grandi": 0, "propagazioni_incomplete": 0, "righe_propagate": 0}
    sequenza = righe if verso == "applica" else list(reversed(righe))
    for v in sequenza:
        if conn.closed:
            stats["connessione_persa"] = stats.get("connessione_persa", 0) + 1
            continue
        grande = v.get("grande") if verso == "annulla" else None
        try:
            if (verso == "applica" and grandi_soglia is not None
                    and _cambia_cascata(v["prima"], v["dopo"])):
                ps = _tenant_di(conn, v["company_id"])
                n_off = conta_offerte(conn, *ps) if ps else 0
                if n_off > grandi_soglia:
                    grande = {"platform_id": ps[0], "slug": ps[1], "totale": n_off}
            with conn.transaction():
                if scrivi:
                    conn.execute("SET LOCAL nivult.ripara_nomi = 'on'")
                    if grande:
                        conn.execute("SET LOCAL nivult.skip_content_updated = 'on'")
                voci = _passo(conn, v, da, a, sc_da, sc_a, scrivi)
                if grande and scrivi:   # riga ats_companies ormai bloccata: vale lei, non l'account
                    ps = _tenant_di(conn, v["company_id"])
                    if ps is None or (grande["platform_id"], grande["slug"]) != ps:
                        raise Salta("ats_companies")
                if scrivi and verso == "applica":
                    if grande:
                        voci.append((TAB_PROPAGAZIONE, {"account": v["account"],
                                                        "platform_id": grande["platform_id"],
                                                        "slug": grande["slug"]}, {},
                                     {"stato": "in_corso", "cursore": None, "fatti": 0,
                                      "totale": grande["totale"], "direzione": "applica"}))
                    with conn.cursor() as cur:
                        cur.executemany(
                            "INSERT INTO migration_undo_log (batch, script, piano_sha256, tabella,"
                            " chiave, prima, dopo) VALUES (%s::uuid, %s, %s, %s, %s, %s, %s)",
                            [(batch, SCRIPT, piano_sha, t, Jsonb(k), Jsonb(p), Jsonb(d))
                             for t, k, p, d in voci])
                elif scrivi:
                    cur = conn.execute("UPDATE migration_undo_log SET rolled_back_at = now()"
                                       " WHERE id = ANY(%s) AND rolled_back_at IS NULL",
                                       (v["undo_ids"],))
                    if cur.rowcount != len(v["undo_ids"]):
                        raise Salta("migration_undo_log")
                    if grande:
                        conn.execute(
                            "UPDATE migration_undo_log SET dopo = jsonb_set(dopo, '{stato}',"
                            " '\"sostituita\"') WHERE id = ANY(%s) AND tabella = %s"
                            " AND dopo->>'stato' = 'in_corso'", (v["undo_ids"], TAB_PROPAGAZIONE))
                        conn.execute(
                            "INSERT INTO migration_undo_log (batch, script, piano_sha256, tabella,"
                            " chiave, prima, dopo, rolled_back_at)"
                            " VALUES (%s::uuid, %s, '', %s, %s, '{}', %s, now())",
                            (batch, SCRIPT + ":annulla-propagazione", TAB_PROPAGAZIONE,
                             Jsonb({"account": v["account"], "platform_id": grande["platform_id"],
                                    "slug": grande["slug"]}),
                             Jsonb({"stato": "in_corso", "cursore": None, "fatti": 0,
                                    "direzione": "annulla"})))
        except Salta as e:
            stats["saltate"][str(e)] = stats["saltate"].get(str(e), 0) + 1
            continue
        except psycopg.Error as e:
            nome = type(e).__name__
            stats["errori_db"][nome] = stats["errori_db"].get(nome, 0) + 1
            continue
        fatte.append(v)
        stats["fatte"] += 1
        if grande:
            stats["grandi"] += 1
            if scrivi:
                mid = _marker_id(conn, batch, v["account"])
                try:
                    r = propaga(conn, mid, lotto=lotto) if mid else {"completa": True, "righe": 0}
                except psycopg.Error as e:
                    stats["errori_db"][type(e).__name__] = stats["errori_db"].get(type(e).__name__, 0) + 1
                    r = {"completa": False, "righe": 0}
                stats["righe_propagate"] += r["righe"]
                if not r["completa"]:
                    stats["propagazioni_incomplete"] += 1
    return fatte, stats


def Jsonb(x):
    from psycopg.types.json import Jsonb as _J
    return _J(x)


def _connetti(dsn: str, scrittura: bool):
    import psycopg
    opz = "-c statement_timeout=60000 -c lock_timeout=5000"
    if not scrittura:
        opz += " -c default_transaction_read_only=on"
    return psycopg.connect(dsn, autocommit=True, options=opz)


def codice_uscita(stats: dict) -> int:
    """0 solo se ogni riga e' fatta o saltata per valore vivo diverso."""
    return 1 if (stats["errori_db"] or stats.get("connessione_persa")
                 or stats.get("propagazioni_incomplete")) else 0


def main(argv=None) -> int:
    import uuid
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--genera-piano", action="store_true")
    ap.add_argument("--azioni")
    ap.add_argument("--stato")
    ap.add_argument("--raw")
    ap.add_argument("--piano")
    ap.add_argument("--sha256")
    ap.add_argument("--attese", type=int)
    ap.add_argument("--annulla", action="store_true")
    ap.add_argument("--batch")
    ap.add_argument("--rilascia", action="store_true")
    ap.add_argument("--id")
    ap.add_argument("--conferma", action="store_true")
    ap.add_argument("--grandi-a-lotti", action="store_true")
    ap.add_argument("--soglia-grandi", type=int, default=5000)
    ap.add_argument("--lotto", type=int, default=500)
    ap.add_argument("--riprendi-propagazione", action="store_true")
    a = ap.parse_args(argv)
    if a.genera_piano:
        piano, scarti = genera_piano(a.azioni, a.stato, a.raw)
        meta = _scrivi_con_meta(a.piano, piano, {"azioni": a.azioni, "stato": a.stato,
                                                 "raw": a.raw, "fuori_piano": scarti})
        print(json.dumps({k: meta[k] for k in ("righe", "sha256")} | {"fuori_piano": len(scarti)}))
        return 0
    if a.rilascia and (not a.id or a.annulla):
        print("STOP: --rilascia richiede --id <account> e non si combina con --annulla", file=sys.stderr)
        return 2
    if a.annulla and a.conferma and not a.batch:
        print("STOP: --annulla --conferma richiede --batch", file=sys.stderr)
        return 2
    righe = []
    if not a.annulla and not a.rilascia and not a.riprendi_propagazione:
        if a.sha256 is None or a.attese is None:
            print("STOP: servono --sha256 e --attese", file=sys.stderr)
            return 2
        righe = carica_verificato(a.piano, a.sha256, a.attese)   # prima del DB
    dsn = os.environ.get("ATS_DATABASE_URL")
    if not dsn:
        print("STOP: ATS_DATABASE_URL non impostata", file=sys.stderr)
        return 2
    with _connetti(dsn, a.conferma) as conn:
        if not migrazione_presente(conn):
            print("STOP: migrazione 0138 assente (undo/trigger)", file=sys.stderr)
            return 2
        if a.riprendi_propagazione:
            out = riprendi(conn, scrivi=a.conferma, lotto=a.lotto)
            print(json.dumps(out, ensure_ascii=False))
            return 1 if out["incomplete"] else 0
        if a.rilascia:
            import psycopg
            try:
                out = rilascia(conn, a.id, scrivi=a.conferma)
            except (Salta, psycopg.Error) as e:
                print(json.dumps({"rilasciata": False, "errore": type(e).__name__ + ":" + str(e)[:80]}))
                return 1
            print(json.dumps(out, ensure_ascii=False))
            return 0 if out.get("rilasciata") or not a.conferma else 1
        if a.annulla:
            if not a.batch:
                print(json.dumps({"batch_aperti": batch_aperti(conn)}, ensure_ascii=False))
                return 0
            righe = righe_da_undo(conn, a.batch)
            _f, stats = esegui(conn, righe, verso="annulla", scrivi=a.conferma, batch=a.batch,
                               lotto=a.lotto)
        else:
            pend = propagazioni_pendenti(conn) if a.conferma else []
            if pend:   # un nuovo giro sopra una cascata a meta' lascerebbe due code: prima si riprende
                print(json.dumps({"STOP": "propagazioni_in_corso", "pendenti": [
                    {k: p.get(k) for k in ("id", "account", "fatti", "totale")} for p in pend]}))
                print("STOP: completare con --riprendi-propagazione --conferma", file=sys.stderr)
                return 1
            batch = str(uuid.uuid4()) if a.conferma else None
            _f, stats = esegui(conn, righe, verso="applica", scrivi=a.conferma,
                               batch=batch, piano_sha=a.sha256, lotto=a.lotto,
                               grandi_soglia=a.soglia_grandi if a.grandi_a_lotti else None)
    print(json.dumps(stats, ensure_ascii=False))
    return codice_uscita(stats)


if __name__ == "__main__":
    raise SystemExit(main())
