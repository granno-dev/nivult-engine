#!/usr/bin/env bash
# Il ciclo dell'operaio a casa (N5): i lotti che sul server mangiavano
# RAM e CPU, qui girano in loop contro il database di Hetzner via
# Tailscale. Gira DENTRO il container nivult-operaio; lo avvia
# /root/operaio-loop-start.sh sul N5. Log in engine/logs/operaio.log.
#
# Cosa fa (e cosa NON fa: lo scraping resta sul server, con l'IP del
# datacenter; i digest e l'API pure):
#   - classificatore a livelli senza GLM (dizionario + codici): 60k/giro
#   - estrai_extra (contratto + contatto dal testo): 100k/giro
#   - lingue richieste sulle nuove
#   - lingua del testo sulle nuove
set -uo pipefail
set -a; . /opt/nivult/.env; set +a
cd /opt/nivult/engine
PY=.venv/bin/python
# Il battito di fondo (12/10/2026): le fasi lunghe non battevano per ore —
# il detector gira un'ora, le lingue due — e la sentinella gridava «N5
# muto» col loop vivo e i log pieni. Ora il battito parte ogni 10 minuti
# comunque, con la fase letta dal file: il loop scrive la fase quando
# cambia, il cuore batte da solo.
battito() {   # la sentinella sul server avvisa se manca da piu' di 2 ore;
              # il cruscotto mostra la salute del N5 dalla nota (JSON)
  echo "$1" > /tmp/n5-fase
  $PY - "$1" <<'EOF' 2>/dev/null || true
import os, sys, json, glob, psycopg
def _mem():
    m = {}
    for riga in open("/proc/meminfo"):
        k, v = riga.split(":"); m[k] = int(v.split()[0])
    return m["MemTotal"] // 1024, m["MemAvailable"] // 1024
def _temp():     # Tctl del Ryzen: sysfs e' quello dell'host anche nel container
    for f in glob.glob("/sys/class/hwmon/hwmon*/temp*_label"):
        if open(f).read().strip() in ("Tctl", "Package id 0"):
            return int(open(f.replace("_label", "_input")).read()) // 1000
    return None
tot, lib = _mem()
nota = {"fase": sys.argv[1], "ram_mb": tot, "ram_libera_mb": lib,
        "carico": round(os.getloadavg()[0], 2), "temp_c": _temp()}
with psycopg.connect(os.environ["ATS_DATABASE_URL"], autocommit=True) as c:
    c.execute("INSERT INTO operaio_battiti (nome, battito, note) VALUES ('n5', now(), %s) "
              "ON CONFLICT (nome) DO UPDATE SET battito = now(), note = EXCLUDED.note",
              (json.dumps(nota),))
EOF
}
# La fascia silenziosa: il N5 sta in casa e la ventola si sente. Fra le
# 23:30 e le 7:00 (ora di Roma) il detector scende da 24 thread a 6, il
# render non parte e i lotti si accorciano; nivult-v1 rallenta per conto
# suo (NOTTE_RIPOSO in classifica_v1.py). Costo misurato l'08/09/2026:
# l'arretrato del modello si smaltisce in due giorni invece di uno, e le
# offerte nuove restano coperte comunque — ne entrano 9.700 l'ora contro
# le 22.000 che v1 fa anche al minimo.
# 18/09/2026: SPENTA. Giuseppe: «il rumore del N5 non mi da' fastidio». Erano sette
# ore e mezza al giorno a capacita' ridotta — thread da 24 a 6, classificatore a
# livelli fermo, v1 a scatti.
#
# 20/09/2026, 01:10: RIACCESA, e questa volta copre anche mT5. Giuseppe, di notte:
# «la ventola va a palla e io non dormo piu'; l'avevo detto di giorno e mi sbagliavo».
# Misurato in quel momento: carico di sistema 1,88 (basso) ma iGPU al 99% e 64 gradi.
# La ventola di un mini-PC segue il package, e la scheda integrata sta nel package:
# quindi il rumore non dipende dal carico ma dall'occupazione della scheda.
#
# La fascia copriva rilevatore, render e v1, NON mT5 — che sta in un ciclo suo
# (nivult-n5.sh) e da solo teneva la scheda al 99%: riaccenderla senza toccarlo non
# avrebbe fatto tacere niente. La pausa di mT5 e' finita DENTRO il demone, fra un
# lotto e l'altro (sintesi_mt5.py, fascia_silenziosa()), perche' nel ciclo esterno
# non funzionava: quello controlla l'ora solo prima di lanciarlo, e il demone gira
# con --continuo e non esce mai. Costo: zero, le sintesi alimentano un digest che
# non ha ancora utenti. Effetto misurato: scheda dal 99% allo 0%, 64 gradi -> 55.
#
# Interruttore unico per tutti e tre:
#   accendi:  touch /opt/nivult/engine/logs/.fascia-silenziosa
#   spegni:   rm    /opt/nivult/engine/logs/.fascia-silenziosa
notte() {
  [ -f /opt/nivult/engine/logs/.fascia-silenziosa ] || return 1
  local h=$(TZ=Europe/Rome date +%H%M); [ $((10#$h)) -ge 2330 ] || [ $((10#$h)) -lt 700 ]
}

# AUTO-CURA v1 (13/10/2026): il demone restava VIVO ma degradato — la GPU
# si perde e torch ripiega sulla CPU in silenzio, o il link Tailscale muore
# e il processo non se ne accorge. Ogni giorno la stessa segnalazione, e
# ogni giorno aspettava un umano che riavviasse. Ora il cuore che batte
# ogni 10 minuti misura il passo VERO dai marcatori nel DB: sotto i 500
# visti in 70 minuti con la coda lunga, il demone si uccide e riparte
# pulito. Al massimo un riavvio l'ora: se non basta, il guasto e' altrove
# e serve il medico, non un altro giro di giostra.
guardia_v1() {
  $PY - <<'EOF' 2>/dev/null || true
import os, signal, subprocess, time
import psycopg
from nivult.ats.dichiarati import PIATTAFORME

MARKER = "/tmp/n5-v1-riavvii"
with psycopg.connect(os.environ["ATS_DATABASE_URL"]) as c:
    visti, coda = c.execute("""
        SELECT count(*) FILTER (WHERE locale_v1_at > now() - interval '70 minutes'),
               count(*) FILTER (WHERE expired_at IS NULL AND locale_v1_at IS NULL
                                AND (differito_v1_at IS NULL OR differito_v1_at < now() - interval '6 hours')
                                AND (dichiarati_at IS NOT NULL OR NOT (platform_id = ANY(%s::text[]))))
          FROM ats_jobs
         WHERE locale_v1_at > now() - interval '70 minutes'
            OR (expired_at IS NULL AND locale_v1_at IS NULL
                AND (differito_v1_at IS NULL OR differito_v1_at < now() - interval '6 hours')
                AND (dichiarati_at IS NOT NULL OR NOT (platform_id = ANY(%s::text[]))))""",
                (list(PIATTAFORME), list(PIATTAFORME))).fetchone()
if coda <= 5000 or visti >= 500:
    raise SystemExit                       # sano: o lavora o non c'e' lavoro
ora = time.strftime("%Y%m%d%H")
try:
    if open(MARKER).read().strip() == ora:
        raise SystemExit                   # gia' riavviato in quest'ora
except OSError:
    pass
open(MARKER, "w").write(ora)
for pid in subprocess.run(["pgrep", "-f", "nivult.ats.classifica_v1 --continuo"],
                          capture_output=True, text=True).stdout.split():
    os.kill(int(pid), signal.SIGTERM)
time.sleep(5)
log = open("/opt/nivult/engine/logs/classifica-v1.log", "a")
subprocess.Popen(["nice", "-n", "5", ".venv/bin/python",
                  "-m", "nivult.ats.classifica_v1", "--continuo"],
                 cwd="/opt/nivult/engine", stdout=log, stderr=subprocess.STDOUT,
                 start_new_session=True)
print(f"guardia-v1: demone riavviato (visti {visti}/70min, coda {coda})",
      flush=True)
EOF
}

# Gli endpoint CONDIVISI (un host API per migliaia di tenant) restano su
# Hetzner, dove il rate gate del runner e' uno solo per piattaforma. Tutto
# il resto (host per-tenant, nessun gate) lo copre la corsia di casa.
GATE="greenhouse,lever,smartrecruiters,ashby,recruitee,workable,ukg"

# IL MAESTRO e' un processo del container come gli altri demoni — e un
# riavvio del container lo uccide (13/10/2026: il digest e' finito sul
# ripiego a pagamento per un'ora perche' nessuno lo sapeva). Il cuore lo
# rialza entro 10 minuti, qualunque cosa stia facendo il giro.
guardia_maestro() {
  pgrep -f "llama-server -m /opt/nivult/llama/Qwen3-4B" >/dev/null && return
  ( cd /opt/nivult/llama/rocm && nohup ./llama-server \
      -m /opt/nivult/llama/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
      --host 100.119.200.7 --port 8090 -ngl 99 -fa on -c 8192 -np 2 \
      --cache-reuse 256 >> /opt/nivult/engine/logs/maestro-server.log 2>&1 & )
  echo "-- maestro riavviato dalla guardia (era giu')" >> /opt/nivult/engine/logs/operaio.log
}

guardia_scrittore() {
  pgrep -f "llama-server -m /opt/nivult/llama/Qwen3.6-35B" >/dev/null && return
  ( cd /opt/nivult/llama/rocm && nohup ./llama-server \
      -m /opt/nivult/llama/Qwen3.6-35B-A3B-UD-Q4_K_M.gguf \
      --host 100.119.200.7 --port 8091 -ngl 99 -fa on -c 8192 -np 2 -t 12 \
      >> /opt/nivult/engine/logs/scrittore-server.log 2>&1 & )
  echo "-- scrittore riavviato dalla guardia (era giu')" >> /opt/nivult/engine/logs/operaio.log
}

# il cuore indipendente dal giro: ogni 10 minuti, qualunque cosa accada
( while true; do battito "$(cat /tmp/n5-fase 2>/dev/null || echo loop)"; guardia_v1; guardia_maestro; guardia_scrittore; sleep 600; done ) &

while true; do
  echo "== giro $(date -u +%FT%TZ)"
  battito "inizio giro"
  if notte; then THREAD=6; RILEVA=400; RIPASSA=150; JSONLD=60; DETTAGLIO=1000
             else THREAD=24; RILEVA=1500; RIPASSA=600; JSONLD=300; DETTAGLIO=5000; fi
  # Il classificatore a dizionario e' sequenziale (un core) e sull'arretrato
  # trova poco (1.032 famiglie in 10 minuti il 06/09: quei casi li copre lo
  # sprint GLM). Lotti piccoli e pause lunghe: un core in boost a 77 °C
  # faceva girare la ventola del N5 «a palla» — parola di Giuseppe.
  # Il classificatore a livelli (dizionario + fuzzy sui titoli) e' il
  # passo che scalda i 16 core, e sull'arretrato rende l'1,8% a giro:
  # 300-500 classificate su 20.000 viste, sempre le stesse che non sa
  # leggere (misurato la notte del 06/09/2026, mentre GLM ne faceva
  # 28.000 l'ora). Con il file di pausa il passo si salta; si toglie
  # quando lo sprint GLM finisce o quando arriva nivult v1.
  # Il classificatore a livelli era in pausa dal 07/09 perche' rendeva
  # l'1,8% a giro e scaldava i 16 core: v1 aveva appena passato tutto e non
  # restava niente da raccogliere. Rimisurato il 10/09: **7.209 famiglie su
  # 20.000 viste, il 36%**. Il motivo era scaduto — le 306.000 offerte senza
  # famiglia sono quelle su cui v1 ha visto ma non era sicuro, e il
  # dizionario le prende. Senza famiglia un'offerta non arriva a nessuno.
  # Resta fuori dalla fascia silenziosa: e' lui che scalda i core, non la GPU.
  if [ -f /opt/nivult/engine/logs/.classificatore-pausa ]; then
    echo "-- classificatore a livelli in pausa (logs/.classificatore-pausa)"
  elif notte; then
    echo "-- classificatore a livelli: fermo di notte (scalda i 16 core)"
  else
    battito "classificatore a livelli"
    nice -n 10 $PY -m nivult.ats.classificatore_livelli --no-glm --limite 20000 2>&1 | grep -E "classificate|viste|Traceback|Error" | tail -2 || true
  fi
  # nivult-v1 (mmBERT, 5 teste) sulla GPU: 26 offerte/s misurate il 07/09.
  # Famiglia solo sopra la soglia del 95% (0.75); seniority/contratto/remoto
  # solo dove mancano; lingue richieste dove mancano.
  # nivult-v1 gira come DEMONE a parte (--continuo), non dentro il giro:
  # cosi' non aspetta gli altri passi e la GPU lavora sempre.
  if ! pgrep -f "nivult.ats.classifica_v1 --continuo" >/dev/null; then
    nohup nice -n 5 $PY -m nivult.ats.classifica_v1 --continuo >> /opt/nivult/engine/logs/classifica-v1.log 2>&1 &
    echo "-- nivult-v1 avviato come demone"
  fi
  # Il gocciolatoio dei tenant (05/10/2026): scoperta via motori, demone
  # a parte per lo stesso motivo — il giro non deve aspettarlo.
  if ! pgrep -f "nivult.ats.gocciolatoio" >/dev/null; then
    nohup nice -n 10 $PY -m nivult.ats.gocciolatoio >> /opt/nivult/engine/logs/gocciolatoio.log 2>&1 &
    echo "-- gocciolatoio avviato come demone"
  fi
  # LA CORSIA DI CASA (13/10/2026, deciso da Giuseppe): lo scrape delle
  # piattaforme SENZA rate gate gira qui — 24 core che dormivano e l'IP
  # di casa, che i filtri anti-bot trattano meglio del datacenter. Su
  # Hetzner restano gli endpoint condivisi (GATE), il database e l'API:
  # il server era annegato (70% di attesa I/O su 4 vCPU) e il giro di
  # rivisita durava 64 ore. Demone come v1: il giro non deve aspettarlo.
  if ! pgrep -f "nivult.ats.runner --continuo" >/dev/null; then
    nohup nice -n 8 $PY -m nivult.ats.runner --continuo --thread 80 \
      --limite 2000 \
      --salta "$GATE" >> /opt/nivult/engine/logs/scrape-casa.log 2>&1 &
    echo "-- corsia di casa avviata (scrape senza gate, 80 thread)"
  fi
  # I campi che il recruiter ha compilato nell'ATS (contratto, seniority,
  # remoto) vanno nelle colonne cosi' come sono: esatti e gratis (07/09/2026).
  battito "dichiarati"
  nice -n 10 $PY -m nivult.ats.dichiarati --limite 200000 2>&1 | tail -1 || true
  # La lettura di dettaglio SUBITO, non di notte: SuccessFactors, Rippling,
  # Breezy, Oracle entrano dall'elenco senza testo, e senza testo nessun
  # campo si legge ne' si stima (08/09/2026: 0% di testo sulle SF nuove).
  # 5.000 pagine per giro, le piu' recenti prima. 15/10/2026: 12 thread
  # (era 8); lotto invariato ed errori misurati sul primo giro.
  # battito per passo (28/09/2026): il dettaglio puo' durare due ore — la
  # sentinella allarmava «operaio muto» col ciclo vivo che lavorava.
  battito "dettaglio"
  nice -n 10 $PY -m nivult.ats.arricchisci --dettaglio --limite $DETTAGLIO --thread 12 2>&1 | grep -E "^Dettaglio|Traceback" | tail -1 || true
  # I due cantieri del testo (05/10/2026): ukg e inhire NON stanno fra le
  # piattaforme di dettaglio — le loro offerte restavano senza testo e
  # v1 le differiva a oltranza (44mila delle 81mila in coda). ukg sta su
  # UN host condiviso: due thread, per gentilezza. inhire e' un JSON
  # pubblico con X-Tenant: quattro. hr4you non serve: il testo arriva
  # gia' nell'elenco, dall'adapter.
  battito "dettaglio ukg"
  nice -n 10 $PY -m nivult.ats.descrizioni --ukg --limite 3000 2>&1 | tail -1 || true
  battito "dettaglio inhire"
  nice -n 10 $PY -m nivult.ats.descrizioni --inhire --limite 3000 2>&1 | tail -1 || true
  battito "estrai extra"
  nice -n 10 $PY -m nivult.ats.estrai_extra --limite 100000 2>&1 | tail -1 || true
  battito "lingue richieste"
  # tetto 200000 = fase da 4+ ore senza battito: la sentinella alzava
  # «operaio muto» col ciclo vivo (03/10/2026). 30.000 bastano per il
  # residuo reale (~50mila) e la fase chiude in meno di un'ora.
  nice -n 10 $PY -m nivult.ats.lingue_richieste --tetto 30000 2>&1 | tail -1 || true
  battito "lingua dei testi"
  nice -n 10 $PY -m nivult.ats.lingua --limite 100000 2>&1 | tail -1 || true
  # La SCOPERTA sta qui, non sul server: crawling a molti thread verso
  # migliaia di siti diversi, che sul server a 4 vCPU portava il carico a 33
  # (07/09/2026). Il ripasso del detector rilegge i domini «no_ats» con le
  # impronte nuove; la scoperta jsonld cerca sitemap + JobPosting.
  # I domini nuovi (pending: censimento CC, bacheche dei fornitori, certificati)
  # prima, poi il ripasso dei no_ats. Stava nel volano del server (800 ogni
  # 10 min): col censimento europeo da centomila domini serve il N5.
  battito "detector e scoperta"
  nice -n 10 $PY -m nivult.ats.detector --rileva --limite $RILEVA --thread $THREAD 2>&1 | grep -E "Detector|visitati|Traceback" | tail -1 || true
  nice -n 10 $PY -m nivult.ats.detector --ripassa --limite $RIPASSA --thread $THREAD 2>&1 | grep -E "Ripasso|Traceback" | tail -2 || true
  nice -n 10 $PY -m nivult.ats.jsonld --scopri --limite $JSONLD --thread $THREAD 2>&1 | tail -1 || true
  # Il paese delle offerte, ogni 6 ore e non solo di notte: dal testo
  # della localita' (riempie e corregge) e, per chi non ce l'ha, il
  # dominante dell'azienda. Stanotte 07/09/2026 il passo notturno e'
  # morto per un deadlock e 150.000 offerte sono rimaste fuori dai
  # cluster fino a sera: qui si recupera entro sei ore, sempre.
  TIMBRO_PAESE=/opt/nivult/engine/logs/.paese.timbro
  if [ ! -f "$TIMBRO_PAESE" ] || [ $(( $(date +%s) - $(stat -c %Y "$TIMBRO_PAESE") )) -gt 21600 ]; then
    echo "-- arricchisci paese (da-localita, da-azienda)"
    nice -n 10 $PY -m nivult.ats.arricchisci --da-localita 2>&1 | grep -E "Da localita|Traceback|Error" | tail -2 || true
    nice -n 10 $PY -m nivult.ats.arricchisci --da-azienda 2>&1 | grep -E "Da azienda|Traceback|Error" | tail -2 || true
    touch "$TIMBRO_PAESE"
  fi
  # Render detector (Chrome headless) una volta al giorno: sul server era il
  # piu' goloso di RAM (8 processi uccisi dal kernel il 05/09); qui ha 48 GB
  # e un IP residenziale che i career site bloccano meno.
  TIMBRO=/opt/nivult/engine/logs/.render-detector.timbro
  if ! notte && { [ ! -f "$TIMBRO" ] || [ $(( $(date +%s) - $(stat -c %Y "$TIMBRO") )) -gt 82800 ]; }; then
    echo "-- render detector (60 grandi)"
    nice -n 10 $PY -m nivult.ats.detector --render --limite 60 --dip-minimi 3000 --thread 2 2>&1 | tail -2 || true
    touch "$TIMBRO"
  fi
  battito "fine giro"
  sleep 900
done
