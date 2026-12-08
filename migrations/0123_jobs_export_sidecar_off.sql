-- nivult:scope ats
-- Chiusura definitiva dell'Export Fast-Track: il Gate 100K/200K (commit
-- dab8409) e' NO-GO — il backfill del sidecar proiettava ~135 minuti e il
-- trigger su ats_jobs accodava una riga outbox a ogni UPDATE di raw.
-- La versione precedente di questa migrazione faceva DROP TRIGGER, ma
-- AccessExclusive su ats_jobs non arriva mai: gli scraper tengono SELECT
-- da 20-30 minuti (43 tentativi falliti). Il trigger
-- ats_jobs_export_raw_outbox resta quindi agganciato ma reso INERTE:
-- la funzione diventa un no-op (trigger AFTER FOR EACH ROW -> RETURN NULL),
-- niente piu' scritture in outbox. CREATE OR REPLACE FUNCTION non tocca
-- ats_jobs e non richiede lock sulla tabella.
-- DEBITO: DROP TRIGGER ats_jobs_export_raw_outbox ON ats_jobs +
-- DROP FUNCTION ats_jobs_export_raw_changed() in una migrazione futura,
-- da applicare a demoni scraper fermi.
-- lock_timeout breve: il TRUNCATE prende AccessExclusive sulle due tabelle
-- sidecar e puo' attendere gli INSERT del trigger ancora attivo nelle altre
-- sessioni; se va in lock timeout si riprova.
-- Il codice export_fast/export_sidecar resta nel repo, dormiente dietro
-- NIVULT_EXPORT_FAST=1 (default spento).
SET LOCAL lock_timeout = '5s';

CREATE OR REPLACE FUNCTION ats_jobs_export_raw_changed() RETURNS trigger AS $$
BEGIN
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

TRUNCATE ats_jobs_export_clean, ats_jobs_export_outbox;
