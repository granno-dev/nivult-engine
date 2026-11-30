import logging

import pytest

from nivult.ats.runner import _esegui_indice_concorrente

DDL = ("CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS "
       "ats_jobs_search_covering_idx ON ats_jobs USING gin (raw)")


class CursorFinto:
    def __init__(self, row):
        self.row = row
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return self

    def fetchone(self):
        return self.row


def test_indice_valido_salta_ddl():
    cur = CursorFinto((True, True, False))

    assert _esegui_indice_concorrente(cur, DDL) is True
    assert len(cur.calls) == 1
    assert "pg_index" in cur.calls[0][0]
    assert "pg_stat_progress_create_index" in cur.calls[0][0]
    assert "current_schema()" in cur.calls[0][0]
    assert cur.calls[0][1] == (None, "ats_jobs_search_covering_idx")


def test_indice_assente_esegue_ddl():
    cur = CursorFinto(None)

    assert _esegui_indice_concorrente(cur, DDL) is True
    assert len(cur.calls) == 2
    assert cur.calls[1][0] == DDL


@pytest.mark.parametrize("in_corso", [False, True])
def test_indice_invalido_segnalato_senza_drop(caplog, in_corso):
    cur = CursorFinto((False, False, in_corso))
    with caplog.at_level(logging.ERROR), pytest.raises(
            RuntimeError, match="invalido o non pronto"):
        _esegui_indice_concorrente(cur, DDL)

    assert len(cur.calls) == 1
    assert f"build_in_corso={in_corso}" in caplog.text
    assert "nessun drop automatico" in caplog.text
