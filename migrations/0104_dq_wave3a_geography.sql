-- nivult:require-table public.ats_jobs
SET LOCAL lock_timeout = '4s';

ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS geoname_id BIGINT;
ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS geo_snapshot_version TEXT DEFAULT 'pending';
ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS geo_status TEXT DEFAULT 'unresolved';
ALTER TABLE ats_jobs ADD COLUMN IF NOT EXISTS remote_scope TEXT;

CREATE TABLE IF NOT EXISTS ats_geo_registry (
  geonameid BIGINT PRIMARY KEY,
  country TEXT NOT NULL,
  state TEXT,
  city TEXT,
  snapshot_version TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION ats_geo_registry_append_only() RETURNS trigger AS $f$
BEGIN
  RAISE EXCEPTION 'ats_geo_registry e append-only: geonameid %',
    COALESCE(NEW.geonameid, OLD.geonameid);
END;
$f$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_geo_registry_append_only ON ats_geo_registry;
CREATE TRIGGER trg_geo_registry_append_only
  BEFORE UPDATE OR DELETE ON ats_geo_registry
  FOR EACH ROW EXECUTE FUNCTION ats_geo_registry_append_only();
