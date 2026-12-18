#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VETRINA_SEO_DEFAULT = Path(os.environ.get(
    "NIVULT_VETRINA_SEO_DIR", "/mnt/HC_Volume_106941692/vetrina-seo"))
LD_RX = re.compile(r'<script type="application/ld\+json">\s*(.*?)\s*</script>', re.DOTALL)
PRE_RX = re.compile(r"<pre[^>]*>(.*?)</pre>", re.DOTALL)
REST_RX = re.compile(r"(?<![^\W_])REST(?:\s+API|ful)?(?![^\W_])")
PLACEHOLDER_RX = re.compile(
    r"(?:\d+\s+locations?|multiple locations|various locations|several locations)",
    re.IGNORECASE,
)
SOLUTION_SLUGS = (
    "technographics", "b2b-lead-generation", "recruiting-intelligence",
    "job-market-data-api",
)
NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _records(text: str) -> list[dict]:
    records = []
    for block in PRE_RX.findall(text):
        plain = html.unescape(re.sub(r"<[^>]+>", "", block)).strip()
        if not plain.startswith("{"):
            continue
        try:
            value = json.loads(plain)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and {"title", "company", "ats"} <= value.keys():
            records.append(value)
    return records


def _visible_words(text: str) -> int:
    body = text.split("<body", 1)[-1]
    body = re.sub(r"<(script|style)\b.*?</\1>", " ", body, flags=re.DOTALL | re.IGNORECASE)
    body = re.sub(r"<(nav|footer)\b.*?</\1>", " ", body, flags=re.DOTALL | re.IGNORECASE)
    body = re.sub(r'<a href="#main-content".*?</a>', " ", body, flags=re.DOTALL)
    plain = html.unescape(re.sub(r"<[^>]+>", " ", body))
    return len(re.findall(r"\b[\w’'-]+\b", plain))


def _sitemap(path: Path) -> dict[str, str | None]:
    root = ET.parse(path).getroot()
    return {node.find("s:loc", NS).text: node.findtext("s:lastmod", default=None, namespaces=NS)
            for node in root.findall("s:url", NS)}


def _jsonld(text: str) -> list[dict]:
    return [json.loads(block) for block in LD_RX.findall(text)]


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit statico delle pagine SEO Nivult")
    parser.add_argument("--vetrina", type=Path, default=VETRINA_SEO_DEFAULT,
                        help="vetrina generata da verificare (default: "
                             "/mnt/HC_Volume_106941692/vetrina-seo o NIVULT_VETRINA_SEO_DIR)")
    parser.add_argument("--dati", type=Path, default=ROOT / "dati" / "seo")
    args = parser.parse_args()
    root = args.vetrina
    if not root.is_dir():
        print(f"FAIL vetrina SEO non trovata: {root} — lancia prima nivult.ats.pagine_seo",
              file=sys.stderr)
        return 1
    failures: list[str] = []

    def check(condition: bool, message: str) -> None:
        if not condition:
            failures.append(message)

    def social(text: str, label: str) -> None:
        check('property="og:image"' in text, f"{label}: og:image mancante")
        check('name="twitter:image"' in text, f"{label}: twitter:image mancante")
        check('href="/#query-widget"' in text, f"{label}: live query CTA mancante")
        check('href="/account"' in text, f"{label}: account CTA mancante")
        check('<meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">' in text,
              f"{label}: meta robots avanzato mancante")
        check('aria-label="Primary navigation"' in text, f"{label}: navigation label mancante")
        check("Skip to main content" in text, f"{label}: skip-link mancante")
        check(text.count('<main id="main-content">') == 1 and text.count("</main>") == 1,
              f"{label}: main non bilanciato")
        check('<div class="hidden lg:flex items-center gap-6">' in text
              and '<details class="lg:hidden relative">' in text,
              f"{label}: breakpoint tablet non aggiornato")
        check(text.count('width="1684" height="512"') == 1,
              f"{label}: dimensioni logo navbar mancanti")
        check('<li><a href="/docs/" class="hover:text-white transition">API documentation</a></li>' in text,
              f"{label}: API documentation footer mancante")

    files = sorted((root / "ats").glob("*/index.html"))
    check(bool(files), "nessuna pagina ATS trovata")
    hub = (root / "ats/index.html").read_text(encoding="utf-8")
    social(hub, "hub ATS")
    check(not re.search(r"(?<![\d,])1 companies\b", hub), "hub: plurale 1 companies")
    check(hub.count("1 public portal") == 2, "hub: attesi 2 public portal")
    check("export-campione" not in hub, "hub: endpoint legacy")
    for esclusa in ("bundesagentur", "bundesanstellung", "mycareersfuture", "epraca"):
        check(f"/ats/{esclusa}/" not in hub, f"hub: fonte esclusa {esclusa} presente")
    check("77+" not in hub, "hub: vecchio conteggio 77+ presente")

    slugs = []
    dataset_names = []
    dataset_descriptions = []
    for file in files:
        slug = file.parent.name
        slugs.append(slug)
        text = file.read_text(encoding="utf-8")
        social(text, f"ATS {slug}")
        check(not re.search(r"(?<![\d,])1 companies\b", text),
              f"{slug}: plurale 1 companies nella pagina di dettaglio")
        if slug in {"arbetsformedlingen", "francetravail"}:
            check("1 public portal" in text, f"{slug}: public portal mancante")
        for esclusa in ("bundesagentur", "bundesanstellung", "mycareersfuture", "epraca"):
            check(f"/ats/{esclusa}/" not in text, f"{slug}: link a fonte esclusa {esclusa}")
        canonical = f"https://nivult.com/ats/{slug}/"
        check(f'<link rel="canonical" href="{canonical}">' in text, f"{slug}: canonical")
        check("unknown ·" not in text and ">?? ·" not in text,
              f"{slug}: unknown nei Top countries")
        check("export-campione" not in text, f"{slug}: endpoint legacy")
        check("sample-export?type=jobs" in text, f"{slug}: sample-export mancante")
        check("Get the feed on Apify" not in text, f"{slug}: CTA Apify primaria")
        check("Location as posted" not in text, f"{slug}: location placeholder")
        check(not re.search(r">Q\d+<", text), f"{slug}: Wikidata Q-ID")
        check("/ats/bundesanstellung/" not in text, f"{slug}: vecchio slug Bundesagentur")
        check("v1/jobs?ats=bundesanstellung" not in text,
              f"{slug}: vecchio slug nello snippet curl")

        header = text.split("<header", 1)[-1].split("</header>", 1)[0]
        top = header.split("Top countries", 1)[-1]
        for code in re.findall(r">([^<>]+) · [\d,]+</span>", top):
            check(bool(re.fullmatch(r"[A-Z]{2}", code)), f"{slug}: country non ISO-2 {code!r}")
        sample = text.split("Real rows, real links", 1)[-1].split("For developers", 1)[0]
        check(not PLACEHOLDER_RX.search(sample), f"{slug}: location multi-sede")

        scripts = LD_RX.findall(text)
        check(len(scripts) == 1, f"{slug}: {len(scripts)} blocchi JSON-LD")
        if len(scripts) == 1:
            try:
                graph = {x["@type"]: x for x in json.loads(scripts[0])["@graph"]}
                check({"BreadcrumbList", "Dataset", "FAQPage"} <= graph.keys(),
                      f"{slug}: grafo JSON-LD incompleto")
                dataset = graph["Dataset"]
                check(dataset.get("isPartOf", {}).get("@id") == "https://nivult.com/ats/",
                      f"{slug}: Dataset.isPartOf mancante")
                dataset_names.append(dataset.get("name"))
                dataset_descriptions.append(dataset.get("description"))
            except (ValueError, KeyError, TypeError) as exc:
                failures.append(f"{slug}: JSON-LD invalido {exc}")

        records = _records(text)
        check(len(records) <= 1, f"{slug}: troppi record JSON di esempio")
        for record in records:
            skills = record.get("skills") or []
            keys = [s.casefold() for s in skills if isinstance(s, str)]
            check(len(keys) == len(set(keys)), f"{slug}: skills duplicate {skills}")
            check("rest" not in keys or REST_RX.search(record["title"]),
                  f"{slug}: REST senza contesto tecnico")

        card = re.search(rf'<a href="/ats/{slug}/".*?</a>', hub, re.DOTALL)
        check(card is not None, f"{slug}: card hub mancante")
        if card:
            card_text = card.group(0)
            detail_count = re.search(r"([\d,]+) live postings right now", text)
            card_count = re.search(r"([\d,]+) live", card_text)
            check(detail_count and card_count
                  and detail_count.group(1) == card_count.group(1),
                  f"{slug}: conteggio hub/scheda diverso")
            detail_date = re.search(
                r'<b[^>]*>(\d+ [A-Za-z]+ \d{4})</b>\s*<span[^>]*>last refresh', text)
            card_date = re.search(r"last refresh ([^<]+)", card_text)
            check(detail_date and card_date and detail_date.group(1) == card_date.group(1),
                  f"{slug}: data hub/scheda diversa")
    check(len(set(dataset_names)) == len(files), "Dataset ATS: name non univoci")
    check(len(set(dataset_descriptions)) == len(files), "Dataset ATS: description non univoche")

    homepage = (root / "index.html").read_text(encoding="utf-8")
    check("export-campione" not in homepage, "homepage: endpoint legacy")
    check(homepage.count("sample-export?type=jobs") >= 1, "homepage: sample jobs mancante")
    check("sample-export?type=companies" in homepage, "homepage: sample companies mancante")
    check('data-stat="platforms"' in homepage
          and "source platforms, including ATS, public employment and third-party job portals" in homepage,
          "homepage: dicitura fonti dinamica non allineata")
    check("77+" not in homepage and "6.4M+" not in homepage,
          "homepage: vecchi conteggi 77+ o 6.4M+ presenti")
    check('href="/solutions/"' in homepage, "homepage: link solutions mancante")
    expected_footer = re.search(r"<footer\b.*?</footer>", homepage, re.DOTALL)
    check(expected_footer is not None, "homepage: footer 4x4 mancante")
    if expected_footer:
        for group in ("ats", "job-board", "solutions"):
            for file in sorted((root / group).glob("**/index.html")):
                text = file.read_text(encoding="utf-8")
                footer = re.search(r"<footer\b.*?</footer>", text, re.DOTALL)
                check(footer is not None and footer.group(0) == expected_footer.group(0),
                      f"{file.relative_to(root)}: footer non allineato alla homepage")

    sitemap_ats = _sitemap(root / "sitemap-ats.xml")
    expected = {f"https://nivult.com/ats/{slug}/" for slug in slugs}
    expected.add("https://nivult.com/ats/")
    check(set(sitemap_ats) == expected, "sitemap ATS non allineata o directory orfane")
    check("https://nivult.com/ats/bundesanstellung/" not in sitemap_ats,
          "sitemap: vecchio slug Bundesagentur")

    redirects = (root / "_redirects").read_text(encoding="utf-8")
    for vecchio in ("bundesanstellung", "bundesagentur", "mycareersfuture", "epraca"):
        check(f"/ats/{vecchio}/* /ats/ 301" in redirects,
              f"redirect {vecchio} -> /ats/ mancante")
    check("bundesagentur/ 301" not in redirects,
          "redirect verso pagina Bundesagentur rimossa")

    jobboards = json.loads((args.dati / "jobboards.json").read_text(encoding="utf-8"))["voci"]
    editorial_jb = {v["slug"]: v for v in jobboards}
    jb_sitemap = _sitemap(root / "sitemap-jobboard.xml")
    jb_hub = (root / "job-board/index.html").read_text(encoding="utf-8")
    social(jb_hub, "hub job-board")
    for slug, edit in editorial_jb.items():
        file = root / "job-board" / slug / "index.html"
        check(file.exists(), f"job-board {slug}: HTML mancante")
        if not file.exists():
            continue
        text = file.read_text(encoding="utf-8")
        social(text, f"job-board {slug}")
        words = _visible_words(text)
        check(550 <= words <= 650, f"job-board {slug}: {words} parole, attese 550-650")
        check("Get the feed on Apify" not in text, f"job-board {slug}: Apify primario")
        check("Secondary delivery option" in text, f"job-board {slug}: Apify non secondario")
        check(len(_records(text)) == 1, f"job-board {slug}: record JSON illustrativo mancante")
        blocks = _jsonld(text)
        dataset = next((b for b in blocks if b.get("@type") == "Dataset"), {})
        faq = next((b for b in blocks if b.get("@type") == "FAQPage"), {})
        check(dataset.get("dateModified") == edit["updated_at"],
              f"job-board {slug}: dateModified editoriale errato")
        check(3 <= len(faq.get("mainEntity", [])) <= 4,
              f"job-board {slug}: attese 3-4 FAQ visibili")
        url = f"https://nivult.com/job-board/{slug}/"
        check(jb_sitemap.get(url) == edit["updated_at"],
              f"job-board {slug}: lastmod non editoriale")

    solutions = json.loads((args.dati / "solutions.json").read_text(encoding="utf-8"))["voci"]
    editorial_solutions = {v["slug"]: v for v in solutions}
    check(set(editorial_solutions) == set(SOLUTION_SLUGS), "editoriali solutions non allineati")
    provenance = [v["coverage_note"] for v in solutions]
    domande = [f["q"] for v in solutions for f in v["faqs"]]
    check(len(set(provenance)) == 4, "provenance solutions duplicate")
    check(len(domande) == len(set(domande)) == 16, "FAQ solutions duplicate")
    hub_solutions = (root / "solutions/index.html").read_text(encoding="utf-8")
    social(hub_solutions, "hub solutions")
    check('aria-label="Breadcrumb"' in hub_solutions, "hub solutions: breadcrumb mancante")
    check('<main id="main-content">' in hub_solutions, "hub solutions: main mancante")
    check(hub_solutions.count("Explore workflow →") == 4,
          "hub solutions: link Explore workflow mancanti")
    check("Book a 15-min walk-through" in hub_solutions, "hub solutions: CTA finale mancante")
    for formato in ("REST API", "Filtered JSONL Exports", "Daily Delta Feed"):
        check(formato in hub_solutions, f"hub solutions: formato {formato} mancante")
    hub_blocks = _jsonld(hub_solutions)
    hub_graph = next((b.get("@graph") for b in hub_blocks if b.get("@graph")), [])
    hub_types = {b.get("@type") for b in hub_graph}
    check(hub_types == {"Organization", "WebSite", "CollectionPage", "ItemList", "BreadcrumbList"},
          "hub solutions: entity graph incompleto")
    collection = next((b for b in hub_graph if b.get("@type") == "CollectionPage"), {})
    items = next((b for b in hub_graph if b.get("@type") == "ItemList"), {})
    hub_breadcrumb = next((b for b in hub_graph if b.get("@type") == "BreadcrumbList"), {})
    check(collection.get("@id") == "https://nivult.com/solutions/#webpage"
          and collection.get("isPartOf") == {"@id": "https://nivult.com/#website"},
          "hub solutions: CollectionPage non collegata al WebSite")
    check(collection.get("mainEntity") == {"@id": items.get("@id")}
          and items.get("@id") == "https://nivult.com/solutions/#solutions",
          "hub solutions: ItemList non collegato")
    check(collection.get("breadcrumb") == {"@id": hub_breadcrumb.get("@id")}
          and hub_breadcrumb.get("@id") == "https://nivult.com/solutions/#breadcrumb",
          "hub solutions: breadcrumb non collegato")
    for slug, edit in editorial_solutions.items():
        file = root / "solutions" / slug / "index.html"
        check(file.exists(), f"solutions {slug}: HTML mancante")
        if not file.exists():
            continue
        text = file.read_text(encoding="utf-8")
        social(text, f"solutions {slug}")
        title = html.unescape(re.search(r"<title>(.*?)</title>", text, re.DOTALL).group(1))
        check(title == edit["title"] and len(title) <= 60,
              f"solutions {slug}: title oltre 60 caratteri o non allineato")
        check('href="/docs/"' in text, f"solutions {slug}: link docs mancante")
        check('href="/ats/' in text, f"solutions {slug}: cross-link ATS mancanti")
        check('<main id="main-content">' in text, f"solutions {slug}: main mancante")
        check('<link rel="icon" href="/brand/nivult-n.svg" type="image/svg+xml">' in text,
              f"solutions {slug}: favicon mancante")
        check('<details class="lg:hidden relative">' in text and ">Try live</a>" in text,
              f"solutions {slug}: navigazione mobile incompleta")
        check(f'data-copy-target="curl-{slug}"' in text, f"solutions {slug}: Copy curl mancante")
        check(f'data-copy-target="response-{slug}"' in text,
              f"solutions {slug}: Copy JSON mancante")
        check("Example JSON response" in text, f"solutions {slug}: risposta JSON mancante")
        check(10 <= len(edit["response_example"].splitlines()) <= 14,
              f"solutions {slug}: risposta JSON fuori intervallo 10-14 righe")
        check('<div class="overflow-x-auto">' in text
              and '<th scope="col" class="px-5 py-3">Field</th>' in text
              and '<th scope="col" class="px-5 py-3">Role in workflow</th>' in text
              and text.count('<th scope="row"') == len(edit["filters"]),
              f"solutions {slug}: tabella responsive/accessibile incompleta")
        check("Provenance &amp; data methodology" in text,
              f"solutions {slug}: box provenance mancante")
        check("Editorial review:" not in text, f"solutions {slug}: nota interna visibile")
        check("Book a 15-min walk-through" in text, f"solutions {slug}: CTA finale incompleta")
        for faq in edit["faqs"]:
            check(html.escape(faq["q"]) in text and html.escape(faq["a"]) in text,
                  f"solutions {slug}: FAQ visibile mancante")
        check(text.count('font-mono text-[12px] font-bold text-brand-600">0') == 3,
              f"solutions {slug}: attesi tre scenari")
        blocks = _jsonld(text)
        graph = next((b.get("@graph") for b in blocks if b.get("@graph")), [])
        types = {b.get("@type") for b in graph}
        check(types == {"Organization", "WebSite", "WebPage", "Service", "BreadcrumbList"},
              f"solutions {slug}: entity graph incompleto")
        check("FAQPage" not in types, f"solutions {slug}: FAQPage non consentito")
        canonical = f"https://nivult.com/solutions/{slug}/"
        organization = next((b for b in graph if b.get("@type") == "Organization"), {})
        website = next((b for b in graph if b.get("@type") == "WebSite"), {})
        webpage = next((b for b in graph if b.get("@type") == "WebPage"), {})
        service = next((b for b in graph if b.get("@type") == "Service"), {})
        breadcrumb = next((b for b in graph if b.get("@type") == "BreadcrumbList"), {})
        check(organization.get("@id") == "https://nivult.com/#organization"
              and organization.get("logo") == "https://nivult.com/brand/nivult-n.svg"
              and website.get("publisher") == {"@id": organization.get("@id")},
              f"solutions {slug}: Organization/WebSite non collegati")
        check(webpage.get("@id") == f"{canonical}#webpage"
              and webpage.get("isPartOf") == {"@id": website.get("@id")}
              and webpage.get("mainEntity") == {"@id": service.get("@id")}
              and webpage.get("breadcrumb") == {"@id": breadcrumb.get("@id")},
              f"solutions {slug}: WebPage non collegata")
        check(webpage.get("dateModified") == edit["updated_at"],
              f"solutions {slug}: dateModified editoriale errato")
        check(service.get("@id") == f"{canonical}#service"
              and service.get("provider") == {"@id": organization.get("@id")},
              f"solutions {slug}: Service.provider non collegato")
        check(breadcrumb.get("@id") == f"{canonical}#breadcrumb",
              f"solutions {slug}: BreadcrumbList @id errato")

    sitemap_sito = _sitemap(root / "sitemap-sito.xml")
    required_sito = {"https://nivult.com/docs/", "https://nivult.com/solutions/"} | {
        f"https://nivult.com/solutions/{slug}/" for slug in SOLUTION_SLUGS}
    check(required_sito <= set(sitemap_sito), "sitemap sito: docs o solutions mancanti")
    check("https://nivult.com/account" not in sitemap_sito, "sitemap sito: account presente")
    check("https://nivult.com/booking" not in sitemap_sito, "sitemap sito: booking presente")
    for slug, edit in editorial_solutions.items():
        url = f"https://nivult.com/solutions/{slug}/"
        check(sitemap_sito.get(url) == edit["updated_at"],
              f"solutions {slug}: lastmod sitemap non editoriale")
    for name in ("account.html", "asset-crediti.html"):
        text = (root / name).read_text(encoding="utf-8")
        check('<meta name="robots" content="noindex,follow">' in text,
              f"{name}: noindex,follow mancante")

    if failures:
        for failure in failures:
            print(f"FAIL {failure}", file=sys.stderr)
        return 1
    print(f"OK: {len(files)} ATS, {len(editorial_jb)} job-board, "
          f"{len(editorial_solutions)} solutions, hub, metadati, sitemap e redirect")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
