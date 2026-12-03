-- nivult:require-table public.ats_companies
SET LOCAL lock_timeout = '4s';

ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS next_fetch_at TIMESTAMPTZ;
ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS fetch_failures INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS fetch_error TEXT;
