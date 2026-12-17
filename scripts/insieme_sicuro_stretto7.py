"""Insieme sicuro STRETTO7 e PIANI (17/12/2026, giro paesi8). Sola lettura di
file, nessun DB.

Stretto6 (regole del giro 7) piu' le esclusioni del capocantiere
(`esclusione_giro8`): sigla del paese vecchio dopo un suo stato, GB->US senza
stato USA ne' sigla, due paesi diversi col vecchio fra loro. Scrive i PIANI che
`ripara_paese_stati.py --conferma --piano --sha256` applica riga per riga:
un JSONL gz per gruppo con job_id, regola, prima/dopo di paese, regione, citta'.
Il «dopo» e' il valore rivisto: nuovo se il resolver ne da' uno diverso,
altrimenti il vecchio se coerente, altrimenti vuoto (le dubbie escono).
Uso: python scripts/insieme_sicuro_stretto7.py
"""
from __future__ import annotations

import csv
import gzip
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from insieme_sicuro_stretto3 import BASE, DIAG, sha256_file
from insieme_sicuro_stretto6 import DOMINIO_ESCLUSO, LOGS, S3, SNAPSHOT, _feed_valido, rp
from nivult.ats.geonames import configura_snapshot, resolver_globale

DATA = "20261217"
PIANO_FEED = BASE / f"piano-paesi-feed-{DATA}.jsonl.gz"
PIANO_LOC = BASE / f"piano-paesi-localita-{DATA}.jsonl.gz"
META = BASE / f"piano-paesi-meta-{DATA}.json"


def scrivi_piano(percorso: Path, voci: list[dict]) -> dict:
    with percorso.open("wb") as raw, gzip.GzipFile(filename="", mode="wb",
                                                   fileobj=raw, mtime=0) as gz:
        for v in voci:
            gz.write((json.dumps(v, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
    meta = {"file": percorso.name, "sha256": sha256_file(percorso), "righe": len(voci)}
    Path(str(percorso) + ".meta.json").write_text(json.dumps(meta, indent=2))
    return meta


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
        SELECT r.job_id, r.regola, r.location, r.paese_raw, r.prev_country, r.new_country,
               r.prev_state, r.new_state, r.prev_city, r.new_city, d.slug_dominio
          FROM read_parquet('{DIAG / "riparazioni.parquet"}') r JOIN s3 USING (job_id)
          LEFT JOIN read_parquet('{DIAG / "dettagli.parquet"}') d USING (job_id)""").fetchall()
    if len(rows) != len(ids3):
        raise SystemExit(f"righe {len(rows)} != stretto3 {len(ids3)}")
    cache: dict = {}
    esclusi: dict[str, str] = {}
    escl_g: Counter = Counter()
    voci: dict[str, dict] = {}
    for jid, regola, loc, praw, pc, nc, ps, ns, pcity, ncity, dom in rows:
        jid = str(jid)
        if dom == DOMINIO_ESCLUSO:
            esclusi[jid] = "dominio"
            continue
        if (regola or "").startswith("R1") and not _feed_valido(praw):
            kt = ("terr", loc, nc)
            if kt not in cache:
                cache[kt] = rp.territorio_provato(resolver, loc, nc)
            if not cache[kt]:
                esclusi[jid] = "territorio_non_provato"
                continue
            k = ("nome", loc, pc)
            if k not in cache:
                cache[k] = rp.nome_solo_del_vecchio(resolver, loc, pc)
            if cache[k] is not None:
                esclusi[jid] = "nome_solo"
                continue
        fv = _feed_valido(praw)
        kg = ("g8", loc, pc, nc, fv)
        if kg not in cache:
            cache[kg] = rp.esclusione_giro8(resolver, loc, pc, nc, feed_valido=fv)
        if cache[kg] is not None:
            esclusi[jid] = cache[kg]
            escl_g[(loc, pc, nc, cache[kg])] += 1
            continue
        st_row = resolver._stato(ns, nc) if ns and nc else None
        dopo = {"state": ns, "city": ncity}
        dubbia = False
        for campo, prev, new in (("state", ps, ns), ("city", pcity, ncity)):
            if not prev or not nc or (new is not None and new != prev):
                continue
            k = (campo, prev, pc, nc, st_row["geonameid"] if st_row is not None else None)
            if k not in cache:
                cache[k] = rp.classifica_valore_geo(resolver, nc, pc, prev, campo=campo,
                                                    st_row=st_row)
            esito, _motivo = cache[k]
            if esito == rp.ESITO_DUBBIO:
                dubbia = True
            dopo[campo] = prev if esito == rp.ESITO_COERENTE else None
        if dubbia:
            esclusi[jid] = "dubbia"
            continue
        voci[jid] = {"job_id": jid, "regola": regola,
                     "prima": {"country": pc, "state": ps, "city": pcity},
                     "dopo": {"country": nc, "state": dopo["state"], "city": dopo["city"]}}
    feed = [voci[j] for j in ids3 if j in voci and voci[j]["regola"] == "R5_feed_raw"]
    loc_v = [voci[j] for j in ids3 if j in voci and voci[j]["regola"] != "R5_feed_raw"]
    m_feed = scrivi_piano(PIANO_FEED, feed)
    m_loc = scrivi_piano(PIANO_LOC, loc_v)
    with open(LOGS / "paesi8-escluse-g.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["localita", "paese_vecchio", "paese_nuovo", "motivo", "offerte"])
        for (loc, pc, nc, mot), n in sorted(escl_g.items(), key=lambda x: (-x[1], str(x[0]))):
            w.writerow([loc, pc, nc, mot, n])
    per_motivo = Counter(esclusi.values())
    meta = {"data": "2026-12-17", "versione": "stretto7-piani",
            "stretto3": str(S3), "sha256_stretto3": sha256_file(S3), "job_stretto3": len(ids3),
            "piano_feed": m_feed, "piano_localita": m_loc,
            "escluse_per_motivo": dict(per_motivo), "escluse": len(esclusi),
            "quadratura": len(feed) + len(loc_v) + len(esclusi) == len(ids3),
            "dopo_uguale_prima_regione": sum(v["dopo"]["state"] == v["prima"]["state"]
                                             for v in voci.values()),
            "dopo_uguale_prima_citta": sum(v["dopo"]["city"] == v["prima"]["city"]
                                           for v in voci.values())}
    META.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
