-- nivult:scope ats
-- Chiusura definitiva dell'Export Fast-Track: il Gate 100K/200K (commit
-- dab8409) e' NO-GO — il backfill del sidecar proiettava ~135 minuti e il
-- trigger su ats_jobs accodava una riga outbox a ogni UPDATE di raw.
-- Si smantella il meccanismo: via trigger e funzione, tabelle svuotate
-- (restano, vuote). Il codice export_fast/export_sidecar resta nel repo,
-- dormiente dietro NIVULT_EXPORT_FAST=1 (default spento).
-- lock_timeout breve: DROP TRIGGER prende AccessExclusive su ats_jobs e
-- non deve accodarsi dietro i demoni; se non arriva il lock si riprova.
SET LOCAL lock_timeout = '5s';

DROP TRIGGER IF EXISTS ats_jobs_export_raw_outbox ON ats_jobs;
DROP FUNCTION IF EXISTS ats_jobs_export_raw_changed();
TRUNCATE ats_jobs_export_clean, ats_jobs_export_outbox;
