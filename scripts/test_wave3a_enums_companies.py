from contextlib import nullcontext

import pytest

from nivult.ats import source_type
from nivult.ats.aziende_dettagli import SQL_TENANT, dipendenti
from nivult.ats.dichiarati import remoto
from nivult.ats.enums import (
    EMPLOYMENT_TYPES,
    REMOTE_TYPES,
    SENIORITIES,
    SOURCE_TYPES,
    normalizza_employment,
    normalizza_remote,
    normalizza_seniority,
    normalizza_source_type,
)


def test_sql_tenant_usa_il_numero_dichiarato_non_il_conteggio_delle_prove():
    assert "c.employees_self," in SQL_TENANT
    assert "c.employees_self_n" not in SQL_TENANT
    tenant = ("company-id", None, None, 500, None, None, "IT", None)
    assert dipendenti(*tenant[1:6])[0] == 500


@pytest.mark.parametrize(
    ("campi", "atteso"),
    [
        ({}, None),
        ({"remote": None, "hybrid": None}, None),
        ({"remote": "unknown", "hybrid": "unknown"}, None),
        ({"remote": False, "hybrid": False}, "onsite"),
        ({"remote": "false", "hybrid": "FALSE"}, "onsite"),
        ({"remote": False}, "onsite"),
        ({"hybrid": "false"}, "onsite"),
        ({"remote": False, "hybrid": "invalid"}, "onsite"),
        ({"remote": True, "hybrid": False}, "remote"),
        ({"remote": " TRUE "}, "remote"),
        ({"remote": False, "hybrid": True}, "hybrid"),
        ({"remote": True, "hybrid": True}, "hybrid"),
        ({"remote": True, "hybrid": "true"}, "hybrid"),
    ],
)
def test_recruitee_remoto_solo_da_booleani_validi(campi, atteso):
    assert remoto("recruitee", campi) == atteso


@pytest.mark.parametrize(
    ("vocabolario", "atteso"),
    [
        (SENIORITIES, {"intern", "junior", "mid", "senior", "lead", "head"}),
        (REMOTE_TYPES, {"remote", "hybrid", "onsite"}),
        (
            EMPLOYMENT_TYPES,
            {"full_time", "part_time", "contract", "temporary", "internship", "apprenticeship"},
        ),
        (SOURCE_TYPES, {"direct", "aggregator", "staffing", "public_board"}),
    ],
)
def test_vocabolari_chiusi(vocabolario, atteso):
    assert vocabolario == atteso


@pytest.mark.parametrize(
    ("normalizza", "vocabolario"),
    [
        (normalizza_seniority, SENIORITIES),
        (normalizza_remote, REMOTE_TYPES),
        (normalizza_employment, EMPLOYMENT_TYPES),
        (normalizza_source_type, SOURCE_TYPES),
    ],
)
def test_normalizzatori_accettano_i_canonici_e_chiudono_gli_sconosciuti(
    normalizza, vocabolario
):
    for valore in vocabolario:
        assert normalizza(valore) == valore
        assert normalizza(valore.upper()) == valore
    for valore in (None, "", "unknown", 1, True, {"label": "senior"}):
        assert normalizza(valore) is None


@pytest.mark.parametrize(
    ("normalizza", "grezzo", "atteso"),
    [
        (normalizza_seniority, "Entry Level", "junior"),
        (normalizza_seniority, "internship", "intern"),
        (normalizza_remote, "ON-SITE", "onsite"),
        (normalizza_remote, "telecommute", "remote"),
        (normalizza_employment, "FullTime", "full_time"),
        (normalizza_employment, "freelance", "contract"),
        (normalizza_source_type, "PUBLIC-BOARD", "public_board"),
        (normalizza_source_type, "publicboard", "public_board"),
    ],
)
def test_normalizzatori_riconoscono_le_forme_note(normalizza, grezzo, atteso):
    assert normalizza(grezzo) == atteso


class _Risultato:
    def __init__(self, righe):
        self.righe = righe

    def fetchall(self):
        return self.righe


class _ConnessioneLettura:
    def __init__(self, righe):
        self.righe = righe
        self.chiamate = []

    def execute(self, sql, parametri=None):
        self.chiamate.append((sql, parametri))
        if sql.startswith("SET "):
            return _Risultato([])
        return _Risultato(self.righe)


class _Cursore:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def executemany(self, sql, parametri):
        self.conn.scritture.append((sql, list(parametri)))


class _ConnessioneScrittura:
    def __init__(self):
        self.scritture = []

    def transaction(self):
        return nullcontext()

    def cursor(self):
        return _Cursore(self)


def test_batch_aggiorna_solo_valori_diversi(monkeypatch):
    monkeypatch.setattr(source_type, "attendi", lambda conn: None)
    conn = _ConnessioneScrittura()
    source_type._batch(conn, [("direct", "jsonld", "acme")])
    sql, parametri = conn.scritture[0]
    assert "source_type IS DISTINCT FROM %s" in sql
    assert parametri == [("direct", "jsonld", "acme", "direct")]


def test_classifica_base_scrive_anche_direct(monkeypatch):
    monkeypatch.setattr(source_type, "da_blocklist", lambda slug: slug == "board.test")
    scritti = []
    monkeypatch.setattr(source_type, "_batch", lambda conn, righe: scritti.extend(righe))
    conn = _ConnessioneLettura([
        ("greenhouse", "acme"),
        ("francetravail", "offerte"),
        ("agenzie", "agenzia"),
        ("jsonld", "board.test"),
    ])

    stats = source_type.classifica_base(conn)

    assert stats == {"direct": 1, "public_board": 1, "staffing": 1, "aggregator": 1}
    assert ("direct", "greenhouse", "acme") in scritti
    assert len(scritti) == 4


def test_cardinalita_converge_in_entrambe_le_direzioni(monkeypatch):
    monkeypatch.setattr(source_type, "da_blocklist", lambda slug: False)
    scritti = []
    monkeypatch.setattr(source_type, "_batch", lambda conn, righe: scritti.extend(righe))
    conn = _ConnessioneLettura([
        ("da-direct", 10, 5, 0, 0),
        ("da-aggregator", 10, 1, 0, 0),
    ])

    stats = source_type.classifica_cardinalita(conn, solo_recenti=True)

    assert stats == {"aggregator": 1, "direct": 1}
    assert scritti == [
        ("aggregator", "jsonld", "da-direct"),
        ("direct", "jsonld", "da-aggregator"),
    ]
    assert "co.source_type IN ('direct','aggregator')" in source_type._STATS_SQL
    assert "staffing" not in source_type._STATS_SQL
    assert "public_board" not in source_type._STATS_SQL
    assert conn.chiamate[-1][1] == (True,)
