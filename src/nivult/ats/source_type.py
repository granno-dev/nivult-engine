from __future__ import annotations

from . import enums
from .backfill import attendi
from .company_names import sql_nome_valido
from .riscoperta import _ATS_HOST

SOURCE_TYPES = enums.SOURCE_TYPES

PUBLIC_BOARD_PLATFORMS = frozenset({
    "francetravail", "bundesanstellung", "arbetsformedlingen", "eures",
    "nav", "mycareersfuture", "epraca", "nva",
})
STAFFING_PLATFORMS = frozenset({"agenzie"})
STAFFING_JSONLD = frozenset({"randstad.de", "actief.be"})

_NOME_VALIDO_COLONNE = tuple(
    sql_nome_valido(col, "j.platform_id", "j.slug") + f" THEN NULLIF(btrim({col}), '') END"
    for col in (
        "co.company_name",
        "j.raw->'company'->>'name'",
        "j.raw->'hiringOrganization'->>'name'",
        "j.raw->'_jobposting'->'hiringOrganization'->>'name'",
        "j.raw->'employer'->>'name'",
        "j.raw->'entreprise'->>'nom'",
        "j.raw->>'firma'",
        "j.raw->>'company_name'",
        "j.raw->>'Company_Name'",
    )
)
COMPANY_SQL = (
    "CASE WHEN co.source_type = 'aggregator'\n"
    "    THEN CASE WHEN " + _NOME_VALIDO_COLONNE[1] + "\n"
    "    ELSE COALESCE(CASE WHEN " + ",\n                  CASE WHEN ".join(_NOME_VALIDO_COLONNE) + ") END"
)
SOURCE_TYPE_SQL = """COALESCE(co.source_type, CASE
    WHEN j.platform_id IN ('francetravail','bundesanstellung','arbetsformedlingen',
                           'eures','nav','mycareersfuture','epraca','nva')
        THEN 'public_board'
    WHEN j.platform_id = 'agenzie' THEN 'staffing'
    ELSE 'direct' END)"""


def da_blocklist(dominio: str) -> bool:
    from nivult.ingestion.urls import JOB_BOARD_DOMAINS

    from .radar_indeed import BACHECHE

    d = dominio.lower().strip().removeprefix("www.")
    if _ATS_HOST.search(d):
        return True
    return any(d == b or d.endswith("." + b) for b in BACHECHE | JOB_BOARD_DOMAINS)


def classifica(platform_id: str, slug: str, *, offerte: int = 0, nomi: int = 0,
               sameas_esterni: int = 0, offerte_sameas_esterno: int = 0) -> str:
    if platform_id in PUBLIC_BOARD_PLATFORMS:
        return "public_board"
    if platform_id in STAFFING_PLATFORMS:
        return "staffing"
    if platform_id != "jsonld":
        return "direct"
    if slug in STAFFING_JSONLD:
        return "staffing"
    if da_blocklist(slug):
        return "aggregator"
    if nomi >= 5 or (offerte >= 500 and nomi == 0):
        return "aggregator"
    if sameas_esterni >= 2 and offerte_sameas_esterno >= 5:
        return "aggregator"
    return "direct"


def _batch(conn, righe: list[tuple[str, str, str]]) -> None:
    if not righe:
        return
    attendi(conn)
    parametri = [(tipo, platform_id, slug, tipo) for tipo, platform_id, slug in righe]
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "UPDATE ats_companies SET source_type=%s "
            "WHERE platform_id=%s AND slug=%s AND source_type IS DISTINCT FROM %s",
            parametri)


def classifica_base(conn) -> dict[str, int]:
    stats = {"direct": 0, "public_board": 0, "staffing": 0, "aggregator": 0}
    righe = conn.execute(
        "SELECT platform_id,slug FROM ats_companies "
        "ORDER BY platform_id,slug").fetchall()
    correnti: list[tuple[str, str, str]] = []
    for platform_id, slug in righe:
        tipo = classifica(platform_id, slug)
        stats[tipo] += 1
        correnti.append((tipo, platform_id, slug))
        if len(correnti) >= 200:
            _batch(conn, correnti)
            correnti = []
    _batch(conn, correnti)
    return stats


def classifica_pubblici(conn) -> int:
    righe = conn.execute(
        "SELECT j.platform_id,j.slug FROM ats_jobs j "
        "LEFT JOIN ats_companies co ON co.platform_id=j.platform_id AND co.slug=j.slug "
        "WHERE j.platform_id = ANY(%s) AND co.slug IS NULL "
        "GROUP BY j.platform_id,j.slug ORDER BY j.platform_id,j.slug",
        (sorted(PUBLIC_BOARD_PLATFORMS),)).fetchall()
    inseriti = 0
    for inizio in range(0, len(righe), 200):
        batch = righe[inizio:inizio + 200]
        attendi(conn)
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO ats_companies(platform_id,slug,company_name,source_type,"
                "discovered_from) VALUES (%s,%s,NULL,'public_board','source_type') "
                "ON CONFLICT (platform_id,slug) DO NOTHING", batch)
            inseriti += cur.rowcount
    return inseriti


def classifica_staffing(conn) -> int:
    righe = conn.execute(
        "SELECT j.platform_id,j.slug FROM ats_jobs j "
        "LEFT JOIN ats_companies co ON co.platform_id=j.platform_id AND co.slug=j.slug "
        "WHERE j.platform_id = ANY(%s) AND co.slug IS NULL "
        "GROUP BY j.platform_id,j.slug ORDER BY j.platform_id,j.slug",
        (sorted(STAFFING_PLATFORMS),)).fetchall()
    inseriti = 0
    for inizio in range(0, len(righe), 200):
        batch = righe[inizio:inizio + 200]
        attendi(conn)
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO ats_companies(platform_id,slug,company_name,source_type,"
                "discovered_from) VALUES (%s,%s,NULL,'staffing','source_type') "
                "ON CONFLICT (platform_id,slug) DO NOTHING", batch)
            inseriti += cur.rowcount
    return inseriti


_STATS_SQL = r"""
WITH base AS (
    SELECT j.slug,
           NULLIF(btrim(COALESCE(j.raw->'company'->>'name',
                                 j.raw->'hiringOrganization'->>'name')), '') AS nome,
           lower(regexp_replace(COALESCE(
               substring(COALESCE(j.raw->'hiringOrganization'->>'sameAs',
                                  j.raw->'hiringOrganization'->'sameAs'->>0)
                         from 'https?://([^/]+)'), ''), '^www\.', '')) AS host
      FROM ats_jobs j
      JOIN ats_companies co ON co.platform_id=j.platform_id AND co.slug=j.slug
     WHERE j.platform_id='jsonld' AND co.source_type IN ('direct','aggregator')
       AND (%s::boolean IS FALSE OR co.last_fetch_at >= now() - interval '2 days')
), estesi AS (
    SELECT slug,nome,host,
           CASE WHEN host IS NOT NULL AND host <> '' AND host <> slug
                     AND host NOT LIKE '%%.' || slug THEN host END AS esterno
      FROM base
)
SELECT slug,count(*)::bigint AS offerte,
       count(DISTINCT nome)::bigint AS nomi,
       count(DISTINCT esterno)::bigint AS sameas_esterni,
       count(esterno)::bigint AS offerte_sameas_esterno
  FROM estesi GROUP BY slug ORDER BY slug
"""


def classifica_cardinalita(conn, solo_recenti: bool = False) -> dict[str, int]:
    conn.execute("SET statement_timeout = '30min'")
    righe = conn.execute(_STATS_SQL, (solo_recenti,)).fetchall()
    stats = {"aggregator": 0, "direct": 0}
    correnti: list[tuple[str, str, str]] = []
    for slug, offerte, nomi, esterni, offerte_esterno in righe:
        tipo = classifica("jsonld", slug, offerte=offerte, nomi=nomi,
                          sameas_esterni=esterni,
                          offerte_sameas_esterno=offerte_esterno)
        stats[tipo] += 1
        correnti.append((tipo, "jsonld", slug))
        if len(correnti) >= 200:
            _batch(conn, correnti)
            correnti = []
    _batch(conn, correnti)
    return stats
