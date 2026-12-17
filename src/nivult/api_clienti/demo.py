from __future__ import annotations

import copy
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import psycopg
import psycopg_pool

from nivult.ats.tech_projection import filtra_tecnologie, normalizza_filtro_tecnologie

from . import dati, opensearch, vivo
from .explorer import clean_company_name

log = logging.getLogger(__name__)

DEMO_LIMIT = 5
DEMO_CACHE_TTL = 600
_REMOTE = frozenset({"remote", "hybrid", "onsite"})
_REMOTE_SCOPE = frozenset({"unknown", "worldwide", "country", "state", "city"})
_ATS_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def wave3_filters_enabled() -> bool:
    return os.environ.get("DEMO_WAVE3_FILTERS_ENABLED", "0").strip().lower() in (
        "1", "true", "yes", "on")


class DemoCache:
    def __init__(self, clock=time.monotonic, ttl: int = DEMO_CACHE_TTL,
                 max_entries: int = 512) -> None:
        self._clock = clock
        self._ttl = ttl
        self._max_entries = max_entries
        self._items: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple) -> dict | None:
        now = self._clock()
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            expires, payload = item
            if expires <= now:
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return copy.deepcopy(payload)

    def set(self, key: tuple, payload: dict) -> None:
        with self._lock:
            self._items[key] = (self._clock() + self._ttl, copy.deepcopy(payload))
            self._items.move_to_end(key)
            while len(self._items) > self._max_entries:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


_cache = DemoCache()
_snapshot = None
_snapshot_lock = threading.Lock()


def clear_cache() -> None:
    global _snapshot
    _cache.clear()
    with _snapshot_lock:
        _snapshot = None


def _single(params, key: str) -> str | None:
    values = params.getlist(key) if hasattr(params, "getlist") else [params[key]] if key in params else []
    if len(values) > 1:
        raise ValueError(f"{key} accepts one value; use commas only for technology")
    return values[0] if values else None


def normalize_filters(kind: str, params) -> dict:
    wave3 = wave3_filters_enabled()
    allowed = {"q", "technology", "country", "ats", "limit"}
    if kind == "jobs":
        allowed.add("recency")
        if wave3:
            allowed.update(("remote", "remote_scope", "geoname_id"))
    elif kind != "companies":
        raise ValueError("unknown demo dataset")
    unknown = sorted(set(params.keys()) - allowed)
    if unknown:
        if not wave3 and unknown[0] in {"remote", "remote_scope", "geoname_id"}:
            raise ValueError("Wave 3 filters are not enabled")
        raise ValueError(f"unsupported demo parameter: {unknown[0]}")

    out: dict = {}
    q = (_single(params, "q") or "").strip()
    if len(q) > 80:
        raise ValueError("q must be at most 80 characters")
    if q:
        out["q"] = q

    raw_technologies = _single(params, "technology") or ""
    technologies = []
    seen = set()
    for value in raw_technologies.split(","):
        value = value.strip()
        if not value:
            continue
        canonical, _valid = normalizza_filtro_tecnologie(value)
        value = (canonical or value).strip().lower()
        if len(value) > 80:
            raise ValueError("technology values must be at most 80 characters")
        if value not in seen:
            technologies.append(value)
            seen.add(value)
    if len(technologies) > 2:
        raise ValueError("technology accepts at most 2 comma-separated values")
    if technologies:
        out["technologies"] = technologies

    country = (_single(params, "country") or "").strip().upper()
    if country:
        if not re.fullmatch(r"[A-Z]{2}", country):
            raise ValueError("country must be one ISO 3166-1 alpha-2 code")
        out["country"] = country

    ats = (_single(params, "ats") or "").strip().lower()
    if ats:
        if not _ATS_RX.fullmatch(ats):
            raise ValueError("ats must be one valid platform slug")
        ats = "bundesanstellung" if ats == "bundesagentur" else ats
        if ats not in dati.DEMO_DIRECT_ATS:
            raise ValueError("ats must be a direct ATS platform")
        out["ats"] = ats

    raw_limit = _single(params, "limit")
    try:
        limit = int(raw_limit) if raw_limit is not None else DEMO_LIMIT
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer from 1 to 5") from exc
    if isinstance(raw_limit, str) and str(limit) != raw_limit.strip():
        raise ValueError("limit must be an integer from 1 to 5")
    if not 1 <= limit <= DEMO_LIMIT:
        raise ValueError("limit must be an integer from 1 to 5")
    out["limit"] = limit

    recency = (_single(params, "recency") or "").strip().lower()
    if recency:
        if recency not in {"7d", "30d"}:
            raise ValueError("recency must be 7d or 30d")
        out["recency"] = recency
        days = 7 if recency == "7d" else 30
        out["posted_after"] = (datetime.now(UTC) - timedelta(days=days)).isoformat()

    for field, allowed_values in (("remote", _REMOTE), ("remote_scope", _REMOTE_SCOPE)):
        value = (_single(params, field) or "").strip().lower()
        if value:
            if value not in allowed_values:
                raise ValueError(f"{field} has an unsupported value")
            out[field] = value

    geoname_id = _single(params, "geoname_id")
    if geoname_id:
        try:
            out["geoname_id"] = int(geoname_id)
        except ValueError as exc:
            raise ValueError("geoname_id must be a positive integer") from exc
        if out["geoname_id"] <= 0 or str(out["geoname_id"]) != geoname_id.strip():
            raise ValueError("geoname_id must be a positive integer")
    return out


def _text(value, maximum: int = 500) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value[:maximum] or None


def _integer(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _iso(value) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else _text(value, 64)


_TECH_NAMES = {
    "sap": "SAP", "snowflake": "Snowflake", "python": "Python",
    "salesforce": "Salesforce", "kubernetes": "Kubernetes", "powerbi": "Power BI",
    "postgresql": "PostgreSQL", "aws": "AWS", "azure": "Azure", "gcp": "GCP",
    "msoffice": "Microsoft Office", "microsoftoffice": "Microsoft Office",
    "office365": "Microsoft Office", "msword": "Microsoft Word", "word": "Microsoft Word",
}
_TECH_HIGH_SIGNAL = frozenset({
    "sap", "snowflake", "python", "salesforce", "kubernetes", "powerbi", "postgresql",
    "aws", "azure", "gcp", "react", "java", "javascript", "typescript", "node.js",
    "docker", "terraform", "kafka", "spark", "dbt", "airflow", "servicenow", "workday",
    "saps4hana", "erp", "crm", "saas", "cloud", "dataengineering", "machinelearning",
})
_TECH_GENERIC = frozenset({
    "excel", "microsoftoffice", "microsoftword", "windows", "iphone", "android",
    "word", "msoffice", "msword", "office365", "haccp", "zoom", "ms-office",
})


def _tech_key(value: str) -> str:
    return re.sub(r"[^a-z0-9+#.]+", "", value.casefold())


def _technologies(value, company: str | None = None) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    curate = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("technology") or item.get("name")
        canonica = filtra_tecnologie([item])
        if canonica and canonica[0] not in curate:
            curate.append(canonica[0])
    company_key = _tech_key(company) if company else ""
    ranked = sorted(enumerate(curate), key=lambda item: (
        0 if _tech_key(item[1]) in _TECH_HIGH_SIGNAL else
        2 if _tech_key(item[1]) in _TECH_GENERIC else 1,
        item[0]))
    return [text for _, text in ranked if _tech_key(text) != company_key][:5]


_EMPLOYEE_BANDS = {
    "1-10": (1, 10), "11-50": (11, 50), "51-200": (51, 200),
    "201-500": (201, 500), "501-1000": (501, 1000),
    "1001-5000": (1001, 5000), "5001-10000": (5001, 10000),
    "10001+": (10001, None),
}
_EMPLOYEE_SOURCES = frozenset({
    "wikidata", "sito", "registro", "dichiarato", "pdl (free dataset)",
})


def _employee_range(row: dict) -> str | None:
    band = _text(row.get("size_range") or row.get("employee_range"), 40)
    employees = _integer(row.get("employees"))
    source = str(row.get("size_range_source") or row.get("employees_source")
                 or "").strip().casefold()
    if band not in _EMPLOYEE_BANDS or employees is None or source not in _EMPLOYEE_SOURCES:
        return None
    minimum, maximum = _EMPLOYEE_BANDS[band]
    if employees < minimum or maximum is not None and employees > maximum:
        return None
    if band == "10001+" and source != "wikidata":
        return None
    return band


def _is_root_domain(value) -> bool:
    domain = str(value or "").strip().casefold()
    labels = domain.split(".")
    if len(labels) == 2:
        return all(labels)
    second_level = {"co.uk", "org.uk", "com.au", "net.au", "org.au", "com.br",
                    "com.mx", "co.in", "co.jp", "com.sg", "co.za"}
    return len(labels) == 3 and ".".join(labels[-2:]) in second_level and all(labels)


def _logo_url(value) -> str | None:
    value = _text(value, 2048)
    if not value or any(char.isspace() or ord(char) < 32 or char in "\"'<>\\"
                        for char in value):
        return None
    if re.fullmatch(r"/loghi/[A-Za-z0-9._-]+\.(?:png|svg|webp|jpe?g)", value):
        return value
    parsed = urlsplit(value)
    if (parsed.scheme == "https" and parsed.hostname
            and not parsed.username and not parsed.password):
        return value
    return None


def _demo_logo(row: dict) -> str | None:
    default = _logo_url(row.get("default_logo_url"))
    if default:
        return default
    direct = _logo_url(row.get("company_logo_url") or row.get("logo") or row.get("logo_url"))
    if direct and direct.startswith("/loghi/"):
        return direct
    slug = str(row.get("company_slug") or "").strip().lower()
    if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,199}", slug):
        return f"https://api.nivult.com/logo/{slug}"
    domain = str(row.get("company_domain") or row.get("domain")
                 or row.get("website") or "").strip().lower()
    if re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.[a-z]{2,}", domain):
        return f"https://api.nivult.com/favicon/{domain}"
    return direct


def company_dto(row: dict, snapshot_date: str | None) -> dict:
    source = dati._senza_pii(row)
    company = clean_company_name(source.get("company") or source.get("name"))
    active = source.get("active_jobs")
    if active is None:
        active = source.get("active_postings_count")
    posted = source.get("jobs_posted_30d")
    if posted is None:
        posted = source.get("posted_30d_count")
    out = {
        "company": company,
        "domain": _text(source.get("domain") or source.get("website"), 255),
        "logo_url": _demo_logo(source),
        "country": _text(source.get("country"), 2),
        "employee_range": _employee_range(source),
        "ats": _text(source.get("ats"), 64),
        "source_type": _text(source.get("source_type"), 32),
        "active_postings_count": _integer(active),
        "posted_30d_count": _integer(posted),
        "technologies": _technologies(row.get("technologies"), company),
        "snapshot_date": _text(snapshot_date, 10),
    }
    return {key: value for key, value in out.items() if value is not None}


def job_dto(row: dict, wave3: bool) -> dict:
    source = dati._senza_pii(row)
    out = {
        "title": _text(source.get("title")),
        "company": clean_company_name(source.get("company")),
        "company_domain": _text(source.get("company_domain"), 255),
        "company_logo_url": _demo_logo(source),
        "country": _text(source.get("country"), 2),
        "city": _text(source.get("city"), 160),
        "ats": _text(source.get("ats"), 64),
        "source_type": _text(source.get("source_type"), 32),
        "technologies": _technologies(row.get("technologies")),
        "posted_at": _iso(source.get("posted_at")),
        "last_seen_at": _iso(source.get("last_seen") or source.get("updated_at")),
    }
    if wave3:
        out["work_mode"] = _text(source.get("remote"), 16)
        out["remote_scope"] = _text(source.get("remote_scope"), 16)
    return {key: value for key, value in out.items() if value is not None}


def _cache_key(kind: str, filters: dict, wave3: bool) -> tuple:
    values = []
    for key, value in sorted(filters.items()):
        if key == "posted_after":
            continue
        if isinstance(value, list):
            value = tuple(sorted(str(item).casefold() for item in value))
        elif isinstance(value, str):
            value = value.casefold()
        values.append((key, value))
    return kind, wave3, tuple(values)


def _public_filters(filters: dict) -> dict:
    out = {key: copy.deepcopy(value) for key, value in filters.items()
           if key not in {"limit", "posted_after"}}
    if "technologies" in out:
        out["technology"] = out.pop("technologies")
    if "recency" in filters:
        out["posted_after"] = filters["posted_after"]
    return out


def _payload(kind: str, filters: dict, rows: list[dict], has_more: bool,
             snapshot_date: str | None, source: str) -> dict:
    wave3 = wave3_filters_enabled()
    if kind == "companies":
        data = [company_dto(row, snapshot_date) for row in rows[:DEMO_LIMIT]]
    else:
        data = [job_dto(row, wave3) for row in rows[:DEMO_LIMIT]]
    return {
        "data": data,
        "count_page": len(data),
        "has_more": bool(has_more),
        "meta": {
            "source": source,
            "snapshot_date": snapshot_date,
            "wave3_filters_enabled": wave3,
            "filters": _public_filters(filters),
            "limit": filters["limit"],
        },
    }


def _cached(kind: str, filters: dict, loader) -> dict:
    wave3 = wave3_filters_enabled()
    key = _cache_key(kind, filters, wave3)
    cached = _cache.get(key)
    if cached is not None:
        return cached
    payload = loader()
    if kind == "jobs" and wave3 and filters.get("technologies"):
        try:
            payload["meta"]["technology_adoption"] = vivo.demo_technology_adoption(
                filters["technologies"])
        except (psycopg.Error, psycopg_pool.PoolTimeout) as exc:
            log.warning("demo technology_adoption non disponibile: %s", type(exc).__name__)
            payload["meta"]["technology_adoption"] = []
    _cache.set(key, payload)
    return payload


def companies(params) -> dict:
    filters = normalize_filters("companies", params)
    return _cached("companies", filters, lambda: _load_companies(filters))


def _row_technologies(row: dict) -> list[str]:
    values = row.get("technologies") or []
    out = []
    for value in values:
        if isinstance(value, dict):
            value = value.get("technology") or value.get("name")
        if isinstance(value, str):
            out.append(value)
    return out


def _company_b2b_technologies(row: dict) -> list[str]:
    company = clean_company_name(row.get("company") or row.get("name"))
    return [value for value in _technologies(_row_technologies(row), company)
            if _tech_key(value) in _TECH_HIGH_SIGNAL]


_ISO2_COUNTRIES = frozenset([
    "AD", "AE", "AF", "AG", "AI", "AL", "AM", "AO", "AQ", "AR", "AS", "AT", "AU", "AW",
    "AX", "AZ", "BA", "BB", "BD", "BE", "BF", "BG", "BH", "BI", "BJ", "BL", "BM", "BN",
    "BO", "BQ", "BR", "BS", "BT", "BV", "BW", "BY", "BZ", "CA", "CC", "CD", "CF", "CG",
    "CH", "CI", "CK", "CL", "CM", "CN", "CO", "CR", "CU", "CV", "CW", "CX", "CY", "CZ",
    "DE", "DJ", "DK", "DM", "DO", "DZ", "EC", "EE", "EG", "EH", "ER", "ES", "ET", "FI",
    "FJ", "FK", "FM", "FO", "FR", "GA", "GB", "GD", "GE", "GF", "GG", "GH", "GI", "GL",
    "GM", "GN", "GP", "GQ", "GR", "GS", "GT", "GU", "GW", "GY", "HK", "HM", "HN", "HR",
    "HT", "HU", "ID", "IE", "IL", "IM", "IN", "IO", "IQ", "IR", "IS", "IT", "JE", "JM",
    "JO", "JP", "KE", "KG", "KH", "KI", "KM", "KN", "KP", "KR", "KW", "KY", "KZ", "LA",
    "LB", "LC", "LI", "LK", "LR", "LS", "LT", "LU", "LV", "LY", "MA", "MC", "MD", "ME",
    "MF", "MG", "MH", "MK", "ML", "MM", "MN", "MO", "MP", "MQ", "MR", "MS", "MT", "MU",
    "MV", "MW", "MX", "MY", "MZ", "NA", "NC", "NE", "NF", "NG", "NI", "NL", "NO", "NP",
    "NR", "NU", "NZ", "OM", "PA", "PE", "PF", "PG", "PH", "PK", "PL", "PM", "PN", "PR",
    "PS", "PT", "PW", "PY", "QA", "RE", "RO", "RS", "RU", "RW", "SA", "SB", "SC", "SD",
    "SE", "SG", "SH", "SI", "SJ", "SK", "SL", "SM", "SN", "SO", "SR", "SS", "ST", "SV",
    "SX", "SY", "SZ", "TC", "TD", "TF", "TG", "TH", "TJ", "TK", "TL", "TM", "TN", "TO",
    "TR", "TT", "TV", "TW", "TZ", "UA", "UG", "UM", "US", "UY", "UZ", "VA", "VC", "VE",
    "VG", "VI", "VN", "VU", "WF", "WS", "YE", "YT", "ZA", "ZM", "ZW",
])
_CCTLD = {code.lower(): code for code in _ISO2_COUNTRIES
          if code.lower() not in {"ai", "cc", "co", "io", "me", "tv"}}
_CCTLD["uk"] = "GB"
_DEFAULT_PORTAL_MARKERS = (
    "jobsforhumanity", "jobgether", "jobboard", "joblistings", "careerswith",
    "mycareersfuture",
)
_DEFAULT_CONCATENATED_SUFFIXES = (
    "consulting", "humanity", "technologies", "solutions", "industries", "holdings",
    "enterprises",
)
_DEFAULT_LOCAL_LOGOS = frozenset({
    "/loghi/ashbyhq.png", "/loghi/bamboohr.png", "/loghi/breezy.png",
    "/loghi/greenhouse.png", "/loghi/icims.png", "/loghi/jazzhr.png",
    "/loghi/lever.png", "/loghi/personio.png", "/loghi/recruitee.png",
    "/loghi/rippling.png", "/loghi/smartrecruiters.png", "/loghi/successfactors.png",
    "/loghi/teamtailor.png", "/loghi/workable.png", "/loghi/workday.png",
    "/loghi/zohorecruit.png",
})
_DEFAULT_LOGO_HOST_BLOCKLIST = frozenset({
    "cdn.brandfetch.io", "logo.clearbit.com", "logo.dev",
})


def _default_company_name_ok(row: dict) -> bool:
    company = clean_company_name(row.get("company") or row.get("name"))
    if not dati.demo_company_name_ok(company) or company.islower():
        return False
    if str(row.get("company_name_source") or "").casefold() == "unresolved":
        return False
    key = _tech_key(company)
    if any(marker in key for marker in _DEFAULT_PORTAL_MARKERS):
        return False
    if not re.search(r"\s", company):
        folded = company.casefold()
        if any(folded.endswith(suffix) and len(folded) > len(suffix) + 2
               for suffix in _DEFAULT_CONCATENATED_SUFFIXES):
            return False
        connective = re.search(r"for|of", folded) if company[1:].islower() else None
        if connective and connective.start() >= 4 and len(folded) - connective.end() >= 4:
            return False
    return True


def _default_company_logo(row: dict) -> str | None:
    logo = _logo_url(row.get("raw_logo"))
    if not logo:
        return None
    if logo.startswith("/loghi/"):
        return logo if logo in _DEFAULT_LOCAL_LOGOS else None
    if (urlsplit(logo).hostname or "").casefold() in _DEFAULT_LOGO_HOST_BLOCKLIST:
        return None
    return logo


def _default_company_country(row: dict) -> str | None:
    country = str(row.get("headquarters_country") or "").strip().upper()
    if country not in _ISO2_COUNTRIES:
        return None
    if not _default_company_name_ok(row) or not _default_company_logo(row):
        return None
    domain = str(row.get("domain") or row.get("website") or "").strip().casefold()
    if re.search(r"(?:^|\.)(?:gov|gouv|gob|govt)(?:\.|$)", domain):
        return None
    tld = domain.rsplit(".", 1)[-1]
    if _CCTLD.get(tld) not in {None, country}:
        return None
    return country


def _default_company_order(rows: list[dict]) -> list[dict]:
    ranked = []
    for row in rows:
        technologies = _company_b2b_technologies(row)
        if len(technologies) < 2:
            continue
        employee_range = _employee_range(row)
        active = _integer(row.get("active_jobs") or row.get("active_postings_count")) or 0
        ranked.append((row, len(technologies), employee_range, active))
    ranked.sort(key=lambda item: (
        0 if _is_root_domain(item[0].get("domain") or item[0].get("website")) else 1,
        0 if item[2] else 1,
        -item[1], -item[3],
        str(item[0].get("company") or "").casefold(),
        str(item[0].get("ats") or ""), str(item[0].get("company_slug") or ""),
    ))
    strict = []
    for row, _, _, _ in ranked:
        country = _default_company_country(row)
        logo = _default_company_logo(row)
        if country is not None and logo is not None:
            strict.append({**row, "country": country, "default_logo_url": logo})
    return strict


def _snapshot_rows() -> dict:
    global _snapshot
    try:
        mtime = os.path.getmtime(dati._percorso)
    except OSError:
        mtime = None
    key = (dati._percorso, mtime)
    cached = _snapshot
    if cached is not None and cached["key"] == key:
        return cached
    with _snapshot_lock:
        cached = _snapshot
        if cached is not None and cached["key"] == key:
            return cached
        companies, jobs, snapshot_date, loaded_key = dati.demo_snapshot()
        _snapshot = {"key": loaded_key, "companies": companies,
                     "companies_default": _default_company_order(companies), "jobs": jobs,
                     "snapshot_date": snapshot_date}
        return _snapshot


def _snapshot_match(row: dict, filters: dict, kind: str) -> bool:
    if filters.get("country") and str(row.get("country") or "").upper() != filters["country"]:
        return False
    if filters.get("ats") and str(row.get("ats") or "").lower() != filters["ats"]:
        return False
    technologies = _row_technologies(row)
    if filters.get("technologies"):
        available = {value.casefold() for value in technologies}
        if not any(value in available for value in filters["technologies"]):
            return False
    if filters.get("remote") and row.get("remote") != filters["remote"]:
        return False
    if filters.get("posted_after"):
        try:
            posted = datetime.fromisoformat(str(row["posted_at"]))
            threshold = datetime.fromisoformat(filters["posted_after"])
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=UTC)
            if threshold.tzinfo is None:
                threshold = threshold.replace(tzinfo=UTC)
        except (KeyError, TypeError, ValueError):
            return False
        if posted < threshold:
            return False
    if filters.get("q"):
        fields = ([row.get("company"), row.get("domain"), *technologies] if kind == "companies"
                  else [row.get("title"), row.get("company"), row.get("company_domain"),
                        *technologies])
        haystack = " ".join(str(value) for value in fields if value).casefold()
        if filters["q"].casefold() not in haystack:
            return False
    return True


def _snapshot_select(rows: list[dict], filters: dict, kind: str,
                     diversify: bool = False) -> tuple[list[dict], bool]:
    selected = []
    deferred = []
    seen_domains = set()
    band_counts = {}
    has_more = False
    for row in rows:
        if not _snapshot_match(row, filters, kind):
            continue
        domain = str(row.get("domain") or "").casefold() if kind == "companies" else ""
        if domain and domain in seen_domains:
            continue
        band = _employee_range(row) if diversify and kind == "companies" else None
        if diversify and band_counts.get(band, 0) >= 2:
            deferred.append(row)
            continue
        if len(selected) >= filters["limit"]:
            has_more = True
            break
        selected.append(row)
        if domain:
            seen_domains.add(domain)
        if diversify:
            band_counts[band] = band_counts.get(band, 0) + 1
    if diversify and len(selected) < filters["limit"]:
        for row in deferred:
            domain = str(row.get("domain") or "").casefold() if kind == "companies" else ""
            if domain and domain in seen_domains:
                continue
            if len(selected) >= filters["limit"]:
                has_more = True
                break
            selected.append(row)
            if domain:
                seen_domains.add(domain)
    if len(selected) >= filters["limit"] and deferred:
        has_more = True
    return selected, has_more


def _load_companies(filters: dict) -> dict:
    snapshot = _snapshot_rows()
    default = not any(key != "limit" for key in filters)
    source = snapshot["companies_default"] if default else snapshot["companies"]
    rows, has_more = _snapshot_select(source, filters, "companies", diversify=default)
    return _payload("companies", filters, rows, has_more,
                    snapshot["snapshot_date"], "daily_snapshot")


def jobs(params) -> dict:
    filters = normalize_filters("jobs", params)
    return _cached("jobs", filters, lambda: _load_jobs(filters))


def _load_jobs(filters: dict) -> dict:
    if filters.get("remote_scope") or filters.get("geoname_id"):
        if filters.get("q"):
            raise psycopg.OperationalError("geoname text search requires OpenSearch geo support")
        rows, has_more, snapshot_date = vivo.demo_jobs(filters, filters["limit"])
        return _payload("jobs", filters, rows, has_more, snapshot_date, "postgres_wave3")
    rows, has_more = opensearch.demo_jobs(filters, filters["limit"])
    return _payload("jobs", filters, rows, has_more,
                    dati._demo_snapshot_date(), "opensearch_direct")


def technologies(q: str) -> dict:
    percorso = getattr(dati, "_percorso", None)
    try:
        mtime = os.path.getmtime(percorso) if percorso else None
    except OSError:
        mtime = None
    key = ("technologies", percorso, mtime, q.casefold())
    cached = _cache.get(key)
    if cached is not None:
        return cached
    payload = dati.demo_tecnologie(q)
    _cache.set(key, payload)
    return payload
