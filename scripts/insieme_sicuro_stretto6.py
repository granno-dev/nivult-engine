"""Insieme sicuro STRETTO6 (17/12/2026, giro paesi7): stretto3 con le regole
del giro 7 di ripara_paese_stati.py. Sola lettura di file, nessun DB.

Differenze da stretto5 (giro 7): `nome_solo_del_vecchio` guarda la localita' INTERA
(segnaposto tolti, dipartimenti FR e CAP non sono nome solo) e i territori
piccoli dedotti dalla sola localita' passano solo con prova (`territorio_provato`);
l'insieme si divide in `-feed` (R5_feed_raw) e `-localita` (R1-R4).
Differenze da stretto4: si riclassifica OGNI regione/citta' precedente che non
e' sostituita da un valore diverso del resolver (anche dove il vecchio parquet
la conservava tale e quale: il buco di stretto4), con la classificazione del
giro 7 (nel dubbio «dubbio», mai «tolto»); escono le offerte la cui localita'
e' un nome solo del paese vecchio senza paese nel feed (`nome_solo_del_vecchio`).
Uso: python scripts/insieme_sicuro_stretto6.py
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
from insieme_sicuro_stretto3 import BASE, DIAG, scrivi_gz_deterministico, sha256_file
from nivult.ats.geonames import configura_snapshot, resolver_globale

spec = importlib.util.spec_from_file_location(
    "ripara_paese_stati", ROOT / "scripts/migrazioni/2026-12-14/ripara_paese_stati.py")
rp = importlib.util.module_from_spec(spec)
sys.modules["ripara_paese_stati"] = rp
spec.loader.exec_module(rp)

SNAPSHOT = "/opt/nivult/wave3-snapshots/geonames.sqlite3"
DOMINIO_ESCLUSO = "casa-intensivpflegedienst.de"
LOGS = ROOT / ".kimi-logs/gennaio"
S3 = BASE / "insieme-sicuro-stretto3-20261217.txt.gz"
OUT = BASE / "insieme-sicuro-stretto6-20261217.txt.gz"
OUT_FEED = BASE / "insieme-sicuro-stretto6-feed-20261217.txt.gz"
OUT_LOC = BASE / "insieme-sicuro-stretto6-localita-20261217.txt.gz"
META = BASE / "insieme-sicuro-stretto6-meta-20261217.json"
CLASSI_CSV = {rp.ESITO_SPAZZATURA: "paesi7-spazzatura.csv",
              rp.ESITO_ALTRO_PAESE: "paesi7-tolte-provate.csv",
              rp.ESITO_DUBBIO: "paesi7-dubbie.csv"}


def _feed_valido(paese_raw: str | None) -> bool:
    if not paese_raw:
        return False
    r = rp.risolvi_paese(paese_raw)
    return r is not None and r.status == "resolved"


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
               r.prev_state, r.new_state, r.prev_city, r.new_city, d.slug_dominio, d.url
          FROM read_parquet('{DIAG / "riparazioni.parquet"}') r JOIN s3 USING (job_id)
          LEFT JOIN read_parquet('{DIAG / "dettagli.parquet"}') d USING (job_id)""").fetchall()
    if len(rows) != len(ids3):
        raise SystemExit(f"righe {len(rows)} != stretto3 {len(ids3)}")
    conteggi: dict[str, Counter] = {k: Counter() for k in CLASSI_CSV}
    coerenti = Counter()
    giudicate_con_new_uguale = Counter()
    cache: dict = {}
    dubbie_ids: set[str] = set()
    casa_ids: set[str] = set()
    nome_solo_ids: set[str] = set()
    nome_solo: Counter = Counter()
    terr_ids: set[str] = set()
    terr: Counter = Counter()
    reg_di: dict[str, str] = {}
    info: dict = {}
    esempio_loc: dict = {}
    esempio: dict = {}
    for jid, regola, loc, praw, pc, nc, ps, ns, pcity, ncity, dom, url in rows:
        jid = str(jid)
        reg_di[jid] = regola or ""
        info[jid] = (loc, pc, nc, url)
        if dom == DOMINIO_ESCLUSO:
            casa_ids.add(jid)
        if (regola or "").startswith("R1") and not _feed_valido(praw):
            kt = ("terr", loc, nc)
            if kt not in cache:
                cache[kt] = rp.territorio_provato(resolver, loc, nc)
            if not cache[kt]:
                terr_ids.add(jid)
                terr[(loc, pc, nc)] += 1
                continue
            k = ("nome", loc, pc)
            if k not in cache:
                cache[k] = rp.nome_solo_del_vecchio(resolver, loc, pc)
            if cache[k] is not None:
                nome_solo_ids.add(jid)
                nome_solo[(loc, pc, nc)] += 1
                esempio.setdefault((loc, pc, nc), url)
        st_row = resolver._stato(ns, nc) if ns and nc else None
        for campo, prev, new in (("state", ps, ns), ("city", pcity, ncity)):
            # riclassifica OGNI valore precedente non sostituito da un valore
            # diverso (anche new == prev: conservato senza giudizio in stretto4)
            if not prev or not nc or (new is not None and new != prev):
                continue
            if new == prev:
                giudicate_con_new_uguale[campo] += 1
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
                    conteggi[esito].items(), key=lambda x: (-x[1], str(x[0]))):
                w.writerow([v, campo, pc, nc, n, motivo])
    with open(LOGS / "paesi7-nome-solo.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["localita", "paese_vecchio", "paese_nuovo", "offerte", "esempio_url"])
        for (loc, pc, nc), n in sorted(nome_solo.items(), key=lambda x: (-x[1], str(x[0]))):
            w.writerow([loc, pc, nc, n, esempio[(loc, pc, nc)]])
    esclusi = dubbie_ids | casa_ids | nome_solo_ids | terr_ids
    ids6 = [j for j in ids3 if j not in esclusi]
    feed = [j for j in ids6 if reg_di[j] == "R5_feed_raw"]
    localita = [j for j in ids6 if reg_di[j] != "R5_feed_raw"]
    altre = Counter(reg_di[j] for j in localita)
    scrivi_gz_deterministico(OUT, ids6)
    scrivi_gz_deterministico(OUT_FEED, feed)
    scrivi_gz_deterministico(OUT_LOC, localita)
    with open(LOGS / "paesi7-territorio-non-provato.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["localita", "paese_vecchio", "paese_nuovo", "offerte"])
        for (loc, pc, nc), n in sorted(terr.items(), key=lambda x: (-x[1], str(x[0]))):
            w.writerow([loc, pc, nc, n])
    coppie_loc: Counter = Counter()
    for j in localita:
        loc, pc, nc, url = info[j]
        coppie_loc[(loc, pc, nc)] += 1
        esempio_loc.setdefault((loc, pc, nc), url)
    with open(LOGS / "paesi7-localita-coppie.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["localita", "paese_vecchio", "paese_nuovo", "offerte", "esempio_url"])
        for k, n in sorted(coppie_loc.items(), key=lambda x: (-x[1], str(x[0]))):
            w.writerow([*k, n, esempio_loc[k]])
    meta = {
        "data": "2026-12-17", "versione": "stretto6",
        "stretto3": str(S3), "sha256_stretto3": sha256_file(S3), "job_stretto3": len(ids3),
        "escluse_dubbie": len(dubbie_ids), "escluse_nome_solo": len(nome_solo_ids),
        "escluse_territorio_non_provato": len(terr_ids),
        "escluso_dominio": len(casa_ids), "dominio": DOMINIO_ESCLUSO,
        "escluse_distinte": len(esclusi),
        "job_stretto6": len(ids6), "sha256_stretto6": sha256_file(OUT),
        "job_feed": len(feed), "sha256_feed": sha256_file(OUT_FEED),
        "job_localita": len(localita), "sha256_localita": sha256_file(OUT_LOC),
        "localita_per_regola": dict(altre),
        "quadratura": len(ids6) + len(esclusi) == len(ids3)
                      and len(feed) + len(localita) == len(ids6),
        "valori_coerenti_conservati": dict(coerenti),
        "giudicati_con_new_uguale_prev": dict(giudicate_con_new_uguale),
        "coppie_offerta_campo_per_esito": {e: sum(conteggi[e].values()) for e in CLASSI_CSV},
        "valori_distinti_per_esito": {e: len(conteggi[e]) for e in CLASSI_CSV},
        "nome_solo_localita_distinte": len(nome_solo),
        "localita_distinte_gruppo_localita": len(coppie_loc),
    }
    META.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
