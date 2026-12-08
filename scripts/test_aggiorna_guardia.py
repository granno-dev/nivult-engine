"""La guardia «gia' aggiornato» di nivult.api_clienti.aggiorna.

La rete di sicurezza del pomeriggio (cron 14:30) deve costare secondi
quando la catena esporta && aggiorna ha gia' costruito il db dagli export
di oggi, e deve ricostruire solo quando le sorgenti sono cambiate.
"""
import gzip
import json
import os

import duckdb

from nivult.api_clienti.aggiorna import costruisci

DATA = "2026-12-08"
SUFFISSO = "abcdef123456"


def _scrivi_jsonl_gz(percorso, righe):
    with gzip.open(percorso, "wt", encoding="utf-8") as f:
        for r in righe:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _offerta(i, tech=("Python",)):
    return {
        "id": f"job-{i}", "title": f"Ruolo {i}", "ats": "greenhouse",
        "company_slug": "acme", "company": "Acme", "country": "IT",
        "city": "Milano", "language": "it", "seniority": "2-5",
        "remote": "no", "category": "Engineering",
        "posted_at": "2026-12-08 05:00:00+00:00",
        "technologies": list(tech),
    }


def _azienda(n_jobs, tech=("Python",)):
    return {
        "ats": "greenhouse", "company_slug": "acme", "company": "Acme",
        "country": "IT", "industry": "Tech", "employees": 10,
        "active_jobs": n_jobs,
        "technologies": [{"technology": t, "active_jobs": n_jobs} for t in tech],
    }


def _generazione(cartella, n_offerte, suffisso=SUFFISSO, data=DATA):
    nome_jobs = f"offerte-attive-{data}-{suffisso}.jsonl.gz"
    nome_az = f"aziende-segnali-{data}-{suffisso}.jsonl.gz"
    _scrivi_jsonl_gz(cartella / nome_jobs, [_offerta(i) for i in range(n_offerte)])
    _scrivi_jsonl_gz(cartella / nome_az, [_azienda(n_offerte)])
    manifest = {
        "state": "ready", "date": data, "rows": n_offerte,
        "companies_rows": 1,
        "files": {"jobs": nome_jobs, "companies": nome_az},
    }
    (cartella / "manifest-ultimo.json").write_text(json.dumps(manifest))
    return nome_jobs, nome_az


def _n_offerte_db(db):
    with duckdb.connect(str(db), read_only=True) as con:
        return con.execute("SELECT count(*) FROM offerte").fetchone()[0]


def test_seconda_corsa_salta_la_ricostruzione(tmp_path):
    _generazione(tmp_path, 2)
    db = tmp_path / "api.duckdb"
    prima = costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    assert prima["stato"] == "ok" and prima["offerte"] == 2
    mtime = os.stat(db).st_mtime_ns

    seconda = costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    assert seconda["stato"] == "saltato: db gia' aggiornato a questi export"
    assert os.stat(db).st_mtime_ns == mtime
    assert _n_offerte_db(db) == 2


def test_export_rifatto_fa_ricostruire(tmp_path):
    _generazione(tmp_path, 2)
    db = tmp_path / "api.duckdb"
    costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)

    # l'export viene rilanciato: nuovo suffisso nel nome, una riga in piu'
    _generazione(tmp_path, 3, suffisso="fedcba654321")
    terza = costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    assert terza["stato"] == "ok" and terza["offerte"] == 3
    assert _n_offerte_db(db) == 3


def test_forza_ricostruisce_a_parita_di_export(tmp_path):
    _generazione(tmp_path, 2)
    db = tmp_path / "api.duckdb"
    costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)

    forzata = costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0,
                         forza=True)
    assert forzata["stato"] == "ok"
    assert _n_offerte_db(db) == 2


def test_flusso_giorni_diverso_fa_ricostruire(tmp_path):
    _generazione(tmp_path, 2)
    db = tmp_path / "api.duckdb"
    costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)

    altra = costruisci(str(tmp_path), flusso_giorni=14, db_path=str(db),
                       attesa_minuti=0)
    assert altra["stato"] == "ok"
    assert altra["flusso_giorni"] == 14


def test_senza_export_il_db_precedente_resta(tmp_path):
    _generazione(tmp_path, 2)
    db = tmp_path / "api.duckdb"
    costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)

    for p in tmp_path.glob("*.jsonl.gz"):
        p.unlink()
    (tmp_path / "manifest-ultimo.json").unlink()

    esito = costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    assert esito["stato"] == "export mancanti: conservato il db precedente " \
                             "con le tabelle piene"
    assert _n_offerte_db(db) == 2
