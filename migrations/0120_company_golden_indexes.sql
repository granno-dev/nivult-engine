-- nivult:scope ats
-- nivult:require-table public.companies_golden
-- Gli indici non concorrenti sono ammessi solo sulle tabelle nuove e vuote di 0119.
SET LOCAL lock_timeout = '4s';

DO $$
DECLARE indice RECORD;
BEGIN
  FOR indice IN
    SELECT n.nspname AS schema_name, ic.relname AS index_name
      FROM pg_index i
      JOIN pg_class ic ON ic.oid = i.indexrelid
      JOIN pg_class tc ON tc.oid = i.indrelid
      JOIN pg_namespace n ON n.oid = ic.relnamespace
     WHERE n.nspname = 'public'
       AND NOT i.indisvalid
       AND tc.relname IN (
         'company_claims', 'companies_golden',
         'company_entity_members', 'company_domain_policies'
       )
  LOOP
    EXECUTE format('DROP INDEX %I.%I', indice.schema_name, indice.index_name);
  END LOOP;
END $$;

CREATE INDEX IF NOT EXISTS company_claims_build_idx
    ON company_claims (entity_key, attribute, observed_at DESC NULLS LAST, claim_id)
    WHERE status = 'active';

CREATE INDEX IF NOT EXISTS company_claims_identifier_idx
    ON company_claims (attribute, value_text)
    WHERE status = 'active' AND value_text IS NOT NULL;

CREATE INDEX IF NOT EXISTS company_claims_source_idx
    ON company_claims (source, source_snapshot, source_record_id);

CREATE INDEX IF NOT EXISTS company_entity_members_golden_idx
    ON company_entity_members (golden_id, member_key);

CREATE INDEX IF NOT EXISTS companies_golden_domain_idx
    ON companies_golden (primary_domain) WHERE primary_domain IS NOT NULL;

CREATE INDEX IF NOT EXISTS companies_golden_lei_idx
    ON companies_golden (lei) WHERE lei IS NOT NULL;

CREATE INDEX IF NOT EXISTS companies_golden_wikidata_idx
    ON companies_golden (wikidata_qid) WHERE wikidata_qid IS NOT NULL;

CREATE INDEX IF NOT EXISTS companies_golden_registry_idx
    ON companies_golden (registry_country, registry_id)
    WHERE registry_country IS NOT NULL AND registry_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS companies_golden_merged_idx
    ON companies_golden (merged_into) WHERE merged_into IS NOT NULL;
