# deploy/

Configurazione del server, versionata. Nessun segreto qui dentro.

| File | Destinazione | Note |
|---|---|---|
| `backup.sh` | `/opt/nivult/backup.sh` (0700) | cron 03:00 |
| certificato pubblico | `/opt/nivult/backup-recipient.pem` (0644) | **non versionato**: `.gitignore` blocca ogni `*.pem`, e la regola resta assoluta per non lasciare varchi |
| `backup.env.example` | `/opt/nivult/backup.env` (0600) | credenziali Storage Box, **mai** nel repo |
| `52nivult-security` | `/etc/apt/apt.conf.d/` | solo canale security, niente riavvio automatico (riavvio manuale coordinato) |
| `cron.sh` | resta in `deploy/` | installa TUTTI i lavori periodici, senza cancellare gli altri |
| `riscalda-api.sh` | `/opt/nivult/engine/deploy/riscalda-api.sh` (0755) | una tornata locale (`/v1/coverage`, `demo/stats`, `demo/companies`, `demo/jobs?q=python`, `demo/technologies?q=python`), timeout 30 s, mai bloccante; chiamato da `export-giornaliero.sh`, `rete-aggiorna.sh` e dal drop-in `systemd/nivult-api.service.d/warmup.conf` (`ExecStartPost`) |

## I lavori periodici si installano con `cron.sh`, mai a mano

```bash
sudo deploy/cron.sh          # installa o aggiorna
sudo deploy/cron.sh --check  # verifica e basta, esce 1 se manca qualcosa
```

| Orario | Lavoro | Perche' li' |
|---|---|---|
| 01:00 | ingestione (`nightly.sh`) | prima dei digest: il primo giro del mattino deve trovare le offerte della notte |
| 02:30 | ATS/Wikidata (`ats-nightly.sh`) | dopo l'ingestione, prima del backup |
| 03:17 | backup (`backup-primario.sh`) | a valle della manutenzione; nessun riavvio automatico lo interrompe piu' |
| ogni ora al :10 | digest (`digests.sh`) | l'orario di invio e' quello dell'utente, nel suo fuso: un giro al giorno consegnerebbe in ritardo |
| 05:50 | pagine SEO (`nivult.ats.pagine_seo` + `pubblica-vetrina.sh`) | dopo l'ATS delle 02:30: genera in `/mnt/HC_Volume_106941692/vetrina-seo` (staging + swap atomico, `vetrina/` del clone operativo mai toccata); pubblica su `origin/main` partendo dal checkout fresco di `origin/main` + pagine generate; log in `/var/log/nivult-pagine-seo.log` |

### Pagine SEO fuori dal clone operativo (`vetrina-seo`)

`pagine_seo` scrive solo in `--vetrina` (default
`/mnt/HC_Volume_106941692/vetrina-seo`, env `NIVULT_VETRINA_SEO_DIR`) e legge i
file statici da `--vetrina-base` (default `vetrina/` del repo, sola lettura).
A giro riuscito scrive `.generazione.json` con la data UTC: se la generazione
fallisce, la cartella precedente resta com'era e `pubblica-vetrina.sh` rifiuta
di pubblicare pagine non generate oggi.

`pubblica-vetrina.sh` crea un worktree temporaneo da `origin/main`, copia solo
`ats/`, `job-board/`, `solutions/` e le quattro sitemap generate, aggiorna i
contatori live su `index.html` e `llms.txt` **di `origin/main`**
(`--solo-stats`), lancia `scripts/audit_ats_seo.py` sull'albero assemblato e
solo allora committa e pusha. `_redirects`, `terms.html`, `privacy.html`,
`docs/` e ogni altra modifica manuale su `main` non vengono mai sovrascritti
da copie del clone operativo.

**Prima attivazione (una tantum, dopo aver rilasciato questi file in
`/opt/nivult/engine`, fuori dalla finestra 05:45–08:00):**

```bash
cd /opt/nivult/engine
# 1. Verifica che i file sporchi siano SOLO gli output del cron delle 05:50
#    (29 vetrina/ats/*/index.html + sitemap-ats.xml + sitemap.xml = 31):
inattesi=$(git diff --name-only | grep -Ev \
  '^vetrina/ats/[^/]+/index\.html$|^vetrina/sitemap-(ats|sito)\.xml$' || true)
[[ -z "$inattesi" ]] || { printf 'STOP, file sporchi non generati:\n%s\n' "$inattesi"; }
git diff --name-only | wc -l   # atteso: 31
# 2. Copia di sicurezza reversibile fuori dal repo (niente stash/reset).
tar -czf "/root/vetrina-seo-pre-1217-$(date -u +%F).tar.gz" \
  vetrina/ats vetrina/sitemap-ats.xml vetrina/sitemap.xml
# 3. Riporta quei soli path generati allo stato di HEAD (modifiche manuali: 0).
git restore --source=HEAD --worktree -- \
  vetrina/ats vetrina/sitemap-ats.xml vetrina/sitemap.xml
# 4. Controlla che vetrina/ non abbia piu' file tracciati sporchi.
git status --short -- vetrina/
# 5. Prima generazione nella nuova cartella + audit standalone.
export NIVULT_VETRINA_SEO_DIR=/mnt/HC_Volume_106941692/vetrina-seo
.venv/bin/python -m nivult.ats.pagine_seo --vetrina "$NIVULT_VETRINA_SEO_DIR"
.venv/bin/python scripts/audit_ats_seo.py --vetrina "$NIVULT_VETRINA_SEO_DIR"
# 6. Installa la riga cron aggiornata (la vecchia e' in OBSOLETE).
sudo deploy/cron.sh && sudo deploy/cron.sh --check
# 7. Facoltativo: pubblica subito (altrimenti parte alle 05:50).
./deploy/pubblica-vetrina.sh
```

**Perche' esiste questo script.** Il 2026-08-28 alle 17:53 il crontab e'
stato riscritto a mano per installare `ats-nightly`, e `crontab <file>`
**sostituisce l'intera tabella**: sono spariti in un colpo i digest orari,
l'ingestione notturna e il backup. E' sopravvissuto solo il lavoro che si
stava installando.

Nessuno se n'e' accorto per quindici ore, perche' **un cron che non c'e'
piu' non fallisce: tace**. Il mattino dopo l'utente non ha ricevuto il
digest, la notte non era entrata nessuna offerta (quindi il digest sarebbe
comunque uscito vuoto), e il backup mancava da ventiquattro ore.

`cron.sh` e' idempotente e conservativo: rimpiazza solo le righe che
puntano a `/opt/nivult` e lascia intatto il resto della tabella. Chiamare
`--check` dopo ogni deploy costa un secondo e chiude questa classe di
guasti.

## Chiave dei backup

La coppia è stata generata sul Mac. Sul server è stato copiato **solo** il
certificato pubblico: quella macchina può produrre backup ma non rileggerli.

```
SHA256 6F:82:68:CD:F9:FC:76:4A:36:BE:28:19:8C:04:A3:98:A0:C8:CE:46:28:F1:43:5B:45:F6:3D:38:97:DC:F8:65
```

La privata sta in `~/nivult-backup-key/nivult-backup-PRIVATE.pem` e va copiata
nel password manager. **Senza, i backup sono irrecuperabili.**

Il certificato non è nel repo: nessun `*.pem` lo è. Non serve conservarlo a
parte, si rigenera dalla privata:

```bash
openssl req -x509 -new -key nivult-backup-PRIVATE.pem -days 7300 \
  -subj "/CN=nivult-backup/O=Nivult" -out nivult-backup-public.pem
```

## Storage Box

Chiave SSH dedicata sul server: `/root/.ssh/id_ed25519_storagebox`.
La pubblica va installata sulla Storage Box, poi si compila `/opt/nivult/backup.env`.

## Verifica

```bash
ssh root@<host> /opt/nivult/backup.sh      # deve uscire 0 e loggare "copia off-site verificata"
cat /opt/nivult/backup-state               # ok o failed, con data
```

Ripristino di prova, trimestrale, su una macchina con la chiave privata:

```bash
openssl cms -decrypt -inform DER -in nivult-AAAA-MM-GG.sql.gz.enc \
  -inkey nivult-backup-PRIVATE.pem | gunzip | psql -U postgres
```

## Credenziali France Travail

API pubblica ufficiale, gratuita. Registrazione:

1. Account su **https://francetravail.io** (sezione *Se connecter* → *Créer un compte*).
2. *Mon espace* → **Créer une application**. Servono nome, descrizione dell'uso
   e URL di callback (per `client_credentials` non viene usato: va bene
   `https://nivult.com`).
3. Nella scheda dell'applicazione, **souscrire** all'API
   **« Offres d'emploi v2 »**. La sottoscrizione può richiedere una validazione.
4. A sottoscrizione attiva, nella scheda dell'applicazione compaiono
   **Identifiant client** (comincia per `PAR_`) e **Clé secrète**.

Poi in `/opt/nivult/.env`:

```
FRANCE_TRAVAIL_CLIENT_ID=PAR_...
FRANCE_TRAVAIL_CLIENT_SECRET=...
```

Dettagli tecnici usati dal client:

| | |
|---|---|
| Token endpoint | `https://entreprise.francetravail.fr/connexion/oauth2/access_token?realm=/partenaire` |
| Grant | `client_credentials` |
| Scope | `api_offresdemploiv2 o2dsoffre` |
| Base API | `https://api.francetravail.io/partenaire/offresdemploi/v2` |
| Ricerca | `GET /offres/search` — risponde **206** con `Content-Range`, non 200 |
| Limiti | 150 risultati per pagina, 3149 per ricerca |

Verifica appena arrivano le credenziali:

```bash
python -m nivult.ingestion.probe france_travail --query "ressources humaines" --limit 5
```

Sola lettura, non tocca il database.
