-- nivult:scope ats
-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
-- Sia DROP INDEX CONCURRENTLY (sull'indice INVALID di un tentativo fallito)
-- sia la validazione finale di CREATE INDEX CONCURRENTLY attendono le
-- transazioni vecchie su ats_jobs: con SELECT batch da ~20 minuti 4s non
-- bastano. 45min copre l'attesa senza statement_timeout, che interrompendo
-- la build lascerebbe un altro indice INVALID.
SET lock_timeout = '45min';

-- La SELECT keyset di scripts/recupera_smartrecruiters.py (demone testi SR)
-- pagina su (created_at, id) le offerte smartrecruiters non ancora lette.
-- Oggi il planner percorre all'indietro un indice non filtrante e scarta
-- (platform_id, marcatore jsonb) riga per riga: minuti di I/O a ogni lotto.
-- Il predicato dell'indice e' ESATTAMENTE la parte filtrabile stabile della
-- query (expired_at IS NULL AND platform_id = 'smartrecruiters' AND NOT
-- (raw ? 'dettaglio_letto')): la query lo implica alla lettera, il planner
-- puo' usarlo. La lunghezza della descrizione NON entra nell'indice:
-- length(coalesce(raw->>'description','')) < 300 resta un Filter sulla
-- query, perche' e' un controllo di contenuto volatile (varia quando la
-- riga viene arricchita) e valutarlo nell'indice costringerebbe Postgres a
-- rieseguire l'estrazione jsonb a ogni INSERT/UPDATE della riga senza
-- restringere il set utile — le righe con testo sufficiente escono comunque
-- dal set al marker dettaglio_letto. Sul lotto filtrato il Filter costa
-- zero rispetto all'I/O risparmiato.
-- (created_at DESC, id DESC) copre ORDER BY + confronto di riga
-- (created_at, id) < (cursore) del keyset: un solo range-scan all'indietro,
-- il LIMIT ferma presto. id DESC e' il pareggio dei created_at uguali.
-- nivult:drop-invalid-index public.ats_jobs_sr_da_leggere_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_sr_da_leggere_idx
    ON ats_jobs (created_at DESC, id DESC)
    WHERE expired_at IS NULL AND platform_id = 'smartrecruiters'
      AND NOT (raw ? 'dettaglio_letto');

RESET lock_timeout;
