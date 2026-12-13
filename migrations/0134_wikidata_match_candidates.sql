-- nivult:scope ats
-- Sprint 2 Wikidata (12/12/2026): candidati di match Golden <-> item Wikidata
-- prodotti dal merge guardato (nivult.ats.wikidata_merge). Tabella INERTE: il
-- build notturno (company_outcore/company_shadow) non la legge; esiste solo
-- per rendere i candidati decidibili in SQL e per la prova a secco. La
-- scrittura avviene solo con `wikidata_merge --applica --conferma
-- --backup-file <path>` (transazione unica, ON CONFLICT DO NOTHING) e si
-- annulla con `--annulla` (DELETE sul marcatore merge='wikidata:merge').
-- Fonte dati: Wikidata Query Service, CC0 1.0 (pubblico dominio: nessuna
-- attribuzione richiesta, la provenienza resta in `fonte`).
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS wikidata_match_candidates (
    golden_id UUID NOT NULL,
    qid TEXT NOT NULL,
    chiave TEXT NOT NULL,
    status TEXT NOT NULL,
    motivo TEXT,
    confidence REAL,
    evidence JSONB,
    fonte TEXT NOT NULL,
    merge TEXT NOT NULL DEFAULT 'wikidata:merge',
    aggiornato TIMESTAMPTZ DEFAULT now() NOT NULL,
    PRIMARY KEY (golden_id, qid)
);

CREATE INDEX IF NOT EXISTS wikidata_match_candidates_qid_idx
    ON wikidata_match_candidates (qid);

CREATE INDEX IF NOT EXISTS wikidata_match_candidates_chiave_idx
    ON wikidata_match_candidates (chiave);
