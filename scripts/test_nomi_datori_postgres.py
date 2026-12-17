"""Test su Postgres usa e getta (ATS_TEST_DSN): feed_globale, parita' SQL e
applica+annulla di ripara_nomi_datori.py con hash identici."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import random
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import psycopg
import pytest

from nivult.ats import feed_globale
from nivult.ats.company_names import nome_valido, sql_nome_valido

ROOT = Path(__file__).resolve().parents[1]
DSN = os.environ.get("ATS_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="ATS_TEST_DSN non impostata (Postgres usa e getta)")

SCHEMA_FEED = """
DROP TABLE IF EXISTS ats_jobs, ats_companies, ats_platforms;
CREATE TABLE ats_platforms (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, api_type TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT true, notes TEXT
);
CREATE TABLE ats_companies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    platform_id TEXT NOT NULL REFERENCES ats_platforms(id),
    slug TEXT NOT NULL, company_name TEXT, company_name_source TEXT, country TEXT,
    discovered_from TEXT NOT NULL DEFAULT 'manual',
    UNIQUE (platform_id, slug)
);
CREATE TABLE ats_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    platform_id TEXT NOT NULL REFERENCES ats_platforms(id),
    slug TEXT NOT NULL, external_id TEXT NOT NULL, title TEXT NOT NULL,
    url TEXT NOT NULL, location TEXT, country TEXT, city TEXT,
    posted_at TIMESTAMPTZ, raw JSONB, fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (platform_id, slug, external_id)
);
"""


def _feed_payload(tenant: str, nome: str | None, jid: str) -> dict:
    return {
        "id": jid, "name": f"Engineer {jid}",
        "company": {"identifier": tenant, "name": nome},
        "location": {"country": "de", "city": "Berlin"},
        "releasedDate": "2026-12-17T10:00:00Z",
    }


class _FakeHttp:
    pagine: ClassVar[list[list[dict]]] = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def get(self, url, params=None):
        idx = (params or {}).get("offset", 0) // 100
        contenuto = self.pagine[idx] if idx < len(self.pagine) else []
        return SimpleNamespace(status_code=200, json=lambda: {"content": contenuto})


def test_feed_globale_tenant_esistente_nome_valido(monkeypatch):
    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute(SCHEMA_FEED)
        con.execute("INSERT INTO ats_platforms (id, name, api_type)"
                    " VALUES ('smartrecruiters', 'SmartRecruiters', 'json_get')")
        con.execute(
            "INSERT INTO ats_companies (platform_id, slug, company_name, country, discovered_from)"
            " VALUES ('smartrecruiters', 'boschgroup', 'Bosch Group', 'DE', 'feed'),"
            "        ('smartrecruiters', 'qidco', 'Q129567265', 'DE', 'feed')")
    _FakeHttp.pagine = [[
        _feed_payload("boschgroup", "Bosch Group", "j1"),
        _feed_payload("qidco", "QidCo", "j2"),
        _feed_payload("nuovaco", "NuovaCo", "j3"),
        _feed_payload("smartrecruiters", "SmartRecruiters", "j4"),
        _feed_payload("27partners-1", "Workable", "j5"),
    ]]
    monkeypatch.setattr(feed_globale.httpx, "Client", _FakeHttp)
    stats = feed_globale.smartrecruiters(DSN, paesi={"de"}, pagine_max=1)
    assert stats["lette"] == 5 and stats["nuove"] == 5
    assert stats["tenant_nuovi"] == 3
    with psycopg.connect(DSN) as con:
        nomi = dict(con.execute(
            "SELECT slug, company_name FROM ats_companies WHERE platform_id='smartrecruiters'"
        ).fetchall())
    assert nomi == {
        "boschgroup": "Bosch Group",
        "qidco": "QidCo",
        "nuovaco": "NuovaCo",
        "smartrecruiters": "SmartRecruiters",
        "27partners-1": None,
    }


def test_parita_sql_python_postgres_reale():
    casi = [
        ("Bosch Group", "smartrecruiters", "boschgroup"),
        ("Q129567265", "smartrecruiters", "boschgroup"),
        ("Q42", "workday", "q42"), ("Q42", "workday", "altro"),
        ("iCIMS Careers Portal", "icims", "careers-peraton"),
        ("Career", "ukg", "stu1002stoa/jobboard/x"), ("Career", "greenhouse", "acme"),
        ("Current", "greenhouse", "current81"), ("Current", "ukg", "par1042park/jobboard/x"),
        ("Ashby", "ashby", "ashby"), ("Ashby", "greenhouse", "acme"),
        ("BambooHR", "greenhouse", "bamboohr17"), ("Workable", "workable", "27partners-1"),
        ("UKG", "eightfold", "apply.ukg.com"), ("Teamtailor", "teamtailor", "career"),
        ("Life360", "greenhouse", "life360"), ("bet365", "smartrecruiters", "bet3651"),
        ("Real1884", "workable", "real1884"), ("LRE4762 ApS", None, None),
        ("Avajobboard", "niceboard", "avajobboard"), ("Tbd040918Iac", "smartrecruiters", "tbd040918iac"),
        ("03f11305-5c91-481b-80cb-3440d91858c9", "jsonld", "x"),
        ("x03f11305-5c91-481b-80cb-3440d91858c9", "jsonld", "x"),
        ("https://dev.bg/company/ebrd/", "jsonld", "dev.bg"),
        ("&#67;areer&nbsp;", "icims", "careers-x"), ("&#67;areer&nbsp;", "greenhouse", "career"),
        ("&#x43;areer&#160;", "ukg", "x"), ("&amp;#67;areer", "icims", "careers-x"),
        ("&amp;nbsp;", "icims", "careers-x"), ("&&#74;obs", "icims", "careers-x"),
        ("&Tab;", "icims", "careers-x"), ("&ThickSpace;", "icims", "careers-x"),
        ("carri&egrave;res", "successfactors", "x"), ("jobb&ouml;rse", "workday", "x"),
        ("offres d&#39;emploi", "workday", "x"), ("offres d&rsquo;emploi", "workday", "x"),
        ("&#1571;&#1610; &#1608;&#1592;&#1610;&#1601;&#1577;", "jsonld", "x"),
        ("  Bosch   Group | ", "smartrecruiters", "boschgroup"),
        ("–Bosch–", "smartrecruiters", "boschgroup"), ("\u00a0Bosch\u2003Group\u3000", "workday", "b"),
        ("\x1cBosch\x85Group\x1f", "workday", "b"),
        ("Täglich aktuelle Stellenangebote für die Jobsuche", "successfactors", "www.jobzueri.ch"),
        ("Internationale Einstiegsmöglichkeiten", "successfactors", "jobs.kaufland.com"),
        ("hallokarriere! recruiting ohne bla bla.", "jsonld", "hallokarriere.de"),
        ("HalloKarriere.de", "jsonld", "hallokarriere.de"),
        ("أي وظيفة", "jsonld", "sullamjobs.com"), ("", "icims", "x"), (None, "icims", "x"),
        ("Workday", None, None), ("Workday", "workday", None), ("Workday", "workday", ""),
    ]
    for nome in ("workday", "greenhouse", "lever", "ashby", "personio", "teamtailor",
                 "workable", "recruitee", "rippling", "phenom", "eightfold", "paradox",
                 "pinpoint", "homerun", "smartrecruiters", "hirevue", "icims", "ukg"):
        casi.extend([
            (nome, nome, nome), (nome.title(), nome, nome),
            (nome, nome, f"{nome}17"), (nome, "greenhouse", f"careers-{nome}"),
            (nome.upper(), "workday", "acme.wd1.myworkdayjobs.com"),
            (nome, "greenhouse", f"{nome}-inc"), (nome, nome, f"{nome}-inc"),
            (nome, nome, f"WWW.{nome.upper()}.com/jobs"), (nome, "lever", f" {nome} "),
            (f"{nome.title()} Careers Portal", nome, f"careers-{nome}"),
            (f"{nome.title()} Careers Portal", "greenhouse", "acme"),
        ])
    for titolo in ("Careers Portal", "Jobs Portal", "Candidate Experience Site",
                   "Praca", "Kariera", "Carriere", "Trabajo", "Hiring", "Application", "Apply"):
        casi.extend([(titolo, "icims", "careers-acme"), (titolo, "icims", "careers-icims"),
                     (titolo, "jsonld", "acme.com"), (titolo, None, None),
                     (titolo, "workday", "workday"), (titolo, "cornerstone", "workday")])
    casi.extend([("Q42", None, None), ("Q123", None, None), ("Q1234", None, None),
                 ("Q12345", "icims", "x")])
    rng = random.Random(1217)
    alf = ["a", "Q", "0", "9", " ", "-", "|", "–", "&", ";", "#", "x",
           "&amp;", "&nbsp;", "&#67;", "&#x43;", "&#9;", "&Tab;", "&ouml;", "\u2003", "\xa0"]
    for _ in range(400):
        casi.append(("".join(rng.choice(alf) for _ in range(rng.randint(1, 10))),
                     rng.choice(["icims", "ukg", "greenhouse", None]),
                     rng.choice(["ashby", "acme", "current81", "apply.ukg.com", None])))

    with psycopg.connect(DSN) as con:
        con.execute("CREATE TEMP TABLE _par (v TEXT, p TEXT, s TEXT)")
        con.cursor().executemany("INSERT INTO _par VALUES (%s, %s, %s)", casi)
        righe = con.execute(
            f"SELECT v, p, s, {sql_nome_valido('v', 'p', 's')} FROM _par").fetchall()
        con.rollback()
    # SQL e' un sottoinsieme severo di Python? No: SQL e' sempre PIU' PERMISSIVO.
    # Mai nascondere in SQL un nome che Python accetta.
    nascosti = [(v, p, s_) for v, p, s_, ok in righe if nome_valido(v, p, s_) and not ok]
    assert nascosti == []
    # Dove Python respinge ma SQL accetta e' lecito (entita', spazi Unicode, UUID...):
    # la validazione completa sta in Python, alla scrittura e nell'export.
    piu_larghe = sum(1 for v, p, s_, ok in righe if ok and not nome_valido(v, p, s_))
    assert piu_larghe < len(righe)
    # Sui nomi senza entita' ne' spazi Unicode il caso QID e le liste brevi coincidono.
    for v, p, s_, ok in righe:
        if v in ("Q1234", "Q12345"):
            assert not ok and not nome_valido(v, p, s_)
        if v in ("Q42", "Q123"):
            assert ok and nome_valido(v, p, s_)


def _sha_tabelle(con) -> str:
    h = hashlib.sha256()
    for tab, ordine in (("ats_companies", "platform_id, slug"),
                        ("company_claims", "claim_id"),
                        ("company_domains", "domain")):
        cur = con.execute(f"SELECT * FROM {tab} ORDER BY {ordine}")
        cols = [d.name for d in cur.description]
        h.update(tab.encode() + b"\n" + json.dumps(cols).encode() + b"\n")
        for row in cur:
            h.update(json.dumps(row, default=str, sort_keys=True, ensure_ascii=False).encode() + b"\n")
    return h.hexdigest()


@pytest.mark.skipif(not os.environ.get("NOMI_PROPOSTE_TSV"), reason="NOMI_PROPOSTE_TSV non impostato")
def test_ripara_applica_annulla_hash_identici(tmp_path):
    tsv = os.environ["NOMI_PROPOSTE_TSV"]
    script = ROOT / "scripts" / "migrazioni" / "2026-12-17" / "ripara_nomi_datori.py"
    spec = importlib.util.spec_from_file_location("ripara_pg", script)
    ripara = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ripara)
    proposte = ripara.carica_proposte(tsv)

    with psycopg.connect(DSN, autocommit=True) as con:
        con.execute("""
            DROP TABLE IF EXISTS company_claims, company_domains, ats_jobs, ats_companies, ats_platforms CASCADE;
            CREATE TABLE ats_platforms (id TEXT PRIMARY KEY, name TEXT NOT NULL, api_type TEXT NOT NULL);
            INSERT INTO ats_platforms VALUES ('smartrecruiters', 'SR', 'json_get')
              ON CONFLICT DO NOTHING;
            CREATE TABLE ats_companies (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                platform_id TEXT NOT NULL, slug TEXT NOT NULL, company_name TEXT,
                company_name_source TEXT, site_domain TEXT, site_domain_source TEXT,
                UNIQUE (platform_id, slug)
            );
            CREATE TABLE company_claims (
                claim_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                entity_key TEXT NOT NULL, attribute TEXT NOT NULL, value_text TEXT,
                source TEXT NOT NULL, source_record_id TEXT, status TEXT NOT NULL DEFAULT 'active'
            );
            CREATE TABLE company_domains (
                domain TEXT PRIMARY KEY, company_name TEXT
            );
        """)
        for p in proposte:
            con.execute("INSERT INTO ats_platforms VALUES (%s, %s, 'json_get') ON CONFLICT DO NOTHING",
                        (p["piattaforma"], p["piattaforma"]))
            cid = con.execute(
                "INSERT INTO ats_companies (platform_id, slug, company_name, company_name_source,"
                " site_domain, site_domain_source) VALUES (%s, %s, %s, 'test', %s, 'test')"
                " ON CONFLICT (platform_id, slug) DO UPDATE SET company_name=EXCLUDED.company_name"
                " RETURNING id",
                (p["piattaforma"], p["tenant"], p["nome_attuale"], p["dominio_attuale"]),
            ).fetchone()[0]
            if p["nome_attuale"]:
                con.execute(
                    "INSERT INTO company_claims (entity_key, attribute, value_text, source,"
                    " source_record_id) VALUES (%s, 'trade_name', %s, 'ats', %s)",
                    (f"domain:{p['dominio_attuale'] or 'x'}", p["nome_attuale"], str(cid)))
            if p["dominio_attuale"]:
                con.execute(
                    "INSERT INTO company_domains (domain, company_name) VALUES (%s, %s)"
                    " ON CONFLICT (domain) DO NOTHING",
                    (p["dominio_attuale"], p["nome_attuale"]))
        con.execute("INSERT INTO ats_companies (platform_id, slug, company_name)"
                    " VALUES ('smartrecruiters', 'estraneo', 'Estraneo SRL')")
        hash_prima = _sha_tabelle(con)

    env = {**os.environ, "ATS_DATABASE_URL": DSN, "PYTHONPATH": str(ROOT / "src")}
    dry = subprocess.run(
        [sys.executable, str(script), "--proposte", tsv, "--dry-run"],
        env=env, capture_output=True, text=True, check=True)
    esito_dry = json.loads(dry.stdout)
    assert esito_dry["risultato"] == {"dry_run": True, "scritture_db": 0}

    backup = tmp_path / "backup.jsonl"
    app = subprocess.run(
        [sys.executable, str(script), "--proposte", tsv, "--applica", "--conferma",
         "--backup-file", str(backup)],
        env=env, capture_output=True, text=True, check=True)
    esito_app = json.loads(app.stdout)
    with psycopg.connect(DSN) as con:
        hash_dopo = _sha_tabelle(con)
        con.rollback()
    assert esito_app["risultato"]["aggiornate"] > 0
    assert hash_dopo != hash_prima
    assert esito_app["saltate_needs_manual_decision"] >= 0

    ann_dry = subprocess.run(
        [sys.executable, str(script), "--annulla", "--backup-file", str(backup)],
        env=env, capture_output=True, text=True, check=True)
    assert json.loads(ann_dry.stdout)["dry_run"] is True
    with psycopg.connect(DSN) as con:
        assert _sha_tabelle(con) == hash_dopo
        con.rollback()

    ann = subprocess.run(
        [sys.executable, str(script), "--annulla", "--backup-file", str(backup), "--conferma"],
        env=env, capture_output=True, text=True, check=True)
    esito_ann = json.loads(ann.stdout)
    assert esito_ann["saltate_per_modifiche_successive"] == 0
    with psycopg.connect(DSN) as con:
        hash_finale = _sha_tabelle(con)
        con.rollback()
    assert hash_finale == hash_prima

    out = os.environ.get("NOMI_PROVA_PG_OUT")
    if out:
        Path(out).write_text(json.dumps({
            "sha256_prima": hash_prima, "sha256_dopo_applica": hash_dopo,
            "sha256_dopo_annulla": hash_finale, "dry_run": esito_dry,
            "applica": esito_app, "annulla": esito_ann,
        }, ensure_ascii=False, indent=1))
