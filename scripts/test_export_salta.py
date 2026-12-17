"""Il salto export deliberato: /opt/nivult/export-salta (date YYYY-MM-DD).

Decisione di Giuseppe (17/12/2026): saltare l'export delle 05:45 nei giorni
senza nulla da pubblicare, al massimo 2 di fila. A differenza della pausa
catena (pausa-catena.sh, che ferma anche la raccolta notturna), qui si salta
SOLO la catena export + builder; la raccolta notturna, il volano e il
campione delle 05:46 girano come al solito.

Regole (deploy/export-salta.sh):
  - il file elenca una o piu' date YYYY-MM-DD UTC; salta SOLO se oggi e'
    elencato; file assente, illeggibile, vuoto o senza date valide = si
    esporta (fail-open, niente riga di log);
  - tetto di 2 giorni: se manifest-ultimo.json risale a piu' di 2 giorni di
    calendario prima di oggi (o non e' valutabile), si esporta COMUNQUE,
    con riga di log — e la sentinella torna a gridare «export mancante»;
  - export-giornaliero.sh e rete-aggiorna.sh escono subito 0 con una riga
    «EXPORT SALTA: ...»; la sentinella sostituisce «export mancante»
    (critica) con un'info «export saltato».

Senza DB: gli script girano in una sandbox di stub, la sentinella con _db()
che rifiuta di connettersi e _export_del_giorno fissato a None.
"""
import json
import os
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from nivult.ats import sentinella

REPO = Path(__file__).resolve().parent.parent
LIB = REPO / "deploy" / "export-salta.sh"
SCRIPT_EXPORTA = REPO / "deploy" / "export-giornaliero.sh"
SCRIPT_RETE = REPO / "deploy" / "rete-aggiorna.sh"

OGGI = date.today()
IERI = (OGGI - timedelta(days=1)).isoformat()
OGGI_ISO = OGGI.isoformat()
DUE_GIORNI_FA = (OGGI - timedelta(days=2)).isoformat()
TRE_GIORNI_FA = (OGGI - timedelta(days=3)).isoformat()
DOMANI = (OGGI + timedelta(days=1)).isoformat()

# ── guardia bash ──────────────────────────────────────────────────────

def _verdetto(salta_file, exports_dir) -> tuple[int, str]:
    env = dict(os.environ, NIVULT_EXPORT_SALTA_FILE=str(salta_file),
               NIVULT_EXPORT_DIR=str(exports_dir))
    proc = subprocess.run(["bash", "-c", '. "$1"; export_salta_verdetto',
                           "x", str(LIB)], env=env, check=False,
                          capture_output=True, text=True, timeout=30)
    return proc.returncode, proc.stdout.strip()


def _manifest(exports_dir, data) -> None:
    exports_dir.mkdir(parents=True, exist_ok=True)
    # indent=1: e' la forma che scrive esporta.py; la guardia legge la chiave
    # top-level solo in questa forma (altrimenti «non valutabile» -> si esporta)
    (exports_dir / "manifest-ultimo.json").write_text(json.dumps({"date": data}, indent=1))


@pytest.mark.parametrize("contenuto", [
    OGGI_ISO, f"  {OGGI_ISO}  ", f"# commento\n{OGGI_ISO}\n",
    f"{IERI}\n{OGGI_ISO}\n{DOMANI}\n", f"{OGGI_ISO} # oggi, si salta\n",
])
def test_oggi_elencato_e_manifest_recente_salta(tmp_path, contenuto):
    salta = tmp_path / "export-salta"
    salta.write_text(contenuto)
    for manifest in (OGGI_ISO, IERI, DUE_GIORNI_FA, DOMANI):
        exports = tmp_path / "exports"
        _manifest(exports, manifest)
        rc, motivo = _verdetto(salta, exports)
        assert rc == 0, f"manifest {manifest}: {motivo}"
        assert "salto" in motivo and OGGI_ISO in motivo


def test_manifest_futuro_salta(tmp_path):
    salta = tmp_path / "export-salta"
    salta.write_text(OGGI_ISO)
    exports = tmp_path / "exports"
    _manifest(exports, DOMANI)
    assert _verdetto(salta, exports)[0] == 0


@pytest.mark.parametrize("contenuto", [None, "", "   \n\n", "spazzatura",
                                       "2026-13-40\n2026-12-17b\n", IERI,
                                       f"{IERI}\n{DOMANI}\n", OGGI.strftime("%d/%m/%Y")])
def test_file_assente_vuoto_malformato_o_data_non_elencata_si_esporta(tmp_path, contenuto):
    salta = tmp_path / "export-salta"
    if contenuto is not None:
        salta.write_text(contenuto)
    exports = tmp_path / "exports"
    _manifest(exports, OGGI_ISO)
    rc, motivo = _verdetto(salta, exports)
    assert rc == 1 and motivo == ""


def test_file_illeggibile_si_esporta(tmp_path):
    salta = tmp_path / "export-salta"       # una directory: cat fallisce
    salta.mkdir()
    exports = tmp_path / "exports"
    _manifest(exports, OGGI_ISO)
    rc, motivo = _verdetto(salta, exports)
    assert rc == 1 and motivo == ""


@pytest.mark.parametrize("manifest", [TRE_GIORNI_FA, "spazzatura", None])
def test_tetto_due_giorni_o_manifest_non_valutabile_si_esporta_con_log(tmp_path, manifest):
    salta = tmp_path / "export-salta"
    salta.write_text(OGGI_ISO)
    exports = tmp_path / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    if manifest is None:
        pass                                     # manifest assente
    else:
        (exports / "manifest-ultimo.json").write_text(
            json.dumps({"date": manifest}, indent=1))
    rc, motivo = _verdetto(salta, exports)
    assert rc == 2
    assert "si esporta" in motivo and OGGI_ISO in motivo


def test_il_manifest_non_indentato_non_e_valutabile(tmp_path):
    salta = tmp_path / "export-salta"
    salta.write_text(OGGI_ISO)
    exports = tmp_path / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    (exports / "manifest-ultimo.json").write_text(json.dumps({"date": OGGI_ISO}))
    rc, _ = _verdetto(salta, exports)
    assert rc == 2   # data giusta ma forma non riconosciuta: si esporta

# ── i due script: nel giorno saltato escono subito 0 senza toccare niente ──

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
    (engine / "deploy").mkdir(parents=True, exist_ok=True)
    (engine / "deploy" / "pausa-catena.sh").write_text(
        (REPO / "deploy" / "pausa-catena.sh").read_text())
    (engine / "deploy" / "export-salta.sh").write_text(LIB.read_text())
    pgrep = tmp_path / "bin" / "pgrep"
    pgrep.write_text(_PGREP_STUB)
    pgrep.chmod(0o755)
    log_exporta.parent.mkdir(parents=True, exist_ok=True)
    log_exporta.touch()
    log_clienti.touch()
    exports = tmp_path / "exports"
    _manifest(exports, OGGI_ISO)
    return engine, log_exporta, log_clienti, exports


def _env(tmp_path, engine, log_exporta=None, log_clienti=None):
    env = dict(os.environ, NIVULT_ENGINE=str(engine),
               NIVULT_EXPORT_DIR=str(tmp_path / "exports"),
               NIVULT_EXPORT_SALTA_FILE=str(tmp_path / "export-salta"),
               PATH=f"{tmp_path / 'bin'}:{os.environ.get('PATH', '')}")
    if log_exporta is not None:
        env["NIVULT_LOG_EXPORTA"] = str(log_exporta)
    if log_clienti is not None:
        env["NIVULT_LOG_API_CLIENTI"] = str(log_clienti)
    return env


def test_catena_saltata_esce_subito_senza_partire(tmp_path):
    engine, log_exporta, log_clienti, _ = _sandbox(tmp_path)
    (tmp_path / "export-salta").write_text(OGGI_ISO)
    proc = subprocess.run(["bash", str(SCRIPT_EXPORTA)], check=False,
                          env=_env(tmp_path, engine, log_exporta, log_clienti),
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    log = log_exporta.read_text()
    assert "EXPORT SALTA" in log and "salto la catena export" in log
    assert "STUB" not in log + log_clienti.read_text()


def test_rete_saltata_esce_subito_senza_costruire_neppure_con_catena_chiusa(tmp_path):
    engine, _, log_clienti, _ = _sandbox(tmp_path)
    (tmp_path / "export-salta").write_text(OGGI_ISO)
    proc = subprocess.run(["bash", str(SCRIPT_RETE)], check=False,
                          env=_env(tmp_path, engine, log_clienti=log_clienti),
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    log = log_clienti.read_text()
    assert "EXPORT SALTA" in log and "salto il giro della rete" in log
    assert "STUB nivult.api_clienti.aggiorna" not in log


def test_rete_saltata_vince_sulla_guardia_pgrep_della_catena(tmp_path):
    # il verdetto e' PRIMA del pgrep: anche se la catena (saltata) risultasse
    # «in corso» per il pgrep, la rete non deve aspettere a vuoto
    engine, _, log_clienti, _ = _sandbox(tmp_path)
    (tmp_path / "export-salta").write_text(OGGI_ISO)
    env = _env(tmp_path, engine, log_clienti=log_clienti)
    env["STUB_PGREP_CATENA"] = "1"
    proc = subprocess.run(["bash", str(SCRIPT_RETE)], check=False, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    log = log_clienti.read_text()
    assert "EXPORT SALTA" in log
    assert "catena export ancora in corso" not in log
    assert "STUB nivult.api_clienti.aggiorna" not in log


@pytest.mark.parametrize("manifest", [TRE_GIORNI_FA, None])
def test_tetto_superato_la_catena_procede_con_log(tmp_path, manifest):
    engine, log_exporta, log_clienti, exports = _sandbox(tmp_path)
    (tmp_path / "export-salta").write_text(f"{OGGI_ISO}\n{DOMANI}\n")
    if manifest is None:
        (exports / "manifest-ultimo.json").unlink()
    else:
        _manifest(exports, manifest)
    proc = subprocess.run(["bash", str(SCRIPT_EXPORTA)], check=False,
                          env=_env(tmp_path, engine, log_exporta, log_clienti),
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    log = log_exporta.read_text()
    assert "EXPORT SALTA" in log and "si esporta" in log
    assert "STUB attendi-tech-sync" in log and "STUB nivult.ats.esporta" in log


def test_tetto_superato_la_rete_costruisce_come_prima(tmp_path):
    engine, _, log_clienti, exports = _sandbox(tmp_path)
    (tmp_path / "export-salta").write_text(OGGI_ISO)
    _manifest(exports, TRE_GIORNI_FA)
    proc = subprocess.run(["bash", str(SCRIPT_RETE)], check=False,
                          env=_env(tmp_path, engine, log_clienti=log_clienti),
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    log = log_clienti.read_text()
    assert "EXPORT SALTA" in log and "si esporta" in log
    assert "STUB nivult.api_clienti.aggiorna" in log


def test_giorno_non_elencato_giornata_normale(tmp_path):
    engine, log_exporta, log_clienti, _ = _sandbox(tmp_path)
    (tmp_path / "export-salta").write_text(IERI)
    proc = subprocess.run(["bash", str(SCRIPT_EXPORTA)], check=False,
                          env=_env(tmp_path, engine, log_exporta, log_clienti),
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    log = log_exporta.read_text()
    assert "STUB attendi-tech-sync" in log and "STUB nivult.ats.esporta" in log
    assert "EXPORT SALTA" not in log

# ── sentinella ────────────────────────────────────────────────────────

def _salta(percorso_salta: Path, exports: Path, oggi: str,
           contenuto: str, manifest: str | None) -> bool:
    percorso_salta.write_text(contenuto)
    if manifest is None:
        exports.mkdir(parents=True, exist_ok=True)
    else:
        _manifest(exports, manifest)
    return sentinella._export_salta_oggi(oggi, str(percorso_salta), exports)


def test_sentinella_oggi_elencato_e_tetto_rispettato(tmp_path):
    salta, exports = tmp_path / "export-salta", tmp_path / "exports"
    assert _salta(salta, exports, OGGI_ISO, OGGI_ISO, OGGI_ISO) is True
    assert _salta(salta, exports, OGGI_ISO, f"{OGGI_ISO}\n", DUE_GIORNI_FA) is True


def test_sentinella_dopo_il_tetto_l_allarme_deve_tornare(tmp_path):
    salta, exports = tmp_path / "export-salta", tmp_path / "exports"
    # oggi elencato ma manifest di 3 giorni fa (3 salti di fila): si esporta
    assert _salta(salta, exports, OGGI_ISO, OGGI_ISO, TRE_GIORNI_FA) is False
    # idem con manifest assente o illeggibile
    assert _salta(salta, exports, OGGI_ISO, OGGI_ISO, None) is False
    (exports / "manifest-ultimo.json").write_text("spazzatura")
    assert sentinella._export_salta_oggi(OGGI_ISO, str(salta), exports) is False


def test_sentinella_fail_open(tmp_path):
    salta, exports = tmp_path / "export-salta", tmp_path / "exports"
    _manifest(exports, OGGI_ISO)
    assert sentinella._export_salta_oggi(OGGI_ISO, str(tmp_path / "mai-esistito"),
                                         exports) is False
    assert _salta(salta, exports, OGGI_ISO, "", OGGI_ISO) is False
    assert _salta(salta, exports, OGGI_ISO, "spazzatura", OGGI_ISO) is False
    assert _salta(salta, exports, OGGI_ISO, IERI, OGGI_ISO) is False
    assert _salta(salta, exports, OGGI_ISO, "2026-13-40", OGGI_ISO) is False


class _DtFissa(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 13, 9, 0, 0)


def _sentinella_isolata(tmp_path, monkeypatch, salta_attivo: bool) -> list:
    """_controlli() senza DB: si asserisce solo sulle chiavi del salto."""
    monkeypatch.setattr(sentinella, "_db",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no db")))
    monkeypatch.setattr(sentinella, "_env", dict)
    monkeypatch.setattr(sentinella, "_export_del_giorno", lambda *a, **k: None)
    monkeypatch.setattr(sentinella, "subprocess", SimpleNamespace(
        run=lambda *a, **k: SimpleNamespace(stdout="", stderr="")))
    monkeypatch.setattr("datetime.datetime", _DtFissa)
    monkeypatch.setattr(sentinella, "_export_salta_oggi",
                        lambda *a, **k: salta_attivo)
    return sentinella._controlli()


def test_sentinella_giorno_saltato_niente_export_mancante(tmp_path, monkeypatch):
    cond = _sentinella_isolata(tmp_path, monkeypatch, salta_attivo=True)
    chiavi = [c.chiave for c in cond]
    assert "export mancante" not in chiavi
    info = [c for c in cond if c.chiave == "export saltato"]
    assert len(info) == 1 and info[0].gravita == "info"


def test_sentinella_dopo_il_tetto_export_mancante_torna(tmp_path, monkeypatch):
    cond = _sentinella_isolata(tmp_path, monkeypatch, salta_attivo=False)
    assert "export mancante" in [c.chiave for c in cond]
    assert "export saltato" not in [c.chiave for c in cond]
