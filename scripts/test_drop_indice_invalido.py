"""Banco senza DB per la migrazione 0131 e la pulizia GIN di wave3b."""
from __future__ import annotations

from pathlib import Path

from nivult import migrate
from nivult.ats import backfill_wave3b

NOME_MORTO = "ats_jobs_search_us_v3_idx"


def test_0131_scope_ats_no_transaction_e_lock_timeout():
    percorso = migrate.MIGRATIONS_DIR / "0131_drop_ats_jobs_search_us_v3_idx.sql"
    sql = percorso.read_text()
    head = "\n".join(sql.splitlines()[:5])
    assert migrate.migration_scope(head) == "ats"
    assert "-- nivult:no-transaction" in head
    assert not migrate.has_transaction_control(sql)
    assert "SET lock_timeout = '45min';" in sql
    assert f"DROP INDEX CONCURRENTLY IF EXISTS public.{NOME_MORTO};" in sql


def test_catena_0129_0130_0131_presente_in_discover():
    migrazioni = {m.version: m for m in migrate.for_scope(migrate.discover(), "ats")}
    assert {129, 130, 131} <= set(migrazioni)
    assert migrazioni[131].transactional is False


class ConnFinta:
    def __init__(self):
        self.query: list[tuple[str, tuple]] = []

    def execute(self, sql, params=()):
        self.query.append((sql, params))
        return self

    def fetchone(self):
        return {"reloptions": ["fastupdate=on"]}


def test_pulizia_gin_non_cita_piu_l_indice_morto():
    assert NOME_MORTO not in Path(backfill_wave3b.__file__).read_text()
    conn = ConnFinta()
    backfill_wave3b._pulizia_gin(conn)
    nomi = [params[0] for _, params in conn.query]
    assert nomi == ["ats_jobs_search_covering_idx", "public.ats_jobs_search_covering_idx"]
    assert all(NOME_MORTO not in nome for nome in nomi)
    assert any("gin_clean_pending_list" in sql for sql, _ in conn.query)
