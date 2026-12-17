#!/usr/bin/env bash
# riscalda-api.sh — una sola tornata di richieste locali dopo il riavvio di
# nivult-api (ExecStartPost) o dopo la pubblicazione del DuckDB clienti
# (export-giornaliero.sh e rete-aggiorna.sh).
#
# Paga il costo a freddo (apertura DuckDB, snapshot demo/companies, catalogo
# tecnologie, cache copertura) qui invece che sul primo visitatore o cliente.
# Con --background torna subito (ExecStartPost e catena cron non aspettano) e
# non fallisce mai: ogni richiesta ha timeout 30 s e un errore lascia il
# servizio esattamente come prima. L'header X-Nivult-Warmup: 1 vale solo da
# loopback senza header Cloudflare e salta il solo rate limit demo (v1.py),
# mai crediti o autenticazione.
set -uo pipefail

BASE_URL="${NIVULT_WARMUP_URL:-http://127.0.0.1:8000}"
TIMEOUT="${NIVULT_WARMUP_TIMEOUT:-30}"
RETRY="${NIVULT_WARMUP_RETRY:-60}"
LOCK="${NIVULT_WARMUP_LOCK:-/var/run/nivult-api-warmup.lock}"
LOG="${NIVULT_WARMUP_LOG:-/var/log/nivult-api-warmup.log}"

_tornata() {
  # --retry-connrefused attende che uvicorn apra la porta senza consumare
  # una seconda chiamata: /v1/coverage parte una volta sola.
  curl -fsS -o /dev/null --max-time "$TIMEOUT" \
    --retry "$RETRY" --retry-delay 1 --retry-connrefused \
    -H 'Accept: application/json' -H 'X-Nivult-Warmup: 1' \
    "$BASE_URL/v1/coverage" || true
  for percorso in \
    /v1/demo/stats \
    /v1/demo/companies \
    '/v1/demo/jobs?q=python' \
    '/v1/demo/technologies?q=python'
  do
    curl -fsS -o /dev/null --max-time "$TIMEOUT" \
      -H 'Accept: application/json' -H 'X-Nivult-Warmup: 1' \
      "$BASE_URL$percorso" || true
  done
}

if [[ "${1:-}" == "--background" ]]; then
  # Stdin/stdout/stderr staccati: systemd e cron non restano appesi al pipe.
  (
    exec </dev/null >>"$LOG" 2>&1
    flock -n "$LOCK" bash "$0" || true
  ) &
  exit 0
fi

_tornata
exit 0
