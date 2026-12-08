"""Il wrapper attendi-tech-sync.sh: attesa col tetto, mai fatale per la catena."""
import os
import subprocess
import time

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "deploy",
                      "attendi-tech-sync.sh")


def _run(tetto, lock, env_extra=None):
    env = dict(os.environ, NIVULT_TECH_SYNC_LOCK=str(lock))
    env.update(env_extra or {})
    inizio = time.monotonic()
    proc = subprocess.run(["bash", SCRIPT, str(tetto)], check=False,
                          capture_output=True, text=True, env=env, timeout=30)
    return proc, time.monotonic() - inizio


def test_lock_libero_esce_subito(tmp_path):
    proc, durata = _run(5, tmp_path / "tech.lock")
    assert proc.returncode == 0
    assert durata < 2
    assert "ATTENZIONE" not in proc.stdout


def test_lock_occupato_attende_la_liberazione(tmp_path):
    lock = tmp_path / "tech.lock"
    holder = subprocess.Popen(["flock", str(lock), "-c", "sleep 3"])
    try:
        proc, durata = _run(10, lock)
    finally:
        holder.wait()
    assert proc.returncode == 0
    assert durata >= 2.5
    assert "tech-sync finito" in proc.stdout
    assert "ATTENZIONE" not in proc.stdout


def test_tetto_scaduto_procede_con_warning(tmp_path):
    lock = tmp_path / "tech.lock"
    holder = subprocess.Popen(["flock", str(lock), "-c", "sleep 10"])
    try:
        proc, durata = _run(1, lock)
    finally:
        holder.terminate()
        holder.wait()
    assert proc.returncode == 0
    assert durata < 5
    assert "ATTENZIONE" in proc.stdout


def test_tetto_non_numerico_e_errore_d_uso(tmp_path):
    proc, _ = _run("abc", tmp_path / "tech.lock")
    assert proc.returncode == 2


@pytest.mark.skipif(not os.path.exists("/var/run/nivult-tech-sync.lock"),
                    reason="lock reale assente")
def test_lock_reale_non_tenuto_ora():
    # il tech-sync vero non deve essere in corso mentre gira la suite:
    # se lo fosse, questo test attenderebbe il suo turno come l'export
    proc, durata = _run(0, "/var/run/nivult-tech-sync.lock")
    assert proc.returncode == 0
    assert durata < 2
