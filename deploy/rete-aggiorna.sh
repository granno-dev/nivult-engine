#!/usr/bin/env bash
# rete-aggiorna.sh — la rete di sicurezza delle 14:30 UTC del builder
# DuckDB clienti (riga cron in deploy/cron.sh): copre il caso in cui la
# catena delle 05:45 (deploy/export-giornaliero.sh) si e' spezzata e il db
# clienti rischierebbe di restare fermo a ieri tutto il giorno.
#
# NASCE DAL GUASTO DEL 9/12/2026: la rete e' partita mentre l'export era
# ancora in corso, ha atteso 60 minuti gli export di oggi, poi ha
# «costruito con quello che c'e'» per un'ora (3,9 GB di RAM e 45 GB di
# temporanei) in piena concorrenza con l'export, finendo con «tabelle che
# diventerebbero vuote — il db live precedente resta». A valle la guardia
# «gia' aggiornato» di aggiorna.py non bastava: qui la rete esce SUBITO,
# con una riga di log, se la catena dell'export e' ancora in corso —
# sara' la catena stessa a lanciare aggiorna a fine export.
#
# Ambiente e lock: IDENTICI alla riga cron che sostituisce (confronta
# `git show 0d372da -- deploy/cron.sh`): AGG_THREADS=1, AGG_MEMORIA=4GB,
# API_CLIENTI_DB e il lock condiviso col recupero manuale. La guardia
# «gia' aggiornato» di aggiorna.py resta com'era: questa e' una seconda
# guardia, a monte, sulla catena intera invece che sul solo lock.
#
# Hook per i test (stesso pattern di export-giornaliero.sh):
#   NIVULT_ENGINE           radice del repo (default /opt/nivult/engine)
#   NIVULT_LOG_API_CLIENTI  log del builder (default /var/log/nivult-api-clienti.log)
#
# La guardia di banco e' scripts/test_export_giornaliero.py.
set -uo pipefail

ENGINE="${NIVULT_ENGINE:-/opt/nivult/engine}"
LOG_API_CLIENTI="${NIVULT_LOG_API_CLIENTI:-/var/log/nivult-api-clienti.log}"

# PAUSA CATENA (12/12/2026): come export-giornaliero.sh — con la pausa attiva
# la rete non costruisce: la catena riparte da sola a pausa scaduta.
. "${NIVULT_PAUSA_LIB:-$ENGINE/deploy/pausa-catena.sh}"
if pausa_catena_attiva; then
  printf '%s PAUSA CATENA fino a %s: salto il giro della rete\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    "$(pausa_catena_iso "$(cat "$PAUSA_CATENA_FILE")")" >> "$LOG_API_CLIENTI"
  exit 0
fi

# SALTO EXPORT (17/12/2026): negli giorni elencati in export-salta la catena
# delle 05:45 non gira e non c'e' niente da costruire — uscire SUBITO evita
# l'attesa a vuoto di aggiorna.py («export di oggi» che non arriveranno mai)
# e la ricostruzione da 50 GB sugli export di ieri. Vedi deploy/export-salta.sh.
. "${NIVULT_EXPORT_SALTA_LIB:-$ENGINE/deploy/export-salta.sh}"
verdetto=$(export_salta_verdetto); esito_salta=$?
case $esito_salta in
  0)
    printf '%s EXPORT SALTA: %s: salto il giro della rete\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$verdetto" >> "$LOG_API_CLIENTI"
    exit 0
    ;;
  2)
    # oggi elencato ma il tetto impone l'export: la catena gira (o e' gia'
    # girata) — si prosegue, il pgrep sotto copre il caso in cui sia ancora
    # in corso e la guardia «gia' aggiornato» copre il resto
    printf '%s EXPORT SALTA: %s\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$verdetto" >> "$LOG_API_CLIENTI"
    ;;
esac

# pgrep -f sullo script della catena copre OGNI anello di questa (attendi
# tech-sync, esporta, aggiorna della catena): finche' uno solo di questi
# vive, la rete non costruisce. Il secondo pgrep copre l'export lanciato
# a mano fuori dalla catena. Nessuno dei due pattern puo' abbinare questo
# script stesso (la sua riga di comando e' «bash rete-aggiorna.sh»).
if pgrep -f "export-giornaliero.sh" >/dev/null 2>&1 \
   || pgrep -f "nivult\.ats\.esporta --attive" >/dev/null 2>&1; then
  printf '%s rete-aggiorna: catena export ancora in corso — salto il giro, la catena lancia aggiorna a fine export\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$LOG_API_CLIENTI"
  exit 0
fi

cd "$ENGINE"

export AGG_THREADS=1
export AGG_MEMORIA=4GB
export API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb

flock -w 7200 /var/run/nivult-api-clienti-aggiorna.lock \
  "$ENGINE/.venv/bin/python" -m nivult.api_clienti.aggiorna >> "$LOG_API_CLIENTI" 2>&1
rc=$?
if [[ $rc -eq 0 ]]; then
  "$ENGINE/deploy/riscalda-api.sh" --background || true
fi
exit $rc
