-- nivult:scope ats
-- Sprint 2 PDL — Strada 2 (13/12/2026): abbinamenti Golden <-> scheda PDL
-- valutati dalle guardie di nivult.ats.pdl_merge. Questa tabella E' LETTA
-- dal cancello in lettura (nivult.ats.pdl_gate) dal build Golden
-- (company_outcore/company_shadow) e dall'export legacy (esporta.aziende):
-- solo le coppie status='accettato' con merge='pdl:merge', meno la lista di
-- esclusioni puntuali versionata (pdl_esclusioni.json), contribuiscono ai
-- campi PDL (diretti e specchiati ats/company_domains).
-- Scrittura solo con `pdl_merge --applica --conferma --backup-file <path>`
-- (transazione unica, ON CONFLICT DO NOTHING); rollback chirurgico con
-- `pdl_merge --annulla` (DELETE sul marcatore merge='pdl:merge' + revoca dei
-- claim pdl-merge:%) seguito da rebuild. Con tabella vuota il cancello e'
-- fail-closed: nessun valore PDL entra nei Golden ne' negli export.
-- Nessuna FK verso tabelle esistenti: se un Golden sparisce o perde il
-- dominio, il cancello lascia cadere il claim al build successivo.
-- Fonte dati: People Data Labs, Free Company Dataset, CC BY 4.0.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS pdl_match_candidates (
    golden_id UUID NOT NULL,
    dominio TEXT NOT NULL,
    pdl_id TEXT,
    nome TEXT,
    status TEXT NOT NULL CHECK (status IN ('accettato', 'scartato', 'conflitto_n1')),
    motivo TEXT,
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    fascia_pdl_esclusa BOOLEAN NOT NULL DEFAULT false,
    linkedin_escluso BOOLEAN NOT NULL DEFAULT false,
    controprova_identita TEXT,
    paesi_offerte TEXT,
    hash_piano TEXT,
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    fonte TEXT NOT NULL,
    merge TEXT NOT NULL DEFAULT 'pdl:merge',
    aggiornato TIMESTAMPTZ DEFAULT now() NOT NULL,
    PRIMARY KEY (golden_id, dominio)
);

CREATE INDEX IF NOT EXISTS pdl_match_candidates_dominio_idx
    ON pdl_match_candidates (dominio);

CREATE INDEX IF NOT EXISTS pdl_match_candidates_merge_status_idx
    ON pdl_match_candidates (merge, status);
