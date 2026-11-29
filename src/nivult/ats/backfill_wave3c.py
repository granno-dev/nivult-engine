"""Backfill idempotente di lingua e salari, benchmark e Golden Gate Wave 3C."""
from __future__ import annotations

import argparse
import importlib.metadata
import os
import time

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import benchmark_salari, language_detector, salari
from .backfill_wave3a import GuardiaRisorse
from .fx import carica_manifest, normalizza_valuta
from .golden_gate import GoldenRegressionGate

SALARY_VERSION = "3C.1"


def _versione_lingua() -> str:
    try:
        return importlib.metadata.version("lingua-language-detector")
    except importlib.metadata.PackageNotFoundError:
        return "missing"


def residui(conn, versione: str) -> dict[str, int]:
    return {
        "jobs": conn.execute(
            "SELECT count(*) FROM ats_jobs WHERE language_detector_version IS DISTINCT FROM %s "
            "OR salary_validated_at IS NULL", (versione,)).fetchone()["count"],
    }


def _salary(row, manifest):
    parsed = salari.estrai(row["raw"] or {}, row["country"])
    if parsed is None and (row["salary_min"] is not None or row["salary_max"] is not None):
        currency = normalizza_valuta(row["salary_currency"])
        period = salari._UNITA_SCHEMA.get(str(row["salary_period"] or "").lower())
        parsed = salari._risultato_salario(
            row["salary_min"], row["salary_max"], currency, period)
    if parsed is None:
        invalid = row["salary_min"] is not None or row["salary_max"] is not None
        return {
            "salary_min": None, "salary_max": None, "salary_currency": None,
            "salary_period": None, "salary_valid": False if invalid else None,
            "salary_validation_error": "unparsed" if invalid else None,
            "fx_version": manifest["version"],
        }
    mn, mx, currency, period = parsed
    return {
        "salary_min": mn, "salary_max": mx, "salary_currency": currency,
        "salary_period": period, "salary_valid": True,
        "salary_validation_error": None, "fx_version": manifest["version"],
    }


def _lotti(conn, after: str | None, batch_size: int):
    return conn.execute("""
        SELECT j.id, j.title, j.country, j.raw, j.salary_min, j.salary_max,
               j.salary_currency, j.salary_period,
               COALESCE((SELECT v FROM unnest(ARRAY[
                 j.raw->>'description', j.raw->>'content', j.raw->>'descriptionHtml',
                 j.raw->>'descriptionPlain', j.raw->>'externalDescription',
                 j.raw->>'jobDescription', j.raw->>'job_description',
                 j.raw->>'Job_Description', j.raw->>'body', j.raw->>'content_html',
                 j.raw->>'description_html', j.raw->>'descriptionBody', j.raw->>'text',
                 j.raw->'_jobposting'->>'description', j.raw->>'ShortDescriptionStr']) v
                 WHERE length(v) >= 80 LIMIT 1), '') AS description
        FROM ats_jobs j
        WHERE (j.language_detector_version IS DISTINCT FROM %s
               OR j.salary_validated_at IS NULL)
          AND (%s::uuid IS NULL OR j.id > %s)
        ORDER BY j.id LIMIT %s
    """, (_versione_lingua(), after, after, batch_size)).fetchall()


def _aggiorna(conn, righe, manifest, versione: str) -> int:
    records = []
    for row in righe:
        record = {
            "id": str(row["id"]), "lang": language_detector.rileva(row["description"]),
            "language_detector_version": versione,
            **_salary(row, manifest),
        }
        records.append(record)
    if not records:
        return 0
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('nivult.skip_content_updated', 'on', true)")
        cur.execute("SELECT set_config('nivult.skip_enrichment_invalidation', 'on', true)")
        return cur.execute("""
            UPDATE ats_jobs j SET
              lang=v.lang, language_detector_version=v.language_detector_version,
              lang_at=now(), salary_min=v.salary_min, salary_max=v.salary_max,
              salary_currency=v.salary_currency, salary_period=v.salary_period,
              salary_valid=v.salary_valid,
              salary_validation_error=v.salary_validation_error,
              salary_validated_at=now(), fx_version=v.fx_version
            FROM jsonb_to_recordset(%s::jsonb) AS v(
              id uuid, lang text, language_detector_version text,
              salary_min numeric, salary_max numeric, salary_currency text,
              salary_period text, salary_valid boolean,
              salary_validation_error text, fx_version text)
            WHERE j.id=v.id
              AND ROW(j.lang, j.language_detector_version, j.salary_min, j.salary_max,
                      j.salary_currency, j.salary_period, j.salary_valid,
                      j.salary_validation_error, j.fx_version)
                  IS DISTINCT FROM
                  ROW(v.lang, v.language_detector_version, v.salary_min, v.salary_max,
                      v.salary_currency, v.salary_period, v.salary_valid,
                      v.salary_validation_error, v.fx_version)
            RETURNING j.id
        """, (Jsonb(records),)).rowcount


def golden_wave3c() -> dict:
    hard = []
    for testo, atteso in (("C$60000", "CAD"), ("A$80000", "AUD"), ("R$10000", "BRL")):
        parsed = salari.parse_stringa(testo)
        if not parsed or parsed[2] != atteso:
            hard.append(f"valuta errata: {testo} -> {parsed}")
    if language_detector.rileva("Fluent German required") is not None:
        hard.append("lingua forzata su testo breve/inglese")
    if benchmark_salari._cella([(f"c{i}", 50000.0) for i in range(19)]) is not None:
        hard.append("benchmark esposto con N<20")
    if benchmark_salari._cella([("unica", 50000.0) for _ in range(20)]) is not None:
        hard.append("benchmark esposto con K<5")
    result = GoldenRegressionGate(supporto_minimo=1).evaluate(
        {"salary": {"EUR": 20}, "benchmark": {"valid": 20}},
        {"salary": {"EUR": 20}, "benchmark": {"valid": 20}},
        hard_errors=tuple(hard))
    return result.to_dict()


def esegui(
        dsn: str, *, apply: bool = False, batch_size: int = 1000,
        sleep_ms: int = 50, check_every: int = 10, min_free_gb: float = 10,
        dead_tup_limit: int = 100_000, disk_path: str = "/", vacuum: bool = True) -> dict:
    versione = _versione_lingua()
    stats = {"dry_run": not apply, "updated_jobs": 0, "benchmark": None, "golden": None}
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        if not apply:
            stats["remaining"] = residui(conn, versione)
            return stats
        manifest = carica_manifest()
        guardia = GuardiaRisorse(
            conn, min_free_gb=min_free_gb, dead_tup_limit=dead_tup_limit,
            long_xact_seconds=300, disk_path=disk_path, vacuum=vacuum)
        guardia.check()
        after = None
        lotti = 0
        while True:
            righe = _lotti(conn, after, batch_size)
            if not righe:
                break
            after = str(righe[-1]["id"])
            with conn.transaction():
                stats["updated_jobs"] += _aggiorna(conn, righe, manifest, versione)
            lotti += 1
            if lotti % check_every == 0:
                guardia.check()
            if sleep_ms:
                time.sleep(sleep_ms / 1000)
        stats["remaining"] = residui(conn, versione)
        stats["benchmark"] = benchmark_salari.aggiorna(dsn)
        stats["golden"] = golden_wave3c()
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nivult.ats.backfill_wave3c")
    parser.add_argument("--dsn", default=os.environ.get("ATS_DATABASE_URL"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--sleep-ms", type=int, default=50)
    parser.add_argument("--check-every", type=int, default=10)
    parser.add_argument("--min-free-gb", type=float, default=10)
    parser.add_argument("--dead-tup-limit", type=int, default=100_000)
    parser.add_argument("--disk-path", default="/")
    parser.add_argument("--no-vacuum", action="store_true")
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("serve --dsn oppure ATS_DATABASE_URL")
    print(esegui(
        args.dsn, apply=args.apply, batch_size=args.batch_size,
        sleep_ms=args.sleep_ms, check_every=args.check_every,
        min_free_gb=args.min_free_gb, dead_tup_limit=args.dead_tup_limit,
        disk_path=args.disk_path, vacuum=not args.no_vacuum))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
