from pathlib import Path

import psycopg
import pytest

from nivult import migrate


def test_sql_parser_isola_dollar_quote_commenti_e_transazioni():
    sql = """
    -- nivult:require-table public.ats_jobs
    CREATE OR REPLACE FUNCTION f() RETURNS trigger AS $f$
    BEGIN
      RAISE NOTICE 'BEGIN; non e' || ' controllo';
    END;
    $f$ LANGUAGE plpgsql;
    CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test ON tabella(id);
    """
    statements = migrate._split_sql(sql)
    assert len(statements) == 2
    assert "RAISE NOTICE" in statements[0]
    assert statements[1].startswith("CREATE INDEX CONCURRENTLY")
    assert not migrate.has_transaction_control(sql)
    assert migrate.has_transaction_control(sql + "\nCOMMIT;\n")
    assert migrate.tabella_richiesta(sql) == "public.ats_jobs"


def test_require_table_rifiuta_direttive_multiple():
    with pytest.raises(ValueError, match="piu' direttive"):
        migrate.tabella_richiesta(
            "-- nivult:require-table public.a\n"
            "-- nivult:require-table public.b"
        )


def test_no_transaction_richiede_autocommit():
    class Conn:
        autocommit = False

    migration = migrate.Migration(1, "test", Path("x"), "SELECT 1", "", False, None)
    with pytest.raises(RuntimeError, match="autocommit=True"):
        migrate._execute_no_transaction(Conn(), migration)


def test_no_transaction_riporta_statement_normalizzato(capsys):
    class Cursor:
        def __init__(self):
            self.closed = False

        def execute(self, sql, params=None):
            raise psycopg.OperationalError("errore sintetico")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class Conn:
        autocommit = True

        def cursor(self):
            return Cursor()

        def rollback(self):
            pass

    sql = "SELECT 1" + " /* " + "x" * 150 + " */"
    migration = migrate.Migration(1, "diagnostica", Path("x"), sql, "", False, None)
    with pytest.raises(psycopg.OperationalError):
        migrate._execute_no_transaction(Conn(), migration)
    excerpt = " ".join(sql.split())[:120]
    errors = capsys.readouterr().err
    assert errors.count(f"statement fallito: {excerpt}") == 2
    assert len(excerpt) == 120


def test_indice_invalido_viene_eliminato_prima_della_ricostruzione():
    class Cursor:
        def __init__(self):
            self.valid = False
            self.calls = []

        def execute(self, sql, params=None):
            self.calls.append(sql)
            if sql.startswith("DROP INDEX CONCURRENTLY"):
                self.valid = None
            elif "CREATE INDEX CONCURRENTLY" in sql:
                self.valid = True
            return self

        def fetchone(self):
            return None if self.valid is None else (self.valid,)

    cur = Cursor()
    statement = """
    -- nivult:drop-invalid-index public.idx_test
    CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_test ON tabella(id)
    """
    migrate._gestisci_indice_concorrente(cur, statement, dopo=False)
    assert cur.valid is None
    cur.execute(migrate._split_sql(statement)[0])
    migrate._gestisci_indice_concorrente(cur, statement, dopo=True)
    assert cur.valid is True
    assert any(sql.startswith("DROP INDEX CONCURRENTLY") for sql in cur.calls)


def test_scope_default_direttive_e_costruttore_compatibile():
    migration = migrate.Migration(1, "test", Path("x"), "SELECT 1", "", True, None)
    assert migration.scope == "engine"
    assert migrate.migration_scope("SELECT 1") == "engine"
    assert migrate.migration_scope("-- nivult:scope ATS\nSELECT 1") == "ats"
    with pytest.raises(ValueError, match="piu' direttive"):
        migrate.migration_scope("-- nivult:scope ats\n-- nivult:scope engine")
    with pytest.raises(ValueError, match="scope migrazione non valido"):
        migrate.migration_scope("-- nivult:scope altro")


def test_discover_valida_contiguita_globale_prima_dello_scope(tmp_path):
    (tmp_path / "0001_engine.sql").write_text("SELECT 1")
    (tmp_path / "0002_ats.sql").write_text("-- nivult:scope ats\nSELECT 2")
    migrations = migrate.discover(tmp_path)
    assert [m.version for m in migrate.for_scope(migrations, "engine")] == [1]
    assert [m.version for m in migrate.for_scope(migrations, "ats")] == [2]
    (tmp_path / "0004_altra_ats.sql").write_text("-- nivult:scope ats\nSELECT 4")
    with pytest.raises(SystemExit, match="versioni non contigue"):
        migrate.discover(tmp_path)


def test_scope_sconosciuto_e_dsn_separati(monkeypatch):
    with pytest.raises(ValueError, match="scope migrazione non valido"):
        migrate.for_scope([], "altro")
    monkeypatch.setattr(migrate, "migrator_database_url", lambda: "engine-dsn")
    monkeypatch.setattr(migrate, "ats_migrator_database_url", lambda: "ats-dsn")
    assert migrate.database_url_for_scope("engine") == "engine-dsn"
    assert migrate.database_url_for_scope("ats") == "ats-dsn"
