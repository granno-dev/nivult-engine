-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
SET lock_timeout = '4s';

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
