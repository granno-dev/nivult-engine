import re
from collections import Counter

from nivult import migrate

MIGRATION_PATH = migrate.MIGRATIONS_DIR / "0117_ats_runtime_consolidation.sql"
SQL = MIGRATION_PATH.read_text()
STATEMENTS = migrate._split_sql(SQL)
DO_STATEMENTS = [
    statement for statement in STATEMENTS
    if re.fullmatch(r"DO", migrate._sql_code(statement).strip(), re.IGNORECASE)
]
BIG_TABLES = r"(?:ats_jobs|ats_companies|company_domains)"
TRIGGER_TABLES = r"(?:ats_jobs|ats_companies)"

ADD_COLUMN_RE = re.compile(
    rf"ALTER\s+TABLE\s+({BIG_TABLES})\s+ADD\s+COLUMN\s+"
    r"IF\s+NOT\s+EXISTS\s+(\w+)\b[^;]*;",
    re.IGNORECASE,
)
ADD_GUARD_RE = re.compile(
    rf"IF\s+NOT\s+EXISTS\s*\(\s*SELECT\s+1\s+FROM\s+pg_attribute\s+"
    rf"WHERE\s+pg_attribute\.attrelid\s*=\s*'public\.({BIG_TABLES})'::regclass\s+"
    r"AND\s+pg_attribute\.attname\s*=\s*'(\w+)'\s+"
    r"AND\s+pg_attribute\.attnum\s*>\s*0\s+"
    r"AND\s+NOT\s+pg_attribute\.attisdropped\s*\)\s*THEN\s+"
    r"ALTER\s+TABLE\s+\1\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+\2\b",
    re.IGNORECASE,
)
INDEX_RE = re.compile(
    r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+(\w+)\b.*?;",
    re.IGNORECASE | re.DOTALL,
)
CREATE_TRIGGER_RE = re.compile(
    r"CREATE\s+TRIGGER\s+(\w+)\b.*?;", re.IGNORECASE | re.DOTALL
)
DROP_TRIGGER_RE = re.compile(
    r"DROP\s+TRIGGER\s+IF\s+EXISTS\s+(\w+)\s+ON\s+(ats_jobs|ats_companies)\s*;",
    re.IGNORECASE,
)
ANY_INDEX_RE = re.compile(
    r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?"
    r"IF\s+NOT\s+EXISTS\s+(\w+)",
    re.IGNORECASE,
)

EXPECTED_INDEXES = [
    ("ats_jobs_platform_idx", "ats_jobs"),
    ("ats_jobs_salario_da_leggere_idx", "ats_jobs"),
    ("company_domains_status_idx", "company_domains"),
    ("ats_jobs_locale_v1_idx", "ats_jobs"),
    ("ats_jobs_dichiarati_idx", "ats_jobs"),
    ("ats_companies_livello_idx", "ats_companies"),
    ("ats_jobs_dettagli_idx", "ats_jobs"),
    ("ats_jobs_attive_platform_country_v2_idx", "ats_jobs"),
    ("ats_jobs_attive_country_v2_idx", "ats_jobs"),
    ("ats_jobs_attive_posted_idx", "ats_jobs"),
    ("ats_jobs_duplicate_key_idx", "ats_jobs"),
    ("ats_companies_lei_idx", "ats_companies"),
    ("company_domains_lei_idx", "company_domains"),
    ("ats_companies_source_type_platform_idx", "ats_companies"),
]
EXPECTED_TRIGGER_CREATES = [
    ("trg_valida_country", "ats_jobs"),
    ("trg_riempi_posted_at", "ats_jobs"),
    ("trg_sanifica_posted_at_insert", "ats_jobs"),
    ("trg_ats_ciclo_vita_guardia", "ats_jobs"),
    ("ats_companies_slug_minuscolo", "ats_companies"),
    ("trg_tecnologie_ricerca_posted_at", "ats_jobs"),
    ("trg_zz_content_updated", "ats_jobs"),
    ("trg_wave3a_enrichment_invalidation", "ats_jobs"),
    ("trg_delta_azienda_delete", "ats_companies"),
    ("trg_delta_azienda_update", "ats_companies"),
    ("trg_opensearch_jobs", "ats_jobs"),
    ("trg_opensearch_azienda_insert_delete", "ats_companies"),
    ("trg_opensearch_azienda_update", "ats_companies"),
]
EXPECTED_TRIGGER_DROPS = [
    ("trg_valida_country", "ats_jobs"),
    ("trg_riempi_posted_at", "ats_jobs"),
    ("trg_sanifica_posted_at_insert", "ats_jobs"),
    ("trg_ats_ciclo_vita_guardia", "ats_jobs"),
    ("ats_companies_slug_minuscolo", "ats_companies"),
    ("trg_tecnologie_ricerca_posted_at", "ats_jobs"),
    ("trg_zz_content_updated", "ats_jobs"),
    ("trg_wave3a_enrichment_invalidation", "ats_jobs"),
    ("trg_delta_azienda", "ats_companies"),
    ("trg_delta_azienda_delete", "ats_companies"),
    ("trg_delta_azienda_update", "ats_companies"),
    ("trg_opensearch_jobs", "ats_jobs"),
    ("trg_opensearch_azienda", "ats_companies"),
    ("trg_opensearch_azienda_insert_delete", "ats_companies"),
    ("trg_opensearch_azienda_update", "ats_companies"),
]
EXPECTED_0118_INDEXES = [
    "ats_jobs_assenze_idx",
    "ats_jobs_zombie_idx",
    "ats_jobs_content_updated_idx",
    "ats_jobs_wave3a_pending_idx",
    "ats_companies_wave3a_pending_idx",
    "ats_jobs_geoname_idx",
    "ats_geo_registry_name_idx",
    "technology_catalog_pending_idx",
    "technology_aliases_fold_idx",
    "technology_candidates_gate_idx",
    "technology_mentions_fold_idx",
    "technology_backfill_pending_idx",
    "job_technologies_tech_job_idx",
    "job_skills_skill_job_idx",
    "ats_jobs_wave3b_keyset_idx",
    "ats_jobs_wave3c_language_idx",
    "ats_jobs_wave3c_salary_idx",
    "ats_jobs_search_outbox_queue_idx",
    "stipendi_benchmark_currency_idx",
    "ats_jobs_remote_scope_idx",
    "ats_jobs_delta_new_idx",
    "ats_jobs_delta_updated_idx",
    "ats_jobs_delta_closed_idx",
    "ats_jobs_tech_sync_incremental_idx",
]


def _one_line(sql):
    return re.sub(r"\s+", " ", sql).strip()


def _target_table(ddl):
    match = re.search(rf"\bON\s+({BIG_TABLES})\b", ddl, re.IGNORECASE)
    return match.group(1) if match else None


def _trigger_table(ddl):
    match = re.search(rf"\bON\s+({TRIGGER_TABLES})\b", ddl, re.IGNORECASE)
    return match.group(1) if match else None


def test_0117_resta_transazionale_con_lock_timeout_locale():
    assert "SET LOCAL lock_timeout = '4s';" in SQL
    assert not migrate.has_transaction_control(SQL)


def test_add_column_solo_in_do_con_guardia_pg_attribute():
    for statement in STATEMENTS:
        code = migrate._sql_code(statement).strip()
        assert not re.match(
            rf"ALTER\s+TABLE\s+{BIG_TABLES}\s+ADD\s+COLUMN\b",
            code,
            re.IGNORECASE,
        )

    additions = ADD_COLUMN_RE.findall(SQL)
    guards = ADD_GUARD_RE.findall(SQL)
    assert Counter(additions) == Counter(guards)
    assert Counter(table for table, _ in additions) == {
        "ats_companies": 53,
        "ats_jobs": 55,
        "company_domains": 4,
    }
    assert len(additions) == 112
    assert SQL.count("FROM pg_attribute") == 113


def test_default_source_type_e_reloptions_non_sovrascrivono_valori_esistenti():
    default = "ALTER TABLE ats_companies ALTER COLUMN source_type SET DEFAULT 'direct';"
    default_blocks = [statement for statement in DO_STATEMENTS if default in statement]
    assert len(default_blocks) == 1
    default_block = _one_line(default_blocks[0])
    assert (
        "IF EXISTS ( SELECT 1 FROM pg_attribute WHERE "
        "pg_attribute.attrelid = 'public.ats_companies'::regclass "
        "AND pg_attribute.attname = 'source_type'"
    ) in default_block
    assert "pg_attribute.attrelid = 'public.ats_companies'::regclass" in default_block
    assert "pg_attribute.attname = 'source_type'" in default_block
    assert "pg_attribute.attnum > 0" in default_block
    assert "NOT pg_attribute.attisdropped" in default_block
    assert "FROM pg_attrdef" in default_block
    assert "pg_attrdef.adrelid = pg_attribute.attrelid" in default_block
    assert "pg_attrdef.adnum = pg_attribute.attnum" in default_block

    tuning_blocks = [
        statement for statement in DO_STATEMENTS
        if re.search(r"ALTER\s+TABLE\s+ats_jobs\s+SET\s*\(", statement, re.IGNORECASE)
    ]
    assert len(tuning_blocks) == 1
    tuning_block = _one_line(tuning_blocks[0])
    assert "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace" in tuning_block
    assert "n.nspname = 'public'" in tuning_block
    assert "c.relname = 'ats_jobs'" in tuning_block
    assert "c.reloptions IS NULL" in tuning_block
    assert (
        "ALTER TABLE ats_jobs SET ( autovacuum_vacuum_threshold = 1000, "
        "autovacuum_vacuum_scale_factor = 0.02 );"
    ) in tuning_block


def test_tutti_gli_indici_non_concorrenti_delle_grandi_tabelle_sono_guardati():
    for statement in STATEMENTS:
        code = migrate._sql_code(statement).strip()
        if re.match(r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\b", code, re.IGNORECASE):
            assert _target_table(code) is None

    indexes = []
    guarded_indexes = []
    for match in INDEX_RE.finditer(SQL):
        table = _target_table(match.group(0))
        if table:
            indexes.append((match.group(1), table))
    for statement in DO_STATEMENTS:
        for match in INDEX_RE.finditer(statement):
            table = _target_table(match.group(0))
            if not table:
                continue
            name = match.group(1)
            guarded_indexes.append((name, table))
            assert f"IF to_regclass('public.{name}') IS NULL THEN" in _one_line(statement)

    assert indexes == EXPECTED_INDEXES
    assert guarded_indexes == EXPECTED_INDEXES
    assert Counter(table for _, table in indexes) == {
        "ats_jobs": 9,
        "ats_companies": 3,
        "company_domains": 2,
    }
    assert len(guarded_indexes) == 14


def test_trigger_grandi_tabelle_creati_solo_se_assenti_e_legacy_rimossi_se_presenti():
    for statement in STATEMENTS:
        code = migrate._sql_code(statement).strip()
        if re.match(r"(?:DROP|CREATE)\s+TRIGGER\b", code, re.IGNORECASE):
            assert _trigger_table(code) is None

    creates = []
    for match in CREATE_TRIGGER_RE.finditer(SQL):
        table = _trigger_table(match.group(0))
        if table:
            creates.append((match.group(1), table))
    drops = DROP_TRIGGER_RE.findall(SQL)
    assert creates == EXPECTED_TRIGGER_CREATES
    assert drops == EXPECTED_TRIGGER_DROPS

    trigger_guards = [statement for statement in DO_STATEMENTS if "FROM pg_trigger" in statement]
    assert len(trigger_guards) == 15
    for name, table in EXPECTED_TRIGGER_CREATES:
        blocks = [
            statement for statement in trigger_guards
            if re.search(rf"CREATE\s+TRIGGER\s+{name}\b", statement, re.IGNORECASE)
        ]
        assert len(blocks) == 1
        block = _one_line(blocks[0])
        assert "IF NOT EXISTS" in block
        assert f"pg_trigger.tgrelid = 'public.{table}'::regclass" in block
        assert f"pg_trigger.tgname = '{name}'" in block
        assert "NOT pg_trigger.tgisinternal" in block
        assert f"DROP TRIGGER IF EXISTS {name} ON {table};" in block

    for name in ("trg_delta_azienda", "trg_opensearch_azienda"):
        blocks = [
            statement for statement in trigger_guards
            if f"DROP TRIGGER IF EXISTS {name} ON ats_companies;" in _one_line(statement)
        ]
        assert len(blocks) == 1
        block = _one_line(blocks[0])
        assert "BEGIN IF EXISTS" in block
        assert "IF NOT EXISTS" not in block
        assert f"pg_trigger.tgname = '{name}'" in block
        assert "NOT pg_trigger.tgisinternal" in block

    assert Counter(table for _, table in creates) == {"ats_jobs": 8, "ats_companies": 5}
    assert len(creates) == 13
    assert len(drops) == 15


def test_0118_non_ha_indici_inediti_e_us_v3_restano_esclusi():
    path_0118 = next(migrate.MIGRATIONS_DIR.glob("0118_*.sql"))
    sql_0118 = path_0118.read_text()
    indexes_0118 = ANY_INDEX_RE.findall(sql_0118)
    assert indexes_0118 == EXPECTED_0118_INDEXES
    assert len(indexes_0118) == 24

    previous_indexes = set()
    for path in migrate.MIGRATIONS_DIR.glob("*.sql"):
        if int(path.name[:4]) < 118:
            previous_indexes.update(ANY_INDEX_RE.findall(path.read_text()))
    assert not set(indexes_0118) - previous_indexes
    assert "ats_jobs_search_us_v3_idx" not in SQL
    assert "ats_jobs_search_us_v3_idx" not in sql_0118
