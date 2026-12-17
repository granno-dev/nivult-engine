"""scheda_sito: la coda a pagine non si ferma dietro siti bloccati (403) o
transitori (429/5xx/rete) — il difetto che bloccava `dettagli` (lotto fisso
che rigira sulle stesse righe). 403 = «sito bloccato»: marcatore di
controllo, NESSUN altro campo toccato, conteggio in sito_bloccato. Le
transitorie restano NULL ma il cursore scorre oltre: riprovate al giro
successivo, con tetto_tentativi che limita le riprove nello stesso giro."""
import sys
from types import SimpleNamespace

import pytest

from nivult.ats import scheda_sito as ss

NOME = "Piano Software"
TEXTO_BUONO = ("Piano Software builds tools for recruiters. " * 20) + \
    " We are 250 people across Europe."


class FakeConn:
    """Modello minimale del DB: le righe marcate con site_checked_at
    escono dalla coda e la pagina con cursore restituisce solo le righe
    DOPO il cursore keyset (job_count DESC, platform_id, slug)."""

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
        if params and "job_count < %s" in q:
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


class FakeGlm:
    def chat(self, *_a, **_k):
        return '{"employees": 250, "industry": "Software", "evidence": "We are 250 people."}'


def _ambiente(monkeypatch, righe, risposta, *, limite=300, tetto=None):
    """arricchisci() con DB, rete e modello sostituiti; ritorna (conn, stats).
    `risposta` e' una funzione(dominio) -> testo | None; SitoBloccato = 403."""
    conn = FakeConn(righe)
    monkeypatch.setattr(ss, "psycopg", SimpleNamespace(
        connect=lambda *a, **k: conn))
    monkeypatch.setattr(ss, "httpx", SimpleNamespace(Client=lambda *a, **k: object()))
    monkeypatch.setattr(ss, "time", SimpleNamespace(sleep=lambda *_: None))
    monkeypatch.setitem(sys.modules, "nivult.ats.profilo",
                        SimpleNamespace(_glm_flash=lambda: FakeGlm()))
    monkeypatch.setattr(ss, "_testo_azienda",
                        lambda cli, dominio, meta=None: risposta(dominio))
    stats = ss.arricchisci("fake-dsn", limite=limite, tetto_tentativi=tetto)
    return conn, stats


def _bloccato(dominio):
    raise ss.SitoBloccato(f"https://{dominio}")


def _trecento_bloccati_piu_uno():
    righe = [(f"pf{i}", f"sl{i}", 1000 - i, f"bloccato{i}.example.com",
              NOME, "brandfetch") for i in range(300)]
    righe.append(("pbuono", "slbuono", 10, "buono.example.com", NOME,
                  "brandfetch"))
    return righe


def test_300_siti_bloccati_non_fermano_il_301esimo(monkeypatch):
    conn, stats = _ambiente(monkeypatch, _trecento_bloccati_piu_uno(),
                            lambda d: _bloccato(d) if d.startswith("bloccato")
                            else TEXTO_BUONO)
    assert stats["sito_bloccato"] == 300
    # il 301esimo e' stato letto e scritto NELLO STESSO giro
    assert stats["letti"] == 1
    assert stats["esaminate"] == 301
    assert stats["organico"] == 1
    assert any("employees_site" in q for q, _ in conn.sql)


def test_403_marca_solo_il_controllo(monkeypatch):
    righe = [("p1", "sl1", 5, "muro.example.com", NOME, "brandfetch")]
    conn, stats = _ambiente(monkeypatch, righe, _bloccato)
    assert stats["sito_bloccato"] == 1
    assert stats["letti"] == 0
    # marcatore di controllo SI; dominio e ogni altro campo NO
    marcati = [q for q, p in conn.sql if "site_checked_at=now()" in q]
    assert len(marcati) == 1
    assert "site_domain" not in marcati[0]
    assert "employees" not in marcati[0]
    assert not any("site_domain = NULL" in q for q, _ in conn.sql)
    assert not any("employees_site" in q for q, _ in conn.sql)


def test_transitorie_salte_e_la_coda_avanza(monkeypatch):
    # 300 risposte transitorie (None = 429/5xx/rete) NON bloccano il giro:
    # il cursore scorre oltre e il 301esimo viene letto subito
    righe = [(f"pf{i}", f"sl{i}", 1000 - i, f"morto{i}.example.com",
              NOME, "brandfetch") for i in range(300)]
    righe.append(("pbuono", "slbuono", 10, "buono.example.com", NOME,
                  "brandfetch"))
    _conn, stats = _ambiente(monkeypatch, righe,
                             lambda d: None if d.startswith("morto") else TEXTO_BUONO)
    assert stats["errori_rete"] == 300
    assert stats["letti"] == 1
    assert stats["esaminate"] == 301


def test_tetto_tentativi_limite_le_riprove(monkeypatch):
    # senza tetto esplicito il default ferma il giro: 10 transitorie, limite 5
    righe = [(f"pf{i}", f"sl{i}", 100 - i, f"morto{i}.example.com",
              NOME, "brandfetch") for i in range(10)]
    _, stats = _ambiente(monkeypatch, righe, lambda d: None, limite=5)
    assert stats["esaminate"] == 10          # la coda finisce, nessun loop
    assert stats["letti"] == 0
    # tetto esplicito: si esaminano AL MASSIMO tetto candidati
    _, stats = _ambiente(monkeypatch, righe, lambda d: None, limite=5,
                         tetto=7)
    assert stats["esaminate"] == 7
    assert stats["errori_rete"] == 7


def test_pagina_distingue_403_da_429_e_5xx():
    class R:
        def __init__(self, status):
            self.status_code = status
            self.headers = {"content-type": "text/html"}
            self.text = "<html>ok</html>"

    class C:
        def __init__(self, status):
            self.status = status

        def get(self, url):
            return R(self.status)

    with pytest.raises(ss.SitoBloccato):
        ss._pagina(C(403), "https://x.example")                     
    assert ss._pagina(C(429), "https://x.example") is None          
    assert ss._pagina(C(503), "https://x.example") is None          
    assert ss._pagina(C(404), "https://x.example") == ""            
    assert ss._pagina(C(200), "https://x.example") == "<html>ok</html>"
