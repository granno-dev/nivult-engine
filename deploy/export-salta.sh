#!/usr/bin/env bash
# Guardia condivisa del SALTO EXPORT (17/12/2026): si source all'inizio di
# export-giornaliero.sh e rete-aggiorna.sh. Il file /opt/nivult/export-salta
# contiene una o piu' date YYYY-MM-DD (una per riga, # commenta il resto):
# se la data di oggi UTC e' elencata, la catena dell'export si salta con
# una riga di log ed exit 0. La raccolta notturna, il volano e il campione
# delle 05:46 NON si toccano — a differenza di pausa-catena.sh, che ferma
# tutta la catena notturna+export.
#
# Tetto di 2 giorni: se la data del manifest-ultimo.json pubblicato risale
# a piu' di 2 giorni di calendario prima di oggi (o il manifest non e'
# valutabile), si esporta COMUNQUE, ignorando il file.
#
# File assente, illeggibile, vuoto o senza alcuna data valida = si esporta
# (fail-open verso il giro regolare, come pausa-catena.sh).
#
#   export_salta_verdetto
#     rc 0 + motivo su stdout  -> oggi elencato e tetto rispettato: SI SALTA
#     rc 1, stdout vuoto       -> si esporta (file assente/vuoto/malformato
#                                 o oggi non elencato): nessuna riga di log
#     rc 2 + motivo su stdout  -> oggi elencato ma il tetto lo vieta:
#                                 si esporta comunque, IL MOTIVO VA LOGGATO
#
# Hook per i test (stesso pattern di PAUSA_CATENA_FILE):
#   NIVULT_EXPORT_SALTA_FILE  percorso del file-date (default /opt/nivult/export-salta)
#   NIVULT_EXPORT_DIR         cartella degli export col manifest (default /opt/nivult/exports)

EXPORT_SALTA_FILE="${NIVULT_EXPORT_SALTA_FILE:-/opt/nivult/export-salta}"
EXPORT_SALTA_EXPORTS="${NIVULT_EXPORT_DIR:-/opt/nivult/exports}"

# YYYY-MM-DD reale del calendario: il round-trip con date respinge mesi e
# giorni impossibili (2026-13-40) che il solo pattern lascerebbe passare
_export_salta_data_valida() {
  case "$1" in
    [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
    *) return 1 ;;
  esac
  [ "$(date -u -d "$1" +%Y-%m-%d 2>/dev/null)" = "$1" ]
}

export_salta_verdetto() {
  local oggi righe trovata="" linea data
  oggi=$(date -u +%Y-%m-%d)
  righe=$(cat "$EXPORT_SALTA_FILE" 2>/dev/null) || return 1
  [ -n "$righe" ] || return 1
  while IFS= read -r linea; do
    data=${linea%%#*}                        # un # commenta il resto della riga
    data=${data#"${data%%[![:space:]]*}"}   # trim sinistro
    data=${data%"${data##*[![:space:]]}"}   # trim destro
    [ -n "$data" ] || continue
    _export_salta_data_valida "$data" || continue
    [ "$data" = "$oggi" ] && trovata=1
  done <<< "$righe"
  [ -n "$trovata" ] || return 1

  # Tetto: salta solo se l'ultimo manifest pubblicato ha al massimo 2 giorni
  # di calendario (oggi - manifest <= 2). La data si legge dalla chiave
  # top-level "date": esporta.py scrive il manifest indentato e la chiave
  # e' la prima — un manifest non indentato o senza la chiave non e'
  # valutabile, e allora si esporta (la freschezza del prodotto prima del
  # risparmio).
  local manifest manifest_data distanza
  manifest=$EXPORT_SALTA_EXPORTS/manifest-ultimo.json
  manifest_data=$(sed -n 's/^ "date": "\([0-9][0-9-]*\)".*/\1/p' \
                  "$manifest" 2>/dev/null | head -n 1)
  if ! _export_salta_data_valida "$manifest_data"; then
    printf 'oggi %s elencato ma manifest %s non valutabile: si esporta' \
      "$oggi" "$manifest"
    return 2
  fi
  distanza=$(( ( $(date -u -d "$oggi" +%s) - $(date -u -d "$manifest_data" +%s) ) / 86400 ))
  if [ "$distanza" -gt 2 ]; then
    printf 'oggi %s elencato ma tetto 2 giorni (manifest del %s): si esporta' \
      "$oggi" "$manifest_data"
    return 2
  fi
  printf 'oggi %s elencato (manifest del %s): salto' "$oggi" "$manifest_data"
  return 0
}
