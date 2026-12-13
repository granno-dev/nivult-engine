"""Contratto fra deploy/ats-nightly.sh e la sentinella sul build company shadow.

Esegue il VERO blocco «company shadow» di deploy/ats-nightly.sh in una
sandbox temporanea (mktemp/nice/ionice/python stubbati, STATE e LOG_DIR in
tmp_path: nessun percorso di produzione toccato) e verifica che, dopo due
fallimenti di fila, il primo successo confronti i volumi col successo
precedente (report-prev) e non con se' stesso.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from nivult.ats import sentinella

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "ats-nightly.sh"

_MKTEMP = """#!/usr/bin/env bash
mkdir -p "$SANDBOX_TMP/shadow_tmp"
printf '%s\\n' "$SANDBOX_TMP/shadow_tmp"
"""

_NICE = """#!/usr/bin/env bash
shift 2
exec -- "$@"
"""

_IONICE = """#!/usr/bin/env bash
shift 1
exec -- "$@"
"""

_FAKE_PYTHON = """#!/usr/bin/env bash
out=""
while [ $# -gt 0 ]; do
  if [ "$1" = "--output" ]; then
    shift
    out="$1"
  fi
  shift
done
if [ "${SHADOW_FAKE_EXIT:-0}" != "0" ]; then
  echo "build shadow simulato: fallimento" >&2
  exit "$SHADOW_FAKE_EXIT"
fi
cp "$SHADOW_FAKE_REPORT" "$out"
"""


def _blocco_shadow() -> str:
    testo = SCRIPT.read_text()
    inizio = testo.index('echo "── company shadow (best effort)"')
    fine = testo.index('rm -rf "$shadow_tmp"', inizio) + len('rm -rf "$shadow_tmp"')
    return testo[inizio:fine]


def _scrivi_stub(bin_dir: Path) -> None:
    for nome, corpo in (("mktemp", _MKTEMP), ("nice", _NICE),
                        ("ionice", _IONICE), ("fake_python", _FAKE_PYTHON)):
        p = bin_dir / nome
        p.write_text(corpo)
        p.chmod(0o755)


def _report(golden: int, claims: int) -> dict:
    return {"report_version": "1.2.0",
            "input": {"claims": claims, "registro_senza_id": 1},
            "golden": {"total": golden}}


def _gira_notte(state: Path, logs: Path, bin_dir: Path, work: Path,
                report: dict | None) -> None:
    env = dict(
        os.environ,
        STATE=str(state),
        LOG_DIR=str(logs),
        PY=str(bin_dir / "fake_python"),
        SANDBOX_TMP=str(work),
        PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        SHADOW_FAKE_EXIT="0" if report is not None else "1",
        SHADOW_FAKE_REPORT=str(work / "nuovo_report.json"),
    )
    if report is not None:
        (work / "nuovo_report.json").write_text(json.dumps(report))
    proc = subprocess.run(
        ["bash", "-c", "set -uo pipefail\n" + _blocco_shadow()],
        check=False, env=env, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    atteso = "   ok" if report is not None else "AVVISO: company shadow non riuscito"
    assert atteso in proc.stdout, proc.stdout + proc.stderr


def _leggi(state: Path, nome: str) -> dict:
    return json.loads((state / nome).read_text())


def _invecchia_report(state: Path, ore: float = 24) -> None:
    # fra due notti passano ~24h: date -Is ha risoluzione al secondo, la
    # mtime del report ai microsecondi — senza distanza un tentativo nello
    # stesso secondo del successo sembrerebbe piu' vecchio del report
    percorso = state / "company-shadow-report.json"
    t = time.time() - ore * 3600
    os.utime(percorso, (t, t))


def test_due_fallimenti_di_fila_poi_successo_confronta_col_successo_precedente(
        tmp_path, monkeypatch):
    state = tmp_path / "state"
    logs = tmp_path / "logs"
    bin_dir = tmp_path / "bin"
    work = tmp_path / "work"
    for d in (state, logs, bin_dir, work):
        d.mkdir()
    _scrivi_stub(bin_dir)

    monkeypatch.setattr(sentinella, "SHADOW_REPORT",
                        str(state / "company-shadow-report.json"))
    monkeypatch.setattr(sentinella, "SHADOW_REPORT_PREV",
                        str(state / "company-shadow-report-prev.json"))
    monkeypatch.setattr(sentinella, "SHADOW_STATO",
                        str(state / "company-shadow-stato.json"))
    monkeypatch.setattr(sentinella, "PAUSA_CATENA", str(tmp_path / "pausa-assente"))
    monkeypatch.setattr(sentinella, "_shadow_in_corso", lambda: False)
    monkeypatch.setattr(sentinella, "SHADOW_MAX_ETA_S", 10**9)

    r1 = _report(golden=100000, claims=500000)
    r4 = _report(golden=95000, claims=500000)

    # notte 1: primo successo
    _gira_notte(state, logs, bin_dir, work, r1)
    assert _leggi(state, "company-shadow-report.json") == r1
    assert not (state / "company-shadow-report-prev.json").exists()
    assert _leggi(state, "company-shadow-stato.json")["esito"] == "ok"

    # notte 2: fallimento -> prev = r1, report resta r1
    _invecchia_report(state)
    _gira_notte(state, logs, bin_dir, work, None)
    assert _leggi(state, "company-shadow-report.json") == r1
    assert _leggi(state, "company-shadow-report-prev.json") == r1
    assert _leggi(state, "company-shadow-stato.json")["esito"] == "errore"

    # notte 3: secondo fallimento di fila -> prev resta uguale al report (r1)
    _invecchia_report(state)
    _gira_notte(state, logs, bin_dir, work, None)
    assert _leggi(state, "company-shadow-report.json") == r1
    assert _leggi(state, "company-shadow-report-prev.json") == r1
    assert _leggi(state, "company-shadow-stato.json")["esito"] == "errore"
    chiavi = {c.chiave for c in sentinella._controlli_shadow(None)}
    assert "shadow build errore" in chiavi
    assert "shadow build calo" not in chiavi

    # notte 4: successo dopo i due fallimenti -> prev = r1 (non r4), quindi
    # il calo del 5% di r4 viene confrontato con r1 e la sentinella suona
    _invecchia_report(state)
    _gira_notte(state, logs, bin_dir, work, r4)
    assert _leggi(state, "company-shadow-report.json") == r4
    assert _leggi(state, "company-shadow-report-prev.json") == r1
    assert _leggi(state, "company-shadow-stato.json")["esito"] == "ok"
    calo = [c for c in sentinella._controlli_shadow(None)
            if c.chiave == "shadow build calo"]
    assert len(calo) == 1
    assert "golden 100000 -> 95000 (-5.0%)" in calo[0].dettaglio
