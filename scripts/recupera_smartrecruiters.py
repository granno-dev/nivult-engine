"""Recupera il TESTO delle offerte SmartRecruiters dall'interfaccia ufficiale.

Perche': 327.707 offerte attive SmartRecruiters non hanno descrizione e non sono mai
state nemmeno tentate (16/09/2026). L'elenco da cui entrano non porta il testo; la
chiamata `companies/{azienda}/postings/{id}` lo restituisce intero, insieme a tipo di
contratto, livello e indicatore di remoto.

FRENO SULLO SPAZIO: su Hetzner restano pochi GB liberi. Prima di ogni lotto si controlla
lo spazio e sotto MIN_GB_LIBERI ci si ferma. Gira su Hetzner (mai dall'IP di casa).

deploy/recupera-testi.sh punta a questo script. La lettura e' a keyset su
(created_at, id) — ogni lotto riparte da dove e' arrivato il precedente,
niente riscansioni dall'inizio — con statement_timeout e lock_timeout sulla
connessione e autocommit: nessuna transazione aperta, nessun AccessShareLock
tenuto durante il lavoro (10/12/2026: la vecchia SELECT col LIMIT +
riscansione duro' 20+ minuti e blocco' una migrazione). Se la SELECT va in
QueryCanceled (statement_timeout) il demone aspetta 300 s e riprova:
non muore, non gira a vuoto in crash-loop.

Le righe lette (con esito o con errore/assente) vengono marcate
`raw.dettaglio_letto`: non si rileggono, non si riallacciano all'infinito.

  ATS_DATABASE_URL=... python recupera_smartrecruiters.py [--limite N] [--par 12] [--prova]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import os
import re
import shutil
import sys
import time

import httpx
import psycopg
from psycopg.types.json import Jsonb

API = "https://api.smartrecruiters.com/v1/companies/{azienda}/postings/{pid}"
MIN_GB_LIBERI = float(os.environ.get("MIN_GB_LIBERI", "2.5"))
SEZIONI = ("companyDescription", "jobDescription", "qualifications", "additionalInformation")

# Keyset su (created_at, id): il lotto successivo riparte dall'ultima riga
# vista, senza riscansionare l'arretrato gia' marcato. La prima passata ha
# cursore NULL (si parte dalla piu' recente). ORDER BY ... DESC, id DESC e
# (created_at, id) < (cursore) sono la coppia keyset standard per l'ordine
# discendente: nessun OFFSET, nessun sort dell'arretrato intero.
# Il predicato deve combaciare ALLA LETTERA (testualmente, a parita' di
# normalizzazione) col WHERE dell'indice parziale
# migrations/0132_ats_sr_corte_idx.sql: se anche solo l'ordine dei
# termini divergesse la query implicherebbe comunque l'indice, ma il banco
# tiene i due testi agganciati cosi' una riscrittura della SELECT che
# allontani il planner dal nuovo indice si vede subito.
# Semantica del predicato completo, cosi' nessuna riga resta intrappolata
# nell'indice:
# - offerta letta il cui testo resta < SOGLIA_TESTO_CORTO: esce dal set
#   perche' il demone le imposta raw.dettaglio_letto (niente rilettura
#   infinita delle offerte vuote);
# - offerta il cui testo viene riempito da altri (arricchisci, N5): esce da
#   sola appena length(raw->>'description') supera la soglia.
SOGLIA_TESTO_CORTO = 300

PREDICATO_INDICE = ("expired_at IS NULL AND platform_id = 'smartrecruiters' "
                    "AND NOT (raw ? 'dettaglio_letto') "
                    f"AND length(coalesce(raw->>'description','')) < {SOGLIA_TESTO_CORTO}")

SQL = f"""
SELECT id, url, slug, created_at FROM ats_jobs
 WHERE {PREDICATO_INDICE}
   AND (%s::timestamptz IS NULL OR (created_at, id) < (%s::timestamptz, %s::uuid))
 ORDER BY created_at DESC, id DESC
 LIMIT %s
"""

ATTESA_QUERY_CANCELED = 300

STATEMENT_TIMEOUT = "60s"
LOCK_TIMEOUT = "5s"


def params_keyset(ultima, limite: int):
    """I parametri della SELECT: prima passata (cursore None) o dopo l'ultima
    riga del lotto precedente (created_at, id)."""
    if ultima is None:
        return (None, None, None, limite)
    creata, jid = ultima
    return (creata, creata, jid, limite)

def liberi_gb(percorso="/") -> float:
    return shutil.disk_usage(percorso).free / 2**30

def pezzi(url: str, slug: str):
    """azienda e id dell'annuncio: dall'URL jobs.smartrecruiters.com/{Azienda}/{id}."""
    m = re.search(r"smartrecruiters\.com/([^/]+)/(\d+)", url or "")
    if m: return m.group(1), m.group(2)
    m = re.search(r"/(\d{6,})(?:[?#]|$)", url or "")
    return (slug, m.group(1)) if (m and slug) else (None, None)

def testo_da(d: dict) -> str:
    sez = ((d.get("jobAd") or {}).get("sections") or {})
    parti = []
    for k in SEZIONI:
        t = (sez.get(k) or {}).get("text")
        if isinstance(t, str) and t.strip(): parti.append(t.strip())
    return "\n\n".join(parti)

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limite", type=int, default=2000)
    ap.add_argument("--par", type=int, default=12)
    ap.add_argument("--prova", action="store_true", help="non scrive nulla")
    ap.add_argument("--continuo", action="store_true",
                    help="demone: finito l'arretrato resta di guardia sulle nuove offerte")
    a = ap.parse_args()
    if a.continuo: a.limite = 10**12
    st = {"viste": 0, "con_testo": 0, "vuote": 0, "errori": 0, "saltate": 0}
    gb0 = liberi_gb(); t0 = time.time()
    print(f"spazio libero all'avvio: {gb0:.2f} GB (freno a {MIN_GB_LIBERI})", flush=True)
    cl = httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": "nivult-ats/0.1"})
    with psycopg.connect(os.environ["ATS_DATABASE_URL"], autocommit=True) as c:
        c.execute(f"SET statement_timeout = '{STATEMENT_TIMEOUT}'")
        c.execute(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        ultima = None
        while st["viste"] < a.limite:
            if liberi_gb() < MIN_GB_LIBERI:
                print(f"FRENO: spazio libero {liberi_gb():.2f} GB sotto la soglia, mi fermo", flush=True); break
            try:
                righe = c.execute(SQL, params_keyset(
                    ultima, min(500, a.limite - st["viste"]))).fetchall()
            except psycopg.errors.QueryCanceled:
                # statement_timeout della SELECT keyset (carico sul DB o
                # transazione vecchia): autocommit, la connessione sopravvive.
                # Il demone aspetta e riprova dallo stesso cursore: niente
                # morte, niente crash-loop.
                print(f"SELECT keyset in timeout (QueryCanceled): attesa "
                      f"{ATTESA_QUERY_CANCELED}s e riprovo", flush=True)
                time.sleep(ATTESA_QUERY_CANCELED)
                continue
            if not righe:
                ultima = None
                if not a.continuo: print("niente altro da recuperare", flush=True); break
                # arretrato finito: si resta di guardia sulle nuove offerte,
                # il keyset riparte dalla piu' recente
                time.sleep(300); continue
            ultima = (righe[-1][3], righe[-1][0])
            def una(r):
                # la SELECT keyset restituisce 4 colonne (id, url, slug,
                # created_at): created_at serve al cursore del lotto successivo
                jid, url, slug, _creata = r
                azienda, pid = pezzi(url, slug)
                if not azienda or not pid: return jid, None, "url"
                try:
                    rr = cl.get(API.format(azienda=azienda, pid=pid))
                    if rr.status_code == 200: return jid, rr.json(), None
                    if rr.status_code in (404, 400): return jid, None, "assente"
                    return jid, None, f"http{rr.status_code}"
                except Exception as e:  # noqa: BLE001 — qualunque guasto di
                    return jid, None, type(e).__name__  # trasporto: si marca e si va avanti
            with cf.ThreadPoolExecutor(a.par) as ex: risposte = list(ex.map(una, righe))
            scritture = []
            for jid, d, err in risposte:
                st["viste"] += 1
                if err: st["errori" if err not in ("assente", "url") else "saltate"] += 1
                testo = testo_da(d) if d else ""
                if testo and len(testo) >= 300: st["con_testo"] += 1
                else: st["vuote"] += 1
                scritture.append((testo, testo, Jsonb(d or {}), jid))
            if scritture and not a.prova:
                with c.cursor() as cur:
                    cur.executemany("""
                        UPDATE ats_jobs
                           SET raw = (CASE WHEN %s = '' THEN raw
                                      ELSE jsonb_set(raw, '{description}', to_jsonb(%s::text), true) END)
                                     || coalesce(%s, '{}'::jsonb) || '{"dettaglio_letto": true}'::jsonb
                         WHERE id = %s""", scritture)
            dt = max(time.time() - t0, 1e-6)
            print(f"sr: viste {st['viste']} | con testo {st['con_testo']} | vuote {st['vuote']} | "
                  f"errori {st['errori']} | saltate {st['saltate']} | {st['viste']/dt:.1f}/s | "
                  f"liberi {liberi_gb():.2f} GB (-{gb0-liberi_gb():.2f})", flush=True)
    dt = max(time.time() - t0, 1e-6)
    consumo = (gb0 - liberi_gb()) * 1024 / max(st["con_testo"], 1)
    print(f"\nFINE: {st} in {dt:.0f}s | {st['viste']/dt:.1f} offerte/s = {int(86400*st['viste']/dt):,}/giorno")
    print(f"spazio: {gb0:.2f} -> {liberi_gb():.2f} GB = {consumo:.2f} MB per offerta con testo")
    if st["con_testo"]:
        print(f"proiezione per 327.707 offerte: {consumo*327707/1024:.1f} GB")
    return 0

if __name__ == "__main__":
    sys.exit(main())
