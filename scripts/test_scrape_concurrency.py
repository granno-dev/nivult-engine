from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from nivult.ats import runner

ROOT = Path(__file__).resolve().parents[1]


def _piattaforme(nome: str) -> set[str]:
    testo = (ROOT / "deploy" / nome).read_text()
    elenco = re.search(r'--piattaforma "([^"]+)"', testo).group(1)
    return set(elenco.split(","))


def test_scraper_platforms_are_strictly_disjoint():
    continuo = _piattaforme("scrape-continuo.sh")
    veloce = _piattaforme("scrape-veloce.sh")
    assert continuo == {"bamboohr", "breezy", "personio", "teamtailor"}
    assert veloce == {
        "greenhouse", "lever", "smartrecruiters", "ashby", "recruitee",
        "workable", "ukg",
    }
    assert continuo.isdisjoint(veloce)

    cpx = (ROOT / "deploy" / "scrape-cpx52.sh").read_text()
    gate = re.search(r'^GATE="([^"]+)"', cpx, re.MULTILINE).group(1).split(",")
    assegnate = re.search(r'^GIA_ASSEGNATE="([^"]+)"', cpx, re.MULTILINE).group(1).split(",")
    assert set(gate) == veloce
    assert set(assegnate) == continuo
    assert 'SALTA="$GATE,$GIA_ASSEGNATE"' in cpx

    comando_veloce = (ROOT / "deploy" / "scrape-veloce.sh").read_text()
    comando_veloce = comando_veloce[comando_veloce.index("  timeout -k"):]
    assert "--solo-attivi" not in comando_veloce


class _Cursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.cursor_aperti += 1
        return self

    def __exit__(self, *_args):
        self.conn.cursor_aperti -= 1

    def execute(self, sql, params=()):
        self.conn.queries.append((sql, params))
        if "INSERT INTO ats_jobs" in sql:
            self.conn.chiavi.append(params[:3])
            self.conn.dimensioni_lotti[-1] += 1

    def fetchone(self):
        return (True,)

    def fetchall(self):
        return []


class _Conn:
    def __init__(self):
        self.profondita = 0
        self.dimensioni_lotti = []
        self.savepoint = 0
        self.chiavi = []
        self.queries = []
        self.cursor_aperti = 0

    def cursor(self, **_kwargs):
        return _Cursor(self)

    @contextmanager
    def transaction(self):
        if self.profondita == 0:
            self.dimensioni_lotti.append(0)
        else:
            self.savepoint += 1
        self.profondita += 1
        try:
            yield
        finally:
            self.profondita -= 1


def _job(external_id: str):
    return SimpleNamespace(
        platform_id="greenhouse", slug="acme", external_id=external_id,
        country="IT", location="Milano", city="Milano", title="Engineer",
        url=f"https://example.test/{external_id}", posted_at=None,
        department=None, raw={},
    )


def test_upserts_are_sorted_and_committed_in_batches_of_300(monkeypatch):
    monkeypatch.setattr(runner, "_paese_all_ingresso", lambda job: job.country)
    from nivult.ats import geonames, normalizzazione
    monkeypatch.setattr(geonames, "resolver_globale", lambda: None)
    monkeypatch.setattr(normalizzazione, "geografia_pubblica", lambda *_args: {
        "country": "IT", "city": "Milano", "geo_status": "unresolved",
        "geoname_id": None, "remote_scope": None,
    })
    jobs = [_job(str(i)) for i in range(600, -1, -1)]
    stats = {"offerte": 0, "nuove": 0, "aggiornate": 0}
    conn = _Conn()

    assert runner._scrivi_offerte(conn, jobs, stats) == 0
    assert conn.dimensioni_lotti == [300, 300, 1]
    assert conn.savepoint == 601
    assert conn.chiavi == sorted(conn.chiavi)
    assert len(conn.chiavi) == 601
    assert stats["offerte"] == stats["nuove"] == 601


class _EmptyConn:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def cursor(self, **_kwargs):
        return _Cursor(self)

    def fetchall(self):
        return []


def test_scrape_uses_autocommit_before_network_fetch(monkeypatch):
    conn = _EmptyConn()
    conn.cursor_aperti = 0
    conn.queries = []
    seen = {}

    def connect(_dsn, **kwargs):
        seen.update(kwargs)
        return conn

    monkeypatch.setattr(runner.psycopg, "connect", connect)
    assert runner.scrape("postgresql://test")["aziende"] == 0
    assert seen["autocommit"] is True

