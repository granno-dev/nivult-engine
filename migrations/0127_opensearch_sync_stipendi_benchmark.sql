-- nivult:scope ats
-- 0127: nivult_opensearch_sync — mancava stipendi_benchmark
--
-- Il sync legge stipendi_benchmark transitivamente: _documenti chiama
-- vivo._riga_export, che per il salary_estimate carica la cache dei
-- benchmark (vivo._bench_stipendi -> SELECT su stipendi_benchmark).
-- Saltato nella 0125 perche' la lettura non e' nel modulo del sync ma
-- nella riga d'export che riusa; era invece gia' tra le sette tabelle
-- della 0068 per lo stesso motivo. Errore in produzione il 09/12:
-- «permission denied for table stipendi_benchmark».
--
-- Lista completa e definitiva dei SELECT del sync --sync:
--   ats_jobs, ats_companies, job_classifications, tecnologie_v1,
--   sintesi_finali (vista), offerte_dettagli, technology_catalog,
--   job_technologies, stipendi_benchmark
-- piu' SELECT/UPDATE/DELETE su ats_jobs_search_outbox (dequeue).
-- Esistenza su pg_class relkind IN ('r','p','v','m') come dalla 0126.

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ats_jobs', 'ats_companies',
                           'job_classifications', 'tecnologie_v1',
                           'sintesi_finali', 'offerte_dettagli',
                           'technology_catalog', 'job_technologies',
                           'stipendi_benchmark']
  LOOP
    IF EXISTS (SELECT 1
                 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = t
                  AND c.relkind IN ('r', 'p', 'v', 'm')) THEN
      EXECUTE format('GRANT SELECT ON %I TO nivult_opensearch_sync', t);
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_tables
             WHERE schemaname = 'public' AND tablename = 'ats_jobs_search_outbox') THEN
    EXECUTE 'GRANT SELECT, UPDATE, DELETE ON ats_jobs_search_outbox
             TO nivult_opensearch_sync';
  END IF;
END $$;
