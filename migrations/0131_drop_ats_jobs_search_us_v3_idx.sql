-- nivult:scope ats
-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
-- 0131: rimuove public.ats_jobs_search_us_v3_idx, rimasto INVALID dopo un
-- CREATE INDEX CONCURRENTLY fallito fra il 28/11 e il 4/12/2026 (~3 GB).
-- Non e' mai stato usabile dal planner, ma Postgres lo mantiene a ogni
-- scrittura su ats_jobs. lock_timeout ampio come in 0128/0129: DROP INDEX
-- CONCURRENTLY attende le transazioni vecchie senza statement_timeout.
-- IF EXISTS lo rende idempotente anche sui database dove non fu mai creato.
SET lock_timeout = '45min';

DROP INDEX CONCURRENTLY IF EXISTS public.ats_jobs_search_us_v3_idx;

RESET lock_timeout;
