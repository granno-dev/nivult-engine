-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
SET lock_timeout = '4s';
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_delta_new_idx
    ON public.ats_jobs (created_at, id) WHERE expired_at IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_delta_updated_idx
    ON public.ats_jobs (content_updated_at, id)
    WHERE expired_at IS NULL AND content_updated_at IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_delta_closed_idx
    ON public.ats_jobs (expired_at, id) WHERE expired_at IS NOT NULL;
