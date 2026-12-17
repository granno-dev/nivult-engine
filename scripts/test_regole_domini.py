"""Regole S1/S2: i casi noti letti a mano negli audit domini del 17/12/2026.

Fuori (regola scattata): CXense col tenant piano (il sito cxense.com e' ormai
Piano), Stoxx Limited col tenant issgovernance (ISS), VO RH su
emploi-chauffeur.fr (portale di annunci). Dentro (ammessi): Biogen col suo
slug siglato biibhr (ticker BIIB), VF Corporation/vfc, Lbwl/lbwl,
MGO CPA col tenant careers-mgocpa.
"""
import pytest

from nivult.ats.regole_domini import regole_s1_s2

# (nome golden, slug tenant, dominio, titolo del sito, esito atteso)
CASI_NOTI = [
    # fuori — S1: slug riconducibile a un'altra azienda nota
    ("CXense", "piano", "cxense.com",
     "Piano Audience: Build & Understand Your Audience", "slug_altro"),
    ("Stoxx Limited", "issgovernance", "stoxx.com", "STOXX", "slug_altro"),
    # fuori — S2: portale di annunci
    ("VO RH", "emploi-chauffeur.fr", "emploi-chauffeur.fr",
     "Emploi-chauffeur, site 100% dédié aux professionnels du transport",
     "portale_annunci"),
    # dentro — slug siglato riconducibile all'azienda STESSA
    ("Biogen", "biibhr", "biogen.com", "Biogen | Home", None),
    ("VF Corporation", "vfc", "vfc.com", "VF Corporation (VFC)", None),
    ("Lbwl", "lbwl", "lbwl.com", "Lansing Board of Water & Light", None),
    # dentro — il dominio porta il nome, il prefisso carriera non basta
    ("Job Listings at Macias Gini & O'Connell, LLP", "careers-mgocpa",
     "mgocpa.com", "MGO CPA | Tax, Audit, and Consulting Services", None),
]


@pytest.mark.parametrize("nome,slug,dominio,titolo,atteso", CASI_NOTI,
                         ids=[c[0] for c in CASI_NOTI])
def test_casi_noti_dell_audit(nome, slug, dominio, titolo, atteso):
    assert regole_s1_s2(nome, slug, dominio, titolo) == atteso


def test_s1_dal_titolo_quando_lo_slug_non_e_in_tabella():
    # la gamba «il sito si presenta col nome dello slug» copre i casi non
    # ancora curati in SLUG_ALTRA_AZIENDA
    assert regole_s1_s2(
        "Alpha Corp", "betaindustries", "alpha-corp.example",
        "Beta Industries — official website") == "slug_altro"


def test_s2_dal_titolo_multi_datore():
    assert regole_s1_s2(
        "Mystery Srl", "mystery", "mystery.example",
        "Offres d'emploi et recrutement dans toute la France") == "portale_annunci"


def test_dominio_vuoto_o_mancante_non_scatta():
    assert regole_s1_s2("Acme", "acme", None, None) is None
    assert regole_s1_s2("Acme", "acme", "", "") is None


def test_nome_presente_nel_dominio_portale_resta_dentro():
    # «stellen-…» con il nome dell'azienda nel dominio: non e' un portale
    assert regole_s1_s2("Stellenbach GmbH", "stellenbach", "stellenbach-jobs.de",
                        "Stellenbach — Karriere") is None
