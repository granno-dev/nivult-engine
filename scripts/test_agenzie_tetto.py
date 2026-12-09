"""Tetti e commit per agenzia in agenzie.raccogli: rete e transazioni
devono restare separate, una fonte capricciosa non deve fermare le altre.

Tutto stubbato: niente database di produzione, niente rete.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import psycopg

from nivult.ats import agenzie


class _Risp:
    def __init__(self, status, testo="", headers=None):
        self.status_code = status
        self.text = testo
        self.headers = headers or {}


class _ClientFinto:
    """Sostituto di httpx.Client: risponde dalla tabella `risposte`."""

    def __init__(self, risposte, eventi):
        self.risposte = risposte
        self.eventi = eventi

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get(self, url):
        self.eventi.append(("get", url))
        return self.risposte[url]


class _ConnFinta:
    """Registra cio' che le vere connessioni farebbero: apertura, execute,
    commit (exit senza errore) / rollback (exit con errore)."""

    def __init__(self, db, nome, guasto=False):
        self.db = db
        self.nome = nome
        self.guasto = guasto          # se True, il primo execute esplode
        self.righe = db.righe.get(nome, [])

    def __enter__(self):
        self.db.eventi.append(("apri", self.nome))
        return self

    def __exit__(self, exc_type, *_):
        self.db.eventi.append(("rollback" if exc_type else "commit", self.nome))
        return False

    def execute(self, sql, params=()):
        if self.guasto:
            self.guasto = False       # il server ha chiuso: una volta sola
            raise psycopg.OperationalError("connessione chiusa dal server")
        prima = sql.strip().split()[0].upper()
        self.db.eventi.append(("execute", self.nome, prima, params and params[0]))
        if prima == "SELECT":
            return iter(self.righe)
        return None


class _DBFinto:
    def __init__(self, eventi, righe=None, guasti=()):
        self.eventi = eventi
        self.righe = righe or {}
        self.guasti = set(guasti)     # connessioni guaste al primo execute
        self.conns = []

    def connect(self, _dsn):
        nome = f"c{len(self.conns)}"
        conn = _ConnFinta(self, nome, guasto=nome in self.guasti)
        self.conns.append(conn)
        self.eventi.append(("connect", nome))
        return conn


AGENZIE_FINTE = {
    "alfa": {"nome": "Alfa", "paese": "IT", "sitemaps": ["http://x/sm-alfa.xml"]},
    "beta": {"nome": "Beta", "paese": "IT", "sitemaps": ["http://x/sm-beta.xml"]},
}
SITEMAP = {
    "http://x/sm-alfa.xml": {"http://x/a1", "http://x/a2"},
    "http://x/sm-beta.xml": {"http://x/b1"},
}
JP = {
    "http://x/a1": {"title": "Impiegato", "city": "Roma", "country": "IT"},
    "http://x/a2": {"title": "Operaio", "city": "Bari", "country": "IT"},
    "http://x/b1": {"title": "Tecnico", "city": "Napoli", "country": "IT"},
}


def _attiva(db, monkeypatch, *, risposte, jp, sitemap=None, sleep_nullo=False):
    """Stubba rete e database: raccogli lavora in memoria e registra gli
    eventi in db.eventi."""
    monkeypatch.setattr(agenzie, "psycopg", SimpleNamespace(
        connect=db.connect,
        OperationalError=psycopg.OperationalError,
        types=psycopg.types,
    ))
    monkeypatch.setattr(agenzie, "httpx", SimpleNamespace(
        Client=lambda **_kw: _ClientFinto(risposte, db.eventi),
        HTTPError=Exception,
    ))
    def _sitemap_default(_c, sm):
        db.eventi.append(("sitemap", sm[0]))
        return set(SITEMAP[sm[0]])

    monkeypatch.setattr(agenzie, "_sitemap_urls", sitemap or _sitemap_default)
    monkeypatch.setattr(agenzie, "_estrai_ld", lambda testo: jp.get(testo))
    monkeypatch.setattr(agenzie, "_luogo",
                        lambda j: (j.get("city"), j.get("country")))
    monkeypatch.setattr(agenzie, "_data", lambda _j: None)
    if sleep_nullo:
        monkeypatch.setattr(agenzie, "time", SimpleNamespace(
            monotonic=time.monotonic, sleep=lambda *_a, **_k: None))


def _solo_fake(monkeypatch, agenzie_extra=None):
    monkeypatch.setattr(agenzie, "AGENZIE", dict(AGENZIE_FINTE))
    for slug, cfg in (agenzie_extra or {}).items():
        monkeypatch.setitem(agenzie.AGENZIE, slug, cfg)


def test_commit_alla_fine_di_ogni_agenzia_e_mai_transazione_aperta_durante_la_rete(
        monkeypatch):
    _solo_fake(monkeypatch)
    eventi = []
    db = _DBFinto(eventi)
    _attiva(db, monkeypatch, risposte={u: _Risp(200, u) for u in JP}, jp=JP)

    esito = agenzie.raccogli("fake", None, limite=10, thread=2)

    assert esito["alfa"]["nuove"] == 2 and esito["beta"]["nuove"] == 1
    assert "saltata" not in esito["alfa"] and "saltata" not in esito["beta"]
    # c0 bootstrap, c1/c2 alfa (gia + salva), c3/c4 beta
    assert [c.nome for c in db.conns] == ["c0", "c1", "c2", "c3", "c4"]
    # commit di fine agenzia: quello del salvataggio di alfa arriva DOPO
    # l'ultimo get di alfa...
    i_commit_alfa = eventi.index(("commit", "c2"))
    i_get_alfa = [i for i, e in enumerate(eventi)
                  if e[0] == "get" and e[1].startswith("http://x/a")]
    assert i_commit_alfa > max(i_get_alfa)
    # ...e nel mentre NON si apre nessuna connessione: la transazione non
    # resta mai aperta durante la rete
    assert not any(e[0] == "apri" for e in eventi[min(i_get_alfa):max(i_get_alfa)])
    # alfa committa prima che inizi la sitemap di beta
    i_sitemap_beta = next(i for i, e in enumerate(eventi)
                          if e[0] == "sitemap" and e[1] == "http://x/sm-beta.xml")
    assert i_commit_alfa < i_sitemap_beta
    assert ("commit", "c4") in eventi


def test_tetto_429_salta_l_agenzia_e_le_altre_procedono(monkeypatch):
    _solo_fake(monkeypatch, {"tempesta": {
        "nome": "Tempesta", "paese": "IT",
        "sitemaps": ["http://x/sm-t.xml"], "thread": 1}})
    urls_t = [f"http://x/t{i}" for i in range(5)]
    db = _DBFinto([])
    risposte = {u: _Risp(429) for u in urls_t}
    risposte.update({u: _Risp(200, u) for u in JP})
    _attiva(db, monkeypatch, risposte=risposte, jp=JP, sleep_nullo=True,
            sitemap=lambda _c, sm: set(urls_t) if "sm-t" in sm[0]
            else set(SITEMAP[sm[0]]))

    esito = agenzie.raccogli("fake", None, limite=10, thread=2, max_429=2)

    assert "429" in esito["tempesta"]["saltata"]
    assert esito["alfa"]["nuove"] == 2 and "saltata" not in esito["alfa"]
    assert esito["beta"]["nuove"] == 1 and "saltata" not in esito["beta"]


def test_tetto_tempo_salta_l_agenzia_lenta_e_le_altre_procedono(monkeypatch):
    _solo_fake(monkeypatch, {"lenta": {
        "nome": "Lenta", "paese": "IT",
        "sitemaps": ["http://x/sm-l.xml"], "thread": 1}})
    urls_l = [f"http://x/l{i}" for i in range(3)]
    db = _DBFinto([])

    class _ClientLento(_ClientFinto):
        def get(self, url):
            self.eventi.append(("get", url))
            if url in urls_l:
                time.sleep(0.25)
            return self.risposte[url]

    jp = dict(JP)
    jp.update({u: {"title": f"L{i}", "city": "X", "country": "IT"}
               for i, u in enumerate(urls_l)})
    _attiva(db, monkeypatch,
            risposte={u: _Risp(200, u) for u in list(JP) + urls_l}, jp=jp,
            sitemap=lambda _c, sm: set(urls_l) if "sm-l" in sm[0]
            else set(SITEMAP[sm[0]]))
    monkeypatch.setattr(agenzie, "httpx", SimpleNamespace(
        Client=lambda **_kw: _ClientLento(
            {u: _Risp(200, u) for u in list(JP) + urls_l}, db.eventi),
        HTTPError=Exception,
    ))

    # 0.3s di budget: la prima pagina finisce appena dentro, poi scatta
    esito = agenzie.raccogli("fake", None, limite=10, thread=2,
                             max_minuti=0.3 / 60)

    assert "tetto tempo" in esito["lenta"]["saltata"]
    assert esito["alfa"]["nuove"] == 2 and "saltata" not in esito["alfa"]
    assert esito["beta"]["nuove"] == 1 and "saltata" not in esito["beta"]


def test_connessione_chiusa_riconnette_e_salva_tutto(monkeypatch):
    _solo_fake(monkeypatch)
    # c2 = connessione del salvataggio di alfa: il server la chiude al
    # primo execute -> riconnessione (c3) e ripresa senza perdere nulla
    db = _DBFinto(eventi := [], guasti=["c2"])
    _attiva(db, monkeypatch, risposte={u: _Risp(200, u) for u in JP}, jp=JP)

    esito = agenzie.raccogli("fake", None, limite=10, thread=2)

    assert [c.nome for c in db.conns] == ["c0", "c1", "c2", "c3", "c4", "c5"]
    assert ("rollback", "c2") in eventi and ("commit", "c3") in eventi
    assert esito["alfa"]["nuove"] == 2 and "saltata" not in esito["alfa"]
    assert esito["beta"]["nuove"] == 1 and "saltata" not in esito["beta"]


def test_guasto_imprevisto_a_un_agenzia_non_ferma_le_altre(monkeypatch):
    _solo_fake(monkeypatch, {"rotta": {
        "nome": "Rotta", "paese": "IT", "sitemaps": ["http://x/sm-r.xml"]}})
    db = _DBFinto([])

    class _Guasto(Exception):
        pass

    def sitemap_o_guasto(_c, sm):
        if "sm-r" in sm[0]:
            raise _Guasto("boom")
        return set(SITEMAP[sm[0]])

    _attiva(db, monkeypatch, risposte={u: _Risp(200, u) for u in JP}, jp=JP,
            sitemap=sitemap_o_guasto)

    esito = agenzie.raccogli("fake", None, limite=10, thread=2)

    assert esito["rotta"]["saltata"] == "guasto inatteso"
    assert esito["alfa"]["nuove"] == 2 and esito["beta"]["nuove"] == 1


def test_rinfresca_timestamp_delle_offerte_ancora_in_sitemap(monkeypatch):
    _solo_fake(monkeypatch)
    eventi = []
    db = _DBFinto(eventi)
    # a1 e' gia' nel db: nessun download per lui, solo UPDATE di rinfresco
    db.righe["c1"] = [("http://x/a1",)]
    _attiva(db, monkeypatch, risposte={u: _Risp(200, u) for u in JP}, jp=JP)

    esito = agenzie.raccogli("fake", ["alfa"], limite=10, thread=2)

    assert esito["alfa"]["nuove"] == 1       # solo a2 e' nuova
    update = [e for e in eventi if e[0] == "execute" and e[2] == "UPDATE"]
    assert len(update) == 1 and update[0][3] == "alfa"
