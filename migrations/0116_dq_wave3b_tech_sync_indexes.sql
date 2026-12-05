-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
SET lock_timeout = '4s';

-- nivult:drop-invalid-index public.ats_jobs_tech_sync_incremental_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_tech_sync_incremental_idx
  ON public.ats_jobs (content_updated_at, id);
