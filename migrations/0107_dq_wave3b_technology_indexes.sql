-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
SET lock_timeout = '4s';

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
