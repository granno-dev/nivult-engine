#!/usr/bin/env python3
"""Parita' 1 vs 4 worker su 200.000 offerte reali nella STESSA fotografia.

DA LANCIARE SOLO DOPO che l'export di produzione (e `aggiorna`) sono finiti.
Lo script si rifiuta di partire se il lock `/var/lock/nivult-export.lock` e'
occupato e non scrive mai in `/opt/nivult/exports`.

Comando (sotto cgroup da 8 GB come la catena):
  PYTHONPATH=/root/nivult-wt/export-parallelo/src \
  /opt/nivult/engine/.venv/bin/python /root/nivult-wt/export-parallelo/scripts/verifica_parita_parallelo.py \
    --dir /mnt/HC_Volume_106941692/parita-parallelo-1217 --righe 200000 --workers 4

Come funziona:
  1. Apre UNA transazione `REPEATABLE READ READ ONLY` sul coordinatore e ne
     esporta `pg_export_snapshot()`; la tiene aperta per entrambe le corse
     (~15-20 min totali: atteso, e' l'unico modo di avere 0 drift fra 1 e 4).
  2. Legge i confini UUID di un intervallo reale di `--righe` offerte attive
     (default: OFFSET 1.000.000, LIMIT 200.001 → 200.000 righe + estremo).
  3. Esegue `attive()` completo (stessa SELECT, stesso `_riga`, stesso gzip
     -1, stesso `job_index`) con 1 worker e poi con 4 worker (`spawn` reale),
     fissando `RUN_ID` e `now_ref` identici.
  4. Confronta sha256 del decompresso, righe, `job_index` e manifest intero;
     verifica con DuckDB `read_json` che il gzip a 4 membri sia letto uguale.
  5. Stampa tempi, speedup e picco RSS (padre + figli). Esce 0 solo se 0
     differenze; 1 se diverso; 2 se la guardia iniziale blocca il lancio.
"""
from __future__ import annotations

import argparse
import fcntl
import gzip
import hashlib
import json
import os
import resource
import sys
import time
from pathlib import Path

import psycopg

from nivult.ats import esporta
from nivult.ats.export_quality import carica_indice
from nivult.ats.fonti_escluse import escludi_sql

_BLOCCO = 8 * 1024 * 1024


def _sha256_decompresso(percorso: Path) -> tuple[str, int, int]:
    h = hashlib.sha256()
    righe = 0
    byte = 0
    with gzip.open(percorso, "rb") as f:
        while blocco := f.read(_BLOCCO):
            h.update(blocco)
            byte += len(blocco)
            righe += blocco.count(b"\n")
    return h.hexdigest(), righe, byte


def _picco_figli_kb() -> int:
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss


def _hwm_kb() -> int:
    for linea in Path("/proc/self/status").read_text().splitlines():
        if linea.startswith("VmHWM:"):
            return int(linea.split()[1])
    return 0


def _corri(dsn: str, cartella: Path, workers: int, snapshot: str,
           intervallo: tuple, now_ref, run_date: str, run_id: str) -> dict:
    cartella.mkdir(parents=True, exist_ok=True)
    esporta.CARTELLA = str(cartella)
    esporta.RUN_DATE = run_date
    esporta.RUN_ID = run_id
    prima_figli = _picco_figli_kb()
    t0 = time.monotonic()
    n, indice_path = esporta.attive(
        dsn, workers=workers, snapshot=snapshot, intervallo=intervallo,
        now_ref=now_ref, return_index=True)
    secondi = time.monotonic() - t0
    jobs = next(p for p in cartella.glob("offerte-attive-*.jsonl.gz") if "-ultimo" not in p.name)
    sha, righe, byte = _sha256_decompresso(jobs)
    return {
        "workers": workers, "n": n, "righe": righe, "byte": byte, "sha256": sha,
        "secondi": round(secondi, 2), "righe_s": round(righe / max(secondi, 0.01), 1),
        "jobs": jobs, "indice": carica_indice(indice_path),
        "manifest": json.loads((cartella / "manifest-ultimo.json").read_text()),
        "parti_residue": len(list(cartella.glob("*.part-*"))),
        "picco_figli_mb": round(max(0, _picco_figli_kb() - prima_figli) / 1024, 1),
    }


def _conteggio_duckdb(percorso: Path) -> tuple[int, int]:
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET threads=1")
        con.execute("SET memory_limit='1GB'")
        riga = con.execute(
            "SELECT count(*), count(DISTINCT id) FROM read_json(?, "
            "format='newline_delimited', compression='gzip', "
            "columns={'id':'VARCHAR'})", [str(percorso)]).fetchone()
        return int(riga[0]), int(riga[1])
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", required=True, help="cartella di lavoro fuori da /opt/nivult/exports")
    ap.add_argument("--righe", type=int, default=200_000)
    ap.add_argument("--offset", type=int, default=1_000_000)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--lock", default=os.environ.get("NIVULT_EXPORT_LOCK", "/var/lock/nivult-export.lock"))
    args = ap.parse_args(argv)

    destinazione = Path(args.dir).resolve()
    live = Path("/opt/nivult/exports").resolve()
    if os.path.abspath(args.dir).startswith("/opt/nivult/exports") or \
            destinazione.is_relative_to(live):
        print("STOP: --dir non puo' stare dentro /opt/nivult/exports", file=sys.stderr)
        return 2
    fd = os.open(args.lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"STOP: export di produzione in corso ({args.lock} occupato).", file=sys.stderr)
            return 2
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)

    dsn = os.environ["ATS_DATABASE_URL"]
    run_date = esporta.dt.date.today().isoformat()
    run_id = "parita1217a"
    now_ref = esporta.dt.datetime.now(esporta.dt.UTC)

    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
        print(f"snapshot esportato: {snapshot}", flush=True)
        righe_id = conn.execute(
            f"SELECT id FROM ats_jobs WHERE expired_at IS NULL AND {escludi_sql('platform_id')} "
            "ORDER BY id LIMIT %s OFFSET %s",
            (args.righe + 1, args.offset)).fetchall()
        if len(righe_id) < 2:
            print("STOP: intervallo vuoto sul DB", file=sys.stderr)
            conn.execute("ROLLBACK")
            return 2
        intervallo = (righe_id[0][0], righe_id[-1][0])
        print(f"intervallo reale: {intervallo[0]} .. {intervallo[1]} "
              f"({len(righe_id) - 1} offerte attive campionate)", flush=True)
        try:
            a = _corri(dsn, destinazione / "w1", 1, snapshot, intervallo,
                       now_ref, run_date, run_id)
            print(f"1 worker: {a['righe']} righe in {a['secondi']}s ({a['righe_s']} r/s), "
                  f"sha256={a['sha256']}", flush=True)
            b = _corri(dsn, destinazione / f"w{args.workers}", args.workers, snapshot,
                       intervallo, now_ref, run_date, run_id)
            print(f"{args.workers} worker: {b['righe']} righe in {b['secondi']}s "
                  f"({b['righe_s']} r/s), sha256={b['sha256']}", flush=True)
        finally:
            conn.execute("ROLLBACK")

    duck_a = _conteggio_duckdb(a["jobs"])
    duck_b = _conteggio_duckdb(b["jobs"])
    diff = []
    if a["sha256"] != b["sha256"] or a["righe"] != b["righe"]:
        diff.append("sha256/righe decompresso diversi")
    if a["indice"] != b["indice"]:
        diff.append("job_index diverso")
    if a["manifest"] != b["manifest"]:
        diff.append("manifest-ultimo.json diverso")
    if duck_a != duck_b or duck_a != (a["righe"], a["righe"]):
        diff.append(f"DuckDB read_json diverso: {duck_a} vs {duck_b}")
    if a["parti_residue"] or b["parti_residue"]:
        diff.append("file .part-* residui")

    speedup = a["secondi"] / max(b["secondi"], 0.01)
    print(f"DuckDB read_json: 1w={duck_a} {args.workers}w={duck_b}")
    print(f"tempi: 1w={a['secondi']}s ({a['righe_s']} r/s) -> "
          f"{args.workers}w={b['secondi']}s ({b['righe_s']} r/s), speedup={speedup:.2f}x")
    print(f"memoria: picco figli 1w<={a['picco_figli_mb']} MB, {args.workers}w<={b['picco_figli_mb']} MB, "
          f"VmHWM padre={_hwm_kb() / 1024:.1f} MB")
    if diff:
        print("PARITA' FALLITA: " + "; ".join(diff))
        return 1
    print(f"PARITA' OK: 0 differenze su {a['righe']} righe (sha256, job_index, manifest, DuckDB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
