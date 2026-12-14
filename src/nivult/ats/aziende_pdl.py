"""People Data Labs, Free Company Dataset (CC BY 4.0): ~22 milioni di
aziende con dominio, LinkedIn, settore, fascia di dipendenti, anno di
fondazione, sede. Gira sul N5, dove sta il lago dati; su Hetzner arriva
solo cio' che si aggancia ai datori che seguiamo.

Due passi:
  --lago      il JSON-lines gzip (2,6 GB, 6,4 GB decompresso) diventa un
              Parquet tipizzato in /opt/nivult/lago/pdl/aziende.parquet,
              col dominio normalizzato (senza www, minuscolo). DuckDB lo
              fa in streaming: non serve tenerlo in RAM.
  --aggancia  prende da Hetzner i nostri domini (company_domains, e
              site_domain/logo_domain dei tenant), li incrocia col Parquet
              e scrive su Hetzner la tabella `aziende_pdl` (una riga per
              dominio). Il match e' SOLO per dominio: il 35% delle righe
              PDL non ha website e non si aggancia — meglio niente che
              un omonimo fra 22 milioni.

Il paese in PDL e' un nome esteso in inglese («italy»): si traduce in ISO2
con geonamescache (gia' dipendenza del motore). Attribuzione richiesta
dalla licenza: «People Data Labs, Free Company Dataset, CC BY 4.0» —
sta in `aziende_pdl.fonte`.

    python -m nivult.ats.aziende_pdl --lago
    python -m nivult.ats.aziende_pdl --aggancia
    python -m nivult.ats.aziende_pdl --stato
    python -m nivult.ats.aziende_pdl --carica-schede recupero.csv             # DRY-RUN
    python -m nivult.ats.aziende_pdl --carica-schede recupero.csv --conferma --backup-file <dump>
    python -m nivult.ats.aziende_pdl --annulla-schede                          # DRY-RUN

  --carica-schede/--annulla-schede: caricamento chirurgico delle schede
  recuperate (specchi orfani, Variante B 14/12/2026). Il CSV ha le stesse
  colonne (stesso ordine) del COPY di --aggancia; la colonna fonte del file
  deve essere l'attribuzione PDL attesa, perche' su Postgres il campo fonte
  della riga caricata ospita il MARCATORE di rollback (default
  pdl:recupero-20261214): --annulla-schede cancella solo le righe con quel
  marcatore. Il marcatore sostituisce l'attribuzione per-iscrizione: quella
  resta dichiarata a livello di dataset dal build/export, come per tutte le
  righe PDL (un --aggancia futuro riscrive comunque la tabella per intero).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import logging
import os
import time
from pathlib import Path

import psycopg

from nivult.ats import gleif_merge
from nivult.ats.jsonld import _dsn
from nivult.domain_guard import normalize_company_domain

log = logging.getLogger("nivult.ats.aziende_pdl")

LAGO = os.environ.get("NIVULT_LAGO", "/opt/nivult/lago")
GREZZO = os.path.join(LAGO, "pdl", "free_company_dataset.json.gz")
PARQUET = os.path.join(LAGO, "pdl", "aziende.parquet")
FONTE = "People Data Labs, Free Company Dataset, CC BY 4.0"

# Versione del dataset grezzo in uso (dump sull'N5): NON era registrata da
# nessuna parte (11/12/2026): da aggiornare a ogni re-download. Il build la
# propaga in staging/report di pdl_merge e nel manifest degli export
# (chiave `dataset` dentro la voce PDL di third_party_attributions).
DATASET = {
    "file": "free_company_dataset.json.gz",
    "size_bytes": 2_646_672_434,
    "downloaded_at": "2026-09-13",
}


def _duck(memoria: str = "6GB", thread: int = 4):
    import duckdb
    con = duckdb.connect()
    con.create_function(
        "nivult_company_domain", normalize_company_domain,
        parameters=["VARCHAR"], return_type=str, null_handling="SPECIAL")
    con.execute(f"SET memory_limit='{memoria}'"); con.execute(f"SET threads={thread}")
    con.execute(f"SET temp_directory='{os.path.join(LAGO, 'tmp')}'")
    os.makedirs(os.path.join(LAGO, "tmp"), exist_ok=True)
    return con


def lago(memoria: str = "6GB", thread: int = 4) -> dict:
    """JSON-lines gzip -> Parquet tipizzato, dominio normalizzato."""
    t0 = time.time()
    con = _duck(memoria, thread)
    con.execute(f"""
        COPY (
          SELECT id, name AS nome, founded::INTEGER AS fondata, size AS fascia,
                 locality AS localita, region AS regione, country AS paese_nome,
                 industry AS settore, linkedin_url,
                 website AS sito,
                 nivult_company_domain(website) AS dominio
          FROM read_json('{GREZZO}', format='newline_delimited', compression='gzip',
                         columns={{'id':'VARCHAR','website':'VARCHAR','name':'VARCHAR','founded':'VARCHAR','size':'VARCHAR',
                                  'locality':'VARCHAR','region':'VARCHAR','country':'VARCHAR','industry':'VARCHAR','linkedin_url':'VARCHAR'}},
                         ignore_errors=true, maximum_object_size=1048576)
        ) TO '{PARQUET}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 500000)
    """)
    righe, con_dominio = con.execute(f"SELECT count(*), count(dominio) FROM '{PARQUET}'").fetchone()
    return {"righe": righe, "con_dominio": con_dominio, "parquet_mb": os.path.getsize(PARQUET) // 1048576,
            "minuti": round((time.time() - t0) / 60, 1)}


def _iso2() -> dict[str, str]:
    """nome inglese minuscolo -> ISO2, con qualche alias che PDL usa."""
    import geonamescache
    gc = geonamescache.GeonamesCache()
    m = {v["name"].lower(): k for k, v in gc.get_countries().items()}
    m.update({"united states": "US", "united kingdom": "GB", "russia": "RU", "south korea": "KR", "czechia": "CZ",
              "czech republic": "CZ", "vietnam": "VN", "iran": "IR", "taiwan": "TW", "macedonia": "MK",
              "north macedonia": "MK", "moldova": "MD", "bolivia": "BO", "venezuela": "VE", "syria": "SY",
              "laos": "LA", "brunei": "BN", "tanzania": "TZ", "côte d'ivoire": "CI", "ivory coast": "CI",
              "hong kong": "HK", "macau": "MO", "palestine": "PS", "kosovo": "XK", "türkiye": "TR", "turkey": "TR",
              "the netherlands": "NL", "netherlands": "NL", "cape verde": "CV", "swaziland": "SZ", "eswatini": "SZ"})
    return m


def sql_scegli_righe(relazione: str) -> str:
    """La deduplica per dominio: quale riga PDL vince fra i doppioni
    (filiali, www/bare, schede parziali). Fix 13/12/2026 (decisione 1,
    caso landor.com): la fascia si ordina per VALORE NUMERICO — col vecchio
    `fascia DESC` lessicografico '51-200' batteva '501-1000' e '1-10'
    batteva '10001+' — e uno stub SENZA paese non batte mai una scheda con
    paese, qualsiasi sia la pienezza: e' lo stub PDL (paese/citta' NULL)
    che aveva soppiantato schede complete. Riga unica per dominio, scelta
    deterministica (id come spareggio)."""
    return f"""
        WITH p AS (
          SELECT *, (fondata IS NOT NULL)::INT + (settore IS NOT NULL)::INT
                    + (localita IS NOT NULL)::INT + (paese_nome IS NOT NULL)::INT AS pieni,
                 try_cast(regexp_replace(fascia, '[^0-9].*$', '') AS INTEGER) AS fascia_num
            FROM {relazione}
        )
        SELECT dominio, id, nome, fondata, fascia, localita, regione, paese_nome,
               settore, linkedin_url
          FROM (SELECT *, row_number() OVER (
                  PARTITION BY dominio
                  ORDER BY (paese_nome IS NOT NULL)::INT DESC,
                           pieni DESC,
                           fascia_num DESC NULLS LAST,
                           id) AS rn
                  FROM p)
        WHERE rn = 1
    """


def aggancia(dsn: str, memoria: str = "6GB", thread: int = 4) -> dict:
    t0 = time.time()
    con = _duck(memoria, thread)
    with psycopg.connect(dsn) as c:
        nostri = {r[0] for r in c.execute("SELECT domain FROM company_domains")}
        nostri |= {r[0] for r in c.execute("SELECT site_domain FROM ats_companies WHERE site_domain IS NOT NULL")}
        nostri |= {r[0] for r in c.execute("SELECT logo_domain FROM ats_companies WHERE logo_domain IS NOT NULL")}
        nostri |= {r[0] for r in c.execute("SELECT dominio FROM bilanci WHERE dominio IS NOT NULL")}
    nostri = {d for d in map(normalize_company_domain, nostri) if d}
    con.execute("CREATE TABLE nostri (dominio VARCHAR)")
    con.executemany("INSERT INTO nostri VALUES (?)", [(d,) for d in nostri])
    righe = con.execute(
        sql_scegli_righe("'{PARQUET}' a JOIN nostri n USING (dominio)")
    ).fetchall()
    iso = _iso2()
    with psycopg.connect(dsn) as c, c.cursor() as cur:
        # si svuota e si riscrive per intero: idempotente, e il Parquet e' la verita'
        cur.execute("TRUNCATE aziende_pdl")
        with cur.copy("COPY aziende_pdl (dominio, pdl_id, nome, fondata, fascia, localita, regione, paese, paese_nome, "
                      "settore, linkedin_url, fonte) FROM STDIN") as cp:
            for dom, pid, nome, fondata, fascia, loc, reg, paese_nome, settore, li in righe:
                cp.write_row((dom, pid, nome, fondata, fascia, loc, reg, iso.get((paese_nome or "").lower()),
                              paese_nome, settore, li, FONTE))
        # il nome vero e il paese dove ci mancano: PDL li ha per tutti i suoi
        cur.execute("""UPDATE company_domains d SET company_name = COALESCE(d.company_name, p.nome),
                                                    country = COALESCE(d.country, p.paese)
                       FROM aziende_pdl p WHERE p.dominio = d.domain AND (d.company_name IS NULL OR d.country IS NULL)""")
        riempiti = cur.rowcount
        c.commit()
    return {"nostri_domini": len(nostri), "agganciati": len(righe), "company_domains_riempiti": riempiti,
            "minuti": round((time.time() - t0) / 60, 1)}


def stato(dsn: str) -> None:
    with psycopg.connect(dsn) as c:
        for r in c.execute("SELECT paese, count(*), count(settore), count(fondata) FROM aziende_pdl "
                           "GROUP BY 1 ORDER BY 2 DESC LIMIT 15"):
            print(f"  {r[0]!s:4} {r[1]:7} settore={r[2]:7} fondata={r[3]:7}")
        print("  totale:", c.execute("SELECT count(*) FROM aziende_pdl").fetchone()[0])


# ── carica schede recuperate / annulla (recupero orfani, Variante B) ─────
# Le schede PDL mancanti ricostruite dal parquet lago (tenant orfani col
# Golden senza candidati) si caricano SENZA toccare le righe esistenti:
# INSERT solo dei domini assenti, marcatore nel campo fonte, transazione
# unica. Disciplina identica a pdl_merge applica/annulla: DRY-RUN di default,
# --conferma solo con --backup-file, rollback chirurgico sul marcatore.
MARCA_RECUPERO = "pdl:recupero-20261214"

_COLONNE_CARICA = ("dominio", "pdl_id", "nome", "fondata", "fascia", "localita",
                   "regione", "paese", "paese_nome", "settore", "linkedin_url",
                   "fonte")

_SQL_INSERT_SCHEDA = """
INSERT INTO aziende_pdl (dominio, pdl_id, nome, fondata, fascia, localita,
                         regione, paese, paese_nome, settore, linkedin_url,
                         fonte)
VALUES (%(dominio)s, %(pdl_id)s, %(nome)s, %(fondata)s, %(fascia)s,
        %(localita)s, %(regione)s, %(paese)s, %(paese_nome)s, %(settore)s,
        %(linkedin_url)s, %(marcatore)s)
ON CONFLICT DO NOTHING
"""

_SQL_ANNULLA_SCHEDE = "DELETE FROM aziende_pdl WHERE fonte = %s"


def _leggi_schede_csv(percorso: str) -> list[tuple]:
    """Valida e parsa il CSV delle schede recuperate.

    Formato identico al COPY di --aggancia: intestazione obbligatoria con le
    12 colonne di _COLONNE_CARICA nello stesso ordine, una riga per dominio
    (la deduplica e' a monte, nel recupero). La colonna fonte del file deve
    essere l'attribuzione PDL attesa: su Postgres il campo fonte della riga
    caricata ospita il marcatore, non questo valore. Ritorna tuple senza
    fonte, con dominio normalizzato e fondata convertita in int o None."""
    righe: list[tuple] = []
    visti: set[str] = set()
    with open(percorso, newline="", encoding="utf-8") as f:
        lettore = csv.reader(f)
        try:
            intestazione = next(lettore)
        except StopIteration:
            raise SystemExit(f"file schede vuoto: {percorso}")
        if tuple(intestazione) != _COLONNE_CARICA:
            raise SystemExit(
                f"intestazione inattesa in {percorso}: attese {list(_COLONNE_CARICA)}, "
                f"trovate {intestazione}")
        for n_riga, riga in enumerate(lettore, start=2):
            if not riga or not any(c.strip() for c in riga):
                continue
            if len(riga) != len(_COLONNE_CARICA):
                raise SystemExit(
                    f"riga {n_riga} di {percorso}: {len(riga)} colonne "
                    f"invece di {len(_COLONNE_CARICA)}")
            d = {c: (v.strip() or None) for c, v in zip(_COLONNE_CARICA, riga)}
            if d["fonte"] != FONTE:
                raise SystemExit(
                    f"riga {n_riga} di {percorso}: fonte inattesa {d['fonte']!r} "
                    f"(attesa {FONTE!r}): non e' un file di schede PDL")
            if not d["dominio"]:
                raise SystemExit(f"riga {n_riga} di {percorso}: dominio mancante")
            dominio = normalize_company_domain(d["dominio"])
            if not dominio:
                raise SystemExit(
                    f"riga {n_riga} di {percorso}: dominio non normalizzabile "
                    f"{d['dominio']!r}")
            if dominio in visti:
                raise SystemExit(
                    f"riga {n_riga} di {percorso}: dominio duplicato {dominio}")
            visti.add(dominio)
            fondata = d["fondata"]
            if fondata is not None:
                try:
                    fondata = int(fondata)
                except ValueError:
                    raise SystemExit(
                        f"riga {n_riga} di {percorso}: fondata non numerica "
                        f"{d['fondata']!r}")
            righe.append((dominio, d["pdl_id"], d["nome"], fondata, d["fascia"],
                          d["localita"], d["regione"], d["paese"],
                          d["paese_nome"], d["settore"], d["linkedin_url"]))
    return righe


def _classifica_carica(cur, schede: list[tuple],
                       marcatore: str) -> tuple[dict, set]:
    """Suddivide i domini del file fra gia' marcate (stesso marcatore: skip
    idempotente), gia' presenti con altra fonte (skip: la scheda esistente
    resta l'unica) e da inserire. Solo SELECT."""
    domini = sorted({s[0] for s in schede})
    cur.execute("SELECT dominio, fonte FROM aziende_pdl WHERE dominio = ANY(%s)",
                (domini,))
    fonti: dict[str, set] = {}
    for dominio, fonte in cur.fetchall():
        fonti.setdefault(dominio, set()).add(fonte)
    gia_marcate = {d for d in domini if marcatore in fonti.get(d, set())}
    da_inserire = {d for d in domini if d not in fonti}
    return ({
        "righe_file": len(schede), "domini_file": len(domini),
        "gia_marcate": len(gia_marcate),
        "gia_presenti_altro": len(domini) - len(gia_marcate) - len(da_inserire),
        "da_inserire": len(da_inserire),
    }, da_inserire)


def carica_schede(percorso: str, dsn: str, *, marcatore: str = MARCA_RECUPERO,
                  conferma: bool = False, backup_file: str | None = None) -> dict:
    """Carica in aziende_pdl le schede recuperate da un file CSV.

    DRY-RUN di default: valida il file, conta gia' marcate / gia' presenti /
    da inserire (connessione read-only), non tocca il DB. Con --conferma
    (dopo verifica_backup) inserisce SOLO i domini assenti, in UNICA
    transazione, con ON CONFLICT DO NOTHING: rilanciare lo stesso file con lo
    stesso marcatore non duplica nulla. Ogni riga scritta porta il marcatore
    nel campo fonte, che e' cio' che --annulla-schede cancella."""
    schede = _leggi_schede_csv(percorso)
    if conferma:
        gleif_merge.verifica_backup(backup_file)
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
            con.cursor() as cur:
        prima, da_inserire = _classifica_carica(cur, schede, marcatore)
        eseguito = None
        dopo = None
        if conferma:
            with con.transaction():
                lotti = [{
                    "dominio": s[0], "pdl_id": s[1], "nome": s[2],
                    "fondata": s[3], "fascia": s[4], "localita": s[5],
                    "regione": s[6], "paese": s[7], "paese_nome": s[8],
                    "settore": s[9], "linkedin_url": s[10],
                    "marcatore": marcatore,
                } for s in schede if s[0] in da_inserire]
                cur.executemany(_SQL_INSERT_SCHEDA, lotti)
                eseguito = {"inserite": len(lotti)}
            dopo, _ = _classifica_carica(cur, schede, marcatore)
    report = {
        "conferma": conferma, "marcatore": marcatore,
        "backup_file": backup_file if conferma else None,
        "file": str(percorso), "prima": prima,
        "eseguito": eseguito, "dopo": dopo,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    Path(percorso + ".report.json").write_text(
        json.dumps(report, indent=1, ensure_ascii=False))
    log.info("carica schede (conferma=%s): %s", conferma,
             eseguito if conferma else prima)
    return report


def annulla_schede(dsn: str, *, marcatore: str = MARCA_RECUPERO,
                   conferma: bool = False,
                   backup_file: str | None = None) -> dict:
    """Rollback chirurgico del caricamento: DELETE SOLO delle righe di
    aziende_pdl il cui fonte e' esattamente il marcatore. DRY-RUN di default;
    con --conferma scrive (dopo verifica_backup) in UNICA transazione e
    verifica che il marcatore torni a zero righe."""
    if conferma:
        gleif_merge.verifica_backup(backup_file)
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
            con.cursor() as cur:
        cur.execute("SELECT count(*) FROM aziende_pdl WHERE fonte = %s",
                    (marcatore,))
        prima = cur.fetchone()[0]
        eseguito = None
        dopo = None
        if conferma:
            with con.transaction():
                eseguito = {"cancellate": cur.execute(
                    _SQL_ANNULLA_SCHEDE, (marcatore,)).rowcount}
            cur.execute("SELECT count(*) FROM aziende_pdl WHERE fonte = %s",
                        (marcatore,))
            dopo = cur.fetchone()[0]
            if dopo:
                raise RuntimeError(
                    f"annulla-schede non pulito: {dopo} righe col marcatore "
                    f"residue — STOP")
    report = {
        "conferma": conferma, "marcatore": marcatore,
        "backup_file": backup_file if conferma else None,
        "righe_prima": prima, "eseguito": eseguito, "righe_dopo": dopo,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    log.info("annulla schede (conferma=%s): prima=%s eseguito=%s",
             conferma, prima, eseguito)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="nivult.ats.aziende_pdl", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lago", action="store_true"); ap.add_argument("--aggancia", action="store_true")
    ap.add_argument("--stato", action="store_true")
    ap.add_argument("--carica-schede", metavar="CSV", default=None)
    ap.add_argument("--annulla-schede", action="store_true")
    ap.add_argument("--marcatore", default=MARCA_RECUPERO)
    ap.add_argument("--conferma", action="store_true")
    ap.add_argument("--backup-file", default=None)
    ap.add_argument("--memoria", default="6GB"); ap.add_argument("--thread", type=int, default=4)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    if a.lago:
        print("lago pdl:", lago(a.memoria, a.thread))
    if a.aggancia:
        print("aggancio pdl:", aggancia(_dsn(), a.memoria, a.thread))
    if a.stato:
        stato(_dsn())
    if a.carica_schede:
        print(json.dumps(carica_schede(a.carica_schede, _dsn(), marcatore=a.marcatore,
                                       conferma=a.conferma,
                                       backup_file=a.backup_file),
                         indent=1, ensure_ascii=False))
    if a.annulla_schede:
        print(json.dumps(annulla_schede(_dsn(), marcatore=a.marcatore,
                                        conferma=a.conferma,
                                        backup_file=a.backup_file),
                         indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
