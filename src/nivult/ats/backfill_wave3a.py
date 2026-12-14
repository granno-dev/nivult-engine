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

from .backfill_concurrency import connect as connect_backfill
from .backfill_concurrency import (
    keyset_rows,
    locked_update_jsonb,
    next_after,
    set_lock_timeout,
    skipped_ids,
    write_with_retry,
)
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
        attese = 0
        while True:
            libero = shutil.disk_usage(self.disk_path).free
            if libero < self.min_free_bytes:
                raise RuntimeError(
                    f"spazio libero insufficiente: {libero} byte in {self.disk_path}; "
                    f"richiesti {self.min_free_bytes}")
            bloccanti = self.conn.execute("""
                SELECT pid, backend_type, state, now() - xact_start AS xact_age
                FROM pg_stat_activity
                WHERE pid <> pg_backend_pid()
                  AND datname = current_database()
                  AND backend_type IN ('client backend', 'walsender')
                  AND state <> 'idle'
                  AND (backend_xmin IS NOT NULL OR backend_xid IS NOT NULL)
                  AND xact_start < now() - make_interval(secs => %s)
                ORDER BY xact_start, pid
            """, (self.long_xact_seconds,)).fetchall()
            preparate = self.conn.execute("""
                SELECT gid, owner, now() - prepared AS prepared_age
                FROM pg_prepared_xacts
                WHERE database = current_database()
                  AND prepared < now() - make_interval(secs => %s)
                ORDER BY prepared, gid
            """, (self.long_xact_seconds,)).fetchall()
            if not bloccanti and not preparate:
                break
            attese += 1
            if attese == 1 or attese % 10 == 0:
                pids = ", ".join(str(r["pid"]) for r in bloccanti) or "nessuno"
                gids = ", ".join(r["gid"] for r in preparate) or "nessuna"
                print(
                    f"backfill 3A in pausa: {len(bloccanti)} transazioni lunghe "
                    f"(PID: {pids}), {len(preparate)} prepared (GID: {gids}); "
                    "riprovo fra 30 s", flush=True)
            time.sleep(30)
        if attese:
            print("backfill 3A riprende: nessuna transazione lunga bloccante", flush=True)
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


def _prepara_lavori(righe, versione_snapshot: str) -> dict:
    jobs = []
    categorie = []
    dettagli = []
    dettagli_nuovi = []
    registry = []
    for r in righe:
        geo = geografia_pubblica(r["location"], r["country"], r["state"], r["city"],
                                 raw=r.get("raw"))
        record_job = {
            "id": str(r["id"]), "seniority": normalizza_seniority(r["seniority"]),
            "remote": remote_da_localita(r["location"], r["remote"]),
            "employment_type": normalizza_employment(r["employment_type"]),
            "country": geo["country"], "city": geo["city"],
            "remote_scope": geo["remote_scope"], "geoname_id": geo["geoname_id"],
            "geo_snapshot_version": versione_snapshot,
            "geo_status": geo["geo_status"], "dq_version": VERSIONE,
        }
        if any(r[name] != record_job[name] for name in (
                "seniority", "remote", "employment_type", "country", "city",
                "remote_scope", "geoname_id", "geo_snapshot_version",
                "geo_status", "dq_version")):
            jobs.append(record_job)
        if r["classification_job_id"] is not None:
            canonica = categoria_canonica(r["family"])
            if canonica != r["family"]:
                categorie.append({"job_id": str(r["classification_job_id"]), "family": canonica})
        if geo["geo_status"] == "resolved":
            registry.append((
                geo["geoname_id"], geo["country"], geo["state"], geo["city"],
                versione_snapshot,
            ))
            record = {
                "job_id": str(r["id"]), "state": geo["state"],
                "latitude": geo["latitude"], "longitude": geo["longitude"],
                "geo_da": "geonames" if geo["latitude"] is not None else None,
            }
            if r["detail_job_id"] is None:
                dettagli_nuovi.append(record)
            elif (r["state"], r["latitude"], r["longitude"], r["geo_da"]) != (
                    record["state"], record["latitude"], record["longitude"], record["geo_da"]):
                dettagli.append(record)
    return {
        "jobs": jobs, "categories": categorie, "details": dettagli,
        "details_new": dettagli_nuovi, "registry": registry,
    }


def _scrivi_lavori(conn, prepared: dict) -> dict[str, set[str]]:
    conn.execute("SELECT set_config('nivult.skip_content_updated', 'on', true)")
    conn.execute("SELECT set_config('nivult.skip_enrichment_invalidation', 'on', true)")
    jobs = locked_update_jsonb(
        conn, table="ats_jobs", records=prepared["jobs"],
        fields={
            "seniority": "text", "remote": "text", "employment_type": "text",
            "country": "text", "city": "text", "remote_scope": "text",
            "geoname_id": "bigint", "geo_snapshot_version": "text",
            "geo_status": "text", "dq_version": "text",
        },
        extra_sets={"dq_normalized_at": "now()"},
    )
    categories = locked_update_jsonb(
        conn, table="job_classifications", records=prepared["categories"],
        fields={"family": "text"}, pk="job_id")
    details = locked_update_jsonb(
        conn, table="offerte_dettagli", records=prepared["details"],
        fields={"state": "text", "latitude": "real", "longitude": "real", "geo_da": "text"},
        pk="job_id")
    with conn.cursor() as cur:
        if prepared["details_new"]:
            cur.executemany("""
                INSERT INTO offerte_dettagli (job_id,state,latitude,longitude,geo_da)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT (job_id) DO NOTHING
            """, [tuple(record.values()) for record in prepared["details_new"]])
        if prepared["registry"]:
            cur.executemany("""
                INSERT INTO ats_geo_registry
                  (geonameid,country,state,city,snapshot_version)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT (geonameid) DO NOTHING
            """, prepared["registry"])
    return {"jobs": jobs, "categories": categories, "details": details}


def _prepara_aziende(righe) -> list[dict]:
    records = []
    for r in righe:
        tipo = normalizza_source_type(r["source_type"]) or classifica(
            r["platform_id"], r["slug"])
        record = {
            "id": str(r["id"]), "source_type": tipo,
            "site_domain": normalizza_dominio(r["site_domain"]),
            "logo_domain": normalizza_dominio(r["logo_domain"]),
            "employees_wd": organico_valido(r["employees_wd"]),
            "employees_reg": organico_valido(r["employees_reg"]),
            "employees_site": organico_valido(r["employees_site"]),
            "employees_self": organico_valido(r["employees_self"]),
            "employees_self_n": max(0, r["employees_self_n"] or 0),
            "dq_version": VERSIONE,
        }
        if any(r[name] != record[name] for name in (
                "source_type", "site_domain", "logo_domain", "employees_wd",
                "employees_reg", "employees_site", "employees_self",
                "employees_self_n", "dq_version")):
            records.append(record)
    return records


def _scrivi_aziende(conn, records: list[dict]) -> set[str]:
    conn.execute("SELECT set_config('nivult.skip_content_updated', 'on', true)")
    conn.execute("SELECT set_config('nivult.skip_enrichment_invalidation', 'on', true)")
    return locked_update_jsonb(
        conn, table="ats_companies", records=records,
        fields={
            "source_type": "text", "site_domain": "text", "logo_domain": "text",
            "employees_wd": "integer", "employees_reg": "integer",
            "employees_site": "integer", "employees_self": "integer",
            "employees_self_n": "integer", "dq_version": "text",
        },
        extra_sets={"dq_normalized_at": "now()"},
    )


def _select(conn, entita: str, after, batch_size: int, retry_ids: set[str]):
    retry = sorted(retry_ids)
    if entita == "companies":
        select = """
            SELECT id, platform_id, slug, source_type, site_domain, logo_domain,
                   employees_wd, employees_reg, employees_site, employees_self,
                   employees_self_n, dq_version
            FROM ats_companies
        """
        key = "id"
        if retry:
            predicate = "id = ANY(%s::uuid[])"
            params = (retry,)
        else:
            source = ",".join(f"'{v}'" for v in sorted(SOURCE_TYPES))
            predicate = f"""
                dq_version IS DISTINCT FROM %s
                OR source_type IS NULL OR source_type NOT IN ({source})
                OR employees_wd IS NOT NULL AND employees_wd NOT BETWEEN 1 AND 10000000
                OR employees_reg IS NOT NULL AND employees_reg NOT BETWEEN 1 AND 10000000
                OR employees_site IS NOT NULL AND employees_site NOT BETWEEN 1 AND 10000000
                OR employees_self IS NOT NULL AND employees_self NOT BETWEEN 1 AND 10000000
                OR employees_self_n IS NOT NULL AND employees_self_n < 0
            """
            params = (VERSIONE,)
    else:
        select = """
            SELECT j.id, j.location, j.country, j.city, j.raw, j.seniority, j.remote,
                   j.employment_type, j.remote_scope, j.geoname_id,
                   j.geo_snapshot_version, j.geo_status, j.dq_version,
                   d.job_id AS detail_job_id, d.state, d.latitude, d.longitude, d.geo_da,
                   x.job_id AS classification_job_id, x.family
            FROM ats_jobs j
            LEFT JOIN offerte_dettagli d ON d.job_id=j.id
            LEFT JOIN job_classifications x ON x.job_id=j.id
        """
        key = "j.id"
        if retry:
            predicate = "j.id = ANY(%s::uuid[])"
            params = (retry,)
        else:
            seniority = ",".join(f"'{v}'" for v in sorted(SENIORITIES))
            remote = ",".join(f"'{v}'" for v in sorted(REMOTE_TYPES))
            employment = ",".join(f"'{v}'" for v in sorted(EMPLOYMENT_TYPES))
            famiglie = ",".join(
                "'" + v.replace("'", "''") + "'"
                for v in sorted(categoria_canonica(v) for v in _famiglie()))
            predicate = f"""
                j.dq_version IS DISTINCT FROM %s
                OR (j.seniority IS NOT NULL AND j.seniority NOT IN ({seniority}))
                OR (j.remote IS NOT NULL AND j.remote NOT IN ({remote}))
                OR (j.employment_type IS NOT NULL
                    AND j.employment_type NOT IN ({employment}))
                OR j.geo_status IS NULL OR j.geo_snapshot_version IS NULL
                OR (x.family IS NOT NULL AND x.family NOT IN ({famiglie}))
            """
            params = (VERSIONE,)
    first_sql = f"{select} WHERE {predicate} ORDER BY {key} LIMIT %s"
    after_sql = f"{select} WHERE ({predicate}) AND {key} > %s ORDER BY {key} LIMIT %s"
    return keyset_rows(
        conn, first_sql=first_sql, after_sql=after_sql, after=after,
        first_params=(*params, batch_size),
        after_params=(*params, after, batch_size),
    )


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
        "closing_passes": 0, "skipped": 0,
    }
    with connect_backfill(dsn) as conn:
        set_lock_timeout(conn)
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
            retry_ids: set[str] = set()
            for _ in range(5):
                stats["closing_passes"] += 1
                after = None
                lotti = 0
                skipped_now: set[str] = set()
                while True:
                    righe = _select(conn, entita, after, batch_size, retry_ids)
                    if not righe:
                        break
                    after = next_after(righe)
                    if entita == "companies":
                        prepared = _prepara_aziende(righe)
                        updated = write_with_retry(
                            conn, lambda prepared=prepared: _scrivi_aziende(conn, prepared), stats)
                        stats["updated_companies"] += len(updated)
                        skipped_now.update(skipped_ids(
                            (record["id"] for record in prepared), updated))
                    else:
                        prepared = _prepara_lavori(righe, versione_snapshot)
                        updated = write_with_retry(
                            conn, lambda prepared=prepared: _scrivi_lavori(conn, prepared), stats)
                        stats["updated_jobs"] += len(updated["jobs"])
                        stats["categories_seen"] += len(updated["categories"])
                        stats["details_seen"] += len(updated["details"])
                        for name, records in (
                                ("jobs", prepared["jobs"]),
                                ("categories", prepared["categories"]),
                                ("details", prepared["details"])):
                            key = "job_id" if name != "jobs" else "id"
                            skipped_now.update(skipped_ids(
                                (record[key] for record in records), updated[name]))
                    lotti += 1
                    if len(righe) < batch_size:
                        break
                    if lotti % check_every == 0:
                        guardia.check()
                    if sleep_ms:
                        time.sleep(sleep_ms / 1000)
                stats["skipped"] += len(skipped_now)
                retry_ids = skipped_now
                remaining = residui(conn)
                remaining_count = (
                    remaining["companies"] if entita == "companies"
                    else remaining["jobs"] + remaining["categorie"])
                if not retry_ids and not remaining_count:
                    break
            if retry_ids or remaining_count:
                raise RuntimeError(
                    f"backfill 3A incompleto dopo 5 pass su {entita}: "
                    f"bloccate={len(retry_ids)}, residui={remaining_count}")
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
