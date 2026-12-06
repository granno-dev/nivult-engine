-- nivult:scope ats
SET LOCAL lock_timeout = '4s';

CREATE TABLE IF NOT EXISTS company_claims (
    claim_id UUID PRIMARY KEY,
    entity_key TEXT NOT NULL,
    attribute TEXT NOT NULL,
    value_type TEXT NOT NULL,
    value_json JSONB,
    value_text TEXT,
    value_num NUMERIC,
    value_date DATE,
    value_bool BOOLEAN,
    source TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    source_snapshot TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    verification TEXT NOT NULL DEFAULT 'unverified',
    priority SMALLINT NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0,
    completeness SMALLINT NOT NULL DEFAULT 0,
    observed_at TIMESTAMPTZ,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    normalization_version TEXT NOT NULL,
    value_hash TEXT NOT NULL,
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT company_claims_natural_key UNIQUE
        (entity_key, attribute, source, source_record_id, value_hash),
    CONSTRAINT company_claims_status_check
        CHECK (status IN ('active', 'quarantined', 'revoked')),
    CONSTRAINT company_claims_verification_check
        CHECK (verification IN (
            'unverified', 'source_verified', 'domain_verified',
            'registry_verified', 'steward', 'rejected'
        )),
    CONSTRAINT company_claims_value_type_check
        CHECK (value_type IN ('null', 'text', 'number', 'date', 'boolean', 'json')),
    CONSTRAINT company_claims_confidence_check
        CHECK (confidence >= 0 AND confidence <= 1),
    CONSTRAINT company_claims_completeness_check
        CHECK (completeness >= 0 AND completeness <= 100),
    CONSTRAINT company_claims_value_json_check
        CHECK (value_type = 'null' OR value_json IS NOT NULL),
    CONSTRAINT company_claims_value_text_check
        CHECK (value_type <> 'text' OR value_text IS NOT NULL),
    CONSTRAINT company_claims_value_num_check
        CHECK (value_type <> 'number' OR value_num IS NOT NULL),
    CONSTRAINT company_claims_value_date_check
        CHECK (value_type <> 'date' OR value_date IS NOT NULL),
    CONSTRAINT company_claims_value_bool_check
        CHECK (value_type <> 'boolean' OR value_bool IS NOT NULL),
    CONSTRAINT company_claims_value_hash_check
        CHECK (value_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT company_claims_evidence_check
        CHECK (jsonb_typeof(evidence) = 'object'),
    CONSTRAINT company_claims_keys_check
        CHECK (
            btrim(entity_key) <> '' AND btrim(attribute) <> ''
            AND btrim(source) <> '' AND btrim(source_record_id) <> ''
            AND btrim(normalization_version) <> ''
        )
);

CREATE TABLE IF NOT EXISTS companies_golden (
    golden_id UUID PRIMARY KEY,
    canonical_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'active',
    entity_kind TEXT NOT NULL DEFAULT 'company',
    merged_into UUID REFERENCES companies_golden(golden_id),
    primary_domain TEXT,
    trade_name TEXT,
    legal_name TEXT,
    hq_country TEXT,
    hq_region TEXT,
    hq_city TEXT,
    industry TEXT,
    headcount BIGINT,
    headcount_scope TEXT,
    size_range TEXT,
    founded_date DATE,
    founded_precision TEXT,
    description TEXT,
    linkedin_url TEXT,
    lei TEXT,
    wikidata_qid TEXT,
    registry_country TEXT,
    registry_id TEXT,
    logo_url TEXT,
    lineage JSONB NOT NULL DEFAULT '{}'::jsonb,
    builder_version TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    built_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT companies_golden_status_check
        CHECK (status IN ('active', 'quarantined', 'merged')),
    CONSTRAINT companies_golden_entity_kind_check
        CHECK (entity_kind IN ('company', 'holding', 'brand', 'platform', 'unresolved')),
    CONSTRAINT companies_golden_merge_check
        CHECK (merged_into IS NULL OR merged_into <> golden_id),
    CONSTRAINT companies_golden_headcount_check
        CHECK (headcount IS NULL OR headcount >= 0),
    CONSTRAINT companies_golden_headcount_scope_check
        CHECK (headcount_scope IS NULL OR headcount_scope IN (
            'group', 'legal_entity', 'self_declared', 'derived', 'unknown'
        )),
    CONSTRAINT companies_golden_founded_precision_check
        CHECK (founded_precision IS NULL OR founded_precision IN ('day', 'year')),
    CONSTRAINT companies_golden_lineage_check
        CHECK (jsonb_typeof(lineage) = 'object'),
    CONSTRAINT companies_golden_content_hash_check
        CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT companies_golden_keys_check
        CHECK (btrim(canonical_key) <> '' AND btrim(builder_version) <> '')
);

CREATE TABLE IF NOT EXISTS company_entity_members (
    member_key TEXT PRIMARY KEY,
    golden_id UUID NOT NULL REFERENCES companies_golden(golden_id),
    entity_key TEXT NOT NULL,
    ats_company_id UUID REFERENCES ats_companies(id),
    domain_id UUID REFERENCES company_domains(id),
    link_method TEXT NOT NULL,
    link_status TEXT NOT NULL DEFAULT 'active',
    confidence REAL NOT NULL DEFAULT 0,
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    linked_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT company_entity_members_ats_company_key UNIQUE (ats_company_id),
    CONSTRAINT company_entity_members_domain_key UNIQUE (domain_id),
    CONSTRAINT company_entity_members_link_status_check
        CHECK (link_status IN ('active', 'quarantined', 'merged', 'revoked')),
    CONSTRAINT company_entity_members_confidence_check
        CHECK (confidence >= 0 AND confidence <= 1),
    CONSTRAINT company_entity_members_evidence_check
        CHECK (jsonb_typeof(evidence) = 'object'),
    CONSTRAINT company_entity_members_keys_check
        CHECK (
            btrim(member_key) <> '' AND btrim(entity_key) <> ''
            AND btrim(link_method) <> ''
        ),
    CONSTRAINT company_entity_members_source_check
        CHECK (num_nonnulls(ats_company_id, domain_id) <= 1)
);

CREATE TABLE IF NOT EXISTS company_domain_policies (
    domain TEXT PRIMARY KEY,
    policy TEXT NOT NULL,
    merge_allowed BOOLEAN NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    reason TEXT,
    source TEXT NOT NULL,
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT company_domain_policies_policy_check
        CHECK (policy IN ('normal', 'shared', 'holding', 'multibrand', 'platform')),
    CONSTRAINT company_domain_policies_status_check
        CHECK (status IN ('active', 'quarantined', 'revoked')),
    CONSTRAINT company_domain_policies_evidence_check
        CHECK (jsonb_typeof(evidence) = 'object'),
    CONSTRAINT company_domain_policies_source_check
        CHECK (btrim(source) <> '')
);
