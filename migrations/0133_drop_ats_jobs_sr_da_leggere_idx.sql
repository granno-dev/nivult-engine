-- nivult:scope ats
-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
-- 0133: rimuove public.ats_jobs_sr_da_leggere_idx (0129), sostituito da
-- ats_jobs_sr_corte_idx (0132) col predicato completo della query keyset.
-- La query implica il nuovo predicato, non il vecchio: il planner non
-- sceglierebbe piu' questo indice e a ogni INSERT/UPDATE su ats_jobs
-- Postgres lo aggiornerebbe invano. lock_timeout ampio come in
-- 0129/0131/0132: DROP INDEX CONCURRENTLY attende le transazioni vecchie
-- senza statement_timeout. IF EXISTS lo rende idempotente.
SET lock_timeout = '45min';

DROP INDEX CONCURRENTLY IF EXISTS public.ats_jobs_sr_da_leggere_idx;

RESET lock_timeout;
