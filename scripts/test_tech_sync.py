from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from nivult.ats import backfill_wave3b, tech_sync
from nivult.ats.backfill_concurrency import write_with_retry

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 12, 5, 12, tzinfo=dt.UTC)


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.result = None
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params=None):
        self.conn.calls.append(("execute", sql, params))
        self.result = None
        self.rowcount = 1
        if self.conn.handler is not None:
            outcome = self.conn.handler(sql, params, False)
            if outcome is not None:
                self.result, self.rowcount = outcome
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise RuntimeError("errore simulato")
        return self

    def executemany(self, sql, params):
        params = list(params)
        self.conn.calls.append(("executemany", sql, params))
        self.result = None
        self.rowcount = len(params)
        if self.conn.handler is not None:
            outcome = self.conn.handler(sql, params, True)
            if outcome is not None:
                self.result, self.rowcount = outcome
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise RuntimeError("errore simulato")
        return self

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.result or []


class FakeTransaction:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.transactions += 1
        return self.conn

    def __exit__(self, exc_type, *_args):
        if exc_type is not None:
            self.conn.rollbacks += 1
        return False


class FakeConnection:
    def __init__(self, handler=None):
        self.handler = handler
        self.calls = []
        self.fail_on = None
        self.transactions = 0
        self.rollbacks = 0

    def cursor(self):
        return FakeCursor(self)

    def execute(self, sql, params=None):
        return self.cursor().execute(sql, params)

    def transaction(self):
        return FakeTransaction(self)

    def rollback(self):
        return None


class FakeMatcher:
    def __init__(self, matches=None):
        self.matches = matches or {}
        self.calls = []

    def extract(self, text):
        self.calls.append(text)
        return self.matches.get(text, [])


def catalogo(*, pending=((1, "python"),), published_only=False):
    matcher = FakeMatcher()
    return tech_sync.Catalogo(
        matcher, "hash-a", {} if published_only else {"python": 1},
        () if published_only else pending, (1, 2),
    )


def stato(**override):
    value = {
        "singleton": True,
        "catalog_hash": "hash-a",
        "backfill_after": None,
        "backfill_watermark": "ffffffff-ffff-ffff-ffff-ffffffffffff",
        "backfill_completed_at": NOW,
        "incremental_watermark": NOW - dt.timedelta(minutes=5),
        "incremental_target": NOW,
        "incremental_cursor_at": None,
        "incremental_cursor_id": None,
        "updated_at": NOW,
    }
    value.update(override)
    return value


def prepared(job_id="10000000-0000-0000-0000-000000000001"):
    return {
        "values": [(job_id, 1, NOW, NOW)],
        "jobs": [(job_id, [1, 2], [1])],
        "per_technology": {1: 1},
    }


def test_hash_catalogo_globale_non_cambia_alla_pubblicazione(monkeypatch):
    rows = [{
        "technology_id": 1, "public_slug": "python", "canonical_name": "Python",
        "status": "pending_backfill", "aliases": ["Python"], "rule_name": "python",
    }]
    conn = FakeConnection(lambda *_args: (rows, 1))
    monkeypatch.setattr(tech_sync, "TechMatcher", lambda voci: tuple(voci))

    prima = tech_sync._leggi_catalogo(conn)
    rows[0]["status"] = "published"
    pubblicato = tech_sync._leggi_catalogo(conn)
    solo_pubblicato = tech_sync._leggi_catalogo(conn, published_only=True)

    assert prima.catalog_hash == pubblicato.catalog_hash == solo_pubblicato.catalog_hash
    assert prima.pending == ((1, "python"),)
    assert solo_pubblicato.pending == ()


def test_upper_sicuro_considera_attive_e_prepared():
    conn = FakeConnection(lambda sql, *_args: ({"upper": NOW}, 1))

    assert tech_sync._upper_sicuro(conn) == NOW
    sql = conn.calls[0][1]
    assert "min(limite)" in sql
    assert "pg_stat_activity" in sql
    assert "a.state" not in sql
    assert "pg_prepared_xacts" in sql


def test_backfill_query_riprende_dopo_uuid_entro_watermark(monkeypatch):
    catturato = {}

    def fake_keyset(_conn, **kwargs):
        catturato.update(kwargs)
        return [{"id": "20000000-0000-0000-0000-000000000000"}]

    monkeypatch.setattr(tech_sync, "keyset_rows", fake_keyset)
    state = stato(
        backfill_completed_at=None,
        backfill_after="10000000-0000-0000-0000-000000000000",
    )

    assert tech_sync._lotti_backfill(FakeConnection(), state, 50)
    assert "j.id <= %s::uuid" in catturato["after_sql"]
    assert "j.id > %s::uuid" in catturato["after_sql"]
    assert "ORDER BY j.id" in catturato["after_sql"]
    assert catturato["after_params"] == (
        state["backfill_watermark"], state["backfill_after"], 50,
    )
    assert catturato["after"] == state["backfill_after"]


def test_stesso_hash_riprende_stato_senza_reset():
    salvato = stato(
        backfill_completed_at=None,
        backfill_after="10000000-0000-0000-0000-000000000000",
    )
    conn = FakeConnection(lambda sql, *_args: (salvato, 1))

    risultato = tech_sync._stato_backfill(
        conn, catalogo(), apply=True, stats={})

    assert risultato["backfill_after"] == salvato["backfill_after"]
    assert len(conn.calls) == 1
    assert "SELECT" in conn.calls[0][1]


def test_prepara_una_sola_chiamata_matcher_e_desired_vuoto_per_scaduto():
    attivo = {
        "id": "10000000-0000-0000-0000-000000000001", "title": "Backend",
        "description": "Python", "posted_at": NOW, "expired_at": None,
        "content_updated_at": NOW,
    }
    scaduto = dict(attivo, id="10000000-0000-0000-0000-000000000002", expired_at=NOW)
    matcher = FakeMatcher({"Backend\nPython": ["python"]})
    cat = tech_sync.Catalogo(matcher, "hash-a", {"python": 1}, (), (1, 2))

    risultato = tech_sync._prepara_righe([attivo, scaduto], matcher, cat)

    assert matcher.calls == ["Backend\nPython"]
    assert risultato["values"] == [(attivo["id"], 1, NOW, NOW)]
    assert risultato["jobs"] == [
        (attivo["id"], [1, 2], [1]),
        (scaduto["id"], [1, 2], []),
    ]


def test_upsert_where_confronta_risultato_least_greatest_e_zero_noop():
    sql = " ".join(tech_sync.UPSERT_JOB_TECHNOLOGIES.split())
    assert "first_posted_at=LEAST" in sql
    assert "last_posted_at=GREATEST" in sql
    assert "IS DISTINCT FROM ROW( LEAST" in sql
    assert "IS DISTINCT FROM ROW(EXCLUDED" not in sql

    def handler(sql, _params, many):
        if many and "INSERT INTO job_technologies" in sql:
            return None, 0
        return None

    conn = FakeConnection(handler)
    risultato = tech_sync._scrivi_lotto_backfill(conn, prepared(), "after", "hash-a")
    assert risultato["updated"] == 0


def test_checkpoint_backfill_e_scritture_sono_nello_stesso_callback():
    conn = FakeConnection()

    tech_sync._scrivi_lotto_backfill(conn, prepared(), "after-uuid", "hash-a")

    sql = "\n".join(call[1] for call in conn.calls)
    assert "skip_content_updated" in sql
    assert "INSERT INTO job_technologies" in sql
    assert "DELETE FROM job_technologies" not in sql
    assert "UPDATE technology_sync_state SET backfill_after" in sql
    assert "technology_backfill" not in sql


def test_errore_checkpoint_fa_rollback_dell_intero_lotto():
    conn = FakeConnection()
    conn.fail_on = "UPDATE technology_sync_state SET backfill_after"

    with pytest.raises(RuntimeError, match="errore simulato"):
        write_with_retry(
            conn,
            lambda: tech_sync._scrivi_lotto_backfill(
                conn, prepared(), "after-uuid", "hash-a"),
            {},
        )

    assert conn.transactions == 1
    assert conn.rollbacks == 1


def test_incrementale_lower_inclusivo_upper_esclusivo_e_keyset(monkeypatch):
    catturato = {}

    def fake_keyset(_conn, **kwargs):
        catturato.update(kwargs)
        return []

    monkeypatch.setattr(tech_sync, "keyset_rows", fake_keyset)
    state = stato(
        incremental_cursor_at=NOW - dt.timedelta(minutes=1),
        incremental_cursor_id="10000000-0000-0000-0000-000000000001",
    )

    tech_sync._lotti_incrementali(FakeConnection(), state, 100)

    assert "j.content_updated_at >= %s::timestamptz" in catturato["after_sql"]
    assert "j.content_updated_at < %s::timestamptz" in catturato["after_sql"]
    assert "(j.content_updated_at, j.id) >" in catturato["after_sql"]
    assert "ORDER BY j.content_updated_at, j.id" in catturato["after_sql"]
    assert catturato["after_params"] == (
        state["incremental_watermark"], state["incremental_target"],
        state["incremental_cursor_at"], state["incremental_cursor_id"], 100,
    )


def test_incrementale_cancella_solo_id_gestiti_e_checkpointa():
    conn = FakeConnection()
    prep = prepared()
    prep["jobs"].append(("20000000-0000-0000-0000-000000000002", [1, 2], []))

    tech_sync._scrivi_lotto_incrementale(conn, prep, NOW, prep["jobs"][0][0], "hash-a")

    deletes = [call for call in conn.calls if "DELETE FROM job_technologies" in call[1]]
    assert len(deletes) == 1
    assert deletes[0][2] == prep["jobs"]
    assert "technology_id=ANY(%s::bigint[])" in deletes[0][1]
    assert "NOT (technology_id=ANY(%s::bigint[]))" in deletes[0][1]
    assert all("skip_content_updated" not in call[1] for call in conn.calls)
    checkpoint = [call for call in conn.calls if "incremental_cursor_at=%s" in call[1]]
    assert checkpoint[0][2] == (NOW, prep["jobs"][0][0], "hash-a")


def test_completamento_incrementale_promuove_target_e_svuota_cursore():
    conn = FakeConnection()
    state = stato(
        incremental_cursor_at=NOW,
        incremental_cursor_id="10000000-0000-0000-0000-000000000001",
    )

    tech_sync._completa_incrementale(conn, state, "hash-a", {})

    call = conn.calls[0]
    assert "incremental_watermark=incremental_target" in call[1]
    assert "incremental_target=NULL" in call[1]
    assert "incremental_cursor_at=NULL" in call[1]
    assert call[2] == ("hash-a", state["incremental_target"])


def _corpo_funzione(sql, nome):
    inizio = sql.index(f"CREATE OR REPLACE FUNCTION {nome}(")
    apertura = sql.index("$f$", inizio)
    fine = sql.index("$f$", apertura + 3)
    return sql[inizio:fine]


def test_trigger_jt_propaga_touch_e_outbox_con_suppressione_senza_delta_hash():
    migration = (ROOT / "migrations/0115_dq_wave3b_tech_sync.sql").read_text()
    outbox = (ROOT / "deploy/opensearch/outbox.sql").read_text()

    for sql in (migration, outbox):
        propaga = _corpo_funzione(sql, "job_technologies_propaga_job")
        trigger = _corpo_funzione(sql, "job_technologies_propaga")
        assert "PERFORM tecnologie_ricerca_rigenera_job(p_job_id)" in propaga
        assert "UPDATE ats_jobs SET content_updated_at=now()" in propaga
        assert "PERFORM ats_jobs_search_enqueue_job(p_job_id, v_op)" in propaga
        assert "PERFORM job_technologies_propaga_job(v_job_id)" in trigger
        assert "job_technologies_ripubblica_job" not in trigger
        assert "current_setting('nivult.skip_content_updated'" in trigger
        assert "trg_job_technologies_propaga" in sql
        assert "UPDATE OF job_id, technology_id" in sql
        assert "ats_delta_hash" not in sql


def test_ripubblica_storica_rigenera_e_accoda_senza_touch_o_update_jobs():
    migration = (ROOT / "migrations/0115_dq_wave3b_tech_sync.sql").read_text()
    outbox = (ROOT / "deploy/opensearch/outbox.sql").read_text()

    for sql in (migration, outbox):
        ripubblica = _corpo_funzione(sql, "job_technologies_ripubblica_job")
        assert "PERFORM tecnologie_ricerca_rigenera_job(p_job_id)" in ripubblica
        assert "CASE WHEN expired_at IS NULL THEN 'upsert' ELSE 'delete' END" in ripubblica
        assert "IF NOT FOUND THEN" in ripubblica
        assert "PERFORM ats_jobs_search_enqueue_job(p_job_id, v_op)" in ripubblica
        assert "UPDATE ats_jobs" not in ripubblica
        assert "content_updated_at" not in ripubblica


def test_publish_fa_solo_flip_e_accodamento_set_based_deduplicato():
    sql = (ROOT / "migrations/0115_dq_wave3b_tech_sync.sql").read_text()
    publish = _corpo_funzione(sql, "technology_publish")

    assert "CREATE TABLE IF NOT EXISTS technology_publication_pending" in sql
    assert "job_id UUID PRIMARY KEY" in sql
    assert "queued_at TIMESTAMPTZ NOT NULL DEFAULT now()" in sql
    assert "status='pending_backfill'" in publish
    assert "FROM technology_backfill" in publish
    assert "FROM technology_publication_gate" in publish
    assert "UPDATE technology_catalog SET status='published'" in publish
    assert "SELECT DISTINCT jt.job_id FROM job_technologies jt" in publish
    assert "ON CONFLICT DO NOTHING" in publish
    assert " LOOP" not in publish
    assert "PERFORM" not in publish
    assert "tecnologie_ricerca" not in publish
    assert "ats_jobs_search" not in publish
    assert "content_updated_at" not in publish


def test_indice_incrementale_concorrente_non_parziale():
    sql = (ROOT / "migrations/0116_dq_wave3b_tech_sync_indexes.sql").read_text()
    assert "nivult:no-transaction" in sql
    assert (
        "nivult:drop-invalid-index public.ats_jobs_tech_sync_incremental_idx" in sql
    )
    assert "CREATE INDEX CONCURRENTLY" in sql
    assert "(content_updated_at, id)" in sql
    assert "WHERE" not in sql


def test_gate_fallito_non_pubblica_e_hash_cambiato_non_scrive(monkeypatch):
    cat = catalogo()
    conn = FakeConnection()
    monkeypatch.setattr(tech_sync, "_leggi_catalogo", lambda _conn: cat)
    monkeypatch.setattr(tech_sync, "_stato", lambda _conn: stato())
    reports = {1: {"passed": False}}

    risultato = tech_sync._registra_gate_e_pubblica(
        conn, cat, reports, publish=True, stats={})

    assert risultato["published"] == []
    assert any("INSERT INTO technology_publication_gate" in call[1] for call in conn.calls)
    assert not any("technology_publish" in call[1] for call in conn.calls)

    monkeypatch.setattr(tech_sync, "_leggi_catalogo", lambda _conn: catalogo())
    altro = tech_sync.Catalogo(cat.matcher, "hash-b", cat.id_per_slug, cat.pending, (1, 2))
    conn = FakeConnection()
    risultato = tech_sync._registra_gate_e_pubblica(
        conn, altro, {1: {"passed": True}}, publish=True, stats={})
    assert risultato["hash_current"] is False
    assert not any("INSERT INTO technology_publication_gate" in call[1] for call in conn.calls)
    assert not any("technology_publish" in call[1] for call in conn.calls)


def test_flip_e_accodamento_restano_in_una_transazione_senza_propagazione(monkeypatch):
    cat = catalogo(pending=((1, "python"), (2, "rust")))
    conn = FakeConnection()
    monkeypatch.setattr(tech_sync, "_leggi_catalogo", lambda _conn: cat)
    monkeypatch.setattr(tech_sync, "_stato", lambda _conn: stato())
    reports = {1: {"passed": True}, 2: {"passed": True}}

    risultato = tech_sync._registra_gate_e_pubblica(
        conn, cat, reports, publish=True, stats={})

    assert risultato["published"] == [1, 2]
    pubblicazioni = [call for call in conn.calls if "technology_publish" in call[1]]
    assert [call[2] for call in pubblicazioni] == [(1,), (2,)]
    assert conn.transactions == 1
    assert any("LOCK TABLE technology_catalog" in call[1] for call in conn.calls)
    assert not any("job_technologies_ripubblica_job" in call[1] for call in conn.calls)
    assert not any("technology_publication_pending" in call[1] for call in conn.calls)


def test_drainer_batch_retry_e_batch_precedenti_committati(monkeypatch):
    import psycopg

    job_ids = [f"10000000-0000-0000-0000-00000000000{index}" for index in (1, 2, 3)]
    pending = job_ids.copy()
    fallito = False
    propagazioni = []

    def handler(sql, params, _many):
        nonlocal fallito
        compact = " ".join(sql.split())
        if compact.startswith("SELECT job_id FROM technology_publication_pending"):
            rows = [{"job_id": job_id} for job_id in pending[:params[0]]]
            return rows, len(rows)
        if "SELECT job_technologies_ripubblica_job" in compact:
            propagazioni.append(params[0])
            if params[0] == job_ids[2] and not fallito:
                fallito = True
                raise psycopg.errors.DeadlockDetected("deadlock simulato")
        if compact.startswith("DELETE FROM technology_publication_pending"):
            da_cancellare = params[0]
            pending[:] = [job_id for job_id in pending if job_id not in da_cancellare]
            return None, len(da_cancellare)
        if "count(*) AS remaining" in compact:
            return {"remaining": len(pending)}, 1
        return None

    class Guardia:
        checks = 0

        def check(self):
            self.checks += 1

    conn = FakeConnection(handler)
    guardia = Guardia()
    stats = {}
    monkeypatch.setattr(tech_sync.time, "sleep", lambda _seconds: None)

    risultato = tech_sync._drena_pubblicazioni(
        conn, batch_size=2, sleep_ms=0, check_every=1,
        guardia=guardia, stats=stats)

    assert risultato == {"propagated": 3, "propagation_remaining": 0}
    assert propagazioni == [job_ids[0], job_ids[1], job_ids[2], job_ids[2]]
    deletes = [call for call in conn.calls if "DELETE FROM technology_publication_pending" in call[1]]
    assert [call[2][0] for call in deletes] == [job_ids[:2], job_ids[2:]]
    select = next(call[1] for call in conn.calls if "SELECT job_id" in call[1])
    assert "LIMIT %s" in select
    assert "FOR UPDATE SKIP LOCKED" in select
    assert conn.transactions == 3
    assert conn.rollbacks == 1
    assert stats["retry_40P01"] == 1
    assert guardia.checks == 2


def test_ripresa_con_zero_pending_drena_comunque_la_coda(monkeypatch):
    cat = tech_sync.Catalogo(FakeMatcher(), "hash-a", {}, (), ())
    eventi = []

    monkeypatch.setattr(tech_sync, "_leggi_catalogo", lambda _conn: cat)
    monkeypatch.setattr(tech_sync, "_stato_backfill", lambda *_args, **_kwargs: stato())

    def pubblica(_conn, _catalogo, reports, *, publish, stats):
        assert reports == {}
        assert publish is True
        eventi.append("flip")
        return {"published": [], "hash_current": True}

    def drena(_conn, **kwargs):
        eventi.append("drain")
        assert kwargs["batch_size"] == 25
        return {"propagated": 2, "propagation_remaining": 0}

    monkeypatch.setattr(tech_sync, "_registra_gate_e_pubblica", pubblica)
    monkeypatch.setattr(tech_sync, "_drena_pubblicazioni", drena)

    risultato = tech_sync._backfill(
        FakeConnection(), apply=True, publish_catalog=True, batch_size=25,
        sleep_ms=0, check_every=1, guardia=None)

    assert eventi == ["flip", "drain"]
    assert risultato["published"] == []
    assert risultato["propagated"] == 2
    assert risultato["propagation_remaining"] == 0


def test_cli_publish_catalog_fallisce_se_coda_non_vuota(monkeypatch, capsys):
    risultato = {
        "gates": {"1": {"passed": True}},
        "published": [1],
        "propagation_remaining": 1,
    }
    monkeypatch.setattr(tech_sync, "esegui", lambda *_args, **_kwargs: risultato)
    argv = [
        "--mode", "backfill", "--dsn", "postgres://test", "--apply",
        "--publish-catalog",
    ]

    assert tech_sync.main(argv) == 1
    capsys.readouterr()
    risultato["propagation_remaining"] = 0
    assert tech_sync.main(argv) == 0


def test_dry_run_backfill_non_persiste_stato_gate_analyze_o_drain(monkeypatch):
    cat = tech_sync.Catalogo(FakeMatcher(), "hash-a", {}, (), ())

    def handler(sql, _params, many):
        assert not many
        if "FROM technology_sync_state" in sql:
            return None, 1
        if "SELECT min(limite)" in sql:
            return {"upper": NOW}, 1
        if "SELECT id AS watermark" in sql:
            assert "ORDER BY id DESC LIMIT 1" in sql
            assert "max(id)" not in sql
            return {"watermark": None}, 1
        return None

    conn = FakeConnection(handler)
    monkeypatch.setattr(tech_sync, "_leggi_catalogo", lambda _conn: cat)
    monkeypatch.setattr(
        tech_sync, "_drena_pubblicazioni",
        lambda *_args, **_kwargs: pytest.fail("drain eseguito in dry-run"))

    risultato = tech_sync._backfill(
        conn, apply=False, publish_catalog=True, batch_size=10,
        sleep_ms=0, check_every=1, guardia=None)

    assert risultato["dry_run"] is True
    assert risultato["would_complete"] is True
    assert risultato["propagation_remaining"] is None
    assert all(call[0] == "execute" for call in conn.calls)
    assert all(not call[1].lstrip().startswith((
        "INSERT", "UPDATE", "DELETE", "ANALYZE", "LOCK",
    )) for call in conn.calls)


def test_legacy_usa_lo_stesso_drainer_dopo_il_flip():
    source = (ROOT / "src/nivult/ats/backfill_wave3b.py").read_text()
    publish = source.index('conn.execute("SELECT technology_publish(%s)", (technology_id,))')
    drain = source.index("stats.update(_drena_pubblicazioni(", publish)

    assert "from .tech_sync import _drena_pubblicazioni" in source[publish:drain]
    assert "batch_size=batch_size" in source[drain:]
    assert "sleep_ms=sleep_ms" in source[drain:]
    assert "check_every=check_every" in source[drain:]


def test_legacy_matched_at_solo_match_e_cursore_alias_persistito():
    conn = FakeConnection()
    prep = {
        "completed": ["job-match", "job-no-match"],
        "match_ids": ["job-match"],
        "values": [("job-match", NOW, NOW)],
    }

    backfill_wave3b._scrive_lotto(
        conn, 7, prep, alias="Python", after="after-uuid")

    update = next(
        call for call in conn.calls
        if call[0] == "executemany" and "UPDATE technology_backfill" in call[1]
    )
    assert "CASE WHEN %s THEN COALESCE(matched_at, now()) ELSE NULL END" in update[1]
    assert update[2] == [(True, 7, "job-match"), (False, 7, "job-no-match")]
    cursore = next(
        call for call in conn.calls if "INSERT INTO technology_backfill_cursor" in call[1]
    )
    assert cursore[2] == (7, "Python", "after-uuid")
    upsert = next(call[1] for call in conn.calls if "INSERT INTO job_technologies" in call[1])
    assert "IS DISTINCT FROM ROW(EXCLUDED" not in upsert
    assert "LEAST(job_technologies.first_posted_at" in upsert


def test_pulizia_gin_ignora_indici_assenti():
    class Conn:
        def __init__(self):
            self.calls = []

        def execute(self, sql, params=None):
            self.calls.append((sql, params))
            return self

        def fetchone(self):
            return None

    conn = Conn()
    backfill_wave3b._pulizia_gin(conn)
    # dal 11/12 (migrazione 0131) l'indice invalido e' rimosso dal loop:
    # resta una sola SELECT di probing, nessun gin_clean_pending_list
    assert len(conn.calls) == 1
    assert not any("gin_clean_pending_list" in sql for sql, _ in conn.calls)
