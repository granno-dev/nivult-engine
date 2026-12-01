-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
SET lock_timeout = '4s';

DO $gate$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version=105) THEN
    RAISE EXCEPTION 'Wave 3A: applicare prima 0105';
  END IF;
  IF (SELECT count(*) FROM pg_index WHERE indexrelid IN (
      to_regclass('public.ats_jobs_wave3a_pending_idx'),
      to_regclass('public.ats_companies_wave3a_pending_idx'),
      to_regclass('public.ats_jobs_geoname_idx'),
      to_regclass('public.ats_geo_registry_name_idx')
    ) AND indisvalid IS TRUE) <> 4 THEN
    RAISE EXCEPTION 'Wave 3A: indici mancanti o invalidi';
  END IF;
  IF EXISTS (
    SELECT 1 FROM ats_jobs
    WHERE dq_version IS DISTINCT FROM '3A.1'
       OR seniority IS NOT NULL AND seniority NOT IN
          ('intern','junior','mid','senior','lead','head')
       OR remote IS NOT NULL AND remote NOT IN ('remote','hybrid','onsite')
       OR employment_type IS NOT NULL AND employment_type NOT IN
          ('full_time','part_time','contract','temporary','internship','apprenticeship')
       OR geo_status IS NULL OR geo_snapshot_version IS NULL
  ) OR EXISTS (
    SELECT 1 FROM job_classifications WHERE family IS NOT NULL AND family NOT IN
      ('Administrative','Agriculture','Art & Design','Construction','Consulting',
       'Creative & Media','Customer Service & Support','Data & Analytics','Education',
       'Energy','Engineering','Environmental & Sustainability','Finance & Accounting',
       'Food & Beverage','Government & Public Sector','Healthcare','Hospitality',
       'Human Resources','Legal','Logistics','Management & Leadership','Manufacturing',
       'Marketing','Retail','Sales','Science & Research','Security & Safety',
       'Social Services','Software','Sports & Recreation','Technology','Trades',
       'Transportation')
  ) OR EXISTS (
    SELECT 1 FROM ats_companies
    WHERE dq_version IS DISTINCT FROM '3A.1'
       OR source_type IS NULL OR source_type NOT IN
          ('direct','aggregator','staffing','public_board')
       OR employees_wd IS NOT NULL AND employees_wd NOT BETWEEN 1 AND 10000000
       OR employees_reg IS NOT NULL AND employees_reg NOT BETWEEN 1 AND 10000000
       OR employees_site IS NOT NULL AND employees_site NOT BETWEEN 1 AND 10000000
       OR employees_self IS NOT NULL AND employees_self NOT BETWEEN 1 AND 10000000
       OR employees_self_n IS NOT NULL AND employees_self_n < 0
  ) THEN
    RAISE EXCEPTION 'Wave 3A: backfill incompleto, residui maggiori di zero';
  END IF;
END
$gate$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
                 AND conname='ats_jobs_wave3a_seniority_check') THEN
    ALTER TABLE ats_jobs ADD CONSTRAINT ats_jobs_wave3a_seniority_check
      CHECK (seniority IS NULL OR seniority IN
        ('intern','junior','mid','senior','lead','head')) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
                 AND conname='ats_jobs_wave3a_remote_check') THEN
    ALTER TABLE ats_jobs ADD CONSTRAINT ats_jobs_wave3a_remote_check
      CHECK (remote IS NULL OR remote IN ('remote','hybrid','onsite')) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
                 AND conname='ats_jobs_wave3a_employment_check') THEN
    ALTER TABLE ats_jobs ADD CONSTRAINT ats_jobs_wave3a_employment_check
      CHECK (employment_type IS NULL OR employment_type IN
        ('full_time','part_time','contract','temporary','internship','apprenticeship')) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
                 AND conname='ats_jobs_wave3a_geo_check') THEN
    ALTER TABLE ats_jobs ADD CONSTRAINT ats_jobs_wave3a_geo_check
      CHECK (geo_status IN ('resolved','remote','unresolved')
             AND geo_snapshot_version IS NOT NULL
             AND (geoname_id IS NULL OR geoname_id > 0)
             AND (remote_scope IS NULL OR remote_scope IN
                  ('unknown','worldwide','country','state','city'))) NOT VALID;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.job_classifications'::regclass
                 AND conname='job_classifications_wave3a_family_check') THEN
    ALTER TABLE job_classifications ADD CONSTRAINT job_classifications_wave3a_family_check
      CHECK (family IS NULL OR family IN
        ('Administrative','Agriculture','Art & Design','Construction','Consulting',
         'Creative & Media','Customer Service & Support','Data & Analytics','Education',
         'Energy','Engineering','Environmental & Sustainability','Finance & Accounting',
         'Food & Beverage','Government & Public Sector','Healthcare','Hospitality',
         'Human Resources','Legal','Logistics','Management & Leadership','Manufacturing',
         'Marketing','Retail','Sales','Science & Research','Security & Safety',
         'Social Services','Software','Sports & Recreation','Technology','Trades',
         'Transportation')) NOT VALID;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_companies'::regclass
                 AND conname='ats_companies_wave3a_source_type_check') THEN
    ALTER TABLE ats_companies ADD CONSTRAINT ats_companies_wave3a_source_type_check
      CHECK (source_type IS NOT NULL AND source_type IN
        ('direct','aggregator','staffing','public_board')) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_companies'::regclass
                 AND conname='ats_companies_wave3a_employees_check') THEN
    ALTER TABLE ats_companies ADD CONSTRAINT ats_companies_wave3a_employees_check
      CHECK ((employees_wd IS NULL OR employees_wd BETWEEN 1 AND 10000000)
         AND (employees_reg IS NULL OR employees_reg BETWEEN 1 AND 10000000)
         AND (employees_site IS NULL OR employees_site BETWEEN 1 AND 10000000)
         AND (employees_self IS NULL OR employees_self BETWEEN 1 AND 10000000)
         AND (employees_self_n IS NULL OR employees_self_n >= 0)) NOT VALID;
  END IF;
END $$;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
             AND conname='ats_jobs_wave3a_seniority_check' AND NOT convalidated) THEN
    ALTER TABLE ats_jobs VALIDATE CONSTRAINT ats_jobs_wave3a_seniority_check;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
             AND conname='ats_jobs_wave3a_remote_check' AND NOT convalidated) THEN
    ALTER TABLE ats_jobs VALIDATE CONSTRAINT ats_jobs_wave3a_remote_check;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
             AND conname='ats_jobs_wave3a_employment_check' AND NOT convalidated) THEN
    ALTER TABLE ats_jobs VALIDATE CONSTRAINT ats_jobs_wave3a_employment_check;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
             AND conname='ats_jobs_wave3a_geo_check' AND NOT convalidated) THEN
    ALTER TABLE ats_jobs VALIDATE CONSTRAINT ats_jobs_wave3a_geo_check;
  END IF;
END $$;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.job_classifications'::regclass
             AND conname='job_classifications_wave3a_family_check' AND NOT convalidated) THEN
    ALTER TABLE job_classifications VALIDATE CONSTRAINT job_classifications_wave3a_family_check;
  END IF;
END $$;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_companies'::regclass
             AND conname='ats_companies_wave3a_source_type_check' AND NOT convalidated) THEN
    ALTER TABLE ats_companies VALIDATE CONSTRAINT ats_companies_wave3a_source_type_check;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_companies'::regclass
             AND conname='ats_companies_wave3a_employees_check' AND NOT convalidated) THEN
    ALTER TABLE ats_companies VALIDATE CONSTRAINT ats_companies_wave3a_employees_check;
  END IF;
END $$;
