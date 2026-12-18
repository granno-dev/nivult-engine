"""Suite di regressione congelata (giro 4b, 16/12) — SENZA DB.

Due fixture versionate in ``scripts/fixtures/geo/``:

- ``bug_giri_1_4.tsv`` — TUTTI i casi bocciati nei giri 1–4 (dai prompt e dai
  report): localita', feed_paese, feed_stato, paese_db, atteso_paese,
  atteso_stato. Una riga per caso.
- ``corrette_congelate.tsv`` — almeno 400 chiavi pescate dal ricalcolo
  offline fra quelle «invariato» con paese DB = esito e volume alto, piu'
  100 con feed dichiarato (seme fisso 20261216).

Il test ricalcola ``geografia_pubblica`` su ogni riga e confronta con il
valore congelato: QUALUNQUE modifica futura al resolver che cambi un esito
congelato fa fallire la suite. Per aggiornare la congelazione servono una
decisione esplicita e la rigenerazione della fixture, non un allentamento
qui.
"""
from pathlib import Path

import pytest

from nivult.ats.geonames import configura_snapshot
from nivult.ats.normalizzazione import geografia_pubblica

SNAPSHOT_REALE = Path("/opt/nivult/wave3-snapshots/geonames.sqlite3")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "geo"


def _righe(nome: str):
    percorso = FIXTURES / nome
    if not percorso.exists():
        return
    with percorso.open("r", encoding="utf-8") as f:
        intestazione = f.readline().rstrip("\n").split("\t")
        assert intestazione == ["localita", "feed_paese", "feed_stato",
                                "paese_db", "atteso_paese", "atteso_stato"]
        for riga in f:
            parti = riga.rstrip("\n").split("\t")
            if len(parti) == len(intestazione):
                yield dict(zip(intestazione, parti))


def _esito(r):
    raw = {}
    if r["feed_paese"]:
        raw["country"] = r["feed_paese"]
    if r["feed_stato"]:
        raw["state"] = r["feed_stato"]
    db = r["paese_db"] or None
    return geografia_pubblica(r["localita"], db, None, None, raw=raw or None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("r", list(_righe("bug_giri_1_4.tsv")),
                         ids=[r["localita"][:40] for r in _righe("bug_giri_1_4.tsv")])
def test_casi_bocciati_giri_1_4_restan_fermi(r):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _esito(r)
        assert (geo["country"] or "") == r["atteso_paese"], r
        assert (geo["state"] or "") == r["atteso_stato"], r
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_fixture_bug_giri_1_4_dimensione_minima():
    assert len(list(_righe("bug_giri_1_4.tsv"))) >= 100


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
@pytest.mark.parametrize("r", list(_righe("corrette_congelate.tsv")),
                         ids=[f"{i}" for i, _ in enumerate(_righe("corrette_congelate.tsv"))])
def test_esiti_corretti_congelati(r):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = _esito(r)
        assert (geo["country"] or "") == r["atteso_paese"], r
        assert (geo["state"] or "") == r["atteso_stato"], r
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames di produzione assente")
def test_fixture_corrette_congelate_dimensione_e_feed():
    if not (FIXTURES / "corrette_congelate.tsv").exists():
        pytest.skip("fixture corrette_congelate.tsv non ancora generata")
    righe = list(_righe("corrette_congelate.tsv"))
    assert len(righe) >= 500
    con_feed = [r for r in righe if r["feed_paese"]]
    assert len(con_feed) >= 100
