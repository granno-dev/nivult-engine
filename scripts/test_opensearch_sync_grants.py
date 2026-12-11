import re
from pathlib import Path

from nivult import migrate

MIGRATION = migrate.MIGRATIONS_DIR / "0130_opensearch_sync_technology_aliases.sql"
TABELLE_PROIEZIONE = {"technology_catalog", "technology_aliases", "skill_catalog", "skill_aliases"}


def _tabelle_lette_da_carica_proiezione() -> set[str]:
    from nivult.ats import tech_projection

    source = Path(tech_projection.__file__).read_text()
    body = source.split("def carica_proiezione(conn)", 1)[1].split("\ndef ", 1)[0]
    tabelle = set(re.findall(r"\bFROM\s+(\w+)|\bJOIN\s+(\w+)", body))
    return {nome for coppia in tabelle for nome in coppia if nome}


def test_0130_scope_ats_transazionale_e_solo_select():
    sql = MIGRATION.read_text()
    head = "\n".join(sql.splitlines()[:5])
    assert migrate.migration_scope(head) == "ats"
    assert "-- nivult:no-transaction" not in head
    assert not migrate.has_transaction_control(sql)
    assert "ALTER DEFAULT PRIVILEGES" not in migrate._sql_code(sql).upper()
    assert "ALTER ROLE" not in sql.upper()

    grants = re.findall(r"GRANT\s+([A-Z, ]+)\s+ON", sql)
    assert grants == ["SELECT"]
    assert "pg_class" in sql and "pg_namespace" in sql
    assert "nivult_opensearch_sync" in sql


def test_0130_copre_tutte_le_tabelle_della_proiezione_mancanti():
    sql = MIGRATION.read_text()
    array_match = re.search(r"FOREACH\s+t\s+IN\s+ARRAY\s+ARRAY\[([^\]]+)\]", sql)
    assert array_match is not None
    concesse = set(re.findall(r"'(\w+)'", array_match.group(1)))

    lette = _tabelle_lette_da_carica_proiezione()
    assert lette == TABELLE_PROIEZIONE
    gia_concesse = {"technology_catalog"}
    assert concesse == lette - gia_concesse
