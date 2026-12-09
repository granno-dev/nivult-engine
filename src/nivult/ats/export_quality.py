from __future__ import annotations

import collections
import datetime as dt
import gzip
import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path

from .pii import contains_pii as contiene_pii

PLACEHOLDER = {"n/a", "null", "unknown", "confidential", "undefined", "none", "-", "--", "[redacted]"}
HTML_RX = re.compile(r"<(?:div|p|br|span)\b|&(?:nbsp|amp|#)[A-Za-z0-9#]*;?", re.IGNORECASE)
MOJIBAKE_RX = re.compile("Ã©|Ã¨|Ãª|Ã«|Ã¢|Ã§|Ã±|Ã³|Ã¶|Ã¼|Ãº|Ãš|Ã‰|Ãˆ|Ã‡|â€|�")
EU = frozenset([
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU",
    "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
])


class InvariantError(ValueError):
    pass


def _data(valore):
    if not valore:
        return None
    try:
        d = dt.datetime.fromisoformat(str(valore))
        return d.replace(tzinfo=dt.UTC) if d.tzinfo is None else d.astimezone(dt.UTC)
    except ValueError:
        return None


def indice_nuovo() -> dict:
    return {}


_INDICE_NOW = None


def imposta_indice_now(value) -> None:
    global _INDICE_NOW
    _INDICE_NOW = value


def aggiorna_indice(indice: dict, riga: dict) -> None:
    ats, slug = riga.get("ats"), riga.get("company_slug")
    if not ats or not slug:
        raise InvariantError("job senza chiave ats/company_slug")
    key = f"{ats}\0{slug}"
    a = indice.setdefault(key, {
        "ats": ats, "company_slug": slug, "active_jobs": 0, "jobs_posted_30d": 0,
        "company": None, "countries": {}, "domains": {}, "languages": set(),
        "skills": {}, "technologies": {}, "first_seen": None, "last_seen": None,
    })
    a["active_jobs"] += 1
    if riga.get("company") and (a["company"] is None or riga["company"] < a["company"]):
        a["company"] = riga["company"]
    for field, target in (("country", "countries"), ("company_domain", "domains")):
        if riga.get(field):
            a[target][riga[field]] = a[target].get(riga[field], 0) + 1
    if riga.get("language"):
        a["languages"].add(riga["language"])
    posted = _data(riga.get("posted_at"))
    if posted and posted >= (_INDICE_NOW or dt.datetime.now(dt.UTC)) - dt.timedelta(days=30):
        a["jobs_posted_30d"] += 1
    for name, value in (("first_seen", min), ("last_seen", max)):
        if posted and (a[name] is None or value(a[name], posted) == posted):
            a[name] = posted
    for skill in riga.get("skills") or []:
        a["skills"][skill] = a["skills"].get(skill, 0) + 1
    for tech in set(riga.get("technologies") or []):
        if not isinstance(tech, str) or not tech.strip():
            continue
        tech = tech.strip()
        t = a["technologies"].setdefault(tech, {"jobs": 0, "first": None, "last": None})
        t["jobs"] += 1
        if posted:
            if t["first"] is None or posted < t["first"]:
                t["first"] = posted
            if t["last"] is None or posted > t["last"]:
                t["last"] = posted


def _maggiore(contatori: dict, default=None):
    if not contatori:
        return default
    return min(contatori, key=lambda x: (-contatori[x], x))


def azienda_da_indice(a: dict) -> dict:
    tecnologie = []
    for tech, t in a["technologies"].items():
        tecnologie.append({
            "technology": tech, "active_jobs": t["jobs"], "jobs": t["jobs"],
            "first_verified_at": t["first"], "last_verified_at": t["last"],
        })
    tecnologie.sort(key=lambda x: (-x["active_jobs"], x["technology"]))
    skills = sorted(a["skills"].items(), key=lambda x: (-x[1], x[0]))[:15]
    return {
        "ats": a["ats"], "company_slug": a["company_slug"], "company": a["company"],
        "country": _maggiore(a["countries"]), "domain": _maggiore(a["domains"]),
        "active_jobs": a["active_jobs"], "jobs_posted_30d": a["jobs_posted_30d"],
        "languages": sorted(a["languages"]),
        "top_skills": [{"skill": s, "jobs": n} for s, n in skills],
        "technologies": tecnologie,
    }


def scrivi_indice(percorso: str, indice: dict) -> None:
    serializzato = {}
    for key, a in indice.items():
        b = azienda_da_indice(a)
        b["first_seen"] = a["first_seen"]
        b["last_seen"] = a["last_seen"]
        serializzato[key] = b
    with gzip.open(percorso + ".tmp", "wt", encoding="utf-8") as f:
        json.dump(serializzato, f, ensure_ascii=False, default=str)
    os.replace(percorso + ".tmp", percorso)


def carica_indice(percorso: str) -> dict:
    with gzip.open(percorso, "rt", encoding="utf-8") as f:
        return json.load(f)


def _righe_jsonl(percorso: str):
    with gzip.open(percorso, "rt", encoding="utf-8") as f:
        for n, linea in enumerate(f, 1):
            try:
                yield n, json.loads(linea)
            except json.JSONDecodeError as exc:
                raise InvariantError(f"JSONL non valido {percorso}:{n}") from exc


def _integrita_file(percorso: str) -> dict[str, int | str]:
    digest = hashlib.sha256()
    size = 0
    try:
        with open(percorso, "rb") as source:
            for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
                size += len(block)
                digest.update(block)
    except OSError as exc:
        raise InvariantError(f"file jobs non leggibile: {exc}") from exc
    if size == 0:
        raise InvariantError("file jobs vuoto")
    return {"size_bytes": size, "sha256": digest.hexdigest()}


def _verifica_jobs_riusato(manifest: dict, jobs_path: str) -> None:
    if manifest.get("state") != "ready":
        raise InvariantError("manifest jobs sorgente non ready")
    jobs_name = (manifest.get("files") or {}).get("jobs")
    if not jobs_name or os.path.basename(jobs_name) != jobs_name \
            or os.path.basename(jobs_path) != jobs_name:
        raise InvariantError("path jobs riusato non canonico")
    try:
        with gzip.open(jobs_path, "rb") as source:
            if not source.read(1):
                raise InvariantError("file jobs compresso vuoto")
    except (OSError, EOFError) as exc:
        raise InvariantError(f"file jobs compresso non leggibile: {exc}") from exc
    actual = _integrita_file(jobs_path)
    declared = manifest.get("job_integrity")
    if declared is not None and (not isinstance(declared, dict) or any(
            declared.get(key) != actual[key] for key in ("size_bytes", "sha256"))):
        raise InvariantError("integrità file jobs riusato non corrispondente")


def _verifica_shadow(manifest: dict, staging: str,
                     extra_files: dict[str, str], index_path: str | None) -> None:
    if not index_path:
        raise InvariantError("job_index mancante")
    try:
        if not carica_indice(index_path):
            raise InvariantError("job_index vuoto")
    except (OSError, json.JSONDecodeError) as exc:
        raise InvariantError(f"job_index non leggibile: {exc}") from exc
    golden_name = extra_files.get("golden_companies")
    aliases_name = extra_files.get("aliases")
    if not golden_name and not aliases_name:
        return
    if not golden_name or not aliases_name:
        raise InvariantError("proiezione shadow incompleta")
    golden = set()
    try:
        for _, row in _righe_jsonl(os.path.join(staging, golden_name)):
            key = (row.get("ats"), row.get("company_slug"))
            if not all(key) or row.get("open_jobs_count") != row.get("active_jobs"):
                raise InvariantError("Golden con chiave o conteggio non coerente")
            golden.add(key)
        for _, row in _righe_jsonl(os.path.join(staging, aliases_name)):
            target = (row.get("target_ats"), row.get("target_company_slug"))
            if not all(target) or target not in golden:
                raise InvariantError("alias shadow senza target Golden")
    except OSError as exc:
        raise InvariantError(f"proiezione shadow non leggibile: {exc}") from exc
    if not golden:
        raise InvariantError("proiezione shadow vuota")
    coverage = manifest.get("coverage_shadow")
    if not isinstance(coverage, dict):
        raise InvariantError("coverage_shadow mancante")
    for field in ("golden_id", "linkedin_url", "size_range", "hq_country", "lei"):
        value = coverage.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or not 0 <= value <= 100:
            raise InvariantError(f"coverage_shadow.{field} non valida")


def verifica_export(jobs_path: str, companies_path: str, *, campione: bool = False,
                    technology_source: str = "tecnologie_v1",
                    published_canonical=None, mode: str = "full") -> dict[str, int | str]:
    import duckdb
    if mode not in {"full", "companies_only"}:
        raise InvariantError(f"modalità export non valida: {mode}")
    if technology_source not in {"job_technologies", "tecnologie_v1"}:
        raise InvariantError(f"technology_source non valida: {technology_source}")
    if campione:
        for n, r in _righe_jsonl(jobs_path):
            valida_job_sample(r, n)
        for n, c in _righe_jsonl(companies_path):
            valida_company_sample(c, n)
    with tempfile.TemporaryDirectory(prefix="export-invariants-") as temp_dir:
        con = duckdb.connect(":memory:")
        try:
            con.execute("SET threads=1")
            con.execute("SET preserve_insertion_order=false")
            con.execute("SET memory_limit='2GB'")
            con.execute(f"SET temp_directory='{temp_dir}'")
            con.execute("""CREATE TEMP TABLE jobs AS
                SELECT id,ats,company_slug,technologies FROM read_json(
                    ?,format='newline_delimited',columns={
                        'id':'VARCHAR','ats':'VARCHAR','company_slug':'VARCHAR',
                        'technologies':'VARCHAR[]'},union_by_name=true)""", [jobs_path])
            con.execute("""CREATE TEMP TABLE companies AS
                SELECT ats,company_slug,active_jobs,technologies FROM read_json(
                    ?,format='newline_delimited',columns={
                        'ats':'VARCHAR','company_slug':'VARCHAR','active_jobs':'BIGINT',
                        'technologies':'STRUCT(technology VARCHAR,active_jobs BIGINT,jobs BIGINT,first_verified_at VARCHAR,last_verified_at VARCHAR)[]'
                    },union_by_name=true)""", [companies_path])
            conteggi = {}
            if technology_source == "job_technologies" and mode == "full":
                if published_canonical is None:
                    raise InvariantError("catalogo published mancante per invariante JT")
                conteggi["unknown_catalog_technologies"] = con.execute(
                    "SELECT count(*) FROM ("
                    "SELECT DISTINCT trim(t) AS technology FROM jobs,UNNEST(technologies) u(t) "
                    "WHERE trim(t)<>'') v WHERE NOT list_contains(?, technology)",
                    [sorted(published_canonical)]).fetchone()[0]
            else:
                conteggi["unknown_catalog_technologies"] = "skipped"
            conteggi["orphan_jobs"] = con.execute(
                "SELECT count(*) FROM jobs j LEFT JOIN companies c "
                "ON c.ats=j.ats AND c.company_slug=j.company_slug "
                "WHERE c.company_slug IS NULL").fetchone()[0]
            conteggi["companies_without_jobs"] = con.execute(
                "SELECT count(*) FROM companies c LEFT JOIN jobs j "
                "ON c.ats=j.ats AND c.company_slug=j.company_slug WHERE j.id IS NULL").fetchone()[0]
            job_tec = ("SELECT DISTINCT ats,company_slug,trim(t) technology "
                       "FROM jobs,UNNEST(technologies) u(t) WHERE trim(t)<>''")
            co_tec = ("SELECT DISTINCT ats,company_slug,trim(t.technology) technology "
                      "FROM companies,UNNEST(technologies) u(t) WHERE trim(t.technology)<>''")
            conteggi["missing_tech_pairs"] = con.execute(
                f"WITH j AS ({job_tec}), c AS ({co_tec}) "
                "SELECT count(*) FROM j LEFT JOIN c USING(ats,company_slug,technology) "
                "WHERE c.technology IS NULL").fetchone()[0]
            conteggi["ghost_tech_pairs"] = con.execute(
                f"WITH j AS ({job_tec}), c AS ({co_tec}) "
                "SELECT count(*) FROM c LEFT JOIN j USING(ats,company_slug,technology) "
                "WHERE j.technology IS NULL").fetchone()[0]
            conteggi["company_count_mismatch"] = con.execute(
                "WITH n AS (SELECT ats,company_slug,count(*) n FROM jobs GROUP BY 1,2) "
                "SELECT count(*) FROM companies c LEFT JOIN n "
                "ON c.ats=n.ats AND c.company_slug=n.company_slug "
                "WHERE coalesce(n.n,0)<>c.active_jobs").fetchone()[0]
            actual = ("SELECT ats,company_slug,trim(t) technology,count(distinct id) n "
                      "FROM jobs,UNNEST(technologies) u(t) WHERE trim(t)<>'' GROUP BY 1,2,3")
            declared = ("SELECT ats,company_slug,trim(t.technology) technology,t.active_jobs n "
                        "FROM companies,UNNEST(technologies) u(t) WHERE trim(t.technology)<>''")
            conteggi["tech_count_mismatch"] = con.execute(
                f"WITH a AS ({actual}), d AS ({declared}) "
                "SELECT count(*) FROM d LEFT JOIN a USING(ats,company_slug,technology) "
                "WHERE coalesce(a.n,0)<>d.n").fetchone()[0]
            if campione:
                conteggi["sample_cardinality_mismatch"] = con.execute(
                    "SELECT abs((SELECT count(distinct(ats,company_slug)) FROM jobs) "
                    "- (SELECT count(*) FROM companies))").fetchone()[0]
            if any(isinstance(v, int) and v for v in conteggi.values()):
                raise InvariantError(dict(conteggi))
            return {k: v for k, v in conteggi.items()
                    if v or k == "unknown_catalog_technologies"}
        finally:
            con.close()


def valida_job_sample(r: dict, n: int = 0) -> None:
    for field in ("id", "title", "company", "company_slug", "country", "description", "url", "posted_at"):
        value = r.get(field)
        if value is None or not str(value).strip() or str(value).strip().lower() in PLACEHOLDER:
            raise InvariantError(f"sample job {n} campo {field} mancante/placeholder")
    for field in ("title", "company", "description"):
        if HTML_RX.search(r[field]) or MOJIBAKE_RX.search(r[field]) or contiene_pii(r[field]):
            raise InvariantError(f"sample job {n} campo {field} non pulito")


def valida_company_sample(c: dict, n: int = 0) -> None:
    for field in ("company", "company_slug", "country"):
        value = c.get(field)
        if value is None or not str(value).strip() or str(value).strip().lower() in PLACEHOLDER:
            raise InvariantError(f"sample company {n} campo {field} mancante/placeholder")
    if not isinstance(c.get("active_jobs"), int) or not 0 < c["active_jobs"] <= 500:
        raise InvariantError(f"sample company {n} active_jobs non realistico")
    if HTML_RX.search(c["company"]) or contiene_pii(c["company"]):
        raise InvariantError(f"sample company {n} non pulita")
    if c.get("description") and (HTML_RX.search(c["description"]) or contiene_pii(c["description"])):
        raise InvariantError(f"sample company {n} description non pulita")


def _digest(r: dict) -> str:
    return hashlib.md5(str(r.get("id", "")).encode()).hexdigest()


def _regione(country: str) -> str:
    if country in EU:
        return "EU"
    if country == "GB":
        return "UK"
    if country == "US":
        return "US"
    return "GLOBAL"


def stratifica(righe, totale: int = 500) -> list[dict]:
    candidati = {}
    conteggi = collections.Counter()
    per_ats = collections.Counter()
    aziende_viste = set()
    for r in righe:
        try:
            valida_job_sample(r)
        except InvariantError:
            continue
        chiave_azienda = (r["ats"], r["company_slug"])
        if chiave_azienda in aziende_viste:
            continue
        aziende_viste.add(chiave_azienda)
        strato = (r["ats"], r["country"])
        conteggi[strato] += 1
        per_ats[r["ats"]] += 1
        digest = _digest(r)
        bucket = candidati.setdefault(strato, [])
        if len(bucket) < 10:
            bucket.append((digest, r))
            bucket.sort(key=lambda x: x[0])
        elif digest < bucket[-1][0]:
            bucket[-1] = (digest, r)
            bucket.sort(key=lambda x: x[0])
    if len(conteggi) < 2:
        raise InvariantError("sample: strati insufficienti")
    alloc = collections.Counter()
    ats_n = collections.Counter()
    country_n = collections.Counter()
    region_n = collections.Counter()
    scelti = []
    ats_cap = max(1, int(totale * 0.15))
    country_cap = max(1, int(totale * 0.20))
    region_cap = max(1, int(totale * 0.40))
    for regione in ("EU", "UK", "US", "GLOBAL"):
        opzioni = [s for s in conteggi if _regione(s[1]) == regione]
        if not opzioni:
            continue
        strato = min(opzioni, key=lambda s: (-conteggi[s], s))
        alloc[strato] += 1
        ats_n[strato[0]] += 1
        country_n[strato[1]] += 1
        region_n[regione] += 1
        scelti.append(strato)
    while len(scelti) < min(totale, sum(conteggi.values())):
        ammissibili = [s for s in conteggi if alloc[s] < len(candidati[s])
                       and ats_n[s[0]] < ats_cap and country_n[s[1]] < country_cap
                       and region_n[_regione(s[1])] < region_cap]
        if not ammissibili:
            break
        strato = max(ammissibili, key=lambda s: (conteggi[s] / (alloc[s] + 1), s))
        alloc[strato] += 1
        ats_n[strato[0]] += 1
        country_n[strato[1]] += 1
        region_n[_regione(strato[1])] += 1
        scelti.append(strato)
    risultato = []
    for strato, n in alloc.items():
        risultato.extend(r for _, r in candidati[strato][:n])
    if len(risultato) < totale:
        raise InvariantError(f"sample: solo {len(risultato)} righe valide su {totale}")
    risultato.sort(key=lambda r: (r["ats"], r["country"], str(r["id"])))
    return risultato[:totale]


_COVERAGE_GUARD = (
    ("coverage", "technologies"), ("coverage", "country"),
    ("coverage", "salary_estimate"), ("coverage", "remote"),
    ("coverage", "seniority"), ("coverage_aziende", "domain"),
    ("coverage_aziende", "website"),
)


def _coverage_numero(manifest: dict, gruppo: str, campo: str) -> float:
    valori = manifest.get(gruppo)
    if not isinstance(valori, dict) or campo not in valori:
        raise InvariantError(f"coverage guardrail: manca {gruppo}.{campo}")
    valore = valori[campo]
    if isinstance(valore, bool) or not isinstance(valore, (int, float)) \
            or not math.isfinite(valore):
        raise InvariantError(f"coverage guardrail: {gruppo}.{campo} non numerico")
    return float(valore)


_REBASELINE_FLOORS = {"coverage_aziende.domain": 65.0}


def _guardrail_coverage(destinazione: str, manifest_name: str, corrente: dict,
                        rebaseline_coverage=(), rebaseline_reason: str | None = None,
                        ) -> tuple[dict | None, dict]:
    # Il campione non calcola coverage_aziende per costruzione: esporta.aziende
    # la scrive solo per l'export pieno. Esigerla qui uccideva il campione a
    # ogni giro dal 5/12. L'export pieno e companies_only restano invariati.
    guard = [voce for voce in _COVERAGE_GUARD
             if voce[0] != "coverage_aziende" or manifest_name != "manifest-campione.json"]
    campi = {"coverage_aziende.domain" if campo == "domain" else campo
             for campo in rebaseline_coverage}
    if campi - _REBASELINE_FLOORS.keys():
        raise InvariantError(f"coverage rebaseline non consentita: {sorted(campi)}")
    if campi and not (rebaseline_reason or "").strip():
        raise InvariantError("coverage rebaseline: motivo obbligatorio")
    audit = []
    for gruppo, campo in guard:
        adesso = _coverage_numero(corrente, gruppo, campo)
        field = f"{gruppo}.{campo}"
        if field in campi and adesso < _REBASELINE_FLOORS[field]:
            raise InvariantError(
                f"coverage rebaseline: {field} sotto floor {_REBASELINE_FLOORS[field]}: {adesso}")
    nome = os.path.join(destinazione, manifest_name)
    try:
        with open(nome, encoding="utf-8") as f:
            precedente = json.load(f)
    except FileNotFoundError:
        return None, {"status": "baseline", "reason": "nessun manifest ready precedente"}
    except (OSError, json.JSONDecodeError) as exc:
        raise InvariantError(f"coverage guardrail: snapshot precedente malformato: {exc}") from exc
    if not isinstance(precedente, dict):
        raise InvariantError("coverage guardrail: snapshot precedente non è un oggetto JSON")
    if precedente.get("state") != "ready":
        return None, {"status": "baseline", "reason": "manifest precedente non ready"}
    cali = []
    for gruppo, campo in guard:
        field = f"{gruppo}.{campo}"
        prima = _coverage_numero(precedente, gruppo, campo)
        adesso = _coverage_numero(corrente, gruppo, campo)
        if field in campi:
            audit.append({"field": field, "previous": prima, "current": adesso,
                          "floor": _REBASELINE_FLOORS[field],
                          "reason": rebaseline_reason.strip()})
        elif prima - adesso > 4.0:
            cali.append({"field": field, "previous": prima,
                         "current": adesso, "drop_pp": round(prima - adesso, 3)})
    if cali:
        raise InvariantError(f"coverage guardrail: calo oltre 4.0pp: {cali}")
    if audit:
        corrente["coverage_rebaseline"] = audit
    return precedente, {"status": "passed", "previous_date": precedente.get("date")}


def _salva_manifest_precedente(destinazione: str, precedente: dict) -> None:
    percorso = os.path.join(destinazione, "manifest-precedente.json")
    tmp = percorso + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(precedente, f, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, percorso)


def pubblica_generazione(staging: str, destinazione: str, manifest: dict, jobs_name: str,
                         companies_name: str, manifest_name: str,
                         extra_files: dict[str, str] | None = None,
                         jobs_in_place: bool = False, rebaseline_coverage=(),
                         rebaseline_reason: str | None = None) -> dict:
    jobs_path = os.path.join(destinazione if jobs_in_place else staging, jobs_name)
    companies_path = os.path.join(staging, companies_name)
    technology_source = manifest.get("technology_source", "tecnologie_v1")
    mode = "companies_only" if jobs_in_place else "full"
    if jobs_in_place:
        _verifica_jobs_riusato(manifest, jobs_path)
    else:
        manifest["job_integrity"] = _integrita_file(jobs_path)
    manifest["publish_mode"] = mode
    invarianti = verifica_export(
        jobs_path, companies_path, campione=manifest_name == "manifest-campione.json",
        technology_source=technology_source,
        published_canonical=manifest.get("_technology_catalog"), mode=mode)
    extra_files = extra_files or {}
    if jobs_in_place:
        index_name = extra_files.get("job_index")
        index_path = index_name if index_name and os.path.isabs(index_name) else (
            os.path.join(staging, index_name) if index_name else None)
        _verifica_shadow(manifest, staging, extra_files, index_path)
    os.makedirs(destinazione, exist_ok=True)
    precedente, guardrail = _guardrail_coverage(
        destinazione, manifest_name, manifest, rebaseline_coverage, rebaseline_reason)
    if precedente is not None and manifest_name == "manifest-ultimo.json":
        _salva_manifest_precedente(destinazione, precedente)
    spostati = []
    try:
        extra_files = extra_files or {}
        nomi = (companies_name, *extra_files.values()) if jobs_in_place else (
            jobs_name, companies_name, *extra_files.values())
        for nome in nomi:
            sorgente = nome if os.path.isabs(nome) else os.path.join(staging, nome)
            if not os.path.isfile(sorgente) or os.path.getsize(sorgente) == 0:
                raise InvariantError(f"file non pubblicabile: {nome}")
            if os.path.isabs(nome):
                continue
            destinazione_file = os.path.join(destinazione, nome)
            os.replace(sorgente, destinazione_file)
            spostati.append(destinazione_file)
        pronto = {k: v for k, v in manifest.items() if k != "_technology_catalog"}
        files = {"jobs": jobs_name, "companies": companies_name}
        files.update({key: os.path.basename(value) for key, value in extra_files.items()})
        pronto.update({"state": "ready", "files": files,
                       "invariants": invarianti, "coverage_guardrail": guardrail})
        tmp_manifest = os.path.join(destinazione, manifest_name + ".tmp")
        with open(tmp_manifest, "w", encoding="utf-8") as f:
            json.dump(pronto, f, ensure_ascii=False, indent=1, default=str)
        os.replace(tmp_manifest, os.path.join(destinazione, manifest_name))
    except Exception:
        for percorso in spostati:
            try:
                os.remove(percorso)
            except OSError:
                pass
        raise
    for residuo in Path(staging).glob("*"):
        residuo.unlink()
    Path(staging).rmdir()
    return pronto
