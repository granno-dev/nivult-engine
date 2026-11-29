"""Lingua del testo degli annunci, rilevata offline con esito fail-closed.

`lang` descrive soltanto la lingua in cui l'annuncio e' scritto. Le lingue
richieste al candidato restano un dato separato, estratte da
`lingue_richieste`: «fluent German required» in un testo inglese non cambia
quindi `lang` in `de`. Testi brevi, ambigui o misti producono NULL.
"""
from __future__ import annotations

import logging
import os

import psycopg

from nivult.ats import language_detector

log = logging.getLogger("nivult.ats.lingua")


def rileva(testo: str) -> str | None:
    """Il codice ISO 639-1 del testo, oppure None se il detector e' incerto."""
    return language_detector.rileva(testo)


def estrai(titolo: str, descrizione: str) -> str | None:
    """Estrae solo la lingua della descrizione, mai quella richiesta."""
    return language_detector.rileva(descrizione or "")


_DESCR_SQL = "coalesce((SELECT v FROM unnest(ARRAY[raw->>'description', raw->>'content', raw->>'descriptionHtml', raw->>'descriptionPlain', raw->>'externalDescription', raw->>'jobDescription', raw->>'job_description', raw->>'Job_Description', raw->>'body', raw->>'content_html', raw->>'description_html', raw->>'descriptionBody', raw->>'text', raw->'_jobposting'->>'description', raw->>'ShortDescriptionStr']) v WHERE length(v) >= 80 LIMIT 1), '')"


def arricchisci(dsn: str, limite: int = 100000) -> dict:
    stats = {"esaminate": 0, "riempite": 0, "incerte": 0}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute(f"""
            SELECT id, title, {_DESCR_SQL}
              FROM ats_jobs
             WHERE expired_at IS NULL AND lang IS NULL
               AND lang_at IS NULL
               AND length({_DESCR_SQL}) >= 120
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (limite,)).fetchall()
        def scrivi(lotto: list) -> None:
            # in ordine di id e a lotti corti: i demoni toccano le stesse
            # righe, e due scritture in ordini diversi si incastrano
            # (deadlock visto al primo collaudo). Un tentativo di riserva.
            lotto.sort(key=lambda r: r[1])
            for _ in range(2):
                try:
                    c.cursor().executemany(
                        "UPDATE ats_jobs SET lang=%s, lang_at=now() "
                        "WHERE id=%s", lotto)
                    return
                except psycopg.errors.DeadlockDetected:
                    log.warning("deadlock, riprovo il lotto")
            raise RuntimeError("lotto lingua bloccato due volte")

        lotto = []
        for jid, titolo, descr in righe:
            stats["esaminate"] += 1
            lingua = estrai(titolo or "", descr)
            if lingua:
                stats["riempite"] += 1
            else:
                stats["incerte"] += 1
            lotto.append((lingua, jid))
            if len(lotto) >= 300:
                scrivi(lotto)
                lotto = []
        if lotto:
            scrivi(lotto)
    log.info("lingua: %s", stats)
    return stats


def main(argv: list[str] | None = None) -> int:
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="nivult.ats.lingua")
    ap.add_argument("--limite", type=int, default=100000)
    args = ap.parse_args(argv)
    dsn = os.environ.get(
        "ATS_DATABASE_URL",
        "postgresql://giusepperanno@127.0.0.1:5432/nivult_ats")
    print(arricchisci(dsn, args.limite))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
