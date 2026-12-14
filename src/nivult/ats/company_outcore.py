"""Motore shadow out-of-core: claims, Golden e report aggregati in DuckDB."""
from __future__ import annotations

import csv
import gc
import json
import os
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import duckdb
import psycopg

from nivult.domain_guard import normalize_source_host

from .company_claims import (
    NORMALIZATION_VERSION,
    SURVIVORSHIP,
    create_domain_lookup,
    default_verification,
    integra_pdl_merge_nel_build,
    integra_wikidata_merge_nel_build,
    iter_snapshot_rows,
    load_pdl_parquet,
)
from .company_resolution import (
    Subject,
    normalize_lei,
    normalize_registry_key,
    replace_subject_registries,
    resolve_subjects,
    scheda_gleif_bulk,
    subjects_from_ats_rows,
)
from .company_sync import sync_build_csv
from .pdl_gate import CancelloPdl


def _csv(path: str) -> str:
    escaped = path.replace("'", "''")
    return f"read_csv('{escaped}', header=true, all_varchar=true, quote='\"', escape='\"')"


def _create_uuid5(con) -> None:
    con.execute("""
        CREATE TEMP FUNCTION nivult_uuid5(value) AS (
          SELECT substr(h,1,8) || '-' || substr(h,9,4) || '-5' ||
                 substr(h,14,3) || '-' ||
            CASE substr(h,17,1)
              WHEN '0' THEN '8' WHEN '1' THEN '9' WHEN '2' THEN 'a' WHEN '3' THEN 'b'
              WHEN '4' THEN '8' WHEN '5' THEN '9' WHEN '6' THEN 'a' WHEN '7' THEN 'b'
              WHEN '8' THEN '8' WHEN '9' THEN '9' WHEN 'a' THEN 'a' WHEN 'b' THEN 'b'
              WHEN 'c' THEN '8' WHEN 'd' THEN '9' WHEN 'e' THEN 'a' ELSE 'b'
            END || substr(h,18,3) || '-' || substr(h,21,12)
          FROM (SELECT sha1(unhex('6f3f52f481b15e62b9b1924fb72c6370') ||
                              encode(value)) h)
        )
    """)


def _host_matches_targets(host: str | None, targets: set[str]) -> bool:
    if host is None:
        return False
    while True:
        if host in targets:
            return True
        if "." not in host:
            return False
        host = host.split(".", 1)[1]


def _append_linked_domains(con) -> None:
    targets = {
        row[0] for row in con.execute("SELECT domain FROM target_domains").fetchall()
    }
    union_domains = """
        SELECT domain AS raw_domain FROM src_company_domains
        UNION ALL SELECT dominio FROM src_aziende_pdl
        UNION ALL SELECT website FROM src_organizations
        UNION ALL SELECT dominio FROM src_bilanci
    """
    cursor = con.cursor().execute(f"""
        SELECT DISTINCT raw_domain FROM ({union_domains}) AS source
        WHERE raw_domain IS NOT NULL AND trim(raw_domain) <> ''
    """)
    configured_temp = con.execute(
        "SELECT value FROM duckdb_settings() WHERE name='temp_directory'"
    ).fetchone()[0]
    with tempfile.TemporaryDirectory(
        prefix="nivult-linked-domains-", dir=configured_temp or None
    ) as directory:
        path = Path(directory) / "candidates.csv"
        with path.open("w", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(("raw_domain",))
            while True:
                batch = cursor.fetchmany(5000)
                if not batch:
                    break
                for (raw,) in batch:
                    if _host_matches_targets(normalize_source_host(raw), targets):
                        writer.writerow((raw,))
        strong_domains = """
            SELECT s.domain AS raw_domain FROM src_company_domains s
            JOIN lei_norm ln ON ln.raw_lei=s.lei
            WHERE ln.lei IN (SELECT lei FROM target_leis)
            UNION ALL
            SELECT website AS raw_domain FROM src_aziende_registro
            WHERE company_id IN (SELECT company_id FROM src_ats_companies)
            UNION ALL
            SELECT s.dominio AS raw_domain FROM src_bilanci s
            JOIN lei_norm ln ON ln.raw_lei=s.lei
            WHERE ln.lei IN (SELECT lei FROM target_leis)
        """
        candidates = f"""
            SELECT raw_domain FROM read_csv(
              '{str(path).replace("'", "''")}', header=true, all_varchar=true,
              quote='"', escape='"'
            )
            UNION ALL {strong_domains}
        """
        create_domain_lookup(con, f"""
            SELECT raw_domain FROM ({candidates}) AS candidates
            WHERE NOT EXISTS (
              SELECT 1 FROM domain_lookup existing
              WHERE existing.raw_domain=candidates.raw_domain
            )
        """, table="linked_domain_lookup")
    con.execute("INSERT INTO domain_lookup SELECT * FROM linked_domain_lookup")
    con.execute("DROP TABLE linked_domain_lookup")


def _create_lookups(con, scope: str) -> None:
    ats_domains = """
        SELECT COALESCE(site_domain, logo_domain) AS raw_domain FROM src_ats_companies
    """
    if scope == "ats-linked":
        create_domain_lookup(con, ats_domains)
    else:
        union_domains = f"""
            {ats_domains}
            UNION ALL SELECT domain FROM src_company_domains
            UNION ALL SELECT dominio FROM src_aziende_pdl
            UNION ALL SELECT website FROM src_aziende_registro
            UNION ALL SELECT website FROM src_organizations
            UNION ALL SELECT dominio FROM src_bilanci
        """
        create_domain_lookup(con, union_domains)
    con.create_function(
        "nivult_lei_valid", normalize_lei, parameters=["VARCHAR"],
        return_type=str, null_handling="SPECIAL",
    )
    con.execute("""
        CREATE TABLE lei_norm AS
        SELECT DISTINCT raw_lei, nivult_lei_valid(raw_lei) AS lei
          FROM (
            SELECT lei AS raw_lei FROM src_ats_companies
            UNION ALL SELECT lei FROM src_company_domains
            UNION ALL SELECT registro_id FROM src_aziende_registro
            UNION ALL SELECT lei FROM src_bilanci
          ) AS raw WHERE raw_lei IS NOT NULL
    """)
    con.execute("""
        CREATE TABLE target_domains AS
        SELECT DISTINCT replace(d.domain_key, 'domain:', '') AS domain
          FROM src_ats_companies a
          JOIN domain_lookup d
            ON d.raw_domain = COALESCE(a.site_domain, a.logo_domain)
         WHERE d.domain_key IS NOT NULL
    """)
    con.execute("""
        CREATE TABLE target_leis AS
        SELECT DISTINCT ln.lei FROM src_ats_companies a
        JOIN lei_norm ln ON ln.raw_lei=a.lei
        WHERE ln.lei IS NOT NULL
    """)
    if scope == "ats-linked":
        _append_linked_domains(con)
    con.create_function(
        "nivult_registry_valid", normalize_registry_key, parameters=["VARCHAR", "VARCHAR"],
        return_type=str, null_handling="SPECIAL",
    )
    con.execute("""
        CREATE TABLE registry_norm AS
        SELECT DISTINCT country AS raw_country, registro_id AS raw_id,
               nivult_registry_valid(country, registro_id) AS registry_key
          FROM src_aziende_registro
         WHERE country IS NOT NULL AND registro_id IS NOT NULL
    """)


def _create_priority_rules(con) -> None:
    con.execute("CREATE TABLE priority_rules (attribute VARCHAR, family VARCHAR, priority INTEGER)")
    rows = [
        (attribute, family, 1000 - index * 10)
        for attribute, families in SURVIVORSHIP.items()
        for index, family in enumerate(families)
    ]
    con.executemany("INSERT INTO priority_rules VALUES (?, ?, ?)", rows)


def _linkedin(expression: str) -> str:
    pattern = (
        "^(?:https?://|//)?(?:[a-z0-9-]+\\.)*linkedin\\.com/company/"
        "([a-z0-9][a-z0-9_-]{0,99})/?(?:[?#].*)?$"
    )
    normalized = f"lower(trim({expression}))"
    return f"""CASE WHEN regexp_matches({normalized}, '{pattern}')
        THEN 'https://www.linkedin.com/company/' || regexp_extract({normalized}, '{pattern}', 1)
        ELSE NULL END"""


def _write_claims(
    con,
    *,
    source: str,
    family: str,
    from_sql: str,
    record_expr: str,
    entity_expr: str,
    observed_expr: str,
    values: list[tuple[str, str]],
    where: str = "TRUE",
    snapshot: str,
    evidence_expr: str | None = None,
) -> None:
    values_sql = ", ".join(
        f"('{attribute}', CAST({expression} AS VARCHAR))" for attribute, expression in values
    )
    verification = (
        "registry_verified" if family in {"registry", "gleif"}
        else default_verification(source)
    )
    source_expr = source if source.startswith(("s.", "'")) else f"'{source}'"
    extra_col = f", {evidence_expr} AS custom_evidence" if evidence_expr else ""
    base_evidence_sql = """CASE
                 WHEN attribute='headcount' THEN json_object('scope',
                   CASE WHEN ? IN ('registry') THEN 'legal_entity'
                        WHEN ? IN ('ats') THEN 'self_declared' ELSE 'group' END)
                 WHEN attribute='founded_date' AND ?='pdl' THEN json_object('precision','year')
                 ELSE json_object() END"""
    evidence_sql = (
        f"json_merge_patch({base_evidence_sql}, custom_evidence)"
        if evidence_expr else base_evidence_sql
    )
    con.execute(f"""
        INSERT INTO company_claims
        WITH expanded AS (
          SELECT {entity_expr} AS entity_key, {source_expr} AS source,
                 CAST({record_expr} AS VARCHAR) AS source_record_id,
                 {observed_expr} AS observed_at, v.attribute, v.raw_value{extra_col}
            FROM {from_sql}
            CROSS JOIN LATERAL (VALUES {values_sql}) AS v(attribute, raw_value)
           WHERE {where}
        ), normalized AS (
          SELECT *, CAST(raw_value AS VARCHAR) AS text_value,
                 CASE WHEN attribute='headcount' THEN try_cast(raw_value AS DOUBLE) END AS number_value,
                 CASE WHEN attribute='founded_date' THEN
                   CASE WHEN regexp_matches(trim(text_value), '^[0-9]{{4}}$')
                        THEN try_cast(text_value || '-01-01' AS DATE)
                        ELSE try_cast(text_value AS DATE) END
                 END AS date_value,
                 CASE WHEN attribute='headcount' THEN 'number'
                      WHEN attribute='founded_date' THEN 'date' ELSE 'text' END AS value_type
            FROM expanded
           WHERE raw_value IS NOT NULL AND trim(text_value) <> ''
        ), encoded AS (
          SELECT *, CASE
            WHEN value_type='number' THEN to_json(number_value)
            WHEN value_type='date' THEN to_json(CAST(date_value AS VARCHAR))
            ELSE to_json(text_value) END AS value_json
            FROM normalized
        ), selected AS (
          SELECT encoded.*,COALESCE(r.priority,0) AS priority
            FROM encoded LEFT JOIN priority_rules r
              ON r.attribute=encoded.attribute AND r.family=?
        )
        SELECT nivult_uuid5(concat_ws(chr(31), 'claim', entity_key, attribute, source,
                                      source_record_id,
                                      sha256(concat('{{"type":',to_json(value_type),',"value":',value_json,'}}'))))
               AS claim_id,
               entity_key, attribute, value_type,
               value_json,
               CASE WHEN value_type='text' THEN text_value END AS value_text,
               number_value AS value_num, date_value AS value_date,
               NULL AS value_bool, source, source_record_id, ? AS source_snapshot,
               'active' AS status, ? AS verification,
               priority,
               0.0 AS confidence, 100 AS completeness,
               try_cast(observed_at AS TIMESTAMP) AS observed_at,
               current_timestamp AS ingested_at, ? AS normalization_version,
               sha256(concat('{{"type":',to_json(value_type),',"value":',value_json,'}}')) AS value_hash,
               {evidence_sql} AS evidence
          FROM selected
    """, [family, snapshot, verification, NORMALIZATION_VERSION, family, family, source])


def _dedupe_batch(con, table: str, key: str, order: str) -> int:
    before = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    con.execute(f"""
        CREATE TABLE {table}_dedup AS
        SELECT * FROM {table}
        QUALIFY row_number() OVER (PARTITION BY {key} ORDER BY {order})=1
    """)
    after = con.execute(f"SELECT count(*) FROM {table}_dedup").fetchone()[0]
    con.execute(f"DROP TABLE {table}")
    con.execute(f"ALTER TABLE {table}_dedup RENAME TO {table}")
    return before - after


def _dedupe_claims(con, log=None) -> int:
    removed = _dedupe_batch(
        con, "company_claims", "entity_key,attribute,source,source_record_id,value_hash",
        """confidence DESC,completeness DESC,observed_at DESC NULLS LAST,
        ingested_at DESC NULLS LAST,priority DESC,verification ASC,
        source_snapshot ASC NULLS LAST,status ASC,CAST(evidence AS VARCHAR) ASC,claim_id ASC""",
    )
    if log:
        log("dedupe", removed)
    return removed


# Join condivisi del ramo "registro" dei claim: li usa il WHERE del ramo e
# il conteggio delle righe escluse.
_REGISTRY_FROM = """
      src_aziende_registro s
      LEFT JOIN domain_lookup d ON d.raw_domain=s.website
      LEFT JOIN registry_norm rn ON rn.raw_country=s.country AND rn.raw_id=s.registro_id
      LEFT JOIN lei_norm ln ON ln.raw_lei=s.registro_id
    """

# Una riga di registro entra nei claim solo se le deriva una chiave di
# entita': registry_key valida, dominio risolto, oppure un registro_id non
# vuoto (ripiego deterministico 'registry-invalid:' || registro_id). Senza
# nessuna delle tre l'entity_key andava NULL — la concatenazione con NULL
# restituisce NULL — e il COPY dei claim su Postgres cadeva su entity_key
# NOT NULL (incidente 09-12/12/2026: scheda borme_openmercantil entrata con
# registro_id NULL e website vuota): la riga si esclude dal ramo e va
# conteggiata, cosi' il buco e' dichiarato invece che silenzioso.
REGISTRY_KEY_DERIVABLE = (
    "(rn.registry_key IS NOT NULL OR d.domain_key IS NOT NULL "
    "OR nullif(trim(s.registro_id),'') IS NOT NULL)"
)

# Circuit breaker sugli scarti di registro (13/12/2026). Oltre la soglia di
# allarme il build PROSEGUE (le righe sono gia' escluse dal ramo) ma il
# report dichiara il buco: la sentinella apre l'incidente sul campo
# `registro_senza_id_allarme`. Oltre quella di stop il registro non e' una
# scheda sporca, e' svuotato (API rotta, formato cambiato in blocco): il
# build NON pubblica e lo shadow precedente resta intatto. Env per tarare.
REGISTRO_SENZA_ID_ALLARME_MIN = int(os.environ.get("NIVULT_REGISTRO_SENZA_ID_ALLARME_MIN", "50"))
REGISTRO_SENZA_ID_ALLARME_PCT = float(os.environ.get("NIVULT_REGISTRO_SENZA_ID_ALLARME_PCT", "1.0"))
REGISTRO_SENZA_ID_STOP_PCT = float(os.environ.get("NIVULT_REGISTRO_SENZA_ID_STOP_PCT", "20.0"))


class ScartiRegistroEccessivi(RuntimeError):
    """Scarti di registro oltre la soglia di stop: il build si ferma PRIMA
    di pubblicare, lo shadow precedente resta intatto (l'incidente lo apre
    la sentinella sullo stato «fermo in errore» del tentativo)."""


def _registry_claim_where(scope: str) -> str:
    if scope == "all":
        return "s.source <> 'gleif'"
    return ("s.source <> 'gleif' "
            "AND s.company_id IN (SELECT company_id FROM src_ats_companies)")


def _registro_senza_id(con, scope: str) -> int:
    """Righe di registro escluse dai claim perche' prive di chiave derivabile
    (no registry_key, no dominio, registro_id NULL o vuoto)."""
    base = _registry_claim_where(scope)
    gleif_base = base.replace("s.source <> 'gleif'", "s.source = 'gleif'")
    return con.execute(f"""
        SELECT count(*) FROM {_REGISTRY_FROM}
         WHERE (({base}) OR ({gleif_base})) AND NOT {REGISTRY_KEY_DERIVABLE}
    """).fetchone()[0]


def _scarti_registro(con, scope: str, senza_id: int) -> dict[str, Any]:
    """Contesto degli scarti: righe candidate totali, percentuale e top 5
    fonti delle righe senza identificativo. Serve al breaker (soglie) e al
    report (campi `registro_candidati` / `registro_senza_id_per_fonte`)."""
    base = _registry_claim_where(scope)
    gleif_base = base.replace("s.source <> 'gleif'", "s.source = 'gleif'")
    filtro = f"(({base}) OR ({gleif_base}))"
    candidati = con.execute(
        f"SELECT count(*) FROM {_REGISTRY_FROM} WHERE {filtro}"
    ).fetchone()[0]
    per_fonte = con.execute(f"""
        SELECT s.source, count(*) AS n
          FROM {_REGISTRY_FROM}
         WHERE {filtro} AND NOT {REGISTRY_KEY_DERIVABLE}
         GROUP BY s.source
         ORDER BY n DESC, s.source
         LIMIT 5
    """).fetchall()
    return {
        "candidati": candidati,
        "senza_id": senza_id,
        "pct": round(100.0 * senza_id / candidati, 2) if candidati else 0.0,
        "per_fonte": {str(fonte): int(n) for fonte, n in per_fonte},
    }


def _verdict_scarti(scarti: dict[str, Any]) -> str:
    """ok: niente nel report. allarme: il build procede e dichiara.
    stop: oltre il 20% delle candidate il build NON pubblica."""
    if scarti["pct"] > REGISTRO_SENZA_ID_STOP_PCT:
        return "stop"
    if scarti["senza_id"] > REGISTRO_SENZA_ID_ALLARME_MIN \
            or scarti["pct"] > REGISTRO_SENZA_ID_ALLARME_PCT:
        return "allarme"
    return "ok"


def _dichiara_scarti(report: dict[str, Any], scarti: dict[str, Any]) -> None:
    """Il report dichiara sempre le candidate; sull'allarme aggiunge il
    campo che la sentinella legge per aprire «scarti registro oltre soglia»
    con il dettaglio per fonte."""
    ingresso = report["input"]
    ingresso["registro_candidati"] = scarti["candidati"]
    if _verdict_scarti(scarti) != "allarme":
        return
    ingresso["registro_senza_id_allarme"] = True
    ingresso["registro_senza_id_per_fonte"] = dict(scarti["per_fonte"])


def _leggi_cancello(con, paths: dict[str, str]) -> CancelloPdl:
    gate_path = paths.get("pdl_match_candidates")
    return CancelloPdl.da_righe(
        list(iter_snapshot_rows(con, gate_path)) if gate_path else [],
        presente=gate_path is not None,
    )


def _assicura_pdl_gate(con, paths: dict[str, str]) -> CancelloPdl:
    """Crea `_pdl_gate_domini` (dominio eTLD+1 -> golden_id) nel DuckDB di
    lavoro, usata dai rami SQL `ats` e `company_domains` per riconoscere e
    staccare gli specchi PDL. Tabella normale (non TEMP) come `domain_lookup`:
    i cursori figli di `con.cursor()` non vedono le TEMP della connessione
    principale. Idempotente."""
    cancello = _leggi_cancello(con, paths)
    con.execute("CREATE TABLE IF NOT EXISTS _pdl_gate_domini (dom_norm VARCHAR PRIMARY KEY, golden_id VARCHAR, dominio_pdl VARCHAR)")
    con.execute("DELETE FROM _pdl_gate_domini")
    if cancello.ammessi:
        con.executemany(
            "INSERT INTO _pdl_gate_domini VALUES (?, ?, ?)",
            [(dom, gid, v.get("dominio_pdl") or dom)
             for (gid, dom), v in sorted(cancello.ammessi.items())],
        )
    colonne_ats = {r[0] for r in con.execute("DESCRIBE src_ats_companies").fetchall()}
    for col in ("country_source", "pdl_linkedin_url"):
        if col not in colonne_ats:
            con.execute(f"ALTER TABLE src_ats_companies ADD COLUMN {col} VARCHAR")
    return cancello


def _create_sources(con, paths: dict[str, str], scope: str, log=None) -> int:
    for name, path in paths.items():
        con.execute(f"CREATE TABLE src_{name} AS SELECT * FROM {_csv(path)}")
    _create_lookups(con, scope)
    _assicura_pdl_gate(con, paths)
    if log:
        log("domains", con.execute("SELECT count(*) FROM domain_lookup").fetchone()[0])
    linked_domain = "d.domain_key IN (SELECT 'domain:' || domain FROM target_domains)"
    linked_lei = "ln.lei IN (SELECT lei FROM target_leis)"
    linked_scope = f"({linked_domain}) OR ({linked_lei})" if scope == "ats-linked" else "TRUE"
    ats_from = """
      src_ats_companies s
      LEFT JOIN domain_lookup d ON d.raw_domain=COALESCE(s.site_domain,s.logo_domain)
      LEFT JOIN lei_norm ln ON ln.raw_lei=s.lei
      LEFT JOIN _pdl_gate_domini pg ON pg.dom_norm = replace(d.domain_key, 'domain:', '')
    """
    ats_linkedin = _linkedin("s.linkedin_url")
    ats_entity = f"""
        COALESCE(
          'lei:' || ln.lei,
          CASE WHEN COALESCE(s.source_type,'direct')='direct' THEN d.domain_key END,
          'linkedin:' || regexp_extract({ats_linkedin}, '/company/([^/]+)$', 1),
          'tenant:' || s.platform_id || ':' || s.slug
        )
    """
    ats_values = [
        ("primary_domain", "replace(d.domain_key,'domain:','')"),
        ("trade_name", "s.company_name"),
        ("hq_country", (
            "CASE WHEN lower(trim(COALESCE(s.country_source,''))) = 'pdl (free dataset)' "
            "THEN NULL ELSE s.country END"
        )),
        ("lei", "ln.lei"),
        ("linkedin_url", _linkedin(
            "CASE WHEN s.pdl_linkedin_url IS NOT NULL AND s.linkedin_url = s.pdl_linkedin_url "
            "THEN NULL ELSE s.linkedin_url END")),
        ("logo_url", "s.logo_url"),
    ]
    _write_claims(con, source="ats", family="ats", from_sql=ats_from,
                  record_expr="s.company_id", entity_expr=ats_entity,
                  observed_expr="s.observed_at", values=ats_values, snapshot="postgres:ats_companies")
    _write_claims(con, source="pdl", family="pdl", from_sql=ats_from,
                  record_expr="'ats-mirror:' || s.company_id", entity_expr=ats_entity,
                  observed_expr="s.observed_at", values=[("hq_country", "s.country")],
                  where=(
                      "pg.dom_norm IS NOT NULL "
                      # il ripiego vale SOLO per il Golden della coppia accettata:
                      # il tenant deve risolvere sull'entita' del dominio (o sul
                      # LEI), mai su una piattaforma che condivide il dominio
                      # (caso mirmigki.com/pinoyseo.ph/generalist.world/
                      # caregiverjobsvictoria.ca, 14/12/2026)
                      "AND (ln.lei IS NOT NULL "
                      "     OR (COALESCE(s.source_type,'direct')='direct' "
                      "         AND d.domain_key IS NOT NULL)) "
                      "AND lower(trim(COALESCE(s.country_source,''))) = 'pdl (free dataset)' "
                      "AND NOT EXISTS (SELECT 1 FROM src_aziende_pdl p "
                      "                WHERE p.dominio = pg.dominio_pdl "
                      "                AND p.paese IS NOT NULL AND trim(p.paese) <> '')"
                  ),
                  snapshot="postgres:ats_companies",
                  evidence_expr=(
                      "json_object('merge', 'pdl:merge', 'specchio_di', 'ats', "
                      "'dominio', pg.dom_norm, "
                      "'fonte', 'People Data Labs, Free Company Dataset, CC BY 4.0', "
                      "'country_source', s.country_source)"
                  ))
    _write_claims(con, source="site", family="site", from_sql=ats_from,
                  record_expr="s.company_id", entity_expr=ats_entity,
                  observed_expr="s.observed_at", values=[
                      ("industry", "s.industry_site"),
                      ("headcount", "s.employees_site"),
                      ("description", "s.site_description"),
                  ], snapshot="postgres:ats_companies")
    domain_from = """
      src_company_domains s
      LEFT JOIN domain_lookup d ON d.raw_domain=s.domain
      LEFT JOIN lei_norm ln ON ln.raw_lei=s.lei
      LEFT JOIN _pdl_gate_domini pg ON pg.dom_norm = replace(d.domain_key, 'domain:', '')
      LEFT JOIN (
        SELECT dl.domain_key, p.*
          FROM src_aziende_pdl p JOIN domain_lookup dl ON dl.raw_domain = p.dominio
      ) p ON p.domain_key = d.domain_key
    """
    _write_claims(con, source="company_domains", family="company_domains",
                  from_sql=domain_from, record_expr="s.domain_id",
                  entity_expr="COALESCE('lei:' || ln.lei, d.domain_key, 'company-domain:' || s.domain_id)",
                  observed_expr="COALESCE(s.checked_at,s.created_at)", values=[
                      ("primary_domain", "replace(d.domain_key,'domain:','')"),
                      ("trade_name", (
                          "CASE WHEN p.nome IS NOT NULL AND s.company_name IS NOT NULL "
                          "AND lower(trim(s.company_name)) = lower(trim(p.nome)) "
                          "THEN NULL ELSE s.company_name END"
                      )),
                      ("hq_country", (
                          # specchio paese: si sopprime SOLO quando la coppia PDL
                          # e' accettata (il paese arriva dal claim 'pdl'), mai
                          # per una scheda scartata — altrimenti si perde un
                          # paese vero di company_domains (certificati/
                          # indeed_radar/wikidata: bristol.ac.uk, afflelou.com)
                          "CASE WHEN p.paese IS NOT NULL AND s.country IS NOT NULL "
                          "AND upper(trim(s.country)) = upper(trim(p.paese)) "
                          "AND pg.dom_norm IS NOT NULL "
                          "THEN NULL ELSE s.country END"
                      )),
                      ("lei", "ln.lei"),
                  ], where=linked_scope, snapshot="postgres:company_domains")

    wiki_from = "src_organizations s LEFT JOIN domain_lookup d ON d.raw_domain=s.website"
    _write_claims(con, source="wikidata", family="wikidata", from_sql=wiki_from,
                  record_expr="s.wikidata_qid",
                  entity_expr="COALESCE(d.domain_key,'wikidata:' || s.wikidata_qid)",
                  observed_expr="s.observed_at", values=[
                      ("wikidata_qid", "CASE WHEN regexp_matches(s.wikidata_qid,'^Q[1-9][0-9]*$') THEN s.wikidata_qid END"),
                      ("primary_domain", "replace(d.domain_key,'domain:','')"),
                      ("trade_name", "s.name"), ("industry", "s.industry"),
                      ("headcount", "s.employees"), ("hq_country", "s.country"),
                      ("founded_date", "NULL"), ("linkedin_url", _linkedin("NULL")),
                      ("logo_url", "s.logo_url"),
                  ], where=linked_domain if scope == "ats-linked" else "TRUE",
                  snapshot="postgres:organizations")

    registry_from = _REGISTRY_FROM
    registry_where = _registry_claim_where(scope)
    _write_claims(con, source="s.source", family="registry", from_sql=registry_from,
                  record_expr="s.source || ':' || s.registro_id || ':' || COALESCE(s.company_id,'-')",
                  entity_expr="COALESCE(rn.registry_key,d.domain_key,'registry-invalid:' || s.registro_id)",
                  observed_expr="s.observed_at", values=[
                      ("registry_key", "replace(rn.registry_key,'registry:','')"),
                      ("primary_domain", "replace(d.domain_key,'domain:','')"),
                      ("legal_name", "s.legal_name"), ("hq_country", "s.country"),
                      ("hq_region", "s.region"), ("hq_city", "s.city"),
                      ("founded_date", "s.founded"),
                  ], where=f"{registry_where} AND {REGISTRY_KEY_DERIVABLE}",
                  snapshot="postgres:aziende_registro")
    gleif_where = registry_where.replace("s.source <> 'gleif'", "s.source = 'gleif'")
    _write_claims(con, source="'gleif'", family="gleif", from_sql=registry_from,
                  record_expr="s.registro_id || ':' || COALESCE(s.company_id,'-')",
                  entity_expr="COALESCE('lei:' || ln.lei,d.domain_key,'gleif:' || s.registro_id)",
                  observed_expr="s.observed_at", values=[
                      ("lei", "ln.lei"), ("primary_domain", "replace(d.domain_key,'domain:','')"),
                      ("legal_name", "s.legal_name"), ("hq_country", "s.country"),
                      ("hq_region", "s.region"), ("hq_city", "s.city"),
                      ("founded_date", "s.founded"),
                  ], where=f"{gleif_where} AND {REGISTRY_KEY_DERIVABLE}",
                  snapshot="postgres:gleif")
    registro_senza_id = _registro_senza_id(con, scope)
    if log:
        log("registro_senza_id", registro_senza_id)
    bilanci_from = """
      src_bilanci s LEFT JOIN domain_lookup d ON d.raw_domain=s.dominio
      LEFT JOIN lei_norm ln ON ln.raw_lei=s.lei
    """
    _write_claims(con, source="esef", family="esef", from_sql=bilanci_from,
                  record_expr="COALESCE(s.fxo_id,s.lei,'') || ':' || COALESCE(s.periodo_fine,'-') || ':' || COALESCE(s.fonte,'-')",
                  entity_expr="COALESCE('lei:' || ln.lei,d.domain_key,'esef:' || s.fxo_id)",
                  observed_expr="s.observed_at", values=[
                      ("lei", "ln.lei"), ("primary_domain", "replace(d.domain_key,'domain:','')"),
                      ("legal_name", "s.nome"), ("hq_country", "s.paese"),
                      ("headcount", "s.dipendenti"),
                  ], where=linked_scope, snapshot="postgres:bilanci")
    if log:
        log("claims", con.execute("SELECT count(*) FROM company_claims").fetchone()[0])
    return registro_senza_id


def _create_parquet_claims(con, path: str, scope: str, cancello: CancelloPdl) -> None:
    load_pdl_parquet(
        con, path, snapshot=path, output_table="company_claims",
        create_output=False, cancello=cancello,
    )


def _rows(con, sql: str, batch_size: int = 5000):
    cursor = con.cursor().execute(sql)
    names = [item[0] for item in cursor.description]
    while True:
        batch = cursor.fetchmany(batch_size)
        if not batch:
            break
        for row in batch:
            yield dict(zip(names, row, strict=True))


def _resolution(con, scope: str):
    conflict_rows = []
    if con.execute("SELECT EXISTS(SELECT 1 FROM lei_norm WHERE lei IS NOT NULL)").fetchone()[0]:
        conflict_rows = con.execute("""
            WITH raw_domains AS (
              SELECT COALESCE(site_domain,logo_domain) AS raw_domain,lei AS raw_lei
                FROM src_ats_companies
              UNION ALL SELECT domain,lei FROM src_company_domains
              UNION ALL SELECT website,registro_id FROM src_aziende_registro
              UNION ALL SELECT dominio,lei FROM src_bilanci
              UNION ALL SELECT dominio,NULL FROM src_aziende_pdl
              UNION ALL SELECT website,NULL FROM src_organizations
            ), normalized AS (
              SELECT r.raw_domain,d.domain_key,ln.lei
                FROM raw_domains r
                JOIN domain_lookup d ON d.raw_domain=r.raw_domain
                LEFT JOIN lei_norm ln ON ln.raw_lei=r.raw_lei
               WHERE d.domain_key IS NOT NULL
            ), conflicts AS (
              SELECT domain_key FROM normalized
               WHERE lei IS NOT NULL GROUP BY domain_key
              HAVING count(DISTINCT lei) > 1
            )
            SELECT raw_domain,domain_key,lei FROM normalized
            WHERE domain_key IN (SELECT domain_key FROM conflicts)
        """).fetchall()
    raw_to_domain = {}
    domain_leis = defaultdict(set)
    for raw, key, lei in conflict_rows:
        raw_to_domain[raw] = key
        raw_to_domain[key.removeprefix("domain:")] = key
        if lei:
            domain_leis[key].add(lei)

    def contextualize(subject, subject_registries=None):
        key = raw_to_domain.get(subject.domain)
        leis = tuple(sorted(domain_leis.get(key, ()))) if key else ()
        return replace_subject_registries(
            subject,
            subject.registries if subject_registries is None else subject_registries,
            leis,
        )

    registries = defaultdict(list)
    for row in _rows(con, "SELECT company_id,country,registro_id,source,evidence "
                          "FROM src_aziende_registro"):
        if row["company_id"] and row["country"] and row["registro_id"]:
            # la scheda gleif:bulk ha registro_id = LEI: chiave forte 'lei:'
            # sola, mai 'registry:<cc>:<id>' (scheda_gleif_bulk)
            if scheda_gleif_bulk(row["source"], row.get("evidence")):
                continue
            registries[str(row["company_id"])].append((row["country"], row["registro_id"]))
    subjects = []
    for row in _rows(con, """
        SELECT a.*, d.domain_key AS _domain_key
          FROM src_ats_companies a LEFT JOIN domain_lookup d
            ON d.raw_domain=COALESCE(a.site_domain,a.logo_domain)
    """):
        if row.get("_domain_key"):
            row["site_domain"] = row["_domain_key"].removeprefix("domain:")
        subject = subjects_from_ats_rows([row])[0]
        subjects.append(contextualize(
            subject, registries.get(str(row["company_id"]), [])
        ))
    domain_sql = "SELECT * FROM src_company_domains"
    if scope == "ats-linked":
        domain_sql = """
          SELECT s.* FROM src_company_domains s
          LEFT JOIN domain_lookup d ON d.raw_domain=s.domain
          LEFT JOIN lei_norm ln ON ln.raw_lei=s.lei
          WHERE d.domain_key IN (SELECT 'domain:' || domain FROM target_domains)
             OR ln.lei IN (SELECT lei FROM target_leis)
        """
    for row in _rows(con, domain_sql):
        subjects.append(contextualize(Subject(
            subject_key=f"company-domain:{row['domain_id']}", domain=row["domain"],
            lei=row.get("lei"), member_key=f"domain_record:{row['domain_id']}",
            domain_id=str(row["domain_id"]), evidence={"source": row.get("source")},
        )))
    registry_sql = "SELECT * FROM src_aziende_registro"
    if scope == "ats-linked":
        registry_sql += " WHERE company_id IN (SELECT company_id FROM src_ats_companies)"
    for row in _rows(con, registry_sql):
        source = str(row["source"])
        record = str(row["registro_id"])
        key = f"{source}:{row.get('country')}:{record}"
        subject_registries = ((str(row["country"]), record),) if row.get("country") else ()
        if scheda_gleif_bulk(source, row.get("evidence")):
            subject_registries = ()
        subjects.append(contextualize(Subject(
            subject_key=f"registry:{key}", domain=row.get("website"),
            lei=record if source == "gleif" else None,
            registries=subject_registries, member_key=f"registry:{key}",
        )))
    bilanci_sql = "SELECT s.* FROM src_bilanci s"
    if scope == "ats-linked":
        bilanci_sql += """
          LEFT JOIN domain_lookup d ON d.raw_domain=s.dominio
          LEFT JOIN lei_norm ln ON ln.raw_lei=s.lei
          WHERE d.domain_key IN (SELECT 'domain:' || domain FROM target_domains)
             OR ln.lei IN (SELECT lei FROM target_leis)
        """
    for row in _rows(con, bilanci_sql):
        key = f"{row['lei']}:{row['periodo_fine']}:{row['fonte']}"
        subjects.append(contextualize(Subject(
            subject_key=f"esef:{key}", domain=row.get("dominio"),
            lei=row.get("lei"), member_key=f"esef:{key}",
        )))
    if scope == "all":
        for row in _rows(con, "SELECT * FROM src_organizations"):
            qid = str(row["wikidata_qid"])
            subjects.append(contextualize(Subject(
                subject_key=f"wikidata:{qid}", domain=row.get("website"),
                wikidata_qid=qid, member_key=f"wikidata:{qid}",
            )))
        pdl_tables = ["src_aziende_pdl"]
        if con.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE table_name='src_pdl_parquet'"
        ).fetchone()[0]:
            pdl_tables.append("src_pdl_parquet")
        gate_rel = (
            "(SELECT dom_norm FROM _pdl_gate_domini)"
            if con.execute(
                "SELECT count(*) FROM duckdb_tables() WHERE table_name='_pdl_gate_domini'"
            ).fetchone()[0]
            else "(SELECT NULL::VARCHAR AS dom_norm WHERE false)"
        )
        for table in pdl_tables:
            for row in _rows(
                con, f"SELECT * FROM {table} WHERE dominio IN {gate_rel}"
            ):
                record = str(row["id"])
                subjects.append(contextualize(Subject(
                    subject_key=f"pdl:{record}", domain=row.get("dominio"),
                    linkedin=row.get("linkedin_url"), member_key=f"pdl:{record}",
                )))
    return resolve_subjects(subjects)


def _insert_batches(con, sql: str, rows, batch_size: int = 5000) -> None:
    table = sql.split(" INTO ", 1)[1].split()[0]
    temp_dir = Path(con.execute(
        "SELECT current_setting('temp_directory')"
    ).fetchone()[0])
    path = temp_dir / f"resolution-{table}.csv"
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerows(
            tuple("\\N" if value is None else value for value in row)
            for row in rows
        )
    escaped = str(path).replace("'", "''")
    con.execute(f"""
        INSERT INTO {table}
        SELECT * FROM read_csv(
          '{escaped}', header=false, all_varchar=true,
          quote='"', escape='"', nullstr='\\N'
        )
    """)


def _insert_resolution(con, resolution, extra_entity_keys=None) -> None:
    seen = set()
    duplicates = []
    for entity in resolution.entities:
        if entity.golden_id in seen and entity.golden_id not in duplicates:
            duplicates.append(entity.golden_id)
        seen.add(entity.golden_id)
    if duplicates:
        raise RuntimeError(
            "resolution: golden_id duplicati: " + ", ".join(duplicates[:5])
        )
    con.execute("""
        CREATE TABLE entities (
          golden_id UUID, canonical_key VARCHAR, status VARCHAR, entity_kind VARCHAR
        )
    """)
    _insert_batches(
        con,
        "INSERT INTO entities VALUES (?, ?, ?, ?)",
        ((e.golden_id, e.canonical_key, e.status, e.entity_kind) for e in resolution.entities),
    )
    con.execute("CREATE TABLE entity_map (entity_key VARCHAR, golden_id UUID)")
    _insert_batches(
        con,
        "INSERT INTO entity_map VALUES (?, ?)",
        (
            (key, entity.golden_id)
            for entity in resolution.entities for key in entity.entity_keys
        ),
    )
    if extra_entity_keys:
        _insert_batches(
            con,
            "INSERT INTO entity_map VALUES (?, ?)",
            (
                (key, golden_id)
                for golden_id, keys in sorted(extra_entity_keys.items())
                for key in keys
            ),
        )
    con.execute("""
        CREATE TABLE members (
          member_key VARCHAR, golden_id UUID, entity_key VARCHAR, ats_company_id UUID,
          domain_id UUID, link_method VARCHAR, link_status VARCHAR, confidence DOUBLE,
          evidence JSON, linked_at TIMESTAMP
        )
    """)
    _insert_batches(
        con,
        "INSERT INTO members VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            (m.member_key, m.golden_id, m.entity_key, m.ats_company_id, m.domain_id,
             m.link_method, m.link_status, m.confidence, json.dumps(dict(m.evidence)), None)
            for m in resolution.members
        ),
    )
    _dedupe_batch(
        con, "members", "member_key",
        """confidence DESC,golden_id ASC,entity_key ASC,
        ats_company_id ASC NULLS LAST,domain_id ASC NULLS LAST,
        link_method ASC,link_status ASC,CAST(evidence AS VARCHAR) ASC""",
    )
    con.execute("""
        CREATE TABLE policies (
          domain VARCHAR, policy VARCHAR, merge_allowed BOOLEAN, status VARCHAR,
          reason VARCHAR, source VARCHAR, evidence JSON, updated_at TIMESTAMP
        )
    """)
    _insert_batches(
        con,
        "INSERT INTO policies VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            (p.domain, p.policy, p.merge_allowed, p.status, p.reason, p.source,
             json.dumps(dict(p.evidence)), None)
            for p in resolution.domain_policies
        ),
    )
    _dedupe_batch(
        con, "policies", "domain",
        """merge_allowed ASC,CASE status WHEN 'quarantined' THEN 0
        WHEN 'active' THEN 1 ELSE 2 END,policy ASC,reason ASC NULLS LAST,
        source ASC,CAST(evidence AS VARCHAR) ASC""",
    )


def _create_golden(con, golden_batch_size: int = 50000) -> None:
    if golden_batch_size < 0:
        raise ValueError("golden_batch_size deve essere >= 0")
    con.execute("CREATE TABLE golden_batch (golden_id UUID)")
    winners_sql = """
        WITH eligible AS (
          SELECT c.*, m.golden_id
            FROM company_claims c JOIN entity_map m USING(entity_key)
           WHERE c.status='active' AND c.verification <> 'rejected'
             AND c.normalization_version=? AND c.value_type <> 'null'
             AND (c.value_text IS NULL OR trim(c.value_text) <> '')
             AND m.golden_id IN (SELECT golden_id FROM golden_batch)
        ), ranked AS (
          SELECT *,struct_pack(
            priority:=-(CASE WHEN source='steward' THEN 32767 ELSE priority END),
            verification:=-(CASE verification WHEN 'steward' THEN 100
              WHEN 'registry_verified' THEN 80 WHEN 'domain_verified' THEN 70
              WHEN 'source_verified' THEN 60 ELSE 10 END),
            completeness:=-completeness,
            observed_at:=-coalesce(epoch_us(observed_at),-9223372036854775807),
            source_record_id:=source_record_id,value_hash:=value_hash
          ) AS sort_key
          FROM eligible
        )
        SELECT golden_id,attribute,
          arg_min(claim_id,sort_key) AS claim_id,
          arg_min(value_type,sort_key) AS value_type,
          arg_min(value_text,sort_key) AS value_text,
          arg_min(value_num,sort_key) AS value_num,
          arg_min(value_date,sort_key) AS value_date,
          arg_min(observed_at,sort_key) AS observed_at,
          arg_min(source,sort_key) AS source,
          arg_min(source_record_id,sort_key) AS source_record_id,
          arg_min(priority,sort_key) AS priority,
          arg_min(verification,sort_key) AS verification,
          arg_min(completeness,sort_key) AS completeness,
          arg_min(value_hash,sort_key) AS value_hash,
          arg_min(evidence,sort_key) AS evidence
          FROM ranked GROUP BY golden_id,attribute
    """
    con.execute(
        "CREATE TABLE golden_winners AS " + winners_sql,
        [NORMALIZATION_VERSION],
    )
    golden_sql = """
        WITH joined AS (
          SELECT e.golden_id,e.canonical_key,e.status,e.entity_kind,w.*
            FROM entities e LEFT JOIN golden_winners w USING(golden_id)
           WHERE e.golden_id IN (SELECT golden_id FROM golden_batch)
        ), lineages AS (
          SELECT golden_id,json_group_object(attribute,json_object(
            'claim_id',claim_id,'source',source,'source_record_id',source_record_id,
            'observed_at',observed_at,'priority',priority,'verification',verification,
            'completeness',completeness,'value_hash',value_hash,'evidence',CAST(evidence AS JSON)
          )) AS lineage
            FROM joined WHERE attribute IS NOT NULL GROUP BY golden_id
        ), grouped AS (
          SELECT golden_id,canonical_key,status,entity_kind,
            NULL::UUID AS merged_into,
            max(CASE WHEN attribute='primary_domain' THEN value_text END) AS primary_domain,
            max(CASE WHEN attribute='trade_name' THEN value_text END) AS trade_name,
            max(CASE WHEN attribute='legal_name' THEN value_text END) AS legal_name,
            max(CASE WHEN attribute='hq_country' THEN value_text END) AS hq_country,
            max(CASE WHEN attribute='hq_region' THEN value_text END) AS hq_region,
            max(CASE WHEN attribute='hq_city' THEN value_text END) AS hq_city,
            max(CASE WHEN attribute='industry' THEN value_text END) AS industry,
            max(CASE WHEN attribute='headcount' THEN value_num END)::BIGINT AS headcount,
            max(CASE WHEN attribute='headcount' THEN COALESCE(
              json_extract_string(evidence,'$.scope'),
              CASE WHEN source IN ('sirene','brreg','prh','cvr','companies_house','ares',
                'rpo','kbo','corporations_canada','abn_lookup','borme_openmercantil',
                'finapu','edgar') THEN 'legal_entity' ELSE 'group' END
            ) END) AS headcount_scope,
            max(CASE WHEN attribute='size_range' THEN value_text END) AS size_range,
            max(CASE WHEN attribute='founded_date' THEN value_date END) AS founded_date,
            max(CASE WHEN attribute='founded_date' THEN COALESCE(
              json_extract_string(evidence,'$.precision'),'day') END) AS founded_precision,
            max(CASE WHEN attribute='description' THEN value_text END) AS description,
            max(CASE WHEN attribute='linkedin_url' THEN value_text END) AS linkedin_url,
            max(CASE WHEN attribute='lei' THEN value_text END) AS lei,
            max(CASE WHEN attribute='wikidata_qid' THEN value_text END) AS wikidata_qid,
            max(CASE WHEN attribute='registry_key' THEN split_part(value_text,':',1) END) AS registry_country,
            max(CASE WHEN attribute='registry_key' THEN split_part(value_text,':',2) END) AS registry_id,
            max(CASE WHEN attribute='logo_url' THEN value_text END) AS logo_url,
            COALESCE(lineages.lineage,'{}') AS lineage,
            ? AS builder_version,
            sha256(concat_ws('|',canonical_key,COALESCE(string_agg(
              concat_ws(':',attribute,source,source_record_id,value_hash), '|' ORDER BY attribute
            ),''))) AS content_hash,
            COALESCE(max(observed_at),TIMESTAMP '1970-01-01') AS built_at
          FROM joined LEFT JOIN lineages USING(golden_id)
          GROUP BY golden_id,canonical_key,status,entity_kind,lineages.lineage
        ) SELECT * FROM grouped
    """
    con.execute(
        "CREATE TABLE companies_golden AS " + golden_sql,
        [NORMALIZATION_VERSION],
    )
    batch_size = golden_batch_size or max(
        con.execute("SELECT count(*) FROM entities").fetchone()[0], 1
    )
    last_id = None
    while True:
        if last_id is None:
            batch = con.execute(
                f"SELECT golden_id FROM entities ORDER BY golden_id LIMIT {batch_size}"
            ).fetchall()
        else:
            batch = con.execute(
                "SELECT golden_id FROM entities WHERE golden_id > ? "
                f"ORDER BY golden_id LIMIT {batch_size}",
                [last_id],
            ).fetchall()
        if not batch:
            break
        con.execute("DELETE FROM golden_batch")
        con.executemany("INSERT INTO golden_batch VALUES (?)", batch)
        con.execute("DELETE FROM golden_winners")
        con.execute(
            "INSERT INTO golden_winners " + winners_sql,
            [NORMALIZATION_VERSION],
        )
        con.execute(
            "INSERT INTO companies_golden " + golden_sql,
            [NORMALIZATION_VERSION],
        )
        last_id = batch[-1][0]
    duplicates = con.execute("""
        SELECT golden_id,count(*) FROM companies_golden
        GROUP BY golden_id HAVING count(*) > 1 LIMIT 5
    """).fetchall()
    if duplicates:
        detail = ", ".join(f"{golden_id} ({count} righe)" for golden_id, count in duplicates)
        raise RuntimeError("companies_golden: golden_id duplicati: " + detail)
    con.execute("DROP TABLE golden_winners")
    con.execute("""
        UPDATE members SET linked_at=COALESCE(
          companies_golden.built_at,TIMESTAMP '1970-01-01')
        FROM companies_golden
        WHERE members.golden_id=companies_golden.golden_id
    """)
    con.execute("""
        UPDATE members SET linked_at=TIMESTAMP '1970-01-01' WHERE linked_at IS NULL
    """)
    con.execute("""
        UPDATE policies SET updated_at=COALESCE(
          (SELECT max(g.built_at) FROM companies_golden g
            JOIN entity_map m ON m.golden_id=g.golden_id
           WHERE m.entity_key='domain:' || policies.domain),TIMESTAMP '1970-01-01')
    """)


def _report(con, scope: str, pdl_parquet: str | None, dry_run: bool, settings: dict[str, Any],
            limit_tenants: int | None = None) -> dict[str, Any]:
    golden = con.execute("""
        SELECT count(*) FILTER (WHERE status IN ('active','quarantined')) AS total,
               count(*) FILTER (WHERE status='active') AS active,
               count(*) FILTER (WHERE status='quarantined') AS quarantined,
               count(*) FILTER (WHERE status='merged') AS merged
          FROM companies_golden
    """).fetchone()
    tenants = con.execute("SELECT count(*) FROM src_ats_companies").fetchone()[0]
    multi = con.execute("""
        SELECT count(*) FROM (
          SELECT golden_id FROM members WHERE ats_company_id IS NOT NULL
          GROUP BY golden_id HAVING count(*) > 1)
    """).fetchone()[0]
    claims = con.execute("SELECT count(*) FROM company_claims").fetchone()[0]
    source_claims = con.execute(
        "SELECT source,count(*) FROM company_claims GROUP BY source ORDER BY source"
    ).fetchall()
    coverage = {}
    fields = (
        "primary_domain", "trade_name", "legal_name", "hq_country", "industry",
        "headcount", "size_range", "founded_date", "linkedin_url", "lei", "logo_url",
    )
    for field in fields:
        present = con.execute(f"""
            SELECT count(*) FROM companies_golden
             WHERE status='active'
               AND nullif(trim(CAST({field} AS VARCHAR)),'') IS NOT NULL
        """).fetchone()[0]
        sources = con.execute("""
            SELECT json_extract_string(lineage,?),count(*) FROM companies_golden
             WHERE status='active' AND json_extract_string(lineage,?) IS NOT NULL
             GROUP BY 1 ORDER BY 1
        """, [f'$."{field}".source', f'$."{field}".source']).fetchall()
        coverage[field] = {
            "present": present,
            "pct": round(100 * present / golden[1], 2) if golden[1] else 0.0,
            "winning_sources": dict(sources),
        }
    blocked = con.execute("""
        SELECT domain,policy,reason,evidence FROM policies
         WHERE NOT merge_allowed AND policy IN ('holding','shared')
         ORDER BY domain LIMIT 10
    """).fetchall()
    blocked_count = con.execute(
        "SELECT count(*) FROM policies WHERE NOT merge_allowed AND policy IN ('holding','shared')"
    ).fetchone()[0]
    return {
        "report_version": "1.2.0", "dry_run": dry_run,
        "input": {
            "ats_companies": tenants, "claims": claims,
            "claims_by_source": dict(source_claims), "pdl_parquet": pdl_parquet,
            "scope": scope, "limit_tenants": limit_tenants,
        },
        "golden": {
            "total": golden[0], "active": golden[1], "quarantined": golden[2],
            "merged": golden[3], "multi_tenant_entities": multi,
            "compression_ratio": round(tenants / golden[0], 4) if golden[0] else 0.0,
        },
        "domain_policies": {
            "blocked": blocked_count,
            "top10": [
                {"domain": row[0], "policy": row[1], "reason": row[2],
                 "evidence": json.loads(row[3])} for row in blocked
            ],
        },
        "coverage": coverage,
        "legacy_diff": _legacy_diff(con),
        "duckdb": settings,
        "writes": {},
    }


def _legacy_diff(con) -> dict[str, Any]:
    mappings = {
        "ats_companies": (
            "src_ats_companies", {
                "primary_domain": "site_domain", "trade_name": "company_name",
                "hq_country": "country", "industry": "industry",
                "headcount": "employees_wd", "founded_date": "pdl_founded",
                "linkedin_url": "linkedin_url", "lei": "lei", "logo_url": "logo_url",
            },
        ),
        "aziende_vendibili": (
            "src_aziende_vendibili", {
                "primary_domain": "dominio", "trade_name": "nome",
                "hq_country": "paese", "industry": "settore",
                "headcount": "dipendenti", "lei": "lei",
            },
        ),
        "aziende_dettagli": (
            "src_aziende_dettagli", {
                "legal_name": "legal_name", "hq_country": "hq_country",
                "hq_city": "hq_city", "founded_date": "founded", "description": "description",
            },
        ),
    }
    output = {}
    for projection, (table, mapping) in mappings.items():
        linked = con.execute(f"""
            SELECT count(*) FROM {table} l JOIN members m
              ON m.ats_company_id=try_cast(l.company_id AS UUID) AND m.link_status='active'
        """).fetchone()[0]
        values = ", ".join(
            f"('{field}',CAST(l.{legacy_column} AS VARCHAR),CAST(g.{field} AS VARCHAR))"
            for field, legacy_column in mapping.items()
        )
        con.execute("DROP TABLE IF EXISTS diff_pair")
        con.execute(f"""
            CREATE TABLE diff_pair AS
            SELECT l.company_id,v.field,
                   nullif(trim(CAST(v.legacy_value AS VARCHAR)),'') AS legacy_value,
                   nullif(trim(CAST(v.shadow_value AS VARCHAR)),'') AS shadow_value
              FROM {table} l
              JOIN members m
                ON m.ats_company_id=try_cast(l.company_id AS UUID) AND m.link_status='active'
              JOIN companies_golden g ON g.golden_id=m.golden_id
              CROSS JOIN LATERAL (VALUES {values})
                AS v(field,legacy_value,shadow_value)
        """)
        rows = con.execute("""
            SELECT field,
                   count(*) FILTER (WHERE legacy_value IS NOT NULL AND shadow_value IS NOT NULL),
                   count(*) FILTER (WHERE legacy_value=shadow_value
                     AND legacy_value IS NOT NULL AND shadow_value IS NOT NULL),
                   count(*) FILTER (WHERE legacy_value IS NOT NULL AND shadow_value IS NOT NULL
                     AND legacy_value IS DISTINCT FROM shadow_value),
                   count(*) FILTER (WHERE legacy_value IS NULL),
                   count(*) FILTER (WHERE shadow_value IS NULL),
                   arg_min(company_id,company_id) FILTER (
                     WHERE legacy_value IS NOT NULL AND shadow_value IS NOT NULL
                       AND legacy_value IS DISTINCT FROM shadow_value),
                   arg_min(legacy_value,company_id) FILTER (
                     WHERE legacy_value IS NOT NULL AND shadow_value IS NOT NULL
                       AND legacy_value IS DISTINCT FROM shadow_value),
                   arg_min(shadow_value,company_id) FILTER (
                     WHERE legacy_value IS NOT NULL AND shadow_value IS NOT NULL
                       AND legacy_value IS DISTINCT FROM shadow_value)
              FROM diff_pair GROUP BY field ORDER BY field
        """).fetchall()
        fields = {}
        top = []
        for row in rows:
            field = row[0]
            fields[field] = {
                "compared": row[1], "matches": row[2], "different": row[3],
                "missing_legacy": row[4], "missing_shadow": row[5],
            }
            if row[6] is not None:
                top.append({
                    "projection": projection, "company_id": str(row[6]), "field": field,
                    "legacy": row[7], "shadow": row[8],
                })
        top.sort(key=lambda row: (row["projection"], row["field"], row["company_id"]))
        output[projection] = {
            "linked": linked, "fields": fields, "top_differences": top[:10],
        }
        con.execute("DROP TABLE diff_pair")
    return output


def _export(con, table: str, columns: tuple[str, ...], path: Path, order: str) -> str:
    escaped = str(path).replace("'", "''")
    con.execute(f"""
        COPY (SELECT {', '.join(columns)} FROM {table} ORDER BY {order})
        TO '{escaped}' (FORMAT CSV, HEADER)
    """)
    return str(path)


def run_outcore(
    ats_dsn: str, *, paths: dict[str, str], work: Path, pdl_parquet: str | None,
    dry_run: bool, scope: str, config, golden_batch_size: int = 50000,
    limit_tenants: int | None = None, log=None,
) -> dict[str, Any]:
    from .company_shadow import configure_duckdb

    with duckdb.connect(str(work / "shadow.duckdb")) as con:
        settings = configure_duckdb(con, config)
        _create_uuid5(con)
        _create_priority_rules(con)
        con.execute("""
            CREATE TABLE company_claims_template (
              claim_id UUID,entity_key VARCHAR,attribute VARCHAR,value_type VARCHAR,
              value_json JSON,value_text VARCHAR,value_num DOUBLE,value_date DATE,
              value_bool BOOLEAN,source VARCHAR,source_record_id VARCHAR,source_snapshot VARCHAR,
              status VARCHAR,verification VARCHAR,priority SMALLINT,confidence REAL,
              completeness SMALLINT,observed_at TIMESTAMP,ingested_at TIMESTAMP,
              normalization_version VARCHAR,value_hash VARCHAR,evidence JSON
            )
        """)
        con.execute("CREATE TABLE company_claims AS SELECT * FROM company_claims_template LIMIT 0")
        con.execute("DROP TABLE company_claims_template")
        registro_senza_id = _create_sources(con, paths, scope, log=log)
        # circuit breaker (13/12/2026): oltre il 20% di candidate scartate
        # il registro si e' svuotato — STOP subito, prima della risoluzione
        # e dei Golden, e comunque prima di sync_build_csv: l'unica
        # scrittura Postgres del build (il lavoro DuckDB vive in una
        # directory temporanea e non tocca lo shadow pubblicato).
        scarti = _scarti_registro(con, scope, registro_senza_id)
        if _verdict_scarti(scarti) == "stop":
            raise ScartiRegistroEccessivi(
                f"scarti registro oltre soglia stop: {scarti['senza_id']} su "
                f"{scarti['candidati']} candidate ({scarti['pct']}% > "
                f"{REGISTRO_SENZA_ID_STOP_PCT}%), top fonti "
                f"{scarti['per_fonte']} — build fermato PRIMA di pubblicare, "
                "lo shadow precedente resta intatto")
        if pdl_parquet:
            _create_parquet_claims(con, pdl_parquet, scope, _leggi_cancello(con, paths))
            if log:
                log("claims", con.execute("SELECT count(*) FROM company_claims").fetchone()[0])
        claim_duplicates_removed = _dedupe_claims(con, log=log)
        resolution = _resolution(con, scope)
        if log:
            log("resolution", len(resolution.entities))
        wikidata_merge_stats = None
        extra_entity_keys: dict[str, tuple[str, ...]] = {}
        if "wikidata_merge_values" in paths:
            wd_keys, wikidata_merge_stats = integra_wikidata_merge_nel_build(
                con, paths["wikidata_merge_values"], resolution.entities,
            )
            for gid, keys in wd_keys.items():
                extra_entity_keys[gid] = extra_entity_keys.get(gid, ()) + keys
        pdl_keys, pdl_merge_stats = integra_pdl_merge_nel_build(
            con, paths.get("pdl_match_candidates"), paths["aziende_pdl"],
            resolution.entities,
        )
        for gid, keys in pdl_keys.items():
            extra_entity_keys[gid] = extra_entity_keys.get(gid, ()) + keys
        _insert_resolution(con, resolution, extra_entity_keys or None)
        del resolution
        gc.collect()
        _create_golden(con, golden_batch_size=golden_batch_size)
        if log:
            log("golden", con.execute("SELECT count(*) FROM companies_golden").fetchone()[0])
            log("diff")
        report = _report(con, scope, pdl_parquet, dry_run, settings, limit_tenants)
        report["input"]["claim_duplicates_removed"] = claim_duplicates_removed
        report["input"]["registro_senza_id"] = registro_senza_id
        report["input"]["pdl_gate"] = _leggi_cancello(con, paths).riepilogo()
        report["input"]["pdl_merge"] = pdl_merge_stats
        _dichiara_scarti(report, scarti)
        if wikidata_merge_stats is not None:
            report["input"]["wikidata_merge"] = wikidata_merge_stats
        if log:
            log("report", report["input"]["claims"])
        exports = {}
        for name, table, columns, order in (
            ("claims", "company_claims", _claim_columns(), "entity_key,attribute,source,source_record_id,value_hash"),
            ("golden", "companies_golden", _golden_columns(), "golden_id"),
            ("members", "members", _member_columns(), "member_key"),
            ("domain_policies", "policies", _policy_columns(), "domain"),
        ):
            exports[name] = _export(con, table, columns, work / f"{name}.csv", order)
    if not dry_run:
        with psycopg.connect(ats_dsn, autocommit=True) as conn:
            report["writes"] = sync_build_csv(conn, exports)
    else:
        report["writes"] = {
            name: {"input": 0, "written": 0, "unchanged": 0}
            for name in ("claims", "golden", "merges", "members", "domain_policies")
        }
    if log:
        log("write", report["input"]["claims"])
    return report


def _claim_columns():
    return (
        "claim_id", "entity_key", "attribute", "value_type", "value_json", "value_text",
        "value_num", "value_date", "value_bool", "source", "source_record_id", "source_snapshot",
        "status", "verification", "priority", "confidence", "completeness", "observed_at",
        "ingested_at", "normalization_version", "value_hash", "evidence",
    )


def _golden_columns():
    return (
        "golden_id", "canonical_key", "status", "entity_kind", "merged_into", "primary_domain",
        "trade_name", "legal_name", "hq_country", "hq_region", "hq_city", "industry",
        "headcount", "headcount_scope", "size_range", "founded_date", "founded_precision",
        "description", "linkedin_url", "lei", "wikidata_qid", "registry_country", "registry_id",
        "logo_url", "lineage", "builder_version", "content_hash", "built_at",
    )


def _member_columns():
    return (
        "member_key", "golden_id", "entity_key", "ats_company_id", "domain_id", "link_method",
        "link_status", "confidence", "evidence", "linked_at",
    )


def _policy_columns():
    return (
        "domain", "policy", "merge_allowed", "status", "reason", "source", "evidence", "updated_at",
    )
