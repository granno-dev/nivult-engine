"""claims_from_ats: site_domain_source nell'evidence e fonti deboli sole.

Audit domini 16/12/2026: il claim 'ats' portava primary_domain senza dire
da quale fonte veniva (site_domain_source non era nell'evidence), e fonti
deboli — logo_domain, brandfetch, nome-generato — bastavano da sole.
Brandfetch e' vietata come fonte unica. La soppressione del claim e'
dietro interruttore SPENTO di default: acceso cambia i Golden.
"""
import json

from nivult.ats import company_claims as cc


def _riga(company_id, *, site_domain="acme.com", logo_domain=None, fonte="logo-ats"):
    riga = {
        "company_id": company_id,
        "platform_id": "greenhouse",
        "slug": company_id,
        "company_name": "Acme",
        "site_domain_source": fonte,
    }
    if site_domain:
        riga["site_domain"] = site_domain
    if logo_domain:
        riga["logo_domain"] = logo_domain
    return riga


def _dominio(claims, company_id):
    return [c for c in claims
            if c.attribute == "primary_domain" and c.source == "ats"
            and c.source_record_id == company_id]


def test_evidence_porta_sempre_la_fonte(monkeypatch):
    monkeypatch.setattr(cc, "SOLO_FONTI_DOMINIO_FORTI", False)
    righe = [_riga("c1", fonte="brandfetch"), _riga("c2", fonte="bacheca-redirect"),
             _riga("c3", site_domain=None, logo_domain="solo-logo.com", fonte=None)]
    claims = cc.claims_from_ats(righe)
    for atteso, riga in zip(("brandfetch", "bacheca-redirect", None), righe):
        ev = json.loads(_dominio(claims, riga["company_id"])[0].evidence)
        assert ev.get("site_domain_source") == atteso


def test_interruttore_spento_le_fonti_deboli_restono(monkeypatch):
    # default: comportamento invariato, il claim c'e' anche per le fonti
    # deboli — l'accensione e' una decisione successiva
    monkeypatch.setattr(cc, "SOLO_FONTI_DOMINIO_FORTI", False)
    righe = [_riga("c1", fonte="brandfetch"),
             _riga("c2", fonte="nome-generato"),
             _riga("c3", site_domain=None, logo_domain="solo-logo.com", fonte=None)]
    claims = cc.claims_from_ats(righe)
    for riga in righe:
        assert len(_dominio(claims, riga["company_id"])) == 1


def test_interruttore_acceso_fonti_deboli_sole_niente_claim(monkeypatch):
    monkeypatch.setattr(cc, "SOLO_FONTI_DOMINIO_FORTI", True)
    righe = [_riga("c1", fonte="brandfetch"),
             _riga("c2", fonte="nome-generato"),
             _riga("c3", site_domain=None, logo_domain="solo-logo.com", fonte=None),
             _riga("c4", fonte="logo-ats"),
             _riga("c5", fonte="bacheca-redirect"),
             _riga("c6", fonte="verificato-diretto")]
    claims = cc.claims_from_ats(righe)
    for debole in ("c1", "c2", "c3"):
        assert _dominio(claims, debole) == []
    for forte in ("c4", "c5", "c6"):
        assert len(_dominio(claims, forte)) == 1


def test_interruttore_acceso_evidence_riporta_la_fonte_debole(monkeypatch):
    # anche quando il claim e' soppresso altrove, qui: claim assente ma la
    # fonte resta tracciata negli altri claim della stessa riga
    monkeypatch.setattr(cc, "SOLO_FONTI_DOMINIO_FORTI", True)
    righe = [_riga("c1", fonte="brandfetch", site_domain="acme.com",
                  logo_domain=None)]
    claims = cc.claims_from_ats(righe)
    assert _dominio(claims, "c1") == []
    altri = [c for c in claims if c.source == "ats" and c.source_record_id == "c1"]
    assert altri and all(
        json.loads(c.evidence).get("site_domain_source") == "brandfetch"
        for c in altri)
