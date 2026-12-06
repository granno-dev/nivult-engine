import psycopg
import pytest

from nivult import migrate

DDL = """-- nivult:drop-invalid-index public.ats_jobs_search_us_v3_idx
CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_search_us_v3_idx
ON ats_jobs USING gin (raw)"""


class CursorFinto:
    def __init__(self, row):
        self.row = row
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return self

    def fetchone(self):
        return self.row


def test_indice_invalido_rimosso_solo_con_direttiva_esplicita():
    cur = CursorFinto((False,))

    migrate._gestisci_indice_concorrente(cur, DDL, dopo=False)

    assert len(cur.calls) == 2
    assert "pg_index" in cur.calls[0][0]
    assert cur.calls[0][1] == ("public.ats_jobs_search_us_v3_idx",)
    assert cur.calls[1][0] == (
        "DROP INDEX CONCURRENTLY IF EXISTS public.ats_jobs_search_us_v3_idx"
    )


def test_indice_valido_non_viene_rimosso():
    cur = CursorFinto((True,))

    migrate._gestisci_indice_concorrente(cur, DDL, dopo=False)

    assert len(cur.calls) == 1
    assert not any("DROP INDEX" in sql for sql, _ in cur.calls)


def test_indice_creato_valido_viene_verificato():
    cur = CursorFinto((True,))

    migrate._gestisci_indice_concorrente(cur, DDL, dopo=True)

    assert len(cur.calls) == 1
    assert "pg_index" in cur.calls[0][0]
    assert cur.calls[0][1] == ("public.ats_jobs_search_us_v3_idx",)


@pytest.mark.parametrize("row", [None, (False,)])
def test_indice_non_valido_dopo_create_fallisce(row):
    cur = CursorFinto(row)

    with pytest.raises(psycopg.Error, match="indice concorrente non valido"):
        migrate._gestisci_indice_concorrente(cur, DDL, dopo=True)

    assert len(cur.calls) == 1
    assert not any("DROP INDEX" in sql for sql, _ in cur.calls)


def test_indice_us_v3_escluso_dalle_nuove_migrazioni():
    for version in (117, 118):
        path = next(migrate.MIGRATIONS_DIR.glob(f"{version:04d}_*.sql"))
        assert "ats_jobs_search_us_v3_idx" not in path.read_text()
