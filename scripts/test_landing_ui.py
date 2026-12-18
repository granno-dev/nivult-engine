from __future__ import annotations

import functools
import importlib.util
import itertools
import json
import os
import re
import subprocess
import threading
import unittest
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "vetrina" / "index.html"
HTML = HTML_PATH.read_text()
ARTIFACTS = Path(os.environ.get("NIVULT_LANDING_ARTIFACTS", "/tmp/nivult-landing-artifacts"))
VIEWPORTS = [(375, 812), (390, 844), (768, 1024), (1024, 768), (1280, 800), (1440, 900)]
DEMO_STATS = {
    "jobs": 6635509,
    "companies": 73714,
    "countries": 243,
    "platforms": 66,
    "new_24h": 1777,
    "changes_24h": 90952,
    "closed_total": None,
    "export_date": "2026-12-04",
    "jobs_rows": 6635509,
    "companies_rows": 73714,
    "coverage": {
        "salary_observed": 23.4, "salary_estimate": 51.1, "description": 96.5,
        "language": 92.4, "category": 97.5, "country": 88.5, "skills": 69.6,
        "employment_type": 80.5, "seniority": 52.5, "remote": 50.7,
        "technologies": 11.8, "summary": 0.9, "benefits": 41.3,
        "shift_schedule": 12.3, "work_hours": 12.7, "management_level": 97.7,
        "valid_through": 41.9, "state": 71.7, "geo": 61.4, "job_sources": 2.0,
        "department": 11.1, "salary_text": 22.5,
    },
    "company_coverage": {
        "country": 96.5, "domain": 82.1, "website": 71.1, "industry": 67.7,
        "size_range": 53.5, "employees": 14.6, "legal_name": 9.2,
        "legal_form": 9.0, "registration_id": 9.2, "founded": 43.3,
        "headquarters": 94.7, "description": 46.4, "technologies": 45.4,
        "top_skills": 80.6, "locations": 93.9, "external_urls": 6.2,
        "lei": 0.4, "languages": 94.9,
    },
}
DEMO_COVERAGE = dict(DEMO_STATS["coverage"])
DEMO_COVERAGE["companies"] = DEMO_STATS["company_coverage"]
TODAY_COVERAGE_RESPONSE = {
    "companies": {**DEMO_STATS["company_coverage"], "domain": 66.6},
    "aziende": {**DEMO_STATS["company_coverage"], "domain": 66.6},
    "third_party_attributions": [{"source": "Wikidata", "license": "CC0 1.0"}],
}
NODE_LIVE_COUNTERS_HARNESS = r"""
const vm = require('node:vm');
const scenario = JSON.parse(process.argv[1]);
const script = process.argv[2];
(async () => {
  const statsEls = {};
  const initial = {jobs: '6.3M+', companies: '73,000+', countries: '240+', platforms: '60+'};
  for (const [key, value] of Object.entries(initial)) {
    statsEls[key] = [{textContent: value}, {textContent: value}];
  }
  const drawn = {};
  const tb = {}, tbAz = {};
  const elements = {
    'coverage-meta': {textContent: 'Snapshot 2026-12-04 · static'},
    'coverage-company-count': {textContent: '73,714 company records in this snapshot'},
    'coverage-job-count': {textContent: '6,635,509 job postings in this snapshot'},
  };
  const context = {
    numberFmt: new Intl.NumberFormat('en-US'),
    API_DEMO: 'https://api.nivult.com/v1/demo',
    tb, tbAz, covVista: false,
    animaCopertura() {},
    disegnaCopertura(rows, tbody) { drawn[tbody === tb ? 'jobs' : 'companies'] = rows; },
    document: {
      getElementById: id => elements[id] || null,
      querySelectorAll: selector => {
        const match = selector.match(/^\[data-stat="([^"]+)"\]$/);
        return match ? statsEls[match[1]] : [];
      },
    },
    fetch: async url => {
      const spec = url.endsWith('/stats') ? scenario.stats : scenario.coverage;
      if (spec.networkError) throw new Error('network down');
      return {
        ok: spec.status >= 200 && spec.status < 300,
        status: spec.status,
        json: async () => { if (spec.badJson) throw new Error('bad json'); return spec.body; },
      };
    },
    __inspect: () => ({
      stats: Object.fromEntries(Object.entries(statsEls).map(([k, els]) => [k, els.map(el => el.textContent)])),
      drawn,
      meta: elements['coverage-meta'].textContent,
      companyCount: elements['coverage-company-count'].textContent,
      jobCount: elements['coverage-job-count'].textContent,
    }),
  };
  vm.createContext(context);
  vm.runInContext(script, context);
  await vm.runInContext('aggiornaCoverageLive()', context);
  process.stdout.write(JSON.stringify(context.__inspect()));
})().catch(error => { console.error(error); process.exit(1); });
"""


def demo_payload(kind: str, wave3: bool = False) -> dict:
    if kind == "companies":
        rows = [{
            "company": f"Acme {i}", "domain": f"acme{i}.example", "country": "DE",
            "employee_range": "201-500", "ats": "greenhouse", "source_type": "direct",
            "logo_url": "/loghi/greenhouse.png",
            "active_postings_count": 20 + i, "posted_30d_count": i,
            "technologies": ["SAP", "Python", "Snowflake", "Salesforce"],
            "snapshot_date": "2026-11-30",
        } for i in range(1, 7)]
        rows[-1]["company"] = "CANARY_COMPANY"
    else:
        rows = [{
            "title": f"Data Engineer {i}", "company": f"Acme {i}",
            "company_domain": f"acme{i}.example", "country": "DE", "city": "Berlin",
            "company_logo_url": "/loghi/greenhouse.png",
            "ats": "greenhouse", "source_type": "direct", "technologies": ["SAP", "Python"],
            "posted_at": "2026-11-29T09:00:00+00:00", "last_seen_at": "2026-11-30T05:00:00+00:00",
            **({"work_mode": "remote"} if wave3 else {}),
        } for i in range(1, 7)]
        rows[-1]["title"] = "CANARY_JOB"
    return {
        "data": rows, "count_page": 6, "has_more": True,
        "meta": {"source": "daily_snapshot", "snapshot_date": "2026-11-30",
                 "wave3_filters_enabled": wave3, "filters": {}, "limit": 5},
    }


def fulfill_demo(route, kind: str, wave3: bool = False):
    query = parse_qs(urlsplit(route.request.url).query)
    payload = demo_payload(kind, wave3)
    for key in ("q", "country", "ats", "recency", "remote", "remote_scope"):
        if key in query:
            payload["meta"]["filters"][key] = query[key][0]
    if "technology" in query:
        payload["meta"]["filters"]["technology"] = query["technology"][0].lower().split(",")
    if "recency" in query:
        payload["meta"]["filters"]["posted_after"] = "2026-11-23T00:00:00+00:00"
    q = query.get("q", [""])[0]
    if q:
        if kind == "companies":
            payload["data"][0].update({
                "company": "Danone" if q.casefold() == "danone" else f"{q.title()} Corp",
                "domain": "danone.com" if q.casefold() == "danone" else f"{q.casefold()}.example",
            })
        else:
            payload["data"][0]["title"] = (
                "Python Engineer" if q.casefold() == "python" else f"{q.title()} Engineer")
    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag != "script":
            return
        attrs = dict(attrs)
        self.current = {"type": attrs.get("type", ""), "src": attrs.get("src"), "text": []}

    def handle_data(self, data):
        if self.current is not None:
            self.current["text"].append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.current["text"] = "".join(self.current["text"])
            self.items.append(self.current)
            self.current = None


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def translate_path(self, path):
        raw = super().translate_path(path)
        if os.path.exists(raw):
            return raw
        clean = path.split("?", 1)[0].split("#", 1)[0]
        candidate = super().translate_path(clean) + ".html"
        return candidate if os.path.isfile(candidate) else raw


def source(start: str, end: str) -> str:
    return HTML[HTML.index(start):HTML.index(end, HTML.index(start))]


class LandingSourceTest(unittest.TestCase):
    def test_inline_javascript_and_json_ld_are_valid(self):
        parser = Scripts()
        parser.feed(HTML)
        for index, script in enumerate(parser.items):
            if script["src"]:
                continue
            if script["type"] == "application/ld+json":
                data = json.loads(script["text"])
                faq = next(item for item in data["@graph"] if item["@type"] == "FAQPage")
                self.assertEqual(len(faq["mainEntity"]), 6)
                continue
            result = subprocess.run(
                ["node", "--check"], input=script["text"], text=True,
                capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, f"inline script {index}: {result.stderr}")

    def test_pricing_matches_account_and_backend_contract(self):
        account = (ROOT / "vetrina" / "account.html").read_text()
        expected = {
            "starter": ("49", "490", "15000"),
            "growth": ("149", "1490", "100000"),
            "scale": ("449", "4490", "500000"),
            "business": ("899", "8990", "1500000"),
        }
        for plan, (month, year, credits) in expected.items():
            marker = (f'data-plan="{plan}" data-month="{month}" data-year="{year}" '
                      f'data-credits="{credits}"')
            self.assertIn(marker, HTML)
            self.assertIn(f'data-credits="{credits}" data-month="{month}" data-year="{year}"', account)
        self.assertIn("Included in every paid plan: 15 req/s API speed · burst 30", HTML)
        self.assertIn("2 req/s · burst 5", HTML)
        self.assertIn("€4 per 1,000 credits, €40 minimum", HTML)
        self.assertIn("0.90", source('data-plan="scale"', 'data-plan="business"'))
        self.assertIn("0.60", source('data-plan="business"', "<!--"))

    def test_pricing_copy_avoids_banned_jargon(self):
        pricing = source('<section id="pricing"', '<section id="faq"')
        visible_pricing = re.sub(r"<[^>]+>", "", pricing).lower()
        for word in ("error", "errors", "entitlements", "onboarding", "(", ")"):
            self.assertNotIn(word, visible_pricing)
        for marker in (
                "Pay for records returned", "0 credits on empty queries",
                "Included in every paid plan", "For testing &amp; small projects",
                "Up to 15K jobs or 5K company lookups", "Everything in Starter, plus:",
                "Everything in Growth, plus:", "Everything in Scale, plus:",
                "Missing-company requests", "25 missing companies / mo",
                "100 missing companies / mo", "48h request priority",
                "Unlimited missing-company requests &amp; custom sources",
                "Dedicated engineering support"):
            self.assertIn(marker, pricing)
        self.assertEqual(pricing.count('aria-hidden="true">✓</span>'), 10)

    def test_commercial_content_and_links_are_present(self):
        self.assertEqual(HTML.count('class="faq-item '), 6)
        self.assertEqual(HTML.count("<article class=\"reveal lift rounded-2xl"), 4)
        for marker in (
                "How teams use Nivult", "Delivery and limits by plan",
                "48h request priority", "Slack &amp; email support",
                "Unlimited missing-company requests &amp; custom sources",
                "Search the live job index", "Get free API key (500 credits)", "Also available on",
                "https://apify.com/nivult/global-job-postings",
                "https://rapidapi.com/nivult-nivult-default/api/nivult-job-postings-company-data",
                'href="/account"', 'href="/terms"', 'href="/privacy"', 'href="/ats/"',
                'href="/docs/"', "Read API docs →"):
            self.assertIn(marker, HTML)
        self.assertIn("REST API, JSONL exports, delta feed and cursor pagination.", HTML)
        self.assertIn("Live index snapshot · updated daily", HTML)
        self.assertEqual(HTML.count('target="_blank" rel="noopener noreferrer"'), 5)
        footer = HTML[HTML.index("<footer"):]
        self.assertNotIn('href="/openapi.json"', footer)
        self.assertNotIn("OpenAPI 3.1 JSON", footer)
        for heading in ("Product", "Solutions", "Developers", "Company"):
            self.assertIn(heading, footer)
        self.assertEqual(footer.count('<ul class="mt-5 space-y-3 text-sm text-slate-400">'), 4)
        terms = (ROOT / "vetrina" / "terms.html").read_text()
        self.assertIn("Selected company firmographics and reference data may incorporate open and permissively licensed third-party datasets", terms)
        self.assertIn("People Data Labs", terms)
        self.assertIn("CC BY 4.0", terms)
        self.assertNotIn("Selected company firmographics", HTML)

    def test_copy_and_stats_avoid_unverified_claims(self):
        for marker in (
                "100K+", "0.0M+", "3.7M+", "every company", "zero PII by design",
                "ground truth", "Zero black boxes", "Radical transparency",
                "No commercial aggregators", "Salary stays honest", "verified sources",
                "See your market", "LinkedIn"):
            self.assertNotIn(marker, HTML)
        self.assertIn("Test Nivult on your own queries.", HTML)
        self.assertIn("Sources, structure and coverage", HTML)
        self.assertIn("Example company record", HTML)
        self.assertIn("Example change feed · illustrative data", HTML)
        self.assertIn('data-stat="platforms">60+</b>', HTML)
        self.assertIn("aggiornaCoverageLive", HTML)
        self.assertIn("fetch('https://api.nivult.com/v1/coverage'", HTML)
        self.assertIn("fetch(`${API_DEMO}/stats`", HTML)
        self.assertNotIn("el.dataset.stat", HTML)

    def test_live_counters_do_not_depend_on_coverage_endpoint(self):
        nomi_cop = source("const NOMI_COP=", "const copFallback=")
        nomi_cop_az = source("const NOMI_COP_AZ=", "const copAzFallback=")
        live_js = source("function righeCoverageLive(", "\naggiornaCoverageLive();")
        script = f"{nomi_cop}\n{nomi_cop_az}\n{live_js}\n"
        live_stats = dict(DEMO_STATS)
        live_stats.update({
            "jobs": 6344291, "companies": 73736, "countries": 248, "platforms": 66,
            "export_date": "2026-12-16", "jobs_rows": 6344291, "companies_rows": 73736,
        })
        expected_stats = {
            "jobs": ["6.3M+", "6.3M+"],
            "companies": ["73,000+", "73,000+"],
            "countries": ["240+", "240+"],
            "platforms": ["60+", "60+"],
        }

        def run_node(coverage, stats=live_stats):
            result = subprocess.run(
                ["node", "-e", NODE_LIVE_COUNTERS_HARNESS, json.dumps({
                    "coverage": coverage, "stats": {"status": 200, "body": stats},
                }), script],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        for coverage in (
                {"status": 200, "body": TODAY_COVERAGE_RESPONSE},
                {"status": 200, "body": {}},
                {"status": 500, "body": {"detail": "boom"}},
                {"networkError": True},
                {"status": 200, "badJson": True}):
            with self.subTest(coverage=coverage):
                out = run_node(coverage)
                self.assertEqual(out["stats"], expected_stats)
                self.assertIsNone(re.search(r"(?<!\d)0\+", json.dumps(out)))
                self.assertEqual(dict(out["drawn"].get("jobs") or []), DEMO_STATS["coverage"])
                expected_companies = ({**DEMO_STATS["company_coverage"], "domain": 66.6}
                                      if coverage.get("body") == TODAY_COVERAGE_RESPONSE
                                      else DEMO_STATS["company_coverage"])
                self.assertEqual(dict(out["drawn"].get("companies") or []), expected_companies)
                self.assertIn("Snapshot 2026-12-16", out["meta"])
                self.assertEqual(out["companyCount"], "73,736 company records in this snapshot")
                self.assertEqual(out["jobCount"], "6,344,291 job postings in this snapshot")

        hiring = run_node({"status": 200, "body": {
            **TODAY_COVERAGE_RESPONSE, "companies_total": 221766,
            "companies_with_open_jobs": {"domain": 73.1},
            "companies_hiring": 71200,
            "companies_coverage_base": "companies_with_open_jobs"}})
        self.assertEqual(
            hiring["companyCount"],
            "221,766 company records \u00b7 coverage on the 71,200 companies "
            "with open job postings")
        incoerente = run_node({"status": 200, "body": {
            **TODAY_COVERAGE_RESPONSE, "companies_total": 10, "companies_hiring": 20,
            "companies_with_open_jobs": {"domain": 73.1},
            "companies_coverage_base": "companies_with_open_jobs"}})
        self.assertEqual(incoerente["companyCount"],
                         "73,736 company records in this snapshot")

        full = run_node({"status": 200, "body": DEMO_COVERAGE})
        self.assertEqual(dict(full["drawn"].get("jobs") or []), DEMO_STATS["coverage"])
        self.assertEqual(full["stats"], expected_stats)

        for empty_stats in (
                {"jobs": 0, "companies": 0, "countries": 0, "platforms": 0},
                {"jobs": None, "companies": None, "countries": None, "platforms": None},
                {}):
            out = run_node({"status": 500, "body": {}}, empty_stats)
            self.assertEqual(out["stats"], expected_stats)
            self.assertIsNone(re.search(r"(?<!\d)0\+", json.dumps(out)))

        small = run_node({"status": 500, "body": {}}, {
            "jobs": 10, "companies": 500, "countries": 9, "platforms": 1})
        self.assertEqual(small["stats"], {
            "jobs": ["10+", "10+"], "companies": ["500+", "500+"],
            "countries": ["9+", "9+"], "platforms": ["1+", "1+"],
        })

    def test_layout_and_data_contracts(self):
        self.assertIn("200:'#c7dbff'", HTML)
        self.assertIn("JSON.stringify(obj,null,2)", HTML)
        self.assertIn("replace(/\"/g,'&quot;')", HTML)
        self.assertIn(".schema-code { height: 260px", HTML)
        self.assertIn("righe=[...righe].sort((a,b)=>Number(b[1])-Number(a[1]))", HTML)
        self.assertEqual(HTML.count(".sort((a,b)=>b[1]-a[1])"), 2)
        self.assertNotIn("section h2 { white-space: nowrap; }", HTML)
        self.assertIn('class="s">"$2"</span>', HTML)
        self.assertIn(".b{color:#fcd34d}", HTML)
        self.assertIn("\\\n  -H 'X-Api-Key: nv_your_key'</pre>", HTML)
        self.assertEqual(HTML.count("company lookups"), 4)
        for marker in (
                "High (70–100%)", "Partial (30–69%)", "Sparse (&lt;30%)",
                "Snapshot 2026-12-04", "73,714 company records in this snapshot",
                "6,635,509 job postings in this snapshot", "+18 more in API docs →",
                'id="curl-example"', 'id="plan-comparison"',
                'id="pricing" class="py-20 border-t border-slate-900/5 scroll-mt-24"',
                "Applies to supported ATS boards; custom HTML career sites are scoped separately.",
                "Plan credits reset at each billing cycle and unused plan credits do not roll over.",
                "Raw dataset resale or redistribution requires Enterprise rights.",
                'const SUGS=["SAP","Snowflake","Python","Salesforce","Kubernetes","Power BI","Workday","PostgreSQL"]',
                "Up to 500K jobs or 166K company lookups", "Up to 1.5M jobs or 500K company lookups"):
            self.assertIn(marker, HTML)
        self.assertNotIn("Daily full-index export", HTML)
        for marker in ("Agirc", "Arrco", "Ircantec", "chariot élévateur", "cône beam", "IV pumps", "Medit", "3Shape"):
            self.assertNotIn(marker, HTML)
        for marker in ("${escDemo(o.title)}", "${escDemo(t)}", "${escDemo(az.company)}"):
            self.assertIn(marker, HTML)

    def test_live_index_has_zero_click_and_no_hidden_fallback(self):
        for removed in ("Hidden company", "const AZIENDE", "const OFFERTE", "mostraLocale",
                        "mostraOfferte", "Preview the live index. Sign in", "Daily full-index export"):
            self.assertNotIn(removed, HTML)
        for marker in (
                "d.data.slice(0,5)", "demoTeaser(0)+demoTeaser(1)",
                "d.meta?.wave3_filters_enabled===true", "shellQuote('limit=25')",
                ".replace(/\"/g,'&quot;')",
                "shellQuote('X-Api-Key: YOUR_API_KEY')", "setVista('preview');cerca(true);",
                'id="demo-work-wrap" class="demo-select" hidden',
                'id="demo-recency-wrap" class="demo-select" hidden',
                'aria-label="Live index results"', 'aria-live="polite"',
                'data-company-logo', 'data-ats-logo', '/loghi-ats/', 'class="demo-select"',
                "A slice of the live index · more results available"):
            self.assertIn(marker, HTML)
        self.assertNotIn("d.total", HTML)
        self.assertNotIn("numberFmt.format(total)", HTML)
        teaser = source("function demoTeaser(index)", "function shellQuote")
        self.assertNotIn("demoPayload", teaser)
        self.assertNotIn("API key", teaser)
        self.assertIn("demo-teaser-shimmer", teaser)
        self.assertIn("classList.toggle('live-dot'", HTML)
        preview = source('<section id="panel-preview"', '</section>')
        self.assertEqual(preview.count('class="demo-skeleton '), 5)
        self.assertIn("Array.from({length:5}", HTML)


@unittest.skipUnless(os.environ.get("NIVULT_LANDING_BROWSER") == "1",
                     "set NIVULT_LANDING_BROWSER=1 to run Chromium checks")
@unittest.skipUnless(importlib.util.find_spec("playwright") is not None,
                     "Playwright is required for Chromium checks")
class LandingChromiumTest(unittest.TestCase):
    results: ClassVar[dict] = {}
    server = None
    server_thread = None
    base_url = None

    @classmethod
    def setUpClass(cls):
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        handler = functools.partial(QuietHandler, directory=str(ROOT / "vetrina"))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}/"

    @classmethod
    def tearDownClass(cls):
        if cls.server:
            cls.server.shutdown()
            cls.server.server_close()
        if cls.server_thread:
            cls.server_thread.join(timeout=5)
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        (ARTIFACTS / "chromium-report.json").write_text(
            json.dumps(cls.results, indent=2, ensure_ascii=False))

    def check_layout(self, page, width):
        issues = page.evaluate("""() => {
          const selectors = [
            '.hero-section > .max-w-7xl', '.hero-mobile-record', '.stat-num',
            '.provenance-table', '#changes > .max-w-7xl', '#query-widget',
            '.pricing-grid > article',
            '#api .grid > div', 'footer .relative.max-w-7xl'
          ];
          const issues = [];
          for (const el of document.querySelectorAll(selectors.join(','))) {
            const style = getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden') continue;
            const rect = el.getBoundingClientRect();
            if (rect.left < -1 || rect.right > innerWidth + 1) {
              issues.push({kind:'bounds', selector:el.className, left:rect.left, right:rect.right});
            }
            if (el.scrollWidth > el.clientWidth + 1 && !['auto','scroll'].includes(style.overflowX)) {
              issues.push({kind:'clipped', selector:el.className,
                clientWidth:el.clientWidth, scrollWidth:el.scrollWidth, overflowX:style.overflowX});
            }
          }
          for (const el of document.querySelectorAll('pre.codebox')) {
            const style = getComputedStyle(el), rect = el.getBoundingClientRect();
            if (!['auto','scroll'].includes(style.overflowX)) issues.push({kind:'pre-overflow', id:el.id});
            if (rect.left < -1 || rect.right > innerWidth + 1) issues.push({kind:'pre-bounds', id:el.id});
          }
          if (innerWidth <= 640) {
            for (const el of document.querySelectorAll('#changes .truncate')) {
              if (getComputedStyle(el).whiteSpace === 'nowrap' || el.scrollWidth > el.clientWidth + 1) {
                issues.push({kind:'delta-truncation', text:el.innerText});
              }
            }
          }
          return issues;
        }""")
        self.assertEqual(issues, [], f"layout issues at {width}px: {issues}")

    def capture_sections(self, page, viewport):
        sections = ["changes", "data", "use-cases", "coverage", "api", "pricing", "faq", "contact"]
        for section in sections:
            locator = page.locator(f"#{section}")
            locator.scroll_into_view_if_needed()
            page.wait_for_timeout(150)
            if viewport in ("375x812", "390x844", "768x1024"):
                overlaps = page.evaluate("""section => {
                  const pillEl = document.querySelector('#pill-booking');
                  if (getComputedStyle(pillEl).opacity === '0') return [];
                  const pill = pillEl.getBoundingClientRect();
                  return [...document.querySelectorAll(`#${section} a, #${section} button, #${section} p, #${section} h1, #${section} h2, #${section} h3, #${section} li, #${section} pre`)].flatMap(el => {
                    const r = el.getBoundingClientRect();
                    if (r.width === 0 || r.height === 0) return [];
                    const overlap = r.left < pill.right && r.right > pill.left && r.top < pill.bottom && r.bottom > pill.top;
                    return overlap ? [{section, text:(el.innerText || '').slice(0,100)}] : [];
                  });
                }""", section)
                self.assertEqual(overlaps, [], f"floating CTA overlaps {section} at {viewport}: {overlaps}")
            page.evaluate("document.querySelector('#site-nav').style.visibility='hidden';document.querySelector('#pill-booking').style.visibility='hidden'")
            locator.screenshot(path=str(ARTIFACTS / f"landing-{viewport}-{section}.png"))
            page.evaluate("document.querySelector('#site-nav').style.visibility='';document.querySelector('#pill-booking').style.visibility=''")
        page.evaluate("document.querySelector('#site-nav').style.visibility='hidden'")
        page.locator("footer").screenshot(path=str(ARTIFACTS / f"landing-{viewport}-footer.png"))
        page.evaluate("document.querySelector('#site-nav').style.visibility=''")

    def test_five_viewports(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            for width, height in VIEWPORTS:
                viewport = f"{width}x{height}"
                with self.subTest(viewport=viewport):
                    page = browser.new_page(
                        viewport={"width": width, "height": height},
                        device_scale_factor=1, reduced_motion="reduce",
                    )
                    console_errors, page_errors = [], []
                    page.on("console", lambda msg, errors=console_errors: (
                        errors.append(msg.text) if msg.type == "error" else None))
                    page.on("pageerror", lambda exc, errors=page_errors: errors.append(str(exc)))
                    result = {"consoleErrors": [], "pageErrors": []}
                    self.results[viewport] = result
                    try:
                        page.route("https://api.nivult.com/v1/demo/stats", lambda route: route.fulfill(
                            status=200, content_type="application/json", body=json.dumps(DEMO_STATS)))
                        page.route("https://api.nivult.com/v1/coverage", lambda route: route.fulfill(
                            status=200, content_type="application/json", body=json.dumps(DEMO_COVERAGE)))
                        page.route("https://api.nivult.com/v1/demo/companies?*",
                                   lambda route: fulfill_demo(route, "companies"))
                        page.route("https://api.nivult.com/v1/demo/jobs?*",
                                   lambda route: fulfill_demo(route, "jobs"))
                        page.goto(self.base_url, wait_until="networkidle", timeout=45000)
                        initial = page.evaluate("""() => ({
                          scrollWidth: document.documentElement.scrollWidth,
                          clientWidth: document.documentElement.clientWidth
                        })""")
                        result.update(initial)
                        self.assertLessEqual(initial["scrollWidth"], initial["clientWidth"])
                        self.check_layout(page, width)
                        floating_initial = page.locator("#pill-booking").evaluate("""el => ({
                          opacity:getComputedStyle(el).opacity,
                          ariaHidden:el.getAttribute('aria-hidden')
                        })""")
                        self.assertEqual(floating_initial["opacity"], "0")
                        self.assertEqual(floating_initial["ariaHidden"], "true")
                        pricing_text = page.locator("#pricing").inner_text().lower()
                        faq_text = page.locator("#faq").inner_text().lower()
                        for word in ("error", "errors", "entitlements", "onboarding", "(", ")"):
                            self.assertNotIn(word, pricing_text)
                        for word in ("error", "errors", "entitlements", "onboarding"):
                            self.assertNotIn(word, faq_text)
                        for marker in (
                                "pay for records returned", "missing-company requests",
                                "0 credits on empty queries", "included in every paid plan"):
                            self.assertIn(marker, pricing_text)
                        page_text = page.locator("body").inner_text()
                        self.assertNotIn("0.0M+", page_text)
                        self.assertNotIn("100K+", page_text)
                        self.assertIn("Test Nivult on your own queries.", page_text)
                        stat_values = page.locator("[data-stat]").evaluate_all("els => els.map(el => el.textContent)")
                        self.assertNotIn("—", stat_values)
                        self.assertIn("ATS, public & job board sources", page.locator(".stat-num").nth(3).locator("xpath=..").inner_text())
                        coverage_meta = page.locator("#coverage-meta").inner_text()
                        self.assertIn("Snapshot 2026-12-04", coverage_meta)
                        self.assertIn("73,714 company records in this snapshot", page_text)
                        self.assertIn("6,635,509 job postings in this snapshot", page_text)
                        self.assertIn("6.6M+", stat_values)
                        self.assertIn("73,000+", stat_values)
                        self.assertIn("240+", stat_values)
                        self.assertIn("60+", stat_values)
                        self.assertNotIn("0+", stat_values)
                        for selector in ("#tab-copertura", "#tab-copertura-az"):
                            table = page.locator(selector)
                            headers = table.locator('td[colspan="3"]').evaluate_all("els => els.map(el => el.innerText)")
                            self.assertEqual(len(headers), len(set(headers)))
                            values = table.locator(".cov-bar").evaluate_all("els => els.map(el => Number(el.dataset.v))")
                            self.assertTrue(all(a >= b for a, b in itertools.pairwise(values)), (selector, values))
                        json_strings = page.locator("#json-offerta .s").evaluate_all("els => els.map(el => el.innerText)")
                        for value in ('"Python"', '"Snowflake"', '"dbt"', '"Airflow"'):
                            self.assertIn(value, json_strings)
                        self.assertGreater(page.locator("#json-azienda .k").count(), 0)
                        self.assertEqual(page.locator("#json-offerta .b").evaluate_all("els => els.map(el => el.innerText)"), ["false", "true"])
                        self.assertEqual(page.locator("#json-azienda").evaluate("el => parseFloat(getComputedStyle(el).height)"), 260)
                        self.assertEqual(page.locator("#plan-comparison tbody tr").count(), 4)
                        page.locator("#pricing").evaluate("el => el.scrollIntoView()")
                        badge_nav = page.evaluate("""() => ({
                          badgeTop:document.getElementById('billing-year').getBoundingClientRect().top,
                          navBottom:document.getElementById('site-nav').getBoundingClientRect().bottom
                        })""")
                        self.assertGreaterEqual(badge_nav["badgeTop"], badge_nav["navBottom"] - 1)
                        self.assertEqual(page.locator(".plan-addons-grid").count(), 0)
                        self.assertEqual(page.locator("#use-cases .reveal").first.evaluate("el => getComputedStyle(el).textAlign"), "center")
                        self.assertNotIn("People Data Labs", page.locator("footer").inner_text())
                        if width >= 1280:
                            feature_lines = page.locator(".pricing-grid [data-plan-card] ul li").evaluate_all(
                                "els => els.map(el => ({text:el.innerText, height:el.getBoundingClientRect().height}))")
                            self.assertEqual(len(feature_lines), 10)
                            self.assertTrue(all(item["height"] <= 24 for item in feature_lines), feature_lines)
                        hero_feeds = page.evaluate("""() => [...document.querySelectorAll('.hero-feed-card')].flatMap(card => {
                          const cardRect = card.getBoundingClientRect();
                          if (getComputedStyle(card).display === 'none' || cardRect.width === 0) return [];
                          const rows = [...card.querySelectorAll('[data-hero-feed-row]')].filter(row => {
                            const rect = row.getBoundingClientRect();
                            return getComputedStyle(row).display !== 'none' && rect.height > 0;
                          });
                          const company = [...document.querySelectorAll('.float-a, .hero-mobile-record')].find(el => {
                            const rect = el.getBoundingClientRect();
                            return getComputedStyle(el).display !== 'none' && rect.width > 0;
                          });
                          const companyRect = company.getBoundingClientRect();
                          return [{
                            rowCount: rows.length,
                            cardBottom: cardRect.bottom,
                            violations: rows.flatMap(row => {
                              const rect = row.getBoundingClientRect();
                              return rect.bottom > cardRect.bottom - 8
                                ? [{text:row.innerText, rowBottom:rect.bottom}] : [];
                            }),
                            overlaps: rows.flatMap(row => {
                              const rect = row.getBoundingClientRect();
                              const overlap = rect.left < companyRect.right && rect.right > companyRect.left
                                && rect.top < companyRect.bottom && rect.bottom > companyRect.top;
                              return overlap ? [{text:row.innerText, rowTop:rect.top, companyBottom:companyRect.bottom}] : [];
                            })
                          }];
                        })""")
                        result["heroFeed"] = hero_feeds
                        self.assertEqual(len(hero_feeds), 1)
                        self.assertEqual(hero_feeds[0]["rowCount"], 3)
                        self.assertEqual(hero_feeds[0]["violations"], [])
                        self.assertEqual(hero_feeds[0]["overlaps"], [])
                        hero_header_overlap = page.evaluate("""() => {
                          const visible = el => getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().width > 0;
                          const card = [...document.querySelectorAll('.hero-feed-card')].find(visible);
                          const company = [...document.querySelectorAll('.float-a, .hero-mobile-record')].find(visible);
                          const header = card.querySelector(':scope > span').getBoundingClientRect();
                          const dark = company.getBoundingClientRect();
                          return header.left < dark.right && header.right > dark.left && header.top < dark.bottom && header.bottom > dark.top;
                        }""")
                        self.assertFalse(hero_header_overlap)
                        faq_alignment = page.evaluate("""() => {
                          const normalize = value => value.replace(/\\s+/g, ' ').trim();
                          const html = [...document.querySelectorAll('.faq-answer')].map(el => normalize(el.textContent));
                          const schema = JSON.parse(document.querySelector('script[type="application/ld+json"]').textContent);
                          const faq = schema['@graph'].find(item => item['@type'] === 'FAQPage');
                          const jsonLd = faq.mainEntity.map(item => normalize(item.acceptedAnswer.text));
                          return {html, jsonLd};
                        }""")
                        self.assertEqual(faq_alignment["html"], faq_alignment["jsonLd"])
                        self.assertEqual(len(faq_alignment["html"]), 6)
                        if width >= 1280:
                            subtitle = page.locator(".hero-subtitle").evaluate("""el => ({
                              lines: el.getBoundingClientRect().height / parseFloat(getComputedStyle(el).lineHeight),
                              words: el.innerText.trim().split(/\\s+/).length
                            })""")
                            self.assertLessEqual(subtitle["lines"], 3)
                            self.assertGreaterEqual(subtitle["words"], 20)
                            self.assertLessEqual(subtitle["words"], 28)
                        page.screenshot(path=str(ARTIFACTS / f"landing-{viewport}-hero.png"))
                        page.screenshot(path=str(ARTIFACTS / f"landing-{viewport}-full.png"), full_page=True)

                        hamburger = page.locator("#hamburger")
                        if width <= 900:
                            self.assertTrue(hamburger.is_visible())
                            box = hamburger.bounding_box()
                            self.assertGreaterEqual(box["width"], 44)
                            self.assertGreaterEqual(box["height"], 44)
                            self.assertEqual(hamburger.get_attribute("aria-controls"), "mobile-menu")
                            hamburger.click()
                            self.assertEqual(hamburger.get_attribute("aria-expanded"), "true")
                            self.assertTrue(page.locator("#mobile-menu").is_visible())
                            self.assertTrue(page.locator("body").evaluate("el => el.classList.contains('menu-open')"))
                            self.assertEqual(page.locator("#mobile-menu a").count(), 7)
                            if viewport == "390x844":
                                page.screenshot(path=str(ARTIFACTS / f"landing-{viewport}-menu-open.png"))
                            page.keyboard.press("Escape")
                            self.assertEqual(hamburger.get_attribute("aria-expanded"), "false")
                            self.assertFalse(page.locator("body").evaluate("el => el.classList.contains('menu-open')"))
                            hamburger.click()
                            page.locator('#mobile-menu a[href="#data"]').click()
                            self.assertEqual(hamburger.get_attribute("aria-expanded"), "false")
                            hamburger.click()
                            page.mouse.click(width - 5, min(height - 10, 700))
                            self.assertEqual(hamburger.get_attribute("aria-expanded"), "false")
                        else:
                            self.assertFalse(hamburger.is_visible())
                            self.assertTrue(page.locator("#site-nav .desktop-nav").is_visible())

                        page.locator("#pricing").scroll_into_view_if_needed()
                        page.wait_for_timeout(150)
                        floating_pricing = page.locator("#pill-booking").evaluate("""el => ({
                          opacity:getComputedStyle(el).opacity,
                          ariaHidden:el.getAttribute('aria-hidden'),
                          position:getComputedStyle(el).position,
                          width:el.getBoundingClientRect().width,
                          height:el.getBoundingClientRect().height,
                          right:getComputedStyle(el).right,
                          bottom:getComputedStyle(el).bottom,
                          labelDisplay:getComputedStyle(el.querySelector('.pill-label')).display
                        })""")
                        self.assertEqual(floating_pricing["position"], "fixed")
                        if width <= 768:
                            self.assertEqual(floating_pricing["opacity"], "0")
                            self.assertEqual(floating_pricing["ariaHidden"], "true")
                            self.assertEqual(floating_pricing["width"], 50)
                            self.assertEqual(floating_pricing["height"], 50)
                            self.assertEqual(floating_pricing["right"], "16px")
                            self.assertEqual(floating_pricing["bottom"], "16px")
                            self.assertEqual(floating_pricing["labelDisplay"], "none")
                            hamburger.click()
                            self.assertEqual(page.locator("#pill-booking").get_attribute("aria-hidden"), "true")
                            self.assertEqual(page.locator("#pill-booking").evaluate("el => getComputedStyle(el).visibility"), "hidden")
                            page.keyboard.press("Escape")
                            self.assertEqual(page.locator("#pill-booking").get_attribute("aria-hidden"), "true")
                            self.assertEqual(page.locator("#pill-booking").evaluate("el => getComputedStyle(el).opacity"), "0")
                        else:
                            self.assertEqual(floating_pricing["opacity"], "1")
                            self.assertEqual(floating_pricing["ariaHidden"], "false")
                            self.assertEqual(floating_pricing["right"], "20px")
                            self.assertEqual(floating_pricing["bottom"], "20px")
                            self.assertNotEqual(floating_pricing["labelDisplay"], "none")

                        page.locator("#billing-year").click()
                        annual = {
                            "starter": ("€490", "€2.72 / 1K credits"),
                            "growth": ("€1,490", "€1.24 / 1K credits"),
                            "scale": ("€4,490", "€0.75 / 1K credits"),
                            "business": ("€8,990", "€0.50 / 1K credits"),
                        }
                        for plan, (price, unit) in annual.items():
                            card = page.locator(f'[data-plan="{plan}"]')
                            self.assertEqual(card.locator("[data-price]").inner_text(), price)
                            self.assertEqual(card.locator("[data-unit-price]").inner_text(), unit)
                            self.assertEqual(card.locator("[data-price-suffix]").inner_text(), "/ year")
                        self.assertEqual(page.locator("#billing-year").get_attribute("aria-pressed"), "true")
                        if viewport == "390x844":
                            page.locator("#pricing").screenshot(path=str(ARTIFACTS / f"landing-{viewport}-pricing-annual.png"))
                        page.locator("#billing-month").click()
                        monthly = {"starter": "€49", "growth": "€149", "scale": "€449", "business": "€899"}
                        for plan, price in monthly.items():
                            self.assertEqual(page.locator(f'[data-plan="{plan}"] [data-price]').inner_text(), price)
                        self.assertEqual(page.locator("#billing-month").get_attribute("aria-pressed"), "true")
                        if viewport == "390x844":
                            page.locator("#pricing").screenshot(path=str(ARTIFACTS / f"landing-{viewport}-pricing.png"))

                        faqs = page.locator(".faq-item")
                        self.assertEqual(faqs.count(), 6)
                        for index in range(6):
                            trigger = faqs.nth(index).locator(".faq-trigger")
                            trigger.click()
                            self.assertEqual(trigger.get_attribute("aria-expanded"), "true")
                            self.assertGreater(faqs.nth(index).locator(".faq-panel").evaluate("el => el.scrollHeight"), 0)
                            trigger.click()
                            self.assertEqual(trigger.get_attribute("aria-expanded"), "false")
                        self.assertGreater(page.evaluate("scrollY"), 240)
                        self.assertEqual(page.locator("#pill-booking").get_attribute("aria-hidden"), "true" if width <= 768 else "false")
                        self.assertEqual(page.locator("#pill-booking").evaluate("el => getComputedStyle(el).opacity"), "0" if width <= 768 else "1")

                        self.assertEqual(page.locator("[data-demo-real-row]").count(), 5)
                        self.assertEqual(page.locator("[data-demo-teaser]").count(), 2)
                        self.assertEqual(page.locator("[data-demo-teaser]").all_inner_texts(), ["", ""])
                        self.assertNotEqual(page.locator("[data-demo-teaser]").first.inner_html(),
                                            page.locator("[data-demo-teaser]").last.inner_html())
                        self.assertEqual(page.evaluate("demoPayload.data.length"), 5)
                        self.assertIn("Acme 1", page.locator("#risultati").inner_text())
                        self.assertNotIn("CANARY", page.locator("#query-widget").inner_text())
                        self.assertEqual(page.locator("#demo-showing").inner_text(),
                                         "A slice of the live index · more results available")
                        self.assertEqual(page.locator("#demo-total").inner_text(), "Matching companies")
                        self.assertEqual(page.locator("#demo-fonte").inner_text().lower(), "live")
                        self.assertTrue(page.get_by_role("link", name="Get free API key (500 credits)").is_visible())
                        self.assertTrue(page.get_by_role("link", name="Explore API docs").is_visible())
                        page.locator("#query-widget").scroll_into_view_if_needed()
                        page.wait_for_function("[...document.querySelectorAll('[data-company-logo],[data-ats-logo]')].every(img => img.complete && img.naturalWidth > 0)")
                        self.assertEqual(page.locator("[data-company-logo]").count(), 5)
                        self.assertEqual(page.locator("[data-ats-logo]").count(), 5)
                        self.assertIn("Greenhouse · Direct", page.locator("#risultati").inner_text())
                        self.assertNotIn("greenhouse · Direct", page.locator("#risultati").inner_text())
                        self.assertIn("live-dot", page.locator("#demo-live-dot").get_attribute("class"))
                        self.assertEqual(page.locator("[data-tech-overflow]").count(), 5)
                        self.assertEqual(page.locator("[data-tech-overflow]").first.inner_text(), "+2")
                        self.assertTrue(page.evaluate("""() => {
                          const rows = [...document.querySelectorAll('[data-demo-real-row]')];
                          return demoPayload.data.every((row, index) => {
                            const item = rows[index];
                            return item.innerText.includes(row.company)
                              && item.innerText.includes(row.domain)
                              && item.innerText.includes(String(row.active_postings_count))
                              && item.querySelector('[data-company-logo]').getAttribute('src') === row.logo_url;
                          });
                        }"""))
                        widget_height = page.locator("#query-widget").bounding_box()["height"]
                        result["widgetHeight"] = widget_height
                        if width >= 1280:
                            self.assertLessEqual(widget_height, 520)
                        chips = page.locator("#sugs button").all_inner_texts()
                        self.assertEqual(chips, ["SAP", "Snowflake", "Python", "Salesforce", "Kubernetes", "Power BI", "Workday", "PostgreSQL"])
                        page.get_by_role("button", name="Filter by SAP").click()
                        page.wait_for_function("demoPayload?.meta.filters.technology?.includes('sap')")
                        page.get_by_role("button", name="Filter by Python").click()
                        page.wait_for_function("demoPayload?.meta.filters.technology?.length === 2")
                        self.assertTrue(page.get_by_role("button", name="Filter by Salesforce").is_disabled())
                        page.locator("#tab-json").click()
                        self.assertTrue(page.locator("#panel-json").is_visible())
                        self.assertIn("Acme 1", page.locator("#demo-json").inner_text())
                        self.assertNotIn("CANARY", page.locator("#demo-json").inner_text())
                        for marker in ("Snowflake", "Salesforce", "logo_url", "active_postings_count"):
                            self.assertIn(marker, page.locator("#demo-json").inner_text())
                        page.evaluate("window.__copied='';navigator.clipboard.writeText=text=>{window.__copied=text;return Promise.resolve();}")
                        page.locator("#copy-json").click()
                        page.wait_for_function("window.__copied.includes('Acme 1')")
                        page.locator("#tab-curl").click()
                        curl = page.locator("#demo-curl").inner_text()
                        self.assertIn("https://api.nivult.com/v1/companies", curl)
                        self.assertIn("X-Api-Key: YOUR_API_KEY", curl)
                        self.assertIn("limit=25", curl)
                        self.assertIn("technology=sap,python", curl)
                        self.assertNotIn("limit=5", curl)
                        curl_style = page.locator("#demo-curl").evaluate(
                            "el => ({whiteSpace:getComputedStyle(el).whiteSpace,overflowX:getComputedStyle(el).overflowX})")
                        self.assertEqual(curl_style, {"whiteSpace": "pre", "overflowX": "auto"})
                        self.assertTrue(all(line.strip() for line in curl.splitlines()))
                        page.locator("#copy-curl").click()
                        page.wait_for_function("window.__copied.includes('limit=25')")
                        page.locator("#tab-curl").focus()
                        page.keyboard.press("ArrowRight")
                        self.assertTrue(page.locator("#panel-preview").is_visible())
                        page.locator("#tab-off").click()
                        page.wait_for_function("demoPayload?.data[0]?.title === 'Data Engineer 1'")
                        self.assertEqual(page.locator("[data-demo-real-row]").count(), 5)
                        self.assertEqual(page.locator("[data-demo-teaser]").count(), 2)
                        page.wait_for_function("[...document.querySelectorAll('[data-company-logo]')].every(img => img.complete && img.naturalWidth > 0)")
                        self.assertEqual(page.locator("[data-company-logo]").count(), 5)
                        self.assertTrue(page.locator("[data-company-logo]").evaluate_all(
                            "imgs => imgs.every(img => img.getAttribute('src') === '/loghi/greenhouse.png')"))
                        self.assertNotIn("CANARY", page.locator("#demo-json").inner_text())
                        self.assertEqual(page.locator("#tab-off").get_attribute("aria-selected"), "true")
                        self.assertIn("Search roles", page.locator("#q").get_attribute("placeholder"))
                        self.assertTrue(page.locator("#demo-recency-wrap").is_visible())
                        self.assertFalse(page.locator("#demo-work-wrap").is_visible())
                        page.locator("#demo-recency").select_option("7d")
                        page.wait_for_function("demoPayload?.meta.filters.recency === '7d'")
                        page.locator("#tab-curl").click()
                        curl = page.locator("#demo-curl").inner_text()
                        self.assertIn("https://api.nivult.com/v1/jobs", curl)
                        self.assertIn("posted_after=2026-11-23T00:00:00+00:00", curl)
                        self.assertNotIn("recency=7d", curl)
                        page.locator("#tab-preview").click()
                        schema_toggle = page.locator('button[aria-controls="json-azienda"]')
                        self.assertEqual(schema_toggle.get_attribute("aria-expanded"), "false")
                        schema_toggle.click()
                        self.assertEqual(schema_toggle.get_attribute("aria-expanded"), "true")
                        self.assertIn("is-expanded", page.locator("#json-azienda").get_attribute("class"))
                        schema_toggle.click()
                        self.assertEqual(schema_toggle.get_attribute("aria-expanded"), "false")
                        if width <= 900:
                            self.assertGreaterEqual(float(page.locator("#q").evaluate("el => parseFloat(getComputedStyle(el).fontSize)")), 16)

                        columns = page.locator(".pricing-grid").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length")
                        expected_columns = 1 if width <= 768 else (2 if width <= 1100 else 4)
                        self.assertEqual(columns, expected_columns)
                        if width <= 390:
                            hero_bottom = page.locator("#hero-trial").evaluate("el => el.getBoundingClientRect().bottom + scrollY")
                            hero_top = page.locator(".hero-section").evaluate("el => el.getBoundingClientRect().top + scrollY")
                            self.assertLessEqual(hero_bottom - hero_top, height)

                        page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
                        page.wait_for_function("document.querySelector('#pill-booking').getAttribute('aria-hidden') === 'true'", timeout=5000)
                        self.assertEqual(page.locator("#pill-booking").get_attribute("aria-hidden"), "true")
                        self.assertEqual(page.locator("#pill-booking").evaluate("el => getComputedStyle(el).opacity"), "0")
                        overlaps = page.evaluate("""() => {
                          const pillEl = document.querySelector('#pill-booking');
                          if (getComputedStyle(pillEl).opacity === '0') return [];
                          const pill = pillEl.getBoundingClientRect();
                          return [...document.querySelectorAll('footer a, footer p, footer span')].flatMap(el => {
                            const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                            if (s.display === 'none' || r.width === 0 || r.height === 0) return [];
                            const overlap = r.left < pill.right && r.right > pill.left && r.top < pill.bottom && r.bottom > pill.top;
                            return overlap ? [{text:(el.innerText || '').slice(0,100), rect:r.toJSON()}] : [];
                          });
                        }""")
                        self.assertEqual(overlaps, [], f"floating CTA overlaps footer at {viewport}: {overlaps}")
                        self.check_layout(page, width)
                        final = page.evaluate("""() => ({
                          scrollWidth: document.documentElement.scrollWidth,
                          clientWidth: document.documentElement.clientWidth
                        })""")
                        result["finalScrollWidth"] = final["scrollWidth"]
                        self.assertLessEqual(final["scrollWidth"], final["clientWidth"])
                        if viewport in ("390x844", "1024x768", "1440x900"):
                            self.capture_sections(page, viewport)
                        self.assertEqual(console_errors, [])
                        self.assertEqual(page_errors, [])
                        result["status"] = "passed"
                    except Exception as exc:
                        result["status"] = "failed"
                        result["failure"] = str(exc)
                        page.screenshot(path=str(ARTIFACTS / f"landing-{viewport}-failure.png"), full_page=True)
                        raise
                    finally:
                        result["consoleErrors"] = console_errors
                        result["pageErrors"] = page_errors
                        (ARTIFACTS / "chromium-report.json").write_text(
                            json.dumps(self.results, indent=2, ensure_ascii=False))
                        page.close()
            browser.close()

    def test_coverage_live_hydration_and_clean_static_fallback(self):
        from playwright.sync_api import sync_playwright

        live_coverage = dict(DEMO_COVERAGE)
        live_coverage["category"] = 88.8
        live_coverage["companies"] = dict(DEMO_COVERAGE["companies"])
        live_coverage["companies"]["domain"] = 66.6
        live_stats = dict(DEMO_STATS)
        live_stats.update({
            "export_date": "2026-12-05", "companies_rows": 123456, "jobs_rows": 7654321,
        })
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.route("https://api.nivult.com/v1/demo/companies?*",
                       lambda route: fulfill_demo(route, "companies"))
            page.route("https://api.nivult.com/v1/demo/jobs?*",
                       lambda route: fulfill_demo(route, "jobs"))
            page.route("https://api.nivult.com/v1/coverage", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(live_coverage)))
            page.route("https://api.nivult.com/v1/demo/stats", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(live_stats)))
            page.goto(self.base_url, wait_until="networkidle")
            self.assertIn("Snapshot 2026-12-05", page.locator("#coverage-meta").inner_text())
            self.assertEqual(page.locator("#coverage-company-count").inner_text(),
                             "123,456 company records in this snapshot")
            self.assertEqual(page.locator("#coverage-job-count").inner_text(),
                             "7,654,321 job postings in this snapshot")
            for selector, expected in (
                    ("#tab-copertura", {k: v for k, v in live_coverage.items() if k != "companies"}),
                    ("#tab-copertura-az", live_coverage["companies"])):
                values = page.locator(f"{selector} tr").evaluate_all("""rows =>
                  Object.fromEntries(rows.flatMap(row => {
                    const field = row.querySelector('.font-mono');
                    const bar = row.querySelector('.cov-bar');
                    return field && bar ? [[field.textContent, Number(bar.dataset.v)]] : [];
                  }))""")
                self.assertEqual(values, expected)
            page.close()

            fallback = browser.new_page(viewport={"width": 1280, "height": 800})
            fallback.route("https://api.nivult.com/v1/demo/companies?*",
                           lambda route: fulfill_demo(route, "companies"))
            fallback.route("https://api.nivult.com/v1/demo/jobs?*",
                           lambda route: fulfill_demo(route, "jobs"))
            fallback.route("https://api.nivult.com/v1/coverage", lambda route: route.fulfill(
                status=503, content_type="application/json", body="{}"))
            fallback.route("https://api.nivult.com/v1/demo/stats", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(live_stats)))
            fallback.goto(self.base_url, wait_until="networkidle")
            self.assertIn("Snapshot 2026-12-05", fallback.locator("#coverage-meta").inner_text())
            self.assertEqual(fallback.locator("#coverage-company-count").inner_text(),
                             "123,456 company records in this snapshot")
            self.assertEqual(fallback.locator("#coverage-job-count").inner_text(),
                             "7,654,321 job postings in this snapshot")
            category = fallback.locator("#tab-copertura tr", has_text="category")
            self.assertEqual(category.locator(".cov-bar").get_attribute("data-v"), "97.5")
            fallback_stats = fallback.locator("[data-stat]").evaluate_all(
                "els => els.map(el => el.textContent)")
            for expected in ("6.6M+", "73,000+", "240+", "60+"):
                self.assertIn(expected, fallback_stats)
            self.assertNotIn("0+", fallback_stats)
            fallback.close()
            browser.close()

    def test_counters_update_when_coverage_incomplete_or_500(self):
        from playwright.sync_api import sync_playwright

        live_stats = dict(DEMO_STATS)
        live_stats.update({
            "jobs": 6344291, "companies": 73736, "countries": 248, "platforms": 66,
            "export_date": "2026-12-16", "jobs_rows": 6344291, "companies_rows": 73736,
        })
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            for label, coverage_response in (
                    ("incomplete", {"status": 200, "body": TODAY_COVERAGE_RESPONSE}),
                    ("error-500", {"status": 500, "body": {"detail": "boom"}})):
                with self.subTest(coverage=label):
                    page = browser.new_page(viewport={"width": 1280, "height": 800})
                    page_errors = []
                    page.on("pageerror", lambda exc, errors=page_errors: errors.append(str(exc)))
                    page.route("https://api.nivult.com/v1/demo/companies?*",
                               lambda route: fulfill_demo(route, "companies"))
                    page.route("https://api.nivult.com/v1/demo/jobs?*",
                               lambda route: fulfill_demo(route, "jobs"))
                    page.route("https://api.nivult.com/v1/coverage", lambda route, _req, r=coverage_response: (
                        route.abort() if "status" not in r else route.fulfill(
                            status=r["status"], content_type="application/json", body=json.dumps(r["body"]))))
                    page.route("https://api.nivult.com/v1/demo/stats", lambda route: route.fulfill(
                        status=200, content_type="application/json", body=json.dumps(live_stats)))
                    page.goto(self.base_url, wait_until="networkidle", timeout=45000)
                    stats = page.locator("[data-stat]").evaluate_all("els => els.map(el => el.textContent)")
                    for expected in ("6.3M+", "73,000+", "240+", "60+"):
                        self.assertIn(expected, stats)
                    self.assertNotIn("0+", stats)
                    self.assertIn("Snapshot 2026-12-16", page.locator("#coverage-meta").inner_text())
                    self.assertEqual(page.locator("#coverage-company-count").inner_text(),
                                     "73,736 company records in this snapshot")
                    self.assertEqual(page.locator("#coverage-job-count").inner_text(),
                                     "6,344,291 job postings in this snapshot")
                    category = page.locator("#tab-copertura tr", has_text="category")
                    self.assertEqual(category.locator(".cov-bar").get_attribute("data-v"), "97.5")
                    domain = page.locator("#tab-copertura-az tr", has_text="domain")
                    expected_domain = "66.6" if label == "incomplete" else "82.1"
                    self.assertEqual(domain.locator(".cov-bar").get_attribute("data-v"), expected_domain)
                    self.assertEqual(page_errors, [])
                    page.close()
            zero_page = browser.new_page(viewport={"width": 1280, "height": 800})
            zero_page.route("https://api.nivult.com/v1/demo/companies?*",
                            lambda route: fulfill_demo(route, "companies"))
            zero_page.route("https://api.nivult.com/v1/demo/jobs?*",
                            lambda route: fulfill_demo(route, "jobs"))
            zero_page.route("https://api.nivult.com/v1/coverage", lambda route: route.fulfill(
                status=500, content_type="application/json", body="{}"))
            zero_page.route("https://api.nivult.com/v1/demo/stats", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"jobs": 0, "companies": 0, "countries": 0, "platforms": 0})))
            zero_page.goto(self.base_url, wait_until="networkidle")
            zero_stats = zero_page.locator("[data-stat]").evaluate_all("els => els.map(el => el.textContent)")
            self.assertNotIn("0+", zero_stats)
            self.assertEqual(zero_stats.count("240+"), 1)
            zero_page.close()
            browser.close()

    def test_tech_pills_are_legible_and_aligned_at_three_widths(self):
        from playwright.sync_api import sync_playwright

        technologies = ["Docker", "Kubernetes", "TypeScript", "JavaScript", "PostgreSQL"]
        companies = demo_payload("companies")
        companies["data"] = [{
            **companies["data"][0], "company": "Aldi Süd", "domain": "aldi-sued.de",
            "ats": "successfactors", "technologies": technologies,
        }]
        companies["count_page"] = 1
        jobs = demo_payload("jobs")
        jobs["data"] = [{
            **jobs["data"][0], "title": "Backend Engineer", "company": "Aldi Süd",
            "company_domain": "aldi-sued.de", "ats": "successfactors",
            "technologies": technologies,
        }]
        jobs["count_page"] = 1
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            for width, height in ((1440, 900), (820, 1180), (390, 844)):
                with self.subTest(width=width):
                    page = browser.new_page(viewport={"width": width, "height": height})
                    page.route("https://api.nivult.com/v1/demo/stats", lambda route: route.fulfill(
                        status=200, content_type="application/json", body=json.dumps(DEMO_STATS)))
                    page.route("https://api.nivult.com/v1/coverage", lambda route: route.fulfill(
                        status=200, content_type="application/json", body=json.dumps(DEMO_COVERAGE)))
                    page.route("https://api.nivult.com/v1/demo/companies?*",
                               lambda route: route.fulfill(status=200, content_type="application/json",
                                                          body=json.dumps(companies)))
                    page.route("https://api.nivult.com/v1/demo/jobs?*",
                               lambda route: route.fulfill(status=200, content_type="application/json",
                                                          body=json.dumps(jobs)))
                    page.goto(self.base_url, wait_until="networkidle")
                    geometries = {}
                    for mode, tab in (("companies", "#tab-tec"), ("jobs", "#tab-off")):
                        page.locator(tab).click()
                        page.wait_for_selector("[data-demo-real-row]")
                        pills = page.locator(".demo-tech > span:not([data-tech-overflow])")
                        self.assertEqual(pills.all_inner_texts(), ["Docker", "Kubernetes"])
                        overflow = page.locator("[data-tech-overflow]")
                        self.assertEqual(overflow.inner_text(), "+3")
                        self.assertEqual(overflow.get_attribute("title"),
                                         "TypeScript, JavaScript, PostgreSQL")
                        self.assertTrue(pills.evaluate_all(
                            "els => els.every(el => el.scrollWidth <= el.clientWidth + 1)"))
                        layout = page.locator(".demo-row").first.evaluate("""row => {
                          const tech = row.querySelector('.demo-tech');
                          const activity = row.querySelector('.demo-activity');
                          const intersects = (a, b) => {
                            const x = a.getBoundingClientRect(), y = b.getBoundingClientRect();
                            return Math.min(x.right, y.right) - Math.max(x.left, y.left) > 1 &&
                              Math.min(x.bottom, y.bottom) - Math.max(x.top, y.top) > 1;
                          };
                          const track = tech.getBoundingClientRect();
                          return {
                            display: getComputedStyle(row).display,
                            columns: getComputedStyle(row).gridTemplateColumns,
                            techX: track.x, techWidth: track.width,
                            overflow: document.documentElement.scrollWidth > innerWidth,
                            pillsOutside: [...tech.children].some(el => {
                              const r = el.getBoundingClientRect();
                              return r.left < track.left - 1 || r.right > track.right + 1 ||
                                r.top < track.top - 1 || r.bottom > track.bottom + 1;
                            }),
                            overlap: intersects(tech, activity),
                          };
                        }""")
                        self.assertFalse(layout.pop("overflow"))
                        self.assertFalse(layout.pop("pillsOutside"))
                        self.assertFalse(layout.pop("overlap"))
                        geometries[mode] = layout
                    self.assertEqual(geometries["companies"]["display"],
                                     geometries["jobs"]["display"])
                    self.assertEqual(geometries["companies"]["columns"],
                                     geometries["jobs"]["columns"])
                    self.assertAlmostEqual(geometries["companies"]["techX"],
                                           geometries["jobs"]["techX"], delta=1)
                    self.assertAlmostEqual(geometries["companies"]["techWidth"],
                                           geometries["jobs"]["techWidth"], delta=1)
                    page.close()
            browser.close()

    def test_live_typing_json_curl_reset_and_stale_response_abort(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.route("https://api.nivult.com/v1/demo/companies?*",
                       lambda route: fulfill_demo(route, "companies"))
            page.route("https://api.nivult.com/v1/demo/jobs?*",
                       lambda route: fulfill_demo(route, "jobs"))
            page.goto(self.base_url, wait_until="networkidle", timeout=45000)
            page.locator("#q").fill("danone")
            page.locator("#risultati").get_by_text("Danone", exact=True).wait_for()
            page.locator("#tab-json").click()
            companies = json.loads(page.locator("#demo-json").inner_text())
            assert companies["meta"]["filters"]["q"] == "danone"
            assert companies["data"][0]["company"] == "Danone"
            page.locator("#tab-curl").click()
            assert "q=danone" in page.locator("#demo-curl").inner_text()
            assert "/v1/companies" in page.locator("#demo-curl").inner_text()

            page.locator("#q").fill("stripe")
            with page.expect_response(lambda response: "/demo/companies" in response.url
                                      and "q=stripe" in response.url, timeout=5000):
                page.locator("#q").press("Enter")
            page.locator("#tab-preview").click()
            page.get_by_text("Stripe Corp", exact=True).wait_for()
            page.locator("#tab-curl").click()
            assert "q=stripe" in page.locator("#demo-curl").inner_text()

            with page.expect_response(lambda response: "/demo/jobs" in response.url):
                page.locator("#tab-off").click()
            page.locator("#q").fill("python")
            page.get_by_text("Python Engineer", exact=True).wait_for()
            page.locator("#tab-json").click()
            jobs = json.loads(page.locator("#demo-json").inner_text())
            assert jobs["meta"]["filters"]["q"] == "python"
            assert jobs["data"][0]["title"] == "Python Engineer"
            page.locator("#tab-curl").click()
            assert "q=python" in page.locator("#demo-curl").inner_text()
            assert "/v1/jobs" in page.locator("#demo-curl").inner_text()

            with page.expect_response(lambda response: "/demo/jobs" in response.url):
                page.locator("#demo-reset").click()
            page.locator("#tab-preview").click()
            page.get_by_text("Data Engineer 1", exact=True).wait_for()
            assert page.locator("#q").input_value() == ""
            assert "q=" not in page.locator("#demo-curl").inner_text()
            with page.expect_response(lambda response: "/demo/companies" in response.url):
                page.locator("#tab-tec").click()

            slow = demo_payload("companies")
            fast = demo_payload("companies")
            slow["data"][0]["company"] = "Slow Corp"
            fast["data"][0]["company"] = "Fast Corp"
            page.evaluate("""async payloads => {
              window.fetch = (url, options) => new Promise(resolve => {
                const slow = url.includes('q=slow');
                const payload = slow ? payloads.slow : payloads.fast;
                if (slow) {
                  window.slowSignal = options.signal;
                  window.resolveSlow = () => resolve(new Response(JSON.stringify(payload),
                    {status: 200, headers: {'Content-Type': 'application/json'}}));
                } else {
                  resolve(new Response(JSON.stringify(payload),
                    {status: 200, headers: {'Content-Type': 'application/json'}}));
                }
              });
              document.querySelector('#q').value = 'slow';
              cerca(true);
              await new Promise(resolve => setTimeout(resolve, 30));
              document.querySelector('#q').value = 'fast';
              cerca(true);
            }""", {"slow": slow, "fast": fast})
            page.get_by_text("Fast Corp", exact=True).wait_for()
            assert page.evaluate("window.slowSignal.aborted") is True
            page.evaluate("window.resolveSlow()")
            page.wait_for_timeout(100)
            self.assertIn("Fast Corp", page.locator("#risultati").inner_text())
            self.assertNotIn("Slow Corp", page.locator("#risultati").inner_text())
            browser.close()

    def test_attribute_payload_cannot_create_or_execute_html_handlers(self):
        from playwright.sync_api import sync_playwright

        hostile = 'https://cdn.example/x" onerror="window.__injected=1'
        payload = {
            "data": [{
                "company": 'Acme "quoted"', "domain": "acme.example", "country": "DE",
                "employee_range": "201-500", "ats": "greenhouse", "source_type": "direct",
                "logo_url": hostile, "active_postings_count": 1, "posted_30d_count": 1,
                "technologies": ["SAP", "Python", "Snowflake", 'Salesforce" data-injected="yes'],
                "snapshot_date": "2026-11-30",
            }],
            "count_page": 1, "has_more": False,
            "meta": {"source": "daily_snapshot", "snapshot_date": "2026-11-30",
                     "wave3_filters_enabled": False, "filters": {}, "limit": 5},
        }
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.add_init_script("window.__injected=0")
            page.route("https://api.nivult.com/v1/demo/companies?*", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(payload)))
            page.route("https://cdn.example/*", lambda route: route.abort())
            page.route("https://api.nivult.com/favicon/acme.example", lambda route: route.fulfill(
                status=200, content_type="image/png",
                body=(ROOT / "vetrina" / "loghi" / "greenhouse.png").read_bytes()))
            page.goto(self.base_url, wait_until="networkidle", timeout=45000)
            page.wait_for_function("demoPayload?.data.length === 1")
            page.wait_for_function("document.querySelector('[data-company-logo]')?.src.endsWith('/favicon/acme.example')")
            self.assertGreater(page.locator("[data-company-logo]").evaluate("img => img.naturalWidth"), 0)
            self.assertEqual(page.evaluate("window.__injected"), 0)
            self.assertEqual(page.locator("[data-injected]").count(), 0)
            self.assertEqual(page.locator("[data-demo-real-row]").count(), 1)
            self.assertEqual(page.locator("[data-demo-teaser]").count(), 2)
            self.assertIn('Salesforce" data-injected="yes',
                          page.locator("[data-tech-overflow]").get_attribute("title"))
            browser.close()

    def test_wave3_empty_state_and_429_recovery(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
            page.route("https://api.nivult.com/v1/demo/companies?*",
                       lambda route: fulfill_demo(route, "companies", wave3=True))
            page.route("https://api.nivult.com/v1/demo/jobs?*",
                       lambda route: fulfill_demo(route, "jobs", wave3=True))
            page.goto(self.base_url, wait_until="networkidle", timeout=45000)
            page.locator("#tab-off").click()
            page.wait_for_function("demoPayload?.data[0]?.title === 'Data Engineer 1'")
            self.assertTrue(page.locator("#demo-work-wrap").is_visible())
            page.locator("#demo-work").select_option("remote")
            page.wait_for_function("demoPayload?.meta.filters.remote === 'remote'")
            page.locator("#tab-curl").click()
            self.assertIn("remote=remote", page.locator("#demo-curl").inner_text())
            page.close()

            page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
            page.route("https://api.nivult.com/v1/demo/companies?*",
                       lambda route: fulfill_demo(route, "companies"))

            def empty(route):
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "data": [], "count_page": 0, "has_more": False,
                    "meta": {"source": "daily_snapshot", "snapshot_date": "2026-11-30",
                             "wave3_filters_enabled": False, "filters": {"q": "nothing"}, "limit": 5},
                }))

            page.route("https://api.nivult.com/v1/demo/companies?*", empty)
            page.goto(self.base_url, wait_until="networkidle", timeout=45000)
            self.assertIn("No live companies", page.locator("#risultati").inner_text())
            self.assertFalse(page.locator("#demo-conversion").is_visible())
            page.unroute("https://api.nivult.com/v1/demo/companies?*", empty)
            page.locator("#demo-empty-reset").click()
            page.locator("#risultati").get_by_text("Acme 1", exact=True).wait_for()
            self.assertEqual(page.locator("[data-demo-real-row]").count(), 5)

            def limited(route):
                route.fulfill(status=429, headers={
                                  "Retry-After": "17",
                                  "Access-Control-Expose-Headers": "Retry-After"},
                              content_type="application/json",
                              body=json.dumps({"detail": "demo rate limit exceeded"}))

            page.route("https://api.nivult.com/v1/demo/companies?*", limited)
            page.locator("#q").fill("rate")
            page.locator("#demo-retry").wait_for()
            self.assertIn("Try again in 17 seconds", page.locator("#risultati").inner_text())
            self.assertEqual(page.locator("[data-demo-real-row]").count(), 0)
            page.unroute("https://api.nivult.com/v1/demo/companies?*", limited)
            with page.expect_response(lambda response: "/demo/companies" in response.url,
                                      timeout=10000) as retry_response:
                page.get_by_role("button", name="Retry").click()
            self.assertEqual(retry_response.value.status, 200)
            page.locator("#risultati").get_by_text("Rate Corp", exact=True).wait_for()
            self.assertEqual(page.locator("[data-demo-real-row]").count(), 5)
            page.close()
            browser.close()

    def test_static_api_docs(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            requests, console_errors, page_errors = [], [], []
            page.on("request", lambda request: requests.append(request.url))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.goto(self.base_url + "docs/", wait_until="networkidle", timeout=60000)
            page.get_by_role("heading", name="Search live job postings", exact=True).wait_for(timeout=30000)
            for group in ("Companies", "Delta Feed", "Account & Coverage", "Public Demo"):
                page.get_by_role("button", name=f"Open Group - {group}", exact=True).click()
            page.get_by_text("Legacy alias for the anonymous sample export", exact=False).last.wait_for(timeout=15000)
            text = page.locator("body").inner_text()
            for marker in (
                    "Search live job postings", "Search company records", "Get one company record",
                    "Delta feed: new, updated and closed events", "Coverage for documented fields",
                    "Get current credit usage", "Anonymous technology demo",
                    "Query five live-index company previews", "Query five live-index posting previews",
                    "Anonymous dataset statistics", "Download an anonymous sample export",
                    "Legacy alias for the anonymous sample export"):
                self.assertIn(marker, text)
            self.assertTrue(any(url == self.base_url + "openapi.json" for url in requests))
            for path in ("", "docs/", "openapi.json", "docs/standalone.js", "docs/style.css", "ats/", "job-board/", "terms", "privacy", "booking", "account"):
                response = page.request.get(self.base_url + path)
                self.assertEqual(response.status, 200, path)
            for url in requests:
                self.assertTrue(url.startswith(self.base_url), url)
                self.assertNotRegex(url, r"scalar\.com|cdn\.jsdelivr\.net|unpkg\.com")
            self.assertEqual(console_errors, [])
            self.assertEqual(page_errors, [])
            page.screenshot(path=str(ARTIFACTS / "docs-1440x900.png"), full_page=False)
            browser.close()


if __name__ == "__main__":
    unittest.main()
