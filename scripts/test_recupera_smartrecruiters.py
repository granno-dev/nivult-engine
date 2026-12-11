"""Banco senza DB per scripts/recupera_smartrecruiters.py (demone testi SR).

Copre `pezzi()`/`testo_da()`, la costruzione keyset della SELECT e la
modalita' `--prova` (nessuna scrittura). La regressione del 10/12/2026 era
la SELECT a LIMIT con riscansione di tutto l'arretrato: il banco aggancia il
testo della query (clausola keyset + ORDER BY) cosi' il ritorno al vecchio
piano si vede subito. Il predicato della query deve combaciare testualmente
(col normale) col predicato dell'indice parziale 0132: se il planner non
puo' piu' usare l'indice la lettura rallenta di nuovo. Infine: un
QueryCanceled (statement_timeout) non deve uccidere il demone.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "scripts")
import recupera_smartrecruiters as rs

# ── pezzi(): azienda e id dall'URL jobs.smartrecruiters.com/{Azienda}/{id} ──

@pytest.mark.parametrize("url,slug,atteso", [
    ("https://jobs.smartrecruiters.com/AcmeCorp/1234567890",
     "acmecorp", ("AcmeCorp", "1234567890")),
    ("https://jobs.smartrecruiters.com/Acme-Corp/1234567890?lang=it",
     "acme-corp", ("Acme-Corp", "1234567890")),
    ("https://www.smartrecruiters.com/ACME/0987654321#top",
     "acme", ("ACME", "0987654321")),
    ("https://jobs.smartrecruiters.com/solo-slug", "soloslug", (None, None)),
    (None, "fallback", (None, None)),
    ("https://altro.example/1234567890", "fallback",
     ("fallback", "1234567890")),   # id numerico nudo: ripiego sullo slug
])
def test_pezzi(url, slug, atteso):
    assert rs.pezzi(url, slug) == atteso


def test_pezzi_id_corto_non_valido():
    # meno di 6 cifre: non e' un id SR, niente ripiego
    assert rs.pezzi("https://x.example/12345", "s") == (None, None)


# ── testo_da(): le sezioni del jobAd unite, vuote ignorate ─────────────────

def test_testo_da_unisce_le_sezioni():
    d = {"jobAd": {"sections": {
        "companyDescription": {"text": "  Chi siamo.  "},
        "jobDescription": {"text": "Cosa farai."},
        "additionalInformation": {"text": "Benefit."},
    }}}
    assert rs.testo_da(d) == "Chi siamo.\n\nCosa farai.\n\nBenefit."


def test_testo_da_sezioni_mancanti_o_malformi():
    assert rs.testo_da({}) == ""
    assert rs.testo_da({"jobAd": {}}) == ""
    assert rs.testo_da({"jobAd": {"sections": {
        "jobDescription": {"text": 42},
        "qualifications": {"text": "   "},
    }}}) == ""


# ── la SELECT: keyset, niente riscansione ──────────────────────────────────

def _norm(testo: str) -> str:
    return " ".join(testo.split())


def test_select_e_keyset():
    assert "(created_at, id) <" in rs.SQL
    assert "ORDER BY created_at DESC, id DESC" in rs.SQL
    assert "LIMIT %s" in rs.SQL
    # niente OFFSET: il keyset e' l'unico meccanismo di paginazione
    assert "OFFSET" not in rs.SQL


def test_predicato_query_uguale_a_indice():
    # la query deve implicare ALLA LETTERA il predicato dell'indice parziale
    # (migrations/0132): testo normalizzato identico, cosi' una riscrittura
    # della SELECT che allontani il planner dall'indice si vede subito
    assert _norm(rs.PREDICATO_INDICE) in _norm(rs.SQL)
    migrazione = (Path(__file__).resolve().parents[1] / "migrations"
                  / "0132_ats_sr_corte_idx.sql").read_text()
    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS ats_jobs_sr_corte_idx" \
        in migrazione
    assert _norm(rs.PREDICATO_INDICE) in _norm(migrazione)
    # la soglia e' una sola costante condivisa fra query e commento migrazione
    assert f"< {rs.SOGLIA_TESTO_CORTO}" in rs.SQL
    assert f"< {rs.SOGLIA_TESTO_CORTO}" in migrazione


def test_indice_0129_rimosso_dalla_0133():
    migrazione = (Path(__file__).resolve().parents[1] / "migrations"
                  / "0133_drop_ats_jobs_sr_da_leggere_idx.sql").read_text()
    assert "DROP INDEX CONCURRENTLY IF EXISTS public.ats_jobs_sr_da_leggere_idx" \
        in migrazione


def test_params_keyset_prima_passata_e_successive():
    assert rs.params_keyset(None, 500) == (None, None, None, 500)
    creata, jid = "2026-12-01T00:00:00+00:00", "abcdefab-1234-5678-9abc-def012345678"
    assert rs.params_keyset((creata, jid), 250) == (creata, creata, jid, 250)


# ── --prova: gira il loop principale senza toccare il database ─────────────

class _Cursore:
    def __init__(self, righe):
        self.righe = righe

    def execute(self, *a):
        return self

    def fetchall(self):
        return self.righe


class _Conn:
    def __init__(self, righe):
        self.righe = righe
        self.eseguiti = []

    def execute(self, sql, params=None):
        self.eseguiti.append((sql, params))
        return _Cursore(self.righe)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_prova_non_scrive(monkeypatch, tmp_path, capsys):
    con = _Conn([])   # arretrato vuoto: il loop esce subito
    monkeypatch.setenv("ATS_DATABASE_URL", "postgresql://nivult@127.0.0.1/nivult_ats")
    monkeypatch.setattr(rs.psycopg, "connect", lambda dsn, autocommit=True: con)
    monkeypatch.setattr(sys, "argv", ["recupera_smartrecruiters.py", "--prova",
                                      "--limite", "10"])
    assert rs.main() == 0
    # solo SET + SELECT: nessun UPDATE/INSERT
    assert con.eseguiti and all(
        not s.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE"))
        for s, _ in con.eseguiti)
    assert "niente altro da recuperare" in capsys.readouterr().out


def test_pagina_con_righe_a_quattro_colonne(monkeypatch, capsys):
    # la SELECT keyset restituisce (id, url, slug, created_at): il 18/12/2026
    # il demone moriva perche' il loop spacchettava 3 valori. Una riga con
    # url nullo esercita unpacking + conteggio 'saltate' senza toccare la rete.
    class _ConnPagina:
        def __init__(self, righe):
            self.pagina = [righe, []]
            self.select = 0

        def execute(self, sql, params=None):
            if sql.lstrip().upper().startswith("SELECT"):
                self.select += 1
                return _Cursore(self.pagina[0] if self.select == 1
                                else self.pagina[1])
            return _Cursore([])

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    riga = ("abcdefab-1234-5678-9abc-def012345678", None, None,
            "2026-12-01T00:00:00+00:00")
    con = _ConnPagina([riga])
    monkeypatch.setenv("ATS_DATABASE_URL", "postgresql://nivult@127.0.0.1/nivult_ats")
    monkeypatch.setattr(rs.psycopg, "connect", lambda dsn, autocommit=True: con)
    monkeypatch.setattr(sys, "argv", ["recupera_smartrecruiters.py", "--prova",
                                      "--limite", "5"])
    assert rs.main() == 0
    out = capsys.readouterr().out
    assert "saltate 1" in out
    assert "niente altro da recuperare" in out


def test_timeout_impostati_sulla_connessione(monkeypatch):
    con = _Conn([])
    monkeypatch.setenv("ATS_DATABASE_URL", "postgresql://nivult@127.0.0.1/nivult_ats")
    monkeypatch.setattr(rs.psycopg, "connect", lambda dsn, autocommit=True: con)
    monkeypatch.setattr(sys, "argv", ["recupera_smartrecruiters.py", "--prova"])
    rs.main()
    testo = "\n".join(s for s, _ in con.eseguiti)
    assert f"SET statement_timeout = '{rs.STATEMENT_TIMEOUT}'" in testo
    assert f"SET lock_timeout = '{rs.LOCK_TIMEOUT}'" in testo


# ── QueryCanceled: il demone aspetta e riprova, non muore ──────────────────

class _ConnQueryCanceled:
    """Connection finta: le prime N SELECT vanno in QueryCanceled (lo
    statement_timeout del keyset), poi rispondono con l'arretrato dato.
    I SET passano sempre."""

    def __init__(self, righe, fallimenti: int):
        self.righe = righe
        self.fallimenti = fallimenti
        self.select_eseguite = 0

    def execute(self, sql, params=None):
        if sql.lstrip().upper().startswith("SELECT"):
            self.select_eseguite += 1
            if self.fallimenti > 0:
                self.fallimenti -= 1
                raise rs.psycopg.errors.QueryCanceled(
                    "canceling statement due to statement timeout")
        return _Cursore(self.righe)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


@pytest.mark.parametrize("fallimenti", [1, 3])
def test_query_canceled_attesa_e_riprova(monkeypatch, capsys, fallimenti):
    con = _ConnQueryCanceled([], fallimenti)
    attese = []
    monkeypatch.setenv("ATS_DATABASE_URL", "postgresql://nivult@127.0.0.1/nivult_ats")
    monkeypatch.setattr(rs.psycopg, "connect", lambda dsn, autocommit=True: con)
    monkeypatch.setattr(rs.time, "sleep", lambda s: attese.append(s))
    monkeypatch.setattr(sys, "argv", ["recupera_smartrecruiters.py", "--prova",
                                      "--limite", "10"])
    # non deve morire: dopo gli N fallimenti riprova e trova l'arretrato vuoto
    assert rs.main() == 0
    assert attese == [rs.ATTESA_QUERY_CANCELED] * fallimenti
    assert con.select_eseguite == fallimenti + 1
    assert "QueryCanceled" in capsys.readouterr().out
