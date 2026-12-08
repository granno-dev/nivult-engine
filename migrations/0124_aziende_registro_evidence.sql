-- nivult:scope ats
-- GLEIF fase B (08/12/2026): il merge bulk (nivult.ats.gleif_merge) marca le
-- schede che inserisce con evidence->>'merge' = 'gleif:bulk' — e' il marcatore
-- chirurgico del rollback (--annulla) — e registra in evidence->'gleif_disaccordi'
-- i valori GLEIF di sede/fondazione omessi per non sovrascrivere il Golden
-- (decisione: GLEIF riempie, non sovrascrive, hq_country/hq_city/founded_date).
-- Colonna nullable senza default: solo catalogo, nessuna riscrittura di tabella.
-- Il build notturno (company_shadow) legge colonne esplicite e non la vede.
SET LOCAL lock_timeout = '5s';

ALTER TABLE aziende_registro ADD COLUMN IF NOT EXISTS evidence JSONB;
