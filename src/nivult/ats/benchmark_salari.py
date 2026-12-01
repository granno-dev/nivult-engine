"""Benchmark salariali annuali, partizionati e con base campionaria esplicita."""
from __future__ import annotations

import logging
import math
import os
from collections.abc import Iterable
from itertools import groupby

import psycopg

log = logging.getLogger("nivult.ats.benchmark")

MIN_ANNUNCI = 20
MIN_AZIENDE = 5
_BATCH = 500

# (fattore verso l'anno, minimo plausibile, massimo plausibile)
_PERIODI = {
    "year": (1, 8000, 900000),
    "month": (12, 500, 60000),
    "week": (52, 150, 15000),
    "hour": (2080, 5, 400),
    "day": (240, 40, 3000),
}

_SQL_CREA = """
    CREATE TABLE IF NOT EXISTS stipendi_benchmark (
        country   text NOT NULL,
        currency  text NOT NULL,
        family    text NOT NULL,
        seniority text NOT NULL DEFAULT '',
        p25 int NOT NULL, p50 int NOT NULL, p75 int NOT NULL,
        n int NOT NULL,
        companies int NOT NULL DEFAULT 0,
        aggiornato timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (country, currency, family, seniority))"""

_SQL_STAGING = """
    CREATE TEMP TABLE stipendi_benchmark_staging
    (LIKE stipendi_benchmark INCLUDING DEFAULTS) ON COMMIT DROP"""

_COLONNE = (
    "country, currency, family, seniority, p25, p50, p75, n, companies"
)
_SQL_SCRIVI_STAGING = (
    "INSERT INTO pg_temp.stipendi_benchmark_staging (" + _COLONNE + ") "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)"
)
_SQL_SWAP = (
    "INSERT INTO stipendi_benchmark (" + _COLONNE + ") SELECT " + _COLONNE
    + " FROM pg_temp.stipendi_benchmark_staging"
)


def _query_osservati() -> str:
    annualizza_min = " ".join(
        f"WHEN '{periodo}' THEN j.salary_min * {fattore}"
        for periodo, (fattore, _, _) in _PERIODI.items()
    )
    annualizza_max = " ".join(
        f"WHEN '{periodo}' THEN j.salary_max * {fattore}"
        for periodo, (fattore, _, _) in _PERIODI.items()
    )
    guardie = " OR ".join(
        f"(lower(j.salary_period) = '{periodo}' "
        f"AND COALESCE(j.salary_min, j.salary_max) BETWEEN {minimo} AND {massimo} "
        f"AND COALESCE(j.salary_max, j.salary_min) BETWEEN {minimo} AND {massimo})"
        for periodo, (_, minimo, massimo) in _PERIODI.items()
    )
    periodi = ", ".join(f"'{periodo}'" for periodo in _PERIODI)
    return f"""
        WITH annualizzati AS (
            SELECT upper(btrim(j.country)) AS country,
                   upper(btrim(j.salary_currency)) AS currency,
                   btrim(x.family) AS family,
                   COALESCE(lower(NULLIF(btrim(j.seniority), '')), '') AS seniority,
                   j.id AS job_id,
                   j.platform_id || E'\\x1f' || j.slug AS company_id,
                   CASE lower(j.salary_period) {annualizza_min} END AS min_annuo,
                   CASE lower(j.salary_period) {annualizza_max} END AS max_annuo
              FROM ats_jobs j
              JOIN job_classifications x ON x.job_id = j.id
             WHERE j.expired_at IS NULL
               AND NULLIF(btrim(j.country), '') IS NOT NULL
               AND upper(btrim(j.salary_currency)) ~ '^[A-Z]{{3}}$'
               AND NULLIF(btrim(x.family), '') IS NOT NULL
               AND lower(j.salary_period) IN ({periodi})
               AND (j.salary_min IS NOT NULL OR j.salary_max IS NOT NULL)
               AND (j.salary_min IS NULL OR j.salary_max IS NULL OR
                    (j.salary_min <= j.salary_max AND j.salary_max <= j.salary_min * 4))
               AND ({guardie})
        ), osservati AS (
            SELECT country, currency, family, seniority, job_id, company_id,
                   CASE WHEN min_annuo IS NOT NULL AND max_annuo IS NOT NULL
                        THEN sqrt(min_annuo * max_annuo)
                        ELSE COALESCE(min_annuo, max_annuo) END AS annuo
              FROM annualizzati
        ), campioni AS (
            SELECT country, currency, family, seniority, job_id, company_id, annuo
              FROM osservati
             WHERE seniority <> ''
            UNION ALL
            SELECT country, currency, family, '' AS seniority,
                   job_id, company_id, annuo
              FROM osservati
        )
        SELECT country, currency, family, seniority, company_id, annuo
          FROM campioni
         ORDER BY country, currency, family, seniority, company_id, annuo, job_id
    """


SQL_OSSERVATI = _query_osservati()


def _colonna_manca(c, tabella: str, colonna: str) -> bool:
    """Evita il lock esclusivo di ALTER TABLE quando la colonna esiste gia'."""
    return c.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = %s AND column_name = %s",
        (tabella, colonna),
    ).fetchone() is None


def _percentile(ordinati: list[float], quantile: float) -> float:
    """Equivalente deterministico di percentile_cont su valori ordinati."""
    posizione = (len(ordinati) - 1) * quantile
    basso = math.floor(posizione)
    alto = math.ceil(posizione)
    if basso == alto:
        return ordinati[basso]
    peso = posizione - basso
    return ordinati[basso] * (1 - peso) + ordinati[alto] * peso


def _trim_log(osservati: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Applica entrambi i recinti robusti, MAD e IQR, ai logaritmi."""
    logati = [
        ((company_id, valore), math.log(valore)) for company_id, valore in osservati
    ]
    ordinati = sorted(logaritmo for _, logaritmo in logati)
    q1 = _percentile(ordinati, 0.25)
    mediana = _percentile(ordinati, 0.50)
    q3 = _percentile(ordinati, 0.75)
    mad = _percentile(sorted(abs(valore - mediana) for valore in ordinati), 0.50)
    limite_mad = 3 * 1.4826 * mad
    iqr = q3 - q1
    minimo_iqr = q1 - 1.5 * iqr
    massimo_iqr = q3 + 1.5 * iqr
    return [
        osservazione
        for osservazione, logaritmo in logati
        if abs(logaritmo - mediana) <= limite_mad
        and minimo_iqr <= logaritmo <= massimo_iqr
    ]


def _campione_valido(n: int, companies: int) -> bool:
    return n >= MIN_ANNUNCI and companies >= MIN_AZIENDE


def _cella(osservati: list[tuple[str, float]]) -> tuple[int, int, int, int, int] | None:
    trattenuti = _trim_log(osservati)
    companies = len({company_id for company_id, _ in trattenuti})
    if not _campione_valido(len(trattenuti), companies):
        return None
    valori = sorted(valore for _, valore in trattenuti)
    return (
        round(_percentile(valori, 0.25)),
        round(_percentile(valori, 0.50)),
        round(_percentile(valori, 0.75)),
        len(trattenuti),
        companies,
    )


def _costruisci_celle(righe: Iterable[tuple]) -> Iterable[tuple]:
    """Costruisce celle isolate su tutti e quattro gli assi, valuta compresa."""
    for chiave, gruppo in groupby(righe, key=lambda riga: riga[:4]):
        osservati = [(riga[4], float(riga[5])) for riga in gruppo]
        cella = _cella(osservati)
        if cella is not None:
            yield (*chiave, *cella)


def aggiorna(dsn: str) -> dict:
    # La tabella pubblica viene toccata solo dopo aver completato lo staging:
    # commit o rollback lasciano ai lettori sempre una versione intera.
    with psycopg.connect(dsn, autocommit=False) as c:
        c.execute(_SQL_CREA)
        if _colonna_manca(c, "stipendi_benchmark", "companies"):
            c.execute(
                "ALTER TABLE stipendi_benchmark "
                "ADD COLUMN companies int NOT NULL DEFAULT 0"
            )
        c.execute(_SQL_STAGING)
        celle = 0
        with c.cursor() as scrittura:
            batch = []
            with c.cursor(name="nivult_benchmark_salari") as lettura:
                lettura.execute(SQL_OSSERVATI)
                for riga in _costruisci_celle(lettura):
                    batch.append(riga)
                    if len(batch) == _BATCH:
                        scrittura.executemany(_SQL_SCRIVI_STAGING, batch)
                        celle += len(batch)
                        batch.clear()
            if batch:
                scrittura.executemany(_SQL_SCRIVI_STAGING, batch)
                celle += len(batch)
        c.execute("DELETE FROM stipendi_benchmark")
        c.execute(_SQL_SWAP)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("ANALYZE stipendi_benchmark")
    log.info(
        "benchmark: %d celle (post-trimming N>=%d, K>=%d)",
        celle,
        MIN_ANNUNCI,
        MIN_AZIENDE,
    )
    return {"celle": celle}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    dsn = os.environ.get(
        "ATS_DATABASE_URL", "postgresql://giusepperanno@127.0.0.1:5432/nivult_ats"
    )
    print(aggiorna(dsn))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
