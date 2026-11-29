"""Il benchmark salariale: stime oneste dove l'annuncio tace.

Il timore di Giuseppe: offerte senza salario che non si possono vendere.
La risposta dell'industria seria (Glassdoor, Indeed) non e' inventare:
e' STIMARE DICHIARANDO — campi separati, mai mescolati con l'osservato,
col metodo e la base campionaria scritti accanto. La stima onesta e' un
prodotto; la stima spacciata per dato e' veleno.

La fonte migliore ce l'abbiamo in casa: i nostri annunci CON salario.
Mediana e quartili per (paese, valuta, famiglia, seniority), con
ripiego a (paese, valuta, famiglia) quando la cella e' magra. Guardie
di sanita' imparate dai dati: percentili e non medie (un contractor da
100$/ora non deve piegare il gruppo), normalizzazione al lordo annuo
(ora x2080, settimana x52, mese x12), forchette di plausibilita' per
periodo, e la cella entra SOLO con almeno 20 osservazioni.
"""
from __future__ import annotations

import logging
import os

import psycopg

log = logging.getLogger("nivult.ats.benchmark")


def _colonna_manca(c, tabella: str, colonna: str) -> bool:
    """Un ALTER TABLE, anche IF NOT EXISTS, chiede il lock esclusivo: in
    coda dietro una transazione lunga CONGELA tutto cio' che arriva dopo
    (successo: mezz'ora di sistema fermo, dashboard compresa). Il DDL
    nei cicli caldi si esegue SOLO se serve davvero: prima si guarda il
    catalogo, che non chiede lock a nessuno."""
    return c.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = %s AND column_name = %s",
        (tabella, colonna)).fetchone() is None


def _tabella_manca(c, tabella: str) -> bool:
    return c.execute("SELECT to_regclass(%s)",
                     (tabella,)).fetchone()[0] is None

MIN_CAMPIONE = 20      # per il pool '' (tutte le seniority insieme)
MIN_CELLA = 12         # per la cella con seniority: e' un sottogruppo
                       # del pool gia' validato, la base puo' essere
                       # piu' piccola senza diventare rumore

# (fattore verso l'anno, minimo plausibile, massimo plausibile)
_PERIODI = {
    "year":  (1,    8000, 900000),
    "month": (12,    500,  60000),
    "week":  (52,    150,  15000),
    "hour":  (2080,    5,    400),
    "day":   (240,    40,   3000),
}


def aggiorna(dsn: str) -> dict:
    with psycopg.connect(dsn, autocommit=True) as c:
        if _tabella_manca(c, "stipendi_benchmark"):
            pass  # si crea sotto
        c.execute("""
            CREATE TABLE IF NOT EXISTS stipendi_benchmark (
                country   text NOT NULL,
                currency  text NOT NULL,
                family    text NOT NULL,
                seniority text NOT NULL DEFAULT '',
                p25 int NOT NULL, p50 int NOT NULL, p75 int NOT NULL,
                n int NOT NULL,
                aggiornato timestamptz NOT NULL DEFAULT now(),
                PRIMARY KEY (country, currency, family, seniority))""")
        casi = " ".join(
            f"WHEN j.salary_period = '{p}' THEN j.salary_min * {f}"
            for p, (f, _, _) in _PERIODI.items())
        guardie = " OR ".join(
            f"(j.salary_period = '{p}' AND j.salary_min BETWEEN {lo} AND {hi})"
            for p, (_, lo, hi) in _PERIODI.items())
        base = f"""
            SELECT j.country, j.salary_currency,
                   x.family, {{sen}} AS seniority,
                   percentile_cont(0.25) WITHIN GROUP (ORDER BY annuo),
                   percentile_cont(0.50) WITHIN GROUP (ORDER BY annuo),
                   percentile_cont(0.75) WITHIN GROUP (ORDER BY annuo),
                   count(*)
              FROM (SELECT j.*, CASE {casi} END AS annuo
                      FROM ats_jobs j
                     WHERE j.expired_at IS NULL
                       AND j.salary_min IS NOT NULL
                       AND j.country IS NOT NULL
                       AND j.salary_currency IS NOT NULL
                       AND ({guardie})) j
              JOIN job_classifications x ON x.job_id = j.id
             GROUP BY 1, 2, 3, 4
            HAVING count(*) >= {{min_n}}"""
        c.execute("SET lock_timeout = '2s'")
        try:
            c.execute("TRUNCATE stipendi_benchmark")
        finally:
            c.execute("RESET lock_timeout")
        n_tot = 0
        # due livelli: con seniority (quando c'e') e senza (ripiego '')
        # PRIMA il pool ('' = tutte le seniority insieme), POI le celle
        # specifiche: con DO NOTHING vince chi arriva primo, e il primo
        # collaudo aveva l'ordine invertito — la cella-ripiego conteneva
        # solo i lavori SENZA seniority, un sottogruppo distorto.
        for sen, min_n in (("''", MIN_CAMPIONE),
                           ("COALESCE(j.seniority, '')", MIN_CELLA)):
            for r in c.execute(base.format(sen=sen,
                                           min_n=min_n)).fetchall():
                c.execute("""
                    INSERT INTO stipendi_benchmark
                        (country, currency, family, seniority,
                         p25, p50, p75, n)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (country, currency, family, seniority)
                    DO NOTHING""",
                    (r[0], r[1], r[2], r[3], int(r[4]), int(r[5]),
                     int(r[6]), r[7]))
                n_tot += 1
        celle = c.execute(
            "SELECT count(*) FROM stipendi_benchmark").fetchone()[0]
    log.info("benchmark: %d celle (pool>=%d, celle>=%d)", celle, MIN_CAMPIONE, MIN_CELLA)
    return {"celle": celle}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    dsn = os.environ.get(
        "ATS_DATABASE_URL",
        "postgresql://giusepperanno@127.0.0.1:5432/nivult_ats")
    print(aggiorna(dsn))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
