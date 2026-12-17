"""Riparazione nomi 17/12 su Postgres usa-e-getta (NOMI7_PG_DSN) + regola unica in uscita."""
import hashlib
import importlib.util
import json
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from nivult.ats.company_names import nome_sql_permissivo, nome_uscita, nome_valido, sql_nome_valido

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


@pytest.fixture
def conn():
    if not DSN:
        pytest.skip("NOMI7_PG_DSN assente")
    import psycopg
    c = psycopg.connect(DSN, autocommit=True)
    c.execute("DROP TABLE IF EXISTS ats_companies, company_claims, company_domains")
    c.execute("""CREATE TABLE ats_companies(id uuid PRIMARY KEY, platform_id text, slug text,
        company_name text, company_name_source text, site_domain text, site_domain_source text)""")
    c.execute("CREATE TABLE company_claims(claim_id uuid PRIMARY KEY, status text)")
    c.execute("CREATE TABLE company_domains(domain text PRIMARY KEY, company_name text)")
    yield c
    c.close()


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
        c.execute("INSERT INTO ats_companies VALUES (%s,'icims',%s,%s,'raw',%s,'x')",
                  (ids[i], f"t{i}", n, d))
    c.execute("INSERT INTO company_claims VALUES (%s,'active'),(%s,'active'),(%s,'revoked')", cl)
    c.execute("INSERT INTO company_domains VALUES ('vecchio.com','Q12345'),('nuovo.com','Q12345')")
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


def test_ciclo_doppio_e_concorrenza(conn, tmp_path):
    p, meta, ids, cl = _semina(conn, tmp_path)
    with pytest.raises(SystemExit):
        rip.carica_verificato(p, "0" * 64, meta["righe"])        # sha errato: prima del DB
    with pytest.raises(SystemExit):
        rip.carica_verificato(p, meta["sha256"], meta["righe"] + 1)
    righe = rip.carica_verificato(p, meta["sha256"], 4)
    conn.execute("UPDATE ats_companies SET company_name='Jobs X Srl' WHERE id=%s", (ids[2],))  # crawler
    iniziale = _impronta(conn)
    for giro in range(2):
        fatte, st = rip.esegui(conn, righe, verso="applica", scrivi=False)
        assert st["fatte"] == 2 and _impronta(conn) == iniziale             # a secco conta, non scrive
        fatte, st = rip.esegui(conn, righe, verso="applica", scrivi=True)
        assert st["fatte"] == 2 and st["saltate"] == {"ats_companies": 1, "company_claims": 1}
        assert conn.execute("SELECT company_name FROM ats_companies WHERE id=%s", (ids[2],)).fetchone()[0] == "Jobs X Srl"
        assert conn.execute("SELECT company_name FROM company_domains WHERE domain='vecchio.com'").fetchone()[0] is None
        assert conn.execute("SELECT company_name FROM company_domains WHERE domain='nuovo.com'").fetchone()[0] == "Acme"
        assert conn.execute("SELECT status FROM company_claims WHERE claim_id=%s", (cl[3 - 1],)).fetchone()[0] == "revoked"
        r = str(tmp_path / f"registro{giro}.jsonl")
        m = rip._scrivi_con_meta(r, fatte, {})
        reg = rip.carica_verificato(r, m["sha256"], 2)
        _, st = rip.esegui(conn, reg, verso="annulla", scrivi=False)
        assert st["fatte"] == 2
        _, st = rip.esegui(conn, reg, verso="annulla", scrivi=True)
        assert st["fatte"] == 2 and _impronta(conn) == iniziale             # hash identici
        assert conn.execute("SELECT status FROM company_claims WHERE claim_id=%s", (cl[2],)).fetchone()[0] == "revoked"


def test_rowcount_zero_salta_tutta_la_riga(conn, tmp_path):
    p, meta, ids, cl = _semina(conn, tmp_path)
    righe = rip.carica_verificato(p, meta["sha256"], 4)
    conn.execute("UPDATE company_domains SET company_name='Altro' WHERE domain='nuovo.com'")
    fatte, st = rip.esegui(conn, righe[:1], verso="applica", scrivi=True)
    assert st["fatte"] == 0 and st["saltate"] == {"company_domains": 1}
    assert conn.execute("SELECT company_name FROM ats_companies WHERE id=%s", (ids[0],)).fetchone()[0] == "Q12345"
    assert conn.execute("SELECT status FROM company_claims WHERE claim_id=%s", (cl[0],)).fetchone()[0] == "active"
    json.dumps(st)
