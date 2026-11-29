-- nivult:require-table public.ats_jobs
SET LOCAL lock_timeout = '4s';

ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS language_detector_version TEXT;
ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_valid BOOLEAN;
ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_validation_error TEXT;
ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_validated_at TIMESTAMPTZ;
ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS fx_version TEXT;

DO $$ BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_name='stipendi_benchmark' AND column_name='companies'
  ) THEN
    ALTER TABLE stipendi_benchmark ADD COLUMN companies INTEGER NOT NULL DEFAULT 0;
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS ats_jobs_search_outbox (
  job_id UUID PRIMARY KEY REFERENCES ats_jobs(id) ON DELETE CASCADE,
  op TEXT NOT NULL,
  queued_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
