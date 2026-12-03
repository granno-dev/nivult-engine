#!/usr/bin/env bash
# IL VOLANO CONTINUO — il ciclo di crescita che nei grandi player non dorme.
#
# Prima girava solo di notte; ora ogni ~10 minuti:
#   detector   — dominio azienda -> ATS rilevato (i domini in attesa)
#   vanity     — ATS rilevato -> tenant verificato (solo con offerte vere)
#   expira     — un'offerta non rivista da 3 giorni scade: scadenze oneste
#   potatura   — i tenant 404 escono dal giro (rotazione, lotto piccolo)
#   riscoperta — (ogni ora) i domini dei datori dalle offerte nuove
#
# Ogni passo e' incrementale e idempotente: se non c'e' nulla da fare,
# costa una query. Il notturno resta per i lavori pesanti (wikidata, CC,
# render-detector, dedup) dove la latenza non conta.
set -uo pipefail
BASE=/opt/nivult/engine
PY="$BASE/.venv/bin/python"
POSTGRES_PASSWORD=$(grep -E '^POSTGRES_PASSWORD=' /opt/nivult/.env | head -1 | cut -d= -f2-)
export ATS_DATABASE_URL="postgresql://nivult:${POSTGRES_PASSWORD}@127.0.0.1:5432/nivult_ats"
cd "$BASE"

POTA=(lever greenhouse workable smartrecruiters ashby breezy recruitee jobsoid recruiterbox niceboard personio)

esegui() {
  local nome="$1" rc
  shift
  "$@" 2>&1 | tail -1
  rc=${PIPESTATUS[0]}
  if [ "$rc" -ne 0 ]; then
    printf '%s volano: %s fallito, exit=%s\n' "$(date -Is)" "$nome" "$rc" >&2
  fi
  return 0
}

i=0
while true; do
  # riscoperta ogni ~ora: la scansione del raw costa, i domini nuovi
  # arrivano col ritmo delle offerte nuove
  if [ $((i % 6)) -eq 0 ]; then
    esegui riscoperta "$PY" -m nivult.ats.riscoperta
  fi
  esegui vanity "$PY" -m nivult.ats.risolutore_vanity --limite 250
  # il detector (pending e ripasso) e la scoperta jsonld girano sul N5 (operaio-loop.sh):
  # sono crawling a molti thread, e sul server a 4 vCPU hanno portato il carico a 33
  # NAV (Norvegia): feed di eventi dal cursore; le INACTIVE scadono subito,
  # come chiedono i termini d'uso
  esegui nav "$PY" -m nivult.ats.servizi_pubblici --nav --limite 3000
  # Il rubinetto SmartRecruiters: la vetrina del fornitore mostra sempre le
  # ~96 offerte piu' recenti del mondo con l'identificativo del tenant.
  # Letta ogni giro, enumera nel tempo chi pubblica (07/09/2026).
  esegui smartrecruiters "$PY" scripts/censimento_smartrecruiters.py
  esegui expira "$PY" -m nivult.ats.mantenimento --expira
  pid=${POTA[$((i % ${#POTA[@]}))]}
  esegui "potatura:$pid" "$PY" -m nivult.ats.potatura --piattaforma "$pid" --limite 300
  # il magazzino in tempo reale: nuove e chiuse dall'ultimo giro
  # (legge solo il NOSTRO db: zero richieste esterne, zero rischio ban)
  esegui flusso "$PY" -m nivult.ats.esporta --flusso
  i=$((i + 1))
  sleep 600
done
