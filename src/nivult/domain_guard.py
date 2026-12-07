"""Validazione offline degli host e normalizzazione dei domini aziendali."""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import unquote, urlsplit

from tldextract import TLDExtract

_ESTRATTORE = TLDExtract(
    suffix_list_urls=(),
    cache_dir=None,
    include_psl_private_domains=True,
)
_LABEL_RX = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LINKEDIN_RX = re.compile(r"^/(?:company|showcase|school|jobs)(?:/|$)", re.IGNORECASE)


class DomainReject(StrEnum):
    EMPTY = "empty"
    INVALID_INPUT = "invalid_input"
    UNSUPPORTED_SCHEME = "unsupported_scheme"
    CREDENTIALS = "credentials"
    UNSUPPORTED_PORT = "unsupported_port"
    MALFORMED_HOST = "malformed_host"
    INVALID_IDNA = "invalid_idna"
    IP_ADDRESS = "ip_address"
    UNKNOWN_PUBLIC_SUFFIX = "unknown_public_suffix"
    PRIVATE_SUFFIX = "private_suffix"
    HOSTED_ATS = "hosted_ats"
    JOB_BOARD = "job_board"
    SOCIAL = "social"
    DIRECTORY = "directory"
    FREEMAIL = "freemail"
    URL_SHORTENER = "url_shortener"
    FREE_HOSTING = "free_hosting"


@dataclass(frozen=True, slots=True)
class DomainResult:
    domain: str | None = None
    host: str | None = None
    reject: DomainReject | None = None

    @property
    def ok(self) -> bool:
        return self.domain is not None

    @property
    def reason(self) -> DomainReject | None:
        return self.reject

    def __bool__(self) -> bool:
        return self.ok


_HOSTED_ATS_EXACT = {
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "jobs.ashbyhq.com",
    "jobs.lever.co",
}
_HOSTED_ATS = {
    "adp.com",
    "applicantstack.com",
    "applytojob.com",
    "bamboohr.com",
    "breezy.hr",
    "catsone.com",
    "crelate.com",
    "csod.com",
    "freshteam.com",
    "greenhouse.io",
    "heavenhr.com",
    "hirehive.com",
    "hiringthing.com",
    "homerun.co",
    "hr4you.org",
    "icims.com",
    "inhire.app",
    "intervieweb.it",
    "jobscore.com",
    "jobsoid.com",
    "myworkdayjobs.com",
    "oraclecloud.com",
    "personio.com",
    "personio.de",
    "pinpointhq.com",
    "pyjamahr.com",
    "recruitee.com",
    "rippling.com",
    "smartrecruiters.com",
    "softgarden.de",
    "softgarden.io",
    "successfactors.com",
    "taleo.net",
    "taleez.com",
    "teamtailor.com",
    "traffit.com",
    "trakstar.com",
    "ultipro.com",
    "werecruit.io",
    "workable.com",
    "zohorecruit.eu",
}
_JOB_BOARD = {
    "candidat.francetravail.fr",
    "francetravail.fr",
    "hellowork.com",
    "indeed.at",
    "indeed.be",
    "indeed.ca",
    "indeed.ch",
    "indeed.co.uk",
    "indeed.com",
    "indeed.com.au",
    "indeed.com.br",
    "indeed.de",
    "indeed.dk",
    "indeed.es",
    "indeed.fi",
    "indeed.fr",
    "indeed.ie",
    "indeed.in",
    "indeed.it",
    "indeed.mx",
    "indeed.nl",
    "indeed.no",
    "indeed.pl",
    "indeed.pt",
    "indeed.se",
    "infojobs.net",
    "jobbnorge.no",
    "monster.com",
    "pole-emploi.fr",
    "reed.co.uk",
    "seek.com.au",
    "stepstone.com",
    "stepstone.de",
    "totaljobs.com",
    "welcometothejungle.com",
}
_SOCIAL = {
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "xing.com",
    "youtube.com",
}
_DIRECTORY = {
    "apollo.io",
    "bloomberg.com",
    "crunchbase.com",
    "dnb.com",
    "glassdoor.com",
    "pitchbook.com",
    "wikidata.org",
    "wikipedia.org",
    "zoominfo.com",
}
_FREEMAIL = {
    "aol.com",
    "aol.de",
    "aol.it",
    "gmail.com",
    "gmx.at",
    "gmx.ch",
    "gmx.com",
    "gmx.de",
    "gmx.it",
    "gmx.net",
    "googlemail.com",
    "hotmail.com",
    "hotmail.de",
    "hotmail.it",
    "icloud.com",
    "libero.it",
    "live.com",
    "live.de",
    "live.it",
    "mail.com",
    "me.com",
    "outlook.com",
    "outlook.de",
    "outlook.it",
    "proton.me",
    "protonmail.com",
    "tiscali.it",
    "virgilio.it",
    "web.de",
    "yahoo.com",
    "yahoo.de",
    "yahoo.it",
}
_URL_SHORTENER = {
    "bit.ly",
    "buff.ly",
    "cutt.ly",
    "goo.gl",
    "is.gd",
    "linktr.ee",
    "ow.ly",
    "rb.gy",
    "rebrand.ly",
    "shorturl.at",
    "t.co",
    "tiny.cc",
    "tinyurl.com",
}
_FREE_HOSTING = {
    "000webhostapp.com",
    "angelfire.com",
    "jimdosite.com",
    "neocities.org",
    "site123.me",
    "surge.sh",
    "tripod.com",
    "webnode.com",
    "weebly.com",
    "wixsite.com",
    "wordpress.com",
}
_POLICY = (
    (_HOSTED_ATS, DomainReject.HOSTED_ATS),
    (_JOB_BOARD, DomainReject.JOB_BOARD),
    (_SOCIAL, DomainReject.SOCIAL),
    (_DIRECTORY, DomainReject.DIRECTORY),
    (_FREEMAIL, DomainReject.FREEMAIL),
    (_URL_SHORTENER, DomainReject.URL_SHORTENER),
    (_FREE_HOSTING, DomainReject.FREE_HOSTING),
)


def _sotto(host: str, radice: str) -> bool:
    return host == radice or host.endswith("." + radice)


def _parse_host(value: object) -> tuple[str | None, DomainReject | None]:
    if not isinstance(value, str):
        return None, DomainReject.INVALID_INPUT
    if not value or not value.strip():
        return None, DomainReject.EMPTY
    if any(c.isspace() for c in value) or "\\" in value:
        return None, DomainReject.INVALID_INPUT
    if "://" not in value and not value.startswith("//"):
        try:
            ipaddress.ip_address(value)
            return value.lower(), DomainReject.IP_ADDRESS
        except ValueError:
            pass
        scheme = re.match(r"^([a-z][a-z0-9+.-]*):", value, re.IGNORECASE)
        if (scheme and "." not in scheme.group(1)
                and scheme.group(1).lower() not in {"http", "https"}):
            return None, DomainReject.UNSUPPORTED_SCHEME
    try:
        candidate = value if "://" in value or value.startswith("//") else "//" + value
        parts = urlsplit(candidate)
        if parts.scheme and parts.scheme not in {"http", "https"}:
            return None, DomainReject.UNSUPPORTED_SCHEME
        if parts.username is not None or parts.password is not None:
            return None, DomainReject.CREDENTIALS
        if parts.port is not None or parts.netloc.endswith(":"):
            return None, DomainReject.UNSUPPORTED_PORT
        host = parts.hostname
    except ValueError as exc:
        if "port" in str(exc).lower():
            return None, DomainReject.UNSUPPORTED_PORT
        return None, DomainReject.MALFORMED_HOST
    if not host or any(not label for label in host.split(".")):
        return None, DomainReject.MALFORMED_HOST
    if host.isascii() and (len(host) > 253 or any(len(label) > 63 for label in host.split("."))):
        return None, DomainReject.MALFORMED_HOST
    try:
        ipaddress.ip_address(host)
        return host.lower(), DomainReject.IP_ADDRESS
    except ValueError:
        pass
    try:
        host = host.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return None, DomainReject.INVALID_IDNA
    if len(host) > 253 or any(not _LABEL_RX.fullmatch(label) for label in host.split(".")):
        return None, DomainReject.MALFORMED_HOST
    return host, None


def normalize_source_host(value: object) -> str | None:
    """Restituisce l'host completo ASCII, senza applicare policy o ridurlo all'eTLD+1."""
    host, reject = _parse_host(value)
    return host if reject is None else None


def inspect_domain(value: object) -> DomainResult:
    """Ispeziona un URL o dominio e restituisce l'eTLD+1 oppure il rifiuto."""
    host, reject = _parse_host(value)
    if reject is not None:
        return DomainResult(host=host, reject=reject)
    assert host is not None
    if any(_sotto(host, board) for board in _HOSTED_ATS_EXACT):
        return DomainResult(host=host, reject=DomainReject.HOSTED_ATS)
    if _sotto(host, "linkedin.com"):
        candidate = value if "://" in value or value.startswith("//") else "//" + value
        if _LINKEDIN_RX.match(unquote(urlsplit(candidate).path).lower()):
            return DomainResult(host=host, reject=DomainReject.JOB_BOARD)
    for radici, motivo in _POLICY:
        if any(_sotto(host, radice) for radice in radici):
            return DomainResult(host=host, reject=motivo)
    estratto = _ESTRATTORE(host)
    if estratto.is_private:
        return DomainResult(host=host, reject=DomainReject.PRIVATE_SUFFIX)
    if not estratto.domain or not estratto.suffix:
        return DomainResult(host=host, reject=DomainReject.UNKNOWN_PUBLIC_SUFFIX)
    return DomainResult(
        domain=estratto.top_domain_under_public_suffix.lower(),
        host=host,
    )


def normalize_company_domain(value: object) -> str | None:
    """Restituisce l'eTLD+1 ASCII di un dominio aziendale accettato, altrimenti None."""
    return inspect_domain(value).domain


__all__ = [
    "DomainReject",
    "DomainResult",
    "inspect_domain",
    "normalize_company_domain",
    "normalize_source_host",
]
