# Nivult — Engine

Backend di Nivult (nivult.com): servizio in abbonamento che consegna a ogni utente un
digest ricorrente di offerte di lavoro selezionate da un'AI sulla base del suo CV.

**Questo repo contiene solo il motore.** Il sito pubblico vive in un altro repo.

## Dominio

**Cluster** = coppia *famiglia professionale × paese* (es. Human Resources × Italia).
I cluster sono condivisi tra utenti: se dieci utenti seguono HR in Italia, le offerte
si scaricano **una volta sola**. L'ingestione è per cluster, non per utente.
Ogni sottoscrizione in `user_clusters` ha invece un `id` proprio (0085):
ruoli diversi nello stesso cluster sono ricerche indipendenti e non creano un
nuovo cluster né duplicano le offerte o la chiave React.

Su `matches` la 0086 conserva salvataggi, scarti, archivio personale e stati di
candidatura self-reported, protetti da `action_version` contro gli aggiornamenti
concorrenti. `archiviata` indica sempre la retention (`jobs.purged_at`);
`in_archivio` è invece la scelta dell'utente. `jobs.date_posted_declared`
distingue una pubblicazione dichiarata da una stima o da una data di rilevazione.

La 0087 aggiunge la frequenza per singola ricerca senza tabelle parallele:
`frequency = NULL` eredita il default account; gli override hanno giorno, ora,
fuso e scadenze su `user_clusters`. La scadenza globale non viene mai anticipata
da un override e uno slot condiviso non duplica offerte o valutazioni.

> **Un cluster è sempre famiglia × paese, mai un paese intero.** Non è una
> preferenza di stile: è il vincolo che tiene in piedi il budget. Un cluster
> stretto produce una decina di offerte al giorno, e le 20.000 mensili di
> Fantastic sono ~666 al giorno su tutti i cluster — margine ampio. «Tutta la
> Germania» ne fa 3.500 al giorno da solo e brucia la quota in meno di una
> settimana.
>
> Il rischio sui crediti non è mai il piano: è un cluster definito male.
> `daily_credit_cap` è tarato su **200**, abbondante per un cluster stretto e
> abbastanza stretto da scattare prima dei danni su uno largo. Un cluster che
> ne chiede molti di più va guardato, non aumentato.
> `verify_schema.py` segnala i cluster con più di 2000 offerte.

Le famiglie professionali sono quelle di `ai_taxonomies_a` del fornitore.
**Non costruiamo una tassonomia nostra.**

## Pipeline

### 1. Ingestione (giornaliera, per cluster attivo)

Fonti:

- **Fantastic.jobs** — API a pagamento. `GET https://data.fantastic.jobs/v1/active-ats`,
  auth `Bearer`, parametri `title`, `location`, `time_frame`, `limit`.
- **API pubbliche nazionali gratuite** — France Travail, Arbetsförmedlingen,
  NAV, Työmarkkinatori.
- **LinkedIn (SPENTO dall'11/12/2026, decisione di Giuseppe)** — il client
  `nivult.ingestion.sources.linkedin` resta nel codice ma è in
  `FONTI_SPENTE_DEFAULT` (`runner.py`): rendeva 2–4 pagine/giorno con `429`
  sistematici e le offerte `job_board` non entrano nel digest. Per riaccenderlo:
  `NIVULT_LINKEDIN_ATTIVO=1` in `/opt/nivult/engine/.env` (o nell'ambiente del
  nightly). `nivult.report` ignora gli allarmi solo delle fonti spente; le
  offerte LinkedIn già archiviate non vengono toccate.
- **Sistema ATS interno** — legge direttamente le pagine carriere delle
  aziende, vive in un database suo (`nivult_ats`) e arriva nel funnel
  attraverso un ponte. Vedi «Il ponte ATS» più sotto.

> **La Bundesagentur für Arbeit è fuori, deliberatamente.** Non offre una API
> pubblica: la vecchia chiave nota risponde `403`, e quello che circola come
> "API della Bundesagentur" sono credenziali OAuth2 estratte per reverse
> engineering dalla loro app mobile. Usare credenziali di qualcun altro per far
> funzionare un servizio in abbonamento è sbagliato su due piani — contrattuale,
> perché non è un accesso autorizzato; e operativo, perché possono essere
> ruotate da un giorno all'altro lasciandoci senza una fonte in produzione e
> senza nessuno a cui rivolgerci.
>
> **La Germania si copre con Fantastic.jobs** (~107.000 offerte ATS al mese su
> quel mercato). È stata inoltrata una richiesta di accesso partner autorizzato
> alla BA: se arriva, si valuta; se non arriva, non cambia niente.
>
> *Se qualcuno in futuro propone di rimettere dentro la Bundesagentur: la
> ragione dell'esclusione non è tecnica, e non è cambiata solo perché il codice
> funzionerebbe.*

**Regola sui link.** La regola nasce contro gli **aggregatori commerciali** che
rivendono traffico, non contro gli enti pubblici del lavoro. Quindi ogni offerta
porta un `link_kind`:

| `link_kind` | Ammesso | Nel digest |
|---|---|---|
| `career_site` | sì | «candidatura diretta» |
| `national_agency` | sì | «via France Travail», «via Bundesagentur», … |
| `job_board` | per ora no | — |

Due vincoli sul funnel, che lo schema supporta ma che vanno applicati a valle:

1. **A parità di punteggio, `career_site` viene prima.** L'ordine sta in
   `link_kinds.rank`, non in codice: è una politica di prodotto e cambiarla non
   deve richiedere un rilascio.
2. **Il digest deve mostrare l'etichetta.** La trasparenza è ciò che permette di
   ammettere le agenzie senza tradire la promessa. `link_kinds.is_direct` dice
   quale delle due formule usare.

**Il visto è l'unica preferenza pesata, non filtrata.** La spunta «serve
sponsorizzazione» non esclude in SQL: Fantastic marca `ai_visa_sponsorship
= false` anche quando l'annuncio non ne parla (misurato: 2.332 false, 2
true sulle attive), quindi un'esclusione dura filtrava «chi lo scrive
nell'annuncio», non «chi sponsorizza» — e chi la spuntava riceveva digest
vuoti per sempre, successo davvero al primo digest di un utente reale. Il
bisogno viaggia nel prompt come preferenza forte e l'offerta che dichiara
la sponsorizzazione lo dice al modello. Vedi `matching/funnel.py`.

**Le fonti a pagamento si chiamano solo dove ci sono iscritti.** Il cluster
si apre da solo alla prima iscrizione ma niente lo chiudeva all'ultima
disdetta: HR × FR ha consumato per giorni la fetta più grossa del tetto
Fantastic per nessuno. Ora `ingestion/runner.py` salta le fonti a
pagamento sui cluster con zero iscritti attivi; le gratuite e il ponte ATS
continuano, così il corpus resta caldo e il primo iscritto non parte dal
vuoto. «A pagamento» lo decide `provider_quotas.monthly_credits_cap > 0`,
non una lista nel codice.

`jobs.link_kind` è `NOT NULL` **senza default**: un default silenzioso
trasformerebbe una svista in una bugia all'utente.

> Il copy del sito pubblico va allineato. Sta nell'altro repo.

### Il ponte ATS

Il sistema ATS è autonomo: scopre aziende, legge le loro pagine carriere,
classifica le offerte in famiglie professionali e scrive tutto in
`nivult_ats`. Vive in `src/nivult/ats/` e **non si tocca da qui**: il suo
database non prende migrazioni nostre e il suo codice ha un altro
proprietario.

`nivult.ponte_ats` è l'unica cucitura fra i due mondi, e travasa nel funnel
le offerte pronte a entrare.

**Perché un ponte e non una fonte.** Le fonti di `ingestion/sources/` sono
client HTTP e devono restare senza database — è la regola che tiene in piedi
il probe. L'ATS invece è già in casa: leggerlo è una query, non una fetch.
Il ponte riusa `RawJob` e `upsert_job`, quindi da lì in poi il motore non sa
più da dove viene un'offerta.

**Legge e non può scrivere, per privilegio.** `nivult_app` ha sul database
dell'ATS il solo `SELECT`, e solo sulle tre tabelle che il ponte legge
(`deploy/ponte-ats-grants.sh`, idempotente, con `--check`). Il vincolo «il
ponte non tocca l'ATS» è così imposto da Postgres, non promesso dal codice.
Niente `ALTER DEFAULT PRIVILEGES`: darebbe lettura su qualunque tabella
l'ATS creerà in futuro senza che nessuno lo decida.

**Le famiglie combaciano alla lettera.** `job_classifications.family` usa lo
stesso vocabolario di `job_families` — tutte e 33 identiche, verificate
stringa per stringa. È ciò che rende il ponte una mappatura dritta invece di
una tabella di corrispondenze da mantenere.

**La soglia d'ingresso.** Passa solo ciò che è utilizzabile: classificata,
con un paese (famiglia × paese *è* la definizione di cluster), con una data
(`jobs.date_posted` è `NOT NULL`), e **fresca entro 30 giorni**.

⚠ **La freschezza non è prudenza, è una toppa.** Nel database ATS non è mai
scaduto niente: `expired_at` è `NULL` su tutte le righe e la più vecchia è
del 2013. Un ponte che le importasse tutte manderebbe annunci morti nel
digest — l'unica cosa che il prodotto promette di non fare. Se un domani
l'ATS imparerà a dichiarare le scadenze, questa finestra si può allargare;
finché non lo fa, no.

**La scadenza a semantica di istantanea.** Qui si legge l'intero database
locale, non una pagina che può troncarsi: «non c'è più, quindi è scaduta» è
quindi una deduzione legittima, ed è l'unica fonte in cui `fetch_complete`
è onestamente vero. Il controllo scorre le NOSTRE righe, non le 177.000
dell'ATS: costa quanto abbiamo importato.

**Il nome del datore ha due ripieghi sul grezzo.**
`ats_companies.company_name` è l'autorità ma è vuoto sul 55% delle aziende;
il payload della piattaforma invece lo porta — `raw->company->>'name'` su
SmartRecruiters, `raw->>'Company_Name'` su WeRecruit. Misurato sul corpus
classificato: **52% col solo campo denormalizzato, 97% coi due ripieghi.**
Non è un valore inventato: è la dichiarazione della fonte, letta dove la
fonte l'ha scritta. Workday e Ashby restano scoperti e le loro offerte
entrano `undisclosed`, che è meglio di un nome sbagliato. *La cura vera è a
monte, riempiendo `ats_companies.company_name`, ed è dominio dell'ATS.*

**La deduplica con Fantastic era già risolta, e non da noi.** `jobs` ha
`UNIQUE` su `canonical_url` e `upsert_job` la insegue. Misurato al primo
travaso reale: **15 offerte su 24 esistevano già da Fantastic allo stesso
identico URL di career site**, e sono state aggiornate invece di duplicate.
Fantastic legge gli stessi ATS, quindi la sovrapposizione è strutturale e
non un caso: il valore del ponte non è il volume, è ciò che l'ATS trova e
Fantastic no.

**Non entra in `cluster_source_queries` né in `cluster_source_cursors`**, e
non è una dimenticanza: quelle tabelle servono alle fonti che vanno
interrogate con termini di ricerca e paginate. L'ATS non è nessuna delle
due — la famiglia gliel'ha già assegnata la sua classificazione, e la
lettura vede tutto in un colpo. Metterlo lì creerebbe configurazione che
nessuno riempirà e `cluster_coverage_v` segnalerebbe per sempre cluster
«scoperti» da una fonte che non ha bisogno di coprirli.

La quota in `provider_quotas` è a **zero**: fonte gratuita, contabilizzata
in `api_usage` ma mai bloccante. Costa davvero zero — il database è sulla
stessa macchina.

```bash
python scripts/ponte_ats.py --dry-run    # cosa entrerebbe
python scripts/ponte_ats.py              # travasa
python scripts/ponte_ats.py --giorni 60  # allarga la finestra
./deploy/ponte-ats-grants.sh --check     # la lettura sola è a posto?
```

In cron **ogni 30 minuti** (`deploy/cron.sh`), con `flock`: da quando la
raccolta è continua il ponte non aspetta più la notte, e un'offerta
trovata alle 10:00 può finire nel digest delle 11:10. Nacque a 05:00 —
dopo l'ATS delle 02:30 e dopo il riavvio delle 04:00 (allora automatico,
disattivato l'11/12/2026) che troncherebbe un travaso a metà — e quel giro
resta compreso nei mezz'ora.

### Gli adapter dell'ATS si rompono in silenzio — e l'officina li ripara

Un adapter (`src/nivult/ats/adapters.py`) che non riconosce più il
template di una piattaforma torna **zero offerte con HTTP 200**, e nulla
fa rumore. Il 06/09/2026 così sono scadute 33.344 offerte JazzHR vive —
terza strage dello stesso giorno con la stessa radice: fidarsi di un
segnale senza contro-verifica. Da allora cinque strati, tutti misurabili
e descritti in `docs/manuale-guasti.md`:

1. **letture veritiere** — 403/429/5xx alzano `LetturaFallita`; uno zero
   su un tenant che aveva offerte passa dal **ripiego**
   (`nivult.ats.ripiego`), che ritrova in pagina le offerte d'archivio e
   le rinfresca, e finisce in `letture_sospette` con un campione. Un calo
   di almeno 100 offerte e oltre il 30% di un tenant va in quarantena:
   non aggiorna `last_ok_at` e non può autorizzare scadenze;
2. **scadenza dopo due snapshot completi e sette giorni di grace**, solo
   sulle piattaforme con adapter — le fonti a fetta (France Travail,
   Arbetsförmedlingen, EURES, «agenzie») non scadono per presenza. Il
   breaker vale per tenant (100/30%) e piattaforma (500/30%), anche prima
   della pubblicazione del Delta. Gli zombie si chiudono dopo oltre 365
   giorni di `active_since`, non per la sola `posted_at`, con limiti di
   100/tenant e 1.000/giorno; `posted_at` prima del 2020 o oltre due
   giorni nel futuro viene sostituita da una stima deterministica.
   Il rollout separa DDL breve (`0101`), indici concorrenti (`0102`) e
   backfill keyset (`nivult.ats.backfill_wave2`, dry-run di default).
   `nivult.ats.backlog_wave2` è il drenaggio opt-in, con report e tetti
   espliciti, senza cambiare questi breaker; JSON-LD non scade per sola
   assenza senza la prova di vita;
3. **canarini** (`nivult.ats.canarini`, ogni ora): 3 tenant di
   riferimento per piattaforma; tutti a zero = «adapter rotto», entro
   l'ora;
4. **Delta per contenuto sostanziale** — `ats_delta_hash` conserva
   SHA-256 della fotografia pubblica normalizzata. Timestamp di
   ingestione, `last_seen`, campi vuoti equivalenti e riordini degli array
   non producono `updated`; un `new` inizializza subito il proprio hash e
   la prima baseline storica è silenziosa. Dalla v2 (10/12/2026) anche i 6
   campi derivati `salary_estimate_*`/`salary_is_estimate` restano nel
   payload ma fuori dall'impronta: gli hash v2 hanno prefisso `v2:` e quelli
   v1 restano hex nudi. Al cambio di formula (in entrambe le direzioni) la
   doppia verifica ricalcola anche l'hash nella formula salvata: se
   combacia riallinea l'hash in silenzio (`hash_ribaseline`), altrimenti
   emette `updated` senza perdere eventi veri. Interruttore di rollback:
   `NIVULT_DELTA_HASH_VERSION=1` (default `2`, costante `HASH_VERSION` in
   `qualita_dati.py`). Il file è reso durevole prima
   del commit; cursore (`ats_delta_state`) e hash sono nella stessa
   transazione, così un errore di commit può ripetere ma non perdere
   eventi;
5. **officina** (`deploy/officina.sh`): Claude sul server ripara la sola
   classe della piattaforma nel suo clone, il banco
   `scripts/prova_adapter.py` deve passare, la verifica impone il
   perimetro a macchina, poi deploy con canarini e rollback. **Deploy
   automatico per decisione di Giuseppe (07/09/2026).**

   ⚠ **Il deploy dell'officina è superato e pericoloso (scoperto il
   22/09/2026):** il clone si allinea al bare (`officina.sh`, passo 2),
   che è fermo al 18/09, e `officina deploy` pusha al bare
   (`officina.py:353` e `:365`), il cui hook post-receive farebbe
   `checkout -f` di quella base antica su `/opt/nivult/engine`. La
   prossima riparazione automatica cancellerebbe dal codice in
   produzione tutto ciò che è arrivato dopo il 18/09. Prima di riaprire
   l'officina va rieducata al rilascio via scp (o disinnescato l'hook):
   **decisione di Giuseppe, non va presa in fretta né da soli.**

### Il paese si assegna all'ingresso, e non si azzera mai

Un'offerta senza paese non entra in nessun cluster: è la perdita più
silenziosa del motore. Il 07/09/2026 erano **150.188 offerte attive**
(18% del corpus) per tre cause, ciascuna con la sua regola:

1. il paese veniva assegnato **solo di notte** (`arricchisci
   --da-localita`), e quella notte il passo era morto per deadlock: la
   SELECT delle 900k righe teneva `AccessShareLock` su `ats_jobs` fino
   agli UPDATE, un DDL notturno si metteva in coda in mezzo. Ora il
   runner lo assegna **alla scrittura** (`_paese_all_ingresso`, stesse
   regole del passo notturno), il passo notturno **committa dopo la
   lettura** prima di scrivere, e l'operaio N5 lo ripete ogni 6 ore;
2. alcuni adapter non estraggono la località (Phenom legge solo la
   sitemap): dove il paese sta **nell'URL** (`/gb/en/job/`) si legge da
   lì; dove non c'è (`/global/en/`) lo dà la lettura di dettaglio
   (`--dettaglio`, JSON-LD o **microdata** JobPosting, mai due volte
   sulla stessa pagina);
3. **`--da-azienda` riempie, non azzera.** La regola «senza evidenza →
   NULL, anche se già scritto» ha cancellato in una notte 37.321 paesi
   buoni (Phenom dall'URL, raw degli adapter) e le offerte senza paese
   sono *salite* da 150k a 172k. Un paese su una riga senza località non
   può venire dal testo: è evidenza della fonte. Non si tocca.

### SuccessFactors ha tre template, e la sitemap li unisce

Fino al 07/09/2026 l'adapter leggeva le **prime tre bacheche `/go/`**:
su ATM Milano la prima era «Eventi», Scania ne ha sedici, Flint zero.
Risultato: 1.029 tenant su 1.107 a zero con HTTP 200, canarini muti
perché i tre di riferimento erano della variante che funzionava, e
Fantastic vedeva 10.463 offerte SF a settimana in Germania contro le
nostre 434. Ora si leggono, in ordine: `/search/?startrow=N` (tabella
`data-row`), l'endpoint `tile-search-results` quando la pagina dichiara
`Results.init({apiEndpoint…})` (siti JavaScript; i campi anche per
**etichetta**, perché ATM chiama la sede «Sede» in `customfield1`), le
bacheche come ripiego, e la **sitemap** per ciò che gli elenchi non
raggiungono. Dopo: 286 tenant con offerte, 65.000 offerte.

Il detector registra un tenant SF **solo con l'host carriere
verificato** (`_host_sf`: `/search/` con l'elenco e un marcatore SAP).
L'impronta «successfactors» scatta anche su una homepage che linka il
login dei dipendenti: il 78% dei tenant «SF» erano `crh.com`,
`also.com` — homepage che nessun adapter può leggere.
`scripts/riconcilia_sf.py` ha sanato lo storico. Nei canarini SF stanno
anche `jobs.scania.com` e `carriere.atm.it`, la variante a tile.

### Il censimento: i domini veri e quelli inventati

`company_domains` ha 140.652 domini `gleif` **inventati dal nome
legale** (`autotrasporti-dagaro-c.it`): 93% morti, 172 ATS in tutto. I
domini veri sono `grafo_cc` (94k, chi linka una board ATS: 35k ATS) e
`http_archive` (7,8k), che però hanno `country` NULL: **un'analisi per
paese su `company_domains` non li vede** e conclude che l'Italia è
scoperta. Prima di dedurre «poche aziende», guardare
`ats_companies.job_count = 0` per piattaforma e verificare a mano le
pagine pubbliche: il 07/09 su 54 tenant «a zero» 53 erano vuoti davvero.

### nivult-v1 in linea sul N5

Il classificatore locale a cinque teste (mmBERT-base: famiglia,
seniority, contratto, remoto, lingue richieste) è in produzione dal
07/09/2026: `nivult.ats.modello_v1` ricostruisce la rete **identica** a
quella di `addestra_v1.py` e formatta il testo come in addestramento;
`nivult.ats.classifica_v1` gira nel ciclo dell'operaio N5 (GPU ROCm, 26
offerte/s misurate) con il suo marcatore `locale_v1_at`. Esame a mano:
famiglia 90,1% (passa il cancello del 90%), seniority 83,9%, contratto
83,9%, remoto 94,1%, lingue precisione 87,5%.

**Scrive solo dove la colonna è vuota**, mai sopra la fonte o GLM.
Fino al 21/09/2026 scriveva anche solo sopra soglie alte (0,75 sulla
famiglia, 0,85 sulle altre teste) e il risultato era un campo vuoto nella
maggior parte delle offerte: sulle 100 righe del golden v2 la seniority
era **giusta 28 volte su 35 ma scritta 2**. Decisione di Giuseppe: «un
piccolo errore è meglio di un campo vuoto che poi non si vende». Ora
`RIEMPI_V1=1` (default) abbassa tutte e quattro le soglie a
`TETTO_SOGLIA_V1` = 0,5: famiglia 94% di precisione al 95% di copertura,
seniority 88/92, contratto 85/97, remoto 99/99.

**Ma una etichetta rara vuole una prova nel testo.** Con le soglie a 0,5
il contratto «internship» compariva su 72.000 offerte attive, 30.000
senza una sola parola da stage nel titolo («Head of Global Product
Quality»). Dal 21/09 `internship`, `apprenticeship` e la seniority
`intern` si scrivono solo se `testo.evidenza_stage()` trova la prova (una
parola nel titolo, due nel testo, venti lingue); altrimenti il demone
scrive la **seconda scelta** del modello, se supera la soglia, o niente.
`modello_v1.predici` restituisce per questo anche `<testa>_2`. La
riparazione dello storico è in
`scripts/migrazioni/2026-09-22/ripara_stage.py`. Il modello sta in
`/opt/nivult/modelli/nivult-v1/` sul N5 (pesi, tokenizer, `config-v1.json`,
`esame-v1.json`); l'addestramento su Colab con `addestra_v1.py`, che
rifiuta un checkpoint di un altro dataset (è così che l'anteprima è
stata spacciata per addestramento una volta).

### La scoperta dei datori: i metodi che funzionano

- **Indice colonnare di Common Crawl con DuckDB**, sul N5
  (`scripts/cc_censimento.py` + `scripts/censimento_cc_carriere.py`):
  niente AWS, parquet via https in predicate pushdown sui TLD europei,
  path filtrati coi vocabolari delle lingue. Il 07/09/2026: 1,3 milioni
  di URL di pagine carriere, **301.678 domini** con paese dal TLD
  (DE 109k, UK 32k, NL 31k, FR 23k, PL 20k, IT 12k), 287.630 mai visti.
- **Indice CDX per host** (`index.commoncrawl.org/…-index?url=*.jobs.personio.de`)
  per i tenant hostati: 548 softgarden.io che mancavano.
- **Le vetrine dei fornitori**, che non sono aggregatori: jobs.workable.com
  (API paginata, datori col sito → detector) e jobs.smartrecruiters.com
  (`sr-jobs/search` ignora ogni filtro ma dà sempre le ~96 offerte più
  recenti del mondo con l'identificativo del tenant: letto ogni giro dal
  volano, `scripts/censimento_smartrecruiters.py`).
- **Chiusi o deboli:** Rapid7 FDNS (CNAME → vanity) non accetta nuovi
  utenti dal 2022; HTTP Archive/Wappalyzer non riconosce Teamtailor,
  SuccessFactors, Softgarden; GLEIF inventa i domini.

Il detector dei domini `pending` e il ripasso girano sul N5
(`operaio-loop.sh`), non sul server.

### Le chimere: l'id di un'offerta è per tenant, non per piattaforma

Fino all'08/09/2026 `ats_jobs` era `UNIQUE (platform_id, external_id)`.
Su iCIMS, Workday, Cornerstone, Eploy, Traffit, Pinpoint, Vincere e
HiringThing gli id ripartono da 1 **per tenant**: il secondo tenant con
lo stesso numero sovrascriveva titolo e URL del primo, il testo e la
famiglia restavano del primo. «Journeyman Plumber» col testo di
un'insegnante d'asilo — iCIMS 33% delle attive, Cornerstone 36%, Eploy
57%. Scoperto leggendo a occhio 100 righe del dataset v1.

Ora la chiave è `(platform_id, slug, external_id)` (schema e gli 11
`ON CONFLICT`); `deploy/chimere.sh` ha scambiato il vincolo e cancellato
lo storico incoerente: **51.163 righe** dove l'URL non conteneva il
tenant. La cancellazione va fatta **a lotti e coi runner fermi**: in un
colpo solo si è incastrata in deadlock con `nivult-scrape`. Le 648
righe iCIMS/Eploy rimaste sono alias di tenant rinominati
(`careers-mhpm` → `careers-colliersprojects`), non chimere. Le offerte
cancellate rientrano da sole al giro successivo, ciascuna col suo testo.

### ESCO: le competenze si riconoscono, ma con tre guardie

`nivult.ats.esco` cerca in un passaggio (Aho-Corasick) le 13.466
competenze ESCO in 28 lingue e restituisce l'etichetta inglese
canonica: «saldatura», «Schweißen» e «welding» sono la stessa voce.
Senza guardie era rumore: «avec» → *mobile device management* nel 22%
degli annunci francesi, «data» → *statistics*, «lead» → *lead others*,
«paris» → *betting*. Misurato l'08/09/2026 su 400 annunci a caso.

1. **Un alias di una parola vale solo se è etichetta preferita**: le
   alternative monoparola («term», «plan», «access») sono la quasi
   totalità delle trappole. 6.614 scartate.
2. **Una parola sola scatta solo nella sua lingua**: «lassen» è saldare
   in olandese e un verbo in tedesco. La lingua la dà `lingua.rileva`;
   se non si sbilancia, le monoparola non scattano.
3. **La lista nera è per concentrazione, non per frequenza.** «python»
   e «source» stanno entrambi nel 5% degli annunci, ma il primo è
   nell'80% degli annunci IT e il secondo ovunque nella proporzione del
   corpus. `esco_calibra` misura il *lift* sulla famiglia più
   rappresentata: «pregnancy» 2,0, «history» 1,8, «source» 2,7 contro
   «python» 6,6, «accounting» 11,8, «logistics» 6,5. Sotto **3,0**
   l'alias non distingue nessun mestiere e va in lista nera. Le lingue
   sono esenti. Più una lista a mano con la ragione accanto (i
   boilerplate pari opportunità: *pregnancy*, *genetics*, *childbirth*;
   gli alias ESCO sbagliati: «and procedures», «regulatory requirements»).

Resta un residuo di competenze trasversali vere ma vuote («attend
meetings», «meet deadlines», «show responsibility»): ESCO le tiene in
un ramo suo, e il passo successivo è farlo scrivere a `esco_scarica`
per escluderle alla radice invece che una per una.

Il cancello di produzione (`/opt/nivult/esco-attivo`, letto da
`profilo.py`) lo apre **solo** `esco_calibra --apri`, dopo aver letto il
campione stampato dal rapporto. Una calibrazione senza `--apri` lo
chiude: i numeri vecchi non valgono più. La prima calibrazione (07/09)
aveva aperto il cancello contando le etichette canoniche invece degli
alias, e «avec» passava perché in inglese la stessa competenza non
scattava mai.

### Il salario si legge anche nel testo, e si dice da dove viene

Il campo strutturato della fonte c'è sul **4,5%** delle offerte attive
(85.417 su 1.890.734). Nel testo il salario è scritto molto più spesso, e
un lettore a regole (`nivult.ats.salari`, `--testo`) lo recupera dove la
fonte tace.

**La precisione non è stimata, e non è costata un'etichetta.** Le offerte
che hanno *entrambe* le cose sono una verità gratis: si legge il testo e
si confronta col campo dichiarato. Su un campione **fisso** di 13.066
offerte distinte (misurato il 10/09/2026):

| | |
|---|---|
| precisione severa (tutto ciò che non combacia è errore) | **96,4%** |
| precisione sostanziale | 97,5% |
| copertura sulle offerte col campo strutturato | 24,8% |

La «sostanziale» perdona due cose che errori non sono: la stessa paga
detta in un'altra unità (2.300 €/mese contro 31.000 €/anno) e la valuta
dove a sbagliare è **la fonte**, che scrive USD su un annuncio canadese in
dollari canadesi.

> **Il campione dev'essere fisso, non `random()`.** Finché la query
> ordinava a caso, due versioni del lettore non erano confrontabili: la
> differenza fra 91,9% e 92,8% era il sorteggio, non il codice. Ora è
> `ORDER BY md5(id::text)`.

Due banchi, entrambi da riga di comando:

```bash
python scripts/prova_salari.py     # 17 casi a mano, nessun database
python scripts/valida_salari.py    # la misura sul campo, campione fisso
python -m nivult.ats.salari --testo --limite 5000 --dry-run
```

**Da 67% a 96,4% non è stato un modello, sono stati cinque difetti**, e
nessuno si vedeva senza il banco:

1. fra la cifra e il periodo l'annuncio infila una parola — «12,02 €
   **brut** de l'heure», «45.000 € **lordi** all'anno». Quelle offerte non
   venivano lette affatto, e al loro posto vinceva il premio più avanti
   nel testo: 16 €. Era l'errore più frequente, 120 su 165;
2. il connettore del range cambia lingua: senza `and`, `und`, `en` il
   range si spezzava e restava **sempre l'estremo alto**;
3. «USD $16.10 - USD $19.25» porta due marcatori di valuta sul secondo
   estremo, e uno solo era ammesso;
4. «35 000 **kr** per månad» perdeva la corona, perché la «k» di «45k» si
   mangiava la k di «kr»; e «annually» lo catturava il regex ma non lo
   conosceva il dizionario dei periodi;
5. la ricerca girava su tutto l'annuncio, e `finditer` **non restituisce
   agganci sovrapposti**: un numero qualunque incontrato prima (un
   telefono, un anno) si mangiava il pezzo in cui stava il salario e lo
   rendeva invisibile. Cercando solo attorno alle parole-salario le
   trovate sono passate da 1.830 a 3.234 **e** la precisione da 92,6% a
   96,4%. Era nata come ottimizzazione: costava ~24 ms a offerta, cioè
   dodici ore per il corpus.

**Le due regole di prudenza restano, perché un salario sbagliato si vede
nel digest e una casella vuota no:** fra due cifre della stessa valuta e
dello stesso periodo vince **la più bassa** — la base, non la base più i
premi — e se l'annuncio dichiara **due periodi diversi** non si sceglie,
si tace.

**`salary_da` dice la provenienza, e non è un dettaglio.** `dichiarato` è
esatto, `testo` sbaglia una volta su ventotto. Il digest e il dataset di
v2 devono poterli distinguere invece di trovarseli mescolati.
`salary_testo_at` marca l'offerta **anche quando non si trova niente**: più
di un milione di annunci nominano lo stipendio senza scrivere una cifra, e
senza il marcatore ogni giro li rileggerebbe tutti.

In cron alle **05:00** fra i passi diurni. Dopo il recupero iniziale resta
il lavoro sulle nuove: pochi minuti.

### 2. Matching — modelli configurati, fallback e soglia per ricerca

Il worker valuta le offerte attive dei cluster seguiti da ciascun utente attraverso
il funnel deterministico. Se `PRESCORE_URL` è configurato, il distillato
locale `match-v1` seleziona chi merita la valutazione usando la soglia di ogni
candidato; **non scrive il punteggio finale** e, se non risponde, il worker
usa la catena normale con lo stesso cap. Senza retrieval v3 o col giudice esterno
ogni digest valuta al massimo **30 nuove offerte**; i recuperi non vengono
riaddebitati. Il cap non è una quota da riempire: passano solo i plausibili nella
fascia del margine, ordinati per prescore, senza backfill automatico dei più deboli.

Con `PRESCORE_V3_URL`, E5 `intfloat/multilingual-e5-large-instruct` ordina fino a
150 candidati, senza decidere lo score finale. Sul banco congelato HRBP 70 perdeva
2 delle 19 buone nella top 150 e backend 80 ne perdeva 2 delle 12: quei cap sono
stati bocciati. `PRESCORE_V3_ADAPTIVE=1` lascia HRBP a 150 e riduce solo backend a
100, che conserva tutte le 12 buone della top 150. Il giudice `qwen3-4b-locale` può
valutarli tutti:
la quota `user_try_evaluate` si consuma soltanto per i provider esterni, mai per
le valutazioni locali. GLM resta un fallback, non un passaggio obbligatorio.

La migrazione 0089 conserva un embedding per offerta e modello, con SHA-256 del
renderer `documento_ruolo` condiviso fra SQL e Python. `aggiorna_embedding_v3.py`
ricalcola solo contenuti mancanti o cambiati; il secondo giro deve restituire zero.
Con `PRESCORE_V3_ANN=1` il worker usa la cache solo se almeno il 98% degli annunci
del cluster ha un hash aggiornato. Il runner orario aggiorna la cache prima dei
digest; se il servizio, la copertura o il retrieval falliscono, torna al funnel
completo. Il dettaglio offerta espone `evidence` factual; le metriche usano solo
consegne e azioni realmente registrate, senza inventare aperture o candidature.

Il banco manuale in `dati/match-benchmark/` (48 offerte reali HR/Italia, un
profilo HRBP, soglia 70) trovava tutte le 12 offerte buone nella top 30, ma anche
10 scartate, soprattutto agenzie e ruoli junior. Le 4 offerte fuori fascia erano
tutte stage scartate.

La 0088 amplia `staffing_agency_patterns` solo con nomi di agenzie verificati e
riclassifica le offerte esistenti; chi accetta le agenzie non cambia preferenze.
Se `min_seniority` è almeno `2-5`, `titolo_sotto_seniority` integra il metadato
mancante con prove esplicite: junior/entry-level/stage nel titolo e assenza di
esperienza dichiarata nei requisiti. Non esclude per il solo campo `NULL` e non
si attiva sulle ricerche junior o senza seniority minima.

Con vincoli espliciti coerenti col profilo del banco (agenzie escluse, seniority
minima `5-10`) arrivano a GLM 24 offerte: **12 buone, 8 borderline, 4 scartate**,
contro 30 con 12/8/10. Nessuna buona viene persa; la precisione sulle buone sale
dal 40% al 50%. Senza quei vincoli il risultato di base non cambia. Anche
aggiungere `employer_kind` al prompt non ha migliorato il banco e in alcuni casi
ha alzato i punteggi degli scarti.

**Il guardrail di famiglia è limitato a HR.** Con `FAMILY_GUARD=1` e
`PRESCORE_URL` configurato, il worker chiama `/famiglia` solo sui massimo 30
candidati già selezionati. Se l'unica famiglia eleggibile è `Human Resources`,
scarta quando la probabilità cumulata di `Security & Safety` +
`Environmental & Sustainability` è almeno 0,90. Non scarta mai per una top-1
diversa: Legal, Finance e Management possono essere HR valide. Niente backfill,
nessun effetto su score, recuperi o altre famiglie; servizio assente o risposta
malformata conserva tutti i candidati. Il modello `nivult-v1` si carica lazy
sull'N5, senza torch sui server applicativi.

Il golden indipendente in `dati/family-benchmark/` contiene 80 offerte reali
(40 IT, 10 DE, 19 FR, 11 SE; 43 HR), etichettate a mano prima delle predizioni
e divise per azienda: 33 calibration (13 HR) e 47 holdout (30 HR). La regola ha
respinto **0 HR su 43** e ha intercettato 4 negativi sicurezza. Sul banco HRBP
finale arrivano a GLM **22 offerte: 12 buone, 8 borderline, 2 scartate**,
sempre senza perdere buone; la precisione sulle buone è 54,5%. Le 2 residue
sono specializzazioni dentro HR, non provate da altre famiglie: questo non è un
guardrail validato globalmente né una soluzione per ogni falso positivo.

**I dati gratuiti ci sono già.** ESCO 1.2.1 offre 3.039 occupazioni (download
ufficiale in 28 lingue, CC BY 4.0); le eccezioni ISCO `1212`, `2423`, `2424`,
`4416` ora mappano 16 occupazioni a `Human Resources` invece di disperderle in
Management, Consulting e Administrative. Per una eventuale v2 esistono anche
313.760 annunci silver sull'N5: non sono etichette CV-offerta e non è stato
fatto un nuovo addestramento per questo guardrail. Il metodo da seguire, se
servirà, è silver raffinato + hard negative + esame per azienda/fonte (ACL 2025:
https://aclanthology.org/2025.findings-acl.1124/). Fonti ESCO:
https://esco.ec.europa.eu/en/use-esco/download e
https://esco.ec.europa.eu/en/copyright-notice-esco-skills-competences.

**Esperimento match-v2, NON distribuito.** Il golden in `dati/match-v2/` contiene
240 coppie per quattro profili (192 nuove + 48 HRBP riservate al test), con split
per azienda. Il fine-tuning di 200 passi da `match-v1` ha scelto il checkpoint 50
sulla validation, ma nel test indipendente conserva 13/21 buone contro 21/21 di
v1 (HRBP 5/12, talent acquisition 1/2; recall 61,9% contro 100%). Le scartate
scendono da 35 a 4, ma la perdita di richiamo è inaccettabile: `match-v1` resta
in produzione. Il rapporto è `dati/match-v2/test-v2.json`. Il corpus silver da
1.660 coppie è stato decontaminato da 8 annunci presenti nel test; altri
esperimenti dovranno evitare questo adattamento che dimentica il profilo originale,
non semplicemente aumentare i dati o i passi.

La catena dello score usa, nell'ordine, solo gli endpoint configurati:
`MaestroLocale`, `GLM`, `Groq`, `Nvidia`, `MistralSmall`. Su risposta non valida,
saldo insufficiente, rate limit o tentativi di rete esauriti passa al successivo;
non promette che un provider sia sempre disponibile. Per la prosa prova prima
`Scrittore`, se configurato, poi il modello che ha prodotto lo score. Restano due
passate: punteggio sui candidati, motivazione e analisi solo per le prime 30.
Thinking OFF dove il modello lo richiede; CV e rubrica restano stabili in testa
al prompt per favorire la cache.

**Modello e costo registrati sono quelli realmente usati, anche dopo un
fallback.** `matches` conserva provider/modello dello score e
`analysis_provider`/`analysis_model` della seconda passata. `api_usage` separa
`score` e `motivation` per provider e modello, con token di input, cache e
output anche dei tentativi falliti. `cost_micros` è in micros di dollaro ed è
calcolato dal pricing del modello effettivo; se prezzo o uso token sono
incompleti resta `NULL`, mai uno zero che finga costo nullo.

**Le preferenze viaggiano in `_wants`.** `target_role`, `desired_technologies`,
sponsorizzazione del visto e testo libero `wants` entrano nello stesso contesto
per prescore, score e motivazione; tecnologie e visto restano preferenze di
punteggio, non filtri rigidi. Anche i match recuperati ricostruiscono `_wants`
dalla ricerca attiva e riprendono tutti i campi dell'annuncio.

**La soglia è della ricerca, non una costante globale.** `user_clusters.min_score`
vale 50–95; `NULL` significa default 70. Il worker salva la soglia usata in
`matches.threshold_used`, ma per il digest un match non consegnato è eleggibile
se **almeno una ricerca attiva collegata lo accetta alla sua soglia corrente**.
Alzare o abbassare la barra cambia quindi il recupero senza ripagare il modello.

Il **budget di valutazione resta per utente** (`plan_quotas`,
`user_evaluation_budget`, `user_try_evaluate`): il corpus è condiviso, il
giudizio no. La quota si consuma solo dopo una risposta valida di un provider esterno, non
per una risposta malformata poi sostituita dal fallback né per il giudice locale.

`job_embeddings` e il suo indice HNSW alimentano il retrieval v3. I vecchi
`user_cvs.embedding` e `jobs.tsv` restano fuori da questo percorso.

### 3. Consegna

Digest via **email**, **Telegram**, **WhatsApp** o **app**, alla frequenza scelta
dall'utente (giornaliera / settimanale / mensile).

Se nessuna offerta supera la soglia, **non si manda nulla**. Un digest vuoto è
un esito legittimo (`digests.status = 'skipped_empty'`), non un fallimento.

**Il primo digest non aspetta lo slot.** `calcola_slot` dà la prossima
occorrenza dell'orario scelto: fino a un giorno per un quotidiano, fino a un
**mese** per un mensile. Chi finiva l'iscrizione restava quindi settimane
senza vedere niente, proprio nel momento in cui aveva appena consegnato il
proprio CV ed era disposto a giudicarci. Alla prima scrittura delle
preferenze `next_digest_at` diventa `now()` — ma **solo se il digest può
davvero nascere**: CV attivo e almeno una ricerca attiva, altrimenti si
programmerebbe un fallimento invece di una consegna. Dal secondo in poi
comanda la frequenza scelta.

**La frequenza può essere della singola ricerca.** `users.next_digest_at` è la
scadenza delle ricerche ereditate; `user_clusters.next_digest_at` quella di un
override, con ora e fuso che ricadono sull'account quando sono `NULL`.
`utenti_dovuti` include l'utente se almeno una delle due categorie è dovuta e
`_slot_digest` sceglie la prima scadenza effettiva per `scheduled_for` e retry.
Il funnel valuta soltanto gli UUID ammessi; se lo slot globale è dovuto include
anche tutte le ereditate. Offerte condivise restano una sola valutazione e una
sola voce in `digest_items`, ma ogni item conserva gli UUID eleggibili.

`_rischedula` tratta le categorie separatamente: un override non avanza una
scadenza globale non dovuta. `last_digest_at` cambia soltanto per le ricerche
con almeno un elemento davvero incluso; una ricerca presente senza elementi non
risulta consegnata. Prima del primo contenuto, `skipped_empty` riprova il giorno
dopo anche con frequenza mensile. Il dry-run annulla tutte queste scritture.

Nell'API nessun campo di scheduling nel PUT significa conservazione completa di
override e scadenza; altrimenti la nuova pianificazione deve essere esplicita e
coerente (`frequency` obbligatoria). `frequency: null` ripristina l'eredità, non
la scadenza globale. `next_digest_at` e `last_digest_at` sono read-only.
`GET /me` espone come `prossimo_digest` il minimo delle scadenze effettive senza
riscrivere quella globale; `ultimo_digest` è invece il massimo delle consegne.
Il cambio di ora o fuso account ricalcola soltanto gli override con quel campo
`NULL`, mai i valori espliciti.

Chiusura e rischedulazione formano un solo commit. Se restano `digest_items` in
un pending/failed, la consegna è già provata: il recupero chiude `sent` senza
rispedire né ricreare rank e lascia gli extra al prossimo slot. Lo stesso vale
per uno `skipped_empty` con item da riparare. `next_digest_at` si aggiorna solo
se scadenza e configurazione lette dal worker sono ancora correnti; `last` è
monotono. Così pause, riattivazioni, retry stale e cambi API durante il giro non
duplicano consegne e non lasciano una ricerca ferma sullo stesso slot.

Con il cron orario (`10 * * * *`) questo significa **entro l'ora**, ed è ciò
che il sito promette nello Step 3. Se un giorno la riga dovrà dire «entro
pochi minuti», è il cron che va stretto, non il testo.

Il worker (`nivult.matching.worker`, orario via `deploy/digests.sh`) itera sugli
**utenti dovuti**, non sui cluster: il corpus è condiviso, il giudizio no. È
tutto riprendibile — un'offerta già valutata non si ripaga, un match passato e
mai spedito viene recuperato dal digest successivo — e il consumo del budget di
valutazione è per offerta, non anticipato: un errore a metà digest non butta via
la dotazione. `jobs_evaluated_count` conta le valutazioni che alimentano il
digest (quelle del run più le recuperate), non solo quelle appena pagate.
I guasti di consegna sono contati per canale in
`users.delivery_failures_by_channel`: un esito azzera o incrementa solo il
canale interessato.

### App nativa e brand configurabile

Nel canale `app` la consegna è la pagina del digest nell'app, alimentata da
`digest_items`; la push Expo è soltanto l'avviso successivo e un suo errore non
invalida il digest. L'API accetta token Expo validi (massimo 200 caratteri),
con un tetto di **10 dispositivi per account**. L'invio usa chunk da **100**,
elimina i token `DeviceNotRegistered` e non propaga errori al worker.

Mavult usa lo stesso `nivult.api.app:app` con identità configurata da ambiente:
il provisioning imposta `PRODUCT_NAME=Mavult`, `SERVICE_NAME=mavult-api`,
`SITE_URL`, `SUPPORT_EMAIL`, `NATIVE_CALLBACK`, `CORS_ORIGINS` e
`DEFAULT_DELIVERY_CHANNELS=app`. `B2B_ENABLED=0` chiude tutta la superficie B2B
con 404; anche in assenza della variabile, `PRODUCT_NAME=Mavult` ha default B2B
spento. I default Nivult restano `email` e B2B attivo. Brand, link, supporto e
testi di consegna seguono la configurazione, senza rimandi all'altro prodotto.

### WhatsApp: la verifica aziendale NON è la porta d'ingresso

**È l'errore da non rifare, ed è facile farlo**: `health_status` risponde
`can_send_message: LIMITED` con l'errore `141010 The Business has not passed
business verification`, e la parola *LIMITED* accanto a *verification* si
legge come «bloccato finché non ti verifichi». Non è così.

| | Senza verifica | Con verifica |
|---|---|---|
| Si può mandare | **sì, da subito** | sì |
| Destinatari unici / 24 h | **250, per sempre** | 1.000 → 10.000 → 100.000 → illimitato |
| Modelli | 250 | di più |
| Numeri | 2 | di più |

**La verifica alza i tetti, non concede l'accesso.** Serve a crescere: senza,
si resta a 250 al giorno e non si sale mai; con, i gradini salgono da soli
usando metà del tetto in sette giorni con qualità alta. Sono documenti
societari in Meta Business Manager, 2–5 giorni lavorativi.

**Per noi 250 destinatari unici al giorno bastano fino a ~250 utenti Ultra
con digest quotidiano** — molto oltre il punto in cui avremo la partita IVA.
Quindi la verifica non è sulla strada del primo iscritto: è sulla strada del
duecentocinquantunesimo.

**Cosa invece è obbligatorio anche senza verifica:**

- **modelli approvati da Meta** per ogni messaggio che apre una
  conversazione — approvazione in poche ore, poi il modello si riusa;
- **consenso esplicito dell'utente**, che nomini WhatsApp e Nivult;
- **privacy policy pubblicata** (c'è);
- **numero dedicato**, non attivo sull'app WhatsApp normale.

**Il vincolo vero non è la verifica, è il punteggio qualità.** Blocchi e
segnalazioni di spam congelano o abbassano i tetti a prescindere da quanto
sei verificato. Per questo il consenso esplicito e la gestione automatica
delle parole di disiscrizione (`STOP`, `UNSUBSCRIBE`) sono **obbligatori,
non opzionali**: sono ciò che tiene in piedi il canale, non una cortesia.

**Fornitore scelto: Zernio** — *poi chiuso il 30/09/2026.* Dal 04/10/2026
il canale è **self-hosted: wuzapi** (whatsmeow, Go) in Docker sul N5, col
numero WhatsApp Business nostro (+39 352 099 3870). Niente template Meta,
niente finestre di 24 ore, niente costo a messaggio: il digest è testo
libero, come Telegram. I messaggi in arrivo arrivano via webhook al
ricevitore `deploy/wa-webhook.py` (container `wa-webhook` sul N5) che li
scrive in `nivult_ats.wa_inbox`; il digest la legge in pull.
Configurazione sul server: `WUZAPI_URL` (http://100.119.200.7:8078),
`WUZAPI_TOKEN`, `WUZAPI_NUMBER`. **Lezione misurata il 04/10: un messaggio
a freddo da numero nuovo fa scattare il reachout-timelock di WhatsApp (6h
di companion bloccati + logout). Si scrive solo a chi ci ha scritto primo
— che è già il design del collegamento (l'utente manda «NIVULT <gettone>»
per primo).** Via di mezzo tentata e scartata: Evolution API — la stabile
v2.3.7 non accoppia più col protocollo attuale (issue 2696) e la 2.4 è a
licenza.

Stato al 2026-08-27 (era Zernio): numero **+1 646 914 3141** connesso, nome
visualizzato **Nivult**, `TIER_250`, Direct Send spento. Superato: quel
numero non esiste più.

⚠ **Nessun lavoro su WhatsApp finché non serve.** È il canale dell'Ultra e
non abbiamo ancora utenti. Email e Telegram coprono tutto, e Telegram è
gratis su tutti i piani. *(04/10/2026: il canale è pronto — il numero si
ri-accoppia quando serve traffico vero.)*

### SMS: provato sul campo e scartato

**Misurato il 2026-08-26 con Zernio, mittente alfanumerico `Nivult`, verso un
Vodafone Italia.** Due invii, otto centesimi di dollaro l'uno:

| Messaggio | Esito |
|---|---|
| 126 caratteri, **senza link** | **arrivato** |
| 84 caratteri, **con `https://nivult.com/it`** | **mai arrivato** |

Pagati entrambi. È il comportamento tipico dei filtri italiani sull'A2P: un
mittente alfanumerico non registrato che porta un URL viene scartato dalla
rete, e **l'addebito resta**. Zernio dichiara «nessuna registrazione
necessaria», il che significa rotta grigia — e le rotte grigie si fermano
esattamente sui messaggi con link.

Non è solo un problema di consegna. Anche funzionando, l'SMS perdeva:

| | Costo | Contenuto |
|---|---|---|
| WhatsApp (template `UTILITY`) | 0,055 € | il digest intero |
| SMS | 0,074 € | 160 caratteri + un link |

**Il 35% in più per un ventesimo del contenuto**, e senza garanzia che il
link sia toccabile — da mittente alfanumerico molti telefoni non lo rendono
cliccabile. Siccome tutto il senso dell'SMS era «tocca e leggi il digest»,
senza link non serve a niente.

*Se qualcuno riproporrà l'SMS come canale economico: non lo è, ed è stato
misurato, non ipotizzato. L'unica variante non provata è un numero mittente
vero al posto del nome — che però in Italia da Zernio si compra solo come
fisso, e un fisso di Matera come mittente di un digest è peggio del
problema.*

**Chi manda deve sapere se è arrivato.** Zernio non espone lo stato di
consegna in lettura: `message.delivered` e `message.failed` arrivano **solo
via webhook**. Senza webhook registrato abbiamo pagato un messaggio perso
senza accorgercene, ed è così che si scopre un canale rotto settimane dopo.
Vale per qualunque canale a pagamento aggiungeremo.

**La lingua del digest si GENERA, non si traduce** — e da agosto 2026 è
implementato. `users.locale` (migrazione 0046, default `en`, CHECK sulle nove
lingue del sito) viene letta in tre posti: il template dell'email
(`delivery/testi.py`, nove lingue scritte a mano, chiavi verificate allineate),
il magic link, e **il prompt di GLM**, dove la motivazione nasce direttamente
nella lingua del lettore. Il parametro sta nel prefisso e non rompe la cache:
il prefisso è comunque per utente, e la lingua pure.

La lingua arriva dal sito: alla nascita dell'account (la pagina da cui è
stato chiesto il link), dall'onboarding col resto delle preferenze, e dal
selettore quando c'è una sessione. `user_cvs.languages` è un'altra cosa —
sono le lingue che il *candidato parla*, estratte dal CV.

Due dettagli che non sono dettagli: il tedesco vuole la data ordinale
(«26. August») e il polacco ha tre plurali (1 oferta, 3 oferty, 5 ofert, 22
oferty) — il template li sa. **Un template che li sbaglia dice al lettore
che il prodotto è tradotto a macchina, che è esattamente ciò che la
generazione diretta vuole evitare.**

**Gli annunci restano nella loro lingua.** Titolo, azienda e città arrivano
dall'offerta e non si toccano: ci si candida nella lingua in cui l'annuncio è
scritto, e tradurre il titolo renderebbe l'offerta irrintracciabile sul sito
dell'azienda.

## Dati del fornitore (Fantastic.jobs)

**Sempre presenti (100%)** — si può fare affidamento su questi campi:

`id`, `url`, `title`, `organization`, `date_posted`, `source`, `locations`/`cities`/
`countries_derived`, `domain_derived`, `org_linkedin_slug`, e i campi AI:
`ai_job_language`, `ai_visa_sponsorship`, `ai_work_arrangement`, `ai_experience_level`,
`ai_employment_type`, `ai_working_hours`, `ai_key_skills` (lista), `ai_keywords` (lista),
`ai_taxonomies_a` (lista di famiglie professionali), `ai_requirements_summary`,
`ai_core_responsibilities`.

**Parziali — trattare sempre come opzionali (nullable, mai obbligatori in nessuna logica):**

| Campo | Copertura |
|---|---|
| `salary` | <30% |
| `date_valid_through` | 15% |
| `ai_education` | 76% |
| `organization_logo` | 40% |
| `ai_work_arrangement_office_days` | 16% |

## Infrastruttura

- VPS **Hetzner** (Helsinki), Ubuntu 24.04
- **Postgres 17 + pgvector** in Docker su `/opt/nivult`, in ascolto **solo su 127.0.0.1**
- Backup notturni automatici
- Stringa di connessione in `/opt/nivult/.env` **sul server** (non nel repo)

## Regole tecniche

- **Python.**
- **Migrazioni versionate** per lo schema. Mai modifiche manuali al database.
- **Tutto in UTC.** Il database è impostato su UTC; il fuso dell'utente serve
  solo a calcolare l'orario di invio.
- **Due connessioni, due ruoli.** `DATABASE_URL` è l'applicazione
  (`nivult_app`, solo DML); `MIGRATOR_DATABASE_URL` è il runner di migrazioni
  (`nivult_migrator`, con DDL). In sviluppo la seconda ricade sulla prima,
  perché c'è un ruolo solo.
- **Niente float sui soldi.** I costi sono interi in milionesimi (`cost_micros`).
- **Chi verifica che qualcosa sia stato scritto deve leggere da un'altra
  connessione.** Sulla stessa connessione si vede anche il non-committato: è
  così che il bug dei savepoint era passato inosservato. `check_modules.py` usa
  un testimone separato, in autocommit — senza autocommit resterebbe *idle in
  transaction* trattenendo lock, e il `TRUNCATE` di pulizia lo aspetterebbe per
  sempre.
- **I cicli a lotti vogliono una connessione dedicata.** `psycopg.Connection.transaction()`
  apre un SAVEPOINT invece di una transazione se una è già aperta: i lotti non
  verrebbero committati e un rollback del chiamante butterebbe via tutto in
  silenzio. `nivult.gdpr` e `nivult.retention` committano esplicitamente dopo
  ogni lotto e rifiutano una connessione con una transazione già in corso.
- **Nessuna chiave o password nel codice.** Solo variabili d'ambiente.
  `.env` sempre in `.gitignore`.
- **Conservare il JSON grezzo** di ogni offerta in una colonna `jsonb` accanto alle
  colonne estratte, così un domani non servono migrazioni per campi nuovi.
- **Il CV è un dato personale:** prevedere cancellazione su richiesta,
  e **non loggarne mai il contenuto**.
- **Budget crediti per cluster con circuit breaker:** nessun cluster può superare la
  sua quota giornaliera.

## Decisioni di architettura

Queste sono state decise e non vanno riaperte senza motivo.

### Ingestione cluster-first, matching user-first

La condivisione si ferma al corpus: l'ingestione scarica una volta per cluster,
ma il worker dei digest itera sugli **utenti dovuti**. Filtri, `_wants`, soglia,
budget e anti-ripetizione sono personali; non esistono più nel percorso attuale
la ricerca ibrida e il reranker cluster-first descritti in precedenza. Il
prescore opzionale riduce le chiamate dentro il singolo digest, senza spostare la
personalizzazione sul cluster e senza decidere il punteggio finale.

### Ricerca vettoriale — ANN globale e filtri personali

Il retrieval v3 lavora in due fasi. Prima seleziona gli ID più vicini al profilo
sull'intero `job_embeddings`, senza join né predicato sul modello che impedirebbero
al planner di usare HNSW. Poi rilegge soltanto quegli ID con tutti i filtri del
funnel: cluster, paese, anti-ripetizione, preferenze, seniority e lingue. Il join
successivo impone il modello E5 corretto e ordina per distanza; il limite di 300
candidati si applica solo dopo anche i filtri testuali, non prima.

L'overfetch parte da 300 e raddoppia se le lingue o gli altri vincoli lasciano
troppo pochi candidati. `hnsw.ef_search` segue l'ampiezza richiesta fino a 1000 e
viene ripristinato dopo la query. Se il margine non è raggiungibile entro quel
limite, il worker rifa l'intero funnel senza ANN: non presenta un campione più
povero come se fosse equivalente. La stessa via d'uscita vale per errori del
servizio o del database. Copertura minima: 98% di hash aggiornati per ogni cluster.

**Perché non una sola query col join.** Misurato su Postgres 17.11 + pgvector
0.8.6, il filtro `JOIN job_clusters`, una subquery `IN`, `EXISTS` o un array di
cluster fa rinunciare al planner all'HNSW e scandire tutti gli embedding. Anche il
predicato testuale sul nome del modello ha mostrato questo effetto nel banco reale.
La query globale senza filtri usa invece `job_embeddings_hnsw_idx`; per il secondo
passaggio il planner può usare la primary key sui soli ID selezionati. Su un corpus
piccolo può ancora scegliere la scansione esatta perché costa meno: è una scelta
del planner, non una perdita di recall. Su corpus grandi il primo stadio evita la
scansione completa a ogni digest.

`hnsw.iterative_scan` agisce solo dentro una scansione HNSW già scelta, non è una
rete di sicurezza contro una query malformata. Il gate vero è la recall misurata:
il banco sintetico supera 1.500 offerte e il banco reale confronta la top 150 per
profilo, paese e fonte. Se in futuro molti modelli divideranno lo stesso indice,
si valuterà una tabella o partizione per modello soltanto dopo una nuova misura di
latenza e recall; non si sposta il filtro personale nella query globale.

### `matches` non è partizionata, ed è deliberato

In Postgres una UNIQUE su tabella partizionata deve contenere tutte le colonne
della chiave di partizionamento. Partizionando per mese, l'unica UNIQUE ammessa
sarebbe `(user_id, job_id, evaluated_at)` — che **consente** ciò che dobbiamo
vietare: la stessa offerta rimandata allo stesso utente il mese dopo. Un vincolo
che sembra protettivo e non protegge è peggio di nessun vincolo.

**Migrazione futura**, quando la tabella diventerà ingombrante: scindere in
`matches` partizionata per mese (punteggio, motivazione, token — il materiale
pesante e potabile) più `user_job_seen (user_id, job_id, first_evaluated_at)`
non partizionata, che tiene l'anti-ripetizione. Stesso numero di righe ma molto
più stretta, quindi si può conservare per sempre mentre il testo si pota.

### Ingestione

- **L'appartenenza al cluster viene dalla query che ha trovato l'offerta**, non
  da un campo dell'offerta. Le fonti nazionali non hanno `ai_taxonomies_a` — usano
  ROME e la classificazione della Bundesagentur — e non costruiamo una mappatura:
  interroghiamo la fonte coi termini del cluster e ciò che torna appartiene a
  quel cluster. È già il verso in cui lavora il worker cluster-first.
- **I campi AI mancanti si riempiono a regole, mai con un LLM.** France Travail dà
  `experienceExige` e `typeContrat`, e da lì si derivano `ai_experience_level` e
  `ai_employment_type`. Dove non c'è equivalente si lascia `NULL`: meglio un campo
  vuoto che un valore inventato su cui poi si filtra.
- **Quando arriveremo al funnel, un filtro su campo `NULL` dev'essere una
  decisione esplicita**, non un effetto collaterale.
- **La canonicalizzazione degli URL usa una denylist di parametri**, non una
  allowlist. Moltissimi career site identificano l'offerta proprio con un
  parametro di query (`?jobId=`, `?gh_jid=`): una allowlist li ridurrebbe tutti
  allo stesso `canonical_url`, che essendo UNIQUE significa scartarli come
  duplicati. `check_urls.py` blocca questo caso.
- **Gli scarti in normalizzazione si contano e si riportano.** `FetchResult.skipped`
  arriva fino al riepilogo del runner. Una perdita silenziosa in ingestione non
  si nota finché qualcuno non conta a mano, e a quel punto va avanti da
  settimane. È così che sono emersi gli URL senza schema.
- **`canonicalize` ripara gli URL senza schema** (`www.acme.se` →
  `https://www.acme.se`), ma solo se ciò che resta è un nome di dominio
  plausibile. I datori li scrivono così, e rifiutarli perdeva offerte vere.
- **La paginazione la guida il runner, non il client.** Il tetto giornaliero sta
  nel database e i client devono restare senza database, o il probe smette di
  funzionare. Il runner chiede `cluster_try_consume` prima di **ogni** pagina e
  registra ogni pagina in `api_usage`: una fonte che raddoppia le chiamate senza
  raddoppiare i risultati va vista subito.
- **L'offset avanza sui record RICEVUTI, non su quelli normalizzati.** Contando
  solo i normalizzati, ogni scarto sposterebbe la finestra e salterebbe
  un'offerta buona a ogni pagina.
- **`fetch_complete` richiede che TUTTI i termini della fonte siano completi.**
  L'ultima pagina di ciascun termine deve avere esaurito i risultati, senza
  errori o stop di budget; limite di scorrimento, tetto giornaliero e rete sul
  numero di pagine rendono la fetch troncata. Solo una fetch completa fa
  avanzare il cursore della coppia cluster-fonte e permette di dedurre le
  scadute; un termine incompleto ferma quel cursore senza bloccare gli altri.
- **Ogni offerta ha il suo SAVEPOINT.** Una riga rifiutata dal database viene
  contata in `rifiutate_dal_db` e non annulla le altre offerte della pagina.
  Contatori e `newest` includono soltanto le scritture riuscite; usage e
  conciliazione delle richieste reali (`client.attempts`) restano registrati.
- **Il dry-run non persiste niente.** Scarica e normalizza, ma non scrive
  offerte, run, budget, `api_usage` o cursori e non avvia la deduplica. Le fonti
  a pagamento vengono saltate, salvo `--allow-paid`: con quel flag la chiamata e
  il costo del fornitore sono reali e compaiono nel riepilogo, ma i budget
  locali non vengono addebitati.
- **La deduplica morbida gira DOPO tutti i cluster, mai durante.** Un'offerta
  arrivata da un cluster può essere il duplicato di una arrivata da un altro, e
  deciderlo a metà strada sceglierebbe l'originale in base a chi è passato
  prima. Vince il `link_kind` più basso di rank, poi chi è arrivato prima, poi
  l'id: senza uno spareggio deterministico due esecuzioni sugli stessi dati
  potrebbero scegliere originali diversi.
- **Le offerte senza datore dichiarato sono escluse dalla deduplica morbida.**
  Senza `organization` il fingerprint resta titolo + città + settimana, e due
  aziende diverse che entrambe nascondono il nome collasserebbero in una. Il
  caso si è presentato al primo campione reale.
- **Lo sweep delle scadute richiede `ingestion_runs.fetch_complete`.** Se una
  fetch è stata troncata dal limite di pagina, l'assenza di un'offerta non
  significa che sia scaduta: significa che non siamo arrivati a leggerla.
- **Il backfill è di due settimane e ha una dotazione sua.** Un cluster mai
  scaricato prende 14 giorni di storico — non un mese: **un'offerta di tre
  settimane fa è spesso già chiusa, e un primo digest pieno di annunci morti è
  il peggior inizio possibile.** La dotazione è separata dal tetto giornaliero
  (`clusters.backfill_*`), altrimenti il primo giro di ogni cluster nuovo
  aprirebbe il breaker e resterebbe a metà.

  **Non è un'esenzione dai soldi:** `provider_budget` continua a valere. Il
  backfill è esente solo dal tetto giornaliero del cluster, che serve a
  un'altra cosa — accorgersi di una query impazzita.

  Si chiude da solo quando ha visto tutto, oppure quando la dotazione finisce:
  nel secondo caso `backfill_truncated` resta a `true` e `verify_schema.py` lo
  segnala, perché quel cluster parte con uno storico incompleto e va saputo.

  ⚠ **Su Fantastic 14 giorni costano come 30.** Gli scaglioni di `time_frame`
  sono `1h/24h/7d/1m/6m`: non esiste "due settimane", quindi si chiede `1m` e
  si scarta il resto — ma i crediti si pagano **per offerta restituita**, non
  per offerta tenuta. Da decidere quando accenderemo Fantastic: o si accetta di
  pagare il doppio del backfill, o per quella fonte si usa `7d`.
- **Due budget, non uno.** `cluster_daily_budget` protegge dalla singola query
  impazzita; `provider_budget` protegge la fattura. Sono cose diverse: venti
  cluster ciascuno entro il proprio tetto giornaliero possono esaurire le 20.000
  offerte mensili di Fantastic in pochi giorni senza che nessun breaker per
  cluster scatti. Le quote stanno in `provider_quotas`; un tetto a `0` significa
  fonte gratuita, contabilizzata ma mai bloccante.
- **Su Fantastic il costo non è noto prima della chiamata.** Scala **un credito
  per offerta restituita**, non per richiesta. Il ciclo è
  **riserva-poi-concilia**: si riserva il caso peggiore (la dimensione di
  pagina), si chiama, e `settle_credits` restituisce la differenza. Il verso
  conta — riservare poco e aggiustare in su lascerebbe una finestra in cui due
  worker paralleli sforano entrambi credendo di stare nel tetto.
- **Il cluster è una famiglia, le fonti lo interrogano ciascuna a modo suo.**
  `clusters.family` è un valore di `job_families` (la tassonomia del fornitore),
  con FK: **non è di per sé un termine di ricerca**. Per le fonti senza
  tassonomia, `cluster_source_queries` può contenere più termini configurati
  (famiglia e ruoli): la chiave è `(cluster_id, source, query)` e il runner
  interroga tutti i termini in ordine, dentro un solo run per fonte. Non crea
  termini dai filtri dei singoli utenti. Le fonti con tassonomia chiedono invece
  la famiglia direttamente. `cluster_coverage_v` resta per cluster-fonte,
  aggrega tutti i termini e segnala quando nessuno rende la fonte interrogabile.
- **L'agenzia dichiarata dalla fonte vince sulla nostra lista.**
  `org_linkedin_recruitment_agency_derived` ha copertura **100%** e su un giro
  reale ha riconosciuto **95 agenzie che i nostri pattern avrebbero mancato** —
  «Newslot Recrutement», «Atomic HR», «GE IROISE»: piccole società di selezione
  locali, che una lista mantenuta a mano non potrà mai enumerare. Un
  `declared = false` però **non** annulla la lista: la fonte può non riconoscere
  un'agenzia che noi conosciamo, e le due evidenze si sommano.
- **In chiamata vanno SOLO paese e famiglia.** Tutti i filtri personali restano
  nel funnel. Un filtro spinto in chiamata restringe il corpus **condiviso**, e
  le offerte non scaricate ieri non tornano quando domani si iscrive qualcuno
  con preferenze più larghe. **Il risparmio di crediti non vale un archivio che
  dipende da chi era iscritto quel giorno.** Nel funnel un filtro costa zero e
  non lascia buchi.
- **Un cluster si chiede per TASSONOMIA, non per titolo.** `ai_taxonomies_a` non
  è solo un campo di risposta: è un **parametro di ricerca**, e cattura la
  famiglia professionale in qualunque lingua invece di costringerci a rincorrere
  i sinonimi. Misurato su 14 giorni:

  | Paese | `title='Human Resources'` | `ai_taxonomies_a='Human Resources'` |
  |---|---|---|
  | DE | 43 | 1.220 |
  | FR | 9 | 744 |
  | IT | 8 | 131 |

  I valori sono in `job_families`: 33 verificati. `ai_taxonomies_a_primary`
  esiste e restringe alla tassonomia principale, se servirà precisione.
- **L'arricchimento è opt-in solo su alcuni canali.** Su `active-ats` (e
  `modified-ats`) serve il flag; su **`active-jb`** — il canale board: LinkedIn,
  Wellfound, Y Combinator — i campi azienda ci sono **sempre**, perché
  l'organizzazione LinkedIn è letta direttamente dal board. *Verificato: una
  chiamata a `active-jb` senza flag riporta 17 campi `org_*`.* Serve il giorno
  in cui useremo quel canale — che oggi non usiamo, perché `link_kind` lo
  classificherebbe `job_board`.
- **`ats-organizations-advanced` non ci serve, e comunque non l'abbiamo.**
  Aggiunge Crunchbase, Glassdoor e serie storiche: dati da analisi di mercato,
  non da digest. Il Basic copre tutto ciò che usiamo. *Verificato: il nostro
  piano risponde `403`, come per `modified-ats`.* Esiste invece
  **`ats-organizations`**, che il piano accetta: è la strada se un giorno
  servirà una tabella `organizations` in cache.
- **Lo snapshot aziendale si aggiorna una volta al MESE**, il primo del mese
  alle 02:00 UTC. *Solo documentato, non verificabile in una sessione.* Conta
  per una eventuale cache: il ritmo di aggiornamento è mensile, non giornaliero,
  quindi rinfrescarla ogni notte spenderebbe chiamate per rileggere gli stessi
  dati.
- **L'arricchimento è OPT-IN.** Senza `include_basic_organization_details=true`
  la risposta ha 49 campi, con il flag 69 — fra cui `org_linkedin_size`,
  `org_linkedin_headcount`, `org_linkedin_industry` e
  `org_linkedin_recruitment_agency_derived`. Non costa crediti in più.
- **`time_frame` è obbligatorio sulla ricerca** e accetta solo `1h/24h/7d/6m`
  (non `1m`, che invece `count` tollera). Gli scaglioni sono grossolani, quindi
  si accompagna con `date_posted_gte`, che restringe dentro lo scaglione: `6m`
  dà 6.775 offerte, `6m` più la data ne dà 2.003. Siccome i crediti si pagano
  sulle offerte **restituite**, la data esatta è ciò che evita di pagare sei
  mesi per averne due settimane.
- **Fantastic dichiara la quota negli header**, e vanno creduti più delle nostre
  stime: `x-api-jobs-this-request` è il costo esatto della chiamata,
  `x-api-jobs-remaining` e `x-api-requests-remaining` sono il residuo reale. Il
  client usa il primo per la conciliazione — se un giorno la tariffa cambia,
  quell'header lo dice e un conteggio di record no. `x-api-jobs-remaining`
  sembra aggiornarsi con ritardo: va bene per un controllo di deriva
  periodico, non per decidere una singola chiamata.
- **Fantastic restituisce i paesi per NOME** ("Germany"), mentre France Travail
  dà "FR" e Arbetsförmedlingen "SE". Il client converte in ISO: mescolarli in
  `jobs.countries` romperebbe ogni filtro per paese in silenzio — la riga c'è,
  ma nessun `WHERE` la trova.
- **La fetch a pagamento non si chiama senza un sì esplicito, ogni volta.**
  I crediti sono una quota mensile condivisa con l'ingestione vera, che è il
  prodotto: spenderli per lavori di contorno la erode in silenzio, e chi paga
  non se ne accorge finché non mancano dove servono. Il permesso **non si
  deduce** dal fatto che una funzione è stata approvata — è l'errore fatto il
  2026-08-25, 400 crediti per costruire la striscia dei loghi del sito senza
  chiedere prima.

  Fantastic e' pensionato: runner, sweep e probe non lo chiamano piu'.
  `/active-ats-count` e `/expired-ats` restano solo riferimenti storici, non
  operazioni da schedulare. Il permesso prima di una spesa continua a valere
  per ogni altra fonte a pagamento.

  *Nota per il sito: il filtro `organization` è a corrispondenza ESATTA sulla
  stringa dell'ATS — `Bosch` dà 0, `Bosch Group` dà 554. Una lista di aziende
  scritta a mano è muta senza darne segno.*
- **`count()` è OBBLIGATORIA prima di ogni scarico a pagamento.**
  `active-ats-count` costa 1 richiesta e zero crediti Jobs: su un piano a
  consumo, sapere quanto costerebbe una fetch prima di averla pagata vale più
  di una pagina di risultati. Un `fetch` su Fantastic senza `count` che lo
  precede è un errore, non una scorciatoia.
- **Il rate limit è una risorsa scarsa quanto i crediti.** Superarlo non costa
  denaro, costa un ban: da qui `clusters.daily_request_cap` e il token bucket per
  fonte. Ogni chiamata finisce in `api_usage`, anche quelle gratuite, perché una
  fonte che degrada va vista prima che diventi un problema.
- **Il fingerprint della deduplica morbida usa l'azienda, non il dominio.** Su un
  ATS condiviso (`aplitrak.com`, `varbi.com`, `greenhouse.io`, `lever.co`) il
  dominio identifica il fornitore del software, non chi assume: due aziende
  diverse collidevano e una veniva scartata come duplicato. Include anche la
  città, perché in una deduplica morbida un falso positivo fa sparire
  un'offerta vera mentre un falso negativo lascia solo una riga in più — meglio
  precisione che copertura.
- **Le agenzie si etichettano, non si filtrano.** `jobs.employer_kind` vale
  `direct` o `staffing_agency`, derivato da trigger a partire da
  `staffing_agency_patterns`. Diventerà un filtro utente nel funnel: c'è chi le
  agenzie le vuole e chi no, e sono due preferenze entrambe legittime.
  **Buttare dati in ingestione è irreversibile, etichettarli no.**

  La lista sta in tabella e non in codice per un motivo preciso: se fosse in
  codice, aggiungere un'agenzia domani non riclassificherebbe le offerte già
  ingerite. Il ciclo è `INSERT` + `SELECT reclassify_employers()`, senza
  rilascio. `verify_schema.py` segnala se le etichette si sono disallineate
  dalla lista.

  Il confronto è a **confine di parola**, non contenimento: "Randstadt Bakery"
  non è Randstad, e un'etichetta sbagliata su un datore vero è peggio di
  un'etichetta mancante. Per la stessa ragione i pattern hanno un minimo di 4
  caratteri, e parole comuni come "actual" non entrano da sole.

  **Tre valori, non due.** `undisclosed` quando la fonte non espone il nome del
  datore — il 5% delle offerte francesi. Due regole per il digest, da applicare
  quando ci arriveremo:

  **La preferenza è dell'utente, e va esposta.** `user_clusters.accepted_employer_kinds`
  esiste perché il motore la preveda; **l'onboarding del sito e il pannello
  preferenze li fa l'altro repo**. Requisito di prodotto: la scelta si fa in
  onboarding e resta modificabile dal pannello, non è una tantum. Il default
  accetta tutti e tre i tipi — restringere è una scelta esplicita dell'utente,
  mai un effetto collaterale.

  1. **Su `undisclosed` non si stampa mai un nome.** Si mostra l'etichetta
     «datore non dichiarato». Una stringa di ripiego spacciata per azienda è
     una bugia all'utente, ed è il motivo per cui `organization` ora può essere
     `NULL` invece di contenere un segnaposto.
  2. **A parità di punteggio l'ordine è `direct` → `staffing_agency` →
     `undisclosed`**, da `employer_kinds.rank`, come per `link_kinds`.

  **La lista è incompleta per costruzione.** Misurata su 796 datori reali
  copriva il 15,7%, salita al 25,4% dopo le aggiunte della 0015. Non arriverà
  mai al 100%: va rivista quando i dati mostrano nomi nuovi.
- **France Travail non dà mai link diretti.** Misurato su 1050 offerte in 7
  query: `origineOffre.origine` vale `1` nel 100% dei casi, cioè l'annuncio è
  ospitato da France Travail e non esiste URL di partner. Per la Francia la
  fonte dei `career_site` è quindi Fantastic: France Travail è un complemento
  che allarga la copertura, non la sostituisce. Ogni offerta francese porterà
  l'etichetta «via France Travail», e a parità di punteggio starà sotto un
  `career_site`.
- **`experienceLibelle` di France Travail vale più del codice.** `experienceExige`
  ha tre valori (`D`/`S`/`E`) che non bastano a scegliere uno scaglione, ma
  `experienceLibelle` porta gli anni reali ("2 An(s)", "7 An(s)"): da lì
  `ai_experience_level` si mappa sul 100% del campione, senza LLM. `S` ed `E` da
  soli restano `NULL`: dicono che serve esperienza, non quanta.
- **`trancheEffectifEtab` è la dimensione azienda**, che avevamo dato per non
  disponibile. C'è su France Travail. Non basta a riabilitare il filtro
  `user_clusters.company_sizes` — servirebbe su tutte le fonti — ma va ricordato
  quando ci torneremo.
- **Arbetsförmedlingen dà il segnale di rimozione nativo.** Lo JobStream espone
  `removed` e `removed_date`, quindi lì la scadenza non va dedotta dall'assenza.
  Il `link_kind` si ricava da `application_details`: se `via_af` è falso e c'è
  un URL, quello è l'ATS aziendale ed è `career_site`; altrimenti si ripiega
  sulla pagina di Platsbanken, che è `national_agency`.

### Logo dell'azienda

Catena di ripiego, in ordine. Fill-rate misurato su 300 offerte reali in
IT/DE/FR:

| | Copertura | |
|---|---|---|
| `org_logo_permalink` | **83%** | fonte principale |
| `organization_logo` | 49% | secondo anello (l'avevamo stimato al 40%) |
| Logo.dev da `domain_derived` | 98% ha il dominio | terzo anello |
| monogramma con le iniziali | sempre | ultimo, non fallisce mai |

I primi due insieme coprono il 94%. Col terzo si arriva praticamente al 100%,
e il quarto chiude il caso residuo senza mai lasciare un buco nel digest.

**Il logo si scarica e si salva UNA VOLTA PER AZIENDA. Mai collegato al volo.**
Nelle email i client bloccano le immagini remote per impostazione predefinita:
un logo collegato a un dominio esterno resta un rettangolo vuoto per la maggior
parte dei destinatari. Va scaricato una volta, salvato, e servito da noi —
il che significa anche che un cambio di logo lato azienda non si propaga da
solo, ed è accettabile.

Una volta per **azienda**, non per offerta: la stessa azienda pubblica decine di
annunci, e scaricare lo stesso file ogni volta sarebbe sprecato. La chiave
stabile è `org_linkedin_slug` (96%), con `domain_derived` (98%) come ripiego.

### Filtri promessi all'utente

In `user_filters`, con il fill-rate misurato accanto. Promessi: modalità di
lavoro, esperienza, tipo di contratto, lingua, sponsorship del visto, agenzie —
tutti con campo pieno al 100% — e **dimensione azienda**.

**Filtri per piano (deciso il 2026-08-27, venduto sul sito):** Basic nessuno;
Pro dimensione azienda, seniority, remoto, lingua; **Ultra tutti** — anche tipo
di contratto, visto, agenzie e settore — più `wants`/`target_role`, le parole
libere che entrano nel prompt di GLM. ⚠ **Il funnel oggi non guarda il piano:
applica tutto a tutti.** Va imposto quando arriva il billing, e fino ad allora
regalare più del venduto è l'errore giusto. Il contrario — vendere filtri che
il funnel non applica — non lo è mai stato: per questo la lista del sito
elenca solo filtri che il funnel applica davvero.

Non promessi: **titolo di studio** (48%) e **stipendio come filtro** (24%). Lo
stipendio si **mostra quando c'è**, non ci si filtra: filtrarci nasconderebbe
tre offerte su quattro per assenza di dato, non per scelta dell'utente.

Sulla dimensione azienda, due regole:

1. **Soglie numeriche, non fasce.** `min_headcount`/`max_headcount`, non
   `organization_size`. Il formato delle fasce differisce fra filtro
   (`"2-10"`) e campo (`"2-10 employees"`), e quell'ambiguità ci ha quasi fatto
   concludere che il dato non fosse utilizzabile. Un intero non ha formati da
   sbagliare.
2. **Le offerte senza il dato NON si escludono.** `org_headcount` arriva solo
   da Fantastic: escluderle significherebbe che chi cerca grandi aziende perde
   tutte le offerte francesi e svedesi soltanto perché passate da un'altra fonte.

### Sweep delle scadute

Tre segnali, in ordine di affidabilità:

| Segnale | Stato | Note |
|---|---|---|
| la fonte lo dichiara | `removed` | Fantastic `/expired-ats`, Arbetsförmedlingen JobStream. **Entrambi gratuiti** |
| `date_valid_through` passata | `expired` | Certo ma raro: il campo c'è sul 15% |
| non più vista | `expired` | Deduzione, l'unica che può sbagliare |

**Il terzo vale SOLO dopo una fetch completa.** Su una fetch troncata dal tetto o
dal limite di scorrimento della fonte, l'assenza di un'offerta non significa che
sia sparita: significa che non siamo arrivati a leggerla. Senza questa
condizione si ucciderebbero offerte vive, e sistematicamente quelle dei cluster
più grandi — che sono proprio quelli che si troncano.

`expiry_blind_spots_v` mostra quante offerte stanno in cluster che si troncano:
lì le morte restano attive finché la fonte non le dichiara. È un limite noto,
non un guasto.

`/expired-ats` di Fantastic ha un **terzo vocabolario** di `time_frame`
(`1h/1d/1m/6m`), diverso sia dalla ricerca (`1h/24h/7d/6m`) sia da `count`.
Restituisce una lista di soli id — 3,2 milioni per il mese — a costo zero.

### Retention delle offerte

Offerte con status `expired` o `removed` da più di **60 giorni** spariscono,
jsonb grezzo compreso. **Le offerte `active` non scadono mai**, per vecchia che
sia `date_posted`.

Ma un'offerta già valutata o già inviata non può semplicemente sparire: la
`UNIQUE (user_id, job_id)` su `matches` è l'anti-ripetizione, e `digest_items` è
il registro di cosa un utente ha ricevuto. Quindi due livelli:

| Offerta morta | Trattamento |
|---|---|
| non referenziata (la grande maggioranza) | `DELETE`, con `job_clusters` e `job_embeddings` in cascata |
| referenziata da `matches` o `digest_items` | **lapide**: via `raw`, embedding, `tsv`, testi lunghi, liste; `purged_at` valorizzato |

In entrambi i casi il jsonb grezzo sparisce, ed è il grosso del volume.
Misurato su 3.000 offerte morte con payload realistico, di cui il 20% già
valutate: **da 41 MB a 1,4 MB, il 96%**, con tutti i match conservati.

`purged_at IS NULL` nel predicato dell'indice è anche la garanzia di idempotenza:
una lapide non viene ripresa al giro successivo.

**La lapide conserva `title`, `organization`, `url` e `date_posted`, e non è
negoziabile.** Sono ciò che un utente vede riaprendo un digest di mesi fa:
`digest_items` tiene punteggio e motivazione, ma di quale offerta si parlasse lo
dice solo la riga di `jobs`. Aggiungere uno di questi campi alla lista che
`purge_dead_jobs` azzera renderebbe illeggibile tutto lo storico delle consegne,
in silenzio. Un test in `check_modules.py` lo blocca.

**Prima di cancellare**, `purge_dead_jobs` aggiorna `cluster_month_stats`:
offerte per cluster per mese, con conteggi per stato, copertura del campo
`salary` e vita media. **Nessun riferimento a utenti, per costruzione** — quando
il corpus sparisce restano le statistiche, ma non chi ha visto cosa. I contatori
sono somme e conteggi, mai medie, così i lotti successivi si sommano.

Da mettere in cron una volta al giorno, dopo l'ingestione:
`python scripts/purge_jobs.py`.

### Cancellazione dell'utente

`nivult.gdpr` + `scripts/delete_user.py`. Alla richiesta l'account diventa
subito `deleted`: smette di ricevere digest e non può più chiedere magic link;
tutte le sessioni attive sono revocate, i login token ancora aperti sono
consumati e le chiavi API sono revocate. La stessa chiusura è ripetuta all'inizio
di `execute_deletion`, così anche credenziali legacy non sfuggono. La
cancellazione procede poi a lotti in transazioni brevi, in ordine di dipendenza,
invece di far scattare la cascata delle FK in un colpo solo.
`deletion_requests` sopravvive all'utente come prova di cancellazione, e non
contiene dati personali.

Le righe di `api_usage` non si cancellano: si mette a NULL `user_id`. Il costo
sostenuto resta contabilizzato, l'attribuzione a una persona no.

**Una richiesta non si chiude finché i file su object storage non sono stati
rimossi**, non solo le righe. Le chiavi vengono raccolte prima della
cancellazione e restano in `deletion_requests.pending_storage_keys`.

### Vincoli aperti sui dati del fornitore

- `user_clusters.company_sizes` esiste ma **il funnel non deve applicarlo**.
  **Non più per un limite tecnico, e il fill-rate regge**: `org_linkedin_size`
  è presente sul **97,5%** di un campione di 200 offerte in 4 paesi, e su un
  giro reale sul 96% delle offerte Fantastic. Fantastic espone `org_linkedin_size` e
  `org_linkedin_headcount` con `include_basic_organization_details=true`, ed
  `organization_size` è anche un parametro di ricerca. Ma le fonti nazionali non
  ce l'hanno, e un filtro attivo su una fonte sola darebbe risultati che
  dipendono da **dove è passata l'offerta** invece che da cosa cerca l'utente.
  Riaprirlo è ora una decisione di prodotto.
- `experience_levels` è **confermato**: un'offerta reale di Fantastic riporta
  `5-10`. La scala ipotizzata era giusta. `scripts/verify_schema.py` segnala i valori fuori vocabolario:
  quelli non vengono considerati dai filtri di seniority.
- Il full-text usa la configurazione `'simple'` (nessuno stemming), perché le
  offerte sono multilingua. Il retrieval usa E5 multilingual-large-instruct. La colonna
  `jobs.text_search_config` e il trigger `jobs_derive_fields` sono già
  predisposti per passare a una configurazione per lingua.

### L'API dei clienti B2B (la «porta», 23/09/2026)

Il dataset si vende da `/v1` sulla stessa app del sito: `jobs`, `companies`,
`companies/{ats}/{slug}`, `changes` (il delta feed, `since` obbligatorio),
`coverage` (il manifest
dei fill-rate — l'argomento di vendita dichiarato), `usage`.

Le regole non negoziabili, scritte nel codice e qui:

- **I dati NON vengono dal Postgres di produzione**: un DuckDB ricostruito
  ogni mattina alle 07:40 DAGLI EXPORT (`nivult.api_clienti.aggiorna`,
  in `deploy/cron.sh`), atomico (tmp + os.replace), letto read-only. Il
  builder **aspetta gli export di oggi fino a 60 minuti** e, se mancano del
  tutto, **conserva il db di ieri invece di sostituirlo con tabelle vuote**.
  Vive sul volume dedicato indicato da `API_CLIENTI_DB`, non in un path
  obbligatorio nel codice. Le query lambda usano la sintassi compatibile con
  DuckDB 1.x/2.x (`duckdb>=1.3`). I limiti operativi sono
  `AGG_THREADS=1` e `AGG_MEMORIA=4GB`, riapplicati anche dopo la riapertura
  fra snapshot e flusso; oltre il tetto DuckDB riversa nella sua directory
  temporanea accanto al database. Con 5,36 milioni di offerte e 8,1 GB di
  JSONL compresso, 2 GB si sono dimostrati insufficienti (25/10/2026).
  Il lock `/var/run/nivult-api-clienti-aggiorna.lock` è condiviso fra il
  cron e il recupero manuale, così due builder non scrivono lo stesso tmp.
  **Guardie sullo spazio** (10/12/2026, dopo il disco pieno del 22/09 che
  uccise il checkpointer): un **pre-volo** rifiuta di partire se sul
  filesystem del db non ci sono `dimensione_db × 1,10 + AGG_MARGINE_DISCO_GB`
  (default 15 GB) liberi, e durante il build un **watchdog** ricontrolla ogni
  30 s (`AGG_GUARDIA_INTERVALLO_S`) e fra le fasi, interrompendo la query con
  `con.interrupt()` sotto `AGG_SOGLIA_ABORT_GB` (default 8). In entrambi i
  casi cancella il `.tmp`, lascia il db vivo e esce con
  `stato: "spazio insufficiente: conservato il db precedente"` e codice 2.
- **Chiave nell'header `X-Api-Key`, mai in URL**: in tabella solo lo sha256 e
  la chiave in chiaro si mostra una volta sola. Per gli account del portale
  quota e consumo sono **account-level**: il volume è il massimo fra TUTTE le
  chiavi, revocate comprese; il consumo mensile è la somma su tutte. Revocare
  e ricreare una chiave non azzera né quota né uso. Creazione, revoca e spesa
  passano dal lock `FOR UPDATE` della riga `users`; si spende prima la
  franchigia mensile, poi `crediti_extra`, e addebito e `portale_uso`
  committano insieme. Le chiavi interne con `user_id NULL` restano per-chiave.
- **Entitlement e fail closed.** Gli export full-index `/v1/exports/latest...`
  e `/portale/export/{nome}` restituiscono **403** sui piani self-serve, inclusi
  Scale e Business. `/v1/changes` richiede un abbonamento attivo con almeno
  **100.000 crediti/mese**; le ricariche una tantum non alzano questa soglia.
  Su RapidAPI il delta resta gestito dal piano RapidAPI. Errori del cliente o
  entitlement mancante non addebitano e non producono file. Autenticazione e addebito sono separati, ma
  l'addebito precede sempre la risposta: se il contatore non è disponibile la
  chiamata fallisce chiusa con **503**, senza regalare dati o file.
  `/v1/usage` espone saldo e consumo account-level, non solo quelli della
  chiave presentata.
- **Webhook Creem atomico.** La firma HMAC-SHA256 è obbligatoria; evento,
  saldo, storico acquisti e audit si applicano in UNA transazione e l'id
  evento impedisce doppi effetti sui retry. Sono gestiti `checkout.completed`,
  `subscription.paid`, `refund.created` e `dispute.created`. Rimborsi e dispute
  si ricollegano all'acquisto originale e revocano solo i crediti extra non
  spesi, fino al volume originario e al netto degli storni precedenti, senza
  andare sotto zero e senza cancellare lo storico. Una disputa sospende anche
  l'account (`paused`); un evento non riconciliabile risponde 422, un guasto DB
  503 e non committa effetti parziali.
- **I campi si aggiungono, non si rinominano e non si tolgono mai**: le
  risposte sono le righe dell'export così come sono. Il builder legge i
  .jsonl.gz con `read_json`/`read_csv` nativi; il raw è la riga verbatim
  dell'export, non riserializzata.
- **Il delta distingue `new`, `updated` e `closed`.** Gli aggiornamenti portano
  la fotografia completa e `updated_at`, non soltanto il campo cambiato. Il
  flusso (`novita-*`) si conserva **7 giorni**. Se `since` è anteriore a
  `retention_since`, `/v1/changes` risponde 400 con
  `detail.code = delta_retention_exceeded`, `action = resync` e
  `resync_required = true`: serve un resync completo, non una pagina vuota né
  un nuovo cursore inventato.

### I campi che si vendono, e chi li riempie

Dal 21/09/2026 il magazzino ha i campi che il mercato (Coresignal,
TheirStack) espone e noi non avevamo. Tutto **CPU su Hetzner**: nessun
modello, nessuna GPU, i due demoni di casa restano liberi.

| tabella | modulo | cron | cosa contiene |
|---|---|---|---|
| `offerte_dettagli` | `nivult.ats.dettagli` | 07:00 | livello manageriale, turni, orario, urgenza, benefit (16 tag canonici), testo del salario, scadenza, regione (GeoNames `admin1`), CAP, coordinate, recruiter |
| `offerte_fonti` (vista) | migrazione 21/09 | — | le altre copie della stessa offerta per `duplicate_key` |
| `azienda_tecnologie` (matview) | `deploy/rinfresca-viste.sh` | 07:20 | tecnologie per tenant con prima e ultima comparsa |
| `aziende_dettagli` | `nivult.ats.aziende_dettagli` | 07:40 | fascia dimensionale, sedi, sede principale, descrizione, keywords, forma giuridica, fondazione |
| `aziende_registro` | `nivult.ats.registri_imprese`, `nivult.ats.gleif`, `nivult.ats.gleif_merge` (bulk, marcata `evidence->>'merge'='gleif:bulk'`) | 05:45, 08:35 | sede legale, forma giuridica, identificativo, costituzione, **con la fonte** |
| `kbo_imprese`, `ca_imprese` | `scripts/kbo_carica.py`, `scripts/ca_carica.py` | a mano / 15 s | i registri belga e canadese caricati in locale |

Tre regole che valgono più dei campi:

- **il testo si vende piano.** `testo.pulito()` decodifica le entità HTML
  fino a tre volte (Greenhouse le codifica due), toglie tag e script,
  conserva gli a capo. **Non taglia mai** — vedi la regola di Giuseppe sul
  non accorciare gli annunci.
- **un numero porta la sua portata.** I registri contano l'unità legale
  (Veolia 1.499, Renault 4). `aziende_dettagli.dipendenti()` è l'**unica**
  funzione che decide: Wikidata → sito → registro → dichiarato, con
  `employees_scope` (`group`/`legal_entity`/`self_declared`) e la
  categoria INSEE che corregge la fascia. L'export la importa da lì: due
  copie della stessa regola divergono sempre.
- **la copertura si dichiara.** Il manifest dell'export e il cruscotto
  pubblicano la percentuale di ogni campo: i buchi dichiarati sono un
  argomento di vendita, quelli scoperti dal cliente sono un rimborso.

`nivult.ats.esporta` scrive 50 chiavi per offerta e 36 per azienda;
`--campione N` produce un file «-campione» a parte per collaudare senza
toccare i 4 GB del giorno.

### Il disco di Hetzner è piccolo, e l'archivio è il N5

75 GB totali: database 26 GB e in crescita, un backup cifrato 7 GB, gli
export 4 GB al giorno. **Il 22/09/2026 alle 03:44 il backup ha riempito
il disco**: Postgres non ha più potuto scrivere, il checkpointer è morto
con SIGABRT, il database è andato in recupero e *tutti* i passi della
manutenzione notturna sono falliti con «connection refused». La
sentinella ha visto solo i passi falliti, non la causa.

`archivia-sul-n5.sh` (06:40, **dopo** backup ed export) tiene su Hetzner
solo il backup e l'export **di oggi** e manda il resto sul N5, che ha
6 TB liberi. Il database non si sposta: deve stare accanto ai demoni che
lo interrogano migliaia di volte al minuto.

## Comandi

```bash
python -m nivult.migrate status          # cosa è applicato e cosa manca
python -m nivult.migrate up --dry-run    # elenca senza applicare
python -m nivult.migrate up              # applica

python -m nivult.matching.worker         # digest: valuta e consegna chi è dovuto
python -m nivult.matching.worker --user <uuid> --dry-run   # prova senza inviare

python scripts/reset_and_verify.py       # azzera, applica le migrazioni e lancia la suite integrata (no cluster prod senza NIVULT_ALLOW_PROD_CLUSTER=1)
python scripts/check_roles.py            # privilegi del ruolo app via SET LOCAL ROLE, senza toccare i ruoli (solo db _test/_dev)
python scripts/verify_schema.py          # struttura, sola lettura, sicuro in produzione
python scripts/check_constraints.py      # i vincoli rifiutano davvero? (solo db _test/_dev)
python scripts/check_modules.py          # lo strato Python committa davvero? (solo db _test/_dev)
python scripts/check_api.py              # l'API HTTP autentica e risponde? (solo db _test/_dev)
python scripts/check_oauth.py            # OAuth: exp, collegamenti, revoche (solo db _test/_dev)
python scripts/check_billing.py          # lock crediti, webhook, entitlement (DB isolato)
python scripts/check_ingestion.py        # multi-termine, savepoint, dry-run (DB isolato)
python scripts/check_cv.py               # CV, brand e consegna (senza DB o rete)
python scripts/check_canarino.py         # controlli operativi e notifiche (senza DB o rete)
python scripts/check_backup_stream.py    # backup CMS grandi, senza dati reali
python scripts/check_prescore.py         # contratto 0–100 del pre-scorer, senza rete
python scripts/delete_user.py --user-id <uuid>
python -m nivult.migrate up --scope ats   # baseline e indici ATS; usa ATS_MIGRATOR_DATABASE_URL/ATS_DATABASE_URL
python scripts/ponte_ats.py --dry-run     # travaso ATS -> funnel, senza scrivere
python scripts/ponte_ats.py               # travasa
python scripts/purge_jobs.py --dry-run    # retention offerte morte
python scripts/purge_jobs.py --stats      # aggregati per cluster e mese

sudo deploy/cron.sh                       # installa i lavori periodici (idempotente)
sudo deploy/cron.sh --check               # verifica che ci siano tutti, esce 1 se no
```

### Il deploy aggiorna i file, NON riavvia niente

**Il rilascio NON passa più da git** (misurato il 22/09/2026): il bare
`/opt/nivult/engine.git` è fermo al 18/09 e **divergente** da GitHub (ha
commit suoi mai arrivati sul Mac, e gli mancano quattro giorni di lavoro),
`/opt/nivult/engine` non è nemmeno più un repository. Il suo hook
post-receive fa `checkout -f` di quella base antica sul worktree: un push
lì cancella giorni di produzione. Il rilascio è `scp` dei file toccati
**più confronto delle impronte** (`sha1sum` sulle due sponde); per il N5
si passa da `docker cp` nel container `nivult-operaio` (percorso
`/opt/nivult/engine/...`), stesso confronto.

I processi già in esecuzione tengono in memoria il codice con cui sono
partiti, e continuano a girare con quello finché non li si riavvia. È
un errore che non dà segnale: nessun log, nessun allarme, e il
comportamento vecchio che sembra un guasto nuovo.

**Misurato l'08/09/2026:** il cruscotto segnalava `jsonld` come
piattaforma «in coda di collegamento» pur avendo il suo adapter dal
giorno prima. `nivult-api` era partita alle 07:21, l'adapter era stato
aggiunto alle 14:35, e Python teneva `adapters.py` in `sys.modules`.
Nello stesso giro tre demoni giravano ancora col codice del 7.

**Dopo ogni rilascio, riavviare ciò che tocca:**

| Cosa hai cambiato | Cosa riavviare |
|---|---|
| `api/`, `adapters.py` | `systemctl restart nivult-api` |
| `ats/runner.py`, adapter, `mantenimento.py` | `nivult-scrape`, `nivult-scrape-veloce`, `nivult-profonda`, `nivult-volano` |
| `deploy/operaio-loop.sh` o i moduli del N5 | `docker restart nivult-operaio` (bash tiene in memoria il ciclo) |
| `matching/`, `delivery/` | niente: il worker parte dal cron a ogni giro |
| `deploy/cron.sh` | `sudo deploy/cron.sh` sul server |

Il modo più veloce per accorgersene: `systemctl show <unità> -p
ActiveEnterTimestamp --value` e confrontarlo con l'ora del commit.

Le migrazioni sono file SQL numerati in `migrations/`, applicati in ordine da un
runner minimo. Niente Alembic: lo schema è pesantemente specifico di Postgres e
ogni migrazione sarebbe comunque `op.execute()` di SQL grezzo.
**Una migrazione già applicata non si modifica** — il runner confronta i
checksum e si rifiuta di proseguire. Se serve un cambiamento, nuova migrazione.
Il repo arriva oggi a **92 migrazioni, 0001–0092**; `verify_schema.py` confronta
il numero applicato con i file presenti. Lo stato di un ambiente live si legge
solo con `python -m nivult.migrate status`, non si deduce dal repository.

`reset_and_verify.py` ricostruisce tutto da zero ed esegue `verify_schema`,
`check_constraints`, `check_modules`, `check_api`, `check_urls`, `check_roles`,
`check_oauth`, `check_billing` e `check_ingestion`. La CI lo lancia e poi esegue
anche `prova_api_clienti.py`, `prova_api_dati.py`, `prova_salari.py` e le suite
senza DB `check_cv.py`, `check_canarino.py`, `check_backup_stream.py` e
`check_prescore.py`.

## Sicurezza

**La sicurezza è la priorità numero uno del progetto — sempre, davanti a
features, velocità di consegna e comodità.** Parola di Giuseppe, 03/10/2026.
In pratica, prima di ogni cambiamento che tocca un perimetro esposto (API,
portale, webhook, upload, OAuth) ci si ferma e si risponde per iscritto a:
cosa può fare un attaccante con questa superficie? Ogni risposta deve stare
nel codice o in questa sezione — mai "ci pensiamo dopo".

Le regole che ne discendono, già pagate:

- **Nessun segreto in chiaro a riposo**: chiavi API e token di sessione
  vivono come sha256; la chiave in chiaro si mostra una volta e basta.
- **Ogni valore dall'esterno è un parametro**, mai concatenato in SQL — e i
  jolly di ILIKE del cliente sono lettere, non metacaratteri.
- **Il privilegio minimo è misurabile**: ruoli con GRANT espliciti, e chi
  serve i clienti non può scrivere né vedere gli utenti.
- **Testo di terzi non si rende mai come markup**: si tolgono tutti i tag,
  le entità si sciolgono inerti, si ri-escapa. Due serrature, non una.
- **Un URL può portare solo https://** — `urlSicuro()` nel portale, mai
  `javascript:` o `data:`.
- **Prima si guarda, poi si paga**: nessun credito parte per un oggetto
  che non esiste, e nessun file si scrive prima di sapere che si può
  addebitare.

### L'API clienti: il perimetro pubblico

Le rotte `/v1/*` e `/portale/*` sono esposte a internet via Cloudflare
Tunnel. Le difese, tutte misurate in banco (`scripts/banco_api_live.py`
gira contro la produzione e deve passare 12/12):

- **Autenticazione**: `X-Api-Key` in header, MAI in query string (le URL
  finiscono nei log). La chiave si autentica per hash; quella revocata
  muore subito, anche in cache.
- **Metering = freno**: ogni chiamata costa un credito; chi spinge troppo
  si esaurisce da solo, e il 429 dice perché in inglese chiaro.
- **Paginazione a chiave opaca**: il cursore è base64 di JSON ma si
  decodifica stretto — un cursore malformato è un 400, mai un 500, e non
  apre OFFSET (leggerebbe e butterebbe centinaia di migliaia di righe a
  richiesta).
- **Il vivo legge con `nivult_api_lettura`** (migrazione 0068): SELECT su
  cinque tabelle e basta, `statement_timeout` 8s, massimo 6 connessioni.
  Chi rubasse quella password leggerebbe offerte pubbliche — non scrive,
  non cancella, non tocca utenti né chiavi. Verificato: INSERT e DELETE
  rispondono falso.

### Autenticazione: niente password

Magic-link via email, più i provider OAuth configurati. **Non esiste una colonna
password** in nessuna tabella, e `verify_schema.py` fallisce se qualcuno ne
aggiunge una. Niente password significa niente reset da mettere in sicurezza,
niente credenziali riusate da altri siti, niente hash da difendere.

- Il magic link vale **15 minuti e una volta sola**; la sessione che ne nasce
  vale 30 giorni. Il consumo è un UPDATE atomico condizionato a scadenza e
  mancato consumo. Vale anche il rate limit di 3 link per indirizzo ogni 15
  minuti, senza rivelare all'esterno se il freno è scattato.
- `login_tokens` e `sessions` conservano **solo lo sha256** del token, mai il
  token. Se il database trapela, quello che si trova non permette di entrare.
  sha256 nudo è sufficiente: i token li generiamo noi con entropia alta, non
  sono password indovinabili, quindi una KDF costosa non aggiunge nulla.
- `oauth_identities` ha come chiave `(provider, subject)` e **non l'email**. Il
  claim `sub` è l'unico identificativo stabile: le email cambiano e certi domini
  le riassegnano, quindi agganciare l'account all'email significherebbe che chi
  eredita un indirizzo eredita l'account.
- Il token in chiaro non deve comparire nei log, mai — stessa regola del CV.

### OAuth: una seconda porta, non un secondo sistema

`nivult.oauth`, authorization code con PKCE e `nonce`. Il giro web finisce
**dove finisce il magic link**: un gettone monouso di `login_tokens`, riscattato
dal sito su `/verify`.

**Il motivo di quel giro apparentemente lungo è che il token di sessione non
deve mai entrare in una URL** — finirebbe nel referrer, nella cronologia e nei
log dei proxy. In URL viaggia solo un gettone che vale una volta sola e cinque
minuti. Effetto collaterale gradito: il sito non guadagna nessuna rotta nuova.

L'app nativa usa soltanto `nivult://oauth/callback`. Il suo `native_state` e il
suo PKCE sono separati da quelli del provider: la sfida è copiata sul gettone
monouso e `/auth/consuma` richiede il verifier, mentre il consumo web resta
invariato. Successi ed errori tornano solo alla destinazione validata allo
start; il callback non accetta una nuova destinazione.

Anche l'app web pubblicata in `/app/` usa `native_state` e PKCE: `callback_nativa`
li ammette solo sul dominio del sito o su localhost, mai su un altro host o sulle
normali destinazioni web. Sul web la sessione resta in `sessionStorage` nella sola
scheda; il nativo continua a usare SecureStore. Token e CV non vanno nei log.

`login_tokens.origin` dice come è nato il gettone e viene copiato in
`sessions.origin` al consumo. **L'origine sta sul token, non la sceglie chi
consuma:** una sessione OAuth marcata `magic_link` mentirebbe esattamente dove
serve la verità, cioè indagando su un accesso sospetto.

**Il consumo di un gettone OAuth non verifica l'email.** Solo il magic link
prova il possesso dell'indirizzo; per OAuth la decisione è già stata presa a
monte, dove si sa di quale provider fidarsi.

**Di quale email fidarsi — la regola che evita un takeover.** Per Google,
LinkedIn e GitHub il collegamento automatico richiede un indirizzo verificato;
per Microsoft vale soltanto il tenant consumer. Se la prova manca, un'identità
nuova non si aggancia a un account esistente: si passa dal magic link.

**Microsoft enterprise si collega SOLTANTO da una sessione già autenticata.**
Su tenant diversi da quello consumer il claim `email` lo decide l'amministratore:
non è una prova di possesso e non può creare o agganciare account. Il flusso
parte da `POST /me/oauth/microsoft/collega`, salva `link_user_id` nello state e
il callback collega il subject senza emettere gettoni o sessioni.
`oauth_identities` conserva `link_method`, `tenant_id` e `revoked_at`; al login
successivo un'identità enterprise è ammessa solo se `authenticated`, non revocata
e con lo stesso tenant. La migrazione 0084 chiude preventivamente tutte le
identità Microsoft legacy, le cui sessioni e login token Microsoft e le cui
chiavi API utente potrebbero essere già stati ottenuti prima della riparazione:
revocare solo il login successivo lascerebbe quelle credenziali attive. Non
tocca crediti, volumi, altri provider o chiavi interne con `user_id NULL`.
Le identità revocate possono tornare attive solo tramite un nuovo collegamento
autenticato dello stesso utente; al successivo login enterprise non provato la
revoca viene rinnovata. `scripts/check_oauth.py` copre pre-hijack, ricollegamento,
revoche immediate e il perimetro della 0084.

**La firma dell'`id_token` non viene verificata, ed è una scelta.** Si
controllano `iss`, `aud`, `exp` e `nonce`; `exp` deve essere presente, numerico e
finito, e un token scaduto oltre la tolleranza di 30 secondi per gli orologi è
rifiutato. Per l'integrità ci si fida del TLS, perché il token arriva dal token
endpoint in una chiamata server-to-server con client confidenziale — il caso in
cui l'OIDC consente esplicitamente di saltarla. Se servirà, JWKS si innesta in
`_verifica_claim` senza toccare altro.

**I redirect URI sono configurazione condivisa con le due console.**
`API_URL` costruisce `{API_URL}/auth/oauth/{provider}/callback`: cambiarlo qui
senza cambiarlo su Google e Azure rompe il login con un errore che non somiglia
alla sua causa.

**Privacy e termini vanno messi in ENTRAMBE le console, non solo in Google.**
Su Google stanno in *Google Auth Platform → Branding*; su Azure in
*App registrations → Branding & properties*. Dimenticare Azure non dà errore:
la schermata di consenso Microsoft mostra i segnaposto grezzi del suo modello
(`<appTerms>`, `<appPrivacy>`) e la frase «l'autore non ha fornito collegamenti
per la verifica delle condizioni» — che è esattamente ciò che non vuoi far
leggere a qualcuno mentre gli chiedi di fidarsi.

Il **publisher domain** di Azure si verifica servendo
`https://nivult.com/.well-known/microsoft-identity-association.json` con
dentro l'application id. Sta in `public/` nel repo del sito: è l'unica
directory che l'export statico copia alla lettera, e il punto iniziale di
`.well-known` sopravvive all'export — cosa da sapere prima che qualcuno lo
sposti «per ordine».

**La schermata di consenso Microsoft si forza in inglese (`mkt=en-US`), e
non è una preferenza: è una toppa a un difetto loro.** Misurato il
2026-08-29 sullo stesso `client_id`, cambiando **solo** quel parametro: in
`en-US` la pagina mostra i collegamenti a condizioni e privacy; in `it-IT`
stampa alla lettera i segnaposto del proprio modello — `<appTerms>`,
`<appPrivacy>` e persino `<missingTermsWarning>`, cioè l'avviso
«l'autore non ha fornito collegamenti», che compare anche quando i
collegamenti ci sono. Un renderer che non sostituisce nemmeno i propri
segnaposto non sta valutando una condizione: sta scaricando la stringa
grezza.

Sta in `PROVIDERS['microsoft']['extra']`. Le altre otto lingue non sono
state provate: quando Microsoft correggerà l'italiano, la riga si toglie e
la lingua torna a seguire il browser, oppure ci si passa quella
dell'utente. Google non ha il difetto e non va toccato.

> *Cosa NON era, per non ricontrollarlo un'altra volta:* gli URL di
> branding erano corretti e raggiungibili, il file del dominio editore era
> online con l'application id giusto, e l'app **sta in un tenant Entra
> vero** (ImproveKnowledge) — non è un'app creata da account personale. La
> scheda «Applications from personal account» del portale è vuota.

**«Autore non verificato» è un'altra cosa e non si toglie con la verifica
del dominio.** Sono due processi distinti: il dominio prova che è tuo e
**non produce alcun badge**; il badge blu richiede la *publisher
verification*, cioè l'iscrizione al Partner Program con verifica
societaria. Confermato dalla risposta ufficiale Microsoft a un caso
identico. Va con la partita IVA, non prima.

### CV: cifratura lato client, a busta

Object storage su **Hetzner Object Storage**, stesso data center del database,
dati in UE. Il file viene cifrato **prima** dell'upload: Hetzner riceve byte
opachi e non ha alcuna chiave.

L'upload accetta PDF, DOCX e TXT fino a **20 MiB**; il DOCX viene letto da
paragrafi e tabelle, mentre il vecchio `.doc` è rifiutato. Un byte oltre il tetto
produce 413, un file malformato 422, e gli errori di parsing non portano il
contenuto del CV nei log.

Schema a busta: ogni CV ha la sua DEK casuale (AES-256-GCM); la DEK viene
avvolta con la KEK che sta in variabile d'ambiente sul server, e la DEK avvolta
finisce in `user_cvs.encrypted_dek`. La KEK non entra mai nel database.

Il motivo della busta è la rotazione: cambiare KEK vuol dire riavvolgere DEK di
poche decine di byte, non riscaricare e ricifrare ogni CV. `kek_version` dice
con quale generazione è avvolta ciascuna DEK, così la rotazione è incrementale
invece che atomica — nessuna finestra in cui metà dei CV è illeggibile.

### Backup

Il backup notturno è `deploy/backup-primario.sh` (cron delle **03:17 UTC**):
**base backup fisico** dal **primario** (`pg_basebackup -Ft -X fetch`, gzip-1
lato client, `--checkpoint=spread`, `--max-rate=50M`), non più dalla replica.
~95 minuti per **74–82 GB** a notte: tar cifrato in streaming
(AES-256-CBC/PBKDF2; la password casuale viaggia in una busta CMS a chiave
pubblica) → upload rclone/SFTP sulla **Hetzner Storage Box** → sha256
locale/remoto confrontati → smoke test che decifra la busta e l'indice del tar
(`backup_label`, `PG_VERSION`, `backup_manifest`). Retention 10 notti. Il
risultato (`ok <ts> <byte> <durata> <sha256>`) lo scrive in
`/opt/nivult/backup-state`, che canarino e sentinella leggono.

`deploy/backup.sh`/`backup-n5.sh` (`pg_dumpall` dalla replica) sono superati
dal 3/12/2026 (commit `59b22f0`). La **replica streaming** verso l'N5, rimasta
senza slot dal riavvio del primario del 30/11, è **di nuovo attiva dal
13/12/2026** dopo il re-basebackup (`.kimi-logs/gennaio/replica-n5-20261213.md`):
slot `n5_replica_v2` in streaming, lag ~0,04 s, `hot_standby_feedback=off`.
**Non è però sicura per un failover:** il container `nivult-replica` gira
ancora sul tag mobile `pgvector/pgvector:pg17`, che ora tira **glibc 2.41**
contro la **2.36** del primario (*collation mismatch*). Va riallineata
urgentemente sul tag/digest bookworm del primario (**backlog ad alta
priorità**).

**RPO: fino a 24 ore.** Il backup è freddo, giornaliero e senza archiviazione
WAL: tra una notte e l'altra la perdita massima è un giorno intero. I ~40
minuti misurati il 16/12 (ultima scrittura alle 04:03 → fine backup alle
04:43) sono solo lo scarto interno al singolo backup, **non** l'RPO: il resto
della finestra lo copre la replica streaming sull'N5.

**Sul server sta solo il certificato pubblico.** Quella macchina può produrre
backup ma non può rileggerli: se viene compromessa, l'attaccante non ottiene lo
storico. La chiave privata vive nel password manager e sul Mac, mai altrove: la
usa **solo Giuseppe**, mai su disco né in mano agli agenti.

Conseguenza da tenere a mente: **il server non può verificare i propri backup.**
Riesce a controllare che lo sha256 coincida con quello sulla Storage Box e che
l'indice del tar si decifri con la chiave temporanea di collaudo — ma che il
contenuto sia ripristinabile lo può dire solo un ripristino di prova fatto
fuori, con la chiave privata. Va fatto ogni trimestre.

**Eseguito il 2026-08-23** su un database di prova da 115 MB e 200.000 righe
(formato di allora, `pg_dumpall`): dump → cifratura → Storage Box → download →
decifratura sul Mac → ripristino in un container `pgvector/pgvector:pg17`.
Impronta dei dati identica all'originale, indici e ruoli ripristinati. Sul
formato attuale (base backup fisico) la prova è stata rifatta il
**16/12/2026** sull'N5 con esito **PASS** (procedura sotto).

Se la copia off-site non è configurata o fallisce, lo script **esce in errore**
(`backup-state` = `failed`, canarino e sentinella chiamano). Un backup che vive
solo sul disco del database non è un backup, è una copia, e un off-site che
smette in silenzio è il modo classico di scoprirlo troppo tardi.

**Interruzioni (11/12/2026):** lo script ha un `trap` su `TERM`, `INT` e
`EXIT` anomalo (es. `set -e`/`pipefail`): scrive subito
`failed <ts> interrotto (…)` in `backup-state` (in modo atomico via file
temporaneo) prima di cancellare i `.part` remoti. Prima il riavvio
automatico delle 04:00 aveva ucciso `pg_basebackup` lasciando in
`backup-state` l'`ok` della notte precedente: canarino e sentinella non
chiamavano finché lo stato non invecchiava. I `.part` sullo Storage Box
vengono comunque sovrascritti al rilancio (`rclone copyto` / `rclone rcat`).

**Ripristino (base backup fisico PG 17).** Dal 03/12 il backup è un `tar.gz`
con la **data directory alla radice** e il WAL già in `pg_wal/`: si estrae in
una `pgdata` vuota e si avvia come server, **mai** importato con `psql`.
Immagine a **digest bloccato**:
`pgvector/pgvector@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd`
(Debian bookworm, glibc 2.36). Mai il tag mobile `pgvector/pgvector:pg17`, che
ora tira glibc 2.41.

Chiave e password stanno **solo in `/dev/shm`** (verificarne prima l'assenza) e
vengono distrutte alla fine; decifratura in pipe diretta nell'estrazione,
nessun tar in chiaro su disco:

```bash
openssl cms -decrypt -stream -inform DER \
  -in nivult-base-AAAA-MM-GG-hybrid.tar.gz.enc.key.enc \
  -inkey /dev/shm/k.pem -out /dev/shm/pw && \
openssl enc -d -aes-256-cbc -pbkdf2 -pass file:/dev/shm/pw \
  -in nivult-base-AAAA-MM-GG-hybrid.tar.gz.enc | tar -xzf - -C pgdata
shred -u /dev/shm/k.pem /dev/shm/pw
```

Checklist pre-avvio, nell'ordine:

1. `chown -R 999:999 pgdata` e `chmod 700 pgdata` (l'estrazione da root lascia
   uid misti, es. `backup_manifest`).
2. Rimuovere `standby.signal`/`recovery.signal` e neutralizzare
   `primary_conninfo`/`primary_slot_name` nella configurazione.
3. `pg_verifybackup -e` sulla directory **prima** dell'avvio (in container
   `--rm --network none`): PG 17 non verifica il formato tar.

Avvio isolato con `--network none` (nessuna porta pubblicata, si lavora via
`docker exec`), `--shm-size 1g` e
`-c archive_mode=off -c synchronous_standby_names='' -c listen_addresses=localhost`.
Tempi misurati il **16/12/2026** sull'N5: trasferimento **37m45s**,
decifratura + estrazione **16m24s**, `pg_verifybackup` **2m21s**, avvio
**21m30s** (replay di ~26 GB di WAL) → **RTO end-to-end 1h19m**. Esito **PASS**:
0 errori, 0 *collation mismatch*, **485 + 253 indici** tutti validi; `amcheck`
non eseguito (estensione assente).

Controlli finali e pulizia:

- Controllare `pg_database_collation_actual_version(oid)` (2.36 ovunque),
  conteggi delle tabelle principali, estensioni, indici non validi, trigger e
  una smoke query.
- Rimuovere container, immagine (per digest) e directory di lavoro, verificando
  `docker ps` prima e dopo.

### Ruoli Postgres

- `nivult_migrator` — DDL. Lo usa **solo** il runner di migrazioni.
- `nivult_app` — solo `SELECT/INSERT/UPDATE/DELETE`. Lo usa tutto il resto.
  Niente `TRUNCATE`, niente `REFERENCES`, niente DDL.
- `nivult_api_lettura` — solo `SELECT` su cinque tabelle di `nivult_ats`
  (migrazione 0068), `statement_timeout` 8s, connection limit 6. Serve le
  liste dell'API clienti (il "vivo", `api_clienti/vivo.py`): la password sta
  in `/opt/nivult/.env` come `API_LETTURA_DSN` e anche rubata non scrive,
  non cancella e non vede utenti.

I ruoli nascono dalla migrazione 0010 **senza password e senza LOGIN**: in un
file versionato non entrano segreti. Le credenziali le assegna
`deploy/setup-roles.sh` leggendo dall'ambiente.

**I ruoli Postgres sono del cluster, non del database:** le suite `_test` non alterano più i ruoli esistenti (`check_roles.py` verifica i GRANT reali con `SET LOCAL ROLE` in transazione, senza `ALTER ROLE` né password) e si rifiutano di partire se sul cluster esistono database non di test (`nivult`, `nivult_ats`, `mavult`…), salvo `NIVULT_ALLOW_PROD_CLUSTER=1`.
Il canarino (`deploy/canarino.py`) controlla ogni giorno che `nivult_app`, `nivult_migrator`, `nivult_api_lettura`, `nivult_opensearch_sync` e `mavult_app` abbiano `rolcanlogin = true`.

`ALTER DEFAULT PRIVILEGES` non è un dettaglio: senza, la prima tabella creata da
una migrazione futura sarebbe invisibile a `nivult_app`, e l'applicazione si
romperebbe in produzione subito dopo un deploy riuscito, con un errore di
permessi che non assomiglia alla sua causa. `check_roles.py` lo verifica
creando una tabella dopo i GRANT e rileggendola come applicazione.

### Segreti nei commit

Hook `pre-commit` versionato in `.githooks/`, attivo con
`git config core.hooksPath .githooks` (una volta per clone). Usa `gitleaks` se
c'è, altrimenti una scansione a pattern di riserva.

Il controllo che conta davvero gira in **CI**, dove `gitleaks` c'è sempre e
guarda tutta la storia: un hook si salta con `--no-verify`, la pipeline no.

### Stato del deploy in produzione

Al 2026-08-23:

- 11 migrazioni applicate, schema verificato con `verify_schema.py` (sola
  lettura, l'unica suite che si può puntare alla produzione — le altre tre
  scrivono, e `reset_and_verify.py` comincia con `DROP SCHEMA public CASCADE`);
- password del superutente `nivult` ruotata, verificata da fuori: la nuova
  funziona, la vecchia è respinta;
- `nivult_app` e `nivult_migrator` attivi. L'applicazione usa `DATABASE_URL`
  (solo DML), il runner `MIGRATOR_DATABASE_URL`;
- backup riprovato subito dopo la rotazione, non aspettando le 03:00: 20 tabelle
  e 3 ruoli nel dump, cifratura e copia off-site verificate.

Il database di produzione ascolta solo su `127.0.0.1`: per lavorarci da locale
serve `ssh -L 15432:127.0.0.1:5432 root@<host>`.

### Server

Aggiornamenti automatici **solo dal canale security** (`52nivult-security`, con
`#clear` sulla lista ereditata: in apt.conf le liste si concatenano invece di
sostituirsi, quindi senza `#clear` l'archivio completo resta dentro).
**Niente riavvio automatico** (`Unattended-Upgrade::Automatic-Reboot "false"`
dall'11/12/2026): il riavvio delle 04:00 — pensato «dopo» il backup — cadeva
invece a metà del base backup delle 03:17 (~95 minuti) e lo troncava. Gli
aggiornamenti di sicurezza si installano comunque; il riavvio si fa a mano in
una finestra coordinata (dopo export e `aggiorna`), e il canarino allarma se
`/var/run/reboot-required` resta presente da più di 24 ore (con l'elenco di
`/var/run/reboot-required.pkgs`).

Postgres ascolta solo su `127.0.0.1`. Dall'esterno si passa da un tunnel SSH.

### Inventario dei segreti e rotazione

| Segreto | Dove vive | Come si ruota | Cosa si rompe durante |
|---|---|---|---|
| Chiave privata backup | password manager + Mac. **Mai sul server** | nuova coppia, cert nuovo sul server; conservare la vecchia privata finché esistono backup cifrati con essa | niente: i backup nuovi usano la nuova, i vecchi la vecchia |
| KEK dei CV | env sul server + password manager | nuova KEK con `kek_version+1`, riavvolgere le DEK a lotti | niente, grazie a `kek_version` |
| Password Postgres | `docker-compose.yml` ⚠ e `/opt/nivult/.env` | `ALTER ROLE ... PASSWORD`, poi aggiornare `.env` e riavviare l'applicazione | connessioni attive cadono, il runner è riprendibile |
| Chiavi delle 6 fonti | `.env` sul server | rigenerare dal portale del fornitore, sostituire, riavviare | l'ingestione fallisce finché non è sostituita |
| Chiave GLM | `.env` sul server | come sopra | il matching si ferma allo stadio LLM |
| SMTP / Telegram / WhatsApp | `.env` sul server | come sopra | i digest non partono; `digests.status` va a `failed` e vengono ritentati |
| Client secret OAuth | `.env` sul server | dal portale Google/Microsoft, con periodo di sovrapposizione | nessuno, se si sovrappongono |
| Chiave SSH Storage Box | `/root/.ssh/id_ed25519_storagebox` | nuova chiave, installarla sulla Storage Box, rimuovere la vecchia | il backup fallisce rumorosamente |

**Se una chiave trapela alle 3 di notte:** revocare prima di sostituire — una
chiave ruotata ma non revocata resta valida. Poi sostituire in `.env`, riavviare,
e verificare dai log che il servizio sia ripartito. Per la KEK dei CV e la chiave
privata dei backup non c'è revoca possibile: lì l'unica risposta è ricifrare, e
per i backup significa considerare compromesso tutto lo storico cifrato con essa.

### Debiti aperti

- **Il ripristino va fatto sulla stessa immagine (digest bloccato).** Il
  database di produzione nasce con `LOCALE = 'en_US.utf8'` e glibc 2.36: su
  macOS la locale non esiste, e una glibc diversa cambia le regole di
  collazione. Il base backup fisico si ripristina avviando la `pgdata` estratta
  dentro `pgvector/pgvector@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd`
  (Debian bookworm, glibc 2.36), decifrando dove sta la chiave privata e
  trasferendo l'archivio cifrato via SSH, mai in chiaro su disco. Scoperto
  facendo il ripristino, non leggendo lo script.
- **`gitleaks` non è installato sul Mac**, quindi l'hook usa la scansione di
  riserva. In CI gira quello vero.
- **La CI non era mai stata verde**, e nessuno lo sapeva: `gh` non è
  installato, quindi il risultato non si guardava da qui. Il job dello schema
  falliva da sempre su `ModuleNotFoundError: cryptography` — `cryptography` e
  `boto3` erano usati da `crypto.py` e `storage.py` ma non dichiarati in
  `pyproject.toml`, e in locale erano nel venv a mano. Dichiarati il
  2026-08-26.

  **La lezione vale oltre il caso:** una suite verde sul Mac non dice che le
  dipendenze siano dichiarate, perché lì l'ambiente le ha per altre vie. Chi
  le verifica è solo un `pip install -e .` in un venv vuoto — che è appunto
  ciò che fa la CI, e per questo va guardata. I log dei run richiedono
  autenticazione; l'elenco con l'esito no:
  `curl -s "https://api.github.com/repos/granno-dev/nivult-engine/actions/runs?per_page=10"`.
- **Una colonna era stata aggiunta a mano in produzione.** `matches.analysis`
  esisteva nel database mentre la 0050 risultava «in attesa»: qualcuno aveva
  fatto l'`ALTER TABLE` fuori dal runner. Riconciliata il 2026-08-29 con
  `IF NOT EXISTS`, dopo aver verificato che la colonna vera fosse identica a
  quella dichiarata e non una variante somigliante.

  **La lezione, non il caso:** una modifica applicata a mano non lascia
  traccia nel registro, quindi ogni ambiente nuovo — la CI, un ripristino,
  il portatile di chiunque — sarebbe partito senza quella colonna e si
  sarebbe rotto sul pannello, con un errore che non somiglia alla sua causa.
  Il registro delle migrazioni vale solo se è l'unica strada.
- **Un controllo segnalava un guasto inesistente, e non poteva spegnersi.**
  `verify_schema.py` confrontava `employer_kind` con la sola
  `classify_employer(organization)`, mentre `reclassify_employers()` usa tre
  rami: datore non dichiarato, poi **agenzia dichiarata dalla fonte** (che
  per regola vince sulla nostra lista), e solo in fondo i pattern. Le 200
  righe «disallineate» erano agenzie che la fonte riconosceva e i nostri
  pattern no — cioè il comportamento giusto. Corretto il 2026-08-29.

  Un avviso che nessuna esecuzione può spegnere insegna a ignorare gli
  avvisi, ed è peggio di nessun controllo: il prossimo, vero, passa
  inosservato.
- **`pg_hba` del container ha `trust` per 127.0.0.1 interno.** Significa che una
  verifica di password fatta con `docker exec ... psql -h 127.0.0.1` passa
  sempre, qualunque password si usi, e non dimostra niente. Le credenziali si
  verificano **da fuori**, attraverso la porta mappata sull'host.

## Metodo di lavoro

- **Prima di modifiche non banali, proponi il piano e aspetta conferma.**
- **Non over-ingegnerizzare:** la soluzione più semplice che funziona.
- **Ogni pezzo deve essere testabile da solo, da riga di comando.**
