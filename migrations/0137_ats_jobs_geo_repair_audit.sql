-- nivult:scope ats
-- nivult:require-table public.ats_jobs
-- Riparazione «paesi finti» delle offerte (14-15/12/2026): audit laterale
-- reversibile dei valori precedenti di TUTTI i campi geografici toccati su
-- ats_jobs e offerte_dettagli (fascia A: prova diretta da localita'/feed raw).
-- 15/12 (G3): aggiunti prev_profiled_at/prev_tec_v1_at — il trigger
-- trg_wave3a_enrichment_invalidation (BEFORE) azzera i marcatori al cambio
-- di country/city e lo script li ripristina con un secondo UPDATE nella
-- stessa transazione usando questi due valori.
-- NON applicare a mano sul caldo: la applica chi autorizza la riparazione
-- (`python -m nivult.migrate up --scope ats --target 137`). Lo script
-- scripts/migrazioni/2026-12-14/ripara_paese_stati.py la richiede gia'
-- applicata prima di scrivere; il rollback (--annulla) ripristina solo le
-- righe ancora identiche al valore riparato (IS NOT DISTINCT FROM new_*).
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS ats_jobs_geo_repair_audit (
    job_id UUID PRIMARY KEY,
    batch_id UUID NOT NULL,
    regola TEXT NOT NULL,
    prev_country TEXT,
    prev_city TEXT,
    prev_geoname_id BIGINT,
    prev_geo_status TEXT,
    prev_geo_snapshot_version TEXT,
    prev_remote_scope TEXT,
    prev_dq_version TEXT,
    prev_dq_normalized_at TIMESTAMPTZ,
    prev_content_updated_at TIMESTAMPTZ,
    prev_detail_exists BOOLEAN NOT NULL DEFAULT false,
    prev_state TEXT,
    prev_postal_code TEXT,
    prev_latitude REAL,
    prev_longitude REAL,
    prev_geo_da TEXT,
    new_country TEXT,
    new_city TEXT,
    new_geoname_id BIGINT,
    new_geo_status TEXT,
    new_geo_snapshot_version TEXT,
    new_remote_scope TEXT,
    new_dq_version TEXT,
    new_state TEXT,
    new_postal_code TEXT,
    new_latitude REAL,
    new_longitude REAL,
    new_geo_da TEXT,
    prev_profiled_at TIMESTAMPTZ,
    prev_tec_v1_at TIMESTAMPTZ,
    repaired_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    rolled_back_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ats_jobs_geo_repair_audit_batch_idx
    ON ats_jobs_geo_repair_audit (batch_id);

CREATE INDEX IF NOT EXISTS ats_jobs_geo_repair_audit_active_idx
    ON ats_jobs_geo_repair_audit (repaired_at)
    WHERE rolled_back_at IS NULL;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nivult_app') THEN
    GRANT SELECT, INSERT, UPDATE ON ats_jobs_geo_repair_audit TO nivult_app;
  END IF;
END;
$$;
