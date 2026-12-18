"""Riparazione nomi 17/12 su Postgres usa-e-getta (NOMI7_PG_DSN) + regola unica in uscita."""
import hashlib
import importlib.util
import json
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from nivult.ats.company_names import (
    nome_sql_permissivo,
    nome_uscita,
    nome_valido,
    sql_nome_valido,
)

_spec = importlib.util.spec_from_file_location("ripara", os.path.join(
    os.path.dirname(__file__), "migrazioni", "2026-12-17", "ripara_nomi_datori.py"))
rip = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rip)
DSN = os.environ.get("NOMI7_PG_DSN")

CASI = [("Portal", "greenhouse", "portalbiotech"), ("Portal", "greenhouse", "acme"),
        ("Pinpoint", "lever", "pinpointpharma"), ("Pinpoint", "lever", "acme"),
        ("Home", None, None), ("Home", "greenhouse", "acme"), ("NA", None, None),
        ("Internal", "icims", "careers-x"), ("Kariera", "smartrecruiters", "kariera"),
        ("Hiring", "ashby", "acme"), ("Smart Jobs", "smartrecruiters", "smartjobs"),
        ("Q12345", None, None), ("Careers", None, None), ("Acme GmbH", "workday", "acme"),
        ("Stellenangebote", "jsonld", "x.de"), ("  Jobs  ", None, None)]


def test_falsi_positivi_d():
    v = {(n, p, s): nome_valido(n, p, s) for n, p, s in CASI}
    assert v[("Portal", "greenhouse", "portalbiotech")] and not v[("Portal", "greenhouse", "acme")]
    assert v[("Pinpoint", "lever", "pinpointpharma")] and not v[("Pinpoint", "lever", "acme")]
    assert v[("Home", None, None)] and v[("NA", None, None)]
    assert not v[("Home", "greenhouse", "acme")] and not v[("Internal", "icims", "careers-x")]
    assert v[("Kariera", "smartrecruiters", "kariera")] and not v[("Hiring", "ashby", "acme")]
    assert v[("Smart Jobs", "smartrecruiters", "smartjobs")]


def test_regola_unica_in_uscita():
    """Export classico e API vivo: nome_uscita sul candidato di COMPANY_SQL.
    Export veloce: candidato scelto con lo specchio del SQL, poi nome_uscita."""
    from nivult.ats.export_fast import _complete_row
    for nome, p, s in CASI:
        riga = [None] * 62
        riga[0], riga[2], riga[3], riga[52], riga[53] = 1, p, s, None, None
        valori, _ = _complete_row(riga, {1: (None, None, None, None, None)},
                                  {(p, s): (nome, None, None)}, {}, {})
        veloce = nome_uscita(valori[4], p, s)
        classico = nome_uscita(nome if nome_sql_permissivo(nome) else None, p, s)
        assert veloce == classico, (nome, p, s)

MIGRAZIONE = Path(__file__).resolve().parents[1] / "migrations" / "0138_ripara_nomi_protezione_undo.sql"
SCHEMA = """
DROP TABLE IF EXISTS ats_companies, company_claims, company_domains, aziende_pdl, migration_undo_log;
CREATE TABLE ats_companies(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), platform_id text, slug text,
    company_name text, company_name_source text, site_domain text, site_domain_source text,
    site_domain_livello int, site_checked_at timestamptz, logo_domain text, logo_url text,
    logo_checked_at timestamptz, li_employees int, li_industry text, li_checked_at timestamptz,
    country text, discovered_from text, sorgente_url text, source_type text DEFAULT 'direct',
    wd_server text, wd_instance text, last_fetch_at timestamptz, UNIQUE (platform_id, slug));
CREATE TABLE company_claims(claim_id uuid PRIMARY KEY, status text);
CREATE TABLE company_domains(domain text PRIMARY KEY, company_name text, country text,
    employees int, source text, status text, checked_at timestamptz);
CREATE TABLE aziende_pdl(dominio text, nome text, paese text);
"""


def applica_migrazione(c):
    with c.transaction():
        c.execute(MIGRAZIONE.read_text(encoding="utf-8"))


@pytest.fixture
def conn():
    if not DSN:
        pytest.skip("NOMI7_PG_DSN assente")
    import psycopg
    c = psycopg.connect(DSN, autocommit=True)
    c.execute(SCHEMA)
    applica_migrazione(c)
    yield c
    c.close()



CASI_CONTESTO = CASI + [
    ("iCIMS Careers Portal", "icims", "careers-bosch"), ("Internal", "icims", "careers-x"),
    ("na", "greenhouse", "acme"), ("internal", None, None), ("Career", "icims", "careers-acme"),
    ("Career", "icims", "career"), ("Workday", "workday", "acme.wd1.myworkdayjobs.com"),
    ("Workday", "workday", "workday.wd5.myworkdayjobs.com"), ("Teamtailor", "teamtailor", "career"),
    ("Portal", "greenhouse", None), ("Portal", "greenhouse", " "), ("Lever", "lever", "lever2"),
    ("Current", "ukg", "acme"), ("Current", "greenhouse", "current"), ("Bosch Group", "icims", "x"),
    ("Careers Portal", "SmartRecruiters", "acme"), ("Hiring", "jsonld", "x.de")]


def test_segnaposto_non_copre_il_nome_successivo():
    from nivult.ats.export_fast import CLEANER_VERSION, _complete_row
    for live, raw, p, s, atteso in [("Internal", "Acme", "icims", "careers-x", "Acme"),
                                    ("na", "Acme", "greenhouse", "acme", "Acme"),
                                    # residuo dichiarato (nomi10): «iCIMS Careers Portal» e'
                                    # un candidato valido senza contesto e copre «Bosch Group»;
                                    # col contesto esce vuoto, mai un nome sbagliato.
                                    ("iCIMS Careers Portal", "Bosch Group", "icims", "careers-bosch", None)]:
        riga = [None] * 62
        riga[0], riga[2], riga[3], riga[52] = 1, p, s, raw
        riga[53:57] = [None] * 4
        riga[57], riga[58], riga[59], riga[60], riga[61] = 1, CLEANER_VERSION, 1, False, 1   # sidecar pulito
        valori, _ = _complete_row(riga, {}, {(p, s): (live, None, None)}, {}, {})
        assert valori[4] == (atteso or live) and nome_uscita(valori[4], p, s) == atteso, (live, raw)
    assert not nome_sql_permissivo("na") and not nome_sql_permissivo("internal")




def test_marcatore_unresolved_solo_su_200(monkeypatch):
    from nivult.ats import runner
    monkeypatch.setattr("nivult.ats.company_names.board_url", lambda p, s: "https://bacheca.example")
    az = {"platform_id": "greenhouse", "slug": "acme", "company_name": None, "company_name_source": None}
    jobs = [SimpleNamespace(raw={})]
    def cliente(stato=None, errore=None):
        def get(url):
            if errore:
                raise errore
            return SimpleNamespace(status_code=stato, text="<html><title></title></html>")
        return SimpleNamespace(get=get)
    for c in (cliente(503), cliente(429), cliente(errore=TimeoutError("t"))):
        assert runner._meta_nome_azienda(dict(az), jobs, c) is None
    assert runner._meta_nome_azienda(dict(az), jobs, cliente(200)) == {
        "company_name": None, "company_name_source": "unresolved"}


def test_piano_toglie_svuotate_col_nome_nel_raw(tmp_path):
    azioni = tmp_path / "a.csv"
    azioni.write_text("account,nome_prima,nome_dopo,dominio_prima,dominio_dopo\n"
                      "jsonld/a.de,Stellenangebote Vertrieb,,,\n"
                      "icims/careers-c4s,Careers C4S,,,\n", encoding="utf-8")
    stato = tmp_path / "s.jsonl"
    stato.write_text("".join(json.dumps({"account": a, "company_id": str(uuid.uuid4()), "company_name": n,
                                         "company_name_source": None, "site_domain": None,
                                         "site_domain_source": None, "claims": [], "company_domains": []}) + "\n"
                             for a, n in [("jsonld/a.de", "Stellenangebote Vertrieb"),
                                          ("icims/careers-c4s", "Careers C4S")]), encoding="utf-8")
    raw = tmp_path / "r.jsonl"
    raw.write_text(json.dumps({"account": "jsonld/a.de", "raw": ["Stellenangebote Vertrieb"]}) + "\n"
                   + json.dumps({"account": "icims/careers-c4s", "raw": [None]}) + "\n", encoding="utf-8")
    piano, scarti = rip.genera_piano(str(azioni), str(stato), str(raw))
    assert [v["account"] for v in piano] == ["icims/careers-c4s"]
    assert scarti == {"jsonld/a.de": "nome_valido_nel_raw"}


def test_candidato_company_sql_uguale_allo_specchio(conn):
    """COMPANY_SQL (co.company_name come candidato) sceglie come nome_sql_permissivo."""
    from nivult.ats.source_type import COMPANY_SQL
    q = ("SELECT " + COMPANY_SQL + " FROM (SELECT %(p)s::text platform_id, %(s)s::text slug,"
         " '{}'::jsonb raw) j, (SELECT %(n)s::text company_name, NULL::text source_type) co")
    for nome, p, s in CASI_CONTESTO + [(" Home ", "icims", "x"), ("N/A", "icims", "x"), ("", "x", "y")]:
        got = conn.execute(q, {"p": p, "s": s, "n": nome}).fetchone()[0]
        assert (got is not None) == nome_sql_permissivo(nome), (nome, p, s)


def test_company_sql_sceglie_il_nome_valido(conn):
    from nivult.ats.source_type import COMPANY_SQL
    q = ("SELECT " + COMPANY_SQL + " FROM (SELECT %(p)s::text platform_id, %(s)s::text slug,"
         " %(raw)s::jsonb raw) j, (SELECT %(n)s::text company_name, NULL::text source_type) co")
    for n, raw, p, s, atteso in [("Internal", "Acme", "icims", "careers-x", "Acme"),
                                 ("Accenture Federal Services", "Accenture", "workday", "afs", "Accenture Federal Services")]:
        got = conn.execute(q, {"p": p, "s": s, "n": n, "raw": json.dumps({"company": {"name": raw}})}).fetchone()[0]
        assert nome_uscita(got, p, s) == atteso, (n, got)



def test_sql_uguale_allo_specchio(conn):
    for nome in [n for n, _, _ in CASI] + ["https://x", "", " ", "Q1234 ", "N/A", "jobboard x"]:
        sql = conn.execute(f"SELECT coalesce({sql_nome_valido('%(n)s::text')}, false)", {"n": nome}).fetchone()[0]
        assert sql == nome_sql_permissivo(nome), nome
    for nome, p, s in CASI:   # col contesto il SQL resta piu' permissivo
        sql = conn.execute("SELECT " + sql_nome_valido("%(n)s::text", "%(p)s::text", "%(s)s::text"),
                           {"n": nome, "p": p, "s": s}).fetchone()[0]
        assert sql or not nome_valido(nome, p, s), (nome, p, s)


def _impronta(c):
    t = [c.execute(f"SELECT * FROM {x} ORDER BY 1").fetchall()
         for x in ("ats_companies", "company_claims", "company_domains")]
    return hashlib.sha256(repr(t).encode()).hexdigest()


def _semina(c, tmp_path):
    ids = [str(uuid.uuid4()) for _ in range(4)]
    cl = [str(uuid.uuid4()) for _ in range(3)]
    for i, (n, d) in enumerate([("Q12345", "vecchio.com"), ("Careers Acme", None),
                                ("Jobs X", None), ("Q99999", None)]):
        c.execute("INSERT INTO ats_companies (id, platform_id, slug, company_name, company_name_source,"
                  " site_domain, site_domain_source) VALUES (%s,'icims',%s,%s,'raw',%s,'x')",
                  (ids[i], f"t{i}", n, d))
    c.execute("INSERT INTO company_claims VALUES (%s,'active'),(%s,'active'),(%s,'revoked')", cl)
    c.execute("INSERT INTO company_domains (domain, company_name) VALUES"
              " ('vecchio.com','Q12345'),('nuovo.com','Q12345')")
    def riga(i, prima, dopo, claim=(), cd=()):
        return {"account": f"icims/t{i}", "company_id": ids[i], "claim_ids": list(claim),
                "company_domains": list(cd),
                "prima": {"company_name": prima[0], "company_name_source": "raw",
                          "site_domain": prima[1], "site_domain_source": "x"},
                "dopo": {"company_name": dopo[0], "company_name_source": rip.SORGENTE,
                         "site_domain": dopo[1], "site_domain_source": rip.SORGENTE}}
    piano = [riga(0, ("Q12345", "vecchio.com"), ("Acme", "nuovo.com"), [cl[0]],
                  [{"domain": "nuovo.com", "prima": "Q12345", "dopo": "Acme"},
                   {"domain": "vecchio.com", "prima": "Q12345", "dopo": None}]),
             riga(1, ("Careers Acme", None), (None, None), [cl[1]]),
             riga(2, ("Jobs X", None), (None, None)),
             riga(3, ("Q99999", None), (None, None), [cl[2]])]   # claim gia' revocato da altri
    p = str(tmp_path / "piano.jsonl")
    meta = rip._scrivi_con_meta(p, piano, {})
    return p, meta, ids, cl


def _main(monkeypatch, *argv):
    monkeypatch.setenv("ATS_DATABASE_URL", DSN)
    return rip.main(list(argv))


def test_rifiuta_senza_migrazione(conn, tmp_path, monkeypatch, capsys):
    p, meta, _ids, _cl = _semina(conn, tmp_path)
    conn.execute("DROP TABLE migration_undo_log")
    assert _main(monkeypatch, "--piano", p, "--sha256", meta["sha256"], "--attese", "4") == 2
    assert "0138" in capsys.readouterr().err


def test_ciclo_applica_annulla_applica(conn, tmp_path, monkeypatch, capsys):
    p, meta, ids, _cl = _semina(conn, tmp_path)
    with pytest.raises(SystemExit):
        rip.carica_verificato(p, "0" * 64, meta["righe"])        # sha errato: prima del DB
    conn.execute("UPDATE ats_companies SET company_name='Jobs X Srl' WHERE id=%s", (ids[2],))  # crawler
    iniziale = _impronta(conn)
    arg = ["--piano", p, "--sha256", meta["sha256"], "--attese", "4"]
    assert _main(monkeypatch, *arg) == 0                       # a secco: conta, non scrive
    st = json.loads(capsys.readouterr().out)
    assert st["fatte"] == 2 and _impronta(conn) == iniziale
    dopo = []
    for _giro in range(2):
        assert _main(monkeypatch, *arg, "--conferma") == 0
        st = json.loads(capsys.readouterr().out)
        assert st["fatte"] == 2 and st["saltate"] == {"ats_companies": 1, "company_claims": 1}, st
        dopo.append(_impronta(conn))
        assert conn.execute("SELECT company_name, company_name_source FROM company_domains"
                            " WHERE domain='vecchio.com'").fetchone() == (None, rip.SORGENTE)
        assert conn.execute("SELECT count(*) FROM migration_undo_log WHERE batch=%s::uuid",
                            (st["batch"],)).fetchone()[0] == 6   # 2 aziende, 2 claim, 2 company_domains
        assert _main(monkeypatch, "--annulla") == 0                   # elenca i batch aperti
        aperti = json.loads(capsys.readouterr().out)["batch_aperti"]
        assert [b["batch"] for b in aperti] == [st["batch"]]
        assert _main(monkeypatch, "--annulla", "--conferma") == 2       # serve --batch
        assert _main(monkeypatch, "--annulla", "--batch", st["batch"]) == 0
        assert json.loads(capsys.readouterr().out)["fatte"] == 2 and dopo[-1] == _impronta(conn)
        assert _main(monkeypatch, "--annulla", "--batch", st["batch"], "--conferma") == 0
        assert json.loads(capsys.readouterr().out)["fatte"] == 2
        assert _impronta(conn) == iniziale                             # hash identici
        assert conn.execute("SELECT count(*) FROM migration_undo_log WHERE rolled_back_at IS NULL"
                            ).fetchone()[0] == 0
    assert dopo[0] == dopo[1]                                          # applica di nuovo: stesso hash


def test_annulla_salta_riga_cambiata_dopo(conn, tmp_path, monkeypatch, capsys):
    p, meta, ids, _cl = _semina(conn, tmp_path)
    assert _main(monkeypatch, "--piano", p, "--sha256", meta["sha256"], "--attese", "4", "--conferma") == 0
    batch = json.loads(capsys.readouterr().out)["batch"]
    with conn.transaction():   # una correzione a mano successiva, sbloccata
        conn.execute("SET LOCAL nivult.ripara_nomi = 'on'")
        conn.execute("UPDATE ats_companies SET company_name='Acme Corretta' WHERE id=%s", (ids[0],))
    assert _main(monkeypatch, "--annulla", "--batch", batch, "--conferma") == 0
    st = json.loads(capsys.readouterr().out)
    assert st["fatte"] == 2 and st["saltate"] == {"ats_companies": 1}, st   # t1, t2 annullate; t0 no
    assert conn.execute("SELECT company_name FROM ats_companies WHERE id=%s", (ids[0],)).fetchone()[0] == "Acme Corretta"
    assert conn.execute("SELECT count(*) FROM migration_undo_log WHERE rolled_back_at IS NULL").fetchone()[0] > 0


def test_lock_tenuto_da_altri_riga_saltata_exit_non_zero(conn, tmp_path, monkeypatch, capsys):
    import psycopg
    p, meta, ids, _cl = _semina(conn, tmp_path)
    altra = psycopg.connect(DSN)
    altra.execute("SELECT 1 FROM ats_companies WHERE id=%s FOR UPDATE", (ids[1],))
    try:
        rc = _main(monkeypatch, "--piano", p, "--sha256", meta["sha256"], "--attese", "4", "--conferma")
    finally:
        altra.rollback()
        altra.close()
    st = json.loads(capsys.readouterr().out)
    assert rc == 1 and st["fatte"] == 2 and st["errori_db"] == {"LockNotAvailable": 1}, st
    # la riga bloccata non ha voce di undo: la transazione e' tutta o niente
    assert conn.execute("SELECT count(*) FROM migration_undo_log WHERE chiave->>'id' = %s",
                        (ids[1],)).fetchone()[0] == 0


def test_rowcount_zero_salta_tutta_la_riga(conn, tmp_path):
    p, meta, ids, cl = _semina(conn, tmp_path)
    righe = rip.carica_verificato(p, meta["sha256"], 4)
    conn.execute("UPDATE company_domains SET company_name='Altro' WHERE domain='nuovo.com'")
    _, st = rip.esegui(conn, righe[:1], verso="applica", scrivi=True, batch=str(uuid.uuid4()))
    assert st["fatte"] == 0 and st["saltate"] == {"company_domains": 1}
    assert conn.execute("SELECT company_name FROM ats_companies WHERE id=%s", (ids[0],)).fetchone()[0] == "Q12345"
    assert conn.execute("SELECT status FROM company_claims WHERE claim_id=%s", (cl[0],)).fetchone()[0] == "active"
    assert conn.execute("SELECT count(*) FROM migration_undo_log").fetchone()[0] == 0


def test_rilascia_toglie_la_marca_anche_sulla_lapide(conn, tmp_path, monkeypatch, capsys):
    p, meta, ids, _cl = _semina(conn, tmp_path)
    assert _main(monkeypatch, "--piano", p, "--sha256", meta["sha256"], "--attese", "4", "--conferma") == 0
    capsys.readouterr()
    conn.execute("UPDATE ats_companies SET company_name='Crawler' WHERE id=%s", (ids[1],))
    assert conn.execute("SELECT company_name FROM ats_companies WHERE id=%s", (ids[1],)).fetchone()[0] is None
    assert _main(monkeypatch, "--rilascia") == 2                              # manca --id
    assert _main(monkeypatch, "--rilascia", "--id", "icims/t1") == 0           # prova: non scrive
    st = json.loads(capsys.readouterr().out)
    assert st["a_secco"] and st["marcata"] and not st["rilasciata"]
    assert conn.execute("SELECT company_name_source FROM ats_companies WHERE id=%s",
                        (ids[1],)).fetchone()[0] == rip.SORGENTE
    assert _main(monkeypatch, "--rilascia", "--id", "icims/t1", "--conferma") == 0
    st = json.loads(capsys.readouterr().out)
    assert st["rilasciata"], st
    fonte = conn.execute("SELECT company_name_source FROM ats_companies WHERE id=%s", (ids[1],)).fetchone()[0]
    assert fonte.startswith("rilasciato:") and not fonte.startswith("ripara:")
    conn.execute("UPDATE ats_companies SET company_name='Crawler' WHERE id=%s", (ids[1],))
    assert conn.execute("SELECT company_name FROM ats_companies WHERE id=%s", (ids[1],)).fetchone()[0] == "Crawler"
    assert conn.execute("SELECT count(*) FROM migration_undo_log WHERE batch=%s::uuid",
                        (st["batch"],)).fetchone()[0] == 1
    # seconda volta: niente marca, niente scrittura
    assert _main(monkeypatch, "--rilascia", "--id", "icims/t1", "--conferma") == 1
    assert json.loads(capsys.readouterr().out)["motivo"] == "nessuna_marca"
