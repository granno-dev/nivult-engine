#!/usr/bin/env bash
# export-giornaliero.sh — la catena cron delle 05:45 UTC:
#   attendi tech-sync -> export (attive+aziende+scadute) -> rebuild del
#   DuckDB clienti -> riscaldamento API in background (deploy/riscalda-api.sh).
#
# NASCE DAL GUASTO DEL 9/12/2026: con la catena scritta in riga cron,
#   PW=... ATS_DATABASE_URL=... attendi-tech-sync.sh ... && esporta && ...
# le assegnazioni-prefisso valevano SOLO per il primo comando (attendi):
# l'export e' caduto sul DSN di default senza password di esporta.py
# (fe_sendauth: no password supplied) e l'API clienti ha servito dati di
# ieri. Qui l'ambiente si ESPORTA una volta sola ed e' visibile a tutti
# gli anelli della catena.
#
# Comandi, limiti sotto-limite.sh e redirect: IDENTICI alla riga cron
# funzionante (confronta `git show 2eb05cf^:deploy/cron.sh` per l'export
# standalone, `git show c271a62 -- deploy/cron.sh` per attendi-tech-sync
# e /root/crontab.pre-ops1-20261208-2310.bak per la tabella reale).
# L'unica differenza e' che `AGG_*`/`API_CLIENTI_DB` arrivano anche a
# attendi/esporta, che non le leggono: esporta.py legge solo ATS_DATABASE_URL
# e NIVULT_EXPORT_*, aggiorna.py solo API_CLIENTI_DB e AGG_*.
#
# Hook per i test (stesso pattern di NIVULT_TECH_SYNC_LOCK):
#   NIVULT_ENGINE           radice del repo (default /opt/nivult/engine)
#   NIVULT_LOG_EXPORTA      log di attendi+esporta (default /var/log/nivult-esporta.log)
#   NIVULT_LOG_API_CLIENTI  log del builder (default /var/log/nivult-api-clienti.log)
#   NIVULT_EXPORT_WORKERS_FILE  file operativo dei worker (default /opt/nivult/export-workers)
#
# La guardia di banco e' scripts/test_export_giornaliero.py.
#
# SALTO EXPORT (17/12/2026): oltre alla pausa catena (che ferma anche la
# raccolta notturna), /opt/nivult/export-salta elenca i giorni UTC in cui
# saltare SOLO l'export, decidendo quel mattino — massimo 2 di fila, tetto
# sull'ultimo manifest pubblicato. Vedi deploy/export-salta.sh.
set -uo pipefail

ENGINE="${NIVULT_ENGINE:-/opt/nivult/engine}"
LOG_EXPORTA="${NIVULT_LOG_EXPORTA:-/var/log/nivult-esporta.log}"
LOG_API_CLIENTI="${NIVULT_LOG_API_CLIENTI:-/var/log/nivult-api-clienti.log}"

# PAUSA CATENA (12/12/2026): come ats-nightly.sh — con pausa attiva la catena
# si salta qui, PRIMA di attendi-tech-sync e dell'export, con exit 0.
. "${NIVULT_PAUSA_LIB:-$ENGINE/deploy/pausa-catena.sh}"
if pausa_catena_attiva; then
  printf '%s PAUSA CATENA fino a %s: salto la catena export\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    "$(pausa_catena_iso "$(cat "$PAUSA_CATENA_FILE")")" >> "$LOG_EXPORTA"
  exit 0
fi

# SALTO EXPORT: oggi e' elencato in export-salta (e il tetto dei 2 giorni
# consente il salto) — si esce subito 0, prima di attendi-tech-sync, senza
# toccare la raccolta notturna ne' il campione delle 05:46.
. "${NIVULT_EXPORT_SALTA_LIB:-$ENGINE/deploy/export-salta.sh}"
verdetto=$(export_salta_verdetto); esito_salta=$?
case $esito_salta in
  0)
    printf '%s EXPORT SALTA: %s: salto la catena export\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$verdetto" >> "$LOG_EXPORTA"
    exit 0
    ;;
  2)
    # oggi elencato ma manifest troppo vecchio (o non valutabile): il tetto
    # impone l'export — si prosegue, ma il motivo resta nel log
    printf '%s EXPORT SALTA: %s\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$verdetto" >> "$LOG_EXPORTA"
    ;;
esac

cd "$ENGINE"

PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-)
export PW
export ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats"
export AGG_THREADS=1
export AGG_MEMORIA=4GB
export API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb

# EXPORT PARALLELO (17/12/2026): il numero di worker non si rilascia con il
# codice ma si accende/spegne a caldo dal file operativo /opt/nivult/export-workers
# (una riga con un solo intero 1-4; assente, vuoto o non valido = 1 seriale,
# SEMPRE con riga di log). Il file NON viene creato qui. La variabile la
# esporta solo questa catena: il campione delle 05:46 (riga a parte in
# cron.sh) resta seriale.
EXPORT_WORKERS_FILE="${NIVULT_EXPORT_WORKERS_FILE:-/opt/nivult/export-workers}"
workers_file=$(head -n 1 "$EXPORT_WORKERS_FILE" 2>/dev/null | tr -d '[:space:]')
case $workers_file in
  1|2|3|4)
    export NIVULT_EXPORT_WORKERS=$workers_file
    printf '%s EXPORT WORKERS: %s = %s\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$EXPORT_WORKERS_FILE" \
      "$workers_file" >> "$LOG_EXPORTA"
    ;;
  *)
    export NIVULT_EXPORT_WORKERS=1
    printf '%s EXPORT WORKERS: %s assente/vuoto/non valido (%s): uso 1 (seriale)\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$EXPORT_WORKERS_FILE" \
      "${workers_file:-vuoto}" >> "$LOG_EXPORTA"
    ;;
esac

# attendi-tech-sync esce SEMPRE 0: la catena non si spezza mai per l'attesa.
"$ENGINE/deploy/attendi-tech-sync.sh" 5400 >> "$LOG_EXPORTA" 2>&1 &&
"$ENGINE/deploy/sotto-limite.sh" 8G 400% "$ENGINE/.venv/bin/python" -m nivult.ats.esporta --attive --aziende --scadute --giorni 7 >> "$LOG_EXPORTA" 2>&1 &&
flock -w 7200 /var/run/nivult-api-clienti-aggiorna.lock "$ENGINE/.venv/bin/python" -m nivult.api_clienti.aggiorna >> "$LOG_API_CLIENTI" 2>&1 &&
{ "$ENGINE/deploy/riscalda-api.sh" --background || true; }
