"""Export parallelo a intervalli disgiunti della chiave keyset.

Interruttore `NIVULT_EXPORT_WORKERS` (default 1 = percorso seriale invariato).
Con N>1 il padre calcola una sola volta i confini sui valori minimo/massimo
della chiave (due letture d'indice O(1)), apre N processi separati — ciascuno
su `[lower, upper)`, con l'ultimo intervallo chiuso a destra — e concatena i
membri gzip prodotti nell'ordine degli intervalli. I contatori parziali sono
sommati (mai medie di medie) e l'indice aziende fuso con `merge_indice`.

Coerenza: come il percorso seriale, ogni pagina keyset e' una transazione
autocommit a se' (nessuno snapshot trattenuto fra pagine, xmin della durata
di una sola query). Se il chiamante passa `snapshot` esportato, tutti i
worker lo importano con `SET TRANSACTION SNAPSHOT`.

Sicurezza: qualunque worker che fallisce (eccezione, OOM, segnale) fa
fallire l'intero lotto; il padre termina gli altri worker e non pubblica
nulla. `PR_SET_PDEATHSIG` (SIGKILL) garantisce che la morte del padre, anche
per `kill -9`, termini tutti i figli.
"""
from __future__ import annotations

import ctypes
import logging
import multiprocessing
import os
import re
import shutil
import signal
import sys
import threading
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from multiprocessing.connection import wait as attendi_connessioni
from typing import Any

log = logging.getLogger("nivult.ats.export_parallel")

MAX_WORKERS = 16
_BLOCCO_COPIA = 8 * 1024 * 1024
_PR_SET_PDEATHSIG = 1


class WorkerError(RuntimeError):
    pass


def workers_da_env(valore: str | None = None) -> int:
    grezzo = os.environ.get("NIVULT_EXPORT_WORKERS", "1") if valore is None else valore
    try:
        n = int(str(grezzo).strip() or "1")
    except (TypeError, ValueError):
        log.warning("NIVULT_EXPORT_WORKERS=%r non valido: uso 1 (seriale)", grezzo)
        return 1
    if n < 1:
        return 1
    if n > MAX_WORKERS:
        log.warning("NIVULT_EXPORT_WORKERS=%d oltre il tetto %d: uso %d", n, MAX_WORKERS, MAX_WORKERS)
    return min(n, MAX_WORKERS)


@dataclass(frozen=True, slots=True)
class Intervallo:
    indice: int
    lower: Any
    upper: Any
    inclusivo: bool = False

    @property
    def vuoto(self) -> bool:
        if self.lower is None or self.upper is None:
            return True
        if self.lower > self.upper:
            return True
        return self.lower == self.upper and not self.inclusivo

    def filtro_sql(self, chiave: str) -> tuple[str, tuple]:
        if self.vuoto:
            return " AND false", ()
        op = "<=" if self.inclusivo else "<"
        return f" AND {chiave} >= %s AND {chiave} {op} %s", (self.lower, self.upper)


def _in_interi(valore: Any) -> tuple[int, Callable[[int], Any]]:
    if isinstance(valore, uuid.UUID):
        return valore.int, lambda v: uuid.UUID(int=v)
    if isinstance(valore, bool):
        raise TypeError("chiave booleana non ammessa per intervalli paralleli")
    if isinstance(valore, int):
        return valore, int
    raise TypeError(f"tipo chiave non supportato per intervalli paralleli: {type(valore).__name__}")


def dividi_intervalli(minimo: Any, massimo: Any, workers: int) -> list[Intervallo]:
    if workers < 1:
        raise ValueError("workers deve essere >= 1")
    if minimo is None or massimo is None:
        return [Intervallo(i, None, None) for i in range(workers)]
    lo, cast = _in_interi(minimo)
    hi, _ = _in_interi(massimo)
    if hi < lo:
        raise ValueError(f"intervallo invertito: {minimo} > {massimo}")
    bordi = [lo + (hi - lo) * i // workers for i in range(workers + 1)]
    out = []
    for i in range(workers):
        ultimo = i == workers - 1
        out.append(Intervallo(i, cast(bordi[i]), cast(bordi[i + 1]), inclusivo=ultimo))
    return out


_IDENTIFICATORE_SQL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _from_per_chiave(tabella: str, chiave: str) -> str:
    """FROM per la sonda min/max: chiave qualificata «alias.colonna» →
    «tabella AS alias» (altrimenti la chiave nuda non risolve l'alias)."""
    parti = chiave.split(".")
    if len(parti) > 2 or not all(_IDENTIFICATORE_SQL.fullmatch(p) for p in (tabella, *parti)):
        raise ValueError(f"tabella/chiave non identificatori validi: {tabella!r}, {chiave!r}")
    if len(parti) == 2:
        return f"{tabella} AS {parti[0]}"
    return tabella


def confini_intervalli(conn, tabella: str, chiave: str, workers: int, *,
                       minimo: Any = None, massimo: Any = None) -> list[Intervallo]:
    if minimo is None or massimo is None:
        from_sql = _from_per_chiave(tabella, chiave)
        riga = conn.execute(
            f"SELECT (SELECT {chiave} FROM {from_sql} ORDER BY {chiave} ASC LIMIT 1), "
            f"(SELECT {chiave} FROM {from_sql} ORDER BY {chiave} DESC LIMIT 1)"
        ).fetchone()
        minimo = riga[0] if minimo is None else minimo
        massimo = riga[1] if massimo is None else massimo
    return dividi_intervalli(minimo, massimo, workers)


def installa_pdeathsig(ppid: int) -> None:
    if sys.platform != "linux":
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0) != 0:
        return
    if os.getppid() != ppid:
        os.kill(os.getpid(), signal.SIGKILL)


def _involucro_worker(target: Callable[[dict], Any], task: dict, conn) -> None:
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_DFL)
    installa_pdeathsig(os.getppid())
    try:
        risultato = target(task)
    except Exception:  # noqa: BLE001 - il traceback va al padre prima di uscire
        dettaglio = traceback.format_exc()
        try:
            conn.send({"ok": False, "errore": dettaglio})
        except (BrokenPipeError, OSError):
            pass
        finally:
            conn.close()
        sys.exit(1)
    try:
        conn.send({"ok": True, "risultato": risultato})
    except (BrokenPipeError, OSError):
        sys.exit(1)
    finally:
        conn.close()


def _termina_processi(processi: list, grace: float = 3.0) -> None:
    vivi = [p for p in processi if p.is_alive()]
    for p in vivi:
        p.terminate()
    for p in vivi:
        p.join(timeout=grace)
    for p in vivi:
        if p.is_alive():
            p.kill()
    for p in processi:
        p.join(timeout=1.0)


def esegui_parallelo(target: Callable[[dict], Any], tasks: list[dict], *,
                     start_method: str | None = None) -> list:
    if not tasks:
        return []
    metodo = start_method or os.environ.get("NIVULT_EXPORT_START_METHOD", "spawn")
    ctx = multiprocessing.get_context(metodo)
    processi: list = []
    lettori = []
    risultati: list = [None] * len(tasks)
    da_leggere: dict = {}
    segnali_precedenti: dict = {}

    def _su_segnale(signum, _frame):
        _termina_processi(processi)
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(128 + signum)

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            segnali_precedenti[sig] = signal.signal(sig, _su_segnale)
    try:
        for i, task in enumerate(tasks):
            lettore, scrittore = ctx.Pipe(duplex=False)
            proc = ctx.Process(
                target=_involucro_worker, args=(target, task, scrittore),
                name=f"export-worker-{i}", daemon=True)
            proc.start()
            scrittore.close()
            processi.append(proc)
            lettori.append(lettore)
            da_leggere[lettore] = i

        while da_leggere:
            pronti = attendi_connessioni(list(da_leggere), timeout=0.2)
            for conn in pronti:
                i = da_leggere.pop(conn)
                try:
                    msg = conn.recv()
                except EOFError:
                    msg = {"ok": False, "errore": "canale chiuso senza risultato"}
                finally:
                    conn.close()
                if not msg.get("ok"):
                    _termina_processi(processi)
                    raise WorkerError(
                        f"worker {i} fallito (exitcode={processi[i].exitcode}):\n{msg.get('errore')}")
                risultati[i] = msg["risultato"]
            for i, proc in enumerate(processi):
                if proc.exitcode is not None and proc.exitcode != 0:
                    _termina_processi(processi)
                    raise WorkerError(f"worker {i} terminato con exitcode={proc.exitcode}")

        for i, proc in enumerate(processi):
            proc.join(timeout=5.0)
            if proc.is_alive() or proc.exitcode != 0:
                _termina_processi(processi)
                raise WorkerError(f"worker {i} non concluso correttamente (exitcode={proc.exitcode})")
        return risultati
    except BaseException:
        _termina_processi(processi)
        for conn in da_leggere:
            conn.close()
        raise
    finally:
        for sig, handler in segnali_precedenti.items():
            signal.signal(sig, handler)


def concatena_gzip(parti: list[str], destinazione_tmp: str) -> None:
    with open(destinazione_tmp, "wb") as out:
        for parte in parti:
            with open(parte, "rb") as src:
                shutil.copyfileobj(src, out, length=_BLOCCO_COPIA)


def rimuovi_file(percorsi) -> None:
    for percorso in percorsi:
        try:
            os.remove(percorso)
        except OSError:
            pass


def somma_contatori(dest: dict, parziale: dict) -> None:
    for chiave, valore in parziale.items():
        dest[chiave] = dest.get(chiave, 0) + valore
