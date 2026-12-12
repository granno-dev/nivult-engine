#!/usr/bin/env bash
# Guardia condivisa della PAUSA CATENA (nightly ATS + export): si source
# all'inizio degli script della catena. Il file /opt/nivult/pausa-catena-fino
# contiene un epoch come /opt/nivult/silenzio-fino: fino a quell'ora la
# catena si salta con una riga di log ed exit 0. File assente, illeggibile
# o scaduto = comportamento normale (fail-open verso il giro regolare).
#
# Per disattivare la pausa prima della scadenza: rm /opt/nivult/pausa-catena-fino
# Per prorogarla: scrivere nel file il nuovo epoch di fine.
#
# Hook per i test (stesso pattern di NIVULT_ENGINE):
#   PAUSA_CATENA_FILE  percorso del file-epoch (default /opt/nivult/pausa-catena-fino)

PAUSA_CATENA_FILE="${PAUSA_CATENA_FILE:-/opt/nivult/pausa-catena-fino}"

# esce 0 se la pausa e' attiva (epoch futuro), 1 altrimenti
pausa_catena_attiva() {
  local fino
  fino=$(cat "$PAUSA_CATENA_FILE" 2>/dev/null) || return 1
  case "$fino" in
    ''|*[!0-9.]*) return 1 ;;   # vuoto o non numerico: non e' una pausa
  esac
  [ "$(date +%s)" -lt "${fino%.*}" ]
}

# epoch -> ISO UTC, per la riga di log e per la sentinella
pausa_catena_iso() {
  date -u -d "@${1%.*}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || printf '%s' "$1"
}
