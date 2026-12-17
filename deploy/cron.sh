#!/usr/bin/env bash
#
# I lavori periodici di Nivult, installati in modo che aggiungerne uno non
# cancelli gli altri.
#
# NASCE DA UN GUASTO VERO. Il 2026-08-28 alle 17:53 il crontab e' stato
# riscritto per installare `ats-nightly`, e `crontab <file>` SOSTITUISCE
# l'intera tabella: sono spariti in un colpo i digest orari, l'ingestione
# notturna e il backup. Nessuno se n'e' accorto perche' niente fallisce
# rumorosamente quando un cron semplicemente non c'e' piu': il mattino dopo
# l'utente non ha ricevuto il digest, la notte non era stata ingerita
# nessuna offerta, e il backup mancava da 24 ore.
#
# Questo script e' idempotente e conservativo: rimpiazza solo le proprie
# righe (riconosciute dal marcatore) e lascia intatto tutto il resto della
# tabella, comprese righe di sistema che non ci appartengono.
#
#   sudo deploy/cron.sh          installa o aggiorna
#   sudo deploy/cron.sh --check  verifica e basta, esce 1 se manca qualcosa
#   deploy/cron.sh --print       stampa la tabella che installerebbe, senza
#                                toccare il crontab (per il diff col reale)
#
# Gli orari, e perche' sono quelli:
#   01:00  ingestione — prima dei digest, cosi' il primo giro del mattino
#          trova le offerte della notte
#   02:30  ATS/Wikidata — dopo l'ingestione, prima del backup
#   03:17  base backup fisico dal primario — a valle di tutto, con il riavvio
#          automatico alle 04:00 che resta fuori dalla finestra tipica
#   05:00  ponte ATS — dopo che l'ATS delle 02:30 ha scaricato e
#          classificato, e dopo il riavvio delle 04:00 che troncherebbe un
#          travaso a meta'. Prima del primo digest utile delle 07:10:
#          un'offerta travasata alle 05:00 puo' finire nel digest di quella
#          stessa mattina
#   04:30  retention dei dati personali — dopo il backup delle 03:00, cosi'
#          se un termine e' sbagliato i dati sono ancora nel dump della
#          notte, e prima del ponte delle 05:00
#   04:30  tech_sync incrementale — 05:30 CET, prima dell'export delle 05:45 UTC
#   05:45  export + builder del DuckDB clienti IN CATENA: il builder parte
#          a export finito, qualunque ora sia (5-8 ore misurate), non a un
#          orario fisso che fotograferebbe l'export di ieri
#   14:30  rete di sicurezza del builder: se la catena si e' spezzata il db
#          clienti non resta fermo a ieri; se la catena e' ancora in corso
#          esce subito e aggiorna lo lancia la catena a fine export; se ha
#          gia' costruito, la guardia «gia' aggiornato» esce in secondi
#   23:00  jsonld --scopri — le aziende SENZA ATS che pubblicano il
#          JobPosting sul proprio sito (70.760 mai provate al 13/09/2026,
#          il modulo esisteva ma nessuno lo pianificava). Alle 23 perche'
#          dalle 10 all'01 la tabella e' vuota, e' fuori dal riavvio delle
#          04:00 che troncherebbe un'ora di rete, e i domini promossi
#          entrano in ats_companies in tempo per il giro ATS delle 02:30.
#          1.500 domini = ~60 min misurati (50 in 120 s, 4 thread);
#          timeout 5400 perche' una chiamata appesa non arrivi all'01:00.
#   22:15  radar Indeed — i DATORI che assumono questa settimana, dal link
#          «candidati sul sito dell'azienda»: solo il dominio, mai il
#          contenuto (decisione di Giuseppe, 13/09/2026). 300 ricerche a
#          rotazione su 16 paesi (~12 min); i domini entrano in coda al
#          detector con precedenza, i tenant ATS in ats_companies. Prima
#          del jsonld delle 23 e dell'ATS delle 02:30, che li raccolgono.
#          Gira da Hetzner: mai dall'IP di casa (regola del 13/09/2026).
#   21:30  bilanci ESEF — le quotate UE/SEE da filings.xbrl.org (7.357
#          entita', ~400 bilanci a notte, ~18 min): ricavi, utile, attivo,
#          patrimonio in `bilanci`, e il LEI agganciato ai nostri domini
#          dal namespace della tassonomia (14/15 misurati il 13/09/2026).
#          Quando l'arretrato e' finito, ogni notte prende solo i depositi
#          nuovi. Prima del radar delle 22:15.
#   :10    digest, OGNI ORA — l'orario di invio e' quello dell'utente, nel
#          suo fuso: un giro solo al giorno consegnerebbe in ritardo
#
# ⚠ E' SUCCESSO DI NUOVO, il 06/09/2026 alle 19:36. Questo script toglieva
# ogni riga contenente `/opt/nivult/` e reinstallava solo quelle che
# conosceva: una lista incompleta ha quindi CANCELLATO 16 lavori veri —
# la sentinella ogni 5 minuti, i passi diurni, gli export, le pulizie —
# e ha degradato il ponte da ogni 30 minuti a una volta al giorno. Niente
# ha fatto rumore: un cron che non c'e' piu' non fallisce, tace.
#
# Due difese, da non togliere:
#   1. la lista qui sotto e' COMPLETA — chi aggiunge un lavoro a mano lo
#      aggiunge anche qui, altrimenti il prossimo giro se lo porta via;
#   2. le righe Nivult che questo script NON conosce vengono CONSERVATE e
#      segnalate, non cancellate. Meglio un doppione visibile che un
#      lavoro sparito in silenzio.
# In piu' la tabella precedente viene salvata in /opt/nivult/crontab-*.txt.

set -euo pipefail

MARCATORE='# nivult'

# La configurazione logrotate vive nel repo accanto a questo script e si
# installa in /etc/logrotate.d/nivult (idempotente): l'8/12/2026
# ats-nightly.log era a 1,6 GB perche' la copertura di engine/logs
# mancava e la config installata a mano non aveva `su`, quindi logrotate
# saltava OGNI file con errore di permessi.
LOGROTATE_SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/logrotate-nivult"
LOGROTATE_DST=/etc/logrotate.d/nivult

RIGHE=$(cat <<'EOF'
# In crontab '%' inizia una nuova riga: la quota CPU va sempre escaped.
0 1 * * * /opt/nivult/nightly.sh >> /var/log/nivult-nightly.log 2>&1
30 2 * * * /opt/nivult/engine/deploy/sotto-limite.sh 10G 600\% /opt/nivult/ats-nightly.sh >> /opt/nivult/engine/logs/ats-cron.log 2>&1
17 3 * * * /opt/nivult/engine/deploy/backup-primario.sh >> /var/log/nivult-backup.log 2>&1
*/30 * * * * /opt/nivult/engine/deploy/ponte-ats.sh >> /var/log/nivult-ponte-ats.log 2>&1
30 4 * * * /opt/nivult/engine/deploy/retention-utenti.sh >> /var/log/nivult-retention.log 2>&1
10 * * * * /opt/nivult/engine/deploy/digests.sh >> /var/log/nivult-digests.log 2>&1
*/5 * * * * /opt/nivult/engine/deploy/tracker-notifications.sh >> /var/log/nivult-tracker-notifications.log 2>&1
*/5 * * * * cd /opt/nivult/engine && .venv/bin/python -m nivult.ats.sentinella >> /var/log/nivult-sentinella.log 2>&1
0 0,6,12,18 * * * /opt/nivult/engine/deploy/salute.sh >> /var/log/nivult-salute.log 2>&1
# il flusso si tiene 7 giorni (era 48 ore): /v1/changes serve il delta feed
# da questi file, e un cliente che non legge nel weekend non deve perdere
# i cambiamenti del sabato (23/09/2026)
20 * * * * find /opt/nivult/exports/flusso -name "novita-*.jsonl.gz" -mmin +10080 -delete
# Dopo il builder del DuckDB (catena delle 05:45, o la rete delle 14:30 se
# la catena si e' spezzata): prima archiviazione protetta, poi retention.
# Il && impedisce alla retention di partire se i pin o l'archivio falliscono.
30 15 * * * /opt/nivult/archivia-sul-n5.sh >> /var/log/nivult-archivio.log 2>&1 && /opt/nivult/engine/deploy/mantieni-export.sh >> /var/log/nivult-retention-export.log 2>&1
30 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" .venv/bin/python -m nivult.ats.wikidata_ditte --limite 1500 >> /var/log/nivult-esporta.log 2>&1
35 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" .venv/bin/python -m nivult.ats.benchmark_salari >> /var/log/nivult-esporta.log 2>&1
40 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" .venv/bin/python -m nivult.ats.segnali --aggiorna --segnali >> /var/log/nivult-esporta.log 2>&1
# Technographics: 05:30 CET = 04:30 UTC, prima dell'export delle 06:45 CET.
# Il lock dedicato evita sync sovrapposti; CPU e memoria restano sotto-limite.
# I flag di pacing (batch, sleep, tetto disco, niente vacuum) sono quelli
# collaudati l'8/12/2026 smaltendo l'arretrato di 2 giorni: non toglierli.
30 4 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" flock -w 300 /var/run/nivult-tech-sync.lock /opt/nivult/engine/deploy/sotto-limite.sh 4G 200\% .venv/bin/python -m nivult.ats.tech_sync --mode incremental --apply --batch-size 1000 --sleep-ms 50 --check-every 10 --min-free-gb 35 --disk-path / --no-vacuum >> /var/log/nivult-tech-sync.log 2>&1
# Export e builder del DuckDB clienti in UNA catena (stato reale dall'8/12/2026):
# l'export dura 5-8 ore e la fine varia di giorno in giorno, quindi il builder
# parte quando l'export e' finito davvero. Il && tiene la sequenza: niente db
# nuovo se l'export fallisce, niente chiamata di prova se il db non e' nuovo.
# attendi-tech-sync (8/12/2026): l'export legge job_technologies a blocchi in
# autocommit e un tech-sync che committa lotti sotto di lui gli mescola due
# generazioni del catalogo; si aspetta il suo lock fino a 90 minuti, poi si
# procede comunque col warning nel log (lo script esce sempre 0).
# 9/12/2026: la catena vive in deploy/export-giornaliero.sh. Con la catena
# in riga cron l'assegnazione-prefisso (PW=... ATS_DATABASE_URL=... cmd1 &&
# cmd2 ...) valeva solo per cmd1: l'export e' caduto sul DSN di default
# senza password (fe_sendauth) e il builder non e' partito. Nello script
# l'ambiente si esporta una volta sola ed e' visibile a tutti gli anelli;
# il banco e' scripts/test_export_giornaliero.py.
45 5 * * * /opt/nivult/engine/deploy/export-giornaliero.sh >> /var/log/nivult-esporta.log 2>&1
# il campione gratuito per la vetrina B2B (28/09/2026): riga a parte perche'
# --campione SOSTITUISCE il file — nella riga dell'export intero lo ridurrebbe
# a 2.000 righe. La retention protegge sempre la coppia campione corrente.
46 5 * * * cd /opt/nivult/engine && export PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) && export ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" && /opt/nivult/engine/deploy/sotto-limite.sh 8G 400\% .venv/bin/python -m nivult.ats.esporta --attive --aziende --campione 500 >> /var/log/nivult-esporta.log 2>&1
# le pagine SEO della vetrina: numeri vivi dal DB ATS, fill rate dal daily
# export DuckDB. Lastmod dinamico solo per ATS; editoriali con date esplicite.
# Generano in /mnt/HC_Volume_106941692/vetrina-seo (staging + swap atomico):
# /opt/nivult/engine/vetrina non si sporca piu' e i deploy ff-only non si bloccano.
# pubblica-vetrina.sh parte da origin/main + pagine generate (mai modifiche
# manuali su main perse) e controlla che .generazione.json sia di oggi (UTC);
# && impedisce di pubblicare output stantii se la generazione fallisce.
50 5 * * * cd /opt/nivult/engine && export NIVULT_VETRINA_SEO_DIR=/mnt/HC_Volume_106941692/vetrina-seo && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb .venv/bin/python -m nivult.ats.pagine_seo --vetrina /mnt/HC_Volume_106941692/vetrina-seo >> /var/log/nivult-pagine-seo.log 2>&1 && /opt/nivult/engine/deploy/pubblica-vetrina.sh
# il DuckDB dei clienti, DAGLI EXPORT appena scritti: /v1 legge da qui,
# mai dal Postgres di produzione. Vive sul disco di root (29/10/2026: il
# volume dedicato non regge il file da oltre 40 GB + la copia temporanea).
# Se l'export sfora, il builder ASPETTA il file di oggi fino a 60 minuti;
# se manca del tutto conserva il db di ieri invece di svuotare le tabelle.
# Un thread e 4 GB: il motore riversa sul volume invece di chiedere RAM
# per ogni thread sulle righe JSONL piu' grandi. Il lock e' condiviso col
# recupero manuale: mai due builder sullo stesso file temporaneo.
# Rete di sicurezza delle 14:30 (8/12/2026): se la catena delle 05:45 si e'
# spezzata (export fallito o builder mai partito) il db clienti non resta
# fermo a ieri tutto il giorno. 9/12/2026: la riga vive in
# deploy/rete-aggiorna.sh — se la catena dell'export e' ancora in corso
# esce SUBITO con una riga di log (pgrep sulla catena), perche' a fine
# export e' la catena stessa a lanciare aggiorna; se la catena ha gia'
# costruito dagli export di oggi, la guardia «gia' aggiornato» in
# aggiorna.py esce in secondi senza riscrivere 70 GB.
30 14 * * * /opt/nivult/engine/deploy/rete-aggiorna.sh >> /var/log/nivult-api-clienti.log 2>&1
# Controlli giornalieri dei due prodotti; --no-notify resta riservato ai test.
35 8 * * * /opt/nivult/engine/.venv/bin/python /opt/nivult/engine/deploy/canarino.py >> /var/log/canarino.log 2>&1
30 4 * * * /opt/nivult/engine/deploy/passo-diurno.sh estrai-extra nivult.ats.estrai_extra --limite 200000
0 5 * * * /opt/nivult/engine/deploy/passo-diurno.sh salari-testo nivult.ats.salari --testo --limite 600000
45 5 * * * /opt/nivult/engine/deploy/passo-diurno.sh registri nivult.ats.registri_imprese --limite 3000
50 5 * * * /opt/nivult/engine/deploy/passo-diurno.sh registri nivult.ats.registri_imprese --mix
30 6 * * * /opt/nivult/engine/deploy/passo-diurno.sh domini nivult.ats.domini_datori --limite 2000
0 7 * * * /opt/nivult/engine/deploy/passo-diurno.sh dettagli nivult.ats.dettagli --limite 400000
40 7 * * * /opt/nivult/engine/deploy/passo-diurno.sh aziende-dettagli nivult.ats.aziende_dettagli --limite 20000
# 11/10/2026: era 07:20, in piena finestra dell'export (05:45 → ~10:00 e in
# crescita). Il refresh delle matview sotto l'export satura il DB: spostato
# a export finito. L'export legge comunque la vista del giorno prima.
0 11 * * * /opt/nivult/engine/deploy/rinfresca-viste.sh >> /var/log/nivult-esporta.log 2>&1
30 7 * * * /opt/nivult/engine/deploy/passo-diurno.sh scheda-sito nivult.ats.scheda_sito --limite 400
50 7 * * * /opt/nivult/engine/deploy/passo-diurno.sh scheda-sito-descrizioni nivult.ats.scheda_sito --descrizioni --limite 1500
35 8 * * * /opt/nivult/engine/deploy/passo-diurno.sh gleif nivult.ats.gleif --limite 300
15 8 * * * /opt/nivult/engine/deploy/passo-diurno.sh loghi-dominio nivult.ats.loghi --da-dominio --limite 2500
0 9 * * * /opt/nivult/engine/deploy/passo-diurno.sh glm-extra nivult.ats.estrai_extra --glm 600
0 10 * * * /opt/nivult/engine/deploy/passo-diurno.sh organico nivult.ats.organico_dichiarato
30 7 * * 1 /opt/nivult/engine/deploy/revisione-settimanale.sh >> /var/log/nivult-chat.log 2>&1
25 * * * * cd /opt/nivult/engine && timeout 1500 .venv/bin/python -m nivult.ats.canarini --controlla >> /var/log/nivult-canarini.log 2>&1
40 6 * * 1 cd /opt/nivult/engine && .venv/bin/python -m nivult.ats.canarini --scegli >> /var/log/nivult-canarini.log 2>&1
0 23 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" timeout 5400 .venv/bin/python -m nivult.ats.jsonld --scopri --limite 1500 --thread 4 >> /var/log/nivult-jsonld.log 2>&1
15 22 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" timeout 1800 .venv/bin/python -m nivult.ats.radar_indeed --giro --limite 300 >> /var/log/nivult-radar-indeed.log 2>&1
30 21 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" timeout 3600 .venv/bin/python -m nivult.ats.bilanci --esef --limite 400 >> /var/log/nivult-bilanci.log 2>&1
0 9 * * * cd /opt/nivult/engine && ATS_DATABASE_URL="postgresql://nivult:$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-)@127.0.0.1:5432/nivult_ats" .venv/bin/python /opt/nivult/pulisci_domini.py >> /opt/nivult/logs/pulisci_domini.log 2>&1
16 6 * * * find /opt/nivult/exports/flusso -name "novita-*.jsonl.gz" -mtime +7 -delete 2>/dev/null; true
5 6 * * * cd /opt/nivult/engine && LOTTO=2000 .venv/bin/python scripts/ripulisci_sintesi.py >> /opt/nivult/engine/logs/ripulisci-sintesi.log 2>&1
# 11/10/2026: era 06:50, sopra l'export — e la query delle bacheche (3-4 ore
# sotto carico) gli rubava il DB. Ora a export chiuso, dopo le viste.
30 11 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" .venv/bin/python scripts/costruisci_aziende.py --bacheche >> /opt/nivult/engine/logs/costruisci-aziende.log 2>&1
# reminder delle call prenotate su nivult.com/booking (10/10/2026): ogni
# 15 minuti, perche' il preavviso (24h e 1h prima) e' misurato dallo slot
# del lead — un giro orario manderebbe il reminder da 1h in ritardo
*/15 * * * * cd /opt/nivult/engine && .venv/bin/python scripts/booking_reminder.py >> /var/log/nivult-booking.log 2>&1
45 2 * * * /opt/nivult/engine/deploy/spazzino-disco.sh >> /var/log/nivult-spazzino.log 2>&1
EOF
)

if [[ "${1:-}" == "--check" ]]; then
  attuale=$(crontab -l 2>/dev/null || true)
  mancanti=0
  while IFS= read -r riga; do
    [[ -z "$riga" ]] && continue
    if ! grep -Fqx "$riga" <<<"$attuale"; then
      echo "MANCA: $riga"
      mancanti=$((mancanti + 1))
    fi
  done <<<"$RIGHE"
  if [[ -f "$LOGROTATE_SRC" ]] && ! cmp -s "$LOGROTATE_SRC" "$LOGROTATE_DST" 2>/dev/null; then
    echo "MANCA: $LOGROTATE_DST non allineata a deploy/logrotate-nivult"
    mancanti=$((mancanti + 1))
  fi
  if (( mancanti )); then
    echo "$mancanti lavori mancanti — esegui: sudo deploy/cron.sh"
    exit 1
  fi
  echo "tutti i lavori Nivult sono installati"
  exit 0
fi

attuale=$(crontab -l 2>/dev/null || true)

# Le righe che non sono nostre passano intatte. Si toglie pero'
# l'intestazione che questo script stesso scrive sopra le righe ignote,
# o si accumulerebbe una copia a ogni esecuzione.
altrui=$(grep -v '/opt/nivult/' <<<"$attuale" | grep -v "^${MARCATORE}" \
         | grep -v '^# righe Nivult non elencate' || true)

# Righe superate, da togliere se ci sono ancora: l'unico modo ammesso di
# cancellare qualcosa e' nominarlo qui, per esteso, dove si vede nel
# diff. Il ponte a 05:00 e' stato sostituito da quello ogni 30 minuti.
OBSOLETE=$(cat <<'EOF'
0 3 * * * /opt/nivult/backup.sh >> /var/log/nivult-backup.log 2>&1
0 5 * * * /opt/nivult/engine/deploy/ponte-ats.sh >> /var/log/nivult-ponte-ats.log 2>&1
40 4 * * * /opt/nivult/archivia-sul-n5.sh >> /var/log/nivult-archivio.log 2>&1
20 6 * * * /opt/nivult/archivia-sul-n5.sh >> /var/log/nivult-archivio.log 2>&1
15 6 * * * find /opt/nivult/exports -name "*.jsonl.gz" -mtime +7 -delete
50 6 * * * find /opt/nivult/exports -type f -name "offerte-attive-*.jsonl.gz" -mtime +1 -delete
15 6 * * * find /opt/nivult/exports -maxdepth 1 -name "offerte-*-2026*.jsonl.gz" -mtime +2 -delete; find /opt/nivult/exports -maxdepth 1 -name "aziende-segnali-2026*.jsonl.gz" -mtime +2 -delete
20 * * * * find /opt/nivult/exports/flusso -name "novita-*.jsonl.gz" -mmin +2880 -delete
20 7 * * * docker exec -i nivult-db-1 psql -U nivult -d nivult_ats -c "REFRESH MATERIALIZED VIEW CONCURRENTLY azienda_tecnologie" >> /var/log/nivult-esporta.log 2>&1
46 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" .venv/bin/python -m nivult.ats.esporta --attive --campione 2000 >> /var/log/nivult-esporta.log 2>&1
20 7 * * * /opt/nivult/engine/deploy/rinfresca-viste.sh >> /var/log/nivult-esporta.log 2>&1
50 6 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" .venv/bin/python scripts/costruisci_aziende.py --bacheche >> /opt/nivult/engine/logs/costruisci-aziende.log 2>&1
50 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" .venv/bin/python -m nivult.ats.pagine_seo >> /var/log/nivult-pagine-seo.log 2>&1 && /opt/nivult/engine/deploy/pubblica-vetrina.sh
50 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb .venv/bin/python -m nivult.ats.pagine_seo >> /var/log/nivult-pagine-seo.log 2>&1 && /opt/nivult/engine/deploy/pubblica-vetrina.sh
40 7 * * * cd /opt/nivult/engine && API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb .venv/bin/python -m nivult.api_clienti.aggiorna >> /var/log/nivult-api-clienti.log 2>&1
40 7 * * * cd /opt/nivult/engine && AGG_THREADS=1 AGG_MEMORIA=2GB API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb .venv/bin/python -m nivult.api_clienti.aggiorna >> /var/log/nivult-api-clienti.log 2>&1
30 13 * * * cd /opt/nivult/engine && AGG_THREADS=1 AGG_MEMORIA=2GB API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb flock -w 7200 /var/run/nivult-api-clienti-aggiorna.lock .venv/bin/python -m nivult.api_clienti.aggiorna >> /var/log/nivult-api-clienti.log 2>&1
30 13 * * * cd /opt/nivult/engine && AGG_MEMORIA=10GB API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb .venv/bin/python -m nivult.api_clienti.aggiorna >> /var/log/nivult-api-clienti.log 2>&1
30 2 * * * /opt/nivult/engine/deploy/sotto-limite.sh 10G 600% /opt/nivult/ats-nightly.sh >> /opt/nivult/engine/logs/ats-cron.log 2>&1
45 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" /opt/nivult/engine/deploy/sotto-limite.sh 8G 400% .venv/bin/python -m nivult.ats.esporta --attive --aziende --scadute --giorni 7 >> /var/log/nivult-esporta.log 2>&1
46 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" /opt/nivult/engine/deploy/sotto-limite.sh 8G 400% .venv/bin/python -m nivult.ats.esporta --attive --aziende --campione 500 >> /var/log/nivult-esporta.log 2>&1
# 8/12/2026 — ibrido catena + rete: l'export standalone delle 05:45 e'
# sostituito dalla catena esporta && aggiorna && curl; l'aggiorna fisso
# delle 13:30 dalla rete delle 14:30 con guardia «gia' aggiornato»; il
# tech-sync senza i flag di pacing dalla riga collaudata sull'arretrato.
# 8/12/2026 (OPS-1, sera) — la catena senza attendi-tech-sync e' superata:
# l'export deve aspettare il lock del tech-sync prima di leggere.
45 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" /opt/nivult/engine/deploy/sotto-limite.sh 8G 400\% .venv/bin/python -m nivult.ats.esporta --attive --aziende --scadute --giorni 7 >> /var/log/nivult-esporta.log 2>&1
45 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" /opt/nivult/engine/deploy/sotto-limite.sh 8G 400\% .venv/bin/python -m nivult.ats.esporta --attive --aziende --scadute --giorni 7 >> /var/log/nivult-esporta.log 2>&1 && AGG_THREADS=1 AGG_MEMORIA=4GB API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb flock -w 7200 /var/run/nivult-api-clienti-aggiorna.lock .venv/bin/python -m nivult.api_clienti.aggiorna >> /var/log/nivult-api-clienti.log 2>&1 && curl -fsS http://127.0.0.1:8000/v1/demo/stats > /dev/null
30 13 * * * cd /opt/nivult/engine && AGG_THREADS=1 AGG_MEMORIA=4GB API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb flock -w 7200 /var/run/nivult-api-clienti-aggiorna.lock .venv/bin/python -m nivult.api_clienti.aggiorna >> /var/log/nivult-api-clienti.log 2>&1
30 4 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" flock -w 300 /var/run/nivult-tech-sync.lock /opt/nivult/engine/deploy/sotto-limite.sh 4G 200\% .venv/bin/python -m nivult.ats.tech_sync --mode incremental --apply >> /var/log/nivult-tech-sync.log 2>&1
# 9/12/2026 (OPS-2, mattina) — la catena in riga cron con PW=/ATS_DATABASE_URL=
# prefissi ad attendi-tech-sync valeva solo per il primo comando: l'export
# e' caduto sul DSN di default senza password (fe_sendauth: no password
# supplied), il builder non e' partito e l'API clienti ha servito dati di
# ieri. La catena vive ora in deploy/export-giornaliero.sh (ambiente esportato
# una volta sola); la guardia di banco e' scripts/test_export_giornaliero.py.
45 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" /opt/nivult/engine/deploy/attendi-tech-sync.sh 5400 >> /var/log/nivult-esporta.log 2>&1 && /opt/nivult/engine/deploy/sotto-limite.sh 8G 400\% .venv/bin/python -m nivult.ats.esporta --attive --aziende --scadute --giorni 7 >> /var/log/nivult-esporta.log 2>&1 && AGG_THREADS=1 AGG_MEMORIA=4GB API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb flock -w 7200 /var/run/nivult-api-clienti-aggiorna.lock .venv/bin/python -m nivult.api_clienti.aggiorna >> /var/log/nivult-api-clienti.log 2>&1 && curl -fsS http://127.0.0.1:8000/v1/demo/stats > /dev/null
# 9/12/2026 — la 05:46 e la 14:30 nella forma a assegnazione-prefisso sono
# sostituite dalla forma `export`: stessa semantica oggi (un solo comando),
# ma immune al difetto della catena se domani qualcuno aggiunge un anello.
46 5 * * * cd /opt/nivult/engine && PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env | head -1 | cut -d= -f2-) ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats" /opt/nivult/engine/deploy/sotto-limite.sh 8G 400\% .venv/bin/python -m nivult.ats.esporta --attive --aziende --campione 500 >> /var/log/nivult-esporta.log 2>&1
30 14 * * * cd /opt/nivult/engine && AGG_THREADS=1 AGG_MEMORIA=4GB API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb flock -w 7200 /var/run/nivult-api-clienti-aggiorna.lock .venv/bin/python -m nivult.api_clienti.aggiorna >> /var/log/nivult-api-clienti.log 2>&1
# 9/12/2026 (OPS-3, pomeriggio) — la rete delle 14:30 col solo lock e'
# partita sotto l'export in corso, ha atteso 60 minuti gli export di oggi
# e poi ha costruito con dati parziali per un'ora (3,9 GB RAM, 45 GB di
# temporanei): ora e' deploy/rete-aggiorna.sh, che esce subito se la
# catena dell'export gira ancora (guardia pgrep a monte del lock).
30 14 * * * cd /opt/nivult/engine && export AGG_THREADS=1 AGG_MEMORIA=4GB API_CLIENTI_DB=/opt/nivult/api-clienti/api-clienti.duckdb && flock -w 7200 /var/run/nivult-api-clienti-aggiorna.lock .venv/bin/python -m nivult.api_clienti.aggiorna >> /var/log/nivult-api-clienti.log 2>&1
# 10/12/2026 — frammenti-commento di vecchie generazioni di RIGHE, accumulati
# nella sezione «altrui» dai giri precedenti (i commenti non contengono
# '/opt/nivult/' e prima del filtro per RIGHE/OBSOLETE se ne conservava una
# copia a ogni installazione). Testo esatto, preso dal crontab reale: una
# sola installazione li toglie e non tornano piu'.
# Dopo i due passi che scrivono i domini (06:30 e 08:15): azzera i domini
# rivendicati da 10+ aziende diverse — sono di fornitori, non di datori (19/09/2026).
# le schede azienda si ricostruiscono ogni notte, prima dell export delle 05:45: dal 19 al 20/09 erano ferme e 24.000 domini non arrivavano nel prodotto
# mai dal Postgres di produzione. Sul volume dedicato (23/09/2026: il
# disco di root non regge il file da 15 GB + il ciclo notturno).
# ALLE 07:40, non alle 05:55 (26/09/2026): l'export delle 05:45 finisce
# alle 07:17-07:21 misurati, quindi il builder delle 05:55 fotografava
# l'export di IERI e l'API serviva dati vecchi di 30 ore. Ora parte a
# export completato e la pagina /v1 serve la mattina stessa.
# a 2.000 righe. Il retention di notte lo cancella: questa riga lo rifa'.
# il lettore tiene il file vecchio fino alla prima query: un riavvio mattutino rilascia i ~20 GB dell\x27inode sostituito (03/10/2026)
# E se l'export sfora (07:58 il 29/09/2026, cresce coi dati) il builder
# ASPETTA il file di oggi fino a 60 minuti invece di costruire con le
# tabelle vuote — e se manca del tutto tiene il db di ieri.
# le pagine SEO della vetrina (11/10/2026): numeri vivi dal DB ATS, letti
# DOPO che l'ATS delle 02:30 ha scaricato; non dipendono dai file di
# export. Il lastmod delle sitemap e' il max(fetched_at) reale, non la
# data di build: Google lo confronta col contenuto, e una freschezza
# finta si paga. Query leggere (4 SELECT per piattaforma).
# L'orario operativo e' 13:30, DOPO gli export: alle 05:55 il builder
# fotografava l'export di IERI e l'API serviva dati vecchi di 30 ore.
# Un thread e 2 GB: il motore riversa sul volume invece di chiedere RAM
# per ogni thread sulle righe JSONL piu' grandi.
# export DuckDB. Il lastmod segue content_updated_at, non la data di build.
# Dopo il builder delle 13:30: prima archiviazione protetta, poi retention.
# fermo a ieri tutto il giorno. Se la catena ha gia' costruito dagli export
# di oggi, la guardia «gia' aggiornato» in aggiorna.py esce in secondi
# senza riscrivere 70 GB; se la catena e' ancora in corso il flock
# condiviso fa attendere il turno, e poi la guardia salta.
EOF
)

# Le righe NOSTRE che questo script non conosce si CONSERVANO e si
# segnalano. E' la differenza fra «lo script e' la fonte di verita'» e
# «lo script cancella cio' che non ha ancora imparato»: la seconda ha
# gia' spento la sentinella una volta.
# Una riga obsoleta senza `/opt/nivult/` nel testo (la REFRESH lanciata con
# docker, 21/09) finiva fra le «altrui» e sopravviveva: si toglie anche da li'.
# I commenti di spiegazione di RIGHE e OBSOLETE non contengono '/opt/nivult/'
# nel testo: senza questo passaggio finirebbero fra le «altrui» e a ogni
# installazione se ne accoderebbe una copia in piu' — il 10/12/2026 lo stesso
# commento compariva 5 volte nel crontab reale. Le righe di comando non ne
# hanno bisogno: contengono '/opt/nivult/' e passano per «ignote», che gia'
# riconosce le appartenenze a RIGHE e OBSOLETE.
altrui=$(while IFS= read -r r; do
  [[ -n "$r" ]] || continue
  grep -Fqx "$r" <<<"$RIGHE" && continue
  grep -Fqx "$r" <<<"$OBSOLETE" && continue
  printf '%s\n' "$r"
done <<<"$altrui")

ignote=$(grep '/opt/nivult/' <<<"$attuale" | grep -v "^#" | while IFS= read -r r; do
  [[ -z "$r" ]] && continue
  grep -Fqx "$r" <<<"$RIGHE" && continue
  grep -Fqx "$r" <<<"$OBSOLETE" && continue
  printf '%s\n' "$r"
done || true)   # su una tabella senza righe /opt/nivult/ il primo grep esce 1:
                # con pipefail lo script moriva QUI, prima di installare (caso
                # ripristino: proprio quando serve). Come la riga 151.

# La tabella che installerebbe, senza toccare niente: serve a confrontarla
# col crontab reale PRIMA di installare (dry-run richiesto dall'OPS-1).
if [[ "${1:-}" == "--print" ]]; then
  {
    [[ -n "$altrui" ]] && printf '%s\n' "$altrui"
    printf '%s\n' "$MARCATORE"
    printf '%s\n' "$RIGHE"
    if [[ -n "$ignote" ]]; then
      printf '%s\n' "# righe Nivult non elencate in deploy/cron.sh — conservate, da riportare nello script"
      printf '%s\n' "$ignote"
    fi
  }
  exit 0
fi

# La rete di sicurezza: la tabella di prima si salva prima di toccarla.
if [[ -n "$attuale" ]]; then
  copia="/opt/nivult/crontab-$(date +%Y%m%d-%H%M%S).txt"
  printf '%s\n' "$attuale" > "$copia" 2>/dev/null && echo "tabella precedente salvata in $copia"
fi

{
  [[ -n "$altrui" ]] && printf '%s\n' "$altrui"
  printf '%s\n' "$MARCATORE"
  printf '%s\n' "$RIGHE"
  if [[ -n "$ignote" ]]; then
    printf '%s\n' "# righe Nivult non elencate in deploy/cron.sh — conservate, da riportare nello script"
    printf '%s\n' "$ignote"
  fi
} | crontab -

if [[ -n "$ignote" ]]; then
  echo "⚠ conservate $(grep -c . <<<"$ignote") righe Nivult che cron.sh non conosce:"
  printf '   %s\n' "$ignote"
  echo "   riportale in RIGHE, dentro deploy/cron.sh, o al prossimo giro resteranno doppie."
fi

# Logrotate: si installa solo se il file nel repo e' diverso da quello
# attivo, e solo dopo il via libera di `logrotate -d` (fatto a monte,
# prima del commit). Mai forzare la rotazione da qui.
if [[ -f "$LOGROTATE_SRC" ]] && ! cmp -s "$LOGROTATE_SRC" "$LOGROTATE_DST" 2>/dev/null; then
  install -m 644 "$LOGROTATE_SRC" "$LOGROTATE_DST"
  echo "logrotate: $LOGROTATE_DST aggiornata dal repo"
fi

echo "crontab aggiornato:"
crontab -l
