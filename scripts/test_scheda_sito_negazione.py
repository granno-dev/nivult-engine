"""scheda_sito: identita' negata vs sito non letto, e l'interruttore che
tiene i valori gia' scritti (regola di casa «non cancellare in massa»).

Casi dell'audit domini 16/12/2026: un candidato la cui identita' e' NEGATA
non deve produrre claim su nessuna fonte, ma azzerare valori gia' scritti
(brandfetch, logo_domain, email-annuncio...) e' un comportamento nuovo:
dietro interruttore SPENTO di default. «Sito non letto» (errore, timeout,
403/429) non e' una negazione e non azzera nulla.
"""
import sys
from types import SimpleNamespace

from nivult.ats import scheda_sito as ss

NOME = "Piano Software"          # _norm -> «piano software», len >= 4
TEXTO_NEGATO = "lorem ipsum dolor sit amet consectetur " * 12   # 600 car., no nome


class FakeConn:
    """Modello minimale del DB: le righe marcate con site_checked_at
    escono dalla coda (la query ha `site_checked_at IS NULL`) e la pagina
    con cursore restituisce solo le righe DOPO il cursore keyset."""

    def __init__(self, righe):
        self.righe = list(righe)
        self.sql = []
        self.marcate = set()
        self.cursore = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, q, params=None):
        self.sql.append((q, params))
        if "site_checked_at=now()" in q and params:
            self.marcate.add(params[-2:])
        if params and "job_count < %s" in q:   # pagina cursore: jc,jc,pid,pid,slug,limite
            self.cursore = (params[0], params[2], params[4])
        return self

    def fetchall(self):
        righe = sorted((r for r in self.righe if r[:2] not in self.marcate),
                       key=lambda r: (-r[2], r[0], r[1]))
        if self.cursore is not None:
            jc, pid, slug = self.cursore
            righe = [r for r in righe
                     if r[2] < jc or (r[2] == jc and (r[0] > pid
                                      or (r[0] == pid and r[1] > slug)))]
        return righe


def _ambiente(monkeypatch, righe, testo, *, opzione):
    """arricchisci() con DB, rete e modello sostituiti; ritorna (conn, stats)."""
    monkeypatch.setattr(ss, "AZZERA_DOMINIO_NEGATO", opzione)
    fake_conn = FakeConn(righe)
    monkeypatch.setattr(ss, "psycopg", SimpleNamespace(
        connect=lambda *a, **k: fake_conn))
    monkeypatch.setattr(ss, "httpx", SimpleNamespace(Client=lambda *a, **k: object()))
    monkeypatch.setattr(ss, "time", SimpleNamespace(sleep=lambda *_: None))
    monkeypatch.setitem(sys.modules, "nivult.ats.profilo",
                        SimpleNamespace(_glm_flash=lambda: None))
    monkeypatch.setattr(ss, "_testo_azienda",
                        lambda cli, dominio, meta=None: testo)
    stats = ss.arricchisci("fake-dsn", limite=10)
    return fake_conn, stats


def _riga(fonte):
    return [("p1", "sl1", 42, "cxense.com", NOME, fonte)]


def _ha_nullato(conn):
    return any("site_domain = NULL" in q for q, _ in conn.sql)


def _ha_marcato(conn):
    return any("site_checked_at=now()" in q for q, _ in conn.sql)


def test_pista_negata_azzerata_invariata(monkeypatch):
    conn, stats = _ambiente(monkeypatch, _riga("pista-fantastic"),
                            TEXTO_NEGATO, opzione=False)
    assert _ha_nullato(conn)
    assert stats.get("pista_sbagliata") == 1


def test_fonte_certa_negata_opzione_spenta_tiene_i_valori(monkeypatch):
    # regola di casa: SENZA l'interruttore il dominio gia' scritto resta,
    # si conta per fonte cosi' si misura il raggio prima di accendere
    conn, stats = _ambiente(monkeypatch, _riga("brandfetch"),
                            TEXTO_NEGATO, opzione=False)
    assert not _ha_nullato(conn)
    assert _ha_marcato(conn)
    assert stats.get("negata_brandfetch") == 1
    conn, stats = _ambiente(monkeypatch, _riga("logo_domain"),
                            TEXTO_NEGATO, opzione=False)
    assert not _ha_nullato(conn)
    assert stats.get("negata_logo_domain") == 1


def test_fonte_certa_negata_opzione_accesa_azzerata(monkeypatch):
    conn, stats = _ambiente(monkeypatch, _riga("brandfetch"),
                            TEXTO_NEGATO, opzione=True)
    assert _ha_nullato(conn)
    assert stats.get("negata_azzerata") == 1


def test_sito_non_letto_non_azzerata_niente(monkeypatch):
    # errore/timeout: None dal trasporto — nessun UPDATE, neanche con
    # l'interruttore acceso: «non letto» non e' una negazione
    for opzione in (False, True):
        conn, stats = _ambiente(monkeypatch, _riga("pista-fantastic"),
                                None, opzione=opzione)
        assert not any(q.lstrip().startswith("UPDATE") for q, _ in conn.sql)
        assert stats.get("errori_rete") == 1


def test_pagina_vuota_o_bloccata_non_e_negazione(monkeypatch):
    # contenuto corto (<300): marcatore di controllo, mai azzeramento
    conn, _ = _ambiente(monkeypatch, _riga("pista-fantastic"),
                        "tiny page", opzione=True)
    assert not _ha_nullato(conn)
    assert _ha_marcato(conn)
