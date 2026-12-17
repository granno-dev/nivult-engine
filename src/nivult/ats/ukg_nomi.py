from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import httpx

from .company_names import nome_valido, pulisci

_SPORCO = re.compile(
    r"(?:/|jobboard|https?://)|^[A-Z]{2,4}[0-9]{3,4}|"
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def nome_sporco(nome: str | None, slug: str | None = None) -> bool:
    return not nome_valido(nome, "ukg", slug) or bool(_SPORCO.search(nome.strip()))


def nome_da_slug(slug: str | None) -> str | None:
    if not slug or _SPORCO.search(slug):
        return None
    return slug.replace("-", " ").title()


def pulisci_nome(nome: str | None, slug: str | None = None) -> str | None:
    if not nome:
        return None
    n = re.sub(r"\s+", " ", nome).strip(" \t\r\n-|–—")
    if not n or _SPORCO.search(n):
        return None
    return pulisci(n, "ukg", slug)


def _dominio(url: str | None) -> str | None:
    if not url:
        return None
    try:
        host = (urlsplit(url if "://" in url else "https://" + url).hostname or "").lower()
    except ValueError:
        return None
    host = host.removeprefix("www.")
    if "." not in host or host in {"ultipro.com", "ukg.net", "ukg.com"}:
        return None
    return host


def _nome_home(html: str, slug: str | None = None) -> str | None:
    for tag in re.findall(r"<meta[^>]+og:site_name[^>]*>", html, re.IGNORECASE):
        contenuto = re.search(r"content\s*=\s*\"([^\"]+)\"", tag, re.IGNORECASE)
        if not contenuto:
            contenuto = re.search(r"content\s*=\s*'([^']+)'", tag, re.IGNORECASE)
        if contenuto:
            nome = pulisci_nome(contenuto.group(1), slug)
            if nome:
                return nome
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if not title:
        return None
    testo = re.sub(r"<[^>]+>", " ", title.group(1))
    candidato = re.split(r"\s+[|–—]\s+|\s+-\s+", testo, maxsplit=1)[0]
    return pulisci_nome(candidato, slug)


def leggi_board(client: httpx.Client, slug: str, home: bool = True) -> dict:
    url = f"https://recruiting.ultipro.com/{slug}"
    r = client.get(url)
    r.raise_for_status()
    html = r.text
    marker = re.search(r"\bjobBoard\s*:\s*", html)
    board = {}
    if marker:
        try:
            board = json.JSONDecoder().raw_decode(html[marker.end():])[0]
        except (json.JSONDecodeError, TypeError):
            board = {}
    nome = pulisci_nome(board.get("Name"), slug)
    logo = re.search(r"logoHref\s*:\s*['\"]([^'\"]+)", html)
    dominio = _dominio(logo.group(1) if logo else None)
    if not nome and dominio and home:
        try:
            pagina = client.get(f"https://{dominio}")
            if pagina.status_code == 200:
                nome = _nome_home(pagina.text, slug)
        except httpx.HTTPError:
            pass
    return {"company_name": nome, "site_domain": dominio,
            "board_name": board.get("Name")}
