"""Normalizzazione offline dei domini aziendali."""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import unquote, urlsplit

from tldextract import TLDExtract

_ESTRATTORE = TLDExtract(
    suffix_list_urls=(),
    cache_dir=None,
    include_psl_private_domains=True,
)
_LABEL_RX = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_BOARD_ESATTI = {
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "jobs.lever.co",
    "jobs.ashbyhq.com",
}
_BOARD_SOTTO = (
    "myworkdayjobs.com",
    "icims.com",
    "recruitee.com",
    "workable.com",
    "bamboohr.com",
    "personio.de",
    "personio.com",
    "smartrecruiters.com",
    "taleo.net",
    "oraclecloud.com",
    "successfactors.com",
)
_BOARD_RADICI = {"myworkdayjobs.com", "applytojob.com", "taleo.net"}
_SOCIAL = {
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "youtube.com",
}
_LINKEDIN_RX = re.compile(r"^/(?:company|showcase|school|jobs)(?:/|$)", re.IGNORECASE)
_WEBMAIL = {
    "aol.com",
    "gmail.com",
    "googlemail.com",
    "hotmail.com",
    "icloud.com",
    "live.com",
    "mail.com",
    "me.com",
    "outlook.com",
    "proton.me",
    "protonmail.com",
    "yahoo.com",
}
_SHORTENER = {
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
_HOSTING_GRATUITO = {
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
_RADICI_BLOCCATE = _BOARD_RADICI | _SOCIAL | _WEBMAIL | _SHORTENER | _HOSTING_GRATUITO


def _sotto(host: str, radice: str) -> bool:
    return host == radice or host.endswith("." + radice)


def _host_path_bloccato(host: str, path: str) -> bool:
    if any(_sotto(host, b) for b in _BOARD_ESATTI):
        return True
    if any(host.endswith("." + b) for b in _BOARD_SOTTO):
        return True
    if any(_sotto(host, s) for s in _SOCIAL):
        return True
    return _sotto(host, "linkedin.com") and bool(_LINKEDIN_RX.match(path))


def normalizza_dominio(valore: object) -> str | None:
    """Restituisce l'eTLD+1 ASCII di un URL o dominio aziendale, altrimenti None."""
    if not isinstance(valore, str) or not valore:
        return None
    if any(c.isspace() for c in valore) or "@" in valore or "\\" in valore:
        return None
    try:
        parti = urlsplit(valore if "://" in valore or valore.startswith("//") else "//" + valore)
        if parti.scheme and parti.scheme not in {"http", "https"}:
            return None
        if parti.username is not None or parti.password is not None or parti.port is not None:
            return None
        host = parti.hostname
    except ValueError:
        return None
    if not host or parti.netloc.endswith(":") or host.startswith(".") or host.endswith("."):
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    try:
        host = host.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return None
    if len(host) > 253 or any(not _LABEL_RX.fullmatch(label) for label in host.split(".")):
        return None
    if _host_path_bloccato(host, unquote(parti.path).lower()):
        return None
    estratto = _ESTRATTORE(host)
    if not estratto.domain or not estratto.suffix:
        return None
    radice = estratto.top_domain_under_public_suffix.lower()
    if estratto.is_private or radice in _RADICI_BLOCCATE:
        return None
    return radice
