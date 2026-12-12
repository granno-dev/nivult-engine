import socket

import pytest

from nivult.domain_guard import (
    DomainReject,
    inspect_domain,
    normalize_company_domain,
    normalize_source_host,
)


@pytest.fixture(autouse=True)
def nessuna_rete(monkeypatch):
    def bloccata(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", bloccata)
    monkeypatch.setattr(socket, "getaddrinfo", bloccata)
    monkeypatch.setattr(socket.socket, "connect", bloccata)
    monkeypatch.setattr(socket.socket, "connect_ex", bloccata)


@pytest.mark.parametrize(
    ("raw", "host", "domain"),
    [
        ("example.com", "example.com", "example.com"),
        ("https://WWW.Example.COM/careers", "www.example.com", "example.com"),
        ("careers.example.co.uk/jobs", "careers.example.co.uk", "example.co.uk"),
        ("https://jobs.example.com.au/acme", "jobs.example.com.au", "example.com.au"),
        ("www.careers.jobs.example.com", "www.careers.jobs.example.com", "example.com"),
        ("//careers.example.org/lavora-con-noi", "careers.example.org", "example.org"),
        ("münich.com", "xn--mnich-kva.com", "xn--mnich-kva.com"),
        (
            "https://www.bücher.com/careers",
            "www.xn--bcher-kva.com",
            "xn--bcher-kva.com",
        ),
        ("workday.com/careers", "workday.com", "workday.com"),
        ("oracle.com", "oracle.com", "oracle.com"),
        # l'apex greenhouse.io e' volutamente in _HOSTED_ATS dal 07/12
        # (commit 4b91476d): la piattaforma non e' un dominio aziendale dei
        # tenant. Il rifiuto dell'apex e' testato in test_company_resolution.py
        # (test_platform_domains_never_merge_tenants) e quello dei sottodomini
        # hosted in test_hosted_ats_riconosciuti_sull_host_completo qui sotto.
        ("https://www.linkedin.com/", "www.linkedin.com", "linkedin.com"),
        ("greenhouse.com", "greenhouse.com", "greenhouse.com"),
    ],
)
def test_dominio_aziendale_valido(raw, host, domain):
    risultato = inspect_domain(raw)
    assert risultato.host == host
    assert risultato.domain == domain
    assert risultato.reject is None
    assert risultato.ok is (domain is not None)
    assert normalize_company_domain(raw) == domain


def test_risultato_valido_e_booleano():
    risultato = inspect_domain("https://careers.example.co.uk/jobs")
    assert risultato
    assert risultato.ok
    assert risultato.domain == "example.co.uk"
    assert risultato.host == "careers.example.co.uk"
    assert risultato.reason is None


@pytest.mark.parametrize(
    ("raw", "host"),
    [
        ("https://WWW.Careers.Example.CO.UK/jobs", "www.careers.example.co.uk"),
        ("acme.myworkdayjobs.com/en-US/job", "acme.myworkdayjobs.com"),
        ("tenant.github.io", "tenant.github.io"),
        ("https://www.linkedin.com/company/acme", "www.linkedin.com"),
        ("gmail.com", "gmail.com"),
        ("example.invalid", "example.invalid"),
        ("localhost", "localhost"),
        ("https://münich.com/careers", "xn--mnich-kva.com"),
    ],
)
def test_source_host_solo_sintassi_senza_policy_o_etld1(raw, host):
    assert normalize_source_host(raw) == host


@pytest.mark.parametrize(
    "raw",
    [
        "https://acme.myworkdayjobs.com/en-US/job",
        "https://acme.wd5.myworkdayjobs.com/acme",
        "https://boards.greenhouse.io/acme",
        "https://job-boards.greenhouse.io/acme",
        "https://jobs.lever.co/acme",
        "https://jobs.ashbyhq.com/acme",
        "https://acme.icims.com/jobs",
        "https://acme.recruitee.com",
        "https://apply.workable.com/acme",
        "https://careers.smartrecruiters.com/acme",
        "werecruit.io",
        "https://acme.werecruit.io/jobs",
    ],
)
def test_hosted_ats_riconosciuti_sull_host_completo(raw):
    risultato = inspect_domain(raw)
    assert risultato.domain is None
    assert risultato.reject is DomainReject.HOSTED_ATS
    assert not risultato


@pytest.mark.parametrize(
    "raw",
    [
        "https://candidat.francetravail.fr/offres/recherche/detail/123",
        "https://entreprise.francetravail.fr",
        "francetravail.fr",
        "pole-emploi.fr",
        "https://it.indeed.com/viewjob?jk=123",
        "indeed.de",
        "https://www.linkedin.com/company/acme/jobs",
        "https://linkedin.com/jobs/view/123",
        "monster.com",
        "stepstone.de",
    ],
)
def test_job_board(raw):
    assert inspect_domain(raw).reject is DomainReject.JOB_BOARD


@pytest.mark.parametrize(
    ("raw", "reject"),
    [
        ("facebook.com/acme", DomainReject.SOCIAL),
        ("www.instagram.com/acme", DomainReject.SOCIAL),
        ("x.com/acme", DomainReject.SOCIAL),
        ("crunchbase.com/organization/acme", DomainReject.DIRECTORY),
        ("glassdoor.com/Overview/acme.htm", DomainReject.DIRECTORY),
        ("gmail.com", DomainReject.FREEMAIL),
        ("outlook.com", DomainReject.FREEMAIL),
        ("libero.it", DomainReject.FREEMAIL),
        ("web.de", DomainReject.FREEMAIL),
        ("gmx.de", DomainReject.FREEMAIL),
        ("gmx.net", DomainReject.FREEMAIL),
        ("virgilio.it", DomainReject.FREEMAIL),
        ("bit.ly/acme", DomainReject.URL_SHORTENER),
        ("t.co/acme", DomainReject.URL_SHORTENER),
        ("tinyurl.com/acme", DomainReject.URL_SHORTENER),
        ("acme.wordpress.com", DomainReject.FREE_HOSTING),
        ("acme.wixsite.com/sito", DomainReject.FREE_HOSTING),
        ("acme.weebly.com", DomainReject.FREE_HOSTING),
        ("tenant.github.io", DomainReject.PRIVATE_SUFFIX),
        ("tenant.blogspot.com", DomainReject.PRIVATE_SUFFIX),
        ("example.invalid", DomainReject.UNKNOWN_PUBLIC_SUFFIX),
        ("localhost", DomainReject.UNKNOWN_PUBLIC_SUFFIX),
    ],
)
def test_policy_e_suffissi(raw, reject):
    risultato = inspect_domain(raw)
    assert risultato.domain is None
    assert risultato.reject is reject
    assert risultato.reason is reject


@pytest.mark.parametrize(
    ("raw", "reject"),
    [
        ("", DomainReject.EMPTY),
        ("   ", DomainReject.EMPTY),
        (None, DomainReject.INVALID_INPUT),
        (42, DomainReject.INVALID_INPUT),
        (b"example.com", DomainReject.INVALID_INPUT),
        (" example.com", DomainReject.INVALID_INPUT),
        ("example.com\n", DomainReject.INVALID_INPUT),
        ("example .com", DomainReject.INVALID_INPUT),
        ("https://example.com\\@jobs.lever.co", DomainReject.INVALID_INPUT),
        ("ftp://example.com", DomainReject.UNSUPPORTED_SCHEME),
        ("mailto:jobs@example.com", DomainReject.UNSUPPORTED_SCHEME),
        ("https://user:pass@example.com", DomainReject.CREDENTIALS),
        ("https://user@example.com", DomainReject.CREDENTIALS),
        ("jobs@example.com", DomainReject.CREDENTIALS),
        ("example.com:443", DomainReject.UNSUPPORTED_PORT),
        ("https://example.com:bad", DomainReject.UNSUPPORTED_PORT),
        ("https://example.com:", DomainReject.UNSUPPORTED_PORT),
        ("https://example.com:443/jobs", DomainReject.UNSUPPORTED_PORT),
        ("example..com", DomainReject.MALFORMED_HOST),
        (".example.com", DomainReject.MALFORMED_HOST),
        ("example.com.", DomainReject.MALFORMED_HOST),
        ("-example.com", DomainReject.MALFORMED_HOST),
        ("example-.com", DomainReject.MALFORMED_HOST),
        ("bad_label.com", DomainReject.MALFORMED_HOST),
        ("a" * 64 + ".com", DomainReject.MALFORMED_HOST),
        ("https://", DomainReject.MALFORMED_HOST),
        ("https://[2001:db8::1", DomainReject.MALFORMED_HOST),
        ("\ud800.com", DomainReject.INVALID_IDNA),
        ("127.0.0.1", DomainReject.IP_ADDRESS),
        ("https://192.0.2.10/careers", DomainReject.IP_ADDRESS),
        ("2001:db8::1", DomainReject.IP_ADDRESS),
        ("db8::1", DomainReject.IP_ADDRESS),
        ("https://[2001:db8::1]/jobs", DomainReject.IP_ADDRESS),
    ],
)
def test_errori_di_input_distinti(raw, reject):
    risultato = inspect_domain(raw)
    assert risultato.domain is None
    assert risultato.reject is reject
    assert normalize_company_domain(raw) is None
    assert normalize_source_host(raw) is None


def test_tutte_le_categorie_di_rifiuto_hanno_il_valore_pubblico_richiesto():
    assert {item.value for item in DomainReject} == {
        "empty",
        "invalid_input",
        "unsupported_scheme",
        "credentials",
        "unsupported_port",
        "malformed_host",
        "invalid_idna",
        "ip_address",
        "unknown_public_suffix",
        "private_suffix",
        "hosted_ats",
        "job_board",
        "social",
        "directory",
        "freemail",
        "url_shortener",
        "free_hosting",
    }
