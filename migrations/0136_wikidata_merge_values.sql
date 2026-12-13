-- nivult:scope ats
-- Sprint 2 Wikidata (13/12/2026): valori dell'item Wikidata scelto (UNO per
-- Golden) dal merge guardato (nivult.ats.wikidata_merge). Mentre la 0135
-- (wikidata_match_candidates) e' l'audit dei match e resta INERTE, questa
-- tabella e' letta dal build shadow (company_outcore/company_shadow): il
-- claim si aggancia per golden_id + ancora (domain:/lei: decisa dal merge),
-- MAI con un nuovo join per dominio. Se il Golden sparisce o l'ancora passa
-- a un'altra entita', il claim cade. Scrittura solo con
-- `wikidata_merge --applica --conferma --backup-file <path>` (transazione
-- unica) e rollback chirurgico con `--annulla` (DELETE su merge='wikidata:merge').
-- Fonte dati: Wikidata Query Service, CC0 1.0 (pubblico dominio).
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS wikidata_merge_values (
    golden_id UUID PRIMARY KEY,
    qid TEXT NOT NULL CHECK (qid ~ '^Q[1-9][0-9]*$'),
    chiave TEXT NOT NULL CHECK (chiave IN ('lei', 'dominio')),
    ancora TEXT NOT NULL,
    nome TEXT,
    paese TEXT,
    fondata TEXT,
    dipendenti BIGINT CHECK (dipendenti IS NULL OR dipendenti > 0),
    dipendenti_anno INTEGER,
    settore TEXT,
    isin TEXT,
    linkedin TEXT,
    capogruppo TEXT,
    sede TEXT,
    descrizione TEXT,
    sito TEXT,
    p31 TEXT,
    n_candidati INTEGER NOT NULL DEFAULT 1,
    fonte TEXT NOT NULL,
    merge TEXT NOT NULL DEFAULT 'wikidata:merge',
    evidence JSONB,
    aggiornato TIMESTAMPTZ DEFAULT now() NOT NULL
);

CREATE INDEX IF NOT EXISTS wikidata_merge_values_qid_idx
    ON wikidata_merge_values (qid);

CREATE INDEX IF NOT EXISTS wikidata_merge_values_merge_idx
    ON wikidata_merge_values (merge);
