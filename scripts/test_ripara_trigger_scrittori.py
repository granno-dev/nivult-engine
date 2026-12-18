"""Trigger della 0138 contro ogni scrittore reale di nome/dominio (SQL letto dal codice).

Per ogni scrittore: riga curata col valore pieno, riga curata lapide (NULL) ->
nome/dominio e sorgente conservati; riga NON curata -> lo scrittore scrive come
oggi. Postgres usa-e-getta (NOMI7_PG_DSN)."""
import ast
import importlib
import importlib.util
import os
import sys
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RADICE / "src"))
sys.path.insert(0, str(RADICE / "scripts"))
_spec = importlib.util.spec_from_file_location("trn", RADICE / "scripts" / "test_ripara_nomi_datori.py")
trn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trn)
DSN = os.environ.get("NOMI7_PG_DSN")
R = "ripara:nomi-1217"


def sql_vero(rel: str, ancora: str, quanti: int = 1) -> str:
    """La stringa SQL passata a execute/executemany che contiene `ancora`,
    valutata nel namespace del modulo (anche le f-string)."""
    path = RADICE / rel
    albero = ast.parse(path.read_text(encoding="utf-8"))
    mod = None
    trovati = []
    for n in ast.walk(albero):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr in ("execute", "executemany") and n.args):
            a = n.args[0]
            if isinstance(a, ast.Constant) and isinstance(a.value, str):
                s = a.value
            elif isinstance(a, ast.JoinedStr) and ancora in "".join(
                    x.value for x in a.values if isinstance(x, ast.Constant)):
                if mod is None:
                    nome = rel.removeprefix("src/").removesuffix(".py").replace("/", ".")
                    mod = vars(importlib.import_module(nome))
                s = eval(compile(ast.Expression(a), rel, "eval"), mod)
            else:
                continue
            if ancora in s:
                trovati.append(s)
    assert len(trovati) == quanti and len(set(trovati)) == 1, (rel, ancora, len(trovati))
    return trovati[0]


# (file, ancora, piattaforma, campo, valore scritto, parametri(riga))
AC = [
    ("src/nivult/ats/jsonld.py", "VALUES ('jsonld', %s, %s, %s, 'jsonld'", "jsonld", "company_name", "Scritto",
     lambda r: (r["slug"], "Scritto", "IT", "https://x/jobs", "direct")),
    ("src/nivult/ats/detector.py", "'detector', %s, %s)", "greenhouse", "company_name", "Scritto",
     lambda r: (r["pid"], r["slug"], "Scritto", "IT", None, None)),
    ("src/nivult/ats/radar_indeed.py", "INSERT INTO ats_companies", "greenhouse", "company_name", "Scritto",
     lambda r: (r["pid"], r["slug"], "Scritto", "IT", "indeed", None, None)),
    ("src/nivult/ats/loghi.py", "company_name=coalesce(company_name, %s)", "greenhouse", "company_name", "Scritto",
     lambda r: ("https://l/x.png", "Scritto", r["pid"], r["slug"])),
    ("scripts/battezza_aziende.py", "'dichiarato'", "greenhouse", "company_name", "Scritto",
     lambda r: ("Scritto", r["id"])),
    ("src/nivult/ats/runner.py", "site_domain=COALESCE(site_domain,%s)", "ukg", "company_name", "Scritto",
     lambda r: ("Scritto", "scritto.com", "board", r["pid"], r["slug"])),
    ("src/nivult/ats/runner.py", "site_domain=COALESCE(site_domain,%s)", "ukg", "site_domain", "scritto.com",
     lambda r: ("Scritto", "scritto.com", "board", r["pid"], r["slug"])),
    ("src/nivult/ats/runner.py", "company_name=COALESCE(%s, company_name), company_name_source=%s", "greenhouse", "company_name",
     "Scritto", lambda r: ("Scritto", "raw", r["pid"], r["slug"])),
    ("src/nivult/ats/feed_globale.py", "VALUES ('smartrecruiters', %s, %s, %s, 'feed')", "smartrecruiters",
     "company_name", "Scritto", lambda r: (r["slug"], "Scritto", "IT")),
    ("scripts/caccia_domini.py", "site_domain_livello = %s", "greenhouse", "site_domain", "scritto.com",
     lambda r: ("scritto.com", "caccia", 1, r["id"])),
    ("scripts/fantastic_domini.py", "site_domain_source = 'fantastic.jobs'", "greenhouse", "site_domain",
     "scritto.com", lambda r: ("scritto.com", r["id"])),
    ("src/nivult/ats/domini_datori.py", "site_domain_source = 'vanity'", "greenhouse", "site_domain",
     "scritto.com", lambda r: ("scritto.com", r["pid"], r["slug"])),
    ("src/nivult/ats/domini_datori.py", "site_domain_source = 'brandfetch'", "greenhouse", "site_domain",
     "scritto.com", lambda r: ("scritto.com", r["pid"], r["slug"])),
    ("src/nivult/ats/domini_datori.py", "li_employees = %s", "greenhouse", "site_domain", "scritto.com",
     lambda r: ("scritto.com", 10, "x", r["pid"], r["slug"])),
    ("src/nivult/ats/qualita_golden.py", "site_domain_source=%s WHERE id=%s::uuid", "greenhouse",
     "site_domain", "scritto.com", lambda r: ("scritto.com", "qualita:b", r["id"])),
]

CD = [
    ("src/nivult/ats/detector.py", "'wikidata')", lambda d: (d, "Scritto", "IT", 10)),
    ("src/nivult/ats/detector.py", "'production')", lambda d: (d, "Scritto")),
    ("src/nivult/ats/radar_indeed.py", "INSERT INTO company_domains", lambda d: (d, "Scritto", "IT", "indeed")),
    ("scripts/censimento_workable.py", "'workable_board'", lambda d: (d, "Scritto", "IT")),
    ("src/nivult/ats/aziende_pdl.py", "UPDATE company_domains d SET", lambda d: ()),
]

conn = trn.conn
_STATO = ("SELECT company_name, company_name_source, site_domain, site_domain_source"
          " FROM ats_companies WHERE id = %s::uuid")


def _riga(c, pid, slug, nome, fonte_n, dom, fonte_d):
    i = c.execute("INSERT INTO ats_companies (platform_id, slug, company_name, company_name_source,"
                  " site_domain, site_domain_source) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id::text",
                  (pid, slug, nome, fonte_n, dom, fonte_d)).fetchone()[0]
    return {"id": i, "pid": pid, "slug": slug}


@pytest.mark.parametrize("spec", AC, ids=[f"{a[0].split('/')[-1]}:{a[1][:25]}:{a[3]}" for a in AC])
def test_scrittore_ats_companies(conn, spec):
    rel, ancora, pid, campo, valore, par = spec
    sql = sql_vero(rel, ancora)
    pieno = _riga(conn, pid, "curata-piena", "Curata Spa", R, "curata.it", R)
    lapide = _riga(conn, pid, "curata-lapide", None, R, None, R)
    libera = _riga(conn, pid, "libera", None, "raw", None, None)
    prima = {k: conn.execute(_STATO, (r["id"],)).fetchone() for k, r in
             (("pieno", pieno), ("lapide", lapide))}
    for r in (pieno, lapide, libera):
        conn.execute(sql, par(r))
    for k, r in (("pieno", pieno), ("lapide", lapide)):
        assert conn.execute(_STATO, (r["id"],)).fetchone() == prima[k], (rel, k)
    viva = dict(zip(("company_name", "x", "site_domain", "y"), conn.execute(_STATO, (libera["id"],)).fetchone()))
    assert viva[campo] == valore, (rel, viva)


def test_qualita_golden_683_711(conn):
    """Applica e annulla della correzione A: stesso SQL in due punti; rowcount invariato."""
    sql = sql_vero("src/nivult/ats/qualita_golden.py", "logo_domain=%s WHERE id=%s::uuid", 2)
    pieno = _riga(conn, "greenhouse", "curata", "Curata", R, "curata.it", R)
    libera = _riga(conn, "greenhouse", "libera", None, "raw", "vecchio.it", "x")
    p0 = conn.execute(_STATO, (pieno["id"],)).fetchone()
    for r in (pieno, libera):
        assert conn.execute(sql, ("scritto.com", None, r["id"])).rowcount == 1   # rowcount invariato
    assert conn.execute(_STATO, (pieno["id"],)).fetchone() == p0
    assert conn.execute(_STATO, (libera["id"],)).fetchone()[2] == "scritto.com"


@pytest.mark.parametrize("spec", CD, ids=[f"{a[0].split('/')[-1]}:{a[1][:20]}" for a in CD])
def test_scrittore_company_domains(conn, spec):
    rel, ancora, par = spec
    sql = sql_vero(rel, ancora)
    conn.execute("INSERT INTO company_domains (domain, company_name, company_name_source) VALUES"
                 " ('pieno.it','Curata',%s),('lapide.it',NULL,%s),('libero.it',NULL,NULL)", (R, R))
    conn.execute("INSERT INTO aziende_pdl VALUES ('pieno.it','Scritto','IT'),"
                 "('lapide.it','Scritto','IT'),('libero.it','Scritto','IT')")
    for d in ("pieno.it", "lapide.it", "libero.it"):
        if par(d):
            conn.execute(sql, par(d))
    if not par("x"):
        conn.execute(sql)
    got = {d: (n, s) for d, n, s in conn.execute(
        "SELECT domain, company_name, company_name_source FROM company_domains").fetchall()}
    assert got["pieno.it"] == ("Curata", R) and got["lapide.it"] == (None, R), got
    assert got["libero.it"] == ("Scritto", None), got


def test_upsert_passa_dal_trigger_update(conn):
    """INSERT ... ON CONFLICT DO UPDATE: il ramo UPDATE scatta i trigger BEFORE UPDATE."""
    conn.execute("INSERT INTO company_domains (domain, company_name, company_name_source)"
                 " VALUES ('x.it', NULL, %s)", (R,))
    conn.execute("INSERT INTO company_domains (domain, company_name) VALUES ('x.it', 'Forzato')"
                 " ON CONFLICT (domain) DO UPDATE SET company_name = EXCLUDED.company_name,"
                 " company_name_source = NULL")
    assert conn.execute("SELECT company_name, company_name_source FROM company_domains").fetchone() == (None, R)


def test_sblocco_solo_con_set_local(conn):
    r = _riga(conn, "greenhouse", "s", "Curata", R, None, R)
    with conn.transaction():
        conn.execute("SET LOCAL nivult.ripara_nomi = 'on'")
        conn.execute("UPDATE ats_companies SET company_name='Nuovo' WHERE id=%s", (r["id"],))
    conn.execute("UPDATE ats_companies SET company_name='Crawler' WHERE id=%s", (r["id"],))
    assert conn.execute(_STATO, (r["id"],)).fetchone()[0] == "Nuovo"   # fuori transazione: chiuso
