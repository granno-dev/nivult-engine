-- nivult:require-table public.technology_catalog
SET LOCAL lock_timeout = '4s';

DO $$
DECLARE t text;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nivult_api_lettura') THEN
    FOREACH t IN ARRAY ARRAY[
      'ats_geo_registry',
      'technology_catalog', 'technology_aliases', 'technology_context_rules',
      'technology_candidates', 'technology_mentions', 'technology_backfill',
      'job_technologies', 'technology_publication_gate',
      'skill_catalog', 'skill_aliases', 'job_skills',
      'technology_adoption'
    ] LOOP
      IF EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = t
          AND c.relkind IN ('r', 'v', 'm', 'p')
      ) THEN
        EXECUTE format('GRANT SELECT ON %I TO nivult_api_lettura', t);
      END IF;
    END LOOP;
  END IF;
END
$$;
