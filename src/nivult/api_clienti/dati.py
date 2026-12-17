"""Il lettore del DuckDB dei clienti: l'unica porta da cui l'API legge.

read_only PER CONTRATTO: il file lo riscrive `aggiorna.py` ogni mattina
con os.replace (lo costruisce a parte e lo rinomina). Un lettore in
scrittura prenderebbe un lock sul file e il builder non potrebbe piu'
sostituirlo; in sola lettura DuckDB non prende lock, e chi aveva il
file aperto resta sul vecchio inode finche' non riapre.

Paginazione a chiave (keyset), mai OFFSET: con OFFSET 100000 il db
rilegge e butta 100k righe a ogni richiesta, e quando il builder
sostituisce il file fra una pagina e l'altra l'offset punta a una riga
diversa — buchi e doppioni silenziosi. Con la chiave dell'ultima riga
vista, la pagina dopo riparte ESATTAMENTE da li', su qualunque versione
del file: al peggio il cliente vede una riga sparita, mai un buco.

Cursore opaco: base64 del JSON con la chiave di ordinamento. Opaco per
contratto (il cliente non lo costruisce a mano), ma resta leggibile in
debug senza dover decifrare niente.

Ogni risposta restituisce la riga dell'export nel formato documentato,
senza i campi PII recruiter rimossi dal contratto. Le colonne tipizzate
servono solo a filtrare e ordinare.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import gzip
import json
import logging
import math
import os
import random
import re
import threading
import time
import zlib

import duckdb

from nivult.ats.fonti_escluse import PIATTAFORME_ESCLUSE_PUBBLICO, SLUG_PUBBLICI_ESCLUSI
from nivult.ats.pii import sanitize_record

from .explorer import clean_company_name, employer_key

log = logging.getLogger("nivult.api_clienti.dati")

PERCORSO = os.environ.get("API_CLIENTI_DB",
                          "/opt/nivult/exports/api-clienti.duckdb")
LIMITE_MAX = 500  # oltre, il cliente vuole un export bulk, non un'API
def _senza_pii(valore):
    return sanitize_record(valore)


def stream_export_senza_pii(percorso: str):
    """Gzip JSONL sanitizzato riga per riga, anche da un export precedente."""
    def genera():
        compressore = zlib.compressobj(wbits=31)
        with gzip.open(percorso, "rt", encoding="utf-8") as f:
            for linea in f:
                riga = json.loads(linea)
                # il campione su disco puo' essere stato generato prima
                # dell'esclusione: filtriamo anche in streaming.
                if (isinstance(riga, dict)
                        and riga.get("ats") in PIATTAFORME_ESCLUSE_PUBBLICO):
                    continue
                riga = _senza_pii(riga)
                dati = (json.dumps(riga, ensure_ascii=False, separators=(",", ":"))
                        + "\n").encode()
                blocco = compressore.compress(dati)
                if blocco:
                    yield blocco
        yield compressore.flush()
    return genera()


class DeltaRetentionError(ValueError):
    code = "delta_retention_exceeded"

    def __init__(self, since: str, retention_since: str):
        self.since = since
        self.retention_since = retention_since
        self.resync_required = True
        self.detail = {
            "code": self.code,
            "error": self.code,
            "message": "since predates the retained delta history; "
                       "perform a full resync",
            "since": since,
            "retention_since": retention_since,
            "action": "resync",
            "resync_required": True,
        }
        super().__init__(self.detail["message"])

    def as_dict(self) -> dict:
        return dict(self.detail)


_con: duckdb.DuckDBPyConnection | None = None
_con_mtime: float | None = None
_percorso = PERCORSO
_lock = threading.Lock()
# il lock della gestione della connessione (apri/chiudi/riapri): separato
# da _lock delle query, perche' _pagina chiama _conn tenendo il suo
_lock_conn = threading.Lock()
# duckdb-python: una connessione NON e' thread-safe. Il lock serializza
# le query dell'API; una scansione filtrata su 800k righe di colonnare
# si misura in millisecondi, quindi il collo di bottiglia e' altrove.

_SOURCE_MODES = {"legacy", "compare", "shadow"}
_source_file_signature = None
_source_file_mode = None


def _env_source() -> str:
    value = os.environ.get("NIVULT_COMPANY_SOURCE", "legacy").strip().lower()
    if value not in _SOURCE_MODES:
        log.warning("NIVULT_COMPANY_SOURCE non valida: %r; uso legacy", value)
        return "legacy"
    return value


def _file_source() -> str | None:
    global _source_file_signature, _source_file_mode
    path = os.environ.get("NIVULT_COMPANY_SOURCE_FILE")
    if not path:
        _source_file_signature = None
        _source_file_mode = None
        return None
    try:
        stat = os.stat(path)
        signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    except OSError:
        if _source_file_signature is not None:
            log.warning("company source file non leggibile: %s; uso env/default", path)
        _source_file_signature = None
        _source_file_mode = None
        return None
    if signature != _source_file_signature:
        try:
            with open(path, encoding="utf-8") as source:
                value = source.read().strip().lower()
        except OSError:
            value = ""
        if value in _SOURCE_MODES:
            _source_file_mode = value
        else:
            _source_file_mode = None
            log.warning("company source file non valido; uso env/default")
        _source_file_signature = signature
    return _source_file_mode


def company_source() -> str:
    return _file_source() or _env_source()


def _compare_sample() -> float:
    try:
        return min(1.0, max(0.0, float(os.environ.get(
            "NIVULT_COMPANY_COMPARE_SAMPLE", "1.0"))))
    except ValueError:
        return 1.0


def _table_exists(table: str, cursor=None) -> bool:
    try:
        if cursor is None:
            with _lock:
                return _conn().execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None
        return cursor.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None
    except duckdb.CatalogException:
        return False


def _shadow_table(table: str, cursor=None) -> str:
    if _table_exists(table, cursor):
        return table
    log.warning("tabella %s assente; fallback legacy", table)
    return "copertura" if table == "copertura_shadow" else "aziende"


def _compare_shadow(kind: str, legacy, shadow_call) -> None:
    if random.random() > _compare_sample():
        return
    started = time.monotonic()
    try:
        with _lock:
            cursor = _conn().cursor()
        shadow = shadow_call(cursor)
        elapsed = time.monotonic() - started
        delta = {"kind": kind, "shadow_latency_s": round(elapsed, 4)}
        if isinstance(legacy, dict) or isinstance(shadow, dict):
            delta["presence"] = [legacy is not None, shadow is not None]
            for field in ("open_jobs_count", "golden_id"):
                legacy_value = legacy.get(field) if isinstance(legacy, dict) else None
                shadow_value = shadow.get(field) if isinstance(shadow, dict) else None
                if legacy_value != shadow_value:
                    delta[field] = [legacy_value, shadow_value]
        elif isinstance(legacy, tuple) and isinstance(shadow, tuple):
            legacy_rows = legacy[0]
            shadow_rows = shadow[0]
            delta["rows"] = [len(legacy_rows), len(shadow_rows)]
            legacy_jobs = sum(int(row.get("open_jobs_count") or row.get("active_jobs") or 0)
                              for row in legacy_rows)
            shadow_jobs = sum(int(row.get("open_jobs_count") or row.get("active_jobs") or 0)
                              for row in shadow_rows)
            if legacy_jobs != shadow_jobs:
                delta["open_jobs_count"] = [legacy_jobs, shadow_jobs]
        elif legacy != shadow:
            delta["different"] = True
        if delta.get("different") or len(delta) > 3:
            log.info("company compare: %s", delta)
    except Exception as exc:  # noqa: BLE001
        log.warning("company compare %s fallito: %s", kind, exc)


def _company_table(mode: str) -> str:
    return _shadow_table("aziende_golden") if mode == "shadow" else "aziende"


def _conn() -> duckdb.DuckDBPyConnection:
    global _con, _con_mtime
    # il lock della connessione e' SEPARATO da _lock (quello delle query):
    # _pagina tiene _lock mentre ci chiama — con lo stesso lock non
    # rientrante sarebbe deadlock (26/09/2026)
    with _lock_conn:
        try:
            m = os.path.getmtime(_percorso)
        except OSError:
            m = None
        if _con is not None and m != _con_mtime:
            # il builder ha sostituito il file stamattina: chi l'ha aperto
            # resta sull'inode vecchio (POSIX) — si riapre, o l'API servirebbe
            # l'export di ieri fino al prossimo riavvio
            _con.close()
            _con = None
        if _con is None:
            _con = duckdb.connect(_percorso, read_only=True)
            # 28/09/2026: senza un tetto di memoria, leggere la colonna
            # `raw` (17 GB) con qualunque filtro gonfiava il processo
            # finche' il kernel lo ammazzava (misurato: 4,9 GB di RSS
            # per 937 righe; con il tetto: 1,2 GB e 25s). DuckDB oltre il
            # tetto svuota su disco — sul volume, non sul root da 75 GB.
            tmp = os.path.join(os.path.dirname(os.path.abspath(_percorso)),
                               "duckdb-tmp")
            os.makedirs(tmp, exist_ok=True)
            _con.execute("SET memory_limit = '3GB'")
            _con.execute("SET threads = 4")
            _con.execute("SET temp_directory = '" + tmp.replace("'", "''") + "'")
            _con.execute("SET TimeZone = 'UTC'")
            _con_mtime = m
        return _con


def apri(percorso: str | None = None) -> None:
    """Sceglie il file da leggere e chiude la connessione precedente.

    Lazy: il file si apre davvero alla prima query. Chi importa il
    modulo prima che il builder sia mai girato (file inesistente) non
    deve fallire all'import.
    """
    global _con, _con_mtime, _percorso
    # entrambi i lock: _con e' di _lock_conn, ma chi ci chiama puo' gia'
    # tenere _lock — l'ordine di acquisizione e' sempre questo (_lock
    # poi _lock_conn), come in _pagina -> _conn
    with _lock, _lock_conn:
        if _con is not None:
            _con.close()
            _con = None
        _con_mtime = None
        _percorso = percorso or os.environ.get("API_CLIENTI_DB") or PERCORSO


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _norm_ts(v) -> str | None:
    """Una data in ingresso (cursore, dal, da) -> ISO naive in UTC.

    Nel db i timestamp sono naive in UTC (aggiorna._TS_SQL e _configura):
    chi arriva col fuso va convertito, non troncato — «12:00+02:00» e'
    le 10:00.
    """
    if not v:
        return None
    d = dt.datetime.fromisoformat(str(v))
    if d.tzinfo:
        d = d.astimezone(dt.UTC).replace(tzinfo=None)
    return d.isoformat()


def _timestamp_utc(valore: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(str(valore))
    if d.tzinfo is None:
        return d.replace(tzinfo=dt.UTC)
    return d.astimezone(dt.UTC)


def _cursore(chiave: list) -> str:
    return base64.urlsafe_b64encode(json.dumps(chiave).encode()).decode()


def _leggi_cursore(cursore: str) -> list:
    try:
        chiave = json.loads(base64.urlsafe_b64decode(cursore.encode()))
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"unreadable cursor: {cursore!r}") from e
    if not isinstance(chiave, list) or len(chiave) not in (2, 3):
        raise ValueError(f"unreadable cursor: {cursore!r}")
    if len(chiave) == 2:
        timestamp, job_id = chiave
        if timestamp is not None:
            if not isinstance(timestamp, str):
                raise ValueError(f"unreadable cursor: {cursore!r}")
            try:
                dt.datetime.fromisoformat(timestamp)
            except ValueError as e:
                raise ValueError(f"unreadable cursor: {cursore!r}") from e
        if not isinstance(job_id, str) or not job_id:
            raise ValueError(f"unreadable cursor: {cursore!r}")
    else:
        primo, ats, slug = chiave
        if isinstance(primo, (dict, list, bool)):
            raise ValueError(f"unreadable cursor: {cursore!r}")
        if not all(isinstance(v, str) and v for v in (ats, slug)):
            raise ValueError(f"unreadable cursor: {cursore!r}")
    return chiave


def _pagina(sql: str, par: dict, limite: int,
            chiave_di, cursor=None) -> tuple[list[dict], str | None]:
    """Esegue chiedendo UNA riga in piu': se arriva, esiste la pagina
    dopo e il cursore punta all'ultima riga restituita."""
    if cursor is None:
        with _lock:
            righe = _conn().execute(sql, par).fetchall()
    else:
        righe = cursor.execute(sql, par).fetchall()
    prossimo = None
    if len(righe) > limite:
        righe = righe[:limite]
        prossimo = _cursore(chiave_di(righe[-1]))
    return [_senza_pii(json.loads(r[0])) for r in righe], prossimo


def _limite(limite: int | None) -> int:
    return max(1, min(int(limite or 50), LIMITE_MAX))


# insensibile alle maiuscole: nel corpus la forma canonica c'e'
# («Python», misurato sul golden), ma il cliente la indovina come gli
# capita («python») — e una risposta vuota per colpa di una maiuscola
# e' un ticket di supporto, non un dato
_TEC = ("list_contains(list_transform(technologies, lambda x: lower(x)),"
        " lower(${nome}))")
_SEARCH_DOC = ("COALESCE(NULLIF(raw->>'description', ''), NULLIF(raw->>'content', ''), "
               "NULLIF(raw->>'descriptionHtml', ''), NULLIF(raw->>'descriptionPlain', ''), "
               "NULLIF(raw->>'externalDescription', ''), NULLIF(raw->>'jobDescription', ''), "
               "NULLIF(raw->>'job_description', ''), NULLIF(raw->>'Job_Description', ''), "
               "NULLIF(raw->>'body', ''), NULLIF(raw->>'content_html', ''), "
               "NULLIF(raw->>'description_html', ''), NULLIF(raw->>'descriptionBody', ''), "
               "NULLIF(raw->>'text', ''), NULLIF(raw->'_jobposting'->>'description', ''), "
               "NULLIF(raw->>'ShortDescriptionStr', ''), '')")


def _like(testo: str) -> str:
    """ILIKE con jolly spenti: il % e il _ del cliente sono LETTERE,
    non metacaratteri — «100%» deve trovare 100%, non tutto."""
    return ("%" + testo.replace("\\", "\\\\").replace("%", "\\%")
            .replace("_", "\\_") + "%")


def offerte(filtri: dict, cursore: str | None,
            limite: int) -> tuple[list[dict], str | None]:
    filtri = filtri or {}
    limite = _limite(limite)
    # posted_at nel futuro (data d'inizio contratto, guardia del 28/09):
    # finche' l'export non e' ricostruito, fuori dalla risposta.
    dove = ["(posted_at IS NULL OR posted_at <= current_timestamp)"]
    par: dict = {}
    _escludi_fonti(dove, par)
    for campo in ("country", "category", "ats", "seniority", "language"):
        if filtri.get(campo):
            dove.append(f"{campo} = ${campo}")
            par[campo] = filtri[campo]
    if filtri.get("remote") is not None:
        # il campo e' una stringa ('remote', 'onsite', 'hybrid'): il
        # booleano del client si traduce, il valore passa com'e'
        v = filtri["remote"]
        par["remote"] = {True: "remote", False: "onsite"}.get(v, str(v)) \
            if isinstance(v, bool) else str(v)
        dove.append("remote = $remote")
    if filtri.get("q"):
        dove.append(f"(title || ' ' || {_SEARCH_DOC}) ILIKE $q ESCAPE '\\'")
        par["q"] = _like(str(filtri["q"]))
    if filtri.get("technology"):
        dove.append(_TEC.format(nome="technology"))
        par["technology"] = str(filtri["technology"])
    if filtri.get("dal"):
        dove.append("posted_at >= CAST($dal AS TIMESTAMP)")
        par["dal"] = _norm_ts(filtri["dal"])
    if cursore:
        ts, pid = _leggi_cursore(cursore)
        par["pid"] = pid
        if ts is None:
            # posted_at NULL stanno in fondo (NULLS LAST): dopo una riga
            # senza data ci sono solo altre senza data, in ordine di id
            dove.append("posted_at IS NULL AND id > $pid")
        else:
            dove.append("(posted_at IS NULL"
                        " OR posted_at < CAST($pts AS TIMESTAMP)"
                        " OR (posted_at = CAST($pts AS TIMESTAMP)"
                        "     AND id > $pid))")
            par["pts"] = _norm_ts(ts)
    sql = f"""SELECT raw, posted_at, id
                FROM offerte
               WHERE {' AND '.join(dove)}
               ORDER BY posted_at DESC NULLS LAST, id
               LIMIT {limite + 1}"""
    return _pagina(sql, par, limite, lambda r: [_iso(r[1]), r[2]])


def cerca_portale(filtri: dict, cursore: str | None,
                  limite: int = 20) -> tuple[list[dict], str | None, int]:
    """Anteprima: il testo libero cerca solo nel titolo privato del datore."""
    filtri = filtri or {}
    limite = max(1, min(int(limite or 20), 20))
    # posted_at nel futuro: le «Lehre» scrivono la data d'inizio contratto
    # (guardia del 28/09 in adapters._dt); l'export di oggi e' nato prima
    # della pulizia e, con l'ordinamento DESC, quelle righe finirebbero
    # in cima alla vetrina. Fino al prossimo export si filtrano qui.
    dove = ["(posted_at IS NULL OR posted_at <= current_timestamp)"]
    par: dict = {}
    _escludi_fonti(dove, par)
    for campo in ("country", "category", "ats", "seniority", "language"):
        if filtri.get(campo):
            dove.append(f"{campo} = ${campo}")
            par[campo] = filtri[campo]
    if filtri.get("remote"):
        dove.append("remote = $remote")
        par["remote"] = str(filtri["remote"])
    if filtri.get("q"):
        titolo_sicuro = ("CASE WHEN NULLIF(trim(company), '') IS NULL "
                         "THEN '' ELSE replace(lower(coalesce(title, '')), "
                         "lower(company), 'hidden company') END")
        dove.append(f"({titolo_sicuro}) ILIKE $q ESCAPE '\\'")
        dove.append("(company IS NULL OR company NOT ILIKE $q ESCAPE '\\')")
        par["q"] = _like(str(filtri["q"]))
        q_normalizzato = re.sub(r"[^a-z0-9]+", "", str(filtri["q"]).lower())
        if len(q_normalizzato) >= 3:
            dove.append("(company IS NULL OR regexp_replace(lower(company), "
                        "'[^a-z0-9]+', '', 'g') NOT ILIKE $q_brand ESCAPE '\\')")
            dove.append("(raw->>'company_domain' IS NULL OR regexp_replace("
                        "lower(raw->>'company_domain'), '[^a-z0-9]+', '', 'g') "
                        "NOT ILIKE $q_brand ESCAPE '\\')")
            par["q_brand"] = _like(q_normalizzato)
    if filtri.get("technology"):
        dove.append(_TEC.format(nome="technology"))
        par["technology"] = str(filtri["technology"])
    if filtri.get("dal"):
        dove.append("posted_at >= CAST($dal AS TIMESTAMP)")
        par["dal"] = _norm_ts(filtri["dal"])
    if cursore:
        ts, pid = _leggi_cursore(cursore)
        par["pid"] = pid
        if ts is None:
            dove.append("posted_at IS NULL AND id > $pid")
        else:
            dove.append("(posted_at IS NULL"
                        " OR posted_at < CAST($pts AS TIMESTAMP)"
                        " OR (posted_at = CAST($pts AS TIMESTAMP)"
                        "     AND id > $pid))")
            par["pts"] = _norm_ts(ts)
    with _lock:
        totale = _conn().execute(
            f"SELECT count(*) FROM offerte WHERE {' AND '.join(dove)}",
            par).fetchone()[0]
        righe = _conn().execute(
            f"""SELECT id, title, country, city, seniority, remote,
                       category, posted_at, technologies, ats,
                       company, company_slug
                  FROM (
                    SELECT id, title, country, city, seniority, remote,
                           category, posted_at, technologies, ats,
                           company, company_slug,
                           row_number() OVER (
                             PARTITION BY coalesce(company_slug, company, id)
                             ORDER BY posted_at DESC NULLS LAST, id) AS _rn
                      FROM offerte
                     WHERE {' AND '.join(dove)})
                 WHERE _rn <= 3
                 ORDER BY posted_at DESC NULLS LAST, id
                 LIMIT {limite + 1}""", par).fetchall()
    prossimo = None
    if len(righe) > limite:
        righe = righe[:limite]
        prossimo = _cursore([_iso(righe[-1][7]), righe[-1][0]])
    return ([{"id": r[0], "title": r[1], "country": r[2], "city": r[3],
              "seniority": r[4], "remote": r[5], "category": r[6],
              "posted_at": _iso(r[7]), "technologies": r[8] or [],
              "ats": r[9], "company": r[10], "company_slug": r[11]}
             for r in righe], prossimo, totale)


def rivela_offerta(offerta_id: str) -> dict | None:
    """La riga intera, per chi ha pagato il reveal: azienda e URL dentro."""
    dove = ["id = $id"]
    par: dict = {"id": offerta_id}
    _escludi_fonti(dove, par)
    with _lock:
        r = _conn().execute(
            f"SELECT raw FROM offerte WHERE {' AND '.join(dove)}",
            par).fetchone()
    return _senza_pii(json.loads(r[0])) if r else None


_EXPORT_MULTIPLI = {
    "countries": "country", "technologies": "technology",
    "categories": "category", "industries": "industry",
}
_EXPORT_SOURCE_TYPES = frozenset({"direct", "aggregator", "staffing", "public_board"})


def _valori_export(filtri: dict, plurale: str, singolare: str) -> list[str]:
    raw = filtri.get(plurale)
    if raw is None or raw == "" or raw == []:
        raw = filtri.get(singolare)
    if raw is None or raw == "":
        return []
    if isinstance(raw, (str, bool)):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise TypeError(f"{plurale} must be an array or a comma-separated string")
    if len(raw) > 50:
        raise ValueError(f"{plurale} accepts at most 50 values")
    values = []
    seen = set()
    for item in raw:
        if singolare == "remote" and isinstance(item, bool):
            item = "remote" if item else "onsite"
        if not isinstance(item, str):
            raise TypeError(f"{plurale} values must be strings")
        for value in item.split(","):
            value = value.strip()
            if not value:
                continue
            if len(value) > 120:
                raise ValueError(f"{plurale} values must be at most 120 characters")
            if singolare == "country":
                value = value.upper()
                if not re.fullmatch(r"[A-Z]{2}", value):
                    raise ValueError("countries must contain ISO 3166-1 alpha-2 codes")
            marker = value.casefold()
            if marker not in seen:
                seen.add(marker)
                values.append(value)
    return values


def _numero_export(valore, nome: str, intero: bool = False):
    if isinstance(valore, bool):
        raise TypeError(f"{nome} must be a non-negative number")
    try:
        numero = float(valore)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{nome} must be a non-negative number") from exc
    if not math.isfinite(numero) or numero < 0 or (intero and not numero.is_integer()):
        raise ValueError(f"{nome} must be a non-negative number")
    return int(numero) if intero else numero


def normalizza_filtri_export(corpo: dict, tipo: str) -> dict:
    """Valida e canonicalizza una sola volta i filtri di quote e download."""
    if not isinstance(corpo, dict):
        raise TypeError("export filters must be a JSON object")
    multipli = [("countries", "country"), ("technologies", "technology")]
    if tipo == "companies":
        multipli.append(("industries", "industry"))
        extra = {"employees_min", "employees_max", "min_active_jobs"}
    else:
        multipli.extend((plurale, singolare) for plurale, singolare in (
            ("categories", "category"), ("seniorities", "seniority"),
            ("remote_values", "remote"), ("employment_types", "employment_type"),
            ("languages", "language"), ("source_types", "source_type"),
        ))
        extra = {"q", "title", "posted_after", "posted_before", "dal", "has_salary",
                 "salary_min", "salary_max", "ats", "exclude_ats"}
    allowed = {"tipo", "max_rows", "limit", "tech_match", *extra}
    for plurale, singolare in multipli:
        allowed.update((plurale, singolare))
    unknown = sorted(set(corpo) - allowed)
    if unknown:
        raise ValueError(f"unsupported export filter: {unknown[0]}")

    out: dict = {}
    for plurale, singolare in multipli:
        values = _valori_export(corpo, plurale, singolare)
        if singolare == "source_type":
            values = ["public_board" if value.lower() == "public" else value.lower()
                      for value in values]
            if any(value not in _EXPORT_SOURCE_TYPES for value in values):
                raise ValueError("source_type must use direct, aggregator, staffing or public_board")
        if values:
            out[plurale] = values
    match = str(corpo.get("tech_match") or "any").lower()
    if match not in ("any", "all"):
        raise ValueError("tech_match must be any or all")
    out["tech_match"] = match

    for campo in ("q", "title"):
        if corpo.get(campo) is not None:
            if not isinstance(corpo[campo], str) or len(corpo[campo].strip()) > 200:
                raise ValueError(f"{campo} must be a string of at most 200 characters")
            if corpo[campo].strip():
                out[campo] = corpo[campo].strip()
    for campo in ("salary_min", "salary_max"):
        if corpo.get(campo) is not None:
            out[campo] = _numero_export(corpo[campo], campo)
    if out.get("salary_min") is not None and out.get("salary_max") is not None \
            and out["salary_min"] > out["salary_max"]:
        raise ValueError("salary_min cannot exceed salary_max")
    for campo in ("employees_min", "employees_max", "min_active_jobs"):
        if corpo.get(campo) is not None:
            out[campo] = _numero_export(corpo[campo], campo, intero=True)
    if out.get("employees_min") is not None and out.get("employees_max") is not None \
            and out["employees_min"] > out["employees_max"]:
        raise ValueError("employees_min cannot exceed employees_max")
    if corpo.get("has_salary") is not None:
        value = corpo["has_salary"]
        if isinstance(value, str) and value.lower() in ("true", "false"):
            value = value.lower() == "true"
        if not isinstance(value, bool):
            raise ValueError("has_salary must be true or false")
        out["has_salary"] = value
    for campo in ("ats", "exclude_ats"):
        if corpo.get(campo):
            values = _valori_export(corpo, campo + "_values", campo)
            if values:
                out[campo] = [value.lower() for value in values]
    dopo = corpo.get("posted_after") or corpo.get("dal")
    if dopo:
        out["dal"] = _norm_ts(dopo)
    if corpo.get("posted_before"):
        out["posted_before"] = _norm_ts(corpo["posted_before"])
    return out


def _query_export_opensearch(filtri: dict) -> dict:
    from . import opensearch

    multipli = {
        "countries": "country", "categories": "category",
        "seniorities": "seniority", "remote_values": "remote",
        "employment_types": "employment_type", "languages": "language",
        "source_types": "source_type",
    }
    scalari = {"q", "title", "dal", "posted_before", "has_salary",
               "salary_min", "salary_max", "ats", "exclude_ats"}
    unknown = sorted(set(filtri) - set(multipli) - scalari - {"technologies", "tech_match"})
    if unknown:
        raise ValueError(f"unsupported OpenSearch export filter: {unknown[0]}")
    mapped = {}
    for campo, destinazione in multipli.items():
        if filtri.get(campo):
            mapped[destinazione] = ",".join(filtri[campo])
    for campo in scalari:
        if campo in filtri:
            value = filtri[campo]
            mapped[campo] = ",".join(value) if isinstance(value, list) else value
    technologies = filtri.get("technologies") or []
    match_all = filtri.get("tech_match") == "all" and technologies
    if technologies and not match_all:
        mapped["technology"] = ",".join(technologies)
    query = opensearch._query(mapped)
    if match_all:
        for value in technologies:
            query["bool"]["filter"].append(opensearch._keyword("technologies", value))
    return query


def conteggio_export_opensearch(filtri: dict) -> int:
    from . import opensearch

    query = _query_export_opensearch(filtri)
    with opensearch._http_client() as client:
        esito = opensearch._chiamata(
            client, f"/{opensearch.INDEX}/_count", {"query": query})
    return int(esito["count"])


def _where_in(dove: list[str], par: dict, expression: str, nome: str,
              values: list[str], upper: bool = False, negate: bool = False) -> None:
    if not values:
        return
    keys = []
    for index, value in enumerate(values):
        key = f"{nome}_{index}"
        par[key] = value.upper() if upper else value.lower()
        keys.append("$" + key)
    column = f"upper({expression})" if upper else f"lower(coalesce({expression}, ''))"
    dove.append(f"{column} {'NOT IN' if negate else 'IN'} ({', '.join(keys)})")


def _escludi_fonti(dove: list[str], par: dict, expression: str = "ats",
                   nome: str = "excluded_platform") -> None:
    _where_in(dove, par, expression, nome,
              sorted(PIATTAFORME_ESCLUSE_PUBBLICO), negate=True)


def _where_tech(dove: list[str], par: dict, filtri: dict) -> None:
    values = _valori_export(filtri, "technologies", "technology")
    conditions = []
    for index, value in enumerate(values):
        key = f"technology_{index}"
        par[key] = value
        conditions.append(_TEC.format(nome=key))
    if conditions:
        joiner = " AND " if filtri.get("tech_match") == "all" else " OR "
        dove.append("(" + joiner.join(conditions) + ")")


def _dove_export(filtri: dict) -> tuple[str, dict]:
    """I filtri del download, condivisi fra stima e scrittura."""
    dove = ["(posted_at IS NULL OR posted_at <= current_timestamp)"]
    par: dict = {}
    _escludi_fonti(dove, par)
    _where_in(dove, par, "country", "country",
              _valori_export(filtri, "countries", "country"), upper=True)
    _where_tech(dove, par, filtri)
    for plurale, singolare, column in (
            ("categories", "category", "category"),
            ("seniorities", "seniority", "seniority"),
            ("remote_values", "remote", "remote"),
            ("languages", "language", "language")):
        _where_in(dove, par, column, singolare,
                  _valori_export(filtri, plurale, singolare))
    _where_in(dove, par, "raw->>'employment_type'", "employment_type",
              _valori_export(filtri, "employment_types", "employment_type"))
    _where_in(dove, par, "coalesce(raw->>'source_type', 'direct')", "source_type",
              _valori_export(filtri, "source_types", "source_type"))
    _where_in(dove, par, "ats", "ats", _valori_export(filtri, "ats_values", "ats"))
    _where_in(dove, par, "ats", "exclude_ats",
              _valori_export(filtri, "exclude_ats_values", "exclude_ats"), negate=True)
    if filtri.get("q"):
        dove.append(f"(title || ' ' || {_SEARCH_DOC}) ILIKE $q ESCAPE '\\'")
        par["q"] = _like(str(filtri["q"]))
    if filtri.get("title"):
        dove.append("title ILIKE $title ESCAPE '\\'")
        par["title"] = _like(str(filtri["title"]))
    for campo in ("dal", "posted_before"):
        if filtri.get(campo):
            operator = ">=" if campo == "dal" else "<"
            dove.append(f"posted_at {operator} CAST(${campo} AS TIMESTAMP)")
            par[campo] = _norm_ts(filtri[campo])
    salary_present = ("(TRY_CAST(raw->>'salary_min' AS DOUBLE) IS NOT NULL OR "
                      "TRY_CAST(raw->>'salary_max' AS DOUBLE) IS NOT NULL)")
    if filtri.get("has_salary") is not None:
        dove.append(salary_present if filtri["has_salary"] else f"NOT {salary_present}")
    if filtri.get("salary_min") is not None:
        dove.append("TRY_CAST(raw->>'salary_min' AS DOUBLE) >= $salary_min")
        par["salary_min"] = float(filtri["salary_min"])
    if filtri.get("salary_max") is not None:
        dove.append("TRY_CAST(raw->>'salary_max' AS DOUBLE) <= $salary_max")
        par["salary_max"] = float(filtri["salary_max"])
    return " AND ".join(dove), par


def stima_export(filtri: dict) -> int:
    """Quante righe uscirebbero: il costo in crediti si calcola su questo."""
    dove, par = _dove_export(filtri)
    with _lock:
        return _conn().execute(
            f"SELECT count(*) FROM offerte WHERE {dove}", par).fetchone()[0]


def scrivi_export(filtri: dict, percorso: str, tetto: int = 0) -> int:
    """Le offerte: vedi _scrivi_export."""
    dove, par = _dove_export(filtri)
    return _scrivi_export("offerte", dove, par, percorso, tetto,
                          "posted_at DESC NULLS LAST, id DESC")


def _dove_export_aziende(filtri: dict) -> tuple[str, dict]:
    dove = ["company IS NOT NULL"]
    par: dict = {}
    _escludi_fonti(dove, par)
    _where_in(dove, par, "country", "country",
              _valori_export(filtri, "countries", "country"), upper=True)
    _where_tech(dove, par, filtri)
    _where_in(dove, par, "industry", "industry",
              _valori_export(filtri, "industries", "industry"))
    for campo, operator in (("employees_min", ">="), ("employees_max", "<="),
                            ("min_active_jobs", ">=")):
        if filtri.get(campo) is not None:
            column = ("employees" if campo != "min_active_jobs"
                      else "TRY_CAST(raw->>'active_jobs' AS BIGINT)")
            dove.append(f"{column} {operator} ${campo}")
            par[campo] = int(filtri[campo])
    return " AND ".join(dove), par


def _stima_export_aziende(filtri: dict, tabella: str = "aziende", cursor=None) -> int:
    dove, par = _dove_export_aziende(filtri)
    if cursor is None:
        with _lock:
            return _conn().execute(
                f"SELECT count(*) FROM {tabella} WHERE {dove}", par).fetchone()[0]
    return cursor.execute(f"SELECT count(*) FROM {tabella} WHERE {dove}", par).fetchone()[0]


def stima_export_aziende(filtri: dict) -> int:
    mode = company_source()
    if mode == "shadow":
        return _stima_export_aziende(filtri, _company_table(mode))
    legacy = _stima_export_aziende(filtri)
    if mode == "compare":
        _compare_shadow("companies_export_count", legacy, lambda cursor:
            _stima_export_aziende(filtri, _shadow_table("aziende_golden", cursor), cursor))
    return legacy


def scrivi_export_aziende(filtri: dict, percorso: str,
                          tetto: int = 0) -> int:
    """Lo spine aziende filtrato, una riga per datore — il record intero
    con stack, sedi, dimensione e conteggi (03/10/2026)."""
    dove, par = _dove_export_aziende(filtri)
    ordine = ("TRY_CAST(raw->>'jobs_posted_30d' AS INTEGER) DESC NULLS LAST, "
              "TRY_CAST(raw->>'active_jobs' AS INTEGER) DESC NULLS LAST, "
              "ats, company_slug")
    mode = company_source()
    tabella = _company_table(mode)
    if mode == "compare":
        legacy_count = _stima_export_aziende(filtri)
        _compare_shadow("companies_export", legacy_count, lambda cursor:
            _stima_export_aziende(filtri, _shadow_table("aziende_golden", cursor), cursor))
    return _scrivi_export(tabella, dove, par, percorso, tetto, ordine)


def _scrivi_export(tabella: str, dove: str, par: dict, percorso: str,
                   tetto: int, ordine: str) -> int:
    """Scrive al massimo `tetto` righe JSONL, nell'ordine richiesto.

    La TEMP TABLE su una connessione dedicata evita il lock delle ricerche
    e permette a DuckDB di svuotare su disco; la lettura resta a pezzi da
    10.000 per non materializzare l'intero export in RAM. `tetto=0` conserva
    il significato originale di nessun limite per gli altri chiamanti."""
    import gzip
    if isinstance(tetto, bool) or not isinstance(tetto, int) or tetto < 0:
        raise ValueError("tetto export non valido")
    nome = f"ex_{int(time.time() * 1000)}"   # solo cifre: nome sicuro
    tmp = os.path.join(os.path.dirname(os.path.abspath(_percorso)), "duckdb-tmp")
    os.makedirs(tmp, exist_ok=True)
    con = duckdb.connect(_percorso, read_only=True)
    try:
        con.execute("SET memory_limit = '3GB'")
        con.execute("SET threads = 4")
        con.execute("SET temp_directory = '" + tmp.replace("'", "''") + "'")
        con.execute("SET TimeZone = 'UTC'")
        limite = f" LIMIT {tetto}" if tetto else ""
        con.execute(
            f"CREATE TEMP TABLE {nome} AS SELECT raw FROM {tabella} "
            f"WHERE {dove} ORDER BY {ordine}{limite}", par)
        scritte = 0
        with gzip.open(percorso, "wt", encoding="utf-8") as f:
            while True:
                pezzo = con.execute(
                    f"SELECT raw FROM {nome} LIMIT 10000 "
                    f"OFFSET {scritte}").fetchall()
                if not pezzo:
                    break
                for (raw,) in pezzo:
                    pulito = _senza_pii(json.loads(raw))
                    f.write(json.dumps(pulito, ensure_ascii=False,
                                       separators=(",", ":")) + "\n")
                scritte += len(pezzo)
        return scritte
    finally:
        con.close()


def offerta_dettaglio_portale(offerta_id: str) -> dict | None:
    """Record interno; la proiezione HTTP decide se il datore e' sbloccato."""
    return rivela_offerta(offerta_id)


def cerca_aziende_portale(filtri: dict, cursore: str | None,
                          limite: int = 20) -> tuple[list[dict], str | None, int]:
    """Record interni: l'allowlist HTTP e' applicata dal chiamante."""
    filtri = filtri or {}
    limite = max(1, min(int(limite or 20), 20))
    dove = ["company IS NOT NULL"]
    par: dict = {}
    _escludi_fonti(dove, par)
    for campo in ("country", "industry"):
        if filtri.get(campo):
            dove.append(f"{campo} = ${campo}")
            par[campo] = filtri[campo]
    if filtri.get("technology"):
        dove.append(_TEC.format(nome="technology"))
        par["technology"] = str(filtri["technology"])
    if cursore:
        emp, a, s = _leggi_cursore(cursore)
        par.update(emp=emp, c_ats=a, c_slug=s)
        if emp is None:
            # i NULL stanno in fondo: dopo un NULL solo altri NULL
            dove.append("employees IS NULL AND (ats > $c_ats"
                        " OR (ats = $c_ats AND company_slug > $c_slug))")
        else:
            dove.append("(employees IS NULL OR employees < $emp"
                        " OR (employees = $emp AND (ats > $c_ats"
                        "     OR (ats = $c_ats AND company_slug > $c_slug))))")
    tabella = _company_table(company_source())
    with _lock:
        totale = _conn().execute(
            f"SELECT count(*) FROM {tabella} WHERE {' AND '.join(dove)}",
            par).fetchone()[0]
        righe = _conn().execute(
            f"""SELECT ats, company, country, industry, employees,
                       len(technologies), technologies, company_slug,
                       raw->>'domain', raw->>'logo', raw->>'website',
                       TRY_CAST(raw->>'active_jobs' AS INTEGER),
                       COALESCE(raw->>'size_range', raw->>'employee_range') AS size_range,
                       TRY_CAST(raw->>'jobs_posted_30d' AS INTEGER),
                       CAST(raw->'languages' AS VARCHAR[]) AS languages,
                       raw->>'source_type'
                  FROM {tabella}
                 WHERE {' AND '.join(dove)}
                 ORDER BY employees DESC NULLS LAST, ats, company_slug
                 LIMIT {limite + 1}""", par).fetchall()
    prossimo = None
    if len(righe) > limite:
        righe = righe[:limite]
        prossimo = _cursore([righe[-1][4], righe[-1][0], righe[-1][7]])
    return ([{"country": r[2], "industry": r[3], "employees": r[4],
              "n_tecnologie": r[5], "technologies": r[6] or [],
              "ref": r[0] + ":" + r[7], "company": r[1], "company_slug": r[7],
              "ats": r[0], "domain": r[8], "logo": r[9], "website": r[10],
              "open_jobs_count": r[11], "active_jobs": r[11],
              "employee_range": r[12], "jobs_posted_30d": r[13],
              "languages": r[14] or [], "source_type": r[15]}
             for r in righe], prossimo, totale)


def _parse_company_ref(riferimento: str) -> tuple[str, str, str | None] | None:
    ats, separator, rest = str(riferimento or "").partition(":")
    slug, marker, employer = rest.partition("::employer:")
    if not separator or not ats or not slug:
        return None
    if marker and (not employer or not employer.isalnum()):
        return None
    return ats, slug, employer if marker else None


def board_multi_employer(riferimento: str) -> bool:
    parti = _parse_company_ref(riferimento)
    if not parti or parti[2] is not None or parti[0].strip().lower() in SLUG_PUBBLICI_ESCLUSI:
        return False
    ats, slug, _ = parti
    with _lock:
        count = _conn().execute(
            "SELECT count(DISTINCT company) FROM offerte "
            "WHERE ats = $a AND company_slug = $s AND company IS NOT NULL",
            {"a": ats, "s": slug}).fetchone()[0]
    return int(count) > 1


def _profili_scoped(riferimenti: list[str]) -> dict[str, dict]:
    parsed = [(riferimento, _parse_company_ref(riferimento))
              for riferimento in riferimenti]
    scoped = [(riferimento, parti) for riferimento, parti in parsed
              if parti and parti[2] is not None
              and parti[0].strip().lower() not in SLUG_PUBBLICI_ESCLUSI]
    if not scoped:
        return {}
    basi = sorted({(parti[0], parti[1]) for _, parti in scoped})
    par: dict = {}
    condizioni = []
    for i, (ats, slug) in enumerate(basi):
        par[f"a{i}"], par[f"s{i}"] = ats, slug
        condizioni.append(f"(ats = $a{i} AND company_slug = $s{i})")
    with _lock:
        righe = _conn().execute(
            """SELECT ats, company_slug, company, country, count(*) AS n,
                      count(*) FILTER (
                        WHERE posted_at >= current_timestamp - INTERVAL '30 days') AS recent
                 FROM offerte
                WHERE company IS NOT NULL AND (""" + " OR ".join(condizioni) + """)
                GROUP BY ats, company_slug, company, country""", par).fetchall()
        base_profiles = {}
        names_by_ats: dict[str, set[str]] = {}
        for riferimento, (ats, slug, employer) in scoped:
            matching = [r for r in righe if r[0] == ats and r[1] == slug
                        and employer_key(r[2]) == employer]
            if not matching:
                continue
            ordered = sorted(matching, key=lambda r: (
                -int(r[4]), clean_company_name(r[2]), str(r[2]), str(r[3] or "")))
            nome = clean_company_name(ordered[0][2])
            paese = next((r[3] for r in ordered if r[3]), None)
            active = sum(int(r[4]) for r in matching)
            recent = sum(int(r[5]) for r in matching)
            base_profiles[riferimento] = (
                {"company": nome, "ats": ats, "company_slug": slug,
                 "country": paese, "active_jobs": active, "open_jobs_count": active,
                 "active_postings_count": active, "posted_30d_count": recent,
                 "jobs_posted_30d": recent, "profilo": "snello",
                 "_source_company": ordered[0][2]},
                nome, paese, employer)
            names_by_ats.setdefault(ats, set()).update(
                [nome.casefold(), *(str(r[2]).casefold() for r in matching)])
        candidate_par: dict = {}
        candidate_conditions = []
        for i, (ats, names) in enumerate(sorted(names_by_ats.items())):
            candidate_par[f"ca{i}"] = ats
            name_conditions = []
            for j, name in enumerate(sorted(names)):
                candidate_par[f"cn{i}_{j}"] = name
                name_conditions.append(f"lower(company) = $cn{i}_{j}")
            candidate_conditions.append(
                f"(ats = $ca{i} AND (" + " OR ".join(name_conditions) + "))")
        candidate = []
        if candidate_conditions:
            candidate = _conn().execute(
                "SELECT ats, company, country, raw FROM aziende WHERE "
                + " OR ".join(candidate_conditions), candidate_par).fetchall()
    out = {}
    for riferimento, (base, nome, paese, employer) in base_profiles.items():
        ats = base["ats"]
        profiles = [raw for candidate_ats, company, country, raw in candidate
                    if candidate_ats == ats and employer_key(company) == employer
                    and not (paese and country and country != paese)]
        if len(profiles) == 1:
            profile = _senza_pii(json.loads(profiles[0]))
            out[riferimento] = {
                **base, **profile, "company": nome,
                "active_jobs": base["active_jobs"],
                "open_jobs_count": base["open_jobs_count"],
                "active_postings_count": base["active_postings_count"],
                "posted_30d_count": base["posted_30d_count"],
                "jobs_posted_30d": base["jobs_posted_30d"]}
        else:
            out[riferimento] = base
    return out


def profili_aziende(riferimenti: list[str]) -> dict[str, dict]:
    parsed = [(riferimento, _parse_company_ref(riferimento))
              for riferimento in riferimenti]
    direct = [(riferimento, parti) for riferimento, parti in parsed
              if parti and parti[2] is None
              and parti[0].strip().lower() not in SLUG_PUBBLICI_ESCLUSI]
    out = {}
    if direct:
        par: dict = {}
        condizioni = []
        for i, (_, (ats, slug, _)) in enumerate(direct):
            par[f"a{i}"], par[f"s{i}"] = ats, slug
            condizioni.append(f"(ats = $a{i} AND company_slug = $s{i})")
        with _lock:
            righe = _conn().execute(
                "SELECT ats, company_slug, raw FROM aziende WHERE "
                + " OR ".join(condizioni), par).fetchall()
        for ats, slug, raw in righe:
            out[f"{ats}:{slug}"] = _senza_pii(json.loads(raw))
    out.update(_profili_scoped(riferimenti))
    return out


def rivela_azienda(riferimento: str) -> dict | None:
    """L'azienda intera, con il datore obbligatorio per i riferimenti scoped."""
    parti = _parse_company_ref(riferimento)
    if parti is None:
        return None
    ats, slug, employer = parti
    if ats.strip().lower() in SLUG_PUBBLICI_ESCLUSI:
        return None
    if employer is not None:
        return _profili_scoped([riferimento]).get(riferimento)
    multi = board_multi_employer(riferimento)
    with _lock:
        r = _conn().execute(
            "SELECT raw FROM aziende WHERE ats = $a AND company_slug = $s "
            "LIMIT 1", {"a": ats, "s": slug}).fetchone()
        if r:
            return {**_senza_pii(json.loads(r[0])), "_multi_employer": multi}
        nome_r = _conn().execute(
            """SELECT company, count(*) AS n FROM offerte
                WHERE ats = $a AND company_slug = $s AND company IS NOT NULL
                GROUP BY 1 ORDER BY n DESC LIMIT 1""",
            {"a": ats, "s": slug}).fetchone()
        if not nome_r or not nome_r[0]:
            return None
        nome = nome_r[0]
        paese_r = _conn().execute(
            """SELECT country, count(*) AS n FROM offerte
                WHERE ats = $a AND company_slug = $s AND company = $n
                  AND country IS NOT NULL
                GROUP BY 1 ORDER BY n DESC LIMIT 1""",
            {"a": ats, "s": slug, "n": nome}).fetchone()
        paese = paese_r[0] if paese_r else None
        par = {"a": ats, "n": nome}
        vincolo_paese = "country IS NULL"
        if paese:
            vincolo_paese = "country = $p"
            par["p"] = paese
        candidate = _conn().execute(
            "SELECT raw FROM aziende WHERE ats = $a"
            " AND lower(company) = lower($n) AND " + vincolo_paese +
            " LIMIT 2", par).fetchall()
        if len(candidate) == 1:
            return {**_senza_pii(json.loads(candidate[0][0])), "_multi_employer": multi}
        return {"company": nome, "ats": ats, "company_slug": slug,
                "country": paese, "active_jobs": int(nome_r[1]),
                "profilo": "snello", "_multi_employer": multi}


def azienda_jobs_portale(riferimento: str) -> list[dict]:
    """Le offerte attive dell'azienda rivelata (titolo, luogo, data)."""
    parti = _parse_company_ref(riferimento)
    if parti is None or parti[0].strip().lower() in SLUG_PUBBLICI_ESCLUSI:
        return []
    ats, slug, employer = parti
    profilo = None
    if employer is not None:
        profilo = _profili_scoped([riferimento]).get(riferimento)
        if not profilo:
            return []
    with _lock:
        if employer is None:
            righe = _conn().execute(
                """SELECT id, title, country, city, category, posted_at, company
                     FROM offerte
                    WHERE ats = $a AND company_slug = $s
                    ORDER BY posted_at DESC NULLS LAST LIMIT 50""",
                {"a": ats, "s": slug}).fetchall()
        else:
            nome = profilo.get("_source_company") or profilo["company"]
            righe = _conn().execute(
                """SELECT id, title, country, city, category, posted_at, company
                     FROM offerte
                    WHERE ats = $a AND company_slug = $s
                      AND lower(company) = lower($n)
                    ORDER BY posted_at DESC NULLS LAST LIMIT 50""",
                {"a": ats, "s": slug, "n": nome}).fetchall()
    return [{"id": r[0], "title": r[1], "country": r[2], "city": r[3],
             "category": r[4], "posted_at": _iso(r[5])} for r in righe]


def cerca_chiuse_portale(filtri: dict, cursore: str | None,
                         limite: int = 20) -> tuple[list[dict], str | None, int]:
    """Offerte chiuse: il datore e' ricostruito dallo spine aziende."""
    filtri = filtri or {}
    limite = max(1, min(int(limite or 20), 20))
    azienda_sql = ("(SELECT a.company FROM aziende a WHERE a.ats = (f.raw->>'ats') "
                   "AND a.company_slug = (f.raw->>'company_slug') LIMIT 1)")
    dominio_sql = ("(SELECT a.raw->>'domain' FROM aziende a "
                   "WHERE a.ats = (f.raw->>'ats') "
                   "AND a.company_slug = (f.raw->>'company_slug') LIMIT 1)")
    dove = ["f.event = 'closed'"]
    par: dict = {}
    _escludi_fonti(dove, par, "f.raw->>'ats'", "excluded_delta_platform")
    if filtri.get("country"):
        dove.append("(f.raw->>'country') = $country")
        par["country"] = str(filtri["country"])
    if filtri.get("remote"):
        dove.append("(f.raw->>'remote') = $remote")
        par["remote"] = str(filtri["remote"])
    if filtri.get("q"):
        titolo_sicuro = ("replace(lower(coalesce(f.raw->>'title', '')), lower("
                         + azienda_sql + "), 'hidden company')")
        dove.append(f"{azienda_sql} IS NOT NULL")
        dove.append(f"({titolo_sicuro}) ILIKE $q ESCAPE '\\'")
        dove.append(f"({azienda_sql}) NOT ILIKE $q ESCAPE '\\'")
        par["q"] = _like(str(filtri["q"]))
        q_normalizzato = re.sub(r"[^a-z0-9]+", "", str(filtri["q"]).lower())
        if len(q_normalizzato) >= 3:
            dove.append("regexp_replace(lower(" + azienda_sql + "), "
                        "'[^a-z0-9]+', '', 'g') NOT ILIKE $q_brand ESCAPE '\\'")
            dove.append("(" + dominio_sql + " IS NULL OR regexp_replace(lower("
                        + dominio_sql + "), '[^a-z0-9]+', '', 'g') "
                        "NOT ILIKE $q_brand ESCAPE '\\')")
            par["q_brand"] = _like(q_normalizzato)
    if filtri.get("technology"):
        dove.append("list_contains(list_transform("
                    "CAST(coalesce(f.raw->'skills', '[]'::json) AS VARCHAR[]), "
                    "lambda x: lower(x)), lower($technology))")
        par["technology"] = str(filtri["technology"])
    if cursore:
        t, cid = _leggi_cursore(cursore)
        dove.append("(f.t < CAST($ct AS TIMESTAMP)"
                    " OR (f.t = CAST($ct AS TIMESTAMP) AND f.id > $cid))")
        par.update(ct=_norm_ts(t), cid=cid)
    with _lock:
        totale = _conn().execute(
            f"SELECT count(*) FROM flusso f WHERE {' AND '.join(dove)}",
            par).fetchone()[0]
        righe = _conn().execute(
            f"""SELECT id, titolo, paese, citta, t, skills, azienda, slug, fonte,
                       company_domain
                  FROM (
                    SELECT f.id, f.raw->>'title' AS titolo,
                           f.raw->>'country' AS paese, f.raw->>'city' AS citta,
                           f.t, coalesce(f.raw->'skills', '[]'::json) AS skills,
                           {azienda_sql} AS azienda,
                           f.raw->>'company_slug' AS slug, f.raw->>'ats' AS fonte,
                           {dominio_sql} AS company_domain,
                           row_number() OVER (
                             PARTITION BY coalesce(f.raw->>'company_slug',
                                                   f.raw->>'company', f.id)
                             ORDER BY f.t DESC, f.id) AS _rn
                      FROM flusso f
                     WHERE {' AND '.join(dove)})
                 WHERE _rn <= 3
                 ORDER BY t DESC, id LIMIT {limite + 1}""", par).fetchall()
    prossimo = None
    if len(righe) > limite:
        righe = righe[:limite]
        prossimo = _cursore([_iso(righe[-1][4]), righe[-1][0]])
    return ([{"id": r[0], "title": r[1], "country": r[2], "city": r[3],
              "closed_at": _iso(r[4]), "category": None,
              "technologies": r[5] or [], "company": r[6],
              "company_slug": r[7], "ats": r[8], "company_domain": r[9],
              "title_requires_redaction": not bool(r[6])}
             for r in righe], prossimo, totale)


def _aziende(filtri: dict, cursore: str | None, limite: int,
             tabella: str = "aziende", cursor=None) -> tuple[list[dict], str | None]:
    filtri = filtri or {}
    limite = _limite(limite)
    dove = ["TRUE"]
    par: dict = {}
    _escludi_fonti(dove, par)
    for campo in ("country", "industry"):
        if filtri.get(campo):
            dove.append(f"{campo} = ${campo}")
            par[campo] = filtri[campo]
    if filtri.get("q"):
        dove.append("(company ILIKE $q ESCAPE '\\'"
                    " OR coalesce(raw->>'domain', raw->>'website', '') ILIKE $q ESCAPE '\\'"
                    " OR coalesce(array_to_string(technologies, ' '), '') ILIKE $q ESCAPE '\\')")
        par["q"] = _like(str(filtri["q"]))
    _where_tech(dove, par, filtri)
    if filtri.get("ats"):
        dove.append("lower(ats) = lower($ats)")
        par["ats"] = str(filtri["ats"])
    if filtri.get("employees_min") is not None:
        dove.append("employees >= $employees_min")
        par["employees_min"] = int(filtri["employees_min"])
    if filtri.get("employees_max") is not None:
        dove.append("employees <= $employees_max")
        par["employees_max"] = int(filtri["employees_max"])
    if cursore:
        c, a, s = _leggi_cursore(cursore)
        par.update(c=c, a=a, s=s)
        if c is None:
            dove.append("company IS NULL AND (ats > $a"
                        " OR (ats = $a AND company_slug > $s))")
        else:
            dove.append("(company IS NULL OR company > $c"
                        " OR (company = $c AND (ats > $a"
                        "     OR (ats = $a AND company_slug > $s))))")
    sql = f"""SELECT raw, company, ats, company_slug
                FROM {tabella}
               WHERE {' AND '.join(dove)}
               ORDER BY company, ats, company_slug
               LIMIT {limite + 1}"""
    return _pagina(sql, par, limite, lambda r: [r[1], r[2], r[3]], cursor=cursor)


def aziende(filtri: dict, cursore: str | None,
            limite: int) -> tuple[list[dict], str | None]:
    mode = company_source()
    if mode == "shadow":
        return _aziende(filtri, cursore, limite, _company_table(mode))
    legacy = _aziende(filtri, cursore, limite)
    if mode == "compare":
        _compare_shadow("companies", legacy, lambda cursor: _aziende(
            filtri, cursore, limite, _shadow_table("aziende_golden", cursor), cursor))
    return legacy


def _azienda_legacy(piattaforma: str, slug: str) -> dict | None:
    if str(piattaforma or "").strip().lower() in SLUG_PUBBLICI_ESCLUSI:
        return None
    with _lock:
        r = _conn().execute(
            "SELECT raw FROM aziende"
            " WHERE ats = $ats AND company_slug = $slug LIMIT 1",
            {"ats": piattaforma, "slug": slug}).fetchone()
    return _senza_pii(json.loads(r[0])) if r else None


def _azienda_shadow(piattaforma: str, slug: str, cursor=None) -> dict | None:
    if str(piattaforma or "").strip().lower() in SLUG_PUBBLICI_ESCLUSI:
        return None
    target = cursor or _conn()
    if not _table_exists("aziende_golden", target):
        raise ValueError("aziende_golden assente")
    r = target.execute(
        "SELECT raw FROM aziende_golden WHERE ats=$ats AND company_slug=$slug LIMIT 1",
        {"ats": piattaforma, "slug": slug}).fetchone()
    if r is None and _table_exists("aziende_aliases", target):
        alias = target.execute(
            "SELECT target_ats,target_company_slug FROM aziende_aliases "
            "WHERE ats=$ats AND company_slug=$slug LIMIT 1",
            {"ats": piattaforma, "slug": slug}).fetchone()
        if alias:
            r = target.execute(
                "SELECT raw FROM aziende_golden WHERE ats=$ats AND company_slug=$slug LIMIT 1",
                {"ats": alias[0], "slug": alias[1]}).fetchone()
    return _senza_pii(json.loads(r[0])) if r else None


def azienda(piattaforma: str, slug: str) -> dict | None:
    mode = company_source()
    if mode == "shadow":
        if not _table_exists("aziende_golden"):
            log.warning("aziende_golden assente; fallback legacy")
            return _azienda_legacy(piattaforma, slug)
        return _azienda_shadow(piattaforma, slug)
    legacy = _azienda_legacy(piattaforma, slug)
    if mode == "compare":
        _compare_shadow("company", legacy, lambda cursor: _azienda_shadow(
            piattaforma, slug, cursor))
    return legacy


_CATALOGO_CAMPI = {
    "technology": "offerte", "country": "offerte", "category": "offerte",
    "ats": "offerte", "industry": "aziende",
}
_CatalogoItem = tuple[str, str, int]
_catalogo_cache: dict[tuple[str, str], tuple[float | None, tuple[_CatalogoItem, ...]]] = {}
_catalogo_cache_lock = threading.Lock()
_catalogo_fetch_locks: dict[tuple[str, str], threading.Lock] = {}


def _carica_catalogo(campo: str) -> tuple[_CatalogoItem, ...]:
    dove: list[str] = []
    par: dict = {}
    _escludi_fonti(dove, par)
    filtro = " AND ".join(dove)
    if campo == "technology":
        sorgente = ("SELECT unnest(technologies) AS value FROM offerte "
                    "WHERE technologies IS NOT NULL AND " + filtro)
    else:
        sorgente = f"SELECT {campo} AS value FROM {_CATALOGO_CAMPI[campo]} WHERE {filtro}"
    with _lock:
        righe = _conn().execute(f"""
            SELECT min(value) AS value, count(*) AS count
              FROM ({sorgente}) AS catalogo
             WHERE value IS NOT NULL AND trim(value) <> ''
             GROUP BY lower(value)""", par).fetchall()
    return tuple(sorted(
        ((str(r[0]), str(r[0]).casefold(), int(r[1])) for r in righe),
        key=lambda item: (-item[2], item[1])))


def _catalogo_snapshot(campo: str, mtime: float | None) -> tuple[_CatalogoItem, ...]:
    key = (_percorso, campo)
    with _catalogo_cache_lock:
        cached = _catalogo_cache.get(key)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        fetch_lock = _catalogo_fetch_locks.setdefault(key, threading.Lock())
    with fetch_lock:
        with _catalogo_cache_lock:
            cached = _catalogo_cache.get(key)
            if cached is not None and cached[0] == mtime:
                return cached[1]
        items = _carica_catalogo(campo)
        with _catalogo_cache_lock:
            _catalogo_cache[key] = (mtime, items)
        return items


def catalogo_export(campo: str, q: str = "", limite: int = 25) -> list[dict]:
    """Catalogo completo per dimensione; prefissi filtrati fuori dai lock."""
    if campo not in _CATALOGO_CAMPI:
        raise ValueError("unknown catalog field")
    q_cf = str(q or "").strip().casefold()
    if len(q_cf) > 80:
        raise ValueError("q must be at most 80 characters")
    limite = max(1, min(int(limite), 30))
    try:
        mtime = os.path.getmtime(_percorso)
    except OSError:
        mtime = None
    items = _catalogo_snapshot(campo, mtime)
    out = []
    for value, value_cf, count in items:
        if q_cf and not value_cf.startswith(q_cf):
            continue
        out.append({"value": value, "count": count})
        if len(out) == limite:
            break
    return out


DEMO_DIRECT_ATS = frozenset({
    "ashby", "bamboohr", "breezy", "greenhouse", "icims", "jazzhr", "jobvite",
    "lever", "personio", "recruitee", "smartrecruiters", "successfactors", "taleo",
    "teamtailor", "workable", "workday",
})
DEMO_DOMAIN_BLOCKLIST = frozenset({
    "adzuna.com", "ams.at", "arbeitsagentur.de", "bundesagentur.de", "careerjet.com",
    "findmeagoodjob.co.uk", "glassdoor.com", "gov.sg", "indeed.com", "jobtarget.com",
    "linkedin.com", "mycareersfuture.gov.sg", "pole-emploi.fr", "francetravail.fr",
    "ziprecruiter.com", "greenhouse.io", "lever.co", "workday.com", "ashbyhq.com",
    "metrobyt-mobile.com", "smartrecruiters.com", "icims.com", "bamboohr.com",
    "recruitee.com", "personio.de",
    "teamtailor.com", "taleo.net", "jobvite.com", "breezy.hr", "jazzhr.com",
})
DEMO_STAFFING_MARKERS = (
    "manpower", "adecco", "randstad", "allegis", "aerotek", "hays", "kelly services",
    "robert half", "michael page", "experis", "insight global", "kforce", "teksystems",
    "allied universal",
)
DEMO_COMPANY_LABEL_RE = (
    r"^(job listings|jobs|careers|vacancies|open roles|open positions)\s+(at|with)\s+")
DEMO_COMPANY_ID_RE = r"^([a-z]{1,3}[0-9]{5,}|[0-9]{6,})$"


def demo_company_name_ok(value) -> bool:
    company = str(value or "").strip()
    return bool(company) and not (
        re.search(DEMO_COMPANY_LABEL_RE, company, re.IGNORECASE)
        or re.fullmatch(DEMO_COMPANY_ID_RE, company, re.IGNORECASE))


def _demo_quality(table: str, par: dict) -> list[str]:
    domain = ("lower(trim(coalesce(raw->>'company_domain', '')))" if table == "offerte"
              else "lower(trim(coalesce(raw->>'domain', raw->>'website', '')))")
    active = "TRY_CAST(raw->>'active_jobs' AS BIGINT)"
    employee_fallback = ("TRY_CAST(raw->>'employees' AS INTEGER)" if table == "offerte"
                         else "employees")
    upper_employees = ("COALESCE(TRY_CAST(regexp_extract(coalesce(raw->>'size_range', "
                       "raw->>'employee_range', ''), '(\\d+)$', 1) AS INTEGER), "
                       + employee_fallback + ", 10001)")
    direct_placeholders = ", ".join(
        f"$direct_ats_{i}" for i in range(len(DEMO_DIRECT_ATS)))
    blocked_placeholders = ", ".join(
        f"$blocked_domain_{i}" for i in range(len(DEMO_DOMAIN_BLOCKLIST)))
    dove = [
        "coalesce(raw->>'source_type', 'direct') = 'direct'",
        f"ats IN ({direct_placeholders})",
        f"{domain} <> ''",
        f"regexp_matches({domain}, '^[a-z0-9][a-z0-9.-]*\\.[a-z]{{2,}}$')",
        "NOT regexp_matches(lower(trim(company)), $company_label_re)",
        "NOT regexp_matches(lower(trim(company)), $company_id_re)",
    ]
    par["company_label_re"] = DEMO_COMPANY_LABEL_RE
    par["company_id_re"] = DEMO_COMPANY_ID_RE
    if table == "aziende":
        dove.extend((f"{active} > 0", f"{active} <= greatest(100, {upper_employees})"))
    for i, value in enumerate(sorted(DEMO_DIRECT_ATS)):
        par[f"direct_ats_{i}"] = value
    if DEMO_DOMAIN_BLOCKLIST:
        dove.append(f"{domain} NOT IN ({blocked_placeholders})")
        for i, value in enumerate(sorted(DEMO_DOMAIN_BLOCKLIST)):
            par[f"blocked_domain_{i}"] = value
    for i, marker in enumerate(DEMO_STAFFING_MARKERS):
        key = f"staffing_{i}"
        dove.append(f"NOT contains(lower(company), ${key})")
        par[key] = marker
    return dove


def _demo_snapshot_date() -> str | None:
    radice = os.environ.get("EXPORT_DIR", "/opt/nivult/exports")
    try:
        with open(os.path.join(radice, "manifest-ultimo.json"), encoding="utf-8") as f:
            value = json.load(f).get("date")
        return str(value) if value else None
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def demo_snapshot() -> tuple[list[dict], list[dict], str | None, tuple]:
    company_par: dict = {}
    company_where = ["company IS NOT NULL", "trim(company) <> ''",
                     *_demo_quality("aziende", company_par)]
    with _lock:
        conn = _conn()
        loaded_key = (_percorso, _con_mtime)
        company_rows = conn.execute(f"""
            SELECT company, ats, company_slug, country, technologies,
                   raw->>'domain', raw->>'logo', coalesce(raw->>'source_type', 'direct'),
                   raw->>'size_range', raw->>'size_range_source', employees,
                   TRY_CAST(raw->>'active_jobs' AS INTEGER),
                   TRY_CAST(raw->>'jobs_posted_30d' AS INTEGER),
                   raw->'headquarters'->>'country', raw->>'company_name_source',
                   raw->>'legal_name',
                   coalesce(nullif(trim(raw->>'logo'), ''),
                            nullif(trim(raw->>'logo_url'), ''),
                            nullif(trim(raw->>'company_logo_url'), ''))
              FROM aziende
             WHERE {' AND '.join(company_where)}
             ORDER BY employees DESC NULLS LAST, lower(company), ats, company_slug""",
             company_par).fetchall()
    companies = [_senza_pii({
        "company": r[0], "ats": r[1], "company_slug": r[2], "country": r[3],
        "technologies": r[4] or [], "domain": r[5], "logo": r[6], "source_type": r[7],
        "size_range": r[8], "size_range_source": r[9], "employees": r[10],
        "active_jobs": r[11], "jobs_posted_30d": r[12],
        "headquarters_country": r[13], "company_name_source": r[14],
        "legal_name": r[15], "raw_logo": r[16],
    }) for r in company_rows]
    return companies, [], _demo_snapshot_date(), loaded_key


def demo_companies(filtri: dict, limite: int = 5) -> tuple[list[dict], bool, str | None]:
    limite = max(1, min(int(limite or 5), 5))
    par: dict = {}
    dove = ["company IS NOT NULL", "trim(company) <> ''", *_demo_quality("aziende", par)]
    if filtri.get("q"):
        par["q"] = _like(filtri["q"])
        dove.append("(company ILIKE $q ESCAPE '\\'"
                    " OR coalesce(raw->>'domain', raw->>'website', '') ILIKE $q ESCAPE '\\'"
                    " OR coalesce(array_to_string(technologies, ' '), '') ILIKE $q ESCAPE '\\')")
    if filtri.get("country"):
        dove.append("upper(country) = $country")
        par["country"] = filtri["country"]
    if filtri.get("ats"):
        dove.append("lower(ats) = lower($ats)")
        par["ats"] = filtri["ats"]
    _where_tech(dove, par, filtri)
    condizione = " AND ".join(dove)
    with _lock:
        righe = _conn().execute(f"""
            SELECT raw FROM aziende
             WHERE {condizione}
             ORDER BY employees DESC NULLS LAST, lower(company), ats, company_slug
             LIMIT {limite + 1}""", par).fetchall()
    return ([_senza_pii(json.loads(r[0])) for r in righe[:limite]],
            len(righe) > limite, _demo_snapshot_date())


def demo_jobs(filtri: dict, limite: int = 5) -> tuple[list[dict], bool, str | None]:
    limite = max(1, min(int(limite or 5), 5))
    mapped = {
        "country": filtri.get("country"),
        "technologies": filtri.get("technologies"),
        "ats": filtri.get("ats"),
        "remote_values": [filtri["remote"]] if filtri.get("remote") else None,
        "dal": filtri.get("posted_after"),
    }
    dove, par = _dove_export(mapped)
    dove += " AND company IS NOT NULL AND trim(company) <> ''"
    dove += " AND " + " AND ".join(_demo_quality("offerte", par))
    if filtri.get("q"):
        par["q"] = _like(filtri["q"])
        dove += (" AND (title ILIKE $q ESCAPE '\\'"
                 " OR company ILIKE $q ESCAPE '\\'"
                 " OR coalesce(raw->>'company_domain', '') ILIKE $q ESCAPE '\\'"
                 " OR coalesce(array_to_string(technologies, ' '), '') ILIKE $q ESCAPE '\\')")
    with _lock:
        righe = _conn().execute(f"""
            SELECT raw FROM offerte
             WHERE {dove}
             ORDER BY posted_at DESC NULLS LAST, id DESC
             LIMIT {limite + 1}""", par).fetchall()
    return ([_senza_pii(json.loads(r[0])) for r in righe[:limite]],
            len(righe) > limite, _demo_snapshot_date())


def demo_tecnologie(q: str) -> dict:
    """Demo pubblica anonima: tecnologie e metadati, mai identita' aziendali."""
    dove = [("len(list_filter(technologies, "
             "lambda x: contains(lower(x), lower($q)))) > 0"),
            "company IS NOT NULL"]
    par: dict = {"q": q}
    _escludi_fonti(dove, par)
    with _lock:
        righe = _conn().execute(f"""
            SELECT company, country, industry,
                   list_filter(technologies,
                               lambda x: contains(lower(x), lower($q))) AS tec
              FROM aziende
             WHERE {' AND '.join(dove)}
             ORDER BY employees DESC NULLS LAST, company
             LIMIT 24""", par).fetchall()
    visti: set[str] = set()
    out = []
    for c, paese, settore, tec in righe:
        if c.lower() in visti or re.fullmatch(r"Q\d+", c):
            continue
        visti.add(c.lower())
        out.append({"country": paese, "industry": settore,
                    "technologies": list(tec)[:5]})
        if len(out) == 2:
            break
    return {"esempi": out, "altre": len(righe) > len(out)}


def demo_stats() -> dict:
    """I contatori della vetrina, da UNA fonte sola: il manifest dell'export.

    08/10/2026 — prima il payload mescolava la cache del cruscotto
    (ogni 4 minuti: offerte, aziende, paesi) con l'export del giorno
    (piattaforme, nuove, copertura), e i campi mancanti lasciavano in
    pagina i numeri embedded: stesso sito, due indici. Ora tutti i
    contatori vengono dal blocco `vetrina` del manifest, scritto dalle
    fasi dell'export nello stesso mattino: la pagina racconta sempre
    un solo indice, e si muove tutta insieme una volta al giorno.
    Il vecchio giro (cruscotto, poi DuckDB) resta come ripiego."""
    try:
        import json as _json
        with open("/opt/nivult/exports/manifest-ultimo.json") as f:
            m = _json.load(f)
        v = m.get("vetrina") or {}
        aziende_manifest = v.get("aziende") or m.get("companies_rows")
        if v.get("offerte") and aziende_manifest and v.get("paesi"):
            nuove = v.get("nuove_24h")
            chiuse_oggi = v.get("chiuse_24h")
            cambiamenti = (None if nuove is None or chiuse_oggi is None
                           else nuove + chiuse_oggi)
            return {"jobs": v["offerte"], "companies": aziende_manifest,
                    "countries": v["paesi"],
                    "platforms": v.get("piattaforme"),
                    "new_24h": nuove,
                    "changes_24h": cambiamenti,
                    "closed_total": v.get("chiuse_storico"),
                    "coverage": m.get("coverage") or {},
                    "company_coverage": m.get("coverage_aziende") or {},
                    "export_date": m.get("date"),
                    "jobs_rows": m.get("rows"),
                    "companies_rows": m.get("companies_rows")}
    except (OSError, ValueError, TypeError, json.JSONDecodeError, duckdb.Error) as exc:
        log.debug("demo stats fallback: %s", exc)
    try:
        import json as _json
        with open("/opt/nivult/cruscotto-cache.json") as cache_file:
            d = _json.load(cache_file)
        sal = d.get("v", {}).get("salute", {})
        if sal.get("offerte_attive") and time.time() - d["t"] < 900:
            nuove = None
            with _lock:
                nuove = _conn().execute(
                    "SELECT count(*) FROM flusso WHERE event = 'new' "
                    "AND t >= now() - INTERVAL '1 day'").fetchone()[0]
                cambiamenti = _conn().execute(
                    "SELECT count(*) FROM flusso "
                    "WHERE t >= now() - INTERVAL '1 day'").fetchone()[0]
                piattaforme = _conn().execute(
                    "SELECT count(DISTINCT ats) FROM offerte").fetchone()[0]
                righe_cop = _conn().execute(
                    "SELECT chiave, valore FROM copertura").fetchall()
            cop = {k: v for k, v in righe_cop if not k.startswith("az:")}
            cop_az = {k[3:]: v for k, v in righe_cop if k.startswith("az:")}
            export_meta = _meta()
            return {"jobs": sal["offerte_attive"],
                    "companies": sal.get("aziende_con_offerte"),
                    "countries": sal.get("paesi"),
                    "platforms": piattaforme,
                    "new_24h": nuove,
                    "changes_24h": cambiamenti,
                    "closed_total": (d.get("v", {}).get("magazzino", {})
                                     .get("storico_chiuse")),
                    "coverage": cop,
                    "company_coverage": cop_az,
                    "export_date": export_meta.get("data_export"),
                    "jobs_rows": export_meta.get("offerte"),
                    "companies_rows": export_meta.get("aziende")}
    except (OSError, ValueError, TypeError, json.JSONDecodeError, duckdb.Error) as exc:
        log.debug("demo stats fallback: %s", exc)
    with _lock:
        offerte = _conn().execute("SELECT count(*) FROM offerte").fetchone()[0]
        aziende = _conn().execute("SELECT count(*) FROM aziende").fetchone()[0]
        paesi = _conn().execute(
            "SELECT count(DISTINCT country) FROM offerte").fetchone()[0]
        piattaforme = _conn().execute(
            "SELECT count(DISTINCT ats) FROM offerte").fetchone()[0]
        nuove = _conn().execute(
            "SELECT count(*) FROM flusso WHERE event = 'new' "
            "AND t >= now() - INTERVAL '1 day'").fetchone()[0]
        cambiamenti = _conn().execute(
            "SELECT count(*) FROM flusso "
            "WHERE t >= now() - INTERVAL '1 day'").fetchone()[0]
        righe_cop = _conn().execute(
            "SELECT chiave, valore FROM copertura").fetchall()
    cop = {k: v for k, v in righe_cop if not k.startswith("az:")}
    cop_az = {k[3:]: v for k, v in righe_cop if k.startswith("az:")}
    export_meta = _meta()
    return {"jobs": offerte, "companies": aziende,
            "countries": paesi, "platforms": piattaforme,
            "new_24h": nuove, "changes_24h": cambiamenti,
            "closed_total": None,
            "coverage": cop,
            "company_coverage": cop_az,
            "export_date": export_meta.get("data_export"),
            "jobs_rows": export_meta.get("offerte"),
            "companies_rows": export_meta.get("aziende")}


def _inizio_retention_delta() -> dt.datetime | None:
    meta = _meta()
    inizio = meta.get("flusso_dal")
    if inizio:
        return _timestamp_utc(inizio)
    generato = meta.get("generato_at")
    if not generato:
        return None
    giorni = int(meta.get("flusso_giorni", 7))
    return (_timestamp_utc(generato) - dt.timedelta(days=giorni)).replace(
        hour=0, minute=0, second=0, microsecond=0)


def cambiamenti(da: str, cursore: str | None,
                limite: int) -> tuple[list[dict], str | None]:
    limite = _limite(limite)
    dove = ["TRUE"]
    par: dict = {}
    if da:
        richiesto = _timestamp_utc(da)
        inizio = _inizio_retention_delta()
        if inizio is not None and richiesto < inizio:
            raise DeltaRetentionError(richiesto.isoformat(), inizio.isoformat())
        dove.append("t >= CAST($da AS TIMESTAMP)")
        par["da"] = _norm_ts(da)
    if cursore:
        t, cid = _leggi_cursore(cursore)
        dove.append("(t > CAST($ct AS TIMESTAMP)"
                    " OR (t = CAST($ct AS TIMESTAMP) AND id > $cid))")
        par.update(ct=_norm_ts(t), cid=cid)
    # Filtrare raw->>'ats' in SQL costringe DuckDB a parsare il JSON di
    # vettori interi (2048 righe, ~4x piu' lento sul delta). Qui la scansione
    # keyset resta su (t, id) e le fonti escluse si scartano sul JSON gia'
    # deserializzato, fermandosi appena si ha la pagina (piu' il controllo).
    batch = limite + 1
    tenute: list[tuple[dict, object, str]] = []
    prossimo = None
    with _lock:
        while len(tenute) <= limite:
            righe = _conn().execute(
                f"SELECT raw, t, id FROM flusso WHERE {' AND '.join(dove)} "
                f"ORDER BY t, id LIMIT {batch}", par).fetchall()
            if not righe:
                break
            for raw, t, cid in righe:
                par["ct"], par["cid"] = t, cid
                rec = json.loads(raw)
                if (isinstance(rec, dict)
                        and rec.get("ats") in PIATTAFORME_ESCLUSE_PUBBLICO):
                    continue
                tenute.append((_senza_pii(rec), t, cid))
                if len(tenute) > limite:
                    break
            if len(righe) < batch:
                break
    if len(tenute) > limite:
        tenute = tenute[:limite]
        prossimo = _cursore([_iso(tenute[-1][1]), tenute[-1][2]])
    return [r for r, _, _ in tenute], prossimo


def _copertura(tabella: str = "copertura", cursor=None) -> dict:
    if cursor is None:
        with _lock:
            righe = _conn().execute(f"SELECT chiave, valore FROM {tabella}").fetchall()
    else:
        righe = cursor.execute(f"SELECT chiave, valore FROM {tabella}").fetchall()
    out = {k: v for k, v in righe
           if not k.startswith("az:") and k not in {"contact_email", "recruiter"}}
    az = {k[3:]: v for k, v in righe if k.startswith("az:")}
    if az:
        out["companies"] = az
    return out


def copertura() -> dict:
    """I fill-rate dichiarati dal manifest dell'export.

    Forma: {campo: pct} per le offerte, piu' la chiave "companies" col
    fill-rate dei campi azienda. Le percentuali delle offerte arrivano sempre
    da `copertura` (in shadow/legacy `offerte` e' la stessa tabella); in
    modalita' shadow `companies` arriva da `copertura_shadow`, con ripiego su
    `copertura` se lo shadow non e' stato costruito. Prima leggeva tutto da
    `copertura_shadow`, dove il builder scriveva solo chiavi `az:*`, e le
    percentuali delle offerte sparivano da /v1/coverage. I campi PII recruiter
    non sono esposti, nemmeno leggendo un DuckDB generato prima della loro
    rimozione. Chiave "third_party_attributions": licenze delle fonti aperte
    di terzi presenti nell'export (voce PDL solo se l'export dichiara campi
    di provenienza PDL, licenza CC BY 4.0)."""
    mode = company_source()
    out = _copertura()
    if mode == "shadow":
        shadow = _copertura(_shadow_table("copertura_shadow"))
        if "companies" in shadow:
            out["companies"] = shadow["companies"]
    elif mode == "compare":
        _compare_shadow(
            "coverage_companies", out.get("companies"),
            lambda cursor: _copertura(
                _shadow_table("copertura_shadow", cursor), cursor).get("companies"))
    # le attribuzioni delle fonti aperte di terzi viaggiano nella tabella
    # meta (scritta da aggiorna.py dal manifest dell'export): CAMPO NUOVO
    # dell'endpoint — si aggiunge ai fill-rate, le chiavi esistenti restano
    try:
        raw = _meta().get("third_party_attributions")
    except Exception:                            # noqa: BLE001
        raw = None
    if raw:
        try:
            out["third_party_attributions"] = json.loads(raw)
        except (TypeError, ValueError):
            log.warning("third_party_attributions non e' JSON valido: %r", raw)
    return out


def stato_export() -> dict:
    """Lo stato dell'export, nella forma servita dal router.

    Regola dell'API: le chiavi grezze di meta restano TUTTE (stato,
    data_export, offerte, aziende, flusso, flusso_giorni, flusso_dal,
    generato_at — le consuma il cruscotto interno) e ACCANTO la vista HTTP documentata
    (data, righe, file): i campi si aggiungono, non si rinominano mai.
    """
    meta = _meta()
    out = dict(meta)
    out["data"] = meta.get("data_export")
    out["righe"] = {"offerte": meta.get("offerte"),
                    "aziende": meta.get("aziende"),
                    "flusso": meta.get("flusso")}
    out["file"] = {"offerte": meta.get("file_offerte") or None,
                   "aziende": meta.get("file_aziende") or None}
    return out


def _meta() -> dict:
    """La tabella meta come dict; i conteggi tornano numeri, non stringhe."""
    with _lock:
        righe = _conn().execute("SELECT chiave, valore FROM meta").fetchall()
    out: dict = {}
    for k, v in righe:
        try:
            out[k] = int(v)
        except (TypeError, ValueError):
            out[k] = v
    return out
