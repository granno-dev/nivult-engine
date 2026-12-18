"""Modalita' `--grandi-a-lotti` di ripara_nomi_datori su Postgres usa-e-getta (NOMI7_PG_DSN).

I trigger sono quelli veri: le funzioni si leggono da migrations/0117 (stesso
testo che gira in produzione), i trigger ripetono `pg_get_triggerdef` letto in
sola lettura il 18/12/2026. ats_jobs ha solo le colonne che i trigger nominano."""
import importlib.util
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RADICE / "src"))
_spec = importlib.util.spec_from_file_location("trn", RADICE / "scripts" / "test_ripara_nomi_datori.py")
trn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trn)
rip = trn.rip
DSN = os.environ.get("NOMI7_PG_DSN")
M117 = (RADICE / "migrations" / "0117_ats_runtime_consolidation.sql").read_text(encoding="utf-8")
FUNZIONI = ["ats_content_updated_job", "ats_tocca_azienda_collegata", "ats_jobs_search_raw",
            "ats_jobs_search_enqueue_job", "ats_jobs_search_cambia", "ats_jobs_search_azienda"]
COLONNE = ["platform_id", "slug", "external_id", "title", "url", "location", "country", "city", "department", "expired_at", "salary_currency", "salary_period", "seniority", "remote", "lang", "contact_email", "languages_required", "orario", "durata", "salary_da", "employment_type", "duplicate_key", "skills"]
TRIGGER = """
CREATE TRIGGER trg_zz_content_updated BEFORE INSERT OR UPDATE OF platform_id, slug, external_id, title, url,
  location, country, city, posted_at, department, raw, expired_at, salary_min, salary_max, salary_currency,
  employment_type, duplicate_key, salary_period, seniority, remote, skills, lang, contact_email,
  languages_required, orario, durata, salary_da, posted_at_estimated, created_at
  ON ats_jobs FOR EACH ROW EXECUTE FUNCTION ats_content_updated_job();
CREATE TRIGGER trg_opensearch_jobs AFTER INSERT OR DELETE OR UPDATE ON ats_jobs
  FOR EACH ROW EXECUTE FUNCTION ats_jobs_search_cambia();
CREATE TRIGGER trg_delta_azienda_update AFTER UPDATE OF company_name, site_domain, source_type ON ats_companies
  FOR EACH ROW WHEN (new.company_name IS DISTINCT FROM old.company_name
     OR new.site_domain IS DISTINCT FROM old.site_domain
     OR new.source_type::text IS DISTINCT FROM old.source_type::text)
  EXECUTE FUNCTION ats_tocca_azienda_collegata();
CREATE TRIGGER trg_opensearch_azienda_update AFTER UPDATE OF company_name, site_domain, source_type ON ats_companies
  FOR EACH ROW WHEN (new.company_name IS DISTINCT FROM old.company_name
     OR new.site_domain IS DISTINCT FROM old.site_domain
     OR new.source_type::text IS DISTINCT FROM old.source_type::text)
  EXECUTE FUNCTION ats_jobs_search_azienda();
"""
VECCHIO = "2020-01-01 00:00:00+00"


def _funzione(nome: str) -> str:
    m = re.search(r"CREATE OR REPLACE FUNCTION " + nome + r"\(.*?\n(?:\$f\$ LANGUAGE plpgsql|\$\$);",
                  M117, re.DOTALL)
    assert m, nome
    return m.group(0)


@pytest.fixture
def db():
    if not DSN:
        pytest.skip("NOMI7_PG_DSN assente")
    import psycopg
    c = psycopg.connect(DSN, autocommit=True)
    c.execute("DROP TABLE IF EXISTS ats_jobs, ats_jobs_search_outbox CASCADE")
    c.execute(trn.SCHEMA)
    trn.applica_migrazione(c)
    cols = "".join(f", {k} text" for k in COLONNE if k not in ("expired_at", "skills", "slug"))
    c.execute("CREATE TABLE ats_jobs (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), platform_id text,"
              " slug text, external_id text, raw jsonb DEFAULT '{}', expired_at timestamptz, skills text,"
              " posted_at timestamptz, salary_min numeric, salary_max numeric, posted_at_estimated boolean,"
              " created_at timestamptz DEFAULT now(), content_updated_at timestamptz DEFAULT now()"
              + cols.replace(", platform_id text", "").replace(", external_id text", "")
              + ", UNIQUE (platform_id, slug, external_id))")
    c.execute("""CREATE TABLE ats_jobs_search_outbox (job_id uuid PRIMARY KEY, op text NOT NULL CHECK (op IN ('upsert','delete')),
    queued_at timestamptz NOT NULL DEFAULT now());""")
    for f in FUNZIONI:
        c.execute(_funzione(f))
    c.execute(TRIGGER)
    yield c
    c.close()


def _tenant(c, slug: str, n: int, scadute: int = 0, extra_slug_azienda=True):
    cid = str(uuid.uuid4())
    c.execute("INSERT INTO ats_companies (id, platform_id, slug, company_name, company_name_source)"
              " VALUES (%s,'icims',%s,%s,'raw')", (cid, slug, "Vecchio " + slug))
    for i in range(n):
        c.execute("INSERT INTO ats_jobs (platform_id, slug, external_id, title, expired_at, content_updated_at)"
                  " VALUES ('icims',%s,%s,%s,%s,%s)",
                  (slug, f"j{i:04d}", f"t{i}", "2020-02-01" if i < scadute else None, VECCHIO))
    c.execute("TRUNCATE ats_jobs_search_outbox")      # gli INSERT dei trigger non c'entrano con la prova
    return cid


def _riga(cid: str, slug: str) -> dict:
    return {"account": f"icims/{slug}", "company_id": cid, "claim_ids": [], "company_domains": [],
            "prima": {"company_name": "Vecchio " + slug, "company_name_source": "raw",
                      "site_domain": None, "site_domain_source": None},
            "dopo": {"company_name": "Nuovo " + slug, "company_name_source": rip.SORGENTE,
                     "site_domain": None, "site_domain_source": None}}


def _azzera(c):
    c.execute("UPDATE ats_jobs SET content_updated_at = %s", (VECCHIO,))
    c.execute("TRUNCATE ats_jobs_search_outbox")


def _effetto(c, slug: str):
    toccate = c.execute("SELECT count(*) FROM ats_jobs WHERE slug=%s AND content_updated_at > %s",
                        (slug, VECCHIO)).fetchone()[0]
    attive = {r[0] for r in c.execute("SELECT id FROM ats_jobs WHERE slug=%s AND expired_at IS NULL", (slug,))}
    coda = {r[0] for r in c.execute("SELECT job_id FROM ats_jobs_search_outbox")}
    ops = {r[0] for r in c.execute("SELECT op FROM ats_jobs_search_outbox")}
    return toccate, attive, coda, ops


def _applica(c, righe, **kw):
    return rip.esegui(c, righe, verso="applica", scrivi=True, batch=str(uuid.uuid4()),
                      piano_sha="s" * 64, **kw)


def test_effetto_identico_alla_cascata_normale(db):
    a = _tenant(db, "norm", 23, scadute=5)
    b = _tenant(db, "big", 23, scadute=5)
    _tenant(db, "altro", 7)
    _, st = _applica(db, [_riga(a, "norm")])
    assert st["fatte"] == 1 and st["grandi"] == 0
    norm = _effetto(db, "norm")
    _azzera(db)
    _, st = _applica(db, [_riga(b, "big")], grandi_soglia=10, lotto=4)
    assert st["fatte"] == 1 and st["grandi"] == 1 and st["righe_propagate"] == 23
    assert st["propagazioni_incomplete"] == 0 and rip.codice_uscita(st) == 0
    big = _effetto(db, "big")
    assert norm[0] == big[0] == 23                      # anche le scadute (come il trigger originale)
    assert len(norm[1]) == len(big[1]) == 18 and norm[2] == norm[1] and big[2] == big[1]
    assert norm[3] == big[3] == {"upsert"}
    assert db.execute("SELECT count(*) FROM ats_jobs WHERE slug='altro' AND content_updated_at > %s",
                      (VECCHIO,)).fetchone()[0] == 0
    assert db.execute("SELECT company_name FROM ats_companies WHERE slug='big'").fetchone()[0] == "Nuovo big"
    m = db.execute("SELECT dopo FROM migration_undo_log WHERE tabella='ats_jobs_propagazione'").fetchone()[0]
    assert m["stato"] == "completa" and m["fatti"] == 23 and m["totale"] == 23


def test_il_nome_si_scrive_senza_cascata_nella_transazione(db):
    """Nella transazione dell'account la cascata e' spenta: senza lotti, offerte e outbox restano intatti."""
    b = _tenant(db, "big", 12)
    import psycopg
    with psycopg.connect(DSN, autocommit=True) as c2, c2.transaction():
        c2.execute("SET LOCAL nivult.ripara_nomi='on'")
        c2.execute("SET LOCAL nivult.skip_content_updated='on'")
        c2.execute("UPDATE ats_companies SET company_name='Z', company_name_source=%s WHERE id=%s",
                   (rip.SORGENTE, b))
    assert _effetto(db, "big")[0] == 0 and not _effetto(db, "big")[2]


def test_interruzione_fra_due_lotti_e_ripresa(db, monkeypatch, capsys):
    import functools
    b = _tenant(db, "big", 23, scadute=5)
    monkeypatch.setattr(rip, "propaga", functools.partial(rip.propaga, max_lotti=2))
    _, st = _applica(db, [_riga(b, "big")], grandi_soglia=10, lotto=4)
    assert st["propagazioni_incomplete"] == 1 and rip.codice_uscita(st) == 1
    pend = rip.propagazioni_pendenti(db)
    assert len(pend) == 1 and pend[0]["fatti"] == 8 and pend[0]["cursore"] == "j0007"
    assert db.execute("SELECT count(*) FROM ats_jobs WHERE content_updated_at > %s", (VECCHIO,)).fetchone()[0] == 8
    assert db.execute("SELECT company_name FROM ats_companies WHERE slug='big'").fetchone()[0] == "Nuovo big"
    monkeypatch.undo()
    monkeypatch.setenv("ATS_DATABASE_URL", DSN)
    assert rip.main(["--riprendi-propagazione"]) == 0                    # a secco: elenca e basta
    assert json.loads(capsys.readouterr().out)["pendenti"][0]["fatti"] == 8
    assert db.execute("SELECT count(*) FROM ats_jobs WHERE content_updated_at > %s", (VECCHIO,)).fetchone()[0] == 8
    assert rip.main(["--riprendi-propagazione", "--conferma", "--lotto", "4"]) == 0
    assert json.loads(capsys.readouterr().out)["righe"] == 15
    toccate, attive, coda, _ = _effetto(db, "big")
    assert toccate == 23 and coda == attive and len(attive) == 18
    assert rip.propagazioni_pendenti(db) == []
    assert rip.main(["--riprendi-propagazione", "--conferma"]) == 0      # secondo giro: niente da fare
    assert json.loads(capsys.readouterr().out)["righe"] == 0


def test_lock_tenuto_da_un_crawler_lascia_il_cursore_e_riprende(db, monkeypatch):
    import psycopg
    b = _tenant(db, "big", 12)
    crawler = psycopg.connect(DSN, autocommit=False)
    crawler.execute("SELECT id FROM ats_jobs WHERE slug='big' AND external_id='j0006' FOR UPDATE")
    monkeypatch.setattr(time, "sleep", lambda s: None)
    try:
        _, st = _applica(db, [_riga(b, "big")], grandi_soglia=5, lotto=4)
        assert st["propagazioni_incomplete"] == 1
        assert rip.propagazioni_pendenti(db)[0]["cursore"] == "j0003"      # il primo lotto e' dentro
    finally:
        crawler.rollback()
        crawler.close()
    monkeypatch.undo()
    r = rip.riprendi(db, scrivi=True, lotto=4)
    assert r["incomplete"] == 0 and _effetto(db, "big")[0] == 12


def test_annulla_su_account_grande(db):
    b = _tenant(db, "big", 14, scadute=3)
    batch = str(uuid.uuid4())
    rip.esegui(db, [_riga(b, "big")], verso="applica", scrivi=True, batch=batch, piano_sha="s" * 64,
               grandi_soglia=5, lotto=5)
    _azzera(db)
    righe = rip.righe_da_undo(db, batch)
    assert len(righe) == 1 and righe[0]["grande"]["slug"] == "big"
    _, st = rip.esegui(db, righe, verso="annulla", scrivi=True, batch=batch, lotto=5)
    assert st["fatte"] == 1 and st["grandi"] == 1 and st["righe_propagate"] == 14
    assert db.execute("SELECT company_name FROM ats_companies WHERE slug='big'").fetchone()[0] == "Vecchio big"
    toccate, attive, coda, _ = _effetto(db, "big")
    assert toccate == 14 and coda == attive and len(attive) == 11
    assert rip.propagazioni_pendenti(db) == [] and rip.batch_aperti(db) == []
    stati = [r[0] for r in db.execute("SELECT dopo->>'stato' FROM migration_undo_log"
                                      " WHERE tabella='ats_jobs_propagazione' ORDER BY id")]
    assert stati == ["completa", "completa"]


def test_annulla_con_propagazione_applica_incompleta(db, monkeypatch):
    import functools
    b = _tenant(db, "big", 14)
    batch = str(uuid.uuid4())
    monkeypatch.setattr(rip, "propaga", functools.partial(rip.propaga, max_lotti=1))
    rip.esegui(db, [_riga(b, "big")], verso="applica", scrivi=True, batch=batch, piano_sha="s" * 64,
               grandi_soglia=5, lotto=5)
    monkeypatch.undo()
    assert len(rip.propagazioni_pendenti(db)) == 1
    _azzera(db)
    _, st = rip.esegui(db, rip.righe_da_undo(db, batch), verso="annulla", scrivi=True, batch=batch, lotto=5)
    assert st["fatte"] == 1 and st["propagazioni_incomplete"] == 0 and rip.propagazioni_pendenti(db) == []
    assert _effetto(db, "big")[0] == 14
    assert [r[0] for r in db.execute("SELECT dopo->>'stato' FROM migration_undo_log"
                                     " WHERE tabella='ats_jobs_propagazione' ORDER BY id")] == ["sostituita", "completa"]


def test_account_piccolo_invariato_con_la_modalita_attiva(db):
    a = _tenant(db, "piccolo", 6, scadute=1)
    _, st = _applica(db, [_riga(a, "piccolo")], grandi_soglia=100)
    assert st["fatte"] == 1 and st["grandi"] == 0
    assert db.execute("SELECT count(*) FROM migration_undo_log WHERE tabella='ats_jobs_propagazione'"
                      ).fetchone()[0] == 0
    toccate, attive, coda, _ = _effetto(db, "piccolo")
    assert toccate == 6 and coda == attive and len(attive) == 5          # cascata dei trigger, come oggi
    assert db.execute("SELECT count(*) FROM migration_undo_log").fetchone()[0] == 1


def test_a_secco_non_scrive_niente(db):
    b = _tenant(db, "big", 12)
    _, st = rip.esegui(db, [_riga(b, "big")], verso="applica", scrivi=False, grandi_soglia=5)
    assert st["fatte"] == 1 and st["grandi"] == 1
    assert db.execute("SELECT count(*) FROM migration_undo_log").fetchone()[0] == 0
    assert db.execute("SELECT company_name FROM ats_companies WHERE slug='big'").fetchone()[0] == "Vecchio big"
