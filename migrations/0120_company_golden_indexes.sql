-- nivult:scope ats
-- nivult:no-transaction
-- nivult:require-table public.companies_golden
SET lock_timeout = '4s';

-- nivult:drop-invalid-index public.company_claims_build_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS company_claims_build_idx
    ON company_claims (entity_key, attribute, observed_at DESC NULLS LAST, claim_id)
    WHERE status = 'active';

-- nivult:drop-invalid-index public.company_claims_identifier_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS company_claims_identifier_idx
    ON company_claims (attribute, value_text)
    WHERE status = 'active' AND value_text IS NOT NULL;

-- nivult:drop-invalid-index public.company_claims_source_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS company_claims_source_idx
    ON company_claims (source, source_snapshot, source_record_id);

-- nivult:drop-invalid-index public.company_entity_members_golden_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS company_entity_members_golden_idx
    ON company_entity_members (golden_id, member_key);

-- nivult:drop-invalid-index public.companies_golden_domain_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS companies_golden_domain_idx
    ON companies_golden (primary_domain) WHERE primary_domain IS NOT NULL;

-- nivult:drop-invalid-index public.companies_golden_lei_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS companies_golden_lei_idx
    ON companies_golden (lei) WHERE lei IS NOT NULL;

-- nivult:drop-invalid-index public.companies_golden_wikidata_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS companies_golden_wikidata_idx
    ON companies_golden (wikidata_qid) WHERE wikidata_qid IS NOT NULL;

-- nivult:drop-invalid-index public.companies_golden_registry_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS companies_golden_registry_idx
    ON companies_golden (registry_country, registry_id)
    WHERE registry_country IS NOT NULL AND registry_id IS NOT NULL;

-- nivult:drop-invalid-index public.companies_golden_merged_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS companies_golden_merged_idx
    ON companies_golden (merged_into) WHERE merged_into IS NOT NULL;

RESET lock_timeout;
