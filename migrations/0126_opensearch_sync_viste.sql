-- nivult:scope ats
-- 0126: nivult_opensearch_sync — il grant deve coprire anche le VISTE
--
-- La 0125 controllava l'esistenza degli oggetti su pg_tables (tabelle
-- plain): sintesi_finali e' una VISTA, il suo GRANT SELECT e' stato
-- saltato e il sync e' morto su «permission denied for view
-- sintesi_finali» al primo batch con op='upsert' (09/12, subito dopo il
-- passaggio al ruolo dedicato). Il controllo sposta su pg_class con
-- relkind IN ('r','p','v','m'): tabelle, viste e viste materializzate.
-- La lista resta la stessa ed esplicita; tutto idempotente.

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ats_jobs', 'ats_companies',
                           'job_classifications', 'tecnologie_v1',
                           'sintesi_finali', 'offerte_dettagli',
                           'technology_catalog', 'job_technologies']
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
