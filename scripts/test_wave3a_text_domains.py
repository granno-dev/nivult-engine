import socket

import ftfy
import httpx
import pytest

from nivult.ats import domini_datori, loghi
from nivult.ats.domini import normalizza_dominio
from nivult.ats.testo import pulito


@pytest.fixture(autouse=True)
def nessuna_rete(monkeypatch):
    def bloccata(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", bloccata)
    monkeypatch.setattr(socket, "getaddrinfo", bloccata)
    monkeypatch.setattr(socket.socket, "connect", bloccata)
    monkeypatch.setattr(socket.socket, "connect_ex", bloccata)
    monkeypatch.setattr(httpx.Client, "request", bloccata)
    monkeypatch.setattr(httpx.AsyncClient, "request", bloccata)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("CafÃ© naÃ¯ve", "Café naïve"),
        ("Prezzo â‚¬50", "Prezzo €50"),
        ("&amp;eacute;", "é"),
        ("&lt;b&gt;Python&lt;/b&gt;", "Python"),
        ("&amp;lt;p&amp;gt;Hello&amp;lt;/p&amp;gt;", "Hello"),
        ("Ｐｙｔｈｏｎ　中文", "Ｐｙｔｈｏｎ　中文"),
        ("C++ C# x < 5", "C++ C# x < 5"),
        ("x &lt; 5", "x &lt; 5"),
        ("&lt;p&gt;x &lt; 5&lt;/p&gt;", "x &lt; 5"),
        ("<p>Hello<br>world</p>", "Hello\nworld"),
    ],
)
def test_pulito_idempotente(raw, expected):
    cleaned = pulito(raw)
    assert cleaned == expected
    assert pulito(cleaned) == cleaned


def test_pulito_rimuove_blocchi_controlli_e_applica_massimo_e_pii():
    raw = (
        "<style>hidden</style><script>alert(1)</script>"
        "<p>Contact jobs@example.com\u200b\x00 +1 (415) 555-2671</p>"
    )
    assert pulito(raw) == "Contact [redacted] [redacted]"
    assert pulito("abcdef", massimo=3) == "abc"
    assert pulito(None) == ""


def test_fast_path_ascii_non_chiama_ftfy(monkeypatch):
    def vietato(*args, **kwargs):
        raise AssertionError("ftfy chiamato sul fast path")

    monkeypatch.setattr(ftfy, "fix_text", vietato)
    assert pulito("<p>Plain ASCII\ntext</p>") == "Plain ASCII\ntext"


def test_ftfy_usa_opzioni_cjk_safe(monkeypatch):
    calls = []
    originale = ftfy.fix_text

    def osservata(text, **kwargs):
        calls.append(kwargs)
        return originale(text, **kwargs)

    monkeypatch.setattr(ftfy, "fix_text", osservata)
    assert pulito("CafÃ© Ｐｙｔｈｏｎ") == "Café Ｐｙｔｈｏｎ"
    assert calls == [{
        "unescape_html": True,
        "normalization": "NFC",
        "fix_character_width": False,
    }]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://Careers.Example.CO.UK/jobs", "example.co.uk"),
        ("example.com.au", "example.com.au"),
        ("münich.com", "xn--mnich-kva.com"),
        ("https://www.münich.example.com/careers", "example.com"),
        ("examplecorp.com", "examplecorp.com"),
        ("https://workday.com/careers", "workday.com"),
        ("oracle.com", "oracle.com"),
        ("https://www.linkedin.com/", "linkedin.com"),
        ("greenhouse.com", "greenhouse.com"),
    ],
)
def test_domini_corporate_validi(raw, expected):
    assert normalizza_dominio(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        # piattaforme ATS ospitate: il dominio corporate e' quello del
        # cliente, non della piattaforma (denylist _HOSTED_ATS, 07/12/2026,
        # 4b91476) — non sono domini aziendali e normalizzano a None
        "adp.com",
        "https://www.adp.com/careers",
        "https://careers.adp.com",
        "greenhouse.io",
        "https://boards.greenhouse.io",
    ],
)
def test_domini_piattaforme_ats_ospitati_non_sono_corporate(raw):
    assert normalizza_dominio(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        None,
        42,
        "",
        " example.com",
        "example .com",
        "example.com\n",
        "jobs@example.com",
        "https://user:pass@example.com",
        "example.com:443",
        "https://example.com:bad",
        "https://example.com:",
        "127.0.0.1",
        "https://[2001:db8::1]/jobs",
        "localhost",
        "example.invalid",
        "ftp://example.com",
        "example..com",
        ".example.com",
        "example.com.",
        "-example.com",
        "example-.com",
        "bad_label.com",
        "a" * 64 + ".com",
        "https://example.com\\@jobs.lever.co",
    ],
)
def test_domini_invalidi(raw):
    assert normalizza_dominio(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "https://boards.greenhouse.io/acme",
        "https://job-boards.greenhouse.io/acme",
        "https://jobs.lever.co/acme",
        "https://jobs.ashbyhq.com/acme",
        "https://acme.myworkdayjobs.com/en-US/job",
        "https://acme.icims.com/jobs",
        "https://acme.recruitee.com",
        "https://apply.workable.com/acme",
        "https://acme.bamboohr.com",
        "https://acme.personio.de",
        "https://acme.personio.com",
        "https://careers.smartrecruiters.com/acme",
        "https://acme.taleo.net/careersection",
        "https://acme.oraclecloud.com/careers",
        "https://acme.successfactors.com/careers",
        "https://linkedin.com/company/acme",
        "https://www.linkedin.com/company/acme/jobs",
    ],
)
def test_board_ats_e_social_bloccati_prima_della_radice(raw):
    assert normalizza_dominio(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "foo.github.io",
        "foo.blogspot.com",
        "foo.pages.dev",
        "foo.myshopify.com",
        "foo.herokuapp.com",
        "gmail.com",
        "outlook.com",
        "bit.ly",
        "tinyurl.com",
        "foo.wordpress.com",
        "myworkdayjobs.com",
        "applytojob.com",
        "taleo.net",
    ],
)
def test_radici_private_webmail_shortener_hosting_e_board_bloccate(raw):
    assert normalizza_dominio(raw) is None


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class FakeClient:
    def __init__(self, payload):
        self.payload = payload

    def get(self, *args, **kwargs):
        return FakeResponse(self.payload)

    def close(self):
        pass


class FakeConnection:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.executed.append((query, params))
        return self

    def fetchone(self):
        return (1,)

    def fetchall(self):
        return self.rows

    @property
    def updates(self):
        return [(q, p) for q, p in self.executed if q.lstrip().startswith("UPDATE")]


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ("https://Careers.Acme.CO.UK/jobs", "acme.co.uk"),
        ("jobs.lever.co", None),
    ],
)
def test_writer_brandfetch_usa_barriera(monkeypatch, found, expected):
    conn = FakeConnection([("greenhouse", "acme", "Acme")])
    monkeypatch.setenv("BRANDFETCH_CLIENT_ID", "cid")
    monkeypatch.setattr(domini_datori.psycopg, "connect", lambda *a, **kw: conn)
    monkeypatch.setattr(domini_datori.httpx, "Client", lambda *a, **kw: FakeClient([
        {"domain": found, "name": "Acme"},
    ]))
    monkeypatch.setattr(domini_datori, "_combacia", lambda *a: True)
    monkeypatch.setattr(domini_datori.time, "sleep", lambda *a: None)

    result = domini_datori.da_brandfetch("postgresql://offline")

    if expected is None:
        assert result["brandfetch"] == 0
        assert conn.updates == []
    else:
        assert result["brandfetch"] == 1
        assert conn.updates[0][1] == (expected, "greenhouse", "acme")


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ("https://Careers.Acme.CO.UK/jobs", "acme.co.uk"),
        ("acme.github.io", None),
    ],
)
def test_logo_domain_usa_barriera(monkeypatch, found, expected):
    conn = FakeConnection([("greenhouse", "acme", "Acme")])
    monkeypatch.setattr(loghi.psycopg, "connect", lambda *a, **kw: conn)
    monkeypatch.setattr(loghi.httpx, "Client", lambda *a, **kw: FakeClient([
        {"domain": found, "name": "Acme", "icon": "https://img.test/acme.png"},
    ]))

    loghi.da_brandfetch("postgresql://offline", client_id="cid")

    assert len(conn.updates) == 1
    assert conn.updates[0][1][1] == expected
    if expected is not None:
        assert expected in conn.updates[0][1][0]
