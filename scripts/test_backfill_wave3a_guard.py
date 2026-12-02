from types import SimpleNamespace

import pytest

from nivult.ats import backfill_wave3a


class Risultato:
    def __init__(self, righe):
        self.righe = righe

    def fetchall(self):
        return self.righe

    def fetchone(self):
        return self.righe[0] if self.righe else None


class Connessione:
    def __init__(self, attivita, preparate):
        self.attivita = iter(attivita)
        self.preparate = iter(preparate)
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if "FROM pg_stat_activity" in sql:
            return Risultato(next(self.attivita))
        if "FROM pg_prepared_xacts" in sql:
            return Risultato(next(self.preparate))
        if "FROM pg_stat_user_tables" in sql:
            return Risultato([{"coalesce": 0}])
        raise AssertionError(sql)


def guardia(conn):
    return backfill_wave3a.GuardiaRisorse(
        conn, min_free_gb=0, dead_tup_limit=100, long_xact_seconds=300, disk_path="/", vacuum=True
    )


def test_transazioni_lunghe_mettono_in_pausa_e_poi_riprendono(monkeypatch, capsys):
    lunga = {
        "pid": 233057,
        "backend_type": "client backend",
        "state": "idle in transaction",
        "xact_age": "4 ore",
    }
    conn = Connessione(
        [[lunga], [lunga], [lunga], [lunga], []],
        [[{"gid": "export-old", "owner": "nivult", "prepared_age": "4 ore"}], [], [], [], []],
    )
    pause = []
    monkeypatch.setattr(backfill_wave3a.time, "sleep", pause.append)

    guardia(conn).check()

    assert pause == [30, 30, 30, 30]
    output = capsys.readouterr().out
    assert "PID: 233057" in output
    assert "GID: export-old" in output
    assert "backfill 3A riprende" in output
    attivita_sql = next(sql for sql, _ in conn.calls if "FROM pg_stat_activity" in sql)
    assert "datname = current_database()" in attivita_sql
    assert "backend_type IN ('client backend', 'walsender')" in attivita_sql
    assert "state <> 'idle'" in attivita_sql
    assert "(backend_xmin IS NOT NULL OR backend_xid IS NOT NULL)" in attivita_sql
    preparate_sql = next(sql for sql, _ in conn.calls if "FROM pg_prepared_xacts" in sql)
    assert "database = current_database()" in preparate_sql
    assert "prepared < now() - make_interval(secs => %s)" in preparate_sql
    assert all(params == (300,) for sql, params in conn.calls if "make_interval" in sql)


def test_disco_insufficiente_ferma_prima_delle_query(monkeypatch):
    conn = Connessione([], [])
    monkeypatch.setattr(
        backfill_wave3a.shutil, "disk_usage", lambda path: SimpleNamespace(free=35 * 1024**3 - 1)
    )
    risorsa = backfill_wave3a.GuardiaRisorse(
        conn, min_free_gb=35, dead_tup_limit=100, long_xact_seconds=300, disk_path="/", vacuum=True
    )

    with pytest.raises(RuntimeError, match="spazio libero insufficiente"):
        risorsa.check()

    assert conn.calls == []
