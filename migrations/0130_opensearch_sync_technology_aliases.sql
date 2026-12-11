-- nivult:scope ats
-- 0130: nivult_opensearch_sync — mancava technology_aliases (e la coppia skill_*)
--
-- Il sync --sync chiama vivo._riga_export -> vivo._proiezione ->
-- tech_projection.carica_proiezione (src/nivult/ats/tech_projection.py),
-- che legge due JOIN:
--   1. technology_catalog LEFT JOIN technology_aliases;
--   2. skill_catalog LEFT JOIN skill_aliases.
-- technology_catalog era gia' concessa (0125), ma technology_aliases no:
-- dal 09/12 ogni worker logga «proiezione tecnologie DB non disponibile:
-- permission denied for table technology_aliases» (~1.060 warning/giorno)
-- e ripiega sulla proiezione statica invece del catalogo DB. Anche
-- skill_catalog e skill_aliases non erano concesse: senza di esse la
-- stessa funzione fallirebbe subito dopo sulla seconda SELECT.
--
-- Audit completo delle letture del sync (--sync):
--   ats_jobs_search_outbox (SELECT/UPDATE/DELETE, 0125),
--   ats_jobs, ats_companies, job_classifications, tecnologie_v1,
--   job_technologies, technology_catalog, offerte_dettagli (0125),
--   sintesi_finali (vista, 0126), stipendi_benchmark (0127),
--   technology_aliases, skill_catalog, skill_aliases (questa migrazione).
-- Solo GRANT SELECT, idempotente, esistenza su pg_class come dalla 0126.
-- Nessun ALTER DEFAULT PRIVILEGES.

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['technology_aliases', 'skill_catalog', 'skill_aliases']
  LOOP
    IF EXISTS (SELECT 1
                 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = t
                  AND c.relkind IN ('r', 'p', 'v', 'm')) THEN
      EXECUTE format('GRANT SELECT ON %I TO nivult_opensearch_sync', t);
    END IF;
  END LOOP;
END $$;
