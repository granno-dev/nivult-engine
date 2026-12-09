-- nivult:scope ats
-- 0125: ruolo dedicato al producer OpenSearch (nivult-opensearch-sync@)
--
-- Le 4 istanze del sync giravano con le credenziali di nivult_api_lettura
-- (limite 6, condiviso col pool dell'API clienti): dall'8/12 in crash loop
-- con «too many connections for role». Questo ruolo separa i due carichi.
--
-- Cosa tocca DAVVERO il sync `--sync` (src/nivult/api_clienti/opensearch_sync.py):
--   - SELECT su ats_jobs, ats_companies, job_classifications, tecnologie_v1,
--     sintesi_finali, offerte_dettagli (la SELECT del documento via
--     vivo._COLONNE, piu' ats_jobs per le fonti in _fonti_per_righe);
--   - SELECT su technology_catalog e job_technologies (sorgente_tecnologie,
--     scelta del motore tecnologie alla prima query del processo);
--   - SELECT + UPDATE + DELETE su ats_jobs_search_outbox: il batch fa
--     «SELECT ... FOR UPDATE SKIP LOCKED» e poi «DELETE» delle righe
--     processate. Senza UPDATE il FOR UPDATE fallisce; senza DELETE la coda
--     non si svuota e il sync ripubblica all'infinito.
--
-- Perche' NON default_transaction_read_only: il dequeue dell'outbox e' una
-- scrittura necessaria del sync — il read-only di transazione la
-- bloccherebbe. Il privilegio minimo lo danno i GRANT, non il flag.
--
-- SICUREZZA (chi ruba questa password): legge le offerte pubbliche
-- (SELECT sulle otto tabelle) e puo' svuotare la coda outbox (UPDATE/DELETE
-- solo su QUELLA tabella: contiene solo job_id+op, nessun dato di business —
-- il danno massimo e' rallentare l'indicizzazione). INSERT/UPDATE/DELETE
-- sulle tabelle di dati falliscono; CREATE fallisce; utenti, chiavi e
-- fatturazione restano invisibili. Verificato il 09/12/2026 in banco.
--
-- statement_timeout a 2min: misurato in produzione sotto carico pieno
-- (nightly + tech_sync attivi) la query piu' pesante del sync (_righe su
-- 500 id) dura ~1,2s; il batch outbox si da' gia' 2min in SET LOCAL. Gli 8s
-- di nivult_api_lettura sotto lo stesso carico fanno scattare anche query
-- indicizzate (misurato: cancel dopo 8s), quindi qui non si replicano.
-- CONNECTION LIMIT 8 copre 4 istanze x 2 connessioni (una persistente di
-- lettura + una per batch outbox).

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nivult_opensearch_sync') THEN
    CREATE ROLE nivult_opensearch_sync NOLOGIN;
  END IF;
END $$;

DO $$
BEGIN
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO nivult_opensearch_sync',
                 current_database());
END $$;

GRANT USAGE ON SCHEMA public TO nivult_opensearch_sync;

-- GRANT condizionali: in CI le migrazioni girano da zero e le tabelle ATS
-- potrebbero non esserci ancora. Chi manca oggi lo si concede a mano in
-- seguito; in produzione ci sono tutte. Nessun ALTER DEFAULT PRIVILEGES:
-- l'elenco resta esplicito e va allungato solo dopo aver letto il codice.
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ats_jobs', 'ats_companies',
                           'job_classifications', 'tecnologie_v1',
                           'sintesi_finali', 'offerte_dettagli',
                           'technology_catalog', 'job_technologies']
  LOOP
    IF EXISTS (SELECT 1 FROM pg_tables
               WHERE schemaname = 'public' AND tablename = t) THEN
      EXECUTE format('GRANT SELECT ON %I TO nivult_opensearch_sync', t);
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_tables
             WHERE schemaname = 'public' AND tablename = 'ats_jobs_search_outbox') THEN
    EXECUTE 'GRANT SELECT, UPDATE, DELETE ON ats_jobs_search_outbox
             TO nivult_opensearch_sync';
  END IF;
END $$;

ALTER ROLE nivult_opensearch_sync SET statement_timeout = '2min';
ALTER ROLE nivult_opensearch_sync CONNECTION LIMIT 8;
