-- nivult:scope ats
SET LOCAL lock_timeout = '4s';

CREATE UNLOGGED TABLE IF NOT EXISTS ats_jobs_export_clean (
    job_id UUID PRIMARY KEY,
    content_hash TEXT NOT NULL,
    cleaner_version TEXT NOT NULL,
    raw_company_name TEXT COMPRESSION lz4,
    raw_company_fallback TEXT COMPRESSION lz4,
    description TEXT COMPRESSION lz4,
    salary_text TEXT COMPRESSION lz4,
    summary TEXT COMPRESSION lz4,
    built_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNLOGGED TABLE IF NOT EXISTS ats_jobs_export_outbox (
    job_id UUID PRIMARY KEY,
    queued_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION ats_jobs_export_raw_changed() RETURNS trigger AS $$
BEGIN
    INSERT INTO ats_jobs_export_outbox(job_id)
    VALUES (NEW.id)
    ON CONFLICT (job_id) DO UPDATE SET queued_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS ats_jobs_export_raw_outbox ON ats_jobs;
CREATE TRIGGER ats_jobs_export_raw_outbox
    AFTER UPDATE OF raw ON ats_jobs
    FOR EACH ROW
    WHEN (OLD.raw IS DISTINCT FROM NEW.raw)
    EXECUTE FUNCTION ats_jobs_export_raw_changed();
