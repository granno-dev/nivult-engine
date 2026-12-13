-- nivult:scope ats
-- nivult:require-table public.aziende_registro
-- 0134 (13/12/2026): una riga di aziende_registro deve portare almeno un
-- identificativo: registro_id non vuoto OPPURE website non vuoto.
--
-- E' la traduzione row-local di REGISTRY_KEY_DERIVABLE (company_outcore.py):
-- il build shadow esclude dal ramo registry i claim senza chiave derivabile
-- (no registry_key, no dominio risolto, registro_id NULL o vuoto) e le
-- conta in registro_senza_id. La riga violante tipica e' la scheda entrata
-- il 09/12/2026: borme_openmercantil matchata per nome ma senza 'cif',
-- registro_id '' e website '' — ha fatto cadere il build per tre notti.
-- Il vincolo impedisce che una riga cosi' entri DA OGGI: le INSERT/UPDATE
-- che la produrrebbero falliscono invece di passare silenziose.
--
-- La condizione e' esatta riga per riga, non un'approssimazione:
--   - registry_key NOT NULL  =>  registro_id non vuoto dopo trim
--     (normalize_registry_id restituisce None su stringa vuota/spazi);
--   - domain_key NOT NULL    =>  website non vuoto dopo trim
--     (create_domain_lookup indexa solo domini non vuoti dopo trim);
--   - il terzo disgiunto di REGISTRY_KEY_DERIVABLE E' la prima condizione qui.
-- Ogni riga che il build tiene soddisfa quindi il CHECK, e le uniche righe
-- che il CHECK respinge sono quelle che il build conterebbe come scarti.
--
-- NOT VALID di proposito: NON scansiona le righe esistenti. Una sola la
-- viola oggi (la borme del 09/12/2026, company_id
-- 3b334cc8-b092-41aa-8496-20dbf6810c8e): va ripulita PRIMA della validazione.
--
-- Lock e durata: ADD CONSTRAINT ... NOT VALID prende SHARE ROW EXCLUSIVE
-- sulla tabella (~11.000 righe) per un aggiornamento di catalogo: blocca
-- gli scrittori per il tempo dell'istruzione, atteso nell'ordine dei
-- millisecondi (nessuna scansione delle righe). lock_timeout di 5s come
-- le altre migrazioni ATS: se la tabella e' presa, la migrazione fallisce
-- invece di attendere.
--
-- Validare DOPO aver ripulito la riga sporca (ShareUpdateExclusive: legge
-- e scrive il resto della tabella, su 11k righe e' istantaneo):
--   ALTER TABLE aziende_registro
--     VALIDATE CONSTRAINT aziende_registro_identificativo_check;
--
-- Toglierlo, se mai dovesse dare fastidio:
--   ALTER TABLE aziende_registro
--     DROP CONSTRAINT aziende_registro_identificativo_check;
SET LOCAL lock_timeout = '5s';

ALTER TABLE aziende_registro
    ADD CONSTRAINT aziende_registro_identificativo_check
    CHECK (NULLIF(BTRIM(registro_id), '') IS NOT NULL
           OR NULLIF(BTRIM(website), '') IS NOT NULL) NOT VALID;
