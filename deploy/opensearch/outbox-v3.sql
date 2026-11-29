CREATE TABLE IF NOT EXISTS ats_jobs_search_outbox_v3 (
    job_id UUID PRIMARY KEY,
    op TEXT NOT NULL CHECK (op IN ('upsert', 'delete')),
    queued_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ats_jobs_search_outbox_v3_queued_idx
    ON ats_jobs_search_outbox_v3 (queued_at, job_id);

CREATE OR REPLACE FUNCTION ats_jobs_search_outbox_v3_mirror() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO ats_jobs_search_outbox_v3 (job_id, op, queued_at)
    VALUES (NEW.job_id, NEW.op, NEW.queued_at)
    ON CONFLICT (job_id) DO UPDATE SET
        op=EXCLUDED.op, queued_at=EXCLUDED.queued_at;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_opensearch_outbox_v3_mirror ON ats_jobs_search_outbox;
CREATE TRIGGER trg_opensearch_outbox_v3_mirror
AFTER INSERT OR UPDATE ON ats_jobs_search_outbox
FOR EACH ROW EXECUTE FUNCTION ats_jobs_search_outbox_v3_mirror();
