-- nivult:scope ats
-- Sprint 2 PDL (12/12/2026): candidati di match Golden <-> aziende_pdl prodotti
-- dal merge guardato (nivult.ats.pdl_merge). Tabella INERTE: il build notturno
-- (company_outcore/company_shadow) non la legge; esiste solo per rendere i
-- decidibili in SQL e per la prova a secco. La scrittura avviene solo con
-- `pdl_merge --applica --conferma --backup-file <path>` (transazione unica,
-- ON CONFLICT DO NOTHING) e si annulla con `--annulla` (DELETE sul marcatore
-- merge='pdl:merge'). Fonte dati: People Data Labs, Free Company Dataset,
-- CC BY 4.0 (attribuzione in `fonte`).
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS pdl_match_candidates (
    golden_id UUID NOT NULL,
    dominio TEXT NOT NULL,
    pdl_id TEXT,
    nome TEXT,
    status TEXT NOT NULL,
    motivo TEXT,
    confidence REAL,
    evidence JSONB,
    fonte TEXT NOT NULL,
    merge TEXT NOT NULL DEFAULT 'pdl:merge',
    aggiornato TIMESTAMPTZ DEFAULT now() NOT NULL,
    PRIMARY KEY (golden_id, dominio)
);

CREATE INDEX IF NOT EXISTS pdl_match_candidates_dominio_idx
    ON pdl_match_candidates (dominio);
