"""Guardia delle suite di test contro i cluster che ospitano la produzione.

I ruoli Postgres (come i database) appartengono al cluster, non al singolo
database: anche puntando a `nivult_test`, su un cluster che ospita `nivult`,
`nivult_ats` o `mavult` migrazioni e banchi possono toccare oggetti condivisi
(ruoli, default privileges, CREATE/DROP DATABASE). Le suite si rifiutano di
partire se trovano database non di test, salvo flag esplicito.
"""
from __future__ import annotations

import os

import psycopg

FLAG_CLUSTER = "NIVULT_ALLOW_PROD_CLUSTER"
DB_AMMESSI = ("template0", "template1", "postgres")


def database_non_di_test(dsn: str) -> list[str]:
    with psycopg.connect(dsn, autocommit=True, connect_timeout=10) as conn:
        righe = conn.execute(
            r"SELECT datname FROM pg_database "
            r"WHERE datname <> ALL(%s) "
            r"AND datname NOT LIKE %s ESCAPE '\' "
            r"AND datname NOT LIKE %s ESCAPE '\' "
            r"ORDER BY 1",
            (list(DB_AMMESSI), r"%\_test", r"%\_dev"),
        ).fetchall()
    return [r[0] for r in righe]


def motivo_rifiuto_cluster(dsn: str) -> str | None:
    """None se il cluster ospita solo database di test (o col flag esplicito)."""
    if os.environ.get(FLAG_CLUSTER) == "1":
        return None
    try:
        nomi = database_non_di_test(dsn)
    except psycopg.Error as exc:
        dettaglio = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        return f"rifiuto: impossibile verificare i database del cluster ({dettaglio})"
    if not nomi:
        return None
    return (
        f"rifiuto di girare: sul cluster esistono database non di test ({', '.join(nomi)}). "
        "I ruoli Postgres sono condivisi da tutto il cluster. "
        f"Se sai davvero quello che stai facendo: {FLAG_CLUSTER}=1."
    )
