#!/usr/bin/env python3
"""Verifica dei privilegi del ruolo applicativo.

    python scripts/check_roles.py

Prova che nivult_app possa fare il proprio lavoro e nient'altro. Il caso che
conta di più è l'ultimo: che una tabella creata DOPO da una migrazione resti
accessibile all'applicazione. Senza ALTER DEFAULT PRIVILEGES quella verifica
fallisce, e in produzione si manifesterebbe come un errore di permessi subito
dopo un deploy riuscito — un sintomo che non assomiglia alla sua causa.

Solo su database _test/_dev e su cluster senza database di produzione (salvo
NIVULT_ALLOW_PROD_CLUSTER=1). Non esegue MAI ALTER/CREATE/DROP ROLE: i ruoli
sono del cluster, non del database, e su un cluster condiviso spegnere LOGIN
a nivult_app spegne l'applicazione vera. Ogni prova usa SET LOCAL ROLE dentro
una transazione: verifica i GRANT e la proprietà reali dei ruoli senza
cambiarne lo stato e senza aver bisogno di LOGIN o password.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402

from nivult.config import database_name, database_url, safe_dsn  # noqa: E402
from nivult.guardia_test import motivo_rifiuto_cluster  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []
DENIED = "42501"  # insufficient_privilege
APP_ROLE = "nivult_app"
MIGRATOR_ROLE = "nivult_migrator"


class _Consentito(Exception):
    pass


def ok(label: str, detail: str = "") -> None:
    PASSED.append(label)
    print(f"  ok    {label}{('  -> ' + detail) if detail else ''}")


def bad(label: str, detail: str) -> None:
    FAILED.append(label)
    print(f"  FAIL  {label} — {detail}")


def _impersona(cur, role: str) -> None:
    cur.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))


def allowed(conn, role: str, label: str, statement: str) -> None:
    """Il ruolo DEVE poterlo fare."""
    try:
        with conn.transaction(), conn.cursor() as cur:
            _impersona(cur, role)
            cur.execute(statement)
    except psycopg.Error as exc:
        bad(label, f"negato ({exc.sqlstate}): {str(exc).strip().splitlines()[0]}")
        return
    ok(label)


def denied(conn, role: str, label: str, statement: str) -> None:
    """Il ruolo NON deve poterlo fare."""
    try:
        with conn.transaction(), conn.cursor() as cur:
            _impersona(cur, role)
            cur.execute(statement)
        raise _Consentito
    except _Consentito:
        bad(label, "CONSENTITO: il ruolo può farlo, e non dovrebbe")
    except psycopg.Error as exc:
        if exc.sqlstate == DENIED:
            ok(label, "permesso negato")
        else:
            bad(label, f"errore sbagliato {exc.sqlstate}: "
                       f"{str(exc).strip().splitlines()[0]}")


def non_superuser(conn, role: str, label: str) -> None:
    with conn.transaction(), conn.cursor() as cur:
        _impersona(cur, role)
        cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        is_super = cur.fetchone()[0]
    if is_super:
        bad(label, "è superutente")
    else:
        ok(label)


def main() -> int:
    dsn = database_url()
    db = database_name(dsn)
    if not (db.endswith(("_test", "_dev")) or os.environ.get("NIVULT_ALLOW_DESTRUCTIVE") == "1"):
        print(f"rifiuto di girare su '{db}': serve un database _test/_dev.")
        return 2
    if motivo := motivo_rifiuto_cluster(dsn):
        print(motivo)
        return 2

    print(f"verifica privilegi — {safe_dsn(dsn)}")
    with (psycopg.connect(dsn, autocommit=True) as admin,
          psycopg.connect(dsn, autocommit=True) as app,
          psycopg.connect(dsn, autocommit=True) as mig):
        try:
            with admin.transaction(), admin.cursor() as cur:
                for role in (APP_ROLE, MIGRATOR_ROLE):
                    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                    if cur.fetchone() is None:
                        print(f"ruolo '{role}' inesistente: applica prima la migrazione 0010.")
                        return 2
                    _impersona(cur, role)
        except psycopg.Error as exc:
            print(f"il DSN deve poter impersonare {APP_ROLE} e {MIGRATOR_ROLE} "
                  f"via SET LOCAL ROLE (superutente): {str(exc).strip().splitlines()[0]}")
            return 2

        print("\nquello che l'applicazione deve poter fare")
        allowed(app, APP_ROLE, "SELECT su una tabella", "SELECT count(*) FROM users")
        allowed(app, APP_ROLE, "INSERT",
                "INSERT INTO clusters (family,country,daily_credit_cap) "
                "VALUES ('Legal','IT',10)")
        allowed(app, APP_ROLE, "UPDATE", "UPDATE clusters SET daily_credit_cap = 11 "
                                         "WHERE family = 'Legal'")
        allowed(app, APP_ROLE, "DELETE", "DELETE FROM clusters WHERE family = 'Legal'")
        allowed(app, APP_ROLE, "chiamare una funzione del motore",
                "SELECT 1 FROM pg_proc WHERE proname = 'cluster_try_consume'")

        print("\nquello che NON deve poter fare")
        denied(app, APP_ROLE, "CREATE TABLE", "CREATE TABLE intruso (id int)")
        denied(app, APP_ROLE, "DROP TABLE", "DROP TABLE users")
        denied(app, APP_ROLE, "ALTER TABLE", "ALTER TABLE users ADD COLUMN password text")
        denied(app, APP_ROLE, "TRUNCATE", "TRUNCATE matches")
        denied(app, APP_ROLE, "CREATE INDEX", "CREATE INDEX x ON users (email)")
        denied(app, APP_ROLE, "creare un ruolo nuovo", "CREATE ROLE scalata NOLOGIN")
        non_superuser(app, APP_ROLE, "il ruolo applicativo non è superutente")

        print("\nla trappola: tabelle create dopo, da una migrazione")
        with admin.transaction(), admin.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS tabella_futura")
            cur.execute("CREATE TABLE tabella_futura (id int PRIMARY KEY, v text)")
            cur.execute("INSERT INTO tabella_futura VALUES (1,'x')")
        try:
            allowed(app, APP_ROLE, "SELECT su una tabella creata DOPO i GRANT",
                    "SELECT count(*) FROM tabella_futura")
            allowed(app, APP_ROLE, "INSERT su una tabella creata DOPO i GRANT",
                    "INSERT INTO tabella_futura VALUES (2,'y')")
            denied(app, APP_ROLE, "ma nemmeno lì può fare DDL",
                   "ALTER TABLE tabella_futura ADD COLUMN z int")
        finally:
            with admin.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS tabella_futura")

        print("\nil migrator deve poter alterare gli oggetti esistenti")
        # È il motivo della migrazione 0011: senza il passaggio di
        # proprietà, nivult_migrator può creare oggetti nuovi ma non
        # toccare quelli che già ci sono, e la prima migrazione che
        # aggiunge una colonna a una tabella esistente fallirebbe.
        allowed(mig, MIGRATOR_ROLE, "ALTER su una tabella preesistente",
                "ALTER TABLE users ADD COLUMN prova_0011 int")
        allowed(mig, MIGRATOR_ROLE, "e la può rimettere a posto",
                "ALTER TABLE users DROP COLUMN prova_0011")
        allowed(mig, MIGRATOR_ROLE, "CREATE TABLE", "CREATE TABLE mig_prova (id int)")
        allowed(mig, MIGRATOR_ROLE, "DROP TABLE", "DROP TABLE mig_prova")
        non_superuser(mig, MIGRATOR_ROLE, "il migrator non è superutente")

    print(f"\n{len(PASSED)} superati, {len(FAILED)} falliti")
    if FAILED:
        for f in FAILED:
            print(f"  - {f}")
        return 1
    print("OK: il ruolo applicativo può lavorare, non può alterare lo schema")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
