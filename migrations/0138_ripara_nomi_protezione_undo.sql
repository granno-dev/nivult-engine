-- nivult:scope ats
-- nivult:require-table public.ats_companies
-- Nomi datori 17/12/2026 (nomi11): protezione nel DB delle righe curate e
-- registro di annullamento in tabella.
--
-- 1. Un valore scritto da una riparazione rivista (`*_source LIKE 'ripara:%'`)
--    non si sovrascrive piu': i trigger BEFORE UPDATE rimettono in silenzio
--    il valore e la sorgente vecchi, anche quando il valore curato e' NULL
--    (lapide). Niente errori: i crawler continuano a scrivere il resto della
--    riga (logo, marcatori, date). Un upsert `INSERT ... ON CONFLICT DO UPDATE`
--    passa da questi stessi trigger UPDATE; un INSERT puro non puo' toccare
--    una riga esistente, quindi non serve un trigger INSERT.
--    La clausola WHEN rende il costo nullo sulle righe non curate.
--    Sblocco: solo nella transazione che fa
--    `SET LOCAL nivult.ripara_nomi = 'on'` (lo script di riparazione e il suo
--    annullamento). E' una cintura contro gli scrittori distratti, non un
--    confine di sicurezza: qualunque ruolo puo' impostare la variabile.
-- 2. `company_domains.company_name_source`: marcatura nullable, senza default
--    (solo ADD COLUMN, nessuna riscrittura della tabella).
-- 3. `migration_undo_log`: voce di annullamento scritta nella STESSA
--    transazione della riga riparata. Nessun GRANT: la legge e scrive solo il
--    proprietario delle tabelle ATS (ATS_DATABASE_URL), non nivult_app.
--
-- 4. Lock (tutti nella stessa transazione, fino al commit, ognuno con attesa
--    massima di 5 s), sempre in quest'ordine: prima `ats_companies`
--    (`CREATE OR REPLACE TRIGGER`: ShareRowExclusiveLock, le letture
--    passano, le scritture aspettano), poi `company_domains`
--    (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`: AccessExclusiveLock BREVE,
--    che ferma anche le letture per l'istante dell'ALTER ma resta tenuto fino
--    al commit; poi `CREATE OR REPLACE TRIGGER`, ShareRowExclusive). Niente
--    `DROP TRIGGER`: prenderebbe AccessExclusive. La tabella nuova
--    `migration_undo_log` non confligge con nessuno. Se un lock non arriva
--    in 5 s la migrazione fallisce intera e si ripete.
-- 5. DELETE: nessun trigger. Nel codice cancellano righe di queste tabelle
--    solo `scripts/consolida_slug_caso.py` (a mano, tenant duplicato per
--    maiuscole) e `radar_indeed.py` (solo `company_domains` con
--    `status='pending'` della propria sorgente, mai righe curate).
--    Il DELETE di `consolida_slug_caso.py` NON e' innocuo su righe riparate:
--    lo script salta ogni coppia in cui una delle due righe ha
--    `company_name_source` o `site_domain_source` che inizia con `ripara:`
--    (contata come `saltato`), cosi' una riparazione non si perde in silenzio.
-- 6. Privilegi: nessun GRANT. L'undo lo scrive il ruolo di
--    ATS_DATABASE_URL (proprietario delle tabelle ATS), lo stesso che crea la
--    tabella; gli ALTER DEFAULT PRIVILEGES della 0010 valgono per il database
--    `nivult`, non per `nivult_ats`.
--
-- NON applicare a mano sul caldo: `python -m nivult.migrate up --scope ats`
-- su autorizzazione di Giuseppe. Lo script
-- scripts/migrazioni/2026-12-17/ripara_nomi_datori.py rifiuta di partire
-- se questa migrazione manca.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS migration_undo_log (
    id bigserial PRIMARY KEY,
    batch uuid NOT NULL,
    script text NOT NULL,
    piano_sha256 text NOT NULL,
    tabella text NOT NULL,
    chiave jsonb NOT NULL,
    prima jsonb,
    dopo jsonb,
    applied_at timestamptz NOT NULL DEFAULT now(),
    rolled_back_at timestamptz
);

CREATE INDEX IF NOT EXISTS migration_undo_log_batch_idx
    ON migration_undo_log (batch);

CREATE OR REPLACE FUNCTION ats_companies_conserva_ripara() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('nivult.ripara_nomi', true) = 'on' THEN
        RETURN NEW;
    END IF;
    IF OLD.company_name_source LIKE 'ripara:%' THEN
        NEW.company_name := OLD.company_name;
        NEW.company_name_source := OLD.company_name_source;
    END IF;
    IF OLD.site_domain_source LIKE 'ripara:%' THEN
        NEW.site_domain := OLD.site_domain;
        NEW.site_domain_source := OLD.site_domain_source;
    END IF;
    RETURN NEW;
END;
$$;

-- Il nome comincia con «a0_» perche' i trigger BEFORE scattano in ordine
-- alfabetico: chi viene dopo vede gia' il valore conservato.
CREATE OR REPLACE TRIGGER a0_ats_companies_conserva_ripara
    BEFORE UPDATE ON ats_companies
    FOR EACH ROW
    WHEN (OLD.company_name_source LIKE 'ripara:%'
          OR OLD.site_domain_source LIKE 'ripara:%')
    EXECUTE FUNCTION ats_companies_conserva_ripara();

ALTER TABLE company_domains ADD COLUMN IF NOT EXISTS company_name_source text;

CREATE OR REPLACE FUNCTION company_domains_conserva_ripara() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('nivult.ripara_nomi', true) = 'on' THEN
        RETURN NEW;
    END IF;
    NEW.company_name := OLD.company_name;
    NEW.company_name_source := OLD.company_name_source;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER a0_company_domains_conserva_ripara
    BEFORE UPDATE ON company_domains
    FOR EACH ROW
    WHEN (OLD.company_name_source LIKE 'ripara:%')
    EXECUTE FUNCTION company_domains_conserva_ripara();
