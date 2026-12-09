"""Banco senza DB del blocco qualità Golden (qualita_golden).

Copre: neutralità a interruttore spento (overlay vuoto → risoluzione
identica), la denylist A su grafo sintetico, la regola C (scheda GLEIF
vecchia → solo lei:) con la risoluzione vera, le regole B (candidati,
seconda evidenza, filtri di sicurezza) e la guardia dei report
(rifiuto senza prova completa/recente/invarianti-zero).
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from nivult.ats import qualita_golden as qg
from nivult.ats.company_resolution import (
    Subject,
    resolve_subjects,
    subjects_from_ats_rows,
)

# ── grafo sintetico ─────────────────────────────────────────────────

def grafo_sintetico():
    """Due tenant direct sullo stesso dominio piattaforma, un tenant con
    dominio vero, una scheda gleif vecchia in conflitto col registry
    nazionale del suo tenant."""
    ats = [
        # id, platform, slug, site_domain, logo_domain, lei, linkedin, stype
        ("t1", "zohorecruit", "acme", "zohorecruit.com", None, None, None, "direct"),
        ("t2", "zohorecruit", "beta", "zohorecruit.com", None, None, None, "direct"),
        ("t3", "workday", "realco", "realco.com", None, None, None, "direct"),
        ("t4", "personio", "navax", "navax.jobs.personio.com", None, None,
         None, "direct"),
    ]
    domini = [("d1", "realco.com", None)]
    registro = [
        # company_id, fonte, country, registro_id, website, evidence
        ("t4", "finapu", "AT", "123456F", None, None),
        ("t4", "gleif", "AT", "529900ABCDEFGH1234", None, None),  # vecchia
    ]
    bilanci = []
    return {"ats": ats, "domini": domini, "registro": registro,
            "bilanci": bilanci}


def test_overlay_vuoto_neutralita():
    """Interruttore spento: la risoluzione del grafo non modificato è
    IDENTICA a quella del grafo copiato dall'overlay con denylist vuota."""
    righe = grafo_sintetico()
    lookup = {}
    prima = qg.risolvi_globale(righe, lookup)
    dopo = qg.risolvi_globale(qg.overlay_denylist(righe, lookup, {}), {})
    assert [(e.golden_id, e.canonical_key, e.status, e.entity_kind)
            for e in prima.entities] == [
        (e.golden_id, e.canonical_key, e.status, e.entity_kind)
        for e in dopo.entities]


def test_denylist_spezza_la_fusione():
    righe = grafo_sintetico()
    lookup = {}
    prima = qg.risolvi_globale(righe, lookup)
    fusi = [e for e in prima.entities if len(e.subject_keys) > 1]
    assert any("tenant:zohorecruit:acme" in s or "tenant:zohorecruit:beta" in s
               for e in fusi for s in e.subject_keys)

    dopo = qg.risolvi_globale(
        qg.overlay_denylist(righe, lookup, {"zohorecruit.com": "test"}), {})
    gp = qg.golden_per_tenant(dopo)
    assert gp["t1"] != gp["t2"], "i tenant negati non devono più fondersi"
    per_t = {m.ats_company_id: e for e in dopo.entities
             for m in dopo.members
             if m.ats_company_id and m.golden_id == e.golden_id}
    assert per_t["t1"].entity_kind == "unresolved"
    assert per_t["t3"].entity_kind == "company"
    # i tenant non negati sono identici al prima
    gp_prima = qg.golden_per_tenant(prima)
    assert gp["t3"] == gp_prima["t3"]


def test_denylist_domini_oggi_acettati():
    """Ogni dominio della denylist CERTA deve oggi PASSARE il guard
    (altrimenti la denylist sarebbe inerte e i merge non esisterebbero)."""
    from nivult.ats.company_resolution import domain_key
    for dominio in qg.DENYLIST_PIATTAFORME:
        chiave, _ = domain_key(dominio)
        assert chiave is not None, f"{dominio} già respinto dal guard"


# ── C: scheda GLEIF vecchia → solo lei: ─────────────────────────────

def soggetti_schede_gleif():
    """Il tenant con la scheda finapu E la scheda gleif vecchia: il
    disegno vecchio le mette ENTRAMBE fra le registry tuples del tenant
    (specchio di company_outcore._resolution) → due id AT → quarantena."""
    tenant = subjects_from_ats_rows([{
        "platform_id": "personio", "slug": "navax",
        "company_id": "t4", "site_domain": "navax.jobs.personio.com",
    }])[0]
    return [Subject(
        subject_key=tenant.subject_key, domain=tenant.domain,
        registries=(("AT", "123456F"), ("AT", "529900ABCDEFGH1234")),
        member_key=tenant.member_key, ats_company_id=tenant.ats_company_id,
        merge_allowed=tenant.merge_allowed,
        domain_policy=tenant.domain_policy,
        entity_kind=tenant.entity_kind)]


def test_scheda_gleif_vecchia_quarantena_oggi():
    result = resolve_subjects(soggetti_schede_gleif())
    assert all(e.status == "quarantined" for e in result.entities)


def test_overlay_schede_gleif_sblocca():
    righe = grafo_sintetico()
    lookup = {}
    dopo = qg.risolvi_globale(qg.overlay_schede_gleif(righe), lookup)
    assert all(e.status == "active" for e in dopo.entities)
    # il tenant del grafo si fonde col company-domain via dominio; le
    # schede gleif non generano più conflitti di registro
    assert any(e.canonical_key == "domain:realco.com" for e in dopo.entities)


# ── B: regole pure ──────────────────────────────────────────────────

def test_norm_nome_e_slug():
    assert qg.norm_nome("Frasers Hospitality UK Ltd") == "frasers hospitality uk"
    assert qg.norm_slug("bg-phoenics.de") == "bgphoenicsde"
    assert qg.etichetta_registrable("careers.acme.co.uk") == "acme"
    assert qg.etichetta_registrable("realco.com") == "realco"


class _CurFalso:
    """Cursore fittizio: risponde alle due SELECT di candidati_rslug e a
    quella di seconda_evidenza con dataset fissi."""

    def __init__(self, unresolved, companies, jobs=()):
        self._unresolved = unresolved
        self._companies = companies
        self._jobs = jobs

    def execute(self, sql, params=None):
        self._params = params
        if "FROM company_entity_members" in sql:
            self._righe = self._unresolved
        elif "FROM companies_golden" in sql:
            self._righe = self._companies
        elif "FROM ats_jobs" in sql:
            self._righe = self._jobs
        else:
            raise AssertionError("query non prevista")
        return self

    def fetchall(self):
        return self._righe


UNRESOLVED = [
    ("t1", "greenhouse", "acme", "Acme", "DE", 5, None, "gu1"),
    ("t2", "lever", "beta", "Beta", "FR", 0, None, "gu2"),
    ("t3", "ashby", "confidential", "Confidential", "US", 1, None, "gu3"),
]
COMPANIES = [
    ("gc1", "Acme GmbH", "acme.com", "DE"),   # slug==sld, stesso paese
    ("gc2", "Beta", "beta.io", "FR"),          # slug==sld
    ("gc3", "Confidential", "confidential.careers", "US"),
    ("gc4", "Acme", "otheracme.com", "US"),    # omonimo altro paese
]
JOBS_ACME = [({"company": {"name": "Acme"}}, "https://boards.greenhouse.io/acme")]
JOBS_BETA = [(None, "https://jobs.lever.co/beta")]


def test_candidati_rslug():
    cur = _CurFalso(UNRESOLVED, COMPANIES)
    candidati = qg.candidati_rslug(cur)
    per_tid = {c["tid"]: c for c in candidati}
    assert set(per_tid) == {"t1", "t2", "t3"}
    assert per_tid["t1"]["golden_company"] == "gc1"  # DE, non gc4 US
    assert per_tid["t1"]["n_candidati"] == 1


def test_seconda_evidenza_e_applicabili():
    cur = _CurFalso(UNRESOLVED, COMPANIES,
                    jobs=JOBS_ACME + JOBS_BETA)
    candidati = {c["tid"]: c for c in
                 qg.candidati_rslug(_CurFalso(UNRESOLVED, COMPANIES))}
    a = qg.seconda_evidenza(cur, candidati["t1"])
    assert a["ev_nome_raw"] and a["applicabile"]
    b = qg.seconda_evidenza(cur, candidati["t2"])
    assert not b["applicabile"]  # niente evidenza: va in «da rivedere»
    assert not qg.applicabili_b([b]), "senza seconda evidenza non si tocca"
    ok = qg.applicabili_b([a, b])
    assert [c["tid"] for c in ok] == ["t1"]


def test_applicabili_scarta_ambigui_e_generici():
    candidati = [
        {"tid": "x", "n_candidati": 2, "trade": "Acme", "domain": "acme.com",
         "applicabile": True},
        {"tid": "y", "n_candidati": 1, "trade": "Agency",
         "domain": "agency.inc", "applicabile": True},
        {"tid": "z", "n_candidati": 1, "trade": "Acme", "domain": "acme.com",
         "applicabile": True},
        {"tid": "w", "n_candidati": 1, "trade": "Acme", "domain": "acme.com",
         "applicabile": False},
    ]
    assert [c["tid"] for c in qg.applicabili_b(candidati)] == ["z"]


# ── guardia report ──────────────────────────────────────────────────

def _report(azione="c", **extra):
    base = {"azione": azione,
            "generato_at": dt.datetime.now(dt.UTC).isoformat(),
            "invarianti": {"quarantene_nuove": 0},
            "invarianti_zero": True}
    base.update(extra)
    return base


def test_guardia_rifiuta_assente_o_vuoto(tmp_path):
    with pytest.raises(SystemExit):
        qg.verifica_report(tmp_path, "c")
    (tmp_path / qg.REPORT_SIM_C).write_text("{}")
    with pytest.raises(SystemExit):
        qg.verifica_report(tmp_path, "c")


def test_guardia_rifiuta_invarianti_non_zero(tmp_path):
    (tmp_path / qg.REPORT_SIM_C).write_text(json.dumps(
        _report(invarianti={"quarantene_nuove": 3}, invarianti_zero=False)))
    with pytest.raises(SystemExit):
        qg.verifica_report(tmp_path, "c")


def test_guardia_rifiuta_vecchio(tmp_path):
    vecchio = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=25)).isoformat()
    (tmp_path / qg.REPORT_SIM_C).write_text(json.dumps(
        _report(generato_at=vecchio)))
    with pytest.raises(SystemExit):
        qg.verifica_report(tmp_path, "c")


def test_guardia_accetta_fresco(tmp_path):
    (tmp_path / qg.REPORT_SIM_C).write_text(json.dumps(_report()))
    report = qg.verifica_report(tmp_path, "c", dsn=None)
    assert report["azione"] == "c"


def test_overlay_schede_gleif_lascia_altri_registri():
    righe = grafo_sintetico()
    overlay = qg.overlay_schede_gleif(righe)
    gleif = [r for r in overlay["registro"] if r[1] == "gleif"]
    altre = [r for r in overlay["registro"] if r[1] != "gleif"]
    assert all(r[2] is None for r in gleif)
    assert all(r[2] is not None for r in altre)
