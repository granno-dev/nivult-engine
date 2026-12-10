"""Le guardie sullo spazio disco di nivult.api_clienti.aggiorna (10/12/2026).

Pre-volo: senza db×1,10 + margine liberi il builder NON parte e il db live
resta. Guardia durante il build: sotto la soglia il .tmp viene cancellato
e il db vivo resta intatto, con lo stesso esito JSON del pre-volo.

Lo spazio e' simulato con monkeypatch di shutil.disk_usage: nessun DB
reale, niente toccato fuori da tmp_path. Il thread della guardia resta
inerte nei test (intervallo lunghissimo): l'abort passa dai controlli
sincroni fra le fasi, che condividono la stessa logica di soglia.
"""
import gzip
import json
import os
from types import SimpleNamespace

import duckdb
import pytest

from nivult.api_clienti import aggiorna
from nivult.api_clienti.aggiorna import SpazioInsufficiente, costruisci, main

DATA = "2026-12-08"
SUFFISSO = "abcdef123456"


def _scrivi_jsonl_gz(percorso, righe):
    with gzip.open(percorso, "wt", encoding="utf-8") as f:
        for r in righe:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _offerta(i):
    return {
        "id": f"job-{i}", "title": f"Ruolo {i}", "ats": "greenhouse",
        "company_slug": "acme", "company": "Acme", "country": "IT",
        "city": "Milano", "language": "it", "seniority": "2-5",
        "remote": "no", "category": "Engineering",
        "posted_at": "2026-12-08 05:00:00+00:00",
        "technologies": ["Python"],
    }


def _azienda(n_jobs):
    return {
        "ats": "greenhouse", "company_slug": "acme", "company": "Acme",
        "country": "IT", "industry": "Tech", "employees": 10,
        "active_jobs": n_jobs,
        "technologies": [{"technology": "Python", "active_jobs": n_jobs}],
    }


def _generazione(cartella, n_offerte, suffisso=SUFFISSO):
    nome_jobs = f"offerte-attive-{DATA}-{suffisso}.jsonl.gz"
    nome_az = f"aziende-segnali-{DATA}-{suffisso}.jsonl.gz"
    _scrivi_jsonl_gz(cartella / nome_jobs, [_offerta(i) for i in range(n_offerte)])
    _scrivi_jsonl_gz(cartella / nome_az, [_azienda(n_offerte)])
    manifest = {
        "state": "ready", "date": DATA, "rows": n_offerte,
        "companies_rows": 1,
        "files": {"jobs": nome_jobs, "companies": nome_az},
    }
    (cartella / "manifest-ultimo.json").write_text(json.dumps(manifest))


def _n_offerte_db(db):
    with duckdb.connect(str(db), read_only=True) as con:
        return con.execute("SELECT count(*) FROM offerte").fetchone()[0]


def _disk_finto(monkeypatch, liberi_gb):
    """shutil.disk_usage mente: `liberi_gb` liberi ovunque (il codice della
    guardia guarda solo .free)."""
    monkeypatch.setattr(
        aggiorna.shutil, "disk_usage",
        lambda p: SimpleNamespace(total=450 * 2**30,
                                  used=(450 - liberi_gb) * 2**30,
                                  free=liberi_gb * 2**30))


@pytest.fixture(autouse=True)
def _guardia_inerte(monkeypatch):
    # il thread della guardia non deve sparare durante i test: i controlli
    # sincroni fra le fasi coprono l'abort con la stessa logica di soglia
    monkeypatch.setenv("AGG_GUARDIA_INTERVALLO_S", "3600")


def test_prevolo_rifiuta_e_conserva_il_db(tmp_path, monkeypatch):
    _generazione(tmp_path, 2)
    db = tmp_path / "api.duckdb"
    costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    mtime = os.stat(db).st_mtime_ns

    # export rifatto: la guardia «gia' aggiornato» non salta il giro
    _generazione(tmp_path, 3, suffisso="fedcba654321")
    richiesto = os.path.getsize(db) / 2**30 * 1.10 + 15
    _disk_finto(monkeypatch, richiesto - 1)

    with pytest.raises(SpazioInsufficiente) as e:
        costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    meta = e.value.meta
    assert meta["stato"] == "spazio insufficiente: conservato il db precedente"
    assert meta["spazio_richiesto_gb"] == round(richiesto, 1)
    assert meta["spazio_libero_gb"] == round(richiesto - 1, 1)
    assert os.stat(db).st_mtime_ns == mtime
    assert _n_offerte_db(db) == 2
    assert not (tmp_path / "api.duckdb.tmp").exists()


def test_prevolo_passa_con_spazio_sufficiente(tmp_path, monkeypatch):
    _generazione(tmp_path, 2)
    db = tmp_path / "api.duckdb"
    _disk_finto(monkeypatch, 500.0)

    meta = costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    assert meta["stato"] == "ok"
    assert _n_offerte_db(db) == 2


def test_abort_durante_il_build_ripulisce_il_tmp(tmp_path, monkeypatch):
    _generazione(tmp_path, 2)
    db = tmp_path / "api.duckdb"
    costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    mtime = os.stat(db).st_mtime_ns
    _generazione(tmp_path, 3, suffisso="fedcba654321")

    # primo colpo di disk_usage = il pre-volo (deve passare); da quello
    # dopo il disco e' «pieno»: la guardia sincrona fra le fasi ferma
    # tutto e ripulisce il .tmp
    chiamate = {"n": 0}

    def finto(p):
        chiamate["n"] += 1
        liberi = 500.0 if chiamate["n"] == 1 else 1.0
        return SimpleNamespace(total=450 * 2**30,
                               used=(450 - liberi) * 2**30,
                               free=liberi * 2**30)

    monkeypatch.setattr(aggiorna.shutil, "disk_usage", finto)
    with pytest.raises(SpazioInsufficiente) as e:
        costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    assert e.value.meta["stato"] == "spazio insufficiente: conservato il db precedente"
    assert e.value.meta["spazio_soglia_abort_gb"] == 8.0
    assert chiamate["n"] > 1            # il pre-volo e' passato, poi lo scatto
    assert not (tmp_path / "api.duckdb.tmp").exists()
    assert os.stat(db).st_mtime_ns == mtime
    assert _n_offerte_db(db) == 2


def test_main_esce_non_zero_e_stampa_l_esito_json(tmp_path, monkeypatch, capsys):
    _generazione(tmp_path, 2)
    db = tmp_path / "api.duckdb"
    costruisci(str(tmp_path), db_path=str(db), attesa_minuti=0)
    _generazione(tmp_path, 3, suffisso="fedcba654321")

    richiesto = os.path.getsize(db) / 2**30 * 1.10 + 15
    _disk_finto(monkeypatch, richiesto - 5)
    monkeypatch.setenv("API_CLIENTI_DB", str(db))

    assert main(["--cartella", str(tmp_path), "--attesa-export", "0"]) == 2
    stampato = json.loads(capsys.readouterr().out)
    assert stampato["stato"] == "spazio insufficiente: conservato il db precedente"
    assert stampato["spazio_richiesto_gb"] == round(richiesto, 1)
    assert _n_offerte_db(db) == 2
