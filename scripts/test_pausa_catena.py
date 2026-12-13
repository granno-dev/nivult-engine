"""La pausa catena: /opt/nivult/pausa-catena-fino (epoch come silenzio-fino).

Con la pausa attiva:
  - ats-nightly.sh, export-giornaliero.sh e rete-aggiorna.sh escono SUBITO 0
    con una riga «PAUSA CATENA fino a <ISO>: salto …» e senza toccare DB né
    lock (l'export e il nightly non partono davvero);
  - la sentinella non emette «export mancante» (critica) né «il giro notturno
    non e' partito» (avviso): al loro posto UNA condizione info «catena in
    pausa», che non chiama il medico.

Con pausa assente, scaduta o illeggibile il comportamento e' IDENTICO a
prima (fail-open): la catena procede con gli stub, le condizioni tornano.

Senza DB: la sentinella gira con _db() che rifiuta di connettersi; si
asserisce solo sulle chiavi della pausa, il resto dei controlli e' rumore
ambientale del VPS (o assente su CI).
"""
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from nivult.ats import sentinella

REPO = Path(__file__).resolve().parent.parent
LIB = REPO / "deploy" / "pausa-catena.sh"
SCRIPT_EXPORTA = REPO / "deploy" / "export-giornaliero.sh"
SCRIPT_RETE = REPO / "deploy" / "rete-aggiorna.sh"
SCRIPT_NIGHTLY = REPO / "deploy" / "ats-nightly.sh"

FRA_2_ORE = str(int(time.time()) + 7200)
FRA_40_ORE = str(int(time.time()) + 40 * 3600)
UN_MESENZA_FA = str(int(time.time()) - 30 * 86400)

# ── guardia bash ──────────────────────────────────────────────────────

def _attiva(pausa_file) -> int:
    env = dict(os.environ, PAUSA_CATENA_FILE=str(pausa_file))
    return subprocess.run(["bash", "-c", '. "$1"; pausa_catena_attiva',
                           "x", str(LIB)], env=env, check=False).returncode


def test_la_guardia_bash_e_attiva_solo_con_epoch_futuro(tmp_path):
    futuro = tmp_path / "pausa"
    futuro.write_text(FRA_40_ORE)
    assert _attiva(futuro) == 0
    futuro.write_text(FRA_2_ORE)
    assert _attiva(futuro) == 0


def test_la_guardia_bash_fail_open(tmp_path):
    assente = tmp_path / "non-esiste"
    assert _attiva(assente) == 1
    scaduta = tmp_path / "scaduta"
    scaduta.write_text(UN_MESENZA_FA)
    assert _attiva(scaduta) == 1
    illeggibile = tmp_path / "illeggibile"
    illeggibile.write_text("non-un-epoch\n")
    assert _attiva(illeggibile) == 1
    vuota = tmp_path / "vuota"
    vuota.write_text("")
    assert _attiva(vuota) == 1

# ── i tre script: con la pausa escono subito 0 con la riga di log ─────

_STATO = r'''
_stato() {
  local var="$1" v=""
  eval "v=\"\${$var-}\""
  if [ -z "$v" ]; then echo "$var=assente"; return; fi
  echo "$var=presente"
}
riga_stub() {
  echo "STUB $*" $(_stato ATS_DATABASE_URL) $(_stato API_CLIENTI_DB) \
    $(_stato AGG_THREADS) $(_stato AGG_MEMORIA)
}
'''

_STUBS = {
    "deploy/attendi-tech-sync.sh": _STATO + 'riga_stub "attendi-tech-sync"\nexit 0\n',
    "deploy/sotto-limite.sh": "#!/usr/bin/env bash\nshift 2\nexec \"$@\"\n",
    ".venv/bin/python": _STATO + '''
modulo=""
while [ $# -gt 0 ]; do
  if [ "$1" = "-m" ]; then shift; modulo="$1"; fi
  shift
done
riga_stub "$modulo"
exit 0
''',
    "bin/flock": _STATO + '''
while [ $# -gt 0 ]; do
  case "$1" in
    -w) shift 2 ;;
    -n) shift ;;
    *) lockfile="$1"; shift; break ;;
  esac
done
echo "STUB flock lock=${lockfile##*/}"
exec "$@"
''',
    "bin/curl": "#!/usr/bin/env bash\necho \"STUB curl ok\"\nexit 0\n",
}

_PGREP_STUB = (
    "#!/usr/bin/env bash\n"
    'if [ "${STUB_PGREP_CATENA:-0}" = "1" ]; then echo 424242; exit 0; fi\n'
    "exit 1\n"
)


def _sandbox(tmp_path):
    engine = tmp_path / "engine"
    log_exporta = tmp_path / "logs" / "esporta.log"
    log_clienti = tmp_path / "logs" / "api-clienti.log"
    for rel, corpo in _STUBS.items():
        p = (tmp_path / rel) if rel.startswith("bin/") else engine / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/usr/bin/env bash\n" + corpo
                     if not corpo.startswith("#!") else corpo)
        p.chmod(0o755)
    # la libreria della pausa vive in deploy/ esattamente come in produzione
    (engine / "deploy").mkdir(parents=True, exist_ok=True)
    (engine / "deploy" / "pausa-catena.sh").write_text(LIB.read_text())
    pgrep = tmp_path / "bin" / "pgrep"
    pgrep.write_text(_PGREP_STUB)
    pgrep.chmod(0o755)
    log_exporta.parent.mkdir(parents=True, exist_ok=True)
    log_exporta.touch()
    log_clienti.touch()
    return engine, log_exporta, log_clienti


def _scrivi_pausa(tmp_path, contenuto) -> Path:
    pausa = tmp_path / "pausa-catena-fino"
    pausa.write_text(contenuto)
    return pausa


def test_export_giornaliero_con_pausa_esce_subito_senza_catena(tmp_path):
    engine, log_exporta, log_clienti = _sandbox(tmp_path)
    pausa = _scrivi_pausa(tmp_path, FRA_40_ORE)
    env = dict(os.environ, NIVULT_ENGINE=str(engine),
               NIVULT_LOG_EXPORTA=str(log_exporta),
               NIVULT_LOG_API_CLIENTI=str(log_clienti),
               PAUSA_CATENA_FILE=str(pausa))
    proc = subprocess.run(["bash", str(SCRIPT_EXPORTA)], check=False, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    log = log_exporta.read_text()
    assert "PAUSA CATENA fino a" in log and ": salto la catena export" in log
    iso = log.split("PAUSA CATENA fino a", 1)[1].split(":", 1)[0].strip()
    assert iso.startswith("20") and "T" in iso
    assert "STUB" not in log + log_clienti.read_text()  # la catena NON e' partita


def test_rete_con_pausa_esce_subito_senza_costruire(tmp_path):
    engine, _, log_clienti = _sandbox(tmp_path)
    pausa = _scrivi_pausa(tmp_path, FRA_40_ORE)
    env = dict(os.environ, NIVULT_ENGINE=str(engine),
               NIVULT_LOG_API_CLIENTI=str(log_clienti),
               PAUSA_CATENA_FILE=str(pausa))
    proc = subprocess.run(["bash", str(SCRIPT_RETE)], check=False, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    log = log_clienti.read_text()
    assert "PAUSA CATENA fino a" in log and ": salto il giro della rete" in log
    assert "STUB nivult.api_clienti.aggiorna" not in log


def test_ats_nightly_con_pausa_esce_subito_con_riga_di_log(tmp_path):
    pausa = _scrivi_pausa(tmp_path, FRA_40_ORE)
    # la guardia e' PRIMA di .env, lock e mkdir: con la pausa attiva il giro
    # non tocca niente (gli hook servono solo a puntare la lib di questo repo)
    env = dict(os.environ, NIVULT_PAUSA_LIB=str(LIB),
               PAUSA_CATENA_FILE=str(pausa))
    proc = subprocess.run(["bash", str(SCRIPT_NIGHTLY)], check=False, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    assert "PAUSA CATENA fino a" in proc.stdout
    assert "salto il giro notturno ATS" in proc.stdout
    assert "=== ATS nightly" not in proc.stdout


@pytest.mark.parametrize("contenuto", [UN_MESENZA_FA, None, "spazzatura"])
def test_con_pausa_inattiva_la_catena_procede_come_prima(tmp_path, monkeypatch, contenuto):
    engine, log_exporta, log_clienti = _sandbox(tmp_path)
    monkeypatch.delenv("PAUSA_CATENA_FILE", raising=False)
    monkeypatch.delenv("NIVULT_PAUSA_LIB", raising=False)
    if contenuto is not None:
        pausa = _scrivi_pausa(tmp_path, contenuto)
    else:
        pausa = tmp_path / "pausa-mai-creata"
    env = dict(os.environ, NIVULT_ENGINE=str(engine),
               NIVULT_LOG_EXPORTA=str(log_exporta),
               NIVULT_LOG_API_CLIENTI=str(log_clienti),
               PAUSA_CATENA_FILE=str(pausa))
    proc = subprocess.run(["bash", str(SCRIPT_EXPORTA)], check=False, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    assert "STUB attendi-tech-sync" in log_exporta.read_text()
    assert "STUB nivult.ats.esporta" in log_exporta.read_text()
    assert "PAUSA CATENA" not in log_exporta.read_text()

# ── sentinella ────────────────────────────────────────────────────────

def _pausa_funziona(tmp_path, monkeypatch, contenuto):
    pausa = tmp_path / "pausa-catena-fino"
    pausa.write_text(contenuto)
    monkeypatch.setattr(sentinella, "PAUSA_CATENA", str(pausa))
    return sentinella._pausa_catena()


def test_sentinella_pausa_valida_o_inattiva(tmp_path, monkeypatch):
    assert _pausa_funziona(tmp_path, monkeypatch, FRA_40_ORE) == float(FRA_40_ORE)
    assert _pausa_funziona(tmp_path, monkeypatch, UN_MESENZA_FA) is None
    assert _pausa_funziona(tmp_path, monkeypatch, "garbage") is None
    assente = tmp_path / "mai-esistita"
    monkeypatch.setattr(sentinella, "PAUSA_CATENA", str(assente))
    assert sentinella._pausa_catena() is None


class _DtFissa(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 13, 9, 0, 0)


def _sentinella_isolata(tmp_path, monkeypatch, con_pausa: bool) -> list:
    """_controlli() senza DB: si asserisce solo sulle chiavi della pausa."""
    monkeypatch.setattr(sentinella, "_db",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no db")))
    monkeypatch.setattr(sentinella, "_env", dict)
    monkeypatch.setattr(sentinella, "_export_del_giorno", lambda *a, **k: None)
    monkeypatch.setattr(sentinella, "subprocess", SimpleNamespace(
        run=lambda *a, **k: SimpleNamespace(stdout="", stderr="")))
    # ats-cron.log: ultimo avvio 40h fa -> «giro notturno non partito» DEVE
    # scattare quando la pausa e' inattiva (rete di regressione)
    cron_log = tmp_path / "ats-cron.log"
    cron_log.write_text("=== ATS nightly 2026-12-11T02:30:05+00:00 ===\n")
    monkeypatch.setattr(sentinella, "LOG_NIGHTLY_CRON", str(cron_log))
    nightly_log = tmp_path / "ats-nightly.log"
    nightly_log.write_text("vecchio\n")
    monkeypatch.setattr(sentinella, "LOG_NIGHTLY", str(nightly_log))
    # il blocco export richiede le 8: la data e' fissata alle 09:00 del 13/12
    monkeypatch.setattr("datetime.datetime", _DtFissa)
    if con_pausa:
        _pausa_funziona(tmp_path, monkeypatch, FRA_40_ORE)
    else:
        assente = tmp_path / "mai-esistita"
        monkeypatch.setattr(sentinella, "PAUSA_CATENA", str(assente))
    return sentinella._controlli()


def test_sentinella_con_pausa_niente_export_mancante_niente_giro_notturno(tmp_path, monkeypatch):
    cond = _sentinella_isolata(tmp_path, monkeypatch, con_pausa=True)
    chiavi = [c.chiave for c in cond]
    assert "export mancante" not in chiavi
    assert "manutenzione" not in chiavi   # il giro notturno non partito, soppresso
    info = [c for c in cond if c.chiave == "catena in pausa"]
    assert len(info) == 1 and info[0].gravita == "info"
    assert "2026-12-14" in info[0].dettaglio or "fino al" in info[0].dettaglio


def test_sentinella_senza_pausa_le_condizioni_tornano(tmp_path, monkeypatch):
    cond = _sentinella_isolata(tmp_path, monkeypatch, con_pausa=False)
    chiavi = [c.chiave for c in cond]
    assert "export mancante" in chiavi          # critica: niente export del 13/12
    assert "manutenzione" in chiavi             # avviso: giro non partito da 40h
    assert "catena in pausa" not in chiavi
