"""Giudice di caccia_domini: prova URL-specifica, niente fallback generico,
candidati non-azienda scartati prima dell'accettazione.

Casi dell'audit domini (16-17/12/2026): il tenant workday «best» passava la
prova su chiunque scrivesse «the best place to work»; i portali/aggregatori
venivano filtrati in raccolta ma non all'accettazione; `nome-generato` e'
gia' escluso dal livello 2 perche' la somiglianza del nome su una proposta
costruita dal nome e' circolare — qui resta fissato da un test.
"""
import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "caccia_domini", Path(__file__).parent / "caccia_domini.py")
cd = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cd)


class FakeResp:
    def __init__(self, url, html, status=200):
        self.url = url
        self.text = html
        self.status_code = status


class FakeClient:
    """Serve le pagine registrate per path esatto; default = home."""

    def __init__(self, pagine=None):
        self.pagine = pagine or {}

    def get(self, url, **kwargs):
        from urllib.parse import urlparse
        return FakeResp(url, self.pagine.get(urlparse(url).path or "/", ""))


def test_impronta_url_specifica_e_niente_fallback_generico():
    impronta = cd.impronta_ats("greenhouse", "acme")
    assert impronta is not None
    # host+slug: la prova e' l'URL della careersite del tenant
    assert impronta.search("https://boards.greenhouse.io/acme")
    assert not impronta.search("acme is the best team")
    # piattaforma fuori tabella: NESSUN fallback \b{slug}\b (era il caso
    # amazon.jobs col tenant «best», audit 16/12/2026)
    assert cd.impronta_ats("taleo", "best") is None
    assert cd.impronta_ats("", "best") is None


def test_giudice_rifiuta_slug_solo_nel_testo():
    # tenant «best»: la frase «the best place to work» NON e' una prova.
    # Senza fallback generico l'impronta e' None e il livello 1 tace.
    pagina = "<p>the best place to grow your career</p><a href='/about'>About</a>"
    cacciatore = cd.Cacciatore(FakeClient({"/": pagina}))
    assert cd.impronta_ats("taleo", "best") is None
    assert cacciatore.verifica("amazon.jobs", None) is None
    # nemmeno lo slug dentro un URL di altri: serve l'host del tenant
    pagina_altro = '<a href="https://example.org/best/jobs">best jobs</a>'
    cacciatore = cd.Cacciatore(FakeClient({"/": pagina_altro}))
    assert cacciatore.verifica(
        "amazon.jobs", cd.impronta_ats("workday", "best")) is None


def test_giudice_accetta_solo_url_tenant_dichiarato():
    pagina = ('<html><body><a href="https://boards.greenhouse.io/acme">'
              "Careers at Acme</a></body></html>")
    cacciatore = cd.Cacciatore(FakeClient({"/": pagina}))
    assert cacciatore.verifica("acme.com", cd.impronta_ats("greenhouse", "acme")) == "/"
    # lo stesso URL scritto in chiaro nel testo, senza href/src, NON basta:
    # la prova e' un rimando dichiarato nella pagina
    testo = "<p>apply via greenhouse.io/acme today</p>"
    cacciatore = cd.Cacciatore(FakeClient({"/": testo}))
    assert cacciatore.verifica("acme.com", cd.impronta_ats("greenhouse", "acme")) is None


def test_impronta_confini_slug_contenuto_in_altri():
    # l'alfabeto dello slug e' [a-z0-9-]: «acme» NON prova il tenant «acme2»
    # ne' «xacme» (audit domini 17/12/2026)
    casi = [
        ("greenhouse", "acme", "https://boards.greenhouse.io/acme2"),
        ("greenhouse", "acme", "https://boards.greenhouse.io/xacme"),
        ("lever", "acme", "https://jobs.lever.co/acme-2"),
        ("smartrecruiters", "acme", "https://www.smartrecruiters.com/acmegroup"),
        ("personio", "acme", "https://xacme.jobs.personio.com"),
        ("ashby", "acme", "https://jobs.ashbyhq.com/acme2"),
        ("workable", "acme", "https://apply.workable.com/acme-x/"),
        ("workable", "acme", "https://xacme.workable.com/"),
        ("teamtailor", "acme", "https://acme2.teamtailor.com"),
        ("recruitee", "acme", "https://xacme.recruitee.com"),
        ("hiringthing", "acme", "https://acme2.hiringthing.com"),
        ("jobscore", "acme", "https://careers.jobscore.com/careers/acme2"),
        ("join", "acme", "https://join.com/companies/xacme"),
        ("hirehive", "acme", "https://acme2.hirehive.com"),
        ("catsone", "acme", "https://xacme.catsone.com"),
        ("freshteam", "acme", "https://acme2.freshteam.com"),
        ("workday", "acme", "https://acme2.wd1.myworkdayjobs.com/ACME2"),
        ("workday", "acme", "https://www.myworkdayjobs.com/en-US/ACME2"),
        ("workday", "acme", "https://xacme.wd1.myworkdayjobs.com/it-IT/XACME"),
    ]
    for piattaforma, slug, url in casi:
        assert not cd.impronta_ats(piattaforma, slug).search(url), url
    # i tenant esatti continuano a passare
    assert cd.impronta_ats("greenhouse", "acme").search(
        "https://boards.greenhouse.io/acme")
    assert cd.impronta_ats("workday", "acme").search(
        "https://acme.wd1.myworkdayjobs.com/it-IT/ACME")
    assert cd.impronta_ats("workday", "acme").search(
        "https://www.myworkdayjobs.com/en-US/ACME")
    assert cd.impronta_ats("personio", "acme").search(
        "https://acme.jobs.personio.com")


def test_giudice_segue_la_pagina_lavoro():
    home = '<a href="/careers">Careers</a>'
    carriere = '<a href="https://jobs.lever.co/acme">Open roles</a>'
    cacciatore = cd.Cacciatore(FakeClient({"/": home, "/careers": carriere}))
    via = cacciatore.verifica("acme.io", cd.impronta_ats("lever", "acme"))
    assert via == "/careers"


def _cane(fonti, verifica=None):
    """Un Cacciatore con le fonti e (opzionalmente) il giudice sostituiti."""
    cacciatore = cd.Cacciatore(FakeClient())
    for nome, valore in fonti.items():
        setattr(cacciatore, nome, valore)
    if verifica is not None:
        cacciatore.verifica = verifica
    return cacciatore


RIGA = ("cid1", "greenhouse", "acme", "Acme", "DE", "", "", "")


def test_portali_e_aggregatori_scartati_prima_della_prova():
    provati = []

    def falso_giudice(dom, patt, salti=5):
        provati.append(dom)
        return "/ok"     # il giudice direbbe di si': non deve bastare

    cacciatore = _cane(
        {"da_logo": lambda *a: ["indeed.com", "francetravail.fr", "acme.com"]},
        verifica=falso_giudice)
    esito = cacciatore.caccia(RIGA)
    # i portali NON arrivano al giudice e non vincono; l'azienda si
    assert "indeed.com" not in provati
    assert "francetravail.fr" not in provati
    assert esito == ("cid1", "acme.com", "logo-ats", "/ok", 1)


def test_candidato_non_azienda_non_vince_al_livello_2():
    # solo un candidato portale somigliante: il livello 2 (nome) non deve
    # accettarlo anche se il nome coincidesse
    cacciatore = _cane({"da_logo": lambda *a: ["stepstone.de"]})
    esito = cacciatore.caccia(("cid1", "greenhouse", "stepstone", "Stepstone", "DE", "", "", ""))
    assert esito[1] is None


def test_nome_generato_somiglianza_non_basta():
    # nome-generato COSTRUISCE il dominio dal nome: confermarlo col nome e'
    # circolare. Giudice che non prova niente => nessun dominio.
    cacciatore = _cane({
        "da_logo": lambda *a: [],
        "da_nome": lambda *a: ["acme.com"],
        "da_searx": lambda *a: [],
        "da_llm": lambda *a: [],
    })
    esito = cacciatore.caccia(RIGA)
    assert esito == ("cid1", None, None, None, None)


def test_livello_2_regge_con_fonte_indipendente(monkeypatch):
    monkeypatch.setattr(cd, "esiste", lambda d: True)
    cacciatore = _cane({
        "da_logo": lambda *a: [],
        "da_nome": lambda *a: [],
        "da_searx": lambda *a: ["acme.com"],
        "da_llm": lambda *a: [],
    })
    esito = cacciatore.caccia(RIGA)
    assert esito[0] == "cid1"
    assert esito[1] == "acme.com"
    assert esito[2] == "searxng"
    assert esito[4] == 2
