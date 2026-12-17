"""Insieme sicuro STRETTO4 (17/12/2026): stretto3 senza le offerte dubbie.

Per ogni offerta di stretto3 che perderebbe una regione/citta' storica
(valore attuale non sostituito dal resolver) si applica
`classifica_valore_geo` di ripara_paese_stati.py: coerente (conservata),
altro paese / spazzatura (tolta, con prova), dubbia (l'INTERA offerta esce).
Esce anche `casa-intensivpflegedienst.de`. Sola lettura di file, nessun DB.
Uso: python scripts/insieme_sicuro_stretto4.py
"""
from __future__ import annotations

import csv
import gzip
import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from insieme_sicuro_stretto3 import BASE, DIAG, scrivi_gz_deterministico, sha256_file  # noqa: E402

from nivult.ats.geonames import configura_snapshot, resolver_globale  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "ripara_paese_stati", ROOT / "scripts/migrazioni/2026-12-14/ripara_paese_stati.py")
rp = importlib.util.module_from_spec(spec)
sys.modules["ripara_paese_stati"] = rp
spec.loader.exec_module(rp)

SNAPSHOT = "/opt/nivult/wave3-snapshots/geonames.sqlite3"
DOMINIO_ESCLUSO = "casa-intensivpflegedienst.de"
LOGS = ROOT / ".kimi-logs/gennaio"
S3 = BASE / "insieme-sicuro-stretto3-20261217.txt.gz"
OUT = BASE / "insieme-sicuro-stretto4-20261217.txt.gz"
META = BASE / "insieme-sicuro-stretto4-meta-20261217.json"
CLASSI_CSV = {rp.ESITO_SPAZZATURA: "paesi5-spazzatura.csv",
              rp.ESITO_ALTRO_PAESE: "paesi5-tolte-provate.csv",
              rp.ESITO_DUBBIO: "paesi5-dubbie.csv"}


def main() -> None:
    import duckdb
    configura_snapshot(SNAPSHOT)
    resolver = resolver_globale()
    with gzip.open(S3, "rt", encoding="utf-8") as f:
        ids3 = sorted({r.strip() for r in f if r.strip()})
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'; SET threads=1")
    con.execute("CREATE TABLE s3 (job_id VARCHAR PRIMARY KEY)")
    con.executemany("INSERT INTO s3 VALUES (?)", [(j,) for j in ids3])
    rows = con.execute(f"""
        SELECT r.job_id, r.prev_country, r.new_country, r.prev_state, r.new_state,
               r.prev_city, r.new_city, d.slug_dominio
          FROM read_parquet('{DIAG / "riparazioni.parquet"}') r JOIN s3 USING (job_id)
          LEFT JOIN read_parquet('{DIAG / "dettagli.parquet"}') d USING (job_id)""").fetchall()
    if len(rows) != len(ids3):
        raise SystemExit(f"righe {len(rows)} != stretto3 {len(ids3)}")
    conteggi: dict[str, Counter] = {k: Counter() for k in CLASSI_CSV}
    coerenti = Counter()
    cache: dict = {}
    dubbie_ids: set[str] = set()
    casa_ids: set[str] = set()
    for jid, pc, nc, ps, ns, pcity, ncity, dom in rows:
        jid = str(jid)
        if dom == DOMINIO_ESCLUSO:
            casa_ids.add(jid)
        st_row = resolver._stato(ns, nc) if ns and nc else None
        for campo, prev, new in (("state", ps, ns), ("city", pcity, ncity)):
            if not prev or new is not None or not nc:
                continue
            k = (campo, prev, pc, nc, st_row["geonameid"] if st_row is not None else None)
            if k not in cache:
                cache[k] = rp.classifica_valore_geo(resolver, nc, pc, prev, campo=campo,
                                                    st_row=st_row)
            esito, motivo = cache[k]
            if esito == rp.ESITO_COERENTE:
                coerenti[campo] += 1
                continue
            conteggi[esito][(prev, campo, pc, nc, motivo)] += 1
            if esito == rp.ESITO_DUBBIO:
                dubbie_ids.add(jid)
    for esito, nome in CLASSI_CSV.items():
        with open(LOGS / nome, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["valore", "campo", "paese_vecchio", "paese_nuovo", "offerte", "motivo"])
            for (v, campo, pc, nc, motivo), n in sorted(
                    conteggi[esito].items(), key=lambda x: -x[1]):
                w.writerow([v, campo, pc, nc, n, motivo])
    esclusi = dubbie_ids | casa_ids
    ids4 = [j for j in ids3 if j not in esclusi]
    scrivi_gz_deterministico(OUT, ids4)
    meta = {
        "data": "2026-12-17", "versione": "stretto4",
        "stretto3": str(S3), "sha256_stretto3": sha256_file(S3), "job_stretto3": len(ids3),
        "escluse_dubbie": len(dubbie_ids), "escluso_dominio": len(casa_ids),
        "dominio": DOMINIO_ESCLUSO, "sovrapposte": len(dubbie_ids & casa_ids),
        "job_stretto4": len(ids4), "sha256_stretto4": sha256_file(OUT),
        "quadratura": len(ids4) + len(esclusi) == len(ids3),
        "valori_coerenti_conservati_offerte": dict(coerenti),
        "offerte_con_valore_per_esito": {
            e: sum(conteggi[e].values()) for e in CLASSI_CSV},
        "valori_distinti_per_esito": {e: len(conteggi[e]) for e in CLASSI_CSV},
        "nota": "offerte_con_valore_per_esito conta coppie offerta-campo, non offerte distinte",
    }
    META.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
