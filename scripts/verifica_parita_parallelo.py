#!/usr/bin/env python3
"""Parita' 1 vs N worker su dati reali nella STESSA fotografia (snapshot).

DA LANCIARE SOLO DOPO che l'export di produzione (e `aggiorna`) sono finiti,
e mai nella fascia del cron delle 05:45. Lo script prende il lock
`/var/lock/nivult-export.lock` e lo TIENE per tutta la durata della prova:
se un export reale (`python -m nivult.ats.esporta`) parte nel frattempo,
trova il lock occupato, scrive «export già in corso: questo lancio si ferma»
ed esce con codice 0 senza toccare nulla (per questo `aggiorna` non va
lanciato a catena mentre la prova gira). Non scrive mai in `/opt/nivult/exports`.

Comando (sotto cgroup da 8 GB come la catena):
  PYTHONPATH=/root/nivult-wt/export-parallelo/src \
  /opt/nivult/engine/.venv/bin/python /root/nivult-wt/export-parallelo/scripts/verifica_parita_parallelo.py \
    --dir /mnt/HC_Volume_106941692/parita-parallelo-1217 --righe 200000 --workers 4

Come funziona:
  1. Apre UNA transazione `REPEATABLE READ READ ONLY` sul coordinatore e ne
     esporta `pg_export_snapshot()`; la transazione RESTA APERTA per tutte le
     corse (attive A/B/C, aziende, scadute): gli worker la riusano con
     `SET TRANSACTION SNAPSHOT`. `SET LOCAL idle_in_transaction_session_timeout = 0`
     (vale solo per quella transazione) impedisce che il timeout di ruolo/DB
     la chiuda a meta' prova. ROLLBACK nel `finally` su OGNI uscita (ok,
     differenze, errore, timeout, SIGINT/SIGTERM/SIGHUP).
  2. `attive()` — tre corse con stesso `RUN_ID` e `now_ref`:
       A. N worker sull'intervallo 1 (cache fredda);
       B. 1 worker sullo STESSO intervallo 1 (cache calda dalla corsa A):
          la parita' byte-per-byte e' fra A e B, e lo speedup B/A e'
          prudente (il seriale parte avvantaggiato dalla cache);
       C. N worker su un SECONDO intervallo disgiunto di pari dimensione
          (cache fredda): velocita' realistica a freddo, con conteggio
          DuckDB e assenza di `.part-*` residui.
  3. Salvo `--salta-extra`, anche `aziende()` (sul `job_index` della corsa B,
     su un intervallo reale di `ats_companies`) e `scadute(--giorni 7)` su
     un intervallo reale di chiuse degli ultimi 7 giorni: prima N worker,
     poi 1 worker, stesso snapshot, parita' sha256/righe/manifest/DuckDB.
  4. Tetto di durata `--timeout-minuti` (default 60): allo scadere interrompe
     i worker, rilascia snapshot e lock ed esce con codice 2.
  5. La cartella `--dir` (inesistente o vuota) viene rimossa a fine corsa,
     anche in caso di errore, salvo `--conserva`.

Uscite: 0 = parita' OK; 1 = differenze o worker fallito; 2 = guardia
iniziale, lock occupato, intervallo vuoto, timeout o interruzione.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import gzip
import hashlib
import json
import logging
import os
import resource
import shutil
import signal
import sys
import time
from pathlib import Path

import psycopg

from nivult.ats import esporta, export_parallel
from nivult.ats.export_quality import carica_indice
from nivult.ats.fonti_escluse import escludi_sql

log = logging.getLogger("verifica_parita_parallelo")
_BLOCCO = 8 * 1024 * 1024
_CAMPI_MANIFEST_AZIENDE = (
    "companies_rows", "source_type_counts_companies",
    "coverage_aziende", "third_party_attributions",
)


class TimeoutProva(RuntimeError):
    pass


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


def _solo_file(cartella: Path, prefisso: str) -> Path:
    trovati = [p for p in cartella.glob(f"{prefisso}-*.jsonl.gz") if "-ultimo" not in p.name]
    if len(trovati) != 1:
        raise RuntimeError(f"atteso 1 file {prefisso}-*.jsonl.gz in {cartella}, trovati {trovati}")
    return trovati[0]


def _acquisisci_lock_esclusivo(percorso: str) -> int | None:
    fd = os.open(percorso, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


@contextlib.contextmanager
def _guardia_tempo_e_segnali(timeout_s: float):
    precedenti: dict[int, object] = {}

    def _su_segnale(signum, _frame):
        if signum == signal.SIGALRM:
            raise TimeoutProva("limite massimo di durata superato")
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise TimeoutProva(f"segnale {signal.Signals(signum).name} ricevuto")

    for sig in (signal.SIGALRM, signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        precedenti[sig] = signal.signal(sig, _su_segnale)
    signal.setitimer(signal.ITIMER_REAL, timeout_s)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        for sig, handler in precedenti.items():
            signal.signal(sig, handler)


def _prepara_cartella(cartella: Path, run_date: str, run_id: str) -> None:
    cartella.mkdir(parents=True, exist_ok=True)
    esporta.CARTELLA = str(cartella)
    esporta.RUN_DATE = run_date
    esporta.RUN_ID = run_id


def _corri_attive(dsn: str, cartella: Path, workers: int, snapshot: str,
                  intervallo: tuple, now_ref, run_date: str, run_id: str) -> dict:
    _prepara_cartella(cartella, run_date, run_id)
    prima_figli = _picco_figli_kb()
    t0 = time.monotonic()
    n, indice_path = esporta.attive(
        dsn, workers=workers, snapshot=snapshot, intervallo=intervallo,
        now_ref=now_ref, return_index=True)
    secondi = time.monotonic() - t0
    jobs = _solo_file(cartella, "offerte-attive")
    sha, righe, byte = _sha256_decompresso(jobs)
    return {
        "workers": workers, "n": n, "righe": righe, "byte": byte, "sha256": sha,
        "secondi": round(secondi, 2), "righe_s": round(righe / max(secondi, 0.01), 1),
        "jobs": jobs, "indice_path": indice_path, "indice": carica_indice(indice_path),
        "manifest": json.loads((cartella / "manifest-ultimo.json").read_text()),
        "parti_residue": len(list(cartella.glob("*.part-*"))),
        "picco_figli_mb": round(max(0, _picco_figli_kb() - prima_figli) / 1024, 1),
    }


def _corri_aziende(dsn: str, cartella: Path, workers: int, snapshot: str,
                   intervallo: tuple, indice_path: str, run_date: str, run_id: str) -> dict:
    _prepara_cartella(cartella, run_date, run_id)
    prima_figli = _picco_figli_kb()
    t0 = time.monotonic()
    n = esporta.aziende(
        dsn, indice_path=indice_path, workers=workers,
        snapshot=snapshot, intervallo=intervallo)
    secondi = time.monotonic() - t0
    file_az = _solo_file(cartella, "aziende-segnali")
    sha, righe, byte = _sha256_decompresso(file_az)
    manifest = json.loads((cartella / "manifest-ultimo.json").read_text())
    return {
        "workers": workers, "n": n, "righe": righe, "byte": byte, "sha256": sha,
        "secondi": round(secondi, 2), "righe_s": round(righe / max(secondi, 0.01), 1),
        "file": file_az, "manifest": {k: manifest.get(k) for k in _CAMPI_MANIFEST_AZIENDE},
        "parti_residue": len(list(cartella.glob("*.part-*"))),
        "picco_figli_mb": round(max(0, _picco_figli_kb() - prima_figli) / 1024, 1),
    }


def _corri_scadute(dsn: str, cartella: Path, workers: int, snapshot: str,
                   intervallo: tuple, giorni: int, run_date: str, run_id: str) -> dict:
    _prepara_cartella(cartella, run_date, run_id)
    prima_figli = _picco_figli_kb()
    t0 = time.monotonic()
    n = esporta.scadute(
        dsn, giorni=giorni, workers=workers, snapshot=snapshot, intervallo=intervallo)
    secondi = time.monotonic() - t0
    file_sc = _solo_file(cartella, "offerte-chiuse")
    sha, righe, byte = _sha256_decompresso(file_sc)
    vetrina = json.loads((cartella / "manifest-ultimo.json").read_text()).get("vetrina")
    return {
        "workers": workers, "n": n, "righe": righe, "byte": byte, "sha256": sha,
        "secondi": round(secondi, 2), "righe_s": round(righe / max(secondi, 0.01), 1),
        "file": file_sc, "manifest": vetrina,
        "parti_residue": len(list(cartella.glob("*.part-*"))),
        "picco_figli_mb": round(max(0, _picco_figli_kb() - prima_figli) / 1024, 1),
    }


def _conteggio_duckdb(percorso: Path, colonna: str = "id") -> tuple[int, int]:
    # aziende: l'univocita' vera e' la COPPIA (ats, company_slug) — lo
    # stesso slug puo' esistere su piu' piattaforme; il DISTINCT su
    # company_slug da' solo falsi allarmi (righe > valori distinti).
    if colonna not in ("id", "company_slug", "ats,company_slug"):
        raise ValueError(f"colonna non ammessa: {colonna}")
    colonne = colonna.split(",")
    espressione = colonne[0] if len(colonne) == 1 else f"({', '.join(colonne)})"
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET threads=1")
        con.execute("SET memory_limit='1GB'")
        schema = ",".join(f"'{c}':'VARCHAR'" for c in colonne)
        riga = con.execute(
            f"SELECT count(*), count(DISTINCT {espressione}) FROM read_json(?, "
            "format='newline_delimited', compression='gzip', "
            f"columns={{{schema}}})", [str(percorso)]).fetchone()
        return int(riga[0]), int(riga[1])
    finally:
        con.close()


def _intervallo_da_query(conn, sql: str, params: tuple, righe: int, offset: int,
                         etichetta: str) -> tuple | None:
    righe_id = conn.execute(sql, (*params, righe + 1, offset)).fetchall()
    if len(righe_id) < 2:
        log.warning("%s: meno di 2 righe (offset=%s)", etichetta, offset)
        return None
    intervallo = (righe_id[0][0], righe_id[-1][0])
    print(f"{etichetta}: {intervallo[0]} .. {intervallo[1]} "
          f"({len(righe_id) - 1} righe campionate)", flush=True)
    return intervallo


def _diff_coppia(a4: dict, b1: dict, duck_a: tuple, duck_b: tuple,
                 etichetta: str) -> list[str]:
    diff = []
    if a4["n"] != b1["n"] or a4["sha256"] != b1["sha256"] or a4["righe"] != b1["righe"]:
        diff.append(f"{etichetta}: n/sha256/righe decompresso diversi")
    if a4["manifest"] != b1["manifest"]:
        diff.append(f"{etichetta}: manifest diverso")
    if duck_a != duck_b or duck_a != (a4["righe"], a4["righe"]):
        diff.append(f"{etichetta}: DuckDB read_json diverso: {duck_a} vs {duck_b}")
    if a4["parti_residue"] or b1["parti_residue"]:
        diff.append(f"{etichetta}: file .part-* residui")
    return diff


def _stampa_corsa(nome: str, r: dict) -> None:
    print(f"{nome}: {r['righe']} righe in {r['secondi']}s ({r['righe_s']} r/s), "
          f"sha256={r['sha256']}", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", required=True,
                    help="cartella di lavoro vuota o inesistente, fuori da /opt/nivult/exports")
    ap.add_argument("--righe", type=int, default=200_000)
    ap.add_argument("--offset", type=int, default=1_000_000)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--lock", default=os.environ.get("NIVULT_EXPORT_LOCK", "/var/lock/nivult-export.lock"))
    ap.add_argument("--timeout-minuti", type=float, default=60.0,
                    help="durata massima totale in minuti (default 60)")
    ap.add_argument("--conserva", action="store_true",
                    help="non rimuovere --dir a fine corsa")
    ap.add_argument("--salta-extra", action="store_true",
                    help="salta la parita' 1 vs N di aziende e scadute --giorni 7")
    ap.add_argument("--righe-scadute", type=int, default=50_000)
    ap.add_argument("--offset-scadute", type=int, default=0)
    ap.add_argument("--righe-aziende", type=int, default=50_000)
    ap.add_argument("--offset-aziende", type=int, default=0)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(message)s")

    if args.workers < 2 or args.righe < 1 or args.timeout_minuti <= 0:
        print("STOP: servono --workers >= 2, --righe >= 1 e --timeout-minuti > 0", file=sys.stderr)
        return 2
    destinazione = Path(args.dir).resolve()
    live = Path("/opt/nivult/exports").resolve()
    if os.path.abspath(args.dir).startswith("/opt/nivult/exports") or \
            destinazione.is_relative_to(live):
        print("STOP: --dir non puo' stare dentro /opt/nivult/exports", file=sys.stderr)
        return 2
    if destinazione.exists() and (not destinazione.is_dir() or any(destinazione.iterdir())):
        print(f"STOP: --dir {destinazione} esiste e non e' una cartella vuota "
              "(non la tocco per non cancellare file altrui)", file=sys.stderr)
        return 2
    if "ATS_DATABASE_URL" not in os.environ:
        print("STOP: ATS_DATABASE_URL non impostata", file=sys.stderr)
        return 2
    dsn = os.environ["ATS_DATABASE_URL"]

    lock_fd = _acquisisci_lock_esclusivo(args.lock)
    if lock_fd is None:
        print(f"STOP: export di produzione in corso ({args.lock} occupato).", file=sys.stderr)
        return 2
    print(f"LOCK: {args.lock} acquisito e TENUTO per tutta la prova. Un export reale "
          "(nivult.ats.esporta) che lo trova occupato esce subito con codice 0 senza "
          "scrivere («export già in corso: questo lancio si ferma»).", flush=True)

    diff: list[str] = []
    rc = 2
    try:
        with _guardia_tempo_e_segnali(args.timeout_minuti * 60):
            run_date = esporta.dt.date.today().isoformat()
            run_id = "parita1217a"
            now_ref = esporta.dt.datetime.now(esporta.dt.UTC)

            with psycopg.connect(dsn, autocommit=True) as conn:
                try:
                    conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    conn.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
                    snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
                    print(f"snapshot esportato: {snapshot} "
                          f"(tetto {args.timeout_minuti:g} min)", flush=True)
                    sql_attive = (
                        f"SELECT id FROM ats_jobs WHERE expired_at IS NULL "
                        f"AND {escludi_sql('platform_id')} ORDER BY id LIMIT %s OFFSET %s")
                    intervallo_1 = _intervallo_da_query(
                        conn, sql_attive, (), args.righe, args.offset, "attive I1")
                    if intervallo_1 is None:
                        print("STOP: intervallo 1 vuoto sul DB", file=sys.stderr)
                        return 2
                    n1 = args.righe
                    intervallo_2 = _intervallo_da_query(
                        conn, sql_attive, (), args.righe, args.offset + n1, "attive I2")
                    if intervallo_2 is None and args.offset != 0:
                        intervallo_2 = _intervallo_da_query(
                            conn, sql_attive, (), args.righe, 0, "attive I2 (wrap a 0)")
                    if intervallo_2 is None:
                        print("STOP: secondo intervallo freddo vuoto sul DB", file=sys.stderr)
                        return 2

                    sql_scadute = (
                        f"SELECT id FROM ats_jobs WHERE expired_at IS NOT NULL "
                        f"AND expired_at > now() - make_interval(days => 7) "
                        f"AND {escludi_sql('platform_id')} ORDER BY id LIMIT %s OFFSET %s")
                    sql_aziende = (
                        f"SELECT id FROM ats_companies WHERE {escludi_sql('platform_id')} "
                        "ORDER BY id LIMIT %s OFFSET %s")
                    intervallo_sc = intervallo_az = None
                    if not args.salta_extra:
                        intervallo_sc = _intervallo_da_query(
                            conn, sql_scadute, (), args.righe_scadute, args.offset_scadute,
                            "scadute --giorni 7")
                        intervallo_az = _intervallo_da_query(
                            conn, sql_aziende, (), args.righe_aziende, args.offset_aziende,
                            "aziende")

                    # A. N worker per primo su I1 (cache fredda); B. 1 worker dopo su I1
                    # (cache calda): speedup prudente. C. N worker su I2 (freddo).
                    a4 = _corri_attive(dsn, destinazione / "attive-w4", args.workers, snapshot,
                                       intervallo_1, now_ref, run_date, run_id)
                    _stampa_corsa(f"attive A: {args.workers}w su I1 (freddo)", a4)
                    b1 = _corri_attive(dsn, destinazione / "attive-w1", 1, snapshot,
                                       intervallo_1, now_ref, run_date, run_id)
                    _stampa_corsa("attive B: 1w su I1 (caldo da A)", b1)
                    c4 = _corri_attive(dsn, destinazione / "attive-w4-i2", args.workers, snapshot,
                                       intervallo_2, now_ref, run_date, run_id)
                    _stampa_corsa(f"attive C: {args.workers}w su I2 (freddo, pari dimensione)", c4)

                    duck_a = _conteggio_duckdb(a4["jobs"])
                    duck_b = _conteggio_duckdb(b1["jobs"])
                    duck_c = _conteggio_duckdb(c4["jobs"])
                    diff.extend(_diff_coppia(a4, b1, duck_a, duck_b, "attive I1"))
                    if c4["parti_residue"] or duck_c != (c4["righe"], c4["righe"]) or \
                            c4["manifest"].get("rows") != c4["righe"]:
                        diff.append(f"attive I2: DuckDB={duck_c}, righe={c4['righe']}, "
                                    f"parti_residue={c4['parti_residue']}")

                    speedup_prudente = b1["secondi"] / max(a4["secondi"], 0.01)
                    speedup_reale = b1["secondi"] / max(c4["secondi"], 0.01)
                    print(f"DuckDB read_json attive: {args.workers}w(I1)={duck_a} "
                          f"1w(I1)={duck_b} {args.workers}w(I2)={duck_c}")
                    print(f"SPEEDUP attive prudente (1w caldo / {args.workers}w freddo I1) = "
                          f"{speedup_prudente:.2f}x; realistico (1w caldo / {args.workers}w freddo I2) = "
                          f"{speedup_reale:.2f}x")
                    print(f"memoria attive: picco figli 1w<={b1['picco_figli_mb']} MB, "
                          f"{args.workers}w(I1)<={a4['picco_figli_mb']} MB, "
                          f"{args.workers}w(I2)<={c4['picco_figli_mb']} MB, "
                          f"VmHWM padre={_hwm_kb() / 1024:.1f} MB", flush=True)

                    if not args.salta_extra:
                        if intervallo_az is not None:
                            az4 = _corri_aziende(dsn, destinazione / "aziende-w4", args.workers,
                                                 snapshot, intervallo_az, b1["indice_path"],
                                                 run_date, run_id)
                            _stampa_corsa(f"aziende: {args.workers}w (freddo)", az4)
                            az1 = _corri_aziende(dsn, destinazione / "aziende-w1", 1,
                                                 snapshot, intervallo_az, b1["indice_path"],
                                                 run_date, run_id)
                            _stampa_corsa("aziende: 1w (caldo)", az1)
                            d_az4 = _conteggio_duckdb(az4["file"], colonna="ats,company_slug")
                            d_az1 = _conteggio_duckdb(az1["file"], colonna="ats,company_slug")
                            diff.extend(_diff_coppia(az4, az1, d_az4, d_az1, "aziende"))
                            print(f"aziende: DuckDB {args.workers}w={d_az4} 1w={d_az1}, "
                                  f"speedup={az1['secondi'] / max(az4['secondi'], 0.01):.2f}x", flush=True)
                        else:
                            print("aziende: SKIP (intervallo vuoto)", flush=True)

                        if intervallo_sc is not None:
                            sc4 = _corri_scadute(dsn, destinazione / "scadute-w4", args.workers,
                                                 snapshot, intervallo_sc, 7, run_date, run_id)
                            _stampa_corsa(f"scadute --giorni 7: {args.workers}w (freddo)", sc4)
                            sc1 = _corri_scadute(dsn, destinazione / "scadute-w1", 1,
                                                 snapshot, intervallo_sc, 7, run_date, run_id)
                            _stampa_corsa("scadute --giorni 7: 1w (caldo)", sc1)
                            d_sc4 = _conteggio_duckdb(sc4["file"])
                            d_sc1 = _conteggio_duckdb(sc1["file"])
                            diff.extend(_diff_coppia(sc4, sc1, d_sc4, d_sc1, "scadute"))
                            print(f"scadute --giorni 7: DuckDB {args.workers}w={d_sc4} 1w={d_sc1}, "
                                  f"speedup={sc1['secondi'] / max(sc4['secondi'], 0.01):.2f}x", flush=True)
                        else:
                            print("scadute --giorni 7: SKIP (intervallo vuoto)", flush=True)
                    else:
                        print("Extra (aziende, scadute --giorni 7): SALTATI (--salta-extra)", flush=True)

                    if diff:
                        print("PARITA' FALLITA: " + "; ".join(diff))
                        rc = 1
                    else:
                        print(f"PARITA' OK: 0 differenze su attive ({a4['righe']} righe I1)"
                              + ("" if args.salta_extra else ", aziende e scadute --giorni 7")
                              + " (sha256, manifest, DuckDB)")
                        rc = 0
                finally:
                    try:
                        if not getattr(conn, "closed", False):
                            conn.execute("ROLLBACK")
                            print("SNAPSHOT: transazione coordinatore chiusa (ROLLBACK), "
                                  "fotografia rilasciata.", flush=True)
                    except Exception as exc:  # noqa: BLE001 - la chiusura della connessione rilascia comunque
                        log.warning("ROLLBACK coordinatore non riuscito (%s): chiudo la connessione", exc)
    except export_parallel.WorkerError as exc:
        print(f"PARITA' FALLITA: worker terminato in errore:\n{exc}", file=sys.stderr)
        rc = 1
    except TimeoutProva as exc:
        print(f"STOP: {exc} (limite {args.timeout_minuti:g} min o segnale); "
              "worker terminati e snapshot rilasciato.", file=sys.stderr)
        rc = 2
    except KeyboardInterrupt:
        print("STOP: interrotto (SIGINT); worker terminati e snapshot rilasciato.", file=sys.stderr)
        rc = 2
    except Exception as exc:  # noqa: BLE001 - errore inatteso: snapshot e lock rilasciati nei finally
        print(f"STOP: errore durante la prova: {type(exc).__name__}: {exc}", file=sys.stderr)
        rc = 2
    finally:
        os.close(lock_fd)
        print(f"LOCK: {args.lock} rilasciato.", flush=True)
        if args.conserva:
            print(f"Cartella di prova conservata (--conserva): {destinazione}", flush=True)
        elif destinazione.exists():
            shutil.rmtree(destinazione, ignore_errors=True)
            print(f"Cartella di prova rimossa: {destinazione}", flush=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
