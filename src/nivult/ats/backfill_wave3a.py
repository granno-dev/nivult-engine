"""Backfill Wave 3A idempotente, ripartito e con guardie anti-bloat."""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .enums import (
    EMPLOYMENT_TYPES,
    REMOTE_TYPES,
    SENIORITIES,
    SOURCE_TYPES,
)
from .geonames import resolver_globale
from .normalizzazione import (
    categoria_canonica,
    geografia_pubblica,
    normalizza_dominio,
    normalizza_employment,
    normalizza_seniority,
    normalizza_source_type,
    organico_valido,
    remote_da_localita,
)
from .source_type import classifica

VERSIONE = "3A.1"


def residui(conn) -> dict[str, int]:
    seniority = ",".join(f"'{v}'" for v in sorted(SENIORITIES))
    remote = ",".join(f"'{v}'" for v in sorted(REMOTE_TYPES))
    employment = ",".join(f"'{v}'" for v in sorted(EMPLOYMENT_TYPES))
    source = ",".join(f"'{v}'" for v in sorted(SOURCE_TYPES))
    famiglie = ",".join("'" + v.replace("'", "''") + "'"
                        for v in sorted(categoria_canonica(v) for v in _famiglie()))
    return {
        "jobs": conn.execute(f"""
            SELECT count(*) FROM ats_jobs
            WHERE dq_version IS DISTINCT FROM %s
               OR (seniority IS NOT NULL AND seniority NOT IN ({seniority}))
               OR (remote IS NOT NULL AND remote NOT IN ({remote}))
               OR (employment_type IS NOT NULL AND employment_type NOT IN ({employment}))
               OR geo_status IS NULL OR geo_snapshot_version IS NULL
        """, (VERSIONE,)).fetchone()["count"],
        "categorie": conn.execute(f"""
            SELECT count(*) FROM job_classifications
            WHERE family IS NOT NULL AND family NOT IN ({famiglie})
        """).fetchone()["count"],
        "companies": conn.execute(f"""
            SELECT count(*) FROM ats_companies
            WHERE dq_version IS DISTINCT FROM %s
               OR source_type IS NULL OR source_type NOT IN ({source})
               OR employees_wd IS NOT NULL AND employees_wd NOT BETWEEN 1 AND 10000000
               OR employees_reg IS NOT NULL AND employees_reg NOT BETWEEN 1 AND 10000000
               OR employees_site IS NOT NULL AND employees_site NOT BETWEEN 1 AND 10000000
               OR employees_self IS NOT NULL AND employees_self NOT BETWEEN 1 AND 10000000
               OR employees_self_n IS NOT NULL AND employees_self_n < 0
        """, (VERSIONE,)).fetchone()["count"],
    }


def _famiglie() -> list[str]:
    from .classificatore_veloce import FAMIGLIE

    return FAMIGLIE


class GuardiaRisorse:
    def __init__(
            self, conn, *, min_free_gb: float, dead_tup_limit: int,
            long_xact_seconds: int, disk_path: str, vacuum: bool):
        self.conn = conn
        self.min_free_bytes = int(min_free_gb * 1024 ** 3)
        self.dead_tup_limit = dead_tup_limit
        self.long_xact_seconds = long_xact_seconds
        self.disk_path = disk_path
        self.vacuum = vacuum
        self.vacuum_eseguiti = 0
        self.pause = 0

    def check(self) -> None:
        libero = shutil.disk_usage(self.disk_path).free
        if libero < self.min_free_bytes:
            raise RuntimeError(
                f"spazio libero insufficiente: {libero} byte in {self.disk_path}; "
                f"richiesti {self.min_free_bytes}")
        bloccanti = self.conn.execute("""
            SELECT count(*) FROM pg_stat_activity
            WHERE pid <> pg_backend_pid() AND state <> 'idle'
              AND xact_start < now() - make_interval(secs => %s)
        """, (self.long_xact_seconds,)).fetchone()["count"]
        if bloccanti:
            self.pause += 1
            if self.pause > 3:
                raise RuntimeError(f"{bloccanti} transazioni lunghe bloccanti")
            time.sleep(1)
        dead = self.conn.execute("""
            SELECT COALESCE(n_dead_tup, 0) FROM pg_stat_user_tables
            WHERE schemaname='public' AND relname='ats_jobs'
        """).fetchone()
        if dead and dead["coalesce"] > self.dead_tup_limit:
            if not self.vacuum:
                self.pause += 1
                time.sleep(1)
                return
            self.conn.execute("VACUUM (ANALYZE) public.ats_jobs")
            self.vacuum_eseguiti += 1


def _aggiorna_lavori(conn, righe, versione_snapshot: str) -> tuple[int, int, int]:
    valori = []
    categorie = []
    dettagli = []
    registry = []
    for r in righe:
        geo = geografia_pubblica(
            r["location"], r["country"], r["state"], r["city"])
        valori.append((
            r["id"], normalizza_seniority(r["seniority"]),
            remote_da_localita(r["location"], r["remote"]),
            normalizza_employment(r["employment_type"]), geo["country"], geo["city"],
            geo["remote_scope"], geo["geoname_id"], versione_snapshot,
            geo["geo_status"], VERSIONE,
        ))
        if r["classification_job_id"] is not None:
            canonica = categoria_canonica(r["family"])
            categorie.append((canonica, r["classification_job_id"], canonica))
        if geo["geo_status"] == "resolved":
            registry.append((
                geo["geoname_id"], geo["country"], geo["state"], geo["city"],
                versione_snapshot,
            ))
            dettagli.append((
                r["id"], geo["state"], geo["latitude"], geo["longitude"],
                "geonames" if geo["latitude"] is not None else None,
            ))
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('nivult.skip_content_updated', 'on', true)")
        cur.execute("SELECT set_config('nivult.skip_enrichment_invalidation', 'on', true)")
        aggiornati = cur.execute("""
            UPDATE ats_jobs j SET
              seniority=v.seniority, remote=v.remote, employment_type=v.employment_type,
              country=v.country, city=v.city, remote_scope=v.remote_scope,
              geoname_id=v.geoname_id, geo_snapshot_version=v.geo_snapshot_version,
              geo_status=v.geo_status, dq_version=v.dq_version, dq_normalized_at=now()
            FROM unnest(
              %s::uuid[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[],
              %s::text[], %s::bigint[], %s::text[], %s::text[], %s::text[]
            ) AS v(id, seniority, remote, employment_type, country, city, remote_scope,
                   geoname_id, geo_snapshot_version, geo_status, dq_version)
            WHERE j.id=v.id
              AND ROW(j.seniority, j.remote, j.employment_type, j.country, j.city,
                      j.remote_scope, j.geoname_id, j.geo_snapshot_version,
                      j.geo_status, j.dq_version)
                  IS DISTINCT FROM
                  ROW(v.seniority, v.remote, v.employment_type, v.country, v.city,
                      v.remote_scope, v.geoname_id, v.geo_snapshot_version,
                      v.geo_status, v.dq_version)
            RETURNING j.id
        """, [list(colonna) for colonna in zip(*valori)] if valori else ()).rowcount
        if categorie:
            cur.executemany("""
                UPDATE job_classifications SET family=%s
                WHERE job_id=%s AND family IS DISTINCT FROM %s
            """, categorie)
        if registry:
            cur.executemany("""
                INSERT INTO ats_geo_registry
                  (geonameid, country, state, city, snapshot_version)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT (geonameid) DO NOTHING
            """, registry)
        if dettagli:
            cur.executemany("""
                INSERT INTO offerte_dettagli
                  (job_id, state, latitude, longitude, geo_da)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (job_id) DO UPDATE SET
                  state=EXCLUDED.state, latitude=EXCLUDED.latitude,
                  longitude=EXCLUDED.longitude, geo_da=EXCLUDED.geo_da
                WHERE ROW(offerte_dettagli.state, offerte_dettagli.latitude,
                          offerte_dettagli.longitude, offerte_dettagli.geo_da)
                      IS DISTINCT FROM
                      ROW(EXCLUDED.state, EXCLUDED.latitude, EXCLUDED.longitude,
                          EXCLUDED.geo_da)
            """, dettagli)
    return aggiornati, len(categorie), len(dettagli)


def _aggiorna_aziende(conn, righe) -> int:
    valori = []
    for r in righe:
        tipo = normalizza_source_type(r["source_type"]) or classifica(
            r["platform_id"], r["slug"])
        valori.append((
            r["id"], tipo, normalizza_dominio(r["site_domain"]),
            normalizza_dominio(r["logo_domain"]),
            organico_valido(r["employees_wd"]), organico_valido(r["employees_reg"]),
            organico_valido(r["employees_site"]), organico_valido(r["employees_self"]),
            max(0, r["employees_self_n"] or 0), VERSIONE,
        ))
    if not valori:
        return 0
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('nivult.skip_content_updated', 'on', true)")
        cur.execute("SELECT set_config('nivult.skip_enrichment_invalidation', 'on', true)")
        return cur.execute("""
            UPDATE ats_companies c SET
              source_type=v.source_type, site_domain=v.site_domain,
              logo_domain=v.logo_domain, employees_wd=v.employees_wd,
              employees_reg=v.employees_reg, employees_site=v.employees_site,
              employees_self=v.employees_self, employees_self_n=v.employees_self_n,
              dq_version=v.dq_version, dq_normalized_at=now()
            FROM unnest(
              %s::uuid[], %s::text[], %s::text[], %s::text[], %s::integer[],
              %s::integer[], %s::integer[], %s::integer[], %s::integer[], %s::text[]
            ) AS v(id, source_type, site_domain, logo_domain, employees_wd,
                   employees_reg, employees_site, employees_self, employees_self_n,
                   dq_version)
            WHERE c.id=v.id
              AND ROW(c.source_type, c.site_domain, c.logo_domain, c.employees_wd,
                      c.employees_reg, c.employees_site, c.employees_self,
                      c.employees_self_n, c.dq_version)
                  IS DISTINCT FROM
                  ROW(v.source_type, v.site_domain, v.logo_domain, v.employees_wd,
                      v.employees_reg, v.employees_site, v.employees_self,
                      v.employees_self_n, v.dq_version)
            RETURNING c.id
        """, [list(colonna) for colonna in zip(*valori)]).rowcount


def esegui(
        dsn: str, *, apply: bool = False, batch_size: int = 1000,
        sleep_ms: int = 50, check_every: int = 10, min_free_gb: float = 10,
        dead_tup_limit: int = 100_000, long_xact_seconds: int = 300,
        disk_path: str = "/", vacuum: bool = True) -> dict:
    if not 1 <= batch_size <= 10_000:
        raise ValueError("batch_size deve essere fra 1 e 10000")
    if check_every < 1 or sleep_ms < 0:
        raise ValueError("check_every deve essere positivo e sleep_ms non negativo")
    stats = {
        "dry_run": not apply, "updated_jobs": 0, "updated_companies": 0,
        "categories_seen": 0, "details_seen": 0, "vacuum": 0,
    }
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        if not apply:
            stats["remaining"] = residui(conn)
            print(stats)
            return stats
        resolver = resolver_globale()
        if resolver is None:
            raise RuntimeError("NIVULT_GEONAMES_SNAPSHOT non configurato")
        versione_snapshot = resolver.version
        guardia = GuardiaRisorse(
            conn, min_free_gb=min_free_gb, dead_tup_limit=dead_tup_limit,
            long_xact_seconds=long_xact_seconds, disk_path=disk_path, vacuum=vacuum)
        guardia.check()
        for entita in ("companies", "jobs"):
            after = None
            lotti = 0
            while True:
                if entita == "companies":
                    righe = conn.execute("""
                        SELECT id, platform_id, slug, source_type, site_domain, logo_domain,
                               employees_wd, employees_reg, employees_site, employees_self,
                               employees_self_n
                        FROM ats_companies
                        WHERE dq_version IS DISTINCT FROM %s AND (%s::uuid IS NULL OR id > %s)
                        ORDER BY id LIMIT %s
                    """, (VERSIONE, after, after, batch_size)).fetchall()
                else:
                    righe = conn.execute("""
                        SELECT j.id, j.location, j.country, j.city, j.seniority, j.remote,
                               j.employment_type, d.state, x.job_id AS classification_job_id,
                               x.family
                        FROM ats_jobs j
                        LEFT JOIN offerte_dettagli d ON d.job_id=j.id
                        LEFT JOIN job_classifications x ON x.job_id=j.id
                        WHERE j.dq_version IS DISTINCT FROM %s
                          AND (%s::uuid IS NULL OR j.id > %s)
                        ORDER BY j.id LIMIT %s
                    """, (VERSIONE, after, after, batch_size)).fetchall()
                if not righe:
                    break
                after = str(righe[-1]["id"])
                with conn.transaction():
                    if entita == "companies":
                        stats["updated_companies"] += _aggiorna_aziende(conn, righe)
                    else:
                        aggiornati, categorie, dettagli = _aggiorna_lavori(
                            conn, righe, versione_snapshot)
                        stats["updated_jobs"] += aggiornati
                        stats["categories_seen"] += categorie
                        stats["details_seen"] += dettagli
                lotti += 1
                if lotti % check_every == 0:
                    guardia.check()
                if sleep_ms:
                    time.sleep(sleep_ms / 1000)
        stats["vacuum"] = guardia.vacuum_eseguiti
        stats["remaining"] = residui(conn)
        stats["disk_free_bytes"] = shutil.disk_usage(disk_path).free
    print(stats)
    return stats


def applica_constraints(dsn: str) -> dict:
    from nivult import migrate

    path = Path(__file__).resolve().parents[3] / "scripts/post_backfill/wave3a_constraints.sql"
    raw = path.read_bytes()
    migration = migrate.Migration(
        106, "wave3a_constraints_post_backfill", path, raw.decode("utf-8"),
        hashlib.sha256(raw).hexdigest(), False, "public.ats_jobs")
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        residui_attuali = residui(conn)
        if any(residui_attuali.values()):
            raise RuntimeError(f"backfill Wave 3A incompleto: {residui_attuali}")
        migrate._execute_no_transaction(conn, migration)
    return {"validated": 7, "remaining": residui_attuali}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nivult.ats.backfill_wave3a")
    parser.add_argument("--dsn", default=os.environ.get("ATS_DATABASE_URL"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--sleep-ms", type=int, default=50)
    parser.add_argument("--check-every", type=int, default=10)
    parser.add_argument("--min-free-gb", type=float, default=10)
    parser.add_argument("--dead-tup-limit", type=int, default=100_000)
    parser.add_argument("--long-xact-seconds", type=int, default=300)
    parser.add_argument("--disk-path", default="/")
    parser.add_argument("--no-vacuum", action="store_true")
    parser.add_argument("--apply-constraints", action="store_true")
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("serve --dsn oppure ATS_DATABASE_URL")
    if args.apply_constraints:
        print(applica_constraints(args.dsn))
        return 0
    esegui(
        args.dsn, apply=args.apply, batch_size=args.batch_size,
        sleep_ms=args.sleep_ms, check_every=args.check_every,
        min_free_gb=args.min_free_gb, dead_tup_limit=args.dead_tup_limit,
        long_xact_seconds=args.long_xact_seconds, disk_path=args.disk_path,
        vacuum=not args.no_vacuum)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
