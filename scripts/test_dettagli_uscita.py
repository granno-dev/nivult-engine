"""Uscita di applica() quando la coda e' smaltita (17/12/2026).

Diagnosi sul processo vivo: l'unica condizione di uscita era il lotto vuoto,
ma nuove offerte riempiono la coda man mano che la si scandisce; dopo lo
smaltimento il giro riscandiva tutta la coda (~10 min di letture da disco)
per poche decine di righe e non finiva mai. Ora: dopo aver scritto il lotto,
se le righe lette sono meno di quelle richieste la coda e' vuota a quella
lettura -> log finale e uscita.

Senza DB: psycopg.connect e' sostituita con una connessione finta che
restituisce una coda prefissata di lotti; si asserisce su cosa e' stato
scritto, quante letture sono state fatte e quando esce.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from nivult.ats import dettagli


class _Risultato:
    def __init__(self, righe):
        self._righe = righe

    def fetchall(self):
        return self._righe


class _CursoreFinto:
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def executemany(self, sql, valori):
        self._conn.scritti.append(len(valori))


class _ConnFinta:
    """Simula la connessione di applica(): una coda di lotti da restituire."""

    def __init__(self, lotti):
        self._lotti = list(lotti)
        self.limiti_richiesti = []
        self.scritti = []
        self.updates = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        if "geo_admin1" in sql:
            return _Risultato([])
        if "FROM ats_jobs" in sql:
            self.limiti_richiesti.append(params[0])
            return _Risultato(self._lotti.pop(0) if self._lotti else [])
        if "UPDATE ats_jobs" in sql:
            self.updates += 1
            return _Risultato(None)
        raise AssertionError(f"SQL inatteso: {sql[:60]}")

    def cursor(self):
        return _CursoreFinto(self)


def _riga(i):
    # (jid, titolo, raw, citta, paese, seniority, contact_email, grezzo):
    # senza citta'/paese la geo torna subito None, niente GeoNames.
    return (f"id-{i}", "Software Engineer", {}, None, None, None, None, "")


def _installa(monkeypatch, lotti):
    conn = _ConnFinta(lotti)
    monkeypatch.setattr(dettagli.psycopg, "connect", lambda *a, **k: conn)
    return conn


def test_lotto_pieno_continua_e_lotto_vuoto_esce(monkeypatch):
    conn = _installa(monkeypatch, [[_riga(i) for i in range(5)], []])
    st = dettagli.applica("postgresql://finto", limite=100, lotto=5)
    assert conn.limiti_richiesti == [5, 5]   # il giro ripete finche' la coda da'
    assert st["viste"] == 5
    assert sum(conn.scritti) == 5
    assert conn.updates == 1


def test_lotto_parziale_scrive_e_poi_esce(monkeypatch, caplog):
    conn = _installa(monkeypatch, [[_riga(i) for i in range(3)]])
    with caplog.at_level(logging.INFO, logger="nivult.ats.dettagli"):
        st = dettagli.applica("postgresql://finto", limite=100, lotto=5)
    assert conn.limiti_richiesti == [5]      # una sola lettura: poi esce
    assert st["viste"] == 3
    assert sum(conn.scritti) == 3            # il lotto parziale e' stato scritto
    assert conn.updates == 1
    assert any("coda smaltita" in r.getMessage() for r in caplog.records)


def test_lotto_vuoto_esce_subito(monkeypatch):
    conn = _installa(monkeypatch, [[]])
    st = dettagli.applica("postgresql://finto", limite=100, lotto=5)
    assert st["viste"] == 0
    assert conn.scritti == []                # niente da scrivere, nessun update
    assert conn.updates == 0


def test_limite_rispettato(monkeypatch):
    lotti = [[_riga(i) for i in range(150)], [_riga(999)]]
    conn = _installa(monkeypatch, lotti)
    st = dettagli.applica("postgresql://finto", limite=150, lotto=2000)
    assert conn.limiti_richiesti == [150]    # min(lotto, limite - visti)
    assert st["viste"] == 150                # il lotto oltre il limite non si legge
    assert len(lotti[-1]) == 1               # intatto: mai richiesto


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
