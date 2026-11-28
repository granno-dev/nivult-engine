-- nivult:require-table public.ats_jobs
SET LOCAL lock_timeout = '4s';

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
  PERFORM tecnologie_ricerca_rigenera_job(job_id) FROM job_technologies
  WHERE technology_id=p_technology_id;
END;
$f$ LANGUAGE plpgsql;

CREATE OR REPLACE VIEW technology_adoption AS
SELECT technology_id,
       count(DISTINCT job_id) AS job_count,
       min(first_posted_at) AS first_verified_at,
       max(last_posted_at) AS last_verified_at
FROM job_technologies
GROUP BY technology_id;
