-- nivult:require-table public.ats_companies
SET LOCAL lock_timeout = '4s';

ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS lettura_parziale_causa TEXT;
