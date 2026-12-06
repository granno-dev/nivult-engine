-- nivult:scope ats
SET LOCAL lock_timeout = '4s';

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conrelid = 'public.company_entity_members'::regclass
       AND conname = 'company_entity_members_ats_company_id_fkey'
       AND confdeltype = 'a'
  ) THEN
    ALTER TABLE company_entity_members
      DROP CONSTRAINT company_entity_members_ats_company_id_fkey,
      ADD CONSTRAINT company_entity_members_ats_company_id_fkey
        FOREIGN KEY (ats_company_id) REFERENCES ats_companies(id)
        ON DELETE CASCADE NOT VALID;
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conrelid = 'public.company_entity_members'::regclass
       AND conname = 'company_entity_members_domain_id_fkey'
       AND confdeltype = 'a'
  ) THEN
    ALTER TABLE company_entity_members
      DROP CONSTRAINT company_entity_members_domain_id_fkey,
      ADD CONSTRAINT company_entity_members_domain_id_fkey
        FOREIGN KEY (domain_id) REFERENCES company_domains(id)
        ON DELETE CASCADE NOT VALID;
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conrelid = 'public.company_entity_members'::regclass
       AND conname = 'company_entity_members_ats_company_id_fkey'
       AND NOT convalidated
  ) THEN
    ALTER TABLE company_entity_members
      VALIDATE CONSTRAINT company_entity_members_ats_company_id_fkey;
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conrelid = 'public.company_entity_members'::regclass
       AND conname = 'company_entity_members_domain_id_fkey'
       AND NOT convalidated
  ) THEN
    ALTER TABLE company_entity_members
      VALIDATE CONSTRAINT company_entity_members_domain_id_fkey;
  END IF;
END $$;
