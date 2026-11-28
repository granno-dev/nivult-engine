-- nivult:require-table public.ats_jobs
SET LOCAL lock_timeout = '4s';

ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS dq_version TEXT;
ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS dq_normalized_at TIMESTAMPTZ;
ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS dq_version TEXT;
ALTER TABLE ats_companies ADD COLUMN IF NOT EXISTS dq_normalized_at TIMESTAMPTZ;
ALTER TABLE ats_companies ALTER COLUMN source_type SET DEFAULT 'direct';

ALTER TABLE ats_jobs SET (
  autovacuum_vacuum_threshold = 1000,
  autovacuum_vacuum_scale_factor = 0.02
);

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

DROP TRIGGER IF EXISTS trg_wave3a_enrichment_invalidation ON ats_jobs;
CREATE TRIGGER trg_wave3a_enrichment_invalidation
  BEFORE UPDATE OF title, location, country, city, salary_min, salary_max,
    salary_currency, salary_period, raw ON ats_jobs
  FOR EACH ROW EXECUTE FUNCTION ats_wave3a_invalidate_enrichment();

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

DROP TRIGGER IF EXISTS trg_delta_azienda ON ats_companies;
DROP TRIGGER IF EXISTS trg_delta_azienda_update ON ats_companies;
CREATE TRIGGER trg_delta_azienda_update
  AFTER UPDATE OF company_name, site_domain, source_type ON ats_companies
  FOR EACH ROW
  WHEN (ROW(NEW.company_name, NEW.site_domain, NEW.source_type)
        IS DISTINCT FROM ROW(OLD.company_name, OLD.site_domain, OLD.source_type))
  EXECUTE FUNCTION ats_tocca_azienda_collegata();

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

DROP TRIGGER IF EXISTS trg_opensearch_azienda_update ON ats_companies;
CREATE TRIGGER trg_opensearch_azienda_update
  AFTER UPDATE OF company_name, site_domain, source_type ON ats_companies
  FOR EACH ROW
  WHEN (ROW(NEW.company_name, NEW.site_domain, NEW.source_type)
        IS DISTINCT FROM ROW(OLD.company_name, OLD.site_domain, OLD.source_type))
  EXECUTE FUNCTION ats_jobs_search_azienda();
