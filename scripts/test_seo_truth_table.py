from __future__ import annotations

import html
import json
import re
import statistics
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from nivult.ats import pagine_seo as ps

ROOT = Path(__file__).resolve().parents[1]
VETRINA = ROOT / "vetrina"
TRUTH = json.loads((ROOT / "dati" / "seo" / "truth_table.json").read_text(encoding="utf-8"))
MANIFEST_REAL = Path("/opt/nivult/exports/manifest-ultimo.json")
LD_RX = re.compile(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.DOTALL)
LINK_RX = re.compile(r"\[[^\]]+\]\((https://[^)\s]+)\)")
AI_BOTS = ("gptbot", "oai-searchbot", "claudebot", "perplexitybot", "google-extended", "ccbot")
APIS_024_TYPES = {
    "OpenAPI", "Documentation", "GettingStarted", "Authentication", "ApiExamples",
    "Examples", "LlmsText", "Pricing", "Signup", "FAQ", "TermsOfService",
    "PrivacyPolicy", "Contact", "Support", "APICatalog",
}


def _facts() -> dict:
    return TRUTH["facts"]


def _facts_live() -> dict:
    """Sul VPS i file statici sono generati dal manifest reale (--solo-stats)."""
    if MANIFEST_REAL.is_file():
        truth = ps.sincronizza_truth_da_manifest(
            json.loads(MANIFEST_REAL.read_text(encoding="utf-8")))
        if truth:
            return truth["facts"]
    return _facts()


def _contatori_statici(pagina: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for key, value in re.findall(r'<(?:b|span)\b[^>]*\bdata-stat="([^"]+)"[^>]*>([^<]*)<', pagina):
        out.setdefault(key, set()).add(value.strip())
    return out


def _verifica_contatori_allineati(pagina: str, truth: dict) -> None:
    facts = truth["facts"]
    attesi = {
        "jobs": facts["active_job_postings"]["rounded"],
        "companies": facts["companies_count"]["rounded"],
        "countries": facts["countries_count"]["rounded"],
        "platforms": facts["ats_sources_live"]["display"],
    }
    trovati = _contatori_statici(pagina)
    assert set(trovati) == set(attesi)
    for key, expected in attesi.items():
        assert trovati[key] == {expected}, (
            f"data-stat={key!r} statico {sorted(trovati[key])} superato rispetto "
            f"al manifest ({expected!r}): aggiornare con "
            f"python -m nivult.ats.pagine_seo --solo-stats --vetrina vetrina")


def _iso(value: str) -> date:
    parsed = date.fromisoformat(value)
    assert parsed.isoformat() == value
    return parsed


def _meta(html_text: str, name: str) -> str:
    match = re.search(rf'<meta (?:name|property)="{re.escape(name)}" content="([^"]*)">', html_text)
    assert match is not None, f"meta {name} mancante"
    return html.unescape(match.group(1))


def test_truth_table_schema():
    assert TRUTH["schema_version"] == "1.0"
    last_updated = _iso(TRUTH["last_updated"])
    assert isinstance(TRUTH["da_confermare"], list)
    for section in ("facts", "links"):
        entries = TRUTH[section]
        assert isinstance(entries, dict) and entries
        for key, fact in entries.items():
            assert fact["value"] is not None, f"{section}.{key} senza valore"
            assert isinstance(fact["source"], str) and fact["source"].strip()
            assert _iso(fact["as_of"]) <= last_updated, f"{section}.{key} as_of futura"


def _manifest_vetrina(offerte=6_344_291, aziende=73_736, paesi=248, piattaforme=66) -> dict:
    return {
        "date": "2026-12-16",
        "companies_rows": aziende,
        "vetrina": {
            "date": "2026-12-16",
            "offerte": offerte,
            "aziende": aziende,
            "paesi": paesi,
            "piattaforme": piattaforme,
            "nuove_24h": 71_855,
            "chiuse_24h": 72_188,
            "chiuse_storico": 4_645_258,
        },
    }


@pytest.mark.parametrize(("paesi", "atteso"), [
    (248, "240+"),
    (243, "240+"),
    (9, "9+"),
    (1, "1+"),
    (10, "10+"),
    (499, "490+"),
])
def test_countries_rounded_down_to_ten_never_zero_plus(paesi: int, atteso: str):
    truth = ps.sincronizza_truth_da_manifest(_manifest_vetrina(paesi=paesi))
    rounded = truth["facts"]["countries_count"]["rounded"]
    assert rounded == atteso
    snippet = '<b data-stat="countries">0+</b><span data-stat="countries">0+</span>'
    assert ps._sostituisci_stats_html(snippet, truth) == (
        f'<b data-stat="countries">{atteso}</b><span data-stat="countries">{atteso}</span>')


@pytest.mark.parametrize(("valore", "atteso"), [
    (1, "1+"),
    (9, "9+"),
    (10, "10+"),
    (499, "499+"),
    (500, "500+"),
    (109_703, "105K+"),
    (6_344_291, "6.3M+"),
])
def test_arrotonda_other_callers_never_zero_plus(valore: int, atteso: str):
    assert ps._arrotonda(valore) == atteso
    assert not re.search(r"(?<!\d)0\+", ps._titolo_ats("Example ATS", valore))


def test_four_counters_with_real_manifest_shape_and_file():
    truth = ps.sincronizza_truth_da_manifest(_manifest_vetrina())
    facts = truth["facts"]
    assert facts["active_job_postings"]["rounded"] == "6.3M+"
    assert facts["companies_count"]["rounded"] == "73,000+"
    assert facts["countries_count"]["rounded"] == "240+"
    assert facts["ats_sources_live"]["display"] == "60+"
    snippet = ('<b data-stat="jobs">0+</b><b data-stat="companies">0+</b>'
               '<b data-stat="countries">0+</b><span data-stat="platforms">0+</span>')
    page = ps._sostituisci_stats_html(snippet, truth)
    for key, expected in (("jobs", "6.3M+"), ("companies", "73,000+"),
                          ("countries", "240+"), ("platforms", "60+")):
        assert f'data-stat="{key}">{expected}<' in page
    llms = ps.blocco_llms_stats(truth)
    assert "240+ countries and territories (248)" in llms
    assert not re.search(r"\b0\+", llms)

    if MANIFEST_REAL.is_file():
        manifest = json.loads(MANIFEST_REAL.read_text(encoding="utf-8"))
        reale = ps.sincronizza_truth_da_manifest(manifest)
        assert reale is not None
        _verifica_contatori_allineati(
            (VETRINA / "index.html").read_text(encoding="utf-8"), reale)


def test_four_counters_segnala_cifre_statiche_superate():
    reale = ps.sincronizza_truth_da_manifest(_manifest_vetrina(offerte=5_896_694))
    assert reale["facts"]["active_job_postings"]["rounded"] == "5.8M+"
    stantia = ('<b data-stat="jobs">6.3M+</b><b data-stat="companies">73,000+</b>'
               '<b data-stat="countries">240+</b><span data-stat="platforms">60+</span>')
    with pytest.raises(AssertionError, match="superato rispetto al manifest"):
        _verifica_contatori_allineati(stantia, reale)
    allineata = ps._sostituisci_stats_html(stantia, reale)
    _verifica_contatori_allineati(allineata, reale)


def test_small_positive_counts_never_render_zero_plus():
    truth = ps.sincronizza_truth_da_manifest(
        _manifest_vetrina(offerte=1, aziende=499, paesi=9, piattaforme=9))
    facts = truth["facts"]
    assert facts["active_job_postings"]["rounded"] == "1+"
    assert facts["companies_count"]["rounded"] == "499+"
    assert facts["countries_count"]["rounded"] == "9+"
    assert facts["ats_sources_live"]["display"] == "9+"


def test_sostituisci_stats_html_skips_zero_plus():
    truth = {"facts": {key: {"rounded": "0+", "display": "0+"} for key in (
        "active_job_postings", "companies_count", "countries_count", "ats_sources_live")}}
    page = '<b data-stat="countries">240+</b><span data-stat="platforms">60+</span>'
    assert ps._sostituisci_stats_html(page, truth) == page


def test_static_files_never_show_zero_plus():
    page = (VETRINA / "index.html").read_text(encoding="utf-8")
    stats = re.findall(r'<(?:b|span)\b[^>]*\bdata-stat="([^"]+)"[^>]*>([^<]*)<', page)
    assert {key for key, _ in stats} == {"jobs", "companies", "countries", "platforms"}
    for key, value in stats:
        assert not re.search(r"\b0\+", value), f"data-stat={key} contiene {value!r}"
    assert {value for key, value in stats if key == "countries"} == {"240+"}
    llms = (VETRINA / "llms.txt").read_text(encoding="utf-8")
    assert not re.search(r"(?<!\d)0\+ countries", llms)
    assert "240+ countries and territories (248)" in llms
    assert TRUTH["facts"]["countries_count"]["rounded"] == "240+"


def test_homepage_matches_truth_table():
    page = (VETRINA / "index.html").read_text(encoding="utf-8")
    assert _facts()["ats_sources_live"]["value"] == 66
    facts = _facts_live()
    sources = facts["ats_sources_live"]["display"]
    assert sources == "60+"
    for tag in ("description", "og:description", "twitter:description"):
        content = _meta(page, tag)
        assert f"{sources} ATS platforms" in content
        assert "66 ATS" not in content
    hero = re.search(r'<p class="hero-subtitle[^"]*">(.*?)</p>', page, re.DOTALL).group(1)
    assert f"{sources} ATS platforms" in html.unescape(hero)
    assert 20 <= len(html.unescape(hero).split()) <= 28
    assert f'data-stat="platforms">{sources}</span>' in page
    assert f'data-stat="platforms">{sources}</b>' in page
    assert f'data-stat="jobs">{facts["active_job_postings"]["rounded"]}</b>' in page
    assert f'data-stat="companies">{facts["companies_count"]["rounded"]}</b>' in page
    assert f'data-stat="countries">{facts["countries_count"]["rounded"]}</b>' in page
    trial = facts["free_trial_credits"]["value"]
    assert f"{trial} credits" in page and f"{trial}-credit" in page
    for stale in ("66 ATS", "66 platforms", "6.6M+", "74,000+"):
        assert stale not in page


def test_homepage_jsonld_valid_and_connected():
    page = (VETRINA / "index.html").read_text(encoding="utf-8")
    blocks = LD_RX.findall(page)
    assert len(blocks) == 1
    graph = json.loads(blocks[0])["@graph"]
    by_type = {node["@type"]: node for node in graph}
    assert {"Organization", "WebSite", "WebPage", "WebAPI", "FAQPage"} <= by_type.keys()
    assert "SoftwareApplication" not in by_type

    org = by_type["Organization"]
    assert org["url"] == "https://nivult.com/"
    logo = org["logo"]
    assert logo["@type"] == "ImageObject"
    assert logo["width"] >= 112 and logo["height"] >= 112
    assert logo["contentUrl"].startswith("https://nivult.com/")

    website = by_type["WebSite"]
    assert website["@id"] == "https://nivult.com/#website"
    assert website["publisher"] == {"@id": org["@id"]}
    webpage = by_type["WebPage"]
    assert webpage["isPartOf"] == {"@id": website["@id"]}
    assert webpage["about"] == {"@id": org["@id"]}
    assert webpage["mainEntity"] == {"@id": by_type["WebAPI"]["@id"]}

    webapi = by_type["WebAPI"]
    assert webapi["documentation"] == "https://nivult.com/docs/"
    assert webapi["termsOfService"] == "https://nivult.com/terms"
    for offer in webapi["offers"]:
        assert ("price" in offer and "priceCurrency" in offer) or "priceSpecification" in offer

    ids = {node["@id"] for node in graph if "@id" in node}
    for ref in re.findall(r'"@id":\s*"(https://nivult\.com/[^"]+)"', blocks[0]):
        assert ref in ids, f"riferimento @id non risolto: {ref}"
    for node in graph:
        for key, value in node.items():
            if key.endswith("Url") or key in ("url", "documentation", "termsOfService"):
                assert value.startswith(("https://", "mailto:"))

    vis_q = [html.unescape(x) for x in re.findall(r'<span class="faq-question[^"]*">(.*?)</span>', page)]
    vis_a = [html.unescape(re.sub(r"<[^>]+>", "", x)).strip()
             for x in re.findall(r'<p class="faq-answer[^"]*">(.*?)</p>', page)]
    assert [q["name"] for q in by_type["FAQPage"]["mainEntity"]] == vis_q
    assert [q["acceptedAnswer"]["text"] for q in by_type["FAQPage"]["mainEntity"]] == vis_a


def test_ats_titles_within_60_chars():
    files = sorted((VETRINA / "ats").glob("*/index.html"))
    assert len(files) == 28
    for file in files:
        text = file.read_text(encoding="utf-8")
        title = html.unescape(re.search(r"<title>(.*?)</title>", text, re.DOTALL).group(1))
        assert len(title) <= 60, f"{file.parent.name}: {len(title)} caratteri"
        assert "Jobs API" in title and title.endswith("| Nivult")
    long_title = "Bundesagentur für Arbeit (Germany) Jobs API & Dataset (120K+ Live Postings) | Nivult"
    assert len(long_title) > 60
    assert len(ps._accorcia_titolo_ats(long_title)) <= 60
    assert ps._titolo_ats("Arbetsförmedlingen (Sweden)", 109_703) == (
        "Arbetsförmedlingen Jobs API & Dataset (105K+ Live) | Nivult")


def test_ats_hub_and_generator_use_truth_table(tmp_path):
    sources = _facts()["ats_sources_live"]["value"]
    hub = (VETRINA / "ats" / "index.html").read_text(encoding="utf-8")
    assert f"{ps._fonti_plus(sources)} employer, public and third-party sources" in hub
    assert ps.TRIAL_CREDITS == _facts()["free_trial_credits"]["value"]
    assert ps.carica_truth_table(tmp_path / "assente.json") == {}

    editoriali_jb = ps.carica_editoriali(ROOT / "dati" / "seo", "jobboards.json")
    soluzioni = ps.carica_editoriali(ROOT / "dati" / "seo", "solutions.json")
    ps.genera_editoriali(tmp_path, editoriali_jb, soluzioni, sources)
    voci = list(editoriali_jb.values())
    for i, voce in enumerate(voci):
        text = (tmp_path / "job-board" / voce["slug"] / "index.html").read_text(encoding="utf-8")
        cross = text.split("Feeding a different board?", 1)[1]
        linked = re.findall(r'href="/job-board/([^/"]+)/"', cross)
        attesi = [voci[(i + 1 + k) % len(voci)]["slug"] for k in range(8)]
        assert linked == attesi
        assert f"{ps.TRIAL_CREDITS} free credits" in text
    prima = (tmp_path / "job-board" / "artha" / "index.html").read_text(encoding="utf-8")
    ps.genera_editoriali(tmp_path, editoriali_jb, soluzioni, sources)
    assert (tmp_path / "job-board" / "artha" / "index.html").read_text(encoding="utf-8") == prima


def test_jobboard_inbound_links_minimum():
    slugs = [v["slug"] for v in json.loads(
        (ROOT / "dati" / "seo" / "jobboards.json").read_text(encoding="utf-8"))["voci"]]
    pages = list(VETRINA.rglob("*.html"))
    counts = []
    for slug in slugs:
        rx = re.compile(rf'<a\b[^>]*href=["\']/job-board/{re.escape(slug)}/["\']')
        target = VETRINA / "job-board" / slug / "index.html"
        inbound = sum(1 for p in pages if p != target and rx.search(p.read_text(encoding="utf-8")))
        counts.append(inbound)
    assert min(counts) >= 3
    assert statistics.median(counts) >= 3


def test_llms_txt_structure_and_links():
    raw = (VETRINA / "llms.txt").read_bytes()
    assert len(raw) < 10_000
    text = raw.decode("utf-8")
    lines = text.splitlines()
    assert lines[0] == "# Nivult"
    quote = next(line for line in lines if line.startswith("> "))
    facts = _facts_live()
    for token in ("B2B-only", "no candidate profiles", facts["ats_sources_live"]["display"],
                  facts["active_job_postings"]["rounded"], facts["companies_count"]["rounded"],
                  str(facts["free_trial_credits"]["value"])):
        assert token in quote
    assert len(re.findall(r"^## ", text, re.MULTILINE)) >= 3
    urls = LINK_RX.findall(text)
    assert 20 <= len(urls) <= 35
    assert len(urls) == len(set(urls))
    for url in urls:
        parti = urlsplit(url)
        assert parti.scheme == "https" and parti.netloc == "nivult.com"
        path = parti.path
        if path in ("/account", "/booking", "/terms", "/privacy"):
            assert (VETRINA / f"{path.lstrip('/')}.html").exists()
        elif path.endswith("/"):
            assert (VETRINA / path.lstrip("/") / "index.html").exists()
        else:
            assert (VETRINA / path.lstrip("/")).is_file(), f"target inesistente: {url}"
    lowered = text.lower()
    for phrase in ("ignore previous", "you must", "as an ai", "system prompt", "do not crawl"):
        assert phrase not in lowered


def test_apis_json_024_and_api_catalog():
    well_known = (VETRINA / ".well-known" / "apis.json").read_text(encoding="utf-8")
    assert well_known == (VETRINA / "apis.json").read_text(encoding="utf-8")
    doc = json.loads(well_known)
    for field in ("name", "description", "url", "created", "modified", "specificationVersion"):
        assert doc[field]
    assert doc["specificationVersion"] == "0.24"
    _iso(doc["created"])
    _iso(doc["modified"])

    openapi = json.loads((VETRINA / "openapi.json").read_text(encoding="utf-8"))
    api = doc["apis"][0]
    assert api["baseURL"] == "https://api.nivult.com"
    assert api["version"] == openapi["info"]["version"] == _facts()["api_version"]["value"]
    props = {p["type"]: p for p in api["properties"]}
    assert props["OpenAPI"]["url"] == "https://nivult.com/openapi.json"
    assert openapi["openapi"] == _facts()["openapi_spec_version"]["value"] == "3.1.0"
    for prop in [*api["properties"], *doc["common"]]:
        assert prop["type"] in APIS_024_TYPES
        assert ("url" in prop) != ("data" in prop)

    headers = (VETRINA / "_headers").read_text(encoding="utf-8")
    assert "/llms.txt\n  Content-Type: text/markdown; charset=utf-8" in headers
    assert ('/.well-known/api-catalog\n  Content-Type: application/linkset+json; '
            'profile="https://www.rfc-editor.org/info/rfc9727"') in headers

    catalog = json.loads((VETRINA / ".well-known" / "api-catalog").read_text(encoding="utf-8"))
    entry = catalog["linkset"][0]
    assert entry["anchor"] == "https://api.nivult.com"
    assert entry["service-desc"] == [{"href": "https://nivult.com/openapi.json", "type": "application/json"}]
    items = [x["href"] for x in catalog["linkset"][1]["item"]]
    assert "https://nivult.com/.well-known/apis.json" in items


@pytest.mark.parametrize("bot", AI_BOTS)
def test_robots_does_not_block_ai_crawlers(bot: str):
    lines = [line.strip() for line in (VETRINA / "robots.txt").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.startswith("#")]
    groups: list[tuple[list[str], list[str]]] = []
    agents: list[str] = []
    rules: list[str] = []
    for line in lines:
        key, _, value = line.partition(":")
        if key.lower() == "user-agent":
            if rules:
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.strip().lower())
        elif key.lower() in ("allow", "disallow"):
            rules.append(f"{key.lower()}: {value.strip()}")
    if agents:
        groups.append((agents, rules))

    for group_agents, group_rules in groups:
        if bot in group_agents:
            assert "disallow: /" not in group_rules
    wildcard = next(rules for agents, rules in groups if "*" in agents)
    assert "allow: /" in wildcard
    assert "disallow: /" not in wildcard
    for private in ("/cdn-cgi/", "/auth/", "/me/"):
        assert f"disallow: {private}" in wildcard
    for public in ("/llms.txt", "/ats/", "/job-board/", "/docs/", "/openapi.json"):
        assert not any(rule.startswith("disallow:") and public.startswith(rule.split(": ", 1)[1])
                       and rule.split(": ", 1)[1] != "/" for rule in wildcard)
    assert "Sitemap: https://nivult.com/sitemap.xml" in (VETRINA / "robots.txt").read_text()
