-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
SET lock_timeout = '4s';

-- nivult:drop-invalid-index public.ats_jobs_remote_scope_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_remote_scope_idx
  ON ats_jobs (remote_scope, posted_at DESC NULLS LAST, id)
  WHERE expired_at IS NULL AND remote_scope IS NOT NULL;
