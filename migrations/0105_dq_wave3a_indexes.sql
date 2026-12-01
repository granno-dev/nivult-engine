-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
SET lock_timeout = '4s';

-- nivult:drop-invalid-index public.ats_jobs_wave3a_pending_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_wave3a_pending_idx
  ON ats_jobs (id) WHERE dq_version IS DISTINCT FROM '3A.1';

-- nivult:drop-invalid-index public.ats_companies_wave3a_pending_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_companies_wave3a_pending_idx
  ON ats_companies (id) WHERE dq_version IS DISTINCT FROM '3A.1';

-- nivult:drop-invalid-index public.ats_jobs_geoname_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_geoname_idx
  ON ats_jobs (country, geoname_id, id) WHERE geoname_id IS NOT NULL;

-- nivult:drop-invalid-index public.ats_geo_registry_name_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_geo_registry_name_idx
  ON ats_geo_registry (country, state, city, geonameid);
