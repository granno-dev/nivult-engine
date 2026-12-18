import html
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from nivult.ats.pagine_seo import (
    OG_IMAGE,
    SOLUTIONS_LASTMOD,
    _ld_dataset,
    _rinfresca_ats_statico,
    _testa,
    carica_editoriali,
    genera_editoriali,
    genera_sitemap_editoriali,
    pagina_jobboard,
    pulisci_orfani_ats,
    urls_jobboard,
    urls_sito,
)

ROOT = Path(__file__).resolve().parents[1]
DATI = ROOT / "dati" / "seo"
NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _parole(testo: str) -> int:
    body = testo.split("<body", 1)[-1]
    body = re.sub(r"<(script|style)\b.*?</\1>", " ", body, flags=re.DOTALL | re.IGNORECASE)
    body = re.sub(r"<(nav|footer)\b.*?</\1>", " ", body, flags=re.DOTALL | re.IGNORECASE)
    body = re.sub(r'<a href="#main-content".*?</a>', " ", body, flags=re.DOTALL)
    plain = html.unescape(re.sub(r"<[^>]+>", " ", body))
    return len(re.findall(r"\b[\w’'-]+\b", plain))


def _sitemap(percorso: Path) -> dict[str, str | None]:
    root = ET.parse(percorso).getroot()
    return {n.find("s:loc", NS).text: n.findtext("s:lastmod", default=None, namespaces=NS)
            for n in root.findall("s:url", NS)}


def test_template_comune_social_e_conversione():
    pagina = _testa("A distinct title", "A distinct description",
                    "https://nivult.com/example/", [])
    assert f'<meta property="og:image" content="{OG_IMAGE}">' in pagina
    assert f'<meta name="twitter:image" content="{OG_IMAGE}">' in pagina
    assert '<meta name="twitter:card" content="summary_large_image">' in pagina
    assert 'href="/#query-widget"' in pagina
    assert 'href="/account"' in pagina
    assert '<meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">' in pagina
    assert 'aria-label="Primary navigation"' in pagina
    assert 'href="#main-content"' in pagina and "Skip to main content" in pagina
    assert '<main id="main-content">' in pagina
    assert '<div class="hidden lg:flex items-center gap-6">' in pagina
    assert '<details class="lg:hidden relative">' in pagina
    assert '>Pricing</a>' in pagina and '>API docs</a>' in pagina
    assert 'width="1684" height="512"' in pagina


def test_dataset_ats_appartiene_all_hub():
    dataset = _ld_dataset("Greenhouse jobs", "Unique Greenhouse rows",
                          "https://nivult.com/ats/greenhouse/", None, "greenhouse")
    assert dataset["isPartOf"]["@id"] == "https://nivult.com/ats/"
    assert dataset["name"] == "Greenhouse jobs"
    assert dataset["description"] == "Unique Greenhouse rows"


def test_jobboard_lunghezza_cta_e_lastmod_editoriale():
    voci = list(carica_editoriali(DATI, "jobboards.json").values())
    assert len(voci) == 14
    sitemap = dict(urls_jobboard(voci))
    for voce in voci:
        altri = [x for x in voci if x["slug"] != voce["slug"]][:8]
        pagina = pagina_jobboard(voce, altri, 77)
        assert 550 <= _parole(pagina) <= 650, (voce["slug"], _parole(pagina))
        assert 'href="/#query-widget"' in pagina
        assert 'href="/account"' in pagina
        assert "Get the feed on Apify" not in pagina
        assert "Secondary delivery option" in pagina
        assert f'"dateModified": "{voce["updated_at"]}"' in pagina
        assert sitemap[f"https://nivult.com/job-board/{voce['slug']}/"] == voce["updated_at"]


def test_pulizia_orfani_rimuove_solo_directory_non_generate(tmp_path):
    radice = tmp_path / "ats"
    for slug in ("greenhouse", "bundesagentur", "stale"):
        (radice / slug).mkdir(parents=True)
        (radice / slug / "index.html").write_text(slug)
    (radice / "stale" / "vecchio.txt").write_text("orphan")
    pubblicati = [{"slug": "greenhouse"},
                  {"slug": "bundesanstellung", "public_slug": "bundesagentur"}]
    assert pulisci_orfani_ats(tmp_path, pubblicati, dry_run=True) == ["stale"]
    assert (radice / "stale").exists()
    assert pulisci_orfani_ats(tmp_path, pubblicati) == ["stale"]
    assert not (radice / "stale").exists()
    assert (radice / "greenhouse" / "index.html").read_text() == "greenhouse"
    assert (radice / "bundesagentur").exists()


def test_sitemap_statica_esclude_noindex_e_usa_date_editoriali(tmp_path):
    for file in ("index.html", "privacy.html", "terms.html", "docs/index.html",
                 "solutions/index.html", "solutions/technographics/index.html",
                 "solutions/b2b-lead-generation/index.html",
                 "solutions/recruiting-intelligence/index.html",
                 "solutions/job-market-data-api/index.html"):
        path = tmp_path / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<html><head></head></html>")
    (tmp_path / "account.html").write_text(
        '<meta name="robots" content="noindex,follow">')
    urls = dict(urls_sito(tmp_path))
    assert "https://nivult.com/docs/" in urls
    assert "https://nivult.com/account" not in urls
    assert "https://nivult.com/booking" not in urls
    assert {url for url in urls if "/solutions/" in url} == {
        "https://nivult.com/solutions/",
        "https://nivult.com/solutions/technographics/",
        "https://nivult.com/solutions/b2b-lead-generation/",
        "https://nivult.com/solutions/recruiting-intelligence/",
        "https://nivult.com/solutions/job-market-data-api/",
    }
    assert all(date and not date.startswith("2025") for date in urls.values())


def test_generazione_offline_jobboard_solutions_e_sitemap(tmp_path):
    for file in ("index.html", "privacy.html", "terms.html", "docs/index.html"):
        path = tmp_path / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<html></html>")
    jobboards = carica_editoriali(DATI, "jobboards.json")
    solutions = carica_editoriali(DATI, "solutions.json")
    genera_editoriali(tmp_path, jobboards, solutions, 77)
    genera_sitemap_editoriali(tmp_path, list(jobboards.values()), "2026-11-30")
    sito = _sitemap(tmp_path / "sitemap-sito.xml")
    jb = _sitemap(tmp_path / "sitemap-jobboard.xml")
    assert "https://nivult.com/docs/" in sito
    assert "https://nivult.com/account" not in sito
    assert len([url for url in sito if url.startswith("https://nivult.com/solutions/")]) == 5
    assert jb["https://nivult.com/job-board/niceboard/"] == "2026-12-02"
    assert not (tmp_path / "ats").exists()


def test_quattro_landing_hanno_contratto_statico_e_jsonld(tmp_path):
    solutions = carica_editoriali(DATI, "solutions.json")
    assert set(solutions) == {"technographics", "b2b-lead-generation",
                              "recruiting-intelligence", "job-market-data-api"}
    genera_editoriali(tmp_path, {}, solutions, 77)
    for slug, edit in solutions.items():
        text = (tmp_path / "solutions" / slug / "index.html").read_text()
        assert len(edit["title"]) <= 60
        assert f"<title>{html.escape(edit['title'])}</title>" in text
        assert 'href="/#query-widget"' in text
        assert 'href="/account"' in text
        assert 'href="/docs/"' in text
        assert 'href="/ats/' in text
        assert '<main id="main-content">' in text
        assert '<link rel="icon" href="/brand/nivult-n.svg" type="image/svg+xml">' in text
        assert '<details class="lg:hidden relative">' in text
        assert '>Try live</a>' in text
        assert f'data-copy-target="curl-{slug}"' in text
        assert f'data-copy-target="response-{slug}"' in text
        assert "Example JSON response" in text
        assert '<div class="overflow-x-auto">' in text
        assert '<th scope="col" class="px-5 py-3">Field</th>' in text
        assert '<th scope="col" class="px-5 py-3">Role in workflow</th>' in text
        assert text.count('<th scope="row"') == len(edit["filters"])
        assert "Provenance &amp; data methodology" in text
        assert "Editorial review:" not in text
        assert "Book a 15-min walk-through" in text
        assert text.count('font-mono text-[12px] font-bold text-brand-600">0') == 3
        for faq in edit["faqs"]:
            assert html.escape(faq["q"]) in text
            assert html.escape(faq["a"]) in text
        for termine in ("Prioritise", "labour-market", "Labour-market", "specialism",
                        "licence", "penalise", "programmes", "Editorial review"):
            assert termine not in text
        blocks = re.findall(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>', text, re.DOTALL)
        graph = json.loads(blocks[0])["@graph"]
        assert {x["@type"] for x in graph} == {
            "Organization", "WebSite", "WebPage", "Service", "BreadcrumbList"}
        canonical = f"https://nivult.com/solutions/{slug}/"
        organization = next(x for x in graph if x["@type"] == "Organization")
        website = next(x for x in graph if x["@type"] == "WebSite")
        webpage = next(x for x in graph if x["@type"] == "WebPage")
        service = next(x for x in graph if x["@type"] == "Service")
        breadcrumb = next(x for x in graph if x["@type"] == "BreadcrumbList")
        assert organization == {"@type": "Organization",
                                "@id": "https://nivult.com/#organization",
                                "name": "Nivult", "url": "https://nivult.com",
                                "logo": "https://nivult.com/brand/nivult-n.svg"}
        assert website["@id"] == "https://nivult.com/#website"
        assert website["publisher"] == {"@id": organization["@id"]}
        assert webpage["@id"] == f"{canonical}#webpage"
        assert webpage["isPartOf"] == {"@id": website["@id"]}
        assert webpage["mainEntity"] == {"@id": service["@id"]}
        assert webpage["breadcrumb"] == {"@id": breadcrumb["@id"]}
        assert webpage["dateModified"] == edit["updated_at"] == SOLUTIONS_LASTMOD
        assert service["@id"] == f"{canonical}#service"
        assert service["provider"] == {"@id": organization["@id"]}
        assert breadcrumb["@id"] == f"{canonical}#breadcrumb"
        assert "FAQPage" not in text


def test_risposte_solutions_rispettano_openapi_e_lunghezza():
    openapi = json.loads((ROOT / "vetrina/openapi.json").read_text())
    solutions = carica_editoriali(DATI, "solutions.json")
    for edit in solutions.values():
        assert 10 <= len(edit["response_example"].splitlines()) <= 14
        payload = json.loads(edit["response_example"])
        schema = "Company" if "/v1/companies" in edit["snippet"] else "Job"
        campi = set(openapi["components"]["schemas"][schema]["properties"])
        assert set(payload) == {"data", "next_cursor", "count_page"}
        assert len(payload["data"]) == 1
        assert set(payload["data"][0]) <= campi


def test_hub_solutions_collection_e_formati(tmp_path):
    solutions = carica_editoriali(DATI, "solutions.json")
    genera_editoriali(tmp_path, {}, solutions, 77)
    text = (tmp_path / "solutions/index.html").read_text()
    assert '<main id="main-content">' in text
    assert 'aria-label="Breadcrumb"' in text
    assert text.count("Explore workflow →") == 4
    assert "Book a 15-min walk-through" in text
    for formato in ("REST API", "Filtered JSONL Exports", "Daily Delta Feed"):
        assert formato in text
    blocks = re.findall(
        r'<script type="application/ld\+json">\s*(.*?)\s*</script>', text, re.DOTALL)
    graph = json.loads(blocks[0])["@graph"]
    assert {x["@type"] for x in graph} == {
        "Organization", "WebSite", "CollectionPage", "ItemList", "BreadcrumbList"}
    collection = next(x for x in graph if x["@type"] == "CollectionPage")
    items = next(x for x in graph if x["@type"] == "ItemList")
    breadcrumb = next(x for x in graph if x["@type"] == "BreadcrumbList")
    assert collection["@id"] == "https://nivult.com/solutions/#webpage"
    assert collection["isPartOf"] == {"@id": "https://nivult.com/#website"}
    assert collection["mainEntity"] == {"@id": items["@id"]}
    assert collection["breadcrumb"] == {"@id": breadcrumb["@id"]}
    assert items["@id"] == "https://nivult.com/solutions/#solutions"
    assert items["numberOfItems"] == 4
    assert len(items["itemListElement"]) == 4
    assert breadcrumb["@id"] == "https://nivult.com/solutions/#breadcrumb"


def test_faq_e_provenance_sono_distinte_per_workflow():
    solutions = list(carica_editoriali(DATI, "solutions.json").values())
    provenance = [v["coverage_note"] for v in solutions]
    domande = [f["q"] for v in solutions for f in v["faqs"]]
    assert len(provenance) == len(set(provenance)) == 4
    assert len(domande) == len(set(domande)) == 16
    assert all(len(v["faqs"]) == 4 for v in solutions)


def test_refresh_offline_preserva_contenuto_ats_ed_e_idempotente():
    originale = (ROOT / "vetrina/ats/greenhouse/index.html").read_text()
    aggiornato = _rinfresca_ats_statico(originale)
    assert "<title>" in aggiornato
    assert re.search(r"[\d,]+ live postings right now", aggiornato).group(0) == \
        re.search(r"[\d,]+ live postings right now", originale).group(0)
    assert OG_IMAGE in aggiornato
    assert 'href="/#query-widget"' in aggiornato
    assert "max-image-preview:large" in aggiornato
    assert aggiornato.count('width="1684" height="512"') == 1
    assert ">API documentation</a>" in aggiornato
    assert aggiornato.count('<main id="main-content">') == 1
    assert aggiornato.count("</main>") == 1
    assert '"@id": "https://nivult.com/ats/"' in aggiornato
    assert _rinfresca_ats_statico(aggiornato) == aggiornato


def test_cron_non_pubblica_se_generazione_fallisce():
    testo = (ROOT / "deploy/cron.sh").read_text()
    righe = [line for line in testo.splitlines()
             if "nivult.ats.pagine_seo" in line and not line.startswith("#")]
    attive = [line for line in righe if "vetrina-seo" in line]
    obsolete = [line for line in righe if "vetrina-seo" not in line]
    assert len(attive) == 1 and len(obsolete) == 2
    assert "--vetrina /mnt/HC_Volume_106941692/vetrina-seo" in attive[0]
    assert all("2>&1 && /opt/nivult/engine/deploy/pubblica-vetrina.sh" in line
               for line in righe)
    assert testo.index("OBSOLETE=$(cat") < testo.index(obsolete[0])
