-- nivult:scope ats
-- nivult:no-transaction
-- nivult:require-table public.ats_jobs
-- 0132 (Opzione B del report .kimi-logs/gennaio/migrazioni-testi-20261211.md):
-- l'indice 0129 col solo marcatore copriva ~396.330 righe di cui
-- praticamente tutte gia' con description lunga: il Filter
-- length(...) < 300 della query scandiva heap+TOAST a ogni lotto
-- (109,4 s a coda esaurita, 395.849 righe scartate). Qui il predicato e'
-- quello COMPLETO della SELECT keyset del demone testi SR: il set utile
-- resta denso dall'inizio dell'indice e la scansione costa millisecondi
-- anche a coda vuota. length() e jsonb ->> text sono IMMUTABLE, quindi il
-- predicato e' ammissibile in un indice parziale.
-- Soglia 300 = SOGLIA_TESTO_CORTO di scripts/recupera_smartrecruiters.py:
-- i due testi devono combaciare alla lettera (il banco
-- scripts/test_recupera_smartrecruiters.py fallisce se predicato di query
-- e migrazione divergono). Le righe escono dal set in due modi, mai
-- intrappolate:
-- - offerta letta il cui testo resta < 300: esce perche' il demone le
--   imposta raw.dettaglio_letto (niente rilettura infinita);
-- - offerta il cui testo viene riempito da altri (arricchisci, N5): esce
--   da sola appena length supera la soglia.
-- (created_at DESC, id DESC) copre ORDER BY + confronto di riga
-- (created_at, id) < (cursore) del keyset: un solo range-scan all'indietro,
-- il LIMIT ferma presto. id DESC e' il pareggio dei created_at uguali.
-- nivult:drop-invalid-index public.ats_jobs_sr_corte_idx
SET lock_timeout = '45min';

CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_sr_corte_idx
    ON ats_jobs (created_at DESC, id DESC)
    WHERE expired_at IS NULL AND platform_id = 'smartrecruiters'
      AND NOT (raw ? 'dettaglio_letto')
      AND length(coalesce(raw->>'description','')) < 300;

RESET lock_timeout;
