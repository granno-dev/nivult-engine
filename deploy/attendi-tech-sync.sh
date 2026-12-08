#!/usr/bin/env bash
# attendi-tech-sync.sh [secondi_max]
#
# L'export delle 05:45 legge job_technologies a blocchi keyset in
# autocommit (esporta.py, _blocchi_keyset): ogni blocco e' una transazione
# a se' e vede l'ultimo stato committato. Un tech-sync che committa lotti
# mentre l'export legge produce quindi un file a meta' fra due generazioni
# del catalogo — l'8/12/2026 il giro con arretrato ha cancellato 82.785
# righe di job_technologies in 6,5 ore MENTRE l'export leggeva.
#
# Qui si aspetta che il lock del tech-sync (lo stesso file flock della
# riga cron delle 04:30) si liberi, con un tetto: scaduto quello l'export
# procede comunque, ma il warning resta nel log. Esce SEMPRE 0: la catena
# cron non deve mai saltare l'export per colpa dell'attesa.
#
# Uso: attendi-tech-sync.sh [secondi_max=5400]
# Il percorso del lock si puo' sovrascrivere con NIVULT_TECH_SYNC_LOCK
# (serve ai test, che non devono toccare il lock vero).
set -uo pipefail

TETTO="${1:-5400}"
LOCK="${NIVULT_TECH_SYNC_LOCK:-/var/run/nivult-tech-sync.lock}"

if ! [[ "$TETTO" =~ ^[0-9]+$ ]]; then
  echo "attendi-tech-sync: tetto non numerico: '$TETTO'" >&2
  exit 2
fi

inizio=$SECONDS
if flock -w "$TETTO" "$LOCK" -c true; then
  attesa=$((SECONDS - inizio))
  if (( attesa > 2 )); then
    echo "$(date -u +%FT%TZ) attendi-tech-sync: tech-sync finito dopo ${attesa}s di attesa, export via"
  fi
  exit 0
fi

echo "$(date -u +%FT%TZ) attendi-tech-sync: ATTENZIONE tech-sync ancora in corso dopo ${TETTO}s: l'export procede comunque e puo' leggere job_technologies a meta'"
exit 0
