"""Seed idempotente del catalogo tecnologie; la pubblicazione resta separata."""
from __future__ import annotations

import argparse
import json
import os

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .tech_matcher import CATALOGO, Technology, ascii_fold

_SOURCE = "tech_matcher.CATALOGO"
_CATEGORY = "static"


class CollisioneSemantica(RuntimeError):
    """Un vincolo SQL nasconde un'associazione diversa dal catalogo canonico."""


def _piano(catalogo) -> list[tuple[Technology, tuple[tuple[str, str], ...]]]:
    slug_visti = {}
    nomi_visti = {}
    alias_visti = {}
    piano = []
    for voce in catalogo:
        if voce.slug in slug_visti:
            raise CollisioneSemantica(f"slug duplicato nel catalogo statico: {voce.slug}")
        if voce.name in nomi_visti:
            raise CollisioneSemantica(f"nome canonico duplicato nel catalogo statico: {voce.name}")
        slug_visti[voce.slug] = voce
        nomi_visti[voce.name] = voce
        aliases = {}
        for alias in voce.patterns:
            if not alias:
                raise CollisioneSemantica(f"alias vuoto nel catalogo statico: {voce.slug}")
            fold = ascii_fold(alias)
            proprietario = alias_visti.setdefault(fold, voce.slug)
            if proprietario != voce.slug:
                raise CollisioneSemantica(
                    f"alias_fold {fold!r} condiviso da {proprietario!r} e {voce.slug!r}")
            aliases.setdefault(fold, alias)
        piano.append((voce, tuple((alias, fold) for fold, alias in aliases.items())))
    return piano


def _catalog_rows(conn, voce: Technology):
    return conn.execute("""
        SELECT technology_id, public_slug, canonical_name
        FROM technology_catalog
        WHERE public_slug=%s OR canonical_name=%s
    """, (voce.slug, voce.name)).fetchall()


def _catalog_id(rows, voce: Technology) -> int | None:
    if not rows:
        return None
    if len(rows) != 1:
        raise CollisioneSemantica(
            f"slug e nome canonico di {voce.slug!r} appartengono a righe diverse")
    row = rows[0]
    if row["public_slug"] != voce.slug or row["canonical_name"] != voce.name:
        raise CollisioneSemantica(
            f"conflitto tecnologia {voce.slug!r}/{voce.name!r}: esiste "
            f"{row['public_slug']!r}/{row['canonical_name']!r}")
    return row["technology_id"]


def _alias_rows(conn, alias: str, fold: str, technology_id: int | None = None):
    if technology_id is None:
        return conn.execute("""
            SELECT a.alias_id, a.technology_id, a.alias, a.alias_fold,
                   c.public_slug, c.canonical_name
            FROM technology_aliases a
            JOIN technology_catalog c ON c.technology_id=a.technology_id
            WHERE a.alias_fold=%s
        """, (fold,)).fetchall()
    return conn.execute("""
        SELECT a.alias_id, a.technology_id, a.alias, a.alias_fold,
               c.public_slug, c.canonical_name
        FROM technology_aliases a
        JOIN technology_catalog c ON c.technology_id=a.technology_id
        WHERE a.alias_fold=%s OR (a.technology_id=%s AND a.alias=%s)
    """, (fold, technology_id, alias)).fetchall()


def _alias_id(rows, technology_id: int | None, alias: str, fold: str) -> int | None:
    if not rows:
        return None
    if len(rows) != 1:
        raise CollisioneSemantica(f"alias {alias!r} associato a righe inconsistenti")
    row = rows[0]
    if technology_id is None or row["technology_id"] != technology_id:
        raise CollisioneSemantica(
            f"alias_fold {fold!r} di {alias!r} appartiene alla tecnologia "
            f"{row['public_slug']!r}, non a quella richiesta")
    if row["alias_fold"] != fold:
        raise CollisioneSemantica(
            f"alias {alias!r} esiste con fold {row['alias_fold']!r}, atteso {fold!r}")
    return row["alias_id"]


def _seed(conn, piano, *, apply: bool) -> dict:
    stats = {
        "dry_run": not apply,
        "catalog_missing": 0,
        "aliases_missing": 0,
        "rules_missing": 0,
        "catalog_inserted": 0,
        "aliases_inserted": 0,
        "rules_inserted": 0,
    }
    for voce, aliases in piano:
        technology_id = _catalog_id(_catalog_rows(conn, voce), voce)
        if technology_id is None:
            stats["catalog_missing"] += 1
            if apply:
                row = conn.execute("""
                    INSERT INTO technology_catalog
                      (public_slug, canonical_name, category, provenance, status, source_present)
                    VALUES (%s, %s, %s, %s, 'pending_backfill', true)
                    ON CONFLICT DO NOTHING
                    RETURNING technology_id, public_slug, canonical_name
                """, (voce.slug, voce.name, _CATEGORY, Jsonb([_SOURCE]))).fetchone()
                if row is not None:
                    technology_id = _catalog_id([row], voce)
                    stats["catalog_inserted"] += 1
                else:
                    technology_id = _catalog_id(_catalog_rows(conn, voce), voce)
                    if technology_id is None:
                        raise CollisioneSemantica(
                            f"tecnologia {voce.slug!r} assente dopo ON CONFLICT")

        for alias, fold in aliases:
            rows = _alias_rows(conn, alias, fold, technology_id)
            alias_id = _alias_id(rows, technology_id, alias, fold)
            if alias_id is not None:
                continue
            stats["aliases_missing"] += 1
            if not apply:
                continue
            row = conn.execute("""
                INSERT INTO technology_aliases
                  (technology_id, alias, alias_fold, provenance)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING alias_id
            """, (technology_id, alias, fold, _SOURCE)).fetchone()
            if row is not None:
                stats["aliases_inserted"] += 1
                continue
            rows = _alias_rows(conn, alias, fold, technology_id)
            if _alias_id(rows, technology_id, alias, fold) is None:
                raise CollisioneSemantica(f"alias {alias!r} assente dopo ON CONFLICT")

        if voce.rule is None:
            continue
        rule_row = None
        if technology_id is not None:
            rule_row = conn.execute("""
                SELECT rule_id FROM technology_context_rules
                WHERE technology_id=%s AND rule_name=%s
            """, (technology_id, voce.rule)).fetchone()
        if rule_row is not None:
            continue
        stats["rules_missing"] += 1
        if not apply:
            continue
        row = conn.execute("""
            INSERT INTO technology_context_rules
              (technology_id, rule_name, positive_pattern, negative_pattern)
            VALUES (%s, %s, NULL, NULL)
            ON CONFLICT (technology_id, rule_name) DO NOTHING
            RETURNING rule_id
        """, (technology_id, voce.rule)).fetchone()
        if row is not None:
            stats["rules_inserted"] += 1
            continue
        rule_row = conn.execute("""
            SELECT rule_id FROM technology_context_rules
            WHERE technology_id=%s AND rule_name=%s
        """, (technology_id, voce.rule)).fetchone()
        if rule_row is None:
            raise CollisioneSemantica(
                f"regola {voce.rule!r} di {voce.slug!r} assente dopo ON CONFLICT")
    return stats


def seed(conn, *, apply: bool = False, catalogo=None) -> dict:
    piano = _piano(CATALOGO if catalogo is None else catalogo)
    if not apply:
        return _seed(conn, piano, apply=False)
    with conn.transaction():
        return _seed(conn, piano, apply=True)


def esegui(dsn: str, *, apply: bool = False) -> dict:
    with psycopg.connect(
            dsn, autocommit=True, prepare_threshold=None, row_factory=dict_row) as conn:
        return seed(conn, apply=apply)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nivult.ats.seed_tech_catalog")
    parser.add_argument("--dsn", default=os.environ.get("ATS_DATABASE_URL"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="inserisci i dati mancanti")
    mode.add_argument("--dry-run", action="store_true", help="solo SELECT; comportamento default")
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("serve --dsn oppure ATS_DATABASE_URL")
    try:
        stats = esegui(args.dsn, apply=args.apply)
    except CollisioneSemantica as exc:
        parser.exit(1, f"collisione semantica: {exc}\n")
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
