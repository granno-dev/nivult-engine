-- nivult:scope ats
-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
SET lock_timeout = '4s';

-- nivult:drop-invalid-index public.ats_jobs_assenze_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_assenze_idx
    ON ats_jobs (platform_id, slug, absent_since)
    WHERE expired_at IS NULL AND absent_since IS NOT NULL;

-- nivult:drop-invalid-index public.ats_jobs_zombie_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_zombie_idx
    ON ats_jobs (active_since, id)
    WHERE expired_at IS NULL AND active_since IS NOT NULL;

-- nivult:drop-invalid-index public.ats_jobs_content_updated_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_content_updated_idx
    ON ats_jobs (content_updated_at)
    WHERE content_updated_at IS NOT NULL;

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

-- nivult:drop-invalid-index public.technology_catalog_pending_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS technology_catalog_pending_idx
  ON technology_catalog (status, technology_id);

-- nivult:drop-invalid-index public.technology_aliases_fold_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS technology_aliases_fold_idx
  ON technology_aliases (alias_fold, technology_id);

-- nivult:drop-invalid-index public.technology_candidates_gate_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS technology_candidates_gate_idx
  ON technology_candidates (gate_result, distinct_companies DESC, candidate_id);

-- nivult:drop-invalid-index public.technology_mentions_fold_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS technology_mentions_fold_idx
  ON technology_mentions (mention, source, job_id);

-- nivult:drop-invalid-index public.technology_backfill_pending_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS technology_backfill_pending_idx
  ON technology_backfill (technology_id, status, job_id);

-- nivult:drop-invalid-index public.job_technologies_tech_job_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS job_technologies_tech_job_idx
  ON job_technologies (technology_id, first_posted_at, last_posted_at, job_id);

-- nivult:drop-invalid-index public.job_skills_skill_job_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS job_skills_skill_job_idx
  ON job_skills (skill_id, job_id);

-- nivult:drop-invalid-index public.ats_jobs_wave3b_keyset_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_wave3b_keyset_idx
  ON ats_jobs (id, posted_at) INCLUDE (title, expired_at);

-- nivult:drop-invalid-index public.ats_jobs_wave3c_language_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_wave3c_language_idx
  ON ats_jobs (id) WHERE language_detector_version IS DISTINCT FROM '2.2.0';

-- nivult:drop-invalid-index public.ats_jobs_wave3c_salary_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_wave3c_salary_idx
  ON ats_jobs (id) WHERE salary_validated_at IS NULL;

-- nivult:drop-invalid-index public.ats_jobs_search_outbox_queue_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_search_outbox_queue_idx
  ON ats_jobs_search_outbox (queued_at, job_id);

-- nivult:drop-invalid-index public.stipendi_benchmark_currency_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS stipendi_benchmark_currency_idx
  ON stipendi_benchmark (country, currency, family, seniority);

-- nivult:drop-invalid-index public.ats_jobs_remote_scope_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_remote_scope_idx
  ON ats_jobs (remote_scope, posted_at DESC NULLS LAST, id)
  WHERE expired_at IS NULL AND remote_scope IS NOT NULL;

-- nivult:drop-invalid-index public.ats_jobs_delta_new_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_delta_new_idx
    ON public.ats_jobs (created_at, id) WHERE expired_at IS NULL;

-- nivult:drop-invalid-index public.ats_jobs_delta_updated_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_delta_updated_idx
    ON public.ats_jobs (content_updated_at, id)
    WHERE expired_at IS NULL AND content_updated_at IS NOT NULL;

-- nivult:drop-invalid-index public.ats_jobs_delta_closed_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_delta_closed_idx
    ON public.ats_jobs (expired_at, id) WHERE expired_at IS NOT NULL;

-- nivult:drop-invalid-index public.ats_jobs_tech_sync_incremental_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_tech_sync_incremental_idx
  ON public.ats_jobs (content_updated_at, id);

RESET lock_timeout;
