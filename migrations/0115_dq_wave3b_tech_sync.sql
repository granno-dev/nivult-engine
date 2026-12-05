-- nivult:require-table public.ats_jobs
SET LOCAL lock_timeout = '4s';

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

DROP TRIGGER IF EXISTS trg_job_technologies_propaga ON job_technologies;
CREATE TRIGGER trg_job_technologies_propaga
AFTER INSERT OR DELETE OR UPDATE OF job_id, technology_id ON job_technologies
FOR EACH ROW EXECUTE FUNCTION job_technologies_propaga();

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
