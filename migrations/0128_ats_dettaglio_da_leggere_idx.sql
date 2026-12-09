-- nivult:scope ats
-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
SET lock_timeout = '4s';

-- La SELECT di arricchisci_dettaglio (arricchisci.py) prende le offerte
-- «senza marcatore dettaglio_letto» prima le piu' recenti. Oggi il planner
-- percorre all'indietro ats_jobs_fetched_idx e valuta il marcatore jsonb
-- riga per riga: minuti di I/O a vuoto ogni corsa (5-7 volte al giorno).
-- Il predicato dell'indice e' ESATTAMENTE la parte filtrabile della query
-- (expired_at IS NULL AND NOT (raw ? 'dettaglio_letto')); platform_id,
-- country e l'unnest restano filtri sull'indice. Ordinamento fetched_at
-- DESC: un solo range-scan in ordine, il LIMIT ferma presto (con
-- (platform_id, fetched_at DESC) i 22 valori di platform_id spezzerebbero
-- l'ordinamento e il LIMIT richiederebbe un sort).
-- nivult:drop-invalid-index public.ats_jobs_dettaglio_da_leggere_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_dettaglio_da_leggere_idx
    ON ats_jobs (fetched_at DESC)
    WHERE expired_at IS NULL AND NOT (raw ? 'dettaglio_letto');

RESET lock_timeout;
