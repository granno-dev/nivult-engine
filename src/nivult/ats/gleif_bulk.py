"""GLEIF Golden Copy (LEI2) in staging DuckDB e candidati di match per i
Golden Record — Sprint 2 blocco 1 (08/12/2026).

Misura quanto il bulk GLEIF arricchirebbe i ~221K Golden Record senza
scrivere NULLA su Postgres: lo snapshot dei Golden e' una COPY in una
transazione read-only, tutto il resto vive in DuckDB nel workdir.

Fasi (default: tutte):

    python -m nivult.ats.gleif_bulk --workdir /percorso --scarica
    python -m nivult.ats.gleif_bulk --staging    # zip -> DuckDB + snapshot Golden
    python -m nivult.ats.gleif_bulk --match      # candidati T0..T6
    python -m nivult.ats.gleif_bulk --report     # report-gleif.md/json

Fase A/B del merge (gleif_merge, stesso workdir):

    python -m nivult.ats.gleif_bulk --esporta-accettati   # export-accettati.jsonl
    python -m nivult.ats.gleif_bulk --applica             # DRY-RUN, zero scritture
    python -m nivult.ats.gleif_bulk --applica --conferma --backup-file <path>
    python -m nivult.ats.gleif_bulk --annulla             # rollback: DRY-RUN
    python -m nivult.ats.gleif_bulk --annulla --conferma --backup-file <path>

L'applicazione scrive solo sulle tabelle sorgente (aziende_registro fonte
'gleif', ats_companies.lei/company_domains.lei se NULL): il merge sui Golden
lo fa il build notturno esistente. Vedi nivult.ats.gleif_merge.

La normalizzazione dei nomi e' `registri_imprese._norm`, la STESSA usata
per i Golden (bilanci, domini_datori, scheda_sito): due normalizzazioni
diverse renderebbero i confronti nome arbitrari. _norm NON copre alcune
forme giuridiche (S.r.l. punteggiata, S.A.S., sp. z o.o., Pty...): invece
di modificarla — cambierebbe il comportamento dei matcher esistenti —
questo modulo applica un'estensione LOCALE (`norm_nome_gleif`) che toglie
solo quelle, riportata nel report. Citta' e identificativi di registro
non hanno una normalizzazione condivisa e vivono qui.

Livelli di match (tabella gleif_match_candidates, uno status per riga):
  T0  il Golden ha gia' un LEI: verifica di coerenza, non un guadagno
  T1  registry_country+registry_id = RegistrationAuthorityEntityID, paese
      coerente (LegalJurisdiction) -> accettato
  T2  nome+paese+citta', LEI unico e Golden unico -> accettato
  T3  nome+paese unici, citta' non confermata -> borderline alto
  T4  nome+paese con piu' LEI: la citta' disambigua -> accettato marcato,
      altrimenti ambiguo scartato (contato)
  T5  Golden senza paese, nome identico globalmente unico e distintivo ->
      borderline
  T6  fuzzy stesso paese+citta', jaro-winkler >= 0.92 -> borderline, solo
      report
Vincolo 1:1 fra Golden accettati e LEI accettati; i conflitti N:1 sono
contati e finiscono nel campione (spesso sono Golden duplicati o brand
della stessa entita' legale).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import logging
import os
import re
import sys
import time
import zipfile
from pathlib import Path

import duckdb
import httpx
import psycopg

from nivult.ats.registri_imprese import _norm as norm_nome

log = logging.getLogger("nivult.ats.gleif_bulk")

_UA = "nivult-ats/1.0"
_API_LATEST = "https://goldencopy.gleif.org/api/v2/golden-copies/publishes/latest"
_WORKDIR_DEFAULT = "/mnt/HC_Volume_106941692/gleif-staging"
_ZIP_NOME = "gleif-lei2.csv.zip"

DUCKDB_CONFIG = {
    "memory_limit": "3GB",
    "threads": "3",
    "max_temp_directory_size": "10GB",
}

# Colonne del CSV LEI2 (CDF 3.1) che finiscono in gleif_entities.
_COLONNE_FISSE = {
    "lei": "LEI",
    "legal_name": "Entity.LegalName",
    "legal_name_lang": "Entity.LegalName.xmllang",
    "legal_addr1": "Entity.LegalAddress.FirstAddressLine",
    "legal_city": "Entity.LegalAddress.City",
    "legal_region": "Entity.LegalAddress.Region",
    "legal_country": "Entity.LegalAddress.Country",
    "legal_postal": "Entity.LegalAddress.PostalCode",
    "hq_addr1": "Entity.HeadquartersAddress.FirstAddressLine",
    "hq_city": "Entity.HeadquartersAddress.City",
    "hq_region": "Entity.HeadquartersAddress.Region",
    "hq_country": "Entity.HeadquartersAddress.Country",
    "hq_postal": "Entity.HeadquartersAddress.PostalCode",
    "jurisdiction": "Entity.LegalJurisdiction",
    "entity_category": "Entity.EntityCategory",
    "elf_code": "Entity.LegalForm.EntityLegalFormCode",
    "entity_status": "Entity.EntityStatus",
    "creation_date": "Entity.EntityCreationDate",
    "expiration_date": "Entity.EntityExpirationDate",
    "expiration_reason": "Entity.EntityExpirationReason",
    "successor_lei": "Entity.SuccessorEntity.1.SuccessorLEI",
    "successor_name": "Entity.SuccessorEntity.1.SuccessorEntityName",
    "reg_authority_id": "Entity.RegistrationAuthority.RegistrationAuthorityID",
    "reg_entity_id": "Entity.RegistrationAuthority.RegistrationAuthorityEntityID",
    "registration_status": "Registration.RegistrationStatus",
    "initial_reg_date": "Registration.InitialRegistrationDate",
    "last_update_date": "Registration.LastUpdateDate",
}
_RX_ALTRO = re.compile(r"^Entity\.OtherEntityNames\.OtherEntityName\.(\d+)$")
_RX_TRASL = re.compile(
    r"^Entity\.TransliteratedOtherEntityNames\.TransliteratedOtherEntityName\.(\d+)$")

GLEIF_ENTITY_COLUMNS = (
    "lei", "legal_name", "legal_name_lang",
    "legal_addr1", "legal_city", "legal_region", "legal_country", "legal_postal",
    "hq_addr1", "hq_city", "hq_region", "hq_country", "hq_postal",
    "jurisdiction", "entity_category", "elf_code", "entity_status",
    "creation_date", "expiration_date", "expiration_reason",
    "successor_lei", "successor_name",
    "reg_authority_id", "reg_entity_id", "reg_entity_id_norm",
    "registration_status", "initial_reg_date", "last_update_date",
    "legal_city_norm", "hq_city_norm",
)
GOLDEN_COLUMNS = (
    "golden_id", "canonical_key", "entity_kind", "trade_name", "legal_name",
    "legal_name_norm", "primary_domain", "hq_country", "hq_region", "hq_city",
    "hq_city_norm", "lei", "registry_country", "registry_id", "reg_id_norm",
    "founded_date",
)


def norm_citta(valore: object) -> str | None:
    """Citta' confrontabile fra Golden e GLEIF: minuscole, solo alfanumerico.
    Non esiste una normalizzazione citta' condivisa nei moduli Golden."""
    if not isinstance(valore, str) or not valore.strip():
        return None
    testo = re.sub(r"[^a-z0-9]+", " ", valore.lower()).strip()
    return testo or None


# Forme giuridiche che _norm lascia come token residui e che impediscono il
# match esatto: estensione LOCALE di questo modulo (vedi docstring in testa).
# Le forme corte rischiose (SL, OU, AD) si tolgono solo se punteggiate:
# «SL Benfica» non e' una Sociedad Limitada.
_FORME_EXTRA_RX = re.compile(
    r"\b(?:s\.r\.l\.?|s\.e\.n\.c\.?|s\.a\.s\.?|s\.n\.c\.?|s\.à\s*r\.?l\.?|"
    r"s\.l\.u\.?|s\.a\.u\.?|s\.l\.|sp\.?\s+z\.?\s*o\.?\s*o\.?|d\.o\.o\.?|"
    r"pty|kft|zrt|nyrt|uab|ood|eood)\b\.?",
    re.IGNORECASE,
)


def norm_nome_gleif(nome: str | None) -> str:
    """_norm dei registri piu' le forme giuridiche mancanti: un nome senza
    quelle forme esce identico a _norm (nessuna divergenza sui casi coperti)."""
    if not nome:
        return ""
    return norm_nome(_FORME_EXTRA_RX.sub(" ", nome))


def norm_reg_id(paese: object, valore: object) -> str | None:
    """Identificativo di registro confrontabile: maiuscole, solo alfanumerico,
    prefisso paese tolto solo se il resto inizia con una cifra («DE123…» si',
    «CHE123…» no: il CH svizzero lascerebbe «E123…»)."""
    if not isinstance(valore, str) or not valore.strip():
        return None
    testo = re.sub(r"[^A-Z0-9]", "", valore.upper())
    if not testo:
        return None
    cc = str(paese or "").strip().upper()
    if len(cc) == 2 and testo.startswith(cc) and len(testo) > 5 and testo[2].isdigit():
        testo = testo[2:]
    return testo


def nome_generico(nome_norm: str) -> bool:
    """1 token sotto i 5 caratteri: escluso da T2-T6 per il rumore."""
    return " " not in nome_norm and len(nome_norm) < 5


def nome_distintivo(nome_norm: str) -> bool:
    return " " in nome_norm or len(nome_norm) >= 8


def _dsn_ats() -> str:
    dsn = os.environ.get("ATS_DATABASE_URL")
    if dsn:
        return dsn
    for percorso in ("/opt/nivult/.env", "/opt/nivult/engine/.env"):
        try:
            testo = Path(percorso).read_text()
        except OSError:
            continue
        m = re.search(r"^POSTGRES_PASSWORD=(.*)$", testo, re.MULTILINE)
        if m:
            return ("postgresql://nivult:" + m.group(1).strip()
                    + "@127.0.0.1:5432/nivult_ats")
    raise SystemExit("DSN ATS non trovato: servono ATS_DATABASE_URL o /opt/nivult/.env")


def _apri_duckdb(workdir: Path) -> duckdb.DuckDBPyConnection:
    (workdir / "duckdb-tmp").mkdir(parents=True, exist_ok=True)
    config = {**DUCKDB_CONFIG, "temp_directory": str(workdir / "duckdb-tmp")}
    return duckdb.connect(str(workdir / "gleif.duckdb"), config=config)


def _segna_fase(workdir: Path, nome: str, secondi: float, extra: dict | None = None) -> None:
    meta = workdir / "meta"
    meta.mkdir(parents=True, exist_ok=True)
    percorso = meta / "fasi.json"
    fasi = json.loads(percorso.read_text()) if percorso.exists() else {}
    fasi[nome] = {"secondi": round(secondi, 1), "fine": dt.datetime.now(dt.UTC).isoformat(),
                  **(extra or {})}
    percorso.write_text(json.dumps(fasi, indent=1, ensure_ascii=False))


# ── fase 1: download ────────────────────────────────────────────────
def scarica(workdir: Path) -> dict:
    meta = workdir / "meta"
    meta.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=60, headers={"User-Agent": _UA}) as cli:
        r = cli.get(_API_LATEST)
        r.raise_for_status()
        dati = r.json()["data"]
    csv_meta = dati["lei2"]["full_file"]["csv"]
    info = {
        "url": csv_meta["url"],
        "publish_date": dati.get("publish_date"),
        "record_count_api": csv_meta.get("record_count"),
        "size_api_bytes": csv_meta.get("size"),
        "cdf_version": csv_meta.get("cdf_version"),
    }
    (meta / "download-meta.json").write_text(json.dumps(info, indent=1, ensure_ascii=False))
    zip_path = workdir / _ZIP_NOME
    sha_path = meta / "sha256.txt"
    if zip_path.exists() and sha_path.exists():
        log.info("download: zip gia' presente (%s), verifico soltanto", zip_path)
    else:
        log.info("download: %s", info["url"])
        tmp = workdir / (_ZIP_NOME + ".tmp")
        sha = hashlib.sha256()
        with httpx.Client(timeout=None, headers={"User-Agent": _UA}) as cli, \
                cli.stream("GET", info["url"]) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for blocco in r.iter_bytes(1 << 20):
                    f.write(blocco)
                    sha.update(blocco)
        tmp.rename(zip_path)
        sha_path.write_text(f"{sha.hexdigest()}  {_ZIP_NOME}\n")
        (meta / "size.txt").write_text(str(zip_path.stat().st_size))
    if not (meta / "sha256.txt").exists():
        sha = hashlib.sha256()
        with open(zip_path, "rb") as f:
            for blocco in iter(lambda: f.read(1 << 20), b""):
                sha.update(blocco)
        sha_path.write_text(f"{sha.hexdigest()}  {_ZIP_NOME}\n")
        (meta / "size.txt").write_text(str(zip_path.stat().st_size))
    log.info("download: sha256 %s", sha_path.read_text().split()[0])
    return info


# ── fase 2a: snapshot Golden da Postgres, una transazione read-only ──
_COPY_GOLDEN = """
COPY (
  SELECT golden_id::text, canonical_key, entity_kind, trade_name, legal_name,
         primary_domain, hq_country, hq_region, hq_city, lei,
         registry_country, registry_id, founded_date::text
    FROM companies_golden
   WHERE status = 'active' AND merged_into IS NULL
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""
_COPY_CLAIM_NOMI = """
COPY (
  SELECT m.golden_id::text, c.attribute, c.value_text
    FROM company_claims c
    JOIN company_entity_members m ON m.entity_key = c.entity_key
   WHERE c.status = 'active'
     AND c.attribute IN ('trade_name', 'legal_name')
     AND c.value_text IS NOT NULL AND btrim(c.value_text) <> ''
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""
_COPY_ATS_NOMI = """
COPY (
  SELECT m.golden_id::text, a.company_name
    FROM company_entity_members m
    JOIN ats_companies a ON a.id = m.ats_company_id
   WHERE a.company_name IS NOT NULL AND btrim(a.company_name) <> ''
) TO STDOUT WITH (FORMAT csv, HEADER true)
"""


def estrai_snapshot(workdir: Path, dsn: str | None = None) -> dict:
    """Legge i Golden in UNA transazione read-only e chiude: nessun lock
    resta aperto durante il matching, nessuna scrittura e' possibile."""
    dsn = dsn or _dsn_ats()
    out = workdir / "snapshot"
    out.mkdir(parents=True, exist_ok=True)
    conteggi = {}
    # options impone read-only a livello di sessione: ogni transazione
    # successiva nasce read-only, non solo quella corrente.
    with psycopg.connect(dsn, autocommit=False,
                         options="-c default_transaction_read_only=on") as con:
        with con.cursor() as cur:
            for nome, sql in (("golden", _COPY_GOLDEN),
                              ("claim_nomi", _COPY_CLAIM_NOMI),
                              ("ats_nomi", _COPY_ATS_NOMI)):
                percorso = out / f"{nome}.csv"
                with cur.copy(sql) as copia, open(percorso, "wb") as f:
                    f.writelines(copia)
                with open(percorso, "rb") as f:
                    conteggi[nome] = max(sum(1 for _ in f) - 1, 0)
        con.rollback()  # era tutto SELECT: si chiude senza scrivere nulla
    log.info("snapshot golden: %s", conteggi)
    return conteggi


def _golden_names_csv(workdir: Path) -> int:
    """golden_names.csv: (golden_id, name_norm, source) dai nomi dello
    snapshot, dalle claim attive e da ats_companies.company_name.
    Scrive anche golden_derived.csv con le colonne normalizzate dello
    snapshot (stessa normalizzazione applicata alle righe GLEIF)."""
    snap = workdir / "snapshot"
    visti: set[tuple[str, str, str]] = set()

    def aggiungi(golden_id: str, nome: str | None, fonte: str) -> None:
        norm = norm_nome_gleif(nome)
        if golden_id and norm:
            visti.add((golden_id, norm, fonte))

    with open(snap / "golden.csv", newline="", encoding="utf-8") as f, \
            open(snap / "golden_derived.csv", "w", newline="", encoding="utf-8") as fd:
        wd = csv.writer(fd)
        wd.writerow(["golden_id", "legal_name_norm", "hq_city_norm", "reg_id_norm"])
        for riga in csv.DictReader(f):
            aggiungi(riga["golden_id"], riga["trade_name"], "trade_name")
            aggiungi(riga["golden_id"], riga["legal_name"], "legal_name")
            wd.writerow([riga["golden_id"], norm_nome_gleif(riga["legal_name"]) or None,
                         norm_citta(riga["hq_city"]),
                         norm_reg_id(riga["registry_country"], riga["registry_id"])])
    with open(snap / "claim_nomi.csv", newline="", encoding="utf-8") as f:
        for riga in csv.DictReader(f):
            aggiungi(riga["golden_id"], riga["value_text"], "claim")
    with open(snap / "ats_nomi.csv", newline="", encoding="utf-8") as f:
        for riga in csv.DictReader(f):
            aggiungi(riga["golden_id"], riga["company_name"], "ats")
    with open(snap / "golden_names.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["golden_id", "name_norm", "source"])
        w.writerows(sorted(visti))
    return len(visti)


# ── fase 2b: zip GLEIF -> CSV filtrati -> DuckDB ────────────────────
def _parse_zip(workdir: Path) -> dict:
    """Legge lo zip in streaming (mai scompattato su disco) e scrive i due
    CSV filtrati: entita' e nomi, gia' normalizzati con la funzione dei Golden."""
    zip_path = workdir / _ZIP_NOME
    out = workdir / "gleif_csv"
    out.mkdir(parents=True, exist_ok=True)
    csv.field_size_limit(sys.maxsize)
    stats = {"righe": 0, "nomi": 0, "nomi_scartati": 0, "colonne_mancanti": []}
    with zipfile.ZipFile(zip_path) as zf:
        nome_csv = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        with zf.open(nome_csv) as grezzo, \
                io.TextIOWrapper(grezzo, encoding="utf-8-sig", errors="replace") as testo, \
                open(out / "gleif_entities.csv", "w", newline="", encoding="utf-8") as fe, \
                open(out / "gleif_names.csv", "w", newline="", encoding="utf-8") as fn:
            lettore = csv.reader(testo)
            header = next(lettore)
            indice = {nome: i for i, nome in enumerate(header)}
            mancanti = [c for c in _COLONNE_FISSE.values() if c not in indice]
            stats["colonne_mancanti"] = mancanti
            if mancanti:
                log.warning("colonne GLEIF assenti nel CSV: %s", mancanti)
            pos = {k: indice.get(v) for k, v in _COLONNE_FISSE.items()}
            pos_altri = sorted((int(m.group(1)), i) for i, c in enumerate(header)
                               if (m := _RX_ALTRO.match(c)))
            pos_trasl = sorted((int(m.group(1)), i) for i, c in enumerate(header)
                               if (m := _RX_TRASL.match(c)))
            we = csv.writer(fe)
            wn = csv.writer(fn)
            we.writerow(GLEIF_ENTITY_COLUMNS)
            wn.writerow(["lei", "name_norm", "name_type", "name_raw"])

            def val(riga: list[str], chiave: str) -> str | None:
                i = pos.get(chiave)
                if i is None or i >= len(riga):
                    return None
                return riga[i].strip() or None

            for riga in lettore:
                lei = val(riga, "lei")
                if not lei:
                    continue
                stats["righe"] += 1
                paese_reg = val(riga, "jurisdiction")
                we.writerow([
                    lei, val(riga, "legal_name"), val(riga, "legal_name_lang"),
                    val(riga, "legal_addr1"), val(riga, "legal_city"),
                    val(riga, "legal_region"), val(riga, "legal_country"),
                    val(riga, "legal_postal"),
                    val(riga, "hq_addr1"), val(riga, "hq_city"),
                    val(riga, "hq_region"), val(riga, "hq_country"),
                    val(riga, "hq_postal"),
                    paese_reg, val(riga, "entity_category"), val(riga, "elf_code"),
                    val(riga, "entity_status"), val(riga, "creation_date"),
                    val(riga, "expiration_date"), val(riga, "expiration_reason"),
                    val(riga, "successor_lei"), val(riga, "successor_name"),
                    val(riga, "reg_authority_id"), val(riga, "reg_entity_id"),
                    norm_reg_id(paese_reg, val(riga, "reg_entity_id")),
                    val(riga, "registration_status"), val(riga, "initial_reg_date"),
                    val(riga, "last_update_date"),
                    norm_citta(val(riga, "legal_city")), norm_citta(val(riga, "hq_city")),
                ])

                def nome(tipo: str, grezzo: str | None, lei: str = lei) -> None:
                    if not grezzo:
                        return
                    norm = norm_nome_gleif(grezzo)
                    if not norm:
                        stats["nomi_scartati"] += 1
                        return
                    wn.writerow([lei, norm, tipo, grezzo])
                    stats["nomi"] += 1

                nome("legal", val(riga, "legal_name"))
                for _, i in pos_altri:
                    if i < len(riga):
                        nome("other", riga[i].strip() or None)
                for _, i in pos_trasl:
                    if i < len(riga):
                        nome("transliterated", riga[i].strip() or None)
    return stats


def staging(workdir: Path, dsn: str | None = None, refresh_snapshot: bool = False) -> dict:
    inizio = time.perf_counter()
    snap = workdir / "snapshot"
    if refresh_snapshot or not (snap / "golden.csv").exists():
        conteggi = estrai_snapshot(workdir, dsn)
    else:
        log.info("staging: snapshot golden gia' presente, riuso i CSV")
        conteggi = {}
    n_golden_names = _golden_names_csv(workdir)
    d = workdir / "gleif_csv"
    if ((d / "gleif_entities.csv").exists() and (d / "gleif_names.csv").exists()
            and (d / "gleif_entities.csv").stat().st_mtime
            > (workdir / _ZIP_NOME).stat().st_mtime):
        log.info("staging: CSV GLEIF gia' parsati dal zip, riuso")
        stats_zip = {"riuso_csv": True}
    else:
        stats_zip = _parse_zip(workdir)
    con = _apri_duckdb(workdir)
    try:
        d = workdir / "gleif_csv"
        s = workdir / "snapshot"

        def carica(tabella: str, percorso: Path, distinct: bool = False) -> None:
            sorgente = f"read_csv('{percorso}', header=true, all_varchar=true)"
            con.execute(f"CREATE OR REPLACE TABLE {tabella} AS "
                        f"SELECT {'DISTINCT ' if distinct else ''}* FROM {sorgente}")

        carica("gleif_entities", d / "gleif_entities.csv")
        carica("gleif_names", d / "gleif_names.csv", distinct=True)
        # colonne derivate calcolate in Python accanto allo snapshot e unite
        # qui con un join: un UPDATE riga-per-riga su 222k righe in DuckDB
        # costa minuti, il join costa secondi
        con.execute(f"""
            CREATE OR REPLACE TABLE golden_snapshot AS
            SELECT g.*, d.legal_name_norm, d.hq_city_norm, d.reg_id_norm
              FROM read_csv('{s / 'golden.csv'}', header=true, all_varchar=true) g
              JOIN read_csv('{s / 'golden_derived.csv'}', header=true, all_varchar=true) d
                ON d.golden_id = g.golden_id""")
        carica("golden_names", s / "golden_names.csv", distinct=True)
        conteggi_db = {
            t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("gleif_entities", "gleif_names", "golden_snapshot", "golden_names")
        }
    finally:
        con.close()
    stats = {"snapshot": conteggi, "golden_names": n_golden_names,
             "zip": stats_zip, "duckdb": conteggi_db}
    _segna_fase(workdir, "staging", time.perf_counter() - inizio, conteggi_db)
    log.info("staging: %s", stats)
    return stats


# ── fase 3: matching (SQL puro, testabile su fixture) ───────────────
_TIER_RANK = "CASE tier WHEN 'T1' THEN 1 WHEN 'T2' THEN 2 WHEN 'T4' THEN 3 END"

_SQL_MATCH = [
    # nomi golden distinti, solo entita' matchabili (company, non platform/unresolved)
    """CREATE OR REPLACE TEMP TABLE _gn AS
       SELECT DISTINCT golden_id, name_norm FROM golden_names WHERE name_norm <> ''""",
    """CREATE OR REPLACE TEMP TABLE _gn_c AS
       SELECT g.golden_id, g.name_norm, gg.hq_country, gg.hq_city_norm
         FROM _gn g JOIN golden_snapshot gg ON gg.golden_id = g.golden_id
        WHERE gg.entity_kind = 'company'""",
    # nomi GLEIF matchabili: entita' ACTIVE, FUND esclusa dal match per nome
    """CREATE OR REPLACE TEMP TABLE _ln AS
       SELECT DISTINCT n.lei, n.name_norm
         FROM gleif_names n JOIN gleif_entities e ON e.lei = n.lei
        WHERE e.entity_status = 'ACTIVE'
          AND (e.entity_category IS NULL OR e.entity_category <> 'FUND')
          AND n.name_norm <> ''""",
    # T0: verifica dei LEI gia' presenti sui Golden
    """CREATE OR REPLACE TEMP TABLE _t0 AS
       SELECT g.golden_id, g.lei,
              (e.lei IS NOT NULL) AS presente,
              CASE WHEN e.lei IS NULL THEN NULL ELSE
                   EXISTS (SELECT 1 FROM _gn gn JOIN gleif_names n ON n.name_norm = gn.name_norm
                            WHERE gn.golden_id = g.golden_id AND n.lei = g.lei) END AS nome_ok,
              CASE WHEN e.lei IS NULL OR g.hq_country IS NULL THEN NULL
                   ELSE (g.hq_country IN (e.legal_country, e.hq_country)) END AS paese_ok,
              e.legal_name AS gleif_legal_name, e.legal_country AS gleif_legal_country,
              e.hq_country AS gleif_hq_country, e.entity_status, e.entity_category,
              e.registration_status
         FROM golden_snapshot g LEFT JOIN gleif_entities e ON e.lei = g.lei
        WHERE g.lei IS NOT NULL AND g.lei <> ''""",
    # T1: identificativo di registro, paese coerente con la giurisdizione
    """CREATE OR REPLACE TEMP TABLE _t1 AS
       SELECT g.golden_id, e.lei, g.registry_country, g.registry_id, g.reg_id_norm,
              e.reg_entity_id, e.jurisdiction
         FROM golden_snapshot g
         JOIN gleif_entities e
           ON e.reg_entity_id_norm = g.reg_id_norm AND e.jurisdiction = g.registry_country
        WHERE g.entity_kind = 'company' AND g.reg_id_norm IS NOT NULL
          AND e.entity_status = 'ACTIVE'""",
    # coppie nome+paese (base di T2, T3, T4)
    """CREATE OR REPLACE TEMP TABLE _coppie AS
       WITH base AS (
         SELECT g.golden_id, n.lei, g.name_norm,
                CASE WHEN g.hq_city_norm IS NOT NULL
                      AND g.hq_city_norm IN (e.legal_city_norm, e.hq_city_norm)
                     THEN 1 ELSE 0 END AS city_hit
           FROM _gn_c g
           JOIN gleif_names n ON n.name_norm = g.name_norm
           JOIN gleif_entities e ON e.lei = n.lei
          WHERE g.hq_country IS NOT NULL
            AND e.entity_status = 'ACTIVE'
            AND (e.entity_category IS NULL OR e.entity_category <> 'FUND')
            AND (e.legal_country = g.hq_country OR e.hq_country = g.hq_country)
            AND NOT (strpos(g.name_norm, ' ') = 0 AND length(g.name_norm) < 5)
       )
       SELECT golden_id, lei, max(city_hit) AS city_match,
              count(DISTINCT name_norm) AS nomi_match, min(name_norm) AS name_norm
         FROM base GROUP BY golden_id, lei""",
    """CREATE OR REPLACE TEMP TABLE _esiti AS
       SELECT c.*, n_lei, n_golden, n_city,
              CASE
                WHEN n_golden > 1 THEN 'conflitto'
                WHEN city_match = 1 AND n_lei = 1 THEN 'T2'
                WHEN city_match = 1 AND n_city = 1 THEN 'T4'
                WHEN city_match = 1 THEN 'ambiguo'
                WHEN n_city >= 1 THEN 'perso'
                WHEN n_lei = 1 THEN 'T3'
                ELSE 'ambiguo'
              END AS esito
         FROM (
           SELECT c.*,
                  count(*) OVER (PARTITION BY golden_id) AS n_lei,
                  count(*) OVER (PARTITION BY lei) AS n_golden,
                  sum(city_match) OVER (PARTITION BY golden_id) AS n_city
             FROM _coppie c
         ) c""",
    # T5: golden senza paese, nome identico globalmente unico e distintivo
    """CREATE OR REPLACE TEMP TABLE _t5 AS
       WITH unici AS (
         SELECT name_norm, min(lei) AS lei FROM _ln
          GROUP BY name_norm HAVING count(DISTINCT lei) = 1
       ),
       lato_g AS (
         SELECT name_norm, count(DISTINCT golden_id) AS n_golden
           FROM _gn GROUP BY name_norm
       )
       SELECT g.golden_id, u.lei, g.name_norm, lg.n_golden
         FROM _gn_c g
         JOIN unici u ON u.name_norm = g.name_norm
         JOIN lato_g lg ON lg.name_norm = g.name_norm
        WHERE g.hq_country IS NULL
          AND (strpos(g.name_norm, ' ') > 0 OR length(g.name_norm) >= 8)""",
    # T6: fuzzy, bloccato per paese + primo token, stessa citta'
    """CREATE OR REPLACE TEMP TABLE _t6 AS
       WITH gn2 AS (
         SELECT g.golden_id, g.name_norm, g.hq_country, g.hq_city_norm,
                split_part(g.name_norm, ' ', 1) AS tok1
           FROM _gn_c g
          WHERE g.hq_country IS NOT NULL AND g.hq_city_norm IS NOT NULL
            AND NOT (strpos(g.name_norm, ' ') = 0 AND length(g.name_norm) < 5)
       ),
       ln2 AS (
         SELECT n.lei, n.name_norm, e.legal_country, e.hq_country AS e_hq_country,
                e.legal_city_norm, e.hq_city_norm, split_part(n.name_norm, ' ', 1) AS tok1
           FROM _ln n JOIN gleif_entities e ON e.lei = n.lei
       ),
       blocchi AS (
         SELECT g.hq_country, g.tok1
           FROM (SELECT hq_country, tok1, count(*) AS ng FROM gn2 GROUP BY 1, 2) g
           JOIN (SELECT legal_country AS c, tok1, count(*) AS nl FROM ln2 GROUP BY 1, 2) l
             ON l.c = g.hq_country AND l.tok1 = g.tok1
          WHERE length(g.tok1) >= 3 AND g.ng * l.nl <= 2000000
       )
       SELECT g.golden_id, l.lei, min(g.name_norm) AS nome_golden,
              min(l.name_norm) AS nome_gleif,
              max(jaro_winkler_similarity(g.name_norm, l.name_norm)) AS jw
         FROM gn2 g
         JOIN blocchi b ON b.hq_country = g.hq_country AND b.tok1 = g.tok1
         JOIN ln2 l ON l.tok1 = g.tok1
                   AND (l.legal_country = g.hq_country OR l.e_hq_country = g.hq_country)
         LEFT JOIN _coppie c ON c.golden_id = g.golden_id AND c.lei = l.lei
        WHERE c.golden_id IS NULL
          AND g.hq_city_norm IN (l.legal_city_norm, l.hq_city_norm)
          AND g.name_norm <> l.name_norm
          AND jaro_winkler_similarity(g.name_norm, l.name_norm) >= 0.92
        GROUP BY g.golden_id, l.lei""",
    # candidati grezzi con evidence dei valori confrontati
    """CREATE OR REPLACE TEMP TABLE _cand AS
       SELECT golden_id, lei, 'T1' AS tier, 'candidato' AS stato0, 1.0 AS confidence,
              json_object('registry_country', registry_country, 'registry_id', registry_id,
                          'reg_id_norm', reg_id_norm, 'gleif_reg_entity_id', reg_entity_id,
                          'jurisdiction', jurisdiction) AS evidence
         FROM _t1
       UNION ALL
       SELECT golden_id, lei,
              CASE WHEN esito = 'T2' THEN 'T2'
                   WHEN esito = 'T3' THEN 'T3'
                   WHEN esito = 'conflitto' THEN
                        CASE WHEN city_match = 1 AND n_lei = 1 THEN 'T2'
                             WHEN city_match = 0 AND n_lei = 1 THEN 'T3'
                             ELSE 'T4' END
                   ELSE 'T4' END,
              CASE WHEN esito IN ('T2', 'T4') THEN 'candidato'
                   WHEN esito = 'T3' THEN 'borderline_alto'
                   WHEN esito = 'conflitto' THEN 'conflitto_n1'
                   ELSE 'scartato_ambiguo' END,
              CASE WHEN esito = 'T2' THEN 0.95 WHEN esito = 'T4' THEN 0.9
                   WHEN esito = 'T3' THEN 0.75 ELSE 0.0 END,
              json_object('nome', name_norm, 'city_match', city_match, 'n_lei', n_lei,
                          'n_golden', n_golden, 'n_city_match', n_city,
                          'nomi_combacianti', nomi_match)
         FROM _esiti WHERE esito <> 'perso'
       UNION ALL
       SELECT golden_id, lei, 'T5', 'borderline', 0.6,
              json_object('nome', name_norm, 'n_golden_stesso_nome', n_golden)
         FROM _t5
       UNION ALL
       SELECT golden_id, lei, 'T6', 'borderline', round(jw, 4),
              json_object('nome_golden', nome_golden, 'nome_gleif', nome_gleif,
                          'jw', round(jw, 4))
         FROM _t6""",
    # vincolo 1:1 sui candidati accettabili. Prima si deduplica la coppia
    # (golden, LEI) — la stessa coppia puo' arrivare da T1 e da T2 insieme e
    # non deve confliggere con se stessa — poi vince il LEI, poi il Golden.
    f"""CREATE OR REPLACE TEMP TABLE _rank AS
       WITH dedup AS (
         SELECT *, row_number() OVER (PARTITION BY golden_id, lei
                                      ORDER BY tier_rank,
                                               md5(golden_id || lei)) AS rn_pair
           FROM (SELECT c.*, {_TIER_RANK} AS tier_rank
                   FROM _cand c WHERE c.stato0 = 'candidato')
       )
       SELECT *,
              row_number() OVER (PARTITION BY golden_id
                                 ORDER BY tier_rank, md5(golden_id || lei)) AS rn_g,
              row_number() OVER (PARTITION BY lei
                                 ORDER BY tier_rank, md5(golden_id || lei)) AS rn_l
         FROM dedup WHERE rn_pair = 1""",
    """CREATE OR REPLACE TEMP TABLE _win AS
       SELECT *, row_number() OVER (PARTITION BY golden_id
                                    ORDER BY tier_rank, md5(golden_id || lei)) AS rn_gw
         FROM _rank WHERE rn_l = 1""",
    # ogni candidato porta nell'evidence anche i marcatori GLEIF confrontati
    # (status, categoria, registration status: LAPSED e BRANCH restano visibili)
    """CREATE OR REPLACE TABLE gleif_match_candidates AS
       WITH base AS (
         SELECT golden_id, lei, tier, 'conflitto_n1' AS status, confidence, evidence
           FROM _rank WHERE rn_l > 1
         UNION ALL
         SELECT golden_id, lei, tier,
                CASE WHEN rn_gw = 1 THEN 'accettato' ELSE 'superato' END,
                confidence, evidence
           FROM _win
         UNION ALL
         SELECT golden_id, lei, tier, stato0 AS status, confidence, evidence
           FROM _cand WHERE stato0 IN ('borderline_alto', 'conflitto_n1',
                                      'scartato_ambiguo', 'borderline')
       )
       SELECT b.golden_id, b.lei, b.tier, b.status, b.confidence,
              json_merge_patch(b.evidence, json_object(
                  'gleif_legal_name', e.legal_name,
                  'gleif_paese', coalesce(e.hq_country, e.legal_country),
                  'gleif_citta', coalesce(e.hq_city, e.legal_city),
                  'entity_status', e.entity_status,
                  'entity_category', e.entity_category,
                  'registration_status', e.registration_status)) AS evidence
         FROM base b JOIN gleif_entities e ON e.lei = b.lei
       UNION ALL
       SELECT golden_id, lei, 'T0',
              CASE WHEN NOT presente THEN 't0_assente'
                   WHEN nome_ok AND (paese_ok IS NULL OR paese_ok) THEN 't0_coerente'
                   ELSE 't0_incoerente' END,
              CASE WHEN presente AND nome_ok AND (paese_ok IS NULL OR paese_ok)
                   THEN 1.0 ELSE 0.0 END,
              json_object('nome_ok', nome_ok, 'paese_ok', paese_ok,
                          'gleif_legal_name', gleif_legal_name,
                          'gleif_legal_country', gleif_legal_country,
                          'gleif_hq_country', gleif_hq_country,
                          'entity_status', entity_status,
                          'entity_category', entity_category,
                          'registration_status', registration_status)
         FROM _t0""",
]


def esegui_match(con: duckdb.DuckDBPyConnection) -> dict:
    """Costruisce gleif_match_candidates dalle 4 tabelle di staging.
    Solo SQL: il banco lo prova su una fixture sintetica senza DB ne' rete."""
    for sql in _SQL_MATCH:
        con.execute(sql)
    righe = con.execute("""
        SELECT tier, status, count(*) FROM gleif_match_candidates
         GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    return {f"{tier}/{status}": n for tier, status, n in righe}


def match(workdir: Path) -> dict:
    inizio = time.perf_counter()
    con = _apri_duckdb(workdir)
    try:
        conteggi = esegui_match(con)
    finally:
        con.close()
    _segna_fase(workdir, "match", time.perf_counter() - inizio)
    log.info("match: %s", conteggi)
    return conteggi


# ── fase 4: report ──────────────────────────────────────────────────
def _leggi_meta(workdir: Path, nome: str, default=None):
    percorso = workdir / "meta" / nome
    if not percorso.exists():
        return default
    testo = percorso.read_text().strip()
    if nome.endswith(".json"):
        return json.loads(testo)
    return testo


def _rss_da_time(testo: str | None) -> int | None:
    if not testo:
        return None
    m = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", testo)
    return int(m.group(1)) * 1024 if m else None


_STRATI_CAMPIONE = (
    ("T1", "accettato", 6), ("T2", "accettato", 8), ("T3", "borderline_alto", 14),
    ("T4", "accettato", 6), ("T5", "borderline", 6), ("T6", "borderline", 6),
    ("*", "conflitto_n1", 4),
)


def report(workdir: Path) -> dict:
    inizio = time.perf_counter()
    con = _apri_duckdb(workdir)
    try:
        base = {
            "golden_attivi": con.execute(
                "SELECT count(*) FROM golden_snapshot").fetchone()[0],
            "golden_matchabili": con.execute(
                "SELECT count(*) FROM golden_snapshot WHERE entity_kind = 'company'"
            ).fetchone()[0],
            "gleif_righe": con.execute("SELECT count(*) FROM gleif_entities").fetchone()[0],
            "gleif_active": con.execute(
                "SELECT count(*) FROM gleif_entities WHERE entity_status = 'ACTIVE'"
            ).fetchone()[0],
            "gleif_fund": con.execute(
                "SELECT count(*) FROM gleif_entities WHERE entity_category = 'FUND'"
            ).fetchone()[0],
            "gleif_nomi": con.execute("SELECT count(*) FROM gleif_names").fetchone()[0],
        }
        per_tier = {f"{t}/{s}": n for t, s, n in con.execute(
            "SELECT tier, status, count(*) FROM gleif_match_candidates "
            "GROUP BY 1, 2 ORDER BY 1, 2").fetchall()}
        t0 = {s: n for s, n in con.execute(
            "SELECT status, count(*) FROM gleif_match_candidates WHERE tier = 'T0' "
            "GROUP BY 1").fetchall()}
        conflitti = con.execute(
            "SELECT count(*), count(DISTINCT golden_id), count(DISTINCT lei) "
            "FROM gleif_match_candidates WHERE status = 'conflitto_n1'").fetchone()

        # insiemi di copertura: accettati (T1+T2+T4 disambiguati) e +T3
        con.execute("""CREATE OR REPLACE TEMP TABLE _acc AS
                       SELECT golden_id, lei, tier FROM gleif_match_candidates
                        WHERE status = 'accettato'""")
        con.execute("""CREATE OR REPLACE TEMP TABLE _acc_t3 AS
                       SELECT golden_id, lei, tier FROM _acc
                       UNION ALL
                       SELECT golden_id, lei, tier FROM gleif_match_candidates t
                        WHERE tier = 'T3' AND status = 'borderline_alto'
                          AND NOT EXISTS (SELECT 1 FROM _acc a
                                           WHERE a.golden_id = t.golden_id)""")

        def copertura(tabella: str) -> dict:
            r = con.execute(f"""
                SELECT count(*),
                  count(*) FILTER (g.lei IS NULL),
                  count(*) FILTER ((g.legal_name IS NULL OR trim(g.legal_name) = '')
                                   AND e.legal_name IS NOT NULL),
                  count(*) FILTER (g.registry_id IS NULL AND e.reg_entity_id IS NOT NULL
                                   AND e.reg_entity_id <> ''),
                  count(*) FILTER (g.hq_country IS NULL
                                   AND coalesce(e.hq_country, e.legal_country) IS NOT NULL),
                  count(*) FILTER (g.hq_city IS NULL
                                   AND coalesce(e.hq_city, e.legal_city) IS NOT NULL),
                  count(*) FILTER (g.hq_region IS NULL
                                   AND coalesce(e.hq_region, e.legal_region) IS NOT NULL),
                  count(*) FILTER (e.elf_code IS NOT NULL AND e.elf_code <> ''),
                  count(*) FILTER (g.founded_date IS NULL AND e.creation_date IS NOT NULL
                                   AND e.creation_date <> '')
                FROM {tabella} a
                JOIN golden_snapshot g ON g.golden_id = a.golden_id
                JOIN gleif_entities e ON e.lei = a.lei""").fetchone()
            chiavi = ("match", "lei", "legal_name", "registry", "hq_country", "hq_city",
                      "hq_region", "elf_nuovo", "founded_date")
            return dict(zip(chiavi, r, strict=True))

        cop = {"accettati": copertura("_acc"), "accettati_piu_t3": copertura("_acc_t3")}
        disaccordi = {
            "hq_country": con.execute("""
                SELECT count(*) FROM _acc a
                JOIN golden_snapshot g ON g.golden_id = a.golden_id
                JOIN gleif_entities e ON e.lei = a.lei
                WHERE g.hq_country IS NOT NULL
                  AND g.hq_country NOT IN (e.legal_country, e.hq_country)""").fetchone()[0],
            "legal_name": con.execute("""
                SELECT count(*) FROM _acc a
                JOIN golden_snapshot g ON g.golden_id = a.golden_id
                JOIN gleif_entities e ON e.lei = a.lei
                WHERE g.legal_name_norm IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM gleif_names n
                                   WHERE n.lei = e.lei AND n.name_norm = g.legal_name_norm)"""
            ).fetchone()[0],
        }

        campione = []
        for tier, status, quanti in _STRATI_CAMPIONE:
            filtro = "status = ?" if tier == "*" else "tier = ? AND status = ?"
            params = [status] if tier == "*" else [tier, status]
            righe = con.execute(f"""
                SELECT c.tier, c.golden_id, c.lei, c.confidence, c.evidence,
                       g.trade_name, g.legal_name, g.primary_domain, g.hq_country, g.hq_city,
                       e.legal_name, coalesce(e.hq_country, e.legal_country),
                       coalesce(e.hq_city, e.legal_city),
                       e.entity_status, e.entity_category, e.registration_status
                  FROM gleif_match_candidates c
                  JOIN golden_snapshot g ON g.golden_id = c.golden_id
                  JOIN gleif_entities e ON e.lei = c.lei
                 WHERE {filtro}
                 ORDER BY md5(c.golden_id || c.lei) LIMIT ?""",
                [*params, quanti]).fetchall()
            for r in righe:
                campione.append({
                    "tier": r[0], "golden_id": r[1], "lei": r[2], "confidence": r[3],
                    "evidence": json.loads(r[4]) if r[4] else {},
                    "golden": {"trade_name": r[5], "legal_name": r[6], "dominio": r[7],
                               "paese": r[8], "citta": r[9]},
                    "gleif": {"legal_name": r[10], "paese": r[11], "citta": r[12],
                              "lei": r[2], "status": r[13], "categoria": r[14],
                              "registration_status": r[15]},
                    "giudizio": None,
                })
    finally:
        con.close()

    giudizi = _leggi_meta(workdir, "giudizi.json", default={}) or {}
    for riga in campione:
        g = giudizi.get(f"{riga['golden_id']}|{riga['lei']}")
        if g:
            riga["giudizio"] = g

    download = _leggi_meta(workdir, "download-meta.json", default={}) or {}
    fasi = _leggi_meta(workdir, "fasi.json", default={}) or {}
    risorse = {
        "fasi": fasi,
        "df_prima": _leggi_meta(workdir, "df-prima.txt"),
        "df_dopo": _leggi_meta(workdir, "df-dopo.txt"),
        "zip_sha256": (_leggi_meta(workdir, "sha256.txt") or "").split()[0] or None,
        "zip_bytes": int(_leggi_meta(workdir, "size.txt") or 0) or None,
        "workdir_bytes": sum(f.stat().st_size for f in workdir.rglob("*") if f.is_file()),
        "rss_bytes": {f: _rss_da_time(_leggi_meta(workdir, f"time-{f}.txt"))
                      for f in ("staging", "match", "report")},
        "oom_check": _leggi_meta(workdir, "oom-check.txt"),
        "nivult_api": _leggi_meta(workdir, "api-status.txt"),
    }
    risultato = {
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
        "download": download,
        "base": base,
        "match": {"per_tier": per_tier, "t0": t0,
                  "conflitti_n1": {"righe": conflitti[0], "golden": conflitti[1],
                                   "lei": conflitti[2]},
                  "ambigui_scartati": per_tier.get("T4/scartato_ambiguo", 0),
                  "superati": per_tier.get("T1/superato", 0) + per_tier.get("T2/superato", 0)
                  + per_tier.get("T4/superato", 0)},
        "copertura": {**cop, "disaccordi": disaccordi},
        "risorse": risorse,
        "campione": campione,
    }
    _scrivi_report(workdir, risultato)
    _segna_fase(workdir, "report", time.perf_counter() - inizio)
    return risultato


def _fmt_campo(riga: dict) -> str:
    g, e = riga["golden"], riga["gleif"]
    golden = " / ".join(str(x) for x in (g["trade_name"], g["legal_name"], g["dominio"],
                                         g["paese"], g["citta"]) if x)
    gleif = " / ".join(str(x) for x in (e["legal_name"], e["paese"], e["citta"], e["lei"],
                                        e["status"], e["categoria"]) if x)
    ev = {k: v for k, v in riga["evidence"].items() if v is not None}
    giudizio = riga["giudizio"] or {}
    nota = f" — {giudizio['nota']}" if giudizio.get("nota") else ""
    return (f"| {riga['tier']} | {golden} | {gleif} | {json.dumps(ev, ensure_ascii=False)} "
            f"| {giudizio.get('giudizio', '')}{nota} |")


def _scrivi_report(workdir: Path, r: dict) -> None:
    (workdir / "report-gleif.json").write_text(
        json.dumps(r, indent=1, ensure_ascii=False, default=str))
    base, match, cop = r["base"], r["match"], r["copertura"]

    def pct(n: int, d: int) -> str:
        return f"{(100.0 * n / d):.1f}%" if d else "n/a"

    righe_tier = "\n".join(f"| {k} | {v} |" for k, v in sorted(match["per_tier"].items()))
    righe_cop = []
    etichette = {"lei": "lei", "legal_name": "legal_name", "registry": "registry_id/country",
                 "hq_country": "hq_country", "hq_city": "hq_city", "hq_region": "hq_region",
                 "elf_nuovo": "forma giuridica (ELF, campo nuovo)", "founded_date": "founded_date"}
    for chiave, nome in etichette.items():
        a, b = cop["accettati"].get(chiave, 0), cop["accettati_piu_t3"].get(chiave, 0)
        righe_cop.append(f"| {nome} | {a} ({pct(a, cop['accettati']['match'])}) "
                         f"| {b} ({pct(b, cop['accettati_piu_t3']['match'])}) |")
    campione_md = "\n".join(_fmt_campo(x) for x in r["campione"])
    md = f"""# Report GLEIF bulk — staging e candidati (dry-run)

Generato: {r['generato_at']} — pubblicazione GLEIF: {r['download'].get('publish_date')}
URL: {r['download'].get('url')}
sha256 zip: `{r['risorse']['zip_sha256']}` ({r['risorse']['zip_bytes']} byte)

## 1. Base
- Golden attivi considerati: **{base['golden_attivi']}** (matchabili, entity_kind=company: **{base['golden_matchabili']}**)
- Righe GLEIF caricate: **{base['gleif_righe']}** (ACTIVE: {base['gleif_active']}, FUND escluse dal match per nome: {base['gleif_fund']})
- Nomi GLEIF normalizzati in gleif_names: {base['gleif_nomi']}

## 2. Match per tier
| tier/status | n |
|---|---|
{righe_tier}

- Ambigui scartati (T4 non disambiguabili): **{match['ambigui_scartati']}**
- Conflitti N:1: **{match['conflitti_n1']['righe']}** righe ({match['conflitti_n1']['golden']} golden, {match['conflitti_n1']['lei']} LEI)
- Candidati superati dal vincolo 1:1 (stesso golden, tier migliore altrove): {match['superati']}
- T0 (LEI gia' presenti): {match['t0']}

## 3. Copertura guadagnata (campi oggi NULL che GLEIF riempirebbe)
| campo | solo accettati (T1+T2+T4) | accettati + T3 |
|---|---|---|
{chr(10).join(righe_cop)}

Disaccordi sui match accettati (Golden valorizzato ≠ GLEIF):
- hq_country: **{cop['disaccordi']['hq_country']}**
- legal_name: **{cop['disaccordi']['legal_name']}**

## 4. Risorse
```json
{json.dumps(r['risorse'], indent=1, ensure_ascii=False, default=str)}
```

## 5. Campione di {len(r['campione'])} match (selezione deterministica ORDER BY md5(golden_id||lei))
| tier | Golden (trade / legal / dominio / paese / citta') | GLEIF (LegalName / paese / citta' / LEI / status / categoria) | evidenza | giudizio |
|---|---|---|---|---|
{campione_md}
"""
    (workdir / "report-gleif.md").write_text(md)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="gleif_bulk", description=__doc__.splitlines()[0])
    ap.add_argument("--workdir", default=os.environ.get("GLEIF_WORKDIR", _WORKDIR_DEFAULT))
    ap.add_argument("--scarica", action="store_true")
    ap.add_argument("--staging", action="store_true")
    ap.add_argument("--match", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--refresh-snapshot", action="store_true",
                    help="rilegge i Golden da Postgres anche se i CSV esistono gia'")
    ap.add_argument("--dsn", default=None, help="default: ATS_DATABASE_URL o /opt/nivult/.env")
    ap.add_argument("--esporta-accettati", action="store_true",
                    help="scrive export-accettati.jsonl (solo T1/T2/T4 accettati, "
                         "senza i T4 con n_lei >= 5)")
    ap.add_argument("--prova-risoluzione", action="store_true",
                    help="prova a secco con la risoluzione vera (in memoria, "
                         "solo SELECT sul live): report per --applica")
    ap.add_argument("--tenant-ids", type=Path, default=None,
                    help="JSON con i tenant da tenere d'occhio (es. i 376)")
    ap.add_argument("--campione", type=int, default=0,
                    help="n match accettati a caso dall'export (seme fisso)")
    ap.add_argument("--seme", type=int, default=42)
    ap.add_argument("--disegno", choices=("nuovo", "vecchio"), default="nuovo",
                    help="vecchio = controprova: la scheda entra come registry-id")
    ap.add_argument("--attesi", type=Path, default=None,
                    help="JSON tenant attesi in quarantena (controprova)")
    ap.add_argument("--completo", action="store_true",
                    help="tutta l'export, non un campione: richiesto da --applica")
    ap.add_argument("--applica", action="store_true",
                    help="DRY-RUN del merge su Postgres; scrive solo con --conferma")
    ap.add_argument("--annulla", action="store_true",
                    help="rollback chirurgico del merge: DRY-RUN di default, "
                         "scrive solo con --conferma")
    ap.add_argument("--conferma", action="store_true",
                    help="con --applica/--annulla: scrive davvero (richiede --backup-file)")
    ap.add_argument("--backup-file", default=None,
                    help="backup dichiarato, obbligatorio con --conferma")
    ap.add_argument("--batch-size", type=int, default=500,
                    help="match per transazione in --applica --conferma")
    args = ap.parse_args(argv)
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    if args.esporta_accettati or args.applica or args.annulla or args.prova_risoluzione:
        from nivult.ats import gleif_merge
        if args.esporta_accettati:
            gleif_merge.esporta_accettati(workdir)
        if args.prova_risoluzione:
            gleif_merge.prova_risoluzione(
                workdir, args.dsn or _dsn_ats(), tenant_ids_path=args.tenant_ids,
                campione=args.campione, seme=args.seme, disegno=args.disegno,
                completo=args.completo, attesi_path=args.attesi)
        if args.applica:
            gleif_merge.applica(workdir, args.dsn or _dsn_ats(),
                                conferma=args.conferma, backup_file=args.backup_file,
                                batch_size=args.batch_size)
        if args.annulla:
            gleif_merge.annulla(workdir, args.dsn or _dsn_ats(),
                                conferma=args.conferma, backup_file=args.backup_file)
        return 0
    tutte = not (args.scarica or args.staging or args.match or args.report)
    if args.scarica or tutte:
        inizio = time.perf_counter()
        scarica(workdir)
        _segna_fase(workdir, "scarica", time.perf_counter() - inizio)
    if args.staging or tutte:
        staging(workdir, dsn=args.dsn, refresh_snapshot=args.refresh_snapshot)
    if args.match or tutte:
        match(workdir)
    if args.report or tutte:
        report(workdir)
    return 0


if __name__ == "__main__":
    sys.exit(main())