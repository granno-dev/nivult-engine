"""Test su Postgres usa e getta (ATS_TEST_DSN): feed_globale, parita' SQL e
applica+annulla di ripara_nomi_datori.py con hash identici."""
from __future__ import annotations

import hashlib
import json
import os
import random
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
