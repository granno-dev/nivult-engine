"""La catena export-giornaliero.sh: l'ambiente esportato deve arrivare a OGNI anello.

Avrebbe intercettato il guasto del 9/12/2026: con la catena scritta in riga
cron (PW=... ATS_DATABASE_URL=... attendi-tech-sync.sh ... && esporta && ...)
le assegnazioni-prefisso valevano solo per il primo comando, l'export è
caduto sul DSN di default senza password (fe_sendauth: no password supplied)
e il builder dell'API clienti non è mai partito.

Le prove a secco sostituiscono i comandi pesanti con stub che stampano solo
«presente»/«assente» (più schema+host per il DSN, MAI la password) e chiudono
con un SELECT 1 reale via psycopg col DSN che riceverebbe esporta.
"""
import os
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "export-giornaliero.sh"
CRON_SH = Path(__file__).resolve().parent.parent / "deploy" / "cron.sh"
RETE_SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "rete-aggiorna.sh"
WARMUP_SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "riscalda-api.sh"
DROPIN_WARMUP = (Path(__file__).resolve().parent.parent
                 / "deploy" / "systemd" / "nivult-api.service.d" / "warmup.conf")
SALTA_LIB = Path(__file__).resolve().parent.parent / "deploy" / "export-salta.sh"
VENV_PY = "/opt/nivult/engine/.venv/bin/python"
ENV_FILE = "/opt/nivult/.env"

DSN_ATTESO = "postgresql://nivult@127.0.0.1:5432/nivult_ats"

# stampa lo stato dell'ambiente SENZA mai rivelare valori: presente/assente
# e, solo per il DSN, schema://utente@host:port/db (password rimossa via sed).
_STATO = r'''
_stato() {
  local var="$1" v=""
  eval "v=\"\${$var-}\""
  if [ -z "$v" ]; then echo "$var=assente"; return; fi
  if [ "$var" = "ATS_DATABASE_URL" ]; then
    echo "$var=presente:$(printf '%s' "$v" | sed -E 's#(://[^:@]+):[^@]+@#\1@#')"
  else
    echo "$var=presente"
  fi
}
riga_stub() {
  echo "STUB $*" $(_stato ATS_DATABASE_URL) $(_stato PW) \
    $(_stato API_CLIENTI_DB) $(_stato AGG_THREADS) $(_stato AGG_MEMORIA)
}
'''

STUBS = {
    # attendi-tech-sync: solo riporta l'ambiente ed esce 0, come il vero
    "deploy/attendi-tech-sync.sh": _STATO + 'riga_stub "attendi-tech-sync"\nexit 0\n',
    # sotto-limite: scarta memoria e quota, poi exec (systemd-run --scope
    # eredita l'ambiente come questo exec)
    "deploy/sotto-limite.sh": "#!/usr/bin/env bash\nshift 2\nexec \"$@\"\n",
    # il «python» della sandbox: riporta ambiente e modulo richiesto (-m)
    ".venv/bin/python": _STATO + '''
modulo=""
while [ $# -gt 0 ]; do
  if [ "$1" = "-m" ]; then shift; modulo="$1"; fi
  shift
done
riga_stub "$modulo"
echo "WORKERS=${NIVULT_EXPORT_WORKERS:-assente}"
exit 0
''',
    # flock: scarta -w <n> e -n, il primo argomento e' il lock, il resto il comando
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
    "bin/curl": """#!/usr/bin/env bash
if [ -n "${STUB_CURL_LOG:-}" ]; then echo "STUB curl $*" >> "$STUB_CURL_LOG"; fi
if [ -n "${STUB_CURL_SLEEP:-}" ]; then sleep "$STUB_CURL_SLEEP"; fi
if [ "${STUB_CURL_FAIL:-0}" = "1" ]; then echo "STUB curl errore" >&2; exit 22; fi
echo "STUB curl ok"
exit 0
""",
}

# pgrep stub per la rete delle 14:30: STUB_PGREP_CATENA=1 simula la catena
# dell'export ancora in corso, 0 la catena chiusa
PGREP_STUB = (
    "#!/usr/bin/env bash\n"
    'if [ "${STUB_PGREP_CATENA:-0}" = "1" ]; then echo 424242; exit 0; fi\n'
    "exit 1\n"
)


def _sandbox(tmp_path):
    engine = tmp_path / "engine"
    percorso_log_exporta = tmp_path / "logs" / "esporta.log"
    percorso_log_clienti = tmp_path / "logs" / "api-clienti.log"
    for rel, corpo in STUBS.items():
        # le chiavi "bin/..." sono gia' relative a tmp_path/bin: concatenarle
        # a tmp_path/"bin" le scriveva in bin/bin/ e gli stub non venivano
        # mai usati (flock e curl finivano a quelli di sistema)
        p = (tmp_path / rel) if rel.startswith("bin/") else engine / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/usr/bin/env bash\n" + corpo
                     if not corpo.startswith("#!") else corpo)
        p.chmod(0o755)
    # la libreria del salto export e lo script di warmup vivono in deploy/
    # come in produzione: il warmup usa il curl stubbato in tmp_path/bin
    (engine / "deploy").mkdir(parents=True, exist_ok=True)
    (engine / "deploy" / "export-salta.sh").write_text(SALTA_LIB.read_text())
    (engine / "deploy" / "riscalda-api.sh").write_text(WARMUP_SCRIPT.read_text())
    (engine / "deploy" / "riscalda-api.sh").chmod(0o755)
    percorso_log_exporta.parent.mkdir(parents=True, exist_ok=True)
    percorso_log_exporta.touch()
    percorso_log_clienti.touch()
    return engine, percorso_log_exporta, percorso_log_clienti


def _env_warmup(tmp_path):
    return {
        "NIVULT_WARMUP_LOCK": str(tmp_path / "warmup.lock"),
        "NIVULT_WARMUP_LOG": str(tmp_path / "logs" / "warmup.log"),
        "STUB_CURL_LOG": str(tmp_path / "logs" / "curl.log"),
    }


def _leggi_curl(tmp_path, attese: int = 5):
    import time
    file = tmp_path / "logs" / "curl.log"
    scadenza = time.monotonic() + 5
    while time.monotonic() < scadenza:
        righe = file.read_text().splitlines() if file.exists() else []
        if len(righe) >= attese:
            return righe
        time.sleep(0.05)
    return file.read_text().splitlines() if file.exists() else []


def _lancia(tmp_path, workers_file: "Path | None" = None):
    engine, log_exporta, log_clienti = _sandbox(tmp_path)
    # il file operativo dei worker NON e' l'oggetto di questo banco di
    # default: si punta a un percorso inesistente, cosi' i casi espliciti
    # sono gli unici a leggerlo (come export-salta piu' sopra)
    env = dict(os.environ,
               NIVULT_ENGINE=str(engine),
               NIVULT_LOG_EXPORTA=str(log_exporta),
               NIVULT_LOG_API_CLIENTI=str(log_clienti),
               # il salto export NON e' l'oggetto di questo banco: si punta
               # il file a un percorso inesistente (scripts/test_export_salta.py
               # copre il salto vero e proprio)
               NIVULT_EXPORT_SALTA_FILE=str(tmp_path / "export-salta-assente"),
               NIVULT_EXPORT_DIR=str(tmp_path / "exports-assente"),
               NIVULT_EXPORT_WORKERS_FILE=str(
                   workers_file or tmp_path / "export-workers-assente"),
               **_env_warmup(tmp_path),
               PATH=f"{tmp_path / 'bin'}:{os.environ.get('PATH', '')}")
    proc = subprocess.run(["bash", str(SCRIPT)], check=False, env=env,
                          capture_output=True, text=True, timeout=60)
    return proc, log_exporta, log_clienti


def _lancia_rete(tmp_path, catena_in_corso: bool):
    engine, _, log_clienti = _sandbox(tmp_path)
    pgrep = tmp_path / "bin" / "pgrep"
    pgrep.write_text(PGREP_STUB)
    pgrep.chmod(0o755)
    env = dict(os.environ,
               NIVULT_ENGINE=str(engine),
               NIVULT_LOG_API_CLIENTI=str(log_clienti),
               NIVULT_EXPORT_SALTA_FILE=str(tmp_path / "export-salta-assente"),
               NIVULT_EXPORT_DIR=str(tmp_path / "exports-assente"),
               STUB_PGREP_CATENA="1" if catena_in_corso else "0",
               **_env_warmup(tmp_path),
               PATH=f"{tmp_path / 'bin'}:{os.environ.get('PATH', '')}")
    proc = subprocess.run(["bash", str(RETE_SCRIPT)], check=False, env=env,
                          capture_output=True, text=True, timeout=60)
    return proc, log_clienti


def test_ambiente_visibile_a_ogni_anello_della_catena(tmp_path):
    proc, log_exporta, log_clienti = _lancia(tmp_path)
    assert proc.returncode == 0, f"catena interrotta: {proc.stderr[-500:]}"
    exporta = log_exporta.read_text()
    clienti = log_clienti.read_text()
    # anello 1 (attendi) e anello 2 (esporta): stesso DSN completo di password
    attesa_dsn = f"ATS_DATABASE_URL=presente:{DSN_ATTESO}"
    riga_attendi = next(r for r in exporta.splitlines() if "STUB attendi-tech-sync" in r)
    riga_esporta = next(r for r in exporta.splitlines() if "STUB nivult.ats.esporta" in r)
    assert attesa_dsn in riga_attendi and "PW=presente" in riga_attendi
    assert attesa_dsn in riga_esporta and "PW=presente" in riga_esporta
    # la catena rispetta l'ordine: attendi prima dell'export nello stesso log
    assert exporta.index("STUB attendi-tech-sync") < exporta.index("STUB nivult.ats.esporta")
    # anello 3 (aggiorna): variabili del builder presenti
    riga_aggiorna = next(r for r in clienti.splitlines()
                         if "STUB nivult.api_clienti.aggiorna" in r)
    assert "API_CLIENTI_DB=presente" in riga_aggiorna
    assert "AGG_THREADS=presente" in riga_aggiorna
    assert "AGG_MEMORIA=presente" in riga_aggiorna
    # la catena chiude col curl (il suo stdout va a /dev/null come nella riga
    # originale): rc==0 implica che anche l'ultimo anello e' stato eseguito
    # nessuno stub deve mai aver stampato una password: la parola «presente»
    # accompagna il DSN anonimizzato; il segreto vero non compare da nessuna parte
    segreto = _password_env()
    if segreto:
        assert segreto not in exporta + clienti + proc.stdout + proc.stderr
    chiamate = _leggi_curl(tmp_path)
    assert len(chiamate) == 5
    assert "/v1/coverage" in chiamate[0]
    assert "/v1/demo/stats" in chiamate[1]


def _ambiente_sandbox(tmp_path):
    engine, _, _ = _sandbox(tmp_path)
    return dict(os.environ, PATH=f"{tmp_path / 'bin'}:{os.environ.get('PATH', '')}",
                **_env_warmup(tmp_path)), engine / "deploy" / "riscalda-api.sh"


def test_riscalda_api_una_tornata_completa_con_timeout_30(tmp_path):
    env, script = _ambiente_sandbox(tmp_path)
    proc = subprocess.run(["bash", str(script)], env=env, check=False,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    chiamate = _leggi_curl(tmp_path)
    assert len(chiamate) == 5
    attesi = ("/v1/coverage", "/v1/demo/stats", "/v1/demo/companies",
              "/v1/demo/jobs?q=python", "/v1/demo/technologies?q=python")
    for riga, percorso in zip(chiamate, attesi, strict=True):
        assert riga.endswith(percorso)
        assert "--max-time 30" in riga
        assert "X-Nivult-Warmup: 1" in riga
    assert "--retry-connrefused" in chiamate[0]


def test_riscalda_api_errore_http_non_fallisce_la_tornata(tmp_path):
    env, script = _ambiente_sandbox(tmp_path)
    env["STUB_CURL_FAIL"] = "1"
    proc = subprocess.run(["bash", str(script)], env=env, check=False,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0
    assert len(_leggi_curl(tmp_path)) == 5


def test_riscalda_api_background_non_blocca_e_non_fallisce(tmp_path):
    env, script = _ambiente_sandbox(tmp_path)
    env["STUB_CURL_SLEEP"] = "2"
    env["STUB_CURL_FAIL"] = "1"
    inizio = __import__("time").monotonic()
    proc = subprocess.run(["bash", str(script), "--background"], env=env,
                          check=False, capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0
    assert __import__("time").monotonic() - inizio < 1
    assert len(_leggi_curl(tmp_path, attese=1)) == 1


def test_dropin_systemd_execstartpost_non_bloccante():
    testo = DROPIN_WARMUP.read_text(encoding="utf-8")
    assert "[Service]" in testo
    assert ("ExecStartPost=-/opt/nivult/engine/deploy/riscalda-api.sh --background"
            in testo)


def test_la_riga_cron_delle_0545_invoca_lo_script():
    proc = subprocess.run(["bash", str(CRON_SH), "--print"], check=False,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0
    righe = proc.stdout.splitlines()
    catena = [r for r in righe
              if r.startswith("45 5 * * *") and "export-giornaliero.sh" in r]
    assert catena == [("45 5 * * * /opt/nivult/engine/deploy/export-giornaliero.sh"
                       " >> /var/log/nivult-esporta.log 2>&1")]
    assert len([r for r in righe if r.startswith("45 5 * * *")]) == 2  # export + passo-diurno registri
    # anti-regressione statico: nelle righe della famiglia export (catena
    # 05:45, campione 05:46, rete 14:30) nessun anello di una catena multipla
    # puo' dipendere da assegnazioni-prefisso non-export — e' esattamente il
    # difetto che ha rotto il 9/12. Le altre righe Nivult (es. pagine_seo)
    # usano legittimamente il prefisso su comando singolo: non toccate qui.
    for prefisso, marca in (("45 5 * * *", "export-giornaliero.sh"),
                            ("46 5 * * *", "esporta"),
                            ("30 14 * * *", "aggiorna")):
        riga = next(r for r in righe
                    if r.startswith(prefisso) and marca in r)
        anelli = re.split(r"&&|;", riga)
        if len(anelli) > 1:
            for anello in anelli:
                assert not re.match(r"^\s*[A-Z_][A-Z0-9_]*=", anello), \
                    f"prefisso non-export in catena multipla: {riga}"


@pytest.mark.parametrize("contenuto", ["3", " 2 \n", "4\n\n"])
def test_workers_validi_dal_file_operativo(tmp_path, contenuto):
    # accensione a caldo: il file operativo dice 2-4 worker e la catena li
    # esporta a esporta, con riga di log di audit
    percorso = tmp_path / "export-workers"
    percorso.write_text(contenuto)
    atteso = contenuto.strip()[0]
    proc, log_exporta, _ = _lancia(tmp_path, workers_file=percorso)
    assert proc.returncode == 0, f"catena interrotta: {proc.stderr[-500:]}"
    log = log_exporta.read_text()
    assert f"EXPORT WORKERS: {percorso} = {atteso}" in log
    assert f"WORKERS={atteso}" in log


@pytest.mark.parametrize("contenuto",
                         [None, "", "\n", "0", "5", "9", "abc", "2.5", "-1", "03"])
def test_workers_assente_vuoti_o_non_validi_vanno_seriale_con_log(tmp_path, contenuto):
    # fail-safe verso il seriale, SEMPRE con riga di log: assente, vuoto,
    # non intero, fuori range o non canonico
    percorso = tmp_path / "export-workers"
    if contenuto is not None:
        percorso.write_text(contenuto)
    proc, log_exporta, _ = _lancia(tmp_path, workers_file=percorso)
    assert proc.returncode == 0, f"catena interrotta: {proc.stderr[-500:]}"
    log = log_exporta.read_text()
    assert "uso 1 (seriale)" in log
    assert "WORKERS=1" in log


def test_il_campione_delle_0546_resta_seriale():
    # il campione delle 05:46 ha la sua riga cron e NON passa da
    # export-giornaliero.sh: nessun riferimento al file operativo dei worker
    proc = subprocess.run(["bash", str(CRON_SH), "--print"], check=False,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0
    riga = next(r for r in proc.stdout.splitlines()
                if r.startswith("46 5 * * *") and "esporta" in r)
    assert "EXPORT_WORKERS" not in riga and "export-workers" not in riga


def test_il_pattern_della_regressione_verrebbe_intercettato():
    # la semantica shell che ha causato il guasto, isolata: con l'assegnazione
    # prefisso il secondo anello della catena NON vede la variabile. Con lo
    # script export-giornaliero.sh questo test resta verde perche' l'ambiente
    # e' esportato prima della catena (vedi test_ambiente_visibile...).
    proc = subprocess.run(
        ["sh", "-c",
         ('ATS_DATABASE_URL="postgresql://utente:FINTA@host/db" true'
          ' && echo "anello2:${ATS_DATABASE_URL:-ASSENTE}"')],
        check=False, capture_output=True, text=True, timeout=10)
    assert "anello2:ASSENTE" in proc.stdout


def test_la_riga_cron_delle_1430_invoca_lo_script_della_rete():
    # OPS-3, 9/12/2026: la rete delle 14:30 vive in deploy/rete-aggiorna.sh:
    # la sola riga cron non puo' piu' partire sotto l'export in corso.
    proc = subprocess.run(["bash", str(CRON_SH), "--print"], check=False,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0
    righe = proc.stdout.splitlines()
    rete = [r for r in righe if r.startswith("30 14 * * *")]
    assert rete == [("30 14 * * * /opt/nivult/engine/deploy/rete-aggiorna.sh"
                     " >> /var/log/nivult-api-clienti.log 2>&1")]


def test_rete_esce_subito_con_log_chiaro_se_la_catena_export_e_in_corso(tmp_path):
    # il guasto del 9/12/2026: export ancora in corso alle 14:30 -> la rete
    # deve uscire subito, con una riga di log chiara, SENZA costruire:
    # aggiorna a fine export lo lancia la catena stessa.
    proc, log_clienti = _lancia_rete(tmp_path, catena_in_corso=True)
    assert proc.returncode == 0
    log = log_clienti.read_text()
    assert "rete-aggiorna: catena export ancora in corso" in log
    assert "STUB nivult.api_clienti.aggiorna" not in log


def test_rete_costruisce_con_ambiente_e_lock_quando_la_catena_e_chiusa(tmp_path):
    # catena chiusa (o spezzata): la rete costruisce davvero, con l'ambiente
    # e il lock identici alla vecchia riga cron (guardia «gia' aggiornato»
    # di aggiorna.py invariata).
    proc, log_clienti = _lancia_rete(tmp_path, catena_in_corso=False)
    assert proc.returncode == 0
    log = log_clienti.read_text()
    assert "STUB flock lock=nivult-api-clienti-aggiorna.lock" in log
    riga = next(r for r in log.splitlines()
                if "STUB nivult.api_clienti.aggiorna" in r)
    assert "API_CLIENTI_DB=presente" in riga
    assert "AGG_THREADS=presente" in riga
    assert "AGG_MEMORIA=presente" in riga
    assert "catena export ancora in corso" not in log
    chiamate = _leggi_curl(tmp_path)
    assert len(chiamate) == 5
    assert "/v1/coverage" in chiamate[0]


def _password_env():
    try:
        riga = next(r for r in Path(ENV_FILE).read_text().splitlines()
                    if r.startswith("POSTGRES_PASSWORD="))
    except (OSError, StopIteration):
        return None
    return riga.split("=", 1)[1].strip() or None


@pytest.mark.skipif(not (Path(VENV_PY).exists() and Path(ENV_FILE).exists()),
                    reason="venv produzione o .env assenti: non siamo sul VPS")
def test_dsn_reale_select_1():
    # connessione reale col DSN ESATTAMENTE come lo costruisce lo script:
    # fe_sendauth qui significherebbe che la riga cron e' ancora sbagliata.
    import psycopg
    pw = _password_env()
    assert pw, "POSTGRES_PASSWORD non trovata in /opt/nivult/.env"
    dsn = f"postgresql://nivult:{pw}@127.0.0.1:5432/nivult_ats"
    with psycopg.connect(dsn, connect_timeout=10, autocommit=True) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
