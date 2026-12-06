-- nivult:scope ats
SET LOCAL lock_timeout = '4s';

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS ats_platforms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    api_type TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT true,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS ats_companies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    platform_id TEXT NOT NULL REFERENCES ats_platforms(id),
    slug TEXT NOT NULL,
    company_name TEXT,
    country TEXT,
    is_active BOOLEAN NOT NULL DEFAULT true,
    last_fetch_at TIMESTAMPTZ,
    job_count INTEGER NOT NULL DEFAULT 0,
    discovered_from TEXT NOT NULL DEFAULT 'manual',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    wd_server TEXT,
    wd_instance TEXT,
    pub_key TEXT,
    UNIQUE(platform_id, slug)
);

CREATE TABLE IF NOT EXISTS ats_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    platform_id TEXT NOT NULL REFERENCES ats_platforms(id),
    slug TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    location TEXT,
    country TEXT,
    city TEXT,
    posted_at TIMESTAMPTZ,
    department TEXT,
    raw JSONB,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(platform_id, external_id)
);

ALTER TABLE ats_platforms ADD COLUMN IF NOT EXISTS url_pattern TEXT;
ALTER TABLE ats_platforms ADD COLUMN IF NOT EXISTS api_endpoint TEXT;
ALTER TABLE ats_platforms ADD COLUMN IF NOT EXISTS cc_search TEXT;
ALTER TABLE ats_platforms ADD COLUMN IF NOT EXISTS market TEXT;
ALTER TABLE ats_platforms ADD COLUMN IF NOT EXISTS priority SMALLINT DEFAULT 3;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'logo_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS logo_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'logo_domain'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS logo_domain TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'employees_wd'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS employees_wd INTEGER;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'industry_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS industry_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'industry_reg'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS industry_reg TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'employees_reg'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS employees_reg INTEGER;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'employees_reg_band'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS employees_reg_band TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'reg_source'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS reg_source TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'reg_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS reg_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'industry_mix'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS industry_mix TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'industry_mix_share'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS industry_mix_share REAL;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'employees_site'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS employees_site INTEGER;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'industry_site'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS industry_site TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'site_evidence'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS site_evidence TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'site_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS site_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'site_domain'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS site_domain TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'site_domain_source'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS site_domain_source TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'site_domain_livello'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS site_domain_livello SMALLINT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'source_type'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS source_type TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'employees_self'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS employees_self INTEGER;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'employees_self_n'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS employees_self_n INTEGER;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'lei'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS lei TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'lei_source'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS lei_source TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'lettura_parziale'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS lettura_parziale BOOLEAN;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'lettura_parziale_causa'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS lettura_parziale_causa TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'dominio_cercato_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS dominio_cercato_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'last_ok_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS last_ok_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'next_fetch_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS next_fetch_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'fetch_failures'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS fetch_failures INTEGER NOT NULL DEFAULT 0;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'fetch_error'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS fetch_error TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'sorgente_url'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS sorgente_url TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'company_name_source'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS company_name_source TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'industry'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS industry TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'logo_url'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS logo_url TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'dettagli_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS dettagli_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'site_description'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS site_description TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'site_description_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS site_description_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'country_source'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS country_source TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'gleif_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS gleif_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'li_employees'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS li_employees INTEGER;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'li_industry'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS li_industry TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'li_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS li_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'pdl_name'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS pdl_name TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'pdl_industry'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS pdl_industry TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'pdl_size'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS pdl_size TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'pdl_founded'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS pdl_founded TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'pdl_locality'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS pdl_locality TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'pdl_region'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS pdl_region TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'pdl_country'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS pdl_country TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'pdl_linkedin_url'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS pdl_linkedin_url TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'pdl_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS pdl_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'dq_version'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS dq_version TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'dq_normalized_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS dq_normalized_at TIMESTAMPTZ;
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_companies'::regclass
      AND pg_attribute.attname = 'source_type'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
      AND NOT EXISTS (
        SELECT 1 FROM pg_attrdef
        WHERE pg_attrdef.adrelid = pg_attribute.attrelid
          AND pg_attrdef.adnum = pg_attribute.attnum
      )
  ) THEN
    ALTER TABLE ats_companies ALTER COLUMN source_type SET DEFAULT 'direct';
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'expired_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS expired_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_min'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_min NUMERIC;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_max'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_max NUMERIC;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_currency'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_currency TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'employment_type'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS employment_type TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'normalized_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS normalized_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'duplicate_key'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS duplicate_key TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_period'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_period TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'seniority'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS seniority TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'remote'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS remote TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'skills'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS skills TEXT[];
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'profiled_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS profiled_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'country_glm_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS country_glm_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'lang'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS lang TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'lang_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS lang_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'contact_email'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS contact_email TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'extra_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS extra_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'glm_extra_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS glm_extra_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'sprint_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS sprint_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'locale_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS locale_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'languages_required'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS languages_required TEXT[];
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'lingue_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS lingue_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'estratto_2b_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS estratto_2b_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'preso_2b_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS preso_2b_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'orario'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS orario TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'durata'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS durata TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'livelli_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS livelli_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_da'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_da TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_testo_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_testo_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'posted_at_estimated'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS posted_at_estimated BOOLEAN NOT NULL DEFAULT false;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'locale_v1_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS locale_v1_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'dichiarati_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS dichiarati_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'sintesi_mt5_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS sintesi_mt5_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'preso_mt5_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS preso_mt5_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'created_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now();
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'content_updated_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS content_updated_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'tec_v1_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS tec_v1_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'preso_tec_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS preso_tec_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'dettagli_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS dettagli_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'absent_since'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS absent_since TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'absence_count'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS absence_count INTEGER NOT NULL DEFAULT 0;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'active_since'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS active_since TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'closure_reason'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS closure_reason TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'dq_version'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS dq_version TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'dq_normalized_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS dq_normalized_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'geoname_id'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS geoname_id BIGINT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'geo_snapshot_version'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS geo_snapshot_version TEXT DEFAULT 'pending';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'geo_status'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS geo_status TEXT DEFAULT 'unresolved';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'remote_scope'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS remote_scope TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'language_detector_version'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS language_detector_version TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_valid'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_valid BOOLEAN;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_validation_error'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_validation_error TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'salary_validated_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS salary_validated_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.ats_jobs'::regclass
      AND pg_attribute.attname = 'fx_version'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS fx_version TEXT;
  END IF;
END $$;

INSERT INTO ats_platforms (id, name, api_type, notes) VALUES
  ('greenhouse', 'Greenhouse', 'json', 'API pubblica, link diretto'),
  ('smartrecruiters', 'SmartRecruiters', 'json', 'API pubblica, filtro paese'),
  ('lever', 'Lever', 'json', 'API pubblica, link diretto'),
  ('recruitee', 'Recruitee', 'json', 'API pubblica, diffuso EU'),
  ('ashby', 'Ashby', 'json', 'API pubblica, startup EU')
ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, notes = EXCLUDED.notes;

CREATE TABLE IF NOT EXISTS organizations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    wikidata_id TEXT,
    employees INTEGER,
    industry TEXT,
    logo_url TEXT,
    website TEXT,
    country TEXT,
    enriched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS job_classifications (
    job_id UUID PRIMARY KEY REFERENCES ats_jobs(id) ON DELETE CASCADE,
    family TEXT,
    confidence REAL,
    model TEXT NOT NULL,
    classified_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE job_classifications ADD COLUMN IF NOT EXISTS v1_family TEXT;
ALTER TABLE job_classifications ADD COLUMN IF NOT EXISTS v1_conf REAL;

CREATE TABLE IF NOT EXISTS company_domains (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    domain TEXT NOT NULL UNIQUE,
    company_name TEXT,
    country TEXT,
    employees INTEGER,
    source TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    platform_id TEXT,
    careers_url TEXT,
    careers_kind TEXT,
    checked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.company_domains'::regclass
      AND pg_attribute.attname = 'vanity_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE company_domains ADD COLUMN IF NOT EXISTS vanity_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.company_domains'::regclass
      AND pg_attribute.attname = 'lei_source'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE company_domains ADD COLUMN IF NOT EXISTS lei_source TEXT;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.company_domains'::regclass
      AND pg_attribute.attname = 'jsonld_checked_at'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE company_domains ADD COLUMN IF NOT EXISTS jsonld_checked_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE pg_attribute.attrelid = 'public.company_domains'::regclass
      AND pg_attribute.attname = 'lei'
      AND pg_attribute.attnum > 0 AND NOT pg_attribute.attisdropped
  ) THEN
    ALTER TABLE company_domains ADD COLUMN IF NOT EXISTS lei TEXT;
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS iso_paesi (code TEXT PRIMARY KEY);
ALTER TABLE iso_paesi ADD COLUMN IF NOT EXISTS code TEXT;
INSERT INTO iso_paesi (code) VALUES
 ('AD'),('AE'),('AF'),('AG'),('AI'),('AL'),('AM'),('AO'),('AQ'),('AR'),
 ('AS'),('AT'),('AU'),('AW'),('AX'),('AZ'),('BA'),('BB'),('BD'),('BE'),
 ('BF'),('BG'),('BH'),('BI'),('BJ'),('BL'),('BM'),('BN'),('BO'),('BQ'),
 ('BR'),('BS'),('BT'),('BV'),('BW'),('BY'),('BZ'),('CA'),('CC'),('CD'),
 ('CF'),('CG'),('CH'),('CI'),('CK'),('CL'),('CM'),('CN'),('CO'),('CR'),
 ('CU'),('CV'),('CW'),('CX'),('CY'),('CZ'),('DE'),('DJ'),('DK'),('DM'),
 ('DO'),('DZ'),('EC'),('EE'),('EG'),('EH'),('ER'),('ES'),('ET'),('FI'),
 ('FJ'),('FK'),('FM'),('FO'),('FR'),('GA'),('GB'),('GD'),('GE'),('GF'),
 ('GG'),('GH'),('GI'),('GL'),('GM'),('GN'),('GP'),('GQ'),('GR'),('GS'),
 ('GT'),('GU'),('GW'),('GY'),('HK'),('HM'),('HN'),('HR'),('HT'),('HU'),
 ('ID'),('IE'),('IL'),('IM'),('IN'),('IO'),('IQ'),('IR'),('IS'),('IT'),
 ('JE'),('JM'),('JO'),('JP'),('KE'),('KG'),('KH'),('KI'),('KM'),('KN'),
 ('KP'),('KR'),('KW'),('KY'),('KZ'),('LA'),('LB'),('LC'),('LI'),('LK'),
 ('LR'),('LS'),('LT'),('LU'),('LV'),('LY'),('MA'),('MC'),('MD'),('ME'),
 ('MF'),('MG'),('MH'),('MK'),('ML'),('MM'),('MN'),('MO'),('MP'),('MQ'),
 ('MR'),('MS'),('MT'),('MU'),('MV'),('MW'),('MX'),('MY'),('MZ'),('NA'),
 ('NC'),('NE'),('NF'),('NG'),('NI'),('NL'),('NO'),('NP'),('NR'),('NU'),
 ('NZ'),('OM'),('PA'),('PE'),('PF'),('PG'),('PH'),('PK'),('PL'),('PM'),
 ('PN'),('PR'),('PS'),('PT'),('PW'),('PY'),('QA'),('RE'),('RO'),('RS'),
 ('RU'),('RW'),('SA'),('SB'),('SC'),('SD'),('SE'),('SG'),('SH'),('SI'),
 ('SJ'),('SK'),('SL'),('SM'),('SN'),('SO'),('SR'),('SS'),('ST'),('SV'),
 ('SX'),('SY'),('SZ'),('TC'),('TD'),('TF'),('TG'),('TH'),('TJ'),('TK'),
 ('TL'),('TM'),('TN'),('TO'),('TR'),('TT'),('TV'),('TW'),('TZ'),('UA'),
 ('UG'),('UM'),('US'),('UY'),('UZ'),('VA'),('VC'),('VE'),('VG'),('VI'),
 ('VN'),('VU'),('WF'),('WS'),('YE'),('YT'),('ZA'),('ZM'),('ZW'),
 ('UK'),('EL'),('XK')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS letture_sospette (
    id BIGSERIAL PRIMARY KEY,
    at TIMESTAMPTZ NOT NULL DEFAULT now(),
    platform_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    attive_prima INTEGER NOT NULL,
    trovate INTEGER NOT NULL,
    confermate INTEGER NOT NULL,
    http_status INTEGER,
    campione TEXT
);
CREATE TABLE IF NOT EXISTS canarini (
    platform_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    attese INTEGER NOT NULL,
    scelto_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (platform_id, slug)
);
CREATE TABLE IF NOT EXISTS canarini_esiti (
    id BIGSERIAL PRIMARY KEY,
    at TIMESTAMPTZ NOT NULL DEFAULT now(),
    platform_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    trovate INTEGER,
    attese INTEGER NOT NULL,
    campione TEXT
);
CREATE TABLE IF NOT EXISTS officina_riparazioni (
    id BIGSERIAL PRIMARY KEY,
    at TIMESTAMPTZ NOT NULL DEFAULT now(),
    platform_id TEXT NOT NULL,
    motivo TEXT NOT NULL,
    esito TEXT NOT NULL,
    commit TEXT,
    dettaglio TEXT,
    durata_s INTEGER
);

CREATE TABLE IF NOT EXISTS azienda_paese (
    platform_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    country TEXT NOT NULL,
    jobs INTEGER NOT NULL,
    first_seen TIMESTAMPTZ DEFAULT now() NOT NULL,
    last_seen TIMESTAMPTZ DEFAULT now() NOT NULL
);
CREATE TABLE IF NOT EXISTS azienda_skill (
    platform_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    skill TEXT NOT NULL,
    mentions INTEGER NOT NULL,
    first_seen TIMESTAMPTZ DEFAULT now() NOT NULL,
    last_seen TIMESTAMPTZ DEFAULT now() NOT NULL,
    mentions_title INTEGER DEFAULT 0 NOT NULL
);
ALTER TABLE azienda_skill ADD COLUMN IF NOT EXISTS mentions_title INTEGER DEFAULT 0 NOT NULL;

CREATE TABLE IF NOT EXISTS aziende_pdl (
    dominio TEXT NOT NULL,
    pdl_id TEXT,
    nome TEXT,
    fondata INTEGER,
    fascia TEXT,
    localita TEXT,
    regione TEXT,
    paese TEXT,
    paese_nome TEXT,
    settore TEXT,
    linkedin_url TEXT,
    fonte TEXT NOT NULL,
    aggiornato TIMESTAMPTZ DEFAULT now() NOT NULL
);
CREATE TABLE IF NOT EXISTS bilanci (
    lei TEXT NOT NULL,
    periodo_fine DATE NOT NULL,
    fonte TEXT NOT NULL,
    nome TEXT,
    paese TEXT,
    valuta TEXT,
    ricavi NUMERIC,
    utile NUMERIC,
    attivo NUMERIC,
    patrimonio NUMERIC,
    dipendenti INTEGER,
    periodo_inizio DATE,
    fxo_id TEXT,
    fatti INTEGER,
    aggiornato TIMESTAMPTZ DEFAULT now() NOT NULL,
    dominio TEXT
);
ALTER TABLE bilanci ADD COLUMN IF NOT EXISTS dominio TEXT;

CREATE TABLE IF NOT EXISTS estrazioni_v2b (
    job_id UUID NOT NULL,
    tecnologie JSONB,
    sintesi TEXT,
    modello TEXT NOT NULL,
    testo_hash TEXT,
    creato_at TIMESTAMPTZ DEFAULT now() NOT NULL
);
CREATE TABLE IF NOT EXISTS etichette_deepseek (
    job_id UUID NOT NULL,
    family TEXT,
    seniority TEXT,
    employment_type TEXT,
    remote TEXT,
    settore TEXT,
    citta TEXT,
    regione TEXT,
    paese TEXT,
    sedi_multiple BOOLEAN,
    lingue_obbligatorie TEXT[],
    lingue_gradite TEXT[],
    tecnologie JSONB,
    n_tecnologie INTEGER,
    salario_min NUMERIC,
    salario_max NUMERIC,
    salario_valuta TEXT,
    salario_periodo TEXT,
    sintesi TEXT,
    sintesi_ok BOOLEAN,
    n_parole_sintesi INTEGER,
    fonte JSONB,
    prove JSONB,
    modello TEXT DEFAULT 'deepseek-flash'::text,
    giro TEXT DEFAULT '200k-2026-09-14'::text,
    caricato_il TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS incidenti (
    id BIGINT NOT NULL,
    chiave TEXT NOT NULL,
    gravita TEXT NOT NULL,
    titolo TEXT NOT NULL,
    dettaglio TEXT,
    stato TEXT DEFAULT 'aperto'::text NOT NULL,
    aperto_at TIMESTAMPTZ DEFAULT now() NOT NULL,
    aggiornato_at TIMESTAMPTZ DEFAULT now() NOT NULL,
    risolto_at TIMESTAMPTZ,
    risolto_da TEXT,
    cura TEXT,
    telegram_id TEXT,
    escalato BOOLEAN DEFAULT false NOT NULL
);
DO $$ BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public' AND c.relname='incidenti_id_seq' AND c.relkind='S'
  ) THEN
    CREATE SEQUENCE incidenti_id_seq START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
  END IF;
END $$;
ALTER SEQUENCE incidenti_id_seq OWNED BY incidenti.id;
ALTER TABLE ONLY incidenti ALTER COLUMN id SET DEFAULT nextval('incidenti_id_seq'::regclass);

CREATE TABLE IF NOT EXISTS medico_visite (
    id BIGINT NOT NULL,
    at TIMESTAMPTZ DEFAULT now() NOT NULL,
    tipo TEXT NOT NULL,
    motivo TEXT NOT NULL,
    esito TEXT,
    durata_s INTEGER,
    rivista BOOLEAN DEFAULT false NOT NULL,
    CONSTRAINT medico_visite_tipo_check
      CHECK (tipo = ANY (ARRAY['visita'::text, 'chat'::text, 'guardiano'::text, 'officina'::text]))
);
DO $$ BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public' AND c.relname='medico_visite_id_seq' AND c.relkind='S'
  ) THEN
    CREATE SEQUENCE medico_visite_id_seq START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
  END IF;
END $$;
ALTER SEQUENCE medico_visite_id_seq OWNED BY medico_visite.id;
ALTER TABLE ONLY medico_visite ALTER COLUMN id SET DEFAULT nextval('medico_visite_id_seq'::regclass);

CREATE TABLE IF NOT EXISTS n5_vitali (
    at TIMESTAMPTZ DEFAULT now() NOT NULL,
    mem_libera_mb INTEGER,
    mem_totale_mb INTEGER,
    carico NUMERIC,
    processi_str TEXT,
    processi_tot INTEGER,
    descrittori INTEGER,
    disco_root_mb INTEGER,
    zombi INTEGER,
    gpu_uso TEXT,
    grossi TEXT,
    gtt_usata_mb INTEGER,
    gtt_totale_mb INTEGER
);
CREATE TABLE IF NOT EXISTS operaio_battiti (
    nome TEXT NOT NULL,
    battito TIMESTAMPTZ NOT NULL,
    note TEXT
);
CREATE TABLE IF NOT EXISTS radar_indeed (
    chiave TEXT NOT NULL,
    tipo TEXT NOT NULL,
    dominio TEXT,
    platform_id TEXT,
    slug TEXT,
    azienda TEXT,
    paese TEXT,
    url_esempio TEXT,
    viste INTEGER DEFAULT 1 NOT NULL,
    primo_visto TIMESTAMPTZ DEFAULT now() NOT NULL,
    ultimo_visto TIMESTAMPTZ DEFAULT now() NOT NULL
);
CREATE TABLE IF NOT EXISTS sprint_coda (id UUID, ord BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS stipendi_benchmark (
    country TEXT NOT NULL,
    currency TEXT NOT NULL,
    family TEXT NOT NULL,
    seniority TEXT DEFAULT ''::text NOT NULL,
    p25 INTEGER NOT NULL,
    p50 INTEGER NOT NULL,
    p75 INTEGER NOT NULL,
    n INTEGER NOT NULL,
    aggiornato TIMESTAMPTZ DEFAULT now() NOT NULL
);
ALTER TABLE stipendi_benchmark ADD COLUMN IF NOT EXISTS companies INTEGER NOT NULL DEFAULT 0;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.azienda_paese'::regclass AND conname='azienda_paese_pkey') THEN
    ALTER TABLE azienda_paese ADD CONSTRAINT azienda_paese_pkey PRIMARY KEY (platform_id, slug, country);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.azienda_skill'::regclass AND conname='azienda_skill_pkey') THEN
    ALTER TABLE azienda_skill ADD CONSTRAINT azienda_skill_pkey PRIMARY KEY (platform_id, slug, skill);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.aziende_pdl'::regclass AND conname='aziende_pdl_pkey') THEN
    ALTER TABLE aziende_pdl ADD CONSTRAINT aziende_pdl_pkey PRIMARY KEY (dominio);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.bilanci'::regclass AND conname='bilanci_pkey') THEN
    ALTER TABLE bilanci ADD CONSTRAINT bilanci_pkey PRIMARY KEY (lei, periodo_fine, fonte);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.estrazioni_v2b'::regclass AND conname='estrazioni_v2b_pkey') THEN
    ALTER TABLE estrazioni_v2b ADD CONSTRAINT estrazioni_v2b_pkey PRIMARY KEY (job_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.etichette_deepseek'::regclass AND conname='etichette_deepseek_pkey') THEN
    ALTER TABLE etichette_deepseek ADD CONSTRAINT etichette_deepseek_pkey PRIMARY KEY (job_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.incidenti'::regclass AND conname='incidenti_pkey') THEN
    ALTER TABLE incidenti ADD CONSTRAINT incidenti_pkey PRIMARY KEY (id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.medico_visite'::regclass AND conname='medico_visite_pkey') THEN
    ALTER TABLE medico_visite ADD CONSTRAINT medico_visite_pkey PRIMARY KEY (id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.operaio_battiti'::regclass AND conname='operaio_battiti_pkey') THEN
    ALTER TABLE operaio_battiti ADD CONSTRAINT operaio_battiti_pkey PRIMARY KEY (nome);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.radar_indeed'::regclass AND conname='radar_indeed_pkey') THEN
    ALTER TABLE radar_indeed ADD CONSTRAINT radar_indeed_pkey PRIMARY KEY (chiave);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.sprint_coda'::regclass AND conname='sprint_coda_pkey') THEN
    ALTER TABLE sprint_coda ADD CONSTRAINT sprint_coda_pkey PRIMARY KEY (ord);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.stipendi_benchmark'::regclass AND conname='stipendi_benchmark_pkey') THEN
    ALTER TABLE stipendi_benchmark ADD CONSTRAINT stipendi_benchmark_pkey PRIMARY KEY (country, currency, family, seniority);
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid='public.ats_jobs'::regclass
      AND conname='ats_jobs_platform_slug_external_key'
  ) THEN
    IF EXISTS (
      SELECT 1 FROM pg_indexes
      WHERE schemaname='public' AND tablename='ats_jobs'
        AND indexname='ats_jobs_platform_slug_external_idx'
    ) THEN
      ALTER TABLE ats_jobs ADD CONSTRAINT ats_jobs_platform_slug_external_key
        UNIQUE USING INDEX ats_jobs_platform_slug_external_idx;
    ELSE
      ALTER TABLE ats_jobs ADD CONSTRAINT ats_jobs_platform_slug_external_key
        UNIQUE (platform_id, slug, external_id);
    END IF;
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid='public.ats_jobs'::regclass
      AND conname='ats_jobs_platform_id_external_id_key'
  ) THEN
    ALTER TABLE ats_jobs DROP CONSTRAINT ats_jobs_platform_id_external_id_key;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid='public.ats_companies'::regclass
      AND conname='ats_companies_source_type_check'
  ) THEN
    ALTER TABLE ats_companies ADD CONSTRAINT ats_companies_source_type_check
      CHECK (source_type IN ('direct', 'aggregator', 'staffing', 'public_board')) NOT VALID;
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid='public.ats_companies'::regclass
      AND conname='ats_companies_source_type_check' AND NOT convalidated
  ) THEN
    ALTER TABLE ats_companies VALIDATE CONSTRAINT ats_companies_source_type_check;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
      AND conname='ats_jobs_posted_at_minima_check'
  ) THEN
    ALTER TABLE ats_jobs ADD CONSTRAINT ats_jobs_posted_at_minima_check
      CHECK (posted_at IS NULL OR posted_at >= TIMESTAMPTZ '2020-01-01 00:00:00+00') NOT VALID;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conrelid='public.ats_jobs'::regclass
      AND conname='ats_jobs_absence_count_check'
  ) THEN
    ALTER TABLE ats_jobs ADD CONSTRAINT ats_jobs_absence_count_check
      CHECK (absence_count >= 0) NOT VALID;
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS sintesi_mt5 (
    job_id UUID PRIMARY KEY,
    sintesi TEXT,
    fiducia REAL,
    modello TEXT NOT NULL,
    testo_hash TEXT,
    sintesi_originale TEXT,
    sintesi_pulita TEXT,
    frasi_tolte INTEGER,
    pulita_at TIMESTAMPTZ,
    ripassata_at TIMESTAMPTZ,
    presa_ripasso_at TIMESTAMPTZ,
    creato_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE sintesi_mt5 ADD COLUMN IF NOT EXISTS sintesi_pulita TEXT;
ALTER TABLE sintesi_mt5 ADD COLUMN IF NOT EXISTS pulita_at TIMESTAMPTZ;
ALTER TABLE sintesi_mt5 ADD COLUMN IF NOT EXISTS frasi_tolte INTEGER;

CREATE TABLE IF NOT EXISTS caccia_resa (
    platform_id TEXT PRIMARY KEY,
    provate INTEGER NOT NULL,
    trovate INTEGER NOT NULL,
    resa REAL,
    aggiornato_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS aziende_vendibili (
    company_id UUID PRIMARY KEY,
    nome TEXT,
    nome_fonte TEXT,
    piattaforma TEXT,
    slug TEXT,
    dominio TEXT,
    dominio_fonte TEXT,
    dominio_livello SMALLINT,
    dominio_e_carriere BOOLEAN NOT NULL DEFAULT false,
    paese TEXT,
    settore TEXT,
    dipendenti TEXT,
    lei TEXT,
    offerte_attive INTEGER NOT NULL DEFAULT 0,
    ultima_offerta TIMESTAMPTZ,
    offerte_lette INTEGER NOT NULL DEFAULT 0,
    tecnologie JSONB,
    n_tecnologie INTEGER NOT NULL DEFAULT 0,
    nomi_dichiarati INTEGER,
    e_bacheca BOOLEAN NOT NULL DEFAULT false,
    canonico_id UUID,
    aggiornato_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS wa_inbox (
    id BIGSERIAL PRIMARY KEY,
    telefono TEXT NOT NULL,
    testo TEXT NOT NULL DEFAULT '',
    da_noi BOOLEAN NOT NULL DEFAULT false,
    ricevuto_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS tecnologie_v1 (
    job_id UUID PRIMARY KEY,
    tecnologie JSONB NOT NULL,
    quante INTEGER NOT NULL,
    modello TEXT NOT NULL,
    soglia REAL NOT NULL,
    testo_hash TEXT,
    creato_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS offerte_dettagli (
    job_id UUID PRIMARY KEY REFERENCES ats_jobs(id) ON DELETE CASCADE,
    management_level TEXT,
    is_decision_maker BOOLEAN,
    shift_schedule TEXT,
    shift_testo TEXT,
    work_hours TEXT,
    is_urgently_hiring BOOLEAN,
    benefits JSONB,
    benefits_dichiarati TEXT,
    salary_text TEXT,
    valid_through DATE,
    state TEXT,
    postal_code TEXT,
    latitude REAL,
    longitude REAL,
    geo_da TEXT,
    applicants_count INTEGER,
    is_easy_apply BOOLEAN,
    recruiter JSONB,
    calcolato_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS tecnologie_ricerca (
    job_id UUID,
    tecnologia TEXT,
    posted_at TIMESTAMPTZ,
    PRIMARY KEY (job_id, tecnologia)
);

CREATE TABLE IF NOT EXISTS aziende_registro (
    company_id UUID NOT NULL REFERENCES ats_companies(id) ON DELETE CASCADE,
    fonte TEXT NOT NULL,
    legal_name TEXT,
    registro_id TEXT,
    legal_form_code TEXT,
    legal_form TEXT,
    street TEXT,
    postal_code TEXT,
    city TEXT,
    region TEXT,
    country TEXT,
    latitude REAL,
    longitude REAL,
    founded DATE,
    website TEXT,
    categoria TEXT,
    status TEXT,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (company_id, fonte)
);
CREATE TABLE IF NOT EXISTS aziende_dettagli (
    company_id UUID PRIMARY KEY REFERENCES ats_companies(id) ON DELETE CASCADE,
    size_range TEXT,
    size_da TEXT,
    employees_best INTEGER,
    employees_scope TEXT,
    legal_name TEXT,
    legal_form TEXT,
    legal_form_code TEXT,
    registration_id TEXT,
    founded DATE,
    founded_da TEXT,
    hq_latitude REAL,
    hq_longitude REAL,
    locations JSONB,
    n_locations INTEGER,
    hq_country TEXT,
    hq_state TEXT,
    hq_city TEXT,
    hq_street TEXT,
    hq_zipcode TEXT,
    hq_full_address TEXT,
    hq_da TEXT,
    description TEXT,
    description_da TEXT,
    external_urls JSONB,
    keywords JSONB,
    calcolato_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE aziende_dettagli ADD COLUMN IF NOT EXISTS employees_scope TEXT;
ALTER TABLE aziende_dettagli ADD COLUMN IF NOT EXISTS legal_name TEXT;
ALTER TABLE aziende_dettagli ADD COLUMN IF NOT EXISTS legal_form TEXT;
ALTER TABLE aziende_dettagli ADD COLUMN IF NOT EXISTS legal_form_code TEXT;
ALTER TABLE aziende_dettagli ADD COLUMN IF NOT EXISTS registration_id TEXT;
ALTER TABLE aziende_dettagli ADD COLUMN IF NOT EXISTS founded DATE;
ALTER TABLE aziende_dettagli ADD COLUMN IF NOT EXISTS founded_da TEXT;
ALTER TABLE aziende_dettagli ADD COLUMN IF NOT EXISTS hq_latitude REAL;
ALTER TABLE aziende_dettagli ADD COLUMN IF NOT EXISTS hq_longitude REAL;

CREATE TABLE IF NOT EXISTS elf_codes (
    codice TEXT PRIMARY KEY,
    paese TEXT,
    nome TEXT,
    letto_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS kbo_imprese (
    numero TEXT PRIMARY KEY,
    stato TEXT,
    forma_codice TEXT,
    forma TEXT,
    inizio DATE,
    nome TEXT,
    nomi TEXT,
    via TEXT,
    civico TEXT,
    cap TEXT,
    comune TEXT,
    nace TEXT,
    nome_norm TEXT
);
CREATE TABLE IF NOT EXISTS ca_imprese (
    numero TEXT PRIMARY KEY,
    bn TEXT,
    nome TEXT,
    nome2 TEXT,
    legge TEXT,
    stato TEXT,
    anniversario DATE,
    via TEXT,
    citta TEXT,
    provincia TEXT,
    paese TEXT,
    cap TEXT,
    nome_norm TEXT
);

CREATE TABLE IF NOT EXISTS ats_geo_registry (
    geonameid BIGINT PRIMARY KEY,
    country TEXT NOT NULL,
    state TEXT,
    city TEXT,
    snapshot_version TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ats_jobs_search_outbox (
    job_id UUID PRIMARY KEY,
    op TEXT NOT NULL CHECK (op IN ('upsert', 'delete')),
    queued_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ats_delta_hash (
    job_id UUID PRIMARY KEY REFERENCES ats_jobs(id) ON DELETE CASCADE,
    content_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_emitted_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS ats_delta_state (
    chiave TEXT PRIMARY KEY,
    valore TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS technology_catalog (
    technology_id BIGSERIAL PRIMARY KEY,
    public_slug TEXT NOT NULL UNIQUE,
    canonical_name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    provenance JSONB NOT NULL DEFAULT '[]'::jsonb,
    status TEXT NOT NULL DEFAULT 'pending_backfill',
    source_present BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS technology_aliases (
    alias_id BIGSERIAL PRIMARY KEY,
    technology_id BIGINT NOT NULL REFERENCES technology_catalog(technology_id),
    alias TEXT NOT NULL,
    alias_fold TEXT NOT NULL,
    provenance TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (technology_id, alias),
    UNIQUE (alias_fold)
);
CREATE TABLE IF NOT EXISTS technology_context_rules (
    rule_id BIGSERIAL PRIMARY KEY,
    technology_id BIGINT NOT NULL REFERENCES technology_catalog(technology_id),
    rule_name TEXT NOT NULL,
    positive_pattern TEXT,
    negative_pattern TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (technology_id, rule_name)
);
CREATE TABLE IF NOT EXISTS technology_candidates (
    candidate_id BIGSERIAL PRIMARY KEY,
    mention TEXT NOT NULL,
    mention_fold TEXT NOT NULL,
    distinct_companies INTEGER NOT NULL DEFAULT 0,
    sample_sentences JSONB NOT NULL DEFAULT '[]'::jsonb,
    common_word BOOLEAN NOT NULL DEFAULT false,
    geo_blocked BOOLEAN NOT NULL DEFAULT false,
    gate_score REAL,
    gate_result TEXT NOT NULL DEFAULT 'pending',
    gate_report JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    evaluated_at TIMESTAMPTZ,
    UNIQUE (mention_fold)
);
CREATE TABLE IF NOT EXISTS technology_mentions (
    mention_id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES ats_jobs(id) ON DELETE CASCADE,
    mention TEXT NOT NULL,
    source TEXT NOT NULL,
    testo_hash TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, mention, source)
);
CREATE TABLE IF NOT EXISTS technology_backfill (
    technology_id BIGINT NOT NULL REFERENCES technology_catalog(technology_id),
    job_id UUID NOT NULL REFERENCES ats_jobs(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending',
    matched_at TIMESTAMPTZ,
    PRIMARY KEY (technology_id, job_id)
);
CREATE TABLE IF NOT EXISTS job_technologies (
    job_id UUID NOT NULL REFERENCES ats_jobs(id) ON DELETE CASCADE,
    technology_id BIGINT NOT NULL REFERENCES technology_catalog(technology_id),
    first_posted_at TIMESTAMPTZ,
    last_posted_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, technology_id)
);
CREATE TABLE IF NOT EXISTS technology_publication_gate (
    technology_id BIGINT PRIMARY KEY REFERENCES technology_catalog(technology_id),
    passed BOOLEAN NOT NULL,
    report JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS skill_catalog (
    skill_id TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL UNIQUE,
    provenance JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS skill_aliases (
    alias_id BIGSERIAL PRIMARY KEY,
    skill_id TEXT NOT NULL REFERENCES skill_catalog(skill_id),
    alias TEXT NOT NULL,
    alias_normalized TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (skill_id, alias),
    UNIQUE (alias_normalized)
);
CREATE TABLE IF NOT EXISTS job_skills (
    job_id UUID NOT NULL REFERENCES ats_jobs(id) ON DELETE CASCADE,
    skill_id TEXT NOT NULL REFERENCES skill_catalog(skill_id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, skill_id)
);
CREATE TABLE IF NOT EXISTS technology_sync_state (
    singleton BOOLEAN PRIMARY KEY DEFAULT true CHECK (singleton),
    catalog_hash TEXT,
    backfill_after UUID,
    backfill_watermark UUID,
    backfill_completed_at TIMESTAMPTZ,
    incremental_watermark TIMESTAMPTZ,
    incremental_target TIMESTAMPTZ,
    incremental_cursor_at TIMESTAMPTZ,
    incremental_cursor_id UUID,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (backfill_completed_at IS NULL OR catalog_hash IS NOT NULL),
    CHECK ((incremental_cursor_at IS NULL) = (incremental_cursor_id IS NULL)),
    CHECK (incremental_target IS NOT NULL OR incremental_cursor_at IS NULL),
    CHECK (incremental_target IS NULL OR incremental_watermark IS NULL
           OR incremental_target >= incremental_watermark)
);
CREATE TABLE IF NOT EXISTS technology_backfill_cursor (
    technology_id BIGINT NOT NULL REFERENCES technology_catalog(technology_id) ON DELETE CASCADE,
    alias TEXT NOT NULL,
    after_job_id UUID NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (technology_id, alias)
);
CREATE TABLE IF NOT EXISTS technology_publication_pending (
    job_id UUID PRIMARY KEY,
    queued_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

DO $$
BEGIN
  IF to_regclass('public.ats_jobs_platform_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_jobs_platform_idx ON ats_jobs(platform_id, fetched_at DESC);
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS job_classifications_family_idx ON job_classifications(family);
CREATE INDEX IF NOT EXISTS job_classifications_accordo_idx
    ON job_classifications (family) WHERE v1_family IS NOT NULL AND v1_family = family;
CREATE INDEX IF NOT EXISTS job_classifications_senza_parere_idx
    ON job_classifications (job_id) WHERE v1_family IS NULL;
DO $$
BEGIN
  IF to_regclass('public.ats_jobs_salario_da_leggere_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_jobs_salario_da_leggere_idx
        ON ats_jobs (id) WHERE expired_at IS NULL AND salary_min IS NULL AND salary_testo_at IS NULL;
  END IF;
END $$;
DO $$
BEGIN
  IF to_regclass('public.company_domains_status_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS company_domains_status_idx
        ON company_domains(status, employees DESC NULLS LAST);
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS letture_sospette_at_idx ON letture_sospette (at DESC);
CREATE INDEX IF NOT EXISTS canarini_esiti_at_idx ON canarini_esiti (at DESC);
DO $$
BEGIN
  IF to_regclass('public.ats_jobs_locale_v1_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_jobs_locale_v1_idx
        ON ats_jobs (posted_at DESC) WHERE expired_at IS NULL AND locale_v1_at IS NULL;
  END IF;
END $$;
DO $$
BEGIN
  IF to_regclass('public.ats_jobs_dichiarati_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_jobs_dichiarati_idx
        ON ats_jobs (fetched_at DESC) WHERE expired_at IS NULL AND dichiarati_at IS NULL;
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS aziende_pdl_paese_idx ON aziende_pdl USING btree (paese);
CREATE INDEX IF NOT EXISTS bilanci_paese_idx ON bilanci USING btree (paese);
CREATE INDEX IF NOT EXISTS estrazioni_v2b_creato ON estrazioni_v2b USING btree (creato_at);
CREATE INDEX IF NOT EXISTS estrazioni_v2b_hash ON estrazioni_v2b USING btree (testo_hash);
CREATE INDEX IF NOT EXISTS etichette_deepseek_family ON etichette_deepseek USING btree (family);
CREATE INDEX IF NOT EXISTS etichette_deepseek_tec ON etichette_deepseek USING gin (tecnologie);
CREATE INDEX IF NOT EXISTS incidenti_aperti_idx ON incidenti USING btree (chiave) WHERE stato <> 'risolto'::text;
CREATE INDEX IF NOT EXISTS n5_vitali_at_idx ON n5_vitali USING btree (at DESC);
CREATE INDEX IF NOT EXISTS sintesi_mt5_ripasso_idx
    ON sintesi_mt5 (fiducia) WHERE ripassata_at IS NULL AND sintesi IS NOT NULL;
CREATE INDEX IF NOT EXISTS sintesi_mt5_hash_idx ON sintesi_mt5 (testo_hash);
DO $$
BEGIN
  IF to_regclass('public.ats_companies_livello_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_companies_livello_idx
        ON ats_companies (site_domain_livello) WHERE site_domain IS NOT NULL;
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS aziende_vendibili_dominio_idx ON aziende_vendibili (dominio) WHERE dominio IS NOT NULL;
CREATE INDEX IF NOT EXISTS aziende_vendibili_paese_idx ON aziende_vendibili (paese);
CREATE INDEX IF NOT EXISTS aziende_vendibili_settore_idx ON aziende_vendibili (settore);
CREATE INDEX IF NOT EXISTS aziende_vendibili_tec_idx ON aziende_vendibili USING gin (tecnologie);
CREATE INDEX IF NOT EXISTS aziende_vendibili_canonico_idx ON aziende_vendibili (canonico_id);
CREATE INDEX IF NOT EXISTS aziende_vendibili_bacheca_idx ON aziende_vendibili (e_bacheca) WHERE e_bacheca;
CREATE INDEX IF NOT EXISTS wa_inbox_recenti_idx ON wa_inbox (ricevuto_at DESC);
CREATE INDEX IF NOT EXISTS wa_inbox_telefono_idx ON wa_inbox (telefono, ricevuto_at DESC);
CREATE INDEX IF NOT EXISTS tecnologie_v1_creato ON tecnologie_v1 (creato_at);
CREATE INDEX IF NOT EXISTS tecnologie_v1_hash ON tecnologie_v1 (testo_hash);
CREATE INDEX IF NOT EXISTS tecnologie_v1_gin ON tecnologie_v1 USING gin (tecnologie);
DO $$
BEGIN
  IF to_regclass('public.ats_jobs_dettagli_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_jobs_dettagli_idx
        ON ats_jobs (dettagli_at) WHERE dettagli_at IS NULL AND expired_at IS NULL;
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS tecnologie_v1_tecnologie_ci_gin
    ON tecnologie_v1 USING gin ((lower(tecnologie::text)::jsonb));
CREATE INDEX IF NOT EXISTS tecnologie_ricerca_ordine_idx
    ON tecnologie_ricerca (tecnologia, posted_at DESC NULLS LAST, job_id);
DO $$
BEGIN
  IF to_regclass('public.ats_jobs_attive_platform_country_v2_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_jobs_attive_platform_country_v2_idx
        ON ats_jobs (platform_id, country, posted_at DESC NULLS LAST, id) WHERE expired_at IS NULL;
  END IF;
END $$;
DO $$
BEGIN
  IF to_regclass('public.ats_jobs_attive_country_v2_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_jobs_attive_country_v2_idx
        ON ats_jobs (country, posted_at DESC NULLS LAST, id) WHERE expired_at IS NULL;
  END IF;
END $$;
DO $$
BEGIN
  IF to_regclass('public.ats_jobs_attive_posted_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_jobs_attive_posted_idx
        ON ats_jobs (posted_at DESC NULLS LAST, id) WHERE expired_at IS NULL;
  END IF;
END $$;
DO $$
BEGIN
  IF to_regclass('public.ats_jobs_duplicate_key_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_jobs_duplicate_key_idx
        ON ats_jobs (duplicate_key) WHERE duplicate_key IS NOT NULL;
  END IF;
END $$;
DO $$
BEGIN
  IF to_regclass('public.ats_companies_lei_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_companies_lei_idx ON ats_companies (lei);
  END IF;
END $$;
DO $$
BEGIN
  IF to_regclass('public.company_domains_lei_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS company_domains_lei_idx ON company_domains (lei);
  END IF;
END $$;
DO $$
BEGIN
  IF to_regclass('public.ats_companies_source_type_platform_idx') IS NULL THEN
    CREATE INDEX IF NOT EXISTS ats_companies_source_type_platform_idx
        ON ats_companies (source_type, platform_id);
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS ats_jobs_search_outbox_queued_idx
    ON ats_jobs_search_outbox (queued_at);
CREATE INDEX IF NOT EXISTS kbo_imprese_nome_norm_idx ON kbo_imprese (nome_norm);
CREATE INDEX IF NOT EXISTS ca_imprese_nome_norm_idx ON ca_imprese (nome_norm);
CREATE INDEX IF NOT EXISTS ca_imprese_nome2_norm_idx ON ca_imprese (nome2) WHERE nome2 IS NOT NULL;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relname = 'ats_jobs'
      AND c.reloptions IS NULL
  ) THEN
    ALTER TABLE ats_jobs SET (
        autovacuum_vacuum_threshold = 1000,
        autovacuum_vacuum_scale_factor = 0.02
    );
  END IF;
END $$;

CREATE OR REPLACE FUNCTION valida_country() RETURNS trigger AS $$
BEGIN
  IF NEW.country IS NOT NULL THEN
    NEW.country := upper(trim(NEW.country));
    IF NOT EXISTS (SELECT 1 FROM iso_paesi WHERE code = NEW.country) THEN
      NEW.country := NULL;
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION riempi_posted_at() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.posted_at IS NULL THEN
    NEW.posted_at := OLD.posted_at;
    NEW.posted_at_estimated := OLD.posted_at_estimated;
    RETURN NEW;
  END IF;
  IF NEW.posted_at IS NOT NULL
     AND (NEW.posted_at < TIMESTAMPTZ '2020-01-01 00:00:00+00'
          OR NEW.posted_at > now() + interval '2 days') THEN
    IF TG_OP = 'UPDATE' AND OLD.posted_at IS NOT NULL
       AND OLD.posted_at >= TIMESTAMPTZ '2020-01-01 00:00:00+00'
       AND OLD.posted_at <= now() + interval '2 days' THEN
      NEW.posted_at := OLD.posted_at;
      NEW.posted_at_estimated := OLD.posted_at_estimated;
    ELSE
      NEW.posted_at := greatest(TIMESTAMPTZ '2020-01-01 00:00:00+00',
          least(now(), COALESCE(NEW.created_at, NEW.fetched_at, now())));
      NEW.posted_at_estimated := true;
    END IF;
  ELSIF TG_OP = 'UPDATE' AND OLD.posted_at_estimated
        AND NEW.posted_at IS DISTINCT FROM OLD.posted_at THEN
    NEW.posted_at_estimated := false;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION ats_ciclo_vita_guardia() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.active_since := COALESCE(NEW.active_since, NEW.created_at, NEW.fetched_at, now());
    NEW.absent_since := NULL;
    NEW.absence_count := 0;
    RETURN NEW;
  END IF;
  IF NEW.expired_at IS NULL THEN
    IF OLD.expired_at IS NOT NULL THEN
      NEW.active_since := now();
      NEW.closure_reason := NULL;
    ELSE
      NEW.active_since := COALESCE(OLD.active_since, OLD.created_at, OLD.fetched_at, now());
    END IF;
    NEW.absent_since := NULL;
    NEW.absence_count := 0;
  ELSIF OLD.expired_at IS NULL THEN
    NEW.closure_reason := COALESCE(NEW.closure_reason, 'sconosciuta');
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION ats_slug_minuscolo() RETURNS trigger AS $f$
BEGIN
    IF NEW.platform_id IN ('smartrecruiters', 'ashby') THEN
        NEW.slug := lower(NEW.slug);
    END IF;
    RETURN NEW;
END $f$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION tecnologie_ricerca_rigenera_job(p_job_id UUID)
RETURNS void LANGUAGE sql AS $f$
  DELETE FROM tecnologie_ricerca WHERE job_id = p_job_id;
  INSERT INTO tecnologie_ricerca (job_id, tecnologia, posted_at)
  SELECT DISTINCT j.id, v.tecnologia, j.posted_at FROM ats_jobs j
  JOIN LATERAL (
    SELECT c.public_slug AS tecnologia FROM job_technologies jt
    JOIN technology_catalog c ON c.technology_id=jt.technology_id AND c.status='published'
    WHERE jt.job_id=p_job_id
    UNION
    SELECT c.public_slug FROM tecnologie_v1 tv
    CROSS JOIN LATERAL jsonb_array_elements_text(
      CASE WHEN jsonb_typeof(tv.tecnologie)='array' THEN tv.tecnologie ELSE '[]'::jsonb END
    ) AS elemento(valore)
    JOIN technology_aliases a ON a.alias_fold=lower(elemento.valore)
    JOIN technology_catalog c ON c.technology_id=a.technology_id AND c.status='published'
    WHERE tv.job_id=p_job_id
  ) v ON true WHERE j.id=p_job_id
  ON CONFLICT (job_id, tecnologia) DO NOTHING;
$f$;

CREATE OR REPLACE FUNCTION tecnologie_ricerca_sincronizza_v1()
RETURNS trigger LANGUAGE plpgsql AS $f$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM tecnologie_ricerca_rigenera_job(OLD.job_id);
        RETURN NULL;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.job_id IS DISTINCT FROM OLD.job_id THEN
        PERFORM tecnologie_ricerca_rigenera_job(OLD.job_id);
    END IF;
    PERFORM tecnologie_ricerca_rigenera_job(NEW.job_id);
    RETURN NULL;
END;
$f$;

CREATE OR REPLACE FUNCTION tecnologie_ricerca_aggiorna_posted_at()
RETURNS trigger LANGUAGE plpgsql AS $f$
BEGIN
    IF NEW.posted_at IS DISTINCT FROM OLD.posted_at THEN
        UPDATE tecnologie_ricerca SET posted_at = NEW.posted_at WHERE job_id = NEW.id;
    END IF;
    RETURN NULL;
END;
$f$;

CREATE OR REPLACE FUNCTION ats_content_updated_job() RETURNS trigger AS $f$
BEGIN
    IF COALESCE(current_setting('nivult.skip_content_updated', true), '') = 'on' THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'INSERT' THEN
        NEW.content_updated_at := COALESCE(NEW.content_updated_at, now());
        RETURN NEW;
    END IF;
    IF ROW(NEW.platform_id, NEW.slug, NEW.external_id, NEW.title, NEW.url,
           NEW.location, NEW.country, NEW.city, NEW.posted_at, NEW.department,
           NEW.raw, NEW.expired_at, NEW.salary_min, NEW.salary_max,
           NEW.salary_currency, NEW.employment_type, NEW.duplicate_key,
           NEW.salary_period, NEW.seniority, NEW.remote, NEW.skills, NEW.lang,
           NEW.contact_email, NEW.languages_required, NEW.orario, NEW.durata,
           NEW.salary_da, NEW.posted_at_estimated, NEW.created_at)
       IS DISTINCT FROM
       ROW(OLD.platform_id, OLD.slug, OLD.external_id, OLD.title, OLD.url,
           OLD.location, OLD.country, OLD.city, OLD.posted_at, OLD.department,
           OLD.raw, OLD.expired_at, OLD.salary_min, OLD.salary_max,
           OLD.salary_currency, OLD.employment_type, OLD.duplicate_key,
           OLD.salary_period, OLD.seniority, OLD.remote, OLD.skills, OLD.lang,
           OLD.contact_email, OLD.languages_required, OLD.orario, OLD.durata,
           OLD.salary_da, OLD.posted_at_estimated, OLD.created_at) THEN
        NEW.content_updated_at := now();
    END IF;
    RETURN NEW;
END;
$f$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION ats_tocca_job_collegato() RETURNS trigger AS $f$
DECLARE
  campo text;
  cambiato boolean := false;
BEGIN
  IF COALESCE(current_setting('nivult.skip_content_updated', true), '') = 'on' THEN
    RETURN COALESCE(NEW, OLD);
  END IF;
  IF TG_OP = 'DELETE' THEN
    UPDATE ats_jobs SET content_updated_at = now() WHERE id = OLD.job_id;
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' THEN
    cambiato := NEW.job_id IS DISTINCT FROM OLD.job_id;
    FOREACH campo IN ARRAY TG_ARGV LOOP
      IF to_jsonb(NEW) -> campo IS DISTINCT FROM to_jsonb(OLD) -> campo THEN
        cambiato := true;
      END IF;
    END LOOP;
    IF NOT cambiato THEN
      RETURN NEW;
    END IF;
    IF NEW.job_id IS DISTINCT FROM OLD.job_id THEN
      UPDATE ats_jobs SET content_updated_at = now() WHERE id = OLD.job_id;
    END IF;
  END IF;
  UPDATE ats_jobs SET content_updated_at = now() WHERE id = NEW.job_id;
  RETURN NEW;
END;
$f$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION ats_tocca_azienda_collegata() RETURNS trigger AS $f$
BEGIN
  IF COALESCE(current_setting('nivult.skip_content_updated', true), '') = 'on' THEN
    RETURN COALESCE(NEW, OLD);
  END IF;
  IF TG_OP = 'DELETE' THEN
    UPDATE ats_jobs SET content_updated_at = now()
     WHERE platform_id = OLD.platform_id AND slug = OLD.slug;
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE'
     AND ROW(NEW.company_name, NEW.site_domain, NEW.source_type)
         IS NOT DISTINCT FROM ROW(OLD.company_name, OLD.site_domain, OLD.source_type) THEN
    RETURN NEW;
  END IF;
  UPDATE ats_jobs SET content_updated_at = now()
   WHERE platform_id = NEW.platform_id AND slug = NEW.slug;
  RETURN NEW;
END;
$f$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION stipendi_benchmark_aggiornato() RETURNS trigger AS $f$
BEGIN
    IF ROW(NEW.country, NEW.currency, NEW.family, NEW.seniority,
           NEW.p25, NEW.p50, NEW.p75, NEW.n)
       IS DISTINCT FROM
       ROW(OLD.country, OLD.currency, OLD.family, OLD.seniority,
           OLD.p25, OLD.p50, OLD.p75, OLD.n) THEN
        NEW.aggiornato := now();
    END IF;
    RETURN NEW;
END;
$f$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION ats_geo_registry_append_only() RETURNS trigger AS $f$
BEGIN
  RAISE EXCEPTION 'ats_geo_registry e append-only: geonameid %',
    COALESCE(NEW.geonameid, OLD.geonameid);
END;
$f$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION technology_catalog_guard_update() RETURNS trigger AS $f$
BEGIN
  IF OLD.status = 'published' AND (
      NEW.public_slug IS DISTINCT FROM OLD.public_slug
      OR NEW.canonical_name IS DISTINCT FROM OLD.canonical_name
      OR NEW.status IS DISTINCT FROM OLD.status) THEN
    RAISE EXCEPTION 'technology_catalog pubblicato e append-only: %', OLD.technology_id;
  END IF;
  RETURN NEW;
END;
$f$ LANGUAGE plpgsql;
CREATE OR REPLACE FUNCTION technology_catalog_guard_delete() RETURNS trigger AS $f$
BEGIN
  IF OLD.status = 'published' THEN
    RAISE EXCEPTION 'technology_catalog pubblicato non eliminabile: %', OLD.technology_id;
  END IF;
  RETURN OLD;
END;
$f$ LANGUAGE plpgsql;
CREATE OR REPLACE FUNCTION technology_catalog_guard_truncate() RETURNS trigger AS $f$
BEGIN
  IF EXISTS (SELECT 1 FROM technology_catalog WHERE status='published') THEN
    RAISE EXCEPTION 'TRUNCATE technology_catalog vietato con voci pubblicate';
  END IF;
  RETURN NULL;
END;
$f$ LANGUAGE plpgsql;
CREATE OR REPLACE FUNCTION technology_aliases_guard_update() RETURNS trigger AS $f$
DECLARE stato TEXT;
BEGIN
  SELECT status INTO stato FROM technology_catalog WHERE technology_id=OLD.technology_id;
  IF stato = 'published' THEN
    RAISE EXCEPTION 'alias pubblicato non modificabile: %', OLD.alias_id;
  END IF;
  RETURN NEW;
END;
$f$ LANGUAGE plpgsql;
CREATE OR REPLACE FUNCTION technology_aliases_guard_delete() RETURNS trigger AS $f$
DECLARE stato TEXT;
BEGIN
  SELECT status INTO stato FROM technology_catalog WHERE technology_id=OLD.technology_id;
  IF stato = 'published' THEN
    RAISE EXCEPTION 'alias pubblicato non eliminabile: %', OLD.alias_id;
  END IF;
  RETURN OLD;
END;
$f$ LANGUAGE plpgsql;
CREATE OR REPLACE FUNCTION technology_aliases_guard_truncate() RETURNS trigger AS $f$
BEGIN
  IF EXISTS (SELECT 1 FROM technology_catalog WHERE status='published') THEN
    RAISE EXCEPTION 'TRUNCATE technology_aliases vietato con voci pubblicate';
  END IF;
  RETURN NULL;
END;
$f$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION technology_publish(p_technology_id BIGINT) RETURNS void AS $f$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM technology_catalog
                 WHERE technology_id=p_technology_id AND status='pending_backfill') THEN
    RAISE EXCEPTION 'tecnologia % non in pending_backfill', p_technology_id;
  END IF;
  IF EXISTS (SELECT 1 FROM technology_backfill
             WHERE technology_id=p_technology_id AND status<>'done') THEN
    RAISE EXCEPTION 'backfill tecnologia % incompleto', p_technology_id;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM technology_publication_gate
                 WHERE technology_id=p_technology_id AND passed) THEN
    RAISE EXCEPTION 'Golden Gate tecnologia % non superato', p_technology_id;
  END IF;
  UPDATE technology_catalog SET status='published', published_at=now()
  WHERE technology_id=p_technology_id;
  INSERT INTO technology_publication_pending (job_id)
  SELECT DISTINCT jt.job_id FROM job_technologies jt
  WHERE jt.technology_id=p_technology_id
  ON CONFLICT DO NOTHING;
END;
$f$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION ats_jobs_search_raw(raw jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object(
        'description', raw->'description', 'content', raw->'content',
        'descriptionHtml', raw->'descriptionHtml', 'descriptionPlain', raw->'descriptionPlain',
        'externalDescription', raw->'externalDescription', 'jobDescription', raw->'jobDescription',
        'job_description', raw->'job_description', 'Job_Description', raw->'Job_Description',
        'body', raw->'body', 'content_html', raw->'content_html',
        'description_html', raw->'description_html', 'descriptionBody', raw->'descriptionBody',
        'text', raw->'text', '_jobposting', raw->'_jobposting',
        'ShortDescriptionStr', raw->'ShortDescriptionStr', 'company', raw->'company',
        'hiringOrganization', raw->'hiringOrganization', 'employer', raw->'employer',
        'entreprise', raw->'entreprise', 'firma', raw->'firma',
        'company_name', raw->'company_name', 'Company_Name', raw->'Company_Name')
$$;

CREATE OR REPLACE FUNCTION ats_jobs_search_enqueue_job(job UUID, operation TEXT)
RETURNS void LANGUAGE sql AS $$
    INSERT INTO ats_jobs_search_outbox (job_id, op) VALUES (job, operation)
    ON CONFLICT (job_id) DO UPDATE SET op=EXCLUDED.op, queued_at=now()
$$;

CREATE OR REPLACE FUNCTION ats_jobs_search_cambia() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    job UUID;
    operazione TEXT;
    vecchia_chiave TEXT := NULL;
    nuova_chiave TEXT := NULL;
BEGIN
    IF COALESCE(current_setting('nivult.skip_content_updated', true), '') = 'on' THEN
        RETURN COALESCE(NEW, OLD);
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NOT (ROW(OLD.platform_id, OLD.slug, OLD.external_id, OLD.title, OLD.url,
                    OLD.location, OLD.country, OLD.city, OLD.posted_at, OLD.department,
                    OLD.expired_at, OLD.salary_min, OLD.salary_max, OLD.salary_currency,
                    OLD.salary_period, OLD.seniority, OLD.remote, OLD.skills, OLD.lang,
                    OLD.languages_required, OLD.employment_type, OLD.orario, OLD.durata,
                    OLD.salary_da, OLD.posted_at_estimated, OLD.duplicate_key, OLD.created_at)
                IS DISTINCT FROM
                ROW(NEW.platform_id, NEW.slug, NEW.external_id, NEW.title, NEW.url,
                    NEW.location, NEW.country, NEW.city, NEW.posted_at, NEW.department,
                    NEW.expired_at, NEW.salary_min, NEW.salary_max, NEW.salary_currency,
                    NEW.salary_period, NEW.seniority, NEW.remote, NEW.skills, NEW.lang,
                    NEW.languages_required, NEW.employment_type, NEW.orario, NEW.durata,
                    NEW.salary_da, NEW.posted_at_estimated, NEW.duplicate_key, NEW.created_at)
                OR ats_jobs_search_raw(OLD.raw) IS DISTINCT FROM ats_jobs_search_raw(NEW.raw)) THEN
            RETURN NEW;
        END IF;
        vecchia_chiave := OLD.duplicate_key;
        nuova_chiave := NEW.duplicate_key;
        job := NEW.id;
        operazione := CASE WHEN NEW.expired_at IS NULL THEN 'upsert' ELSE 'delete' END;
    ELSIF TG_OP = 'INSERT' THEN
        job := NEW.id;
        nuova_chiave := NEW.duplicate_key;
        operazione := CASE WHEN NEW.expired_at IS NULL THEN 'upsert' ELSE 'delete' END;
    ELSE
        job := OLD.id;
        vecchia_chiave := OLD.duplicate_key;
        operazione := 'delete';
    END IF;
    PERFORM ats_jobs_search_enqueue_job(job, operazione);
    WITH chiavi AS (
        SELECT DISTINCT k FROM unnest(ARRAY[vecchia_chiave, nuova_chiave]) AS k
        WHERE k IS NOT NULL
    )
    INSERT INTO ats_jobs_search_outbox (job_id, op)
    SELECT j.id, 'upsert' FROM ats_jobs j JOIN chiavi c ON j.duplicate_key=c.k
    ON CONFLICT (job_id) DO UPDATE SET op='upsert', queued_at=now();
    RETURN COALESCE(NEW, OLD);
END;
$$;

CREATE OR REPLACE FUNCTION ats_jobs_search_collegato() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE job UUID := COALESCE(NEW.job_id, OLD.job_id);
BEGIN
    IF COALESCE(current_setting('nivult.skip_content_updated', true), '') = 'on' THEN
        RETURN COALESCE(NEW, OLD);
    END IF;
    IF TG_OP = 'DELETE' AND NOT EXISTS (SELECT 1 FROM ats_jobs WHERE id=job) THEN
        PERFORM ats_jobs_search_enqueue_job(job, 'delete');
        RETURN OLD;
    END IF;
    PERFORM ats_jobs_search_enqueue_job(job, 'upsert');
    RETURN COALESCE(NEW, OLD);
END;
$$;

CREATE OR REPLACE FUNCTION ats_jobs_search_azienda() RETURNS trigger AS $f$
DECLARE
  pid TEXT := COALESCE(NEW.platform_id, OLD.platform_id);
  s TEXT := COALESCE(NEW.slug, OLD.slug);
BEGIN
  IF COALESCE(current_setting('nivult.skip_content_updated', true), '') = 'on' THEN
    RETURN COALESCE(NEW, OLD);
  END IF;
  IF TG_OP = 'INSERT' AND NEW.company_name IS NULL THEN
    RETURN NEW;
  END IF;
  INSERT INTO ats_jobs_search_outbox (job_id, op)
  SELECT id, 'upsert' FROM ats_jobs
   WHERE platform_id = pid AND slug = s AND expired_at IS NULL
  ON CONFLICT (job_id) DO UPDATE SET op='upsert', queued_at=now();
  RETURN COALESCE(NEW, OLD);
END;
$f$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION job_technologies_propaga_job(p_job_id UUID)
RETURNS void LANGUAGE plpgsql AS $f$
DECLARE
  v_op TEXT;
BEGIN
  PERFORM tecnologie_ricerca_rigenera_job(p_job_id);
  SELECT CASE WHEN expired_at IS NULL THEN 'upsert' ELSE 'delete' END
    INTO v_op FROM ats_jobs WHERE id=p_job_id;
  IF FOUND THEN
    UPDATE ats_jobs SET content_updated_at=now() WHERE id=p_job_id;
  ELSE
    v_op := 'delete';
  END IF;
  PERFORM ats_jobs_search_enqueue_job(p_job_id, v_op);
END;
$f$;

CREATE OR REPLACE FUNCTION job_technologies_ripubblica_job(p_job_id UUID)
RETURNS void LANGUAGE plpgsql AS $f$
DECLARE
  v_op TEXT;
BEGIN
  PERFORM tecnologie_ricerca_rigenera_job(p_job_id);
  SELECT CASE WHEN expired_at IS NULL THEN 'upsert' ELSE 'delete' END
    INTO v_op FROM ats_jobs WHERE id=p_job_id;
  IF NOT FOUND THEN
    v_op := 'delete';
  END IF;
  PERFORM ats_jobs_search_enqueue_job(p_job_id, v_op);
END;
$f$;

CREATE OR REPLACE FUNCTION job_technologies_propaga() RETURNS trigger
LANGUAGE plpgsql AS $f$
DECLARE
  v_job_id UUID;
BEGIN
  IF COALESCE(current_setting('nivult.skip_content_updated', true), '') = 'on' THEN
    RETURN COALESCE(NEW, OLD);
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.job_id IS DISTINCT FROM NEW.job_id THEN
    PERFORM job_technologies_propaga_job(OLD.job_id);
  END IF;
  v_job_id := COALESCE(NEW.job_id, OLD.job_id);
  PERFORM job_technologies_propaga_job(v_job_id);
  RETURN COALESCE(NEW, OLD);
END;
$f$;

CREATE OR REPLACE FUNCTION ats_wave3a_invalidate_enrichment() RETURNS trigger AS $f$
DECLARE
  descrizione_cambiata BOOLEAN;
  salario_raw_cambiato BOOLEAN;
BEGIN
  IF COALESCE(current_setting('nivult.skip_enrichment_invalidation', true), '') = 'on' THEN
    RETURN NEW;
  END IF;
  descrizione_cambiata := COALESCE(
    NEW.raw->>'description', NEW.raw->>'content', NEW.raw->>'descriptionHtml',
    NEW.raw->>'descriptionPlain', NEW.raw->>'externalDescription',
    NEW.raw->>'jobDescription', NEW.raw->>'job_description',
    NEW.raw->>'Job_Description', NEW.raw->>'body', NEW.raw->>'content_html',
    NEW.raw->>'description_html', NEW.raw->>'descriptionBody', NEW.raw->>'text',
    NEW.raw->'_jobposting'->>'description', NEW.raw->>'ShortDescriptionStr', '')
    IS DISTINCT FROM COALESCE(
    OLD.raw->>'description', OLD.raw->>'content', OLD.raw->>'descriptionHtml',
    OLD.raw->>'descriptionPlain', OLD.raw->>'externalDescription',
    OLD.raw->>'jobDescription', OLD.raw->>'job_description',
    OLD.raw->>'Job_Description', OLD.raw->>'body', OLD.raw->>'content_html',
    OLD.raw->>'description_html', OLD.raw->>'descriptionBody', OLD.raw->>'text',
    OLD.raw->'_jobposting'->>'description', OLD.raw->>'ShortDescriptionStr', '');
  salario_raw_cambiato := COALESCE(
    NEW.raw->'baseSalary', NEW.raw->'salary', NEW.raw->'salaryRange',
    NEW.raw->'compensation', 'null'::jsonb)
    IS DISTINCT FROM COALESCE(
    OLD.raw->'baseSalary', OLD.raw->'salary', OLD.raw->'salaryRange',
    OLD.raw->'compensation', 'null'::jsonb);
  IF NEW.title IS DISTINCT FROM OLD.title
     OR NEW.location IS DISTINCT FROM OLD.location
     OR NEW.country IS DISTINCT FROM OLD.country
     OR NEW.city IS DISTINCT FROM OLD.city
     OR NEW.salary_min IS DISTINCT FROM OLD.salary_min
     OR NEW.salary_max IS DISTINCT FROM OLD.salary_max
     OR NEW.salary_currency IS DISTINCT FROM OLD.salary_currency
     OR NEW.salary_period IS DISTINCT FROM OLD.salary_period
     OR descrizione_cambiata OR salario_raw_cambiato THEN
    NEW.profiled_at := NULL;
    NEW.tec_v1_at := NULL;
  END IF;
  RETURN NEW;
END;
$f$ LANGUAGE plpgsql;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_jobs'::regclass
      AND pg_trigger.tgname = 'trg_valida_country'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_valida_country ON ats_jobs;
    CREATE TRIGGER trg_valida_country
      BEFORE INSERT OR UPDATE OF country ON ats_jobs
      FOR EACH ROW EXECUTE FUNCTION valida_country();
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_jobs'::regclass
      AND pg_trigger.tgname = 'trg_riempi_posted_at'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_riempi_posted_at ON ats_jobs;
    CREATE TRIGGER trg_riempi_posted_at
      BEFORE UPDATE OF posted_at ON ats_jobs FOR EACH ROW EXECUTE FUNCTION riempi_posted_at();
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_jobs'::regclass
      AND pg_trigger.tgname = 'trg_sanifica_posted_at_insert'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_sanifica_posted_at_insert ON ats_jobs;
    CREATE TRIGGER trg_sanifica_posted_at_insert
      BEFORE INSERT ON ats_jobs FOR EACH ROW EXECUTE FUNCTION riempi_posted_at();
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_jobs'::regclass
      AND pg_trigger.tgname = 'trg_ats_ciclo_vita_guardia'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_ats_ciclo_vita_guardia ON ats_jobs;
    CREATE TRIGGER trg_ats_ciclo_vita_guardia
      BEFORE INSERT OR UPDATE OF expired_at, fetched_at ON ats_jobs
      FOR EACH ROW EXECUTE FUNCTION ats_ciclo_vita_guardia();
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_companies'::regclass
      AND pg_trigger.tgname = 'ats_companies_slug_minuscolo'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS ats_companies_slug_minuscolo ON ats_companies;
    CREATE TRIGGER ats_companies_slug_minuscolo
      BEFORE INSERT ON ats_companies FOR EACH ROW EXECUTE FUNCTION ats_slug_minuscolo();
  END IF;
END $$;
DROP TRIGGER IF EXISTS trg_tecnologie_ricerca_v1 ON tecnologie_v1;
CREATE TRIGGER trg_tecnologie_ricerca_v1
  AFTER INSERT OR UPDATE OR DELETE ON tecnologie_v1
  FOR EACH ROW EXECUTE FUNCTION tecnologie_ricerca_sincronizza_v1();
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_jobs'::regclass
      AND pg_trigger.tgname = 'trg_tecnologie_ricerca_posted_at'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_tecnologie_ricerca_posted_at ON ats_jobs;
    CREATE TRIGGER trg_tecnologie_ricerca_posted_at
      AFTER UPDATE OF posted_at ON ats_jobs
      FOR EACH ROW EXECUTE FUNCTION tecnologie_ricerca_aggiorna_posted_at();
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_jobs'::regclass
      AND pg_trigger.tgname = 'trg_zz_content_updated'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_zz_content_updated ON ats_jobs;
    CREATE TRIGGER trg_zz_content_updated
      BEFORE INSERT OR UPDATE OF platform_id, slug, external_id, title, url,
        location, country, city, posted_at, department, raw, expired_at,
        salary_min, salary_max, salary_currency, employment_type, duplicate_key,
        salary_period, seniority, remote, skills, lang, contact_email,
        languages_required, orario, durata, salary_da, posted_at_estimated, created_at
      ON ats_jobs FOR EACH ROW EXECUTE FUNCTION ats_content_updated_job();
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_jobs'::regclass
      AND pg_trigger.tgname = 'trg_wave3a_enrichment_invalidation'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_wave3a_enrichment_invalidation ON ats_jobs;
    CREATE TRIGGER trg_wave3a_enrichment_invalidation
      BEFORE UPDATE OF title, location, country, city, salary_min, salary_max,
        salary_currency, salary_period, raw ON ats_jobs
      FOR EACH ROW EXECUTE FUNCTION ats_wave3a_invalidate_enrichment();
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_companies'::regclass
      AND pg_trigger.tgname = 'trg_delta_azienda'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_delta_azienda ON ats_companies;
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_companies'::regclass
      AND pg_trigger.tgname = 'trg_delta_azienda_delete'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_delta_azienda_delete ON ats_companies;
    CREATE TRIGGER trg_delta_azienda_delete
      AFTER DELETE ON ats_companies FOR EACH ROW EXECUTE FUNCTION ats_tocca_azienda_collegata();
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_companies'::regclass
      AND pg_trigger.tgname = 'trg_delta_azienda_update'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_delta_azienda_update ON ats_companies;
    CREATE TRIGGER trg_delta_azienda_update
      AFTER UPDATE OF company_name, site_domain, source_type ON ats_companies
      FOR EACH ROW
      WHEN (ROW(NEW.company_name, NEW.site_domain, NEW.source_type)
            IS DISTINCT FROM ROW(OLD.company_name, OLD.site_domain, OLD.source_type))
      EXECUTE FUNCTION ats_tocca_azienda_collegata();
  END IF;
END $$;
DROP TRIGGER IF EXISTS trg_delta_classificazione ON job_classifications;
CREATE TRIGGER trg_delta_classificazione
  AFTER INSERT OR DELETE OR UPDATE OF family ON job_classifications
  FOR EACH ROW EXECUTE FUNCTION ats_tocca_job_collegato('family');
DROP TRIGGER IF EXISTS trg_delta_tecnologie ON tecnologie_v1;
CREATE TRIGGER trg_delta_tecnologie
  AFTER INSERT OR DELETE OR UPDATE OF tecnologie ON tecnologie_v1
  FOR EACH ROW EXECUTE FUNCTION ats_tocca_job_collegato('tecnologie');
DROP TRIGGER IF EXISTS trg_delta_estrazione ON estrazioni_v2b;
CREATE TRIGGER trg_delta_estrazione
  AFTER INSERT OR DELETE OR UPDATE OF sintesi ON estrazioni_v2b
  FOR EACH ROW EXECUTE FUNCTION ats_tocca_job_collegato('sintesi');
DROP TRIGGER IF EXISTS trg_delta_sintesi_mt5 ON sintesi_mt5;
CREATE TRIGGER trg_delta_sintesi_mt5
  AFTER INSERT OR DELETE OR UPDATE OF sintesi_pulita, ripassata_at ON sintesi_mt5
  FOR EACH ROW EXECUTE FUNCTION ats_tocca_job_collegato('sintesi_pulita', 'ripassata_at');
DROP TRIGGER IF EXISTS trg_delta_dettagli ON offerte_dettagli;
CREATE TRIGGER trg_delta_dettagli
  AFTER INSERT OR DELETE OR UPDATE OF management_level, is_decision_maker,
    shift_schedule, work_hours, is_urgently_hiring, benefits, salary_text,
    valid_through, state, postal_code, latitude, longitude, geo_da,
    applicants_count, is_easy_apply, recruiter
  ON offerte_dettagli FOR EACH ROW EXECUTE FUNCTION ats_tocca_job_collegato(
    'management_level', 'is_decision_maker', 'shift_schedule', 'work_hours',
    'is_urgently_hiring', 'benefits', 'salary_text', 'valid_through', 'state',
    'postal_code', 'latitude', 'longitude', 'geo_da', 'applicants_count',
    'is_easy_apply', 'recruiter');
DROP TRIGGER IF EXISTS trg_stipendi_benchmark_aggiornato ON stipendi_benchmark;
CREATE TRIGGER trg_stipendi_benchmark_aggiornato
  BEFORE UPDATE OF country, currency, family, seniority, p25, p50, p75, n
  ON stipendi_benchmark FOR EACH ROW EXECUTE FUNCTION stipendi_benchmark_aggiornato();
DROP TRIGGER IF EXISTS trg_geo_registry_append_only ON ats_geo_registry;
CREATE TRIGGER trg_geo_registry_append_only
  BEFORE UPDATE OR DELETE ON ats_geo_registry
  FOR EACH ROW EXECUTE FUNCTION ats_geo_registry_append_only();

DROP TRIGGER IF EXISTS trg_technology_catalog_update ON technology_catalog;
CREATE TRIGGER trg_technology_catalog_update BEFORE UPDATE ON technology_catalog
  FOR EACH ROW EXECUTE FUNCTION technology_catalog_guard_update();
DROP TRIGGER IF EXISTS trg_technology_catalog_delete ON technology_catalog;
CREATE TRIGGER trg_technology_catalog_delete BEFORE DELETE ON technology_catalog
  FOR EACH ROW EXECUTE FUNCTION technology_catalog_guard_delete();
DROP TRIGGER IF EXISTS trg_technology_catalog_truncate ON technology_catalog;
CREATE TRIGGER trg_technology_catalog_truncate BEFORE TRUNCATE ON technology_catalog
  FOR EACH STATEMENT EXECUTE FUNCTION technology_catalog_guard_truncate();
DROP TRIGGER IF EXISTS trg_technology_aliases_update ON technology_aliases;
CREATE TRIGGER trg_technology_aliases_update BEFORE UPDATE ON technology_aliases
  FOR EACH ROW EXECUTE FUNCTION technology_aliases_guard_update();
DROP TRIGGER IF EXISTS trg_technology_aliases_delete ON technology_aliases;
CREATE TRIGGER trg_technology_aliases_delete BEFORE DELETE ON technology_aliases
  FOR EACH ROW EXECUTE FUNCTION technology_aliases_guard_delete();
DROP TRIGGER IF EXISTS trg_technology_aliases_truncate ON technology_aliases;
CREATE TRIGGER trg_technology_aliases_truncate BEFORE TRUNCATE ON technology_aliases
  FOR EACH STATEMENT EXECUTE FUNCTION technology_aliases_guard_truncate();

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_jobs'::regclass
      AND pg_trigger.tgname = 'trg_opensearch_jobs'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_opensearch_jobs ON ats_jobs;
    CREATE TRIGGER trg_opensearch_jobs
      AFTER INSERT OR UPDATE OR DELETE ON ats_jobs
      FOR EACH ROW EXECUTE FUNCTION ats_jobs_search_cambia();
  END IF;
END $$;
DROP TRIGGER IF EXISTS trg_opensearch_classificazione ON job_classifications;
CREATE TRIGGER trg_opensearch_classificazione
  AFTER INSERT OR DELETE OR UPDATE OF family ON job_classifications
  FOR EACH ROW EXECUTE FUNCTION ats_jobs_search_collegato();
DROP TRIGGER IF EXISTS trg_opensearch_tecnologie ON tecnologie_v1;
CREATE TRIGGER trg_opensearch_tecnologie
  AFTER INSERT OR DELETE OR UPDATE OF tecnologie ON tecnologie_v1
  FOR EACH ROW EXECUTE FUNCTION ats_jobs_search_collegato();
DROP TRIGGER IF EXISTS trg_opensearch_estrazioni ON estrazioni_v2b;
CREATE TRIGGER trg_opensearch_estrazioni
  AFTER INSERT OR DELETE OR UPDATE OF sintesi ON estrazioni_v2b
  FOR EACH ROW EXECUTE FUNCTION ats_jobs_search_collegato();
DROP TRIGGER IF EXISTS trg_opensearch_mt5 ON sintesi_mt5;
CREATE TRIGGER trg_opensearch_mt5
  AFTER INSERT OR DELETE OR UPDATE OF sintesi_pulita, ripassata_at ON sintesi_mt5
  FOR EACH ROW EXECUTE FUNCTION ats_jobs_search_collegato();
DROP TRIGGER IF EXISTS trg_opensearch_dettagli ON offerte_dettagli;
CREATE TRIGGER trg_opensearch_dettagli
  AFTER INSERT OR DELETE OR UPDATE OF management_level, is_decision_maker,
    shift_schedule, work_hours, is_urgently_hiring, benefits, salary_text,
    valid_through, state, postal_code, latitude, longitude, geo_da,
    applicants_count, is_easy_apply
  ON offerte_dettagli FOR EACH ROW EXECUTE FUNCTION ats_jobs_search_collegato();
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_companies'::regclass
      AND pg_trigger.tgname = 'trg_opensearch_azienda'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_opensearch_azienda ON ats_companies;
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_companies'::regclass
      AND pg_trigger.tgname = 'trg_opensearch_azienda_insert_delete'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_opensearch_azienda_insert_delete ON ats_companies;
    CREATE TRIGGER trg_opensearch_azienda_insert_delete
      AFTER INSERT OR DELETE ON ats_companies
      FOR EACH ROW EXECUTE FUNCTION ats_jobs_search_azienda();
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE pg_trigger.tgrelid = 'public.ats_companies'::regclass
      AND pg_trigger.tgname = 'trg_opensearch_azienda_update'
      AND NOT pg_trigger.tgisinternal
  ) THEN
    DROP TRIGGER IF EXISTS trg_opensearch_azienda_update ON ats_companies;
    CREATE TRIGGER trg_opensearch_azienda_update
      AFTER UPDATE OF company_name, site_domain, source_type ON ats_companies
      FOR EACH ROW
      WHEN (ROW(NEW.company_name, NEW.site_domain, NEW.source_type)
            IS DISTINCT FROM ROW(OLD.company_name, OLD.site_domain, OLD.source_type))
      EXECUTE FUNCTION ats_jobs_search_azienda();
  END IF;
END $$;
DROP TRIGGER IF EXISTS trg_job_technologies_propaga ON job_technologies;
CREATE TRIGGER trg_job_technologies_propaga
  AFTER INSERT OR DELETE OR UPDATE OF job_id, technology_id ON job_technologies
  FOR EACH ROW EXECUTE FUNCTION job_technologies_propaga();

CREATE OR REPLACE VIEW sintesi_finali AS
SELECT j.id AS job_id,
       coalesce(CASE WHEN m.ripassata_at IS NOT NULL THEN m.sintesi_pulita END,
                e.sintesi, m.sintesi_pulita) AS sintesi,
       CASE WHEN m.ripassata_at IS NOT NULL AND m.sintesi_pulita IS NOT NULL THEN 'nivult-2b+ripasso'
            WHEN e.sintesi IS NOT NULL THEN 'nivult-2b'
            WHEN m.sintesi_pulita IS NOT NULL THEN 'nivult-mt5'
       END AS da,
       m.fiducia AS fiducia_mt5,
       m.ripassata_at AS ripassata_at,
       m.sintesi_originale AS sintesi_mt5_originale,
       m.frasi_tolte AS frasi_tolte
  FROM ats_jobs j
  LEFT JOIN estrazioni_v2b e ON e.job_id = j.id
  LEFT JOIN sintesi_mt5 m ON m.job_id = j.id
 WHERE coalesce(e.sintesi, m.sintesi_pulita) IS NOT NULL;

CREATE OR REPLACE VIEW aziende_pronte AS
SELECT company_id, nome, nome_fonte, piattaforma, slug,
       dominio, dominio_fonte, dominio_livello, dominio_e_carriere,
       paese, settore, dipendenti, lei,
       offerte_attive, ultima_offerta, offerte_lette,
       tecnologie, n_tecnologie, nomi_dichiarati, canonico_id, aggiornato_at
  FROM aziende_vendibili
 WHERE NOT e_bacheca AND nome IS NOT NULL
   AND (canonico_id IS NULL OR canonico_id = company_id);

CREATE OR REPLACE VIEW offerte_fonti AS
SELECT j.id AS job_id, j.duplicate_key,
       jsonb_agg(jsonb_build_object('job_id', k.id, 'platform', k.platform_id, 'slug', k.slug, 'url', k.url,
                                    'posted_at', k.posted_at, 'status', CASE WHEN k.expired_at IS NULL THEN 'active' ELSE 'expired' END)
                 ORDER BY k.posted_at DESC NULLS LAST) AS job_sources,
       count(*) AS n_fonti
  FROM ats_jobs j JOIN ats_jobs k ON k.duplicate_key = j.duplicate_key AND k.id <> j.id
 WHERE j.duplicate_key IS NOT NULL
 GROUP BY j.id, j.duplicate_key;

CREATE MATERIALIZED VIEW IF NOT EXISTS azienda_tecnologie AS
SELECT j.platform_id, j.slug, t.nome AS technology,
       count(*) AS annunci, min(j.posted_at) AS first_verified_at, max(j.posted_at) AS last_verified_at,
       count(*) FILTER (WHERE j.expired_at IS NULL) AS annunci_attivi
  FROM tecnologie_v1 v JOIN ats_jobs j ON j.id = v.job_id,
       LATERAL jsonb_array_elements_text(v.tecnologie) AS t(nome)
 GROUP BY 1, 2, 3;
CREATE UNIQUE INDEX IF NOT EXISTS azienda_tecnologie_idx
  ON azienda_tecnologie (platform_id, slug, technology);

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_cruscotto_copertura AS
SELECT count(country) AS paese,
       count(salary_min) AS salario,
       count(seniority) AS seniority,
       count(remote) AS remoto,
       count(*) FILTER (WHERE skills IS NOT NULL AND array_length(skills, 1) > 0) AS competenze,
       count(*) FILTER (WHERE raw ?| array['description',
           'descriptionHtml','jobDescription','job_description',
           'content','externalDescription','descriptionPlain']) AS descrizione,
       count(employment_type) AS contratto,
       count(contact_email) AS contatto,
       count(lang) AS lingua,
       count(*) FILTER (WHERE languages_required IS NOT NULL
                            AND array_length(languages_required, 1) > 0) AS lingue
  FROM ats_jobs WHERE expired_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS mv_cruscotto_copertura_uq
  ON mv_cruscotto_copertura (paese);
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_cruscotto_non_class AS
SELECT count(*) AS n
  FROM ats_jobs j
 WHERE j.expired_at IS NULL
   AND NOT EXISTS (SELECT 1 FROM job_classifications c WHERE c.job_id = j.id);
CREATE UNIQUE INDEX IF NOT EXISTS mv_cruscotto_non_class_uq
  ON mv_cruscotto_non_class (n);

CREATE OR REPLACE VIEW technology_adoption AS
SELECT technology_id,
       count(DISTINCT job_id) AS job_count,
       min(first_posted_at) AS first_verified_at,
       max(last_posted_at) AS last_verified_at
FROM job_technologies
GROUP BY technology_id;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nivult_app') THEN
    GRANT SELECT ON letture_sospette, canarini, canarini_esiti, officina_riparazioni TO nivult_app;
    GRANT SELECT ON medico_visite, incidenti TO nivult_app;
    GRANT SELECT ON ats_delta_hash, ats_delta_state TO nivult_app;
  END IF;
END;
$$;

DO $$
DECLARE t text;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nivult_api_lettura') THEN
    GRANT USAGE ON SCHEMA public TO nivult_api_lettura;
    FOREACH t IN ARRAY ARRAY[
      'ats_jobs', 'ats_companies', 'job_classifications', 'tecnologie_v1',
      'sintesi_finali', 'offerte_dettagli', 'stipendi_benchmark', 'ats_geo_registry',
      'technology_catalog', 'technology_aliases', 'technology_context_rules',
      'technology_candidates', 'technology_mentions', 'technology_backfill',
      'job_technologies', 'technology_publication_gate', 'skill_catalog',
      'skill_aliases', 'job_skills', 'technology_adoption', 'tecnologie_ricerca'
    ] LOOP
      IF EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = t
          AND c.relkind IN ('r', 'v', 'm', 'p')
      ) THEN
        EXECUTE format('GRANT SELECT ON %I TO nivult_api_lettura', t);
      END IF;
    END LOOP;
  END IF;
END
$$;
