#!/usr/bin/env bash
#
# Giro notturno del sistema ATS autonomo: cresce da solo ogni notte.
#
# 02:30, dopo il giro del motore (01:00) e prima del backup (03:00).
# Lavora su nivult_ats, database SEPARATO dal motore: nessuna
# interferenza con ingestione e digest.
#
# Cosa fa, in ordine:
#   1. SCRAPE — aggiorna le offerte di tutte le aziende registrate
#   2. DETECTOR — analizza i domini nuovi in attesa (batch 3000)
#   3. RENDER DETECTOR — riprova con Playwright le grandi aziende
#      rimaste senza ATS (batch 60: è lento, un browser per volta)
#   4. COMMON CRAWL — 3 piattaforme a rotazione per notte sulle 37:
#      si ripuliscono tutte in ~12 notti senza maltrattare l'indice
#   5. WIKIDATA (solo domenica) — ricarica il censimento con le
#      classi estese: il bacino delle aziende cresce da solo
#
# flock: se il giro precedente dura più di 24 ore, questo non parte.

set -uo pipefail

BASE=/opt/nivult/engine
PY="$BASE/.venv/bin/python"
LOCK=/var/run/nivult-ats-nightly.lock
STATE=/opt/nivult/ats-nightly-state
LOG_DIR=/opt/nivult/engine/logs

# PAUSA CATENA (12/12/2026): se /opt/nivult/pausa-catena-fino contiene un epoch
# futuro, il giro si salta con una riga di log ed exit 0 — il cron delle 02:30
# trova il giro fermato ma regolare. Stesso formato di silenzio-fino; file
# assente, illeggibile o scaduto = giro normale. Vedi deploy/pausa-catena.sh.
. "${NIVULT_PAUSA_LIB:-$BASE/deploy/pausa-catena.sh}"
if pausa_catena_attiva; then
  echo "$(date -Is) PAUSA CATENA fino a $(pausa_catena_iso "$(cat "$PAUSA_CATENA_FILE")"): salto il giro notturno ATS"
  exit 0
fi

mkdir -p "$STATE" "$LOG_DIR"

# le credenziali: solo POSTGRES_PASSWORD, il resto dell'env del motore
# ha righe con spazi (SMTP_FROM='Nivult <digest@…>') che rompono source
POSTGRES_PASSWORD=$(grep -E '^POSTGRES_PASSWORD=' /opt/nivult/.env | head -1 | cut -d= -f2-)
export POSTGRES_PASSWORD
# France Travail: le chiavi ERANO nel .env ma nessuno le leggeva, e con
# `set -u` il solo nominare la variabile piu' sotto uccideva il giro a
# meta' — il 2026-08-31 classificatore e wikidata non sono mai partiti
# per questo. Il :- e' la cintura oltre alle bretelle.
FRANCE_TRAVAIL_CLIENT_ID=$(grep -E '^FRANCE_TRAVAIL_CLIENT_ID=' /opt/nivult/.env | head -1 | cut -d= -f2-)
FRANCE_TRAVAIL_CLIENT_SECRET=$(grep -E '^FRANCE_TRAVAIL_CLIENT_SECRET=' /opt/nivult/.env | head -1 | cut -d= -f2-)
export FRANCE_TRAVAIL_CLIENT_ID FRANCE_TRAVAIL_CLIENT_SECRET

# Il DSN del database ATS: dentro Docker, utente del motore
export ATS_DATABASE_URL="postgresql://nivult:${POSTGRES_PASSWORD}@127.0.0.1:5432/nivult_ats"
export DATABASE_URL="postgresql://nivult:${POSTGRES_PASSWORD}@127.0.0.1:5432/nivult"

exec 9>"$LOCK"
# 26/09/2026: flock -n usciva 0 in silenzio se il giro precedente era
# impuntato — il lavoro restava fermo per giorni e per cron era «andato
# bene». Ora si aspetta fino a 3 ore, poi si esce CON ERRORE (la
# sentinella vede il log) e si scrive perche'.
flock -w 10800 9 || { echo "ATS nightly: giro precedente ancora in corso dopo 3h, esco CON ERRORE"; exit 1; }

cd "$BASE"
echo "=== ATS nightly $(date -Is) ==="
# dove inizia questo giro nel log (append): i FALLITO si contano solo da qui
RIGHE_PRIMA=$(wc -l < "$LOG_DIR/ats-nightly.log" 2>/dev/null || echo 0)

# ── 1. Scrape: aggiorna tutte le aziende registrate ─────────────────
echo "── scrape"
# 03/12/2026: runner generale disattivato, duplica i tre scraper dedicati.
# "$PY" -m nivult.ats.runner --thread 6 --limite 5000 >> "$LOG_DIR/ats-nightly.log" 2>&1 \
#   && echo "   ok" || echo "   FALLITO (vedi log)"

# ── 1b. Scoperta tenant dagli archivi (CC + Wayback, a fette) ───────
echo "── scoperta archivi (solo CC: la Wayback la macina il demone)"
"$PY" -m nivult.ats.scoperta_archivi --solo-cc \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO (vedi log)"

# ── 1c. Riscoperta: i domini dei datori dalle offerte che gia' abbiamo
# (hiringOrganization.url + host vanity). Resa 43% verso un ATS: la
# fonte-semi migliore che esista. Poi il detector li lavora.
echo "── riscoperta domini dalle offerte"
"$PY" -m nivult.ats.riscoperta >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── 2. Detector statico sui domini in attesa ────────────────────────
echo "── detector (batch 3000)"
"$PY" -m nivult.ats.detector --rileva --limite 3000 --thread 20 \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── 3. Render detector sulle grandi senza ATS ──────────────────────
echo "── render detector (60 grandi)"
"$PY" -m nivult.ats.detector --render --limite 60 --dip-minimi 3000 \
  --thread 2 >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── 3b. Risolutore vanity: careers.azienda.com -> tenant ATS reale ─
# Dopo il detector (che rileva la PIATTAFORMA sui domini aziendali),
# apre le career page e ne estrae lo SLUG del tenant, verificato contro
# l'adapter: onboarda i datori che ospitano l'ATS su dominio proprio,
# invisibili alla scoperta a slug di Common Crawl. Solo tenant con
# offerte vere entrano.
echo "── risolutore vanity (batch 800)"
"$PY" -m nivult.ats.risolutore_vanity --limite 800 \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── 4. Common Crawl: 3 piattaforme a rotazione ─────────────────────
echo "── common crawl (rotazione)"
"$PY" - "$STATE" <<'PYEOF' >> "$LOG_DIR/ats-nightly.log" 2>&1
import os, sys
sys.path.insert(0, "/opt/nivult/engine")
import psycopg
from nivult.ats.registry import REGISTRY
from nivult.ats.discovery import cc_scopri_piattaforma, ATS_DSN

# la rotazione sta in un file di stato: 3 piattaforme per notte
state_file = os.path.join(sys.argv[1], "cc-rotazione.txt")
tutte = sorted(p["id"] for p in REGISTRY if p.get("cc_search"))
try:
    pos = int(open(state_file).read().strip())
except (OSError, ValueError):
    pos = 0
selezioni = [tutte[(pos + i) % len(tutte)] for i in range(3)]
print(f"CC rotazione: {selezioni} (posizione {pos}/{len(tutte)})")
for pid in selezioni:
    piattaforma = next(p for p in REGISTRY if p["id"] == pid)
    slugs = cc_scopri_piattaforma(piattaforma, limite=800)
    if slugs:
        with psycopg.connect(ATS_DSN) as conn:
            with conn.cursor() as cur:
                for s in slugs:
                    cur.execute(
                        "INSERT INTO ats_companies (platform_id, slug, "
                        "discovered_from) VALUES (%s, %s, 'common_crawl') "
                        "ON CONFLICT (platform_id, slug) DO NOTHING",
                        (pid, s))
            conn.commit()
    print(f"  {pid}: {len(slugs)} nuove aziende")
# 26/09/2026: lo stato si scrive DOPO il lavoro — se il giro muore a
# meta', la posizione non avanza e quelle piattaforme non saltano 12 notti
open(state_file, "w").write(str((pos + 3) % len(tutte)))
PYEOF
if [ $? -eq 0 ]; then echo "   ok"; else echo "   FALLITO"; fi

# ── 4c. Scoperta profonda: drena i colossi sotto-censiti da Wayback.
# Greenhouse ogni notte (ha decine di migliaia di board, 286 pagine da
# smaltire) + una a rotazione fra gli altri token-ATS. Verificata: solo
# board vivi con offerte entrano, il segnalibro riprende dove ha lasciato.
echo "── scoperta profonda (greenhouse + rotazione)"
"$PY" -m nivult.ats.scoperta_profonda --piattaforma greenhouse --pagine 12 \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 && echo "   ok gh" || echo "   FALLITO"
"$PY" - "$STATE" <<'PYEOF' >> "$LOG_DIR/ats-nightly.log" 2>&1
import os, sys
sys.path.insert(0, "/opt/nivult/engine")
from nivult.ats.scoperta_profonda import scava, _FONTI
ATS = os.environ["ATS_DATABASE_URL"]
altre = [p for p in _FONTI if p != "greenhouse"]
sf = os.path.join(sys.argv[1], "profonda-rotazione.txt")
try: pos = int(open(sf).read().strip())
except Exception: pos = 0
pid = altre[pos % len(altre)]
print("profonda rotazione:", pid, scava(ATS, pid, pagine=8))
# lo stato si scrive DOPO (26/09): un giro morto non brucia il turno
open(sf, "w").write(str((pos + 1) % len(altre)))
PYEOF
if [ $? -eq 0 ]; then echo "   ok rotazione"; else echo "   FALLITO rotazione"; fi

# ── 5. Mantenimento: expira, normalizza i nuovi, dedup ────────────
echo "── mantenimento (expira/normalizza/dedup)"
"$PY" -m nivult.ats.mantenimento --expira >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"
"$PY" -m nivult.ats.mantenimento --normalizza --limite 20000 \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"
"$PY" -m nivult.ats.mantenimento --dedup >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── 5a-bis. Potatura slug morti: disattiva i tenant 404 (account chiusi)
# tra i visitati-vuoti. Tiene il censimento pulito e l'attivazione vera,
# e libera capacita' per i vivi. Rotazione: 3 piattaforme per notte.
echo "── potatura slug morti (rotazione)"
"$PY" - "$STATE" <<'PYEOF' >> "$LOG_DIR/ats-nightly.log" 2>&1
import os, sys
sys.path.insert(0, "/opt/nivult/engine")
from nivult.ats.potatura import pota, _VIVO
ATS = os.environ["ATS_DATABASE_URL"]
plats = list(_VIVO)
sf = os.path.join(sys.argv[1], "potatura-rotazione.txt")
try: pos = int(open(sf).read().strip())
except Exception: pos = 0
for i in range(3):
    pid = plats[(pos + i) % len(plats)]
    for _ in range(20):
        r = pota(ATS, pid, 1000)
        print("potatura", r)
        if r.get("esaminati", 0) == 0: break
# lo stato si scrive DOPO (26/09): un giro morto non brucia il turno
open(sf, "w").write(str((pos + 3) % len(plats)))
PYEOF
if [ $? -eq 0 ]; then echo "   ok"; else echo "   FALLITO"; fi

# ── 5b. Arricchimento: paese/data dalle pagine di dettaglio ──────
echo "── arricchisci (dettaglio phenom + successfactors, 3000)"
"$PY" -m nivult.ats.arricchisci --dettaglio --limite 3000 --thread 8 \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── 5c. Servizi pubblici europei: API dirette ─────────────────────
echo "── arbetsformedlingen (Svezia)"
"$PY" -m nivult.ats.servizi_pubblici --arbetsformedlingen --limite 2000 \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"
if [ -n "${FRANCE_TRAVAIL_CLIENT_ID:-}" ]; then
  echo "── francetravail (Francia)"
  "$PY" -m nivult.ats.servizi_pubblici --francetravail --limite 2000 \
    >> "$LOG_DIR/ats-nightly.log" 2>&1 \
    && echo "   ok" || echo "   FALLITO"
fi

# ── Bundesagentur (Germania) — API pubblica, 100k+ offerte ──────
echo "── agenzie per il lavoro (sitemap + JSON-LD)"
"$PY" -m nivult.ats.agenzie >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO (vedi log)"

echo "── eures (portale UE — copre l'Italia)"
"$PY" -m nivult.ats.servizi_pubblici --eures --paesi IT --limite 4000 \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

echo "── bundesanstellung (Germania)"
"$PY" -m nivult.ats.servizi_pubblici --bundesanstellung --limite 2000 \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── Portali nazionali zero-auth fuori UE (02/10/2026) ────────────
echo "── mycareersfuture (Singapore, ~95k, UEN del datore)"
"$PY" -m nivult.ats.servizi_pubblici --mycareersfuture \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

echo "── epraca (Polonia, backend JSON della SPA nazionale)"
"$PY" -m nivult.ats.servizi_pubblici --epraca \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

echo "── nva (Lettonia, dump CSV giornaliero)"
"$PY" -m nivult.ats.servizi_pubblici --nva \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── feed globale: le offerte attive di tutti i tenant SmartRecruiters,
#    dal loro elenco unico. Puntiamo alle offerte, non alle aziende a
#    caso: zero visite a vuoto, e i tenant nuovi si scoprono col lavoro
#    gia' in mano. Incrementale: si ferma quando non c'e' piu' novita'.
echo "── feed globale smartrecruiters"
"$PY" -m nivult.ats.feed_globale --smartrecruiters --pagine-max 300 \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── 5d. Arricchimento paese DOPO tutte le raccolte: ogni offerta
#        nuova (agenzie, eures, bundes...) passa dalla catena citta'->
#        paese e azienda-dominante PRIMA del ponte. Girava al 5b, ma li'
#        le raccolte tardive non erano ancora scese: le loro offerte
#        arrivavano al ponte senza il paese ricavabile dalla localita'.
echo "── arricchisci paese (da-localita + da-azienda, dopo le raccolte)"
"$PY" -m nivult.ats.arricchisci --da-localita \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"
"$PY" -m nivult.ats.arricchisci --da-azienda \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── 5e. Loghi via Brandfetch (logo vero dal nome), SOLO col client id:
# senza, non tocchiamo il loro endpoint — cosi' rispettiamo la licenza e
# il rollout parte quando c'e' la chiave gratuita in .env. I loghi dagli
# ATS propri (og:image/board) li fa gia' il demone arricchisci.
BRANDFETCH_CLIENT_ID=$(grep -E '^BRANDFETCH_CLIENT_ID=' /opt/nivult/.env \
  | head -1 | cut -d= -f2-)
export BRANDFETCH_CLIENT_ID
if [ -n "${BRANDFETCH_CLIENT_ID:-}" ]; then
  echo "── loghi da brandfetch (client id presente)"
  "$PY" -m nivult.ats.loghi --da-brandfetch --limite 1500 \
    >> "$LOG_DIR/ats-nightly.log" 2>&1 && echo "   ok" || echo "   FALLITO"
fi

# ── 6. Classificazione a 3 livelli: dizionario + fuzzy + GLM ────
# Il livello 3 (GLM a pagamento) e' l'unica voce di spesa del giro: il
# tetto la rende prevedibile. 400 chiamate x 40 titoli = 16.000 titoli
# nuovi a notte per ~0,30 dollari; il resto aspetta la notte dopo. E ogni
# risposta insegna al livello 2, che domani ne chiedera' meno.
echo "── classificatore a livelli (tetto 400 chiamate GLM)"
# --limite 60000, non 150000: il classificatore carica in memoria tutte le
# offerte del lotto con la descrizione, e a 150k ha chiesto 3,3 GB — ucciso
# dal kernel alle 04:20 del 2026-09-06 insieme all'estrai_extra delle 04:30.
# Il loop continuo gira a 60k senza problemi. E finché lo sprint GLM lavora
# (classifica gia' tutto, con la rubrica), qui non c'e' niente da fare.
GLM_LIVELLI=400
[ -f /opt/nivult/glm-corpus.spento ] && GLM_LIVELLI=0    # interruttore: solo dizionario, zero chiamate
if ps -eo cmd | grep -q "[.]venv/bin/python /opt/nivult/sprint_glm[.]py"; then
  echo "   saltato: lo sprint GLM sta classificando tutto"
else
  "$PY" -m nivult.ats.classificatore_livelli --limite 60000 --glm-max "$GLM_LIVELLI" \
    >> "$LOG_DIR/ats-nightly.log" 2>&1 \
    && echo "   ok" || echo "   FALLITO"
fi

# ── 7. Wikidata esteso: ogni notte, il bacino cresce ──────────────
# La query riscarica tutto (non incrementale) e le novità reali sono
# decine a settimana, ma costa 15 minuti e tiene il censimento sempre
# fresco: preferiamo la ridondanza all'attesa.
echo "── wikidata esteso"
"$PY" -m nivult.ats.detector --wikidata-estesa \
  >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# ── 7. Il ponte, di nuovo: le offerte scrappate e classificate STANOTTE
# entrano nel motore adesso, non domattina alle 05:00. Prima di questa
# corsa ogni novita' interna arrivava al digest con un giorno di ritardo
# fisso: il giro notturno finisce dopo le 05:00 del ponte a cron, e
# l'offerta fresca restava a guardare. Il flock dentro ponte-ats.sh
# protegge dalla sovrapposizione con la corsa a cron.
echo "── ponte verso il motore"
/opt/nivult/engine/deploy/ponte-ats.sh >> "$LOG_DIR/ats-nightly.log" 2>&1 \
  && echo "   ok" || echo "   FALLITO"

# Golden shadow best effort: l'export legacy non deve mai dipendere da qui.
echo "── company shadow (best effort)"
shadow_tmp=$(mktemp -d /var/tmp/nivult-company-shadow.XXXXXX)
# 13/12/2026: il report si scrive atomicamente solo al successo, ma da solo
# non basta alla sentinella: per confrontare i volumi col build precedente
# (calo anomalo) e per sapere se l'ULTIMO tentativo e' finito in errore,
# conserva il report precedente e registra l'esito di ogni tentativo.
# Nessuna di queste righe cambia il comportamento del build.
if [ -f "$STATE/company-shadow-report.json" ]; then
  cp -p "$STATE/company-shadow-report.json" "$STATE/company-shadow-report-prev.json"
fi
if nice -n 15 ionice -c3 "$PY" -m nivult.ats.company_shadow \
  --scope ats-linked --duckdb-memory-limit 2GB --duckdb-threads 3 \
  --golden-batch-size 25000 --duckdb-temp-dir "$shadow_tmp" \
  --duckdb-max-temp-size 10GB \
  --output "$STATE/company-shadow-report.json" \
  --log-file "$LOG_DIR/company-shadow.log" \
  >> "$LOG_DIR/ats-nightly.log" 2>&1; then
  echo "   ok"
  shadow_esito=ok
else
  echo "   AVVISO: company shadow non riuscito; continuo con legacy"
  shadow_esito=errore
fi
printf '{"tentativo_at": "%s", "esito": "%s"}\n' \
  "$(date -u -Is)" "$shadow_esito" > "$STATE/company-shadow-stato.json.tmp"
mv -f "$STATE/company-shadow-stato.json.tmp" "$STATE/company-shadow-stato.json"
rm -rf "$shadow_tmp"

# 26/09/2026: prima si usciva sempre 0 — un giro con passi morti era
# «andato bene» per chiunque leggesse l'exit code. Ora i FALLITO si
# contano (solo quelli di questo giro: il log e' append) e l'exit code
# li racconta.
falliti=$(tail -n +$((RIGHE_PRIMA + 1)) "$LOG_DIR/ats-nightly.log" 2>/dev/null | grep -c "FALLITO" || true)
if [ "$falliti" -gt 0 ]; then
  echo "=== ATS nightly completato con $falliti passi FALLITI $(date -Is) ==="
  exit 1
fi
echo "=== ATS nightly completato $(date -Is) ==="
exit 0
