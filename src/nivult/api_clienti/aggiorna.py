"""Il DuckDB dei clienti, rifatto ogni mattina DAGLI EXPORT.

Regola non negoziabile: l'API dei clienti non tocca il Postgres di
produzione — quel db regge gia' carico 20 coi demoni, e una query
lenta di un cliente non deve poter rallentare la raccolta. Qui si
leggono i .jsonl.gz che `nivult.ats.esporta` scrive in
/opt/nivult/exports e si costruisce un DuckDB a parte, che l'API apre
in sola lettura (vedi `dati.py`).

Atomico come esporta: si costruisce api-clienti.duckdb.tmp e poi
os.replace. Un lettore che ha il file aperto resta sul vecchio inode
(POSIX) e non si accorge di niente; i lettori nuovi vedono il nuovo.

Idempotente per costruzione: niente migrazioni ne' upsert, ogni giro
ricostruisce da zero. Con le ~800k righe delle attive il giro intero
e' dell'ordine del minuto — non vale la pena fare i furbi.

Guardia del disco (10/12/2026): il .tmp nasce accanto al db vivo e al
picco pesa ~1,1 volte il db — il 22/09/2026 un disco pieno ha ucciso il
checkpointer di Postgres e tutto il nightly. Un pre-volo rifiuta di
partire senza db×1,10 + margine liberi (AGG_MARGINE_DISCO_GB, default 15)
e durante il build un thread leggero controlla ogni 30 s
(AGG_GUARDIA_INTERVALLO_S) oltre ai controlli sincroni fra le fasi,
interrompendo la query in corso sotto AGG_SOGLIA_ABORT_GB (default 8).
In entrambi i casi il .tmp viene cancellato, il db live resta, l'esito
JSON e' «spazio insufficiente: conservato il db precedente» e il
processo esce con codice 2.

Schema: colonne tipizzate SOLO per quello che serve a filtrare e
ordinare; la riga intera resta in `raw` (il JSON originale, cosi' come
stava nel file). Quando esporta aggiunge un campo, il campo arriva ai
clienti senza toccare questo codice, e lo schema non si rompe mai per
una chiave in piu' o in meno.
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable

import duckdb

log = logging.getLogger("nivult.api_clienti.aggiorna")

CARTELLA = "/opt/nivult/exports"
NOME_DB = "api-clienti.duckdb"
# dove vive il db dell'API: di default accanto agli export, ma il disco di
# Hetzner e' piccolo e il file e' grande — su un volume dedicato si
# configura con API_CLIENTI_DB, senza toccare il codice (23/09/2026)
DB_PATH = os.environ.get("API_CLIENTI_DB",
                         os.path.join(CARTELLA, NOME_DB))

_DATA_RX = re.compile(r"-(\d{4}-\d{2}-\d{2})(?:-[0-9a-f]{12})?\.jsonl\.gz$")
_FLUSSO_RX = re.compile(r"novita-(\d{4})(\d{2})(\d{2})-")

# ── la guardia del disco ────────────────────────────────────────────────
MARGINE_DISCO_GB = 15.0     # pre-volo: servono db*1,10 + questo margine
SOGLIA_ABORT_GB = 8.0       # durante il build: sotto questo, stop pulito
GUARDIA_INTERVALLO_S = 30.0


class SpazioInsufficiente(Exception):
    """Il build e' stato rifiutato (pre-volo) o interrotto (guardia) per
    mancanza di spazio sul filesystem del db. `meta` e' l'esito JSON che
    il chiamante stampa: il db vivo non e' stato toccato."""

    def __init__(self, meta: dict):
        super().__init__(meta.get("stato", "spazio insufficiente"))
        self.meta = meta


def _env_gb(nome: str, default: float) -> float:
    try:
        return float(os.environ.get(nome, "") or default)
    except ValueError:
        return default


def _libero_gb(percorso: str) -> float:
    return shutil.disk_usage(percorso).free / 2**30


def _fs_del_db(destinazione: str) -> str:
    """Il filesystem che ospitera' il .tmp: la directory del db cosi' come
    configurata (senza risolvere symlink — il tmp nasce accanto al nome
    del db, e lì consuma i byte del picco)."""
    return os.path.dirname(os.path.abspath(destinazione))


class _GuardiaDisco:
    """Thread leggero: se il filesystem scende sotto la soglia, marca lo
    scatto e interrompe la query DuckDB in corso con `con.interrupt()`;
    il flusso principale converte l'interruzione nello stesso esito del
    pre-volo. Copre le fasi lunghe (il caricamento nativo di offerte e'
    UNA query sola, decine di minuti) dove i controlli sincroni fra le
    fasi non bastano."""

    def __init__(self, percorso_fs: str, soglia_gb: float, intervallo_s: float):
        self.fs = percorso_fs
        self.soglia_gb = soglia_gb
        self.intervallo_s = max(1.0, intervallo_s)
        self.scattata = False
        self.con = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def avvia(self) -> None:
        self._thread = threading.Thread(target=self._gira,
                                        name="guardia-disco", daemon=True)
        self._thread.start()

    def ferma(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _gira(self) -> None:
        while not self._stop.wait(self.intervallo_s):
            try:
                libero = _libero_gb(self.fs)
            except OSError:
                continue
            if libero < self.soglia_gb:
                self.scattata = True
                log.error("guardia disco: su %s restano %.1f GB liberi "
                          "(soglia %.1f): interrompo il build",
                          self.fs, libero, self.soglia_gb)
                con = self.con
                if con is not None:
                    try:
                        con.interrupt()
                    except Exception:                # noqa: BLE001, S110
                        # la connessione puo' chiudersi fra il controllo e
                        # l'interrupt: tanto la flag scattata ferma il build
                        pass
                return


def _ultimo(cartella: str, prefisso: str) -> str | None:
    """Il .jsonl.gz datato piu' recente per quel prefisso (None se manca).

    Il confronto e' sul nome: la data nel nome ordina da sola. Restano
    fuori «-ultimo» (link simbolico, stessa roba di quello datato) e
    «-campione» (collaudi ed assaggi, non sono il dataset).
    """
    cand = [p for p in glob.glob(os.path.join(cartella, f"{prefisso}-*.jsonl.gz"))
            if _DATA_RX.search(p) and "-campione" not in p]
    return max(cand) if cand else None


def _ultimo_di_oggi(cartella: str, prefisso: str) -> str | None:
    """Come _ultimo, ma solo se il file e' datato oggi (data nel nome)."""
    p = _ultimo(cartella, prefisso)
    if p and _DATA_RX.search(p).group(1) == dt.date.today().isoformat():
        return p
    return None


def _aspetta_export_oggi(cartella: str, minuti: int) -> None:
    """Pazienta che gli export DI OGGI ci siano entrambi.

    L'export delle 05:45 finisce quando finisce (07:17-07:21 misurati al
    momento del cron delle 07:40, gia' 07:58 il 29/09/2026: cresce coi
    dati) e l'archivia delle 06:20 porta via i file di ieri NEL
    FRATTEMPO — chi parte a orario fisso puo' trovare la cartella senza
    il file di oggi e costruire un db con le tabelle vuote (successo il
    29/09: aziende a zero per ore, reveal dei clienti a vuoto). Si
    aspetta a passi di 30 secondi; scaduta l'attesa si costruisce con
    quello che c'e' (il file di ieri vale piu' del vuoto).
    """
    if minuti <= 0:
        return
    scadenza = time.monotonic() + minuti * 60
    while True:
        mancanti = [p for p in ("offerte-attive", "aziende-segnali")
                    if not _ultimo_di_oggi(cartella, p)]
        if not mancanti:
            return
        if time.monotonic() >= scadenza:
            log.warning("export di oggi non comparsi entro %d minuti (%s): "
                        "costruisco con quello che c'e'", minuti, mancanti)
            return
        log.info("export di oggi ancora mancanti (%s): riprovo fra 30 secondi",
                 mancanti)
        time.sleep(30)


def _crea_tabelle(con: duckdb.DuckDBPyConnection) -> None:
    # le tabelle si creano SEMPRE, anche vuote: un export mancante deve
    # dare risposte vuote ai clienti, non errori SQL all'API
    con.execute("""CREATE TABLE offerte(
        id VARCHAR, title VARCHAR, ats VARCHAR, company_slug VARCHAR,
        company VARCHAR, country VARCHAR, city VARCHAR, language VARCHAR,
        seniority VARCHAR, remote VARCHAR, category VARCHAR,
        posted_at TIMESTAMP, technologies VARCHAR[], raw VARCHAR)""")
    con.execute("""CREATE TABLE aziende(
        ats VARCHAR, company_slug VARCHAR, company VARCHAR, country VARCHAR,
        industry VARCHAR, employees BIGINT, technologies VARCHAR[], raw VARCHAR)""")
    con.execute("""CREATE TABLE aziende_golden(
        ats VARCHAR, company_slug VARCHAR, company VARCHAR, country VARCHAR,
        industry VARCHAR, employees BIGINT, technologies VARCHAR[], raw VARCHAR)""")
    con.execute("""CREATE TABLE aziende_aliases(
        ats VARCHAR, company_slug VARCHAR, target_ats VARCHAR,
        target_company_slug VARCHAR, golden_id VARCHAR, raw VARCHAR)""")
    # t: l'istante dell'evento (first_seen per le new, closed_at per le
    # closed) — la chiave di ordinamento del delta feed
    con.execute("CREATE TABLE flusso(t TIMESTAMP, id VARCHAR, event VARCHAR,"
                " raw VARCHAR)")
    con.execute("CREATE TABLE copertura(chiave VARCHAR, valore DOUBLE)")
    con.execute("CREATE TABLE copertura_shadow(chiave VARCHAR, valore DOUBLE)")
    con.execute("CREATE TABLE meta(chiave VARCHAR, valore VARCHAR)")


# ── il caricamento nativo: DuckDB legge il .jsonl.gz in C++ ──────────
# La via Python riga-per-riga (executemany a lotti) sul corpus reale e'
# stata misurata il 23/09/2026: MAI finita in 2 ore (fsync su disco
# lento, 60 GB scritti per un file da 8, e il kernel l'ha uccisa una
# volta per memoria). Il caricamento tipizzato avviene nel motore: la
# riga resta in `raw` VERBATIM e le colonne sono estratte dal suo JSON.
# La ri-serializzazione con to_json(struct_pack) la gonfiava quasi
# doppia (\uXXXX per l'unicode) e la cambiava di forma (23/09/2026).
# 09/10/2026: un record-flusso con un testo gigante (33 MB: oltre il
# tetto di default di read_json, 16 MB) ha ucciso la build a valle, dopo
# offerte e aziende caricate. Il tetto si alza QUI, argomento della
# funzione — non esiste come parametro di sessione (provato, Catalog
# Error). E' un tetto di sicurezza, non un budget.
_READ = ("SELECT row_number() OVER () AS rn, * "
         "FROM read_json(?, format='newline_delimited', compression='gzip', "
         "maximum_object_size=134217728)")
# Una sola scansione read_csv: delimitatore assente dal JSONL e quoting
# spento conservano ogni riga verbatim senza join posizionali.
_READT = ("SELECT row_number() OVER () AS rn, linea FROM read_csv(?, "
          "delim='\\x01', header=false, columns={'linea': 'VARCHAR'}, "
          "quote='', escape='', "
          # il JSONL reale ha righe da 3 MB (immagini base64 dentro le
          # descrizioni): il tetto di linea di default (2 MB) tagliava
          # il flusso a meta' (23/09/2026). Alzato a 256 MB il 09/10/2026
          # per una riga da 33 MB. Senza buffer_size, DuckDB 1.5 alloca
          # 16 buffer da max_line_size (768 MB) anche con threads=1 e
          # memory_limit=1GB. buffer_size=max_line_size evita quel blocco
          # senza tagliare il testo: chi supera il tetto fa comunque errore.
          "max_line_size=50331648, buffer_size=50331648)")

# I timestamp dell'export (Postgres «2026-09-23 07:00:00+00:00» o ISO col
# fuso): TIMESTAMPTZ converte davvero («+02:00» diventa l'istante UTC,
# non troncato), ::TIMESTAMP toglie il fuso. La sessione e' sempre UTC
# (_configura), altrimenti DuckDB restituirebbe l'ora locale del server.
_TS_SQL = "timezone('UTC', TRY_CAST({c} AS TIMESTAMPTZ))"

_COLONNE_OFFERTE = (
    ("id", '"id"', ("id",)), ("title", '"title"', ("title",)),
    ("ats", '"ats"', ("ats",)), ("company_slug", '"company_slug"', ("company_slug",)),
    ("company", '"company"', ("company",)), ("country", '"country"', ("country",)),
    ("city", '"city"', ("city",)), ("language", '"language"', ("language",)),
    ("seniority", '"seniority"', ("seniority",)),
    ("remote", '"remote"::VARCHAR', ("remote",)),
    ("category", '"category"', ("category",)),
    ("posted_at", _TS_SQL.format(c='"posted_at"'), ("posted_at",)),
    ("technologies", '"technologies"', ("technologies",)),
)
_COLONNE_AZIENDE = (
    ("ats", '"ats"', ("ats",)), ("company_slug", '"company_slug"', ("company_slug",)),
    ("company", '"company"', ("company",)), ("country", '"country"', ("country",)),
    ("industry", '"industry"', ("industry",)),
    ("employees", 'TRY_CAST("employees" AS BIGINT)', ("employees",)),
    # l'export aziende ha technologies come lista di {technology, ...}:
    # in colonna i nomi soli (servono al filtro); il resto resta in raw
    ("technologies", 'list_transform("technologies", lambda x: x.technology)',
     ("technologies",)),
)
_COLONNE_ALIASES = tuple(
    (name, f'"{name}"', (name,))
    for name in ("ats", "company_slug", "target_ats", "target_company_slug", "golden_id")
)
# (nome colonna, espressione SQL o callable(set_sorgente)->SQL, colonne
# della sorgente che servono): se NESSUNA delle colonne servite esiste nel
# file, la colonna e' NULL. L'espressione puo' dipendere da PIU' colonne
# (la «t» del flusso): il callable riceve le colonne presenti e ripiega
# su NULL per quelle assenti — un file di sole «new» non ha closed_at.
_COLONNE_FLUSSO = (
    ("t",
     lambda disp: "COALESCE("
         + _TS_SQL.format(c='"updated_at"' if "updated_at" in disp else "NULL")
         + ", "
         + _TS_SQL.format(c='"first_seen"' if "first_seen" in disp else "NULL")
         + ", "
         + _TS_SQL.format(c='"closed_at"' if "closed_at" in disp else "NULL")
         + ")",
     ("updated_at", "first_seen", "closed_at")),
    ("id", '"id"', ("id",)), ("event", '"event"', ("event",)),
)


def _json_espr(expr: str) -> str:
    if expr == 'list_transform("technologies", lambda x: x.technology)':
        return ("list_transform(CAST(json_extract(linea,'$.technologies') AS JSON[]), "
                "lambda x: json_extract_string(x,'$.technology'))")
    if expr == '"remote"::VARCHAR':
        return "json_extract_string(linea,'$.remote')::VARCHAR"
    if expr == '"technologies"':
        return "CAST(json_extract(linea,'$.technologies') AS VARCHAR[])"
    if re.fullmatch(r'"[A-Za-z_][A-Za-z0-9_]*"', expr):
        return f"json_extract_string(linea,'$.{expr[1:-1]}')"
    return re.sub(r'"([A-Za-z_][A-Za-z0-9_]*)"',
                  lambda m: f"json_extract_string(linea,'$.{m.group(1)}')", expr)


def _id_raw_mismatch(con: duckdb.DuckDBPyConnection) -> int:
    return con.execute(
        "SELECT count(*) FROM offerte WHERE id<>json_extract_string(raw,'$.id')").fetchone()[0]


def _carica_nativa(con: duckdb.DuckDBPyConnection, percorso: str,
                   tabella: str, colonne: tuple, dove: str = "") -> int:
    disponibili = {r[0] for r in con.execute(
        f"DESCRIBE {_READ}", [percorso]).fetchall()}
    disponibili.discard("rn")
    sel = ", ".join(f"{_json_espr(expr(disponibili) if callable(expr) else expr)} AS {nome}"
                    if any(f in disponibili for f in fonti)
                    else f"NULL AS {nome}"
                    for nome, expr, fonti in colonne)
    interna = f"SELECT {sel}, linea AS raw FROM ({_READT})"
    if dove:
        interna = f"SELECT * FROM ({interna}) WHERE {dove}"
    n = con.execute(f"INSERT INTO {tabella} {interna}", [percorso]).fetchone()
    if tabella == "offerte":
        mismatch = _id_raw_mismatch(con)
        if mismatch:
            raise ValueError(f"id/raw mismatch nel caricamento: {mismatch}")
    return int(n[0]) if n else 0


def _carica_flusso(con: duckdb.DuckDBPyConnection, cartella: str,
                   giorni: int, temp_dir: str,
                   controlla: Callable | None = None) -> int:
    """I novita-* degli ultimi `giorni` giorni, scelti dalla data nel nome.

    Il file delle 09:15 contiene gli eventi fra il giro delle 09:00 e
    quello delle 09:15: la data nel nome e' la data degli eventi, e
    scegliere per nome basta — non serve rileggere il contenuto per
    decidere. Un file rotto non ferma il giro: il delta feed si ricostruisce
    da solo al file successivo. `controlla`, se passata, viene chiamata
    prima di ogni file: la guardia disco interrompe il giro fra un file e
    l'altro senza risultare un «file illeggibile».
    """
    taglio = dt.date.today() - dt.timedelta(days=giorni)
    n = 0
    with tempfile.TemporaryDirectory(prefix="flusso-stage-", dir=temp_dir) as staging:
        stage = os.path.join(staging, "flusso.duckdb")
        con.execute("ATTACH " + _sql_stringa(stage) + " AS stage")
        try:
            con.execute("CREATE TABLE stage.flusso("
                        "t TIMESTAMP, id VARCHAR, event VARCHAR, raw VARCHAR)")
            con.execute("SET max_temp_directory_size = '100GB'")
            con.execute("SET preserve_insertion_order = false")
            for percorso in sorted(glob.glob(
                    os.path.join(cartella, "flusso", "novita-*.jsonl.gz"))):
                try:
                    m = _FLUSSO_RX.search(os.path.basename(percorso))
                    if not m:
                        continue
                    data_file = dt.date(*map(int, m.groups()))
                    if data_file < taglio:
                        continue
                    if controlla is not None:
                        controlla()
                    caricati = _carica_nativa(
                        con, percorso, "stage.flusso", _COLONNE_FLUSSO,
                        dove="t IS NOT NULL")
                    con.execute("CHECKPOINT stage")
                    n += caricati
                except SpazioInsufficiente:
                    raise
                except Exception as e:               # noqa: BLE001
                    log.warning("flusso: %s illeggibile (%s), salto", percorso, e)
            con.execute("INSERT INTO flusso SELECT * FROM stage.flusso")
            con.execute("CHECKPOINT")
        finally:
            con.execute("DETACH stage")
    return n


def _carica_copertura(con: duckdb.DuckDBPyConnection, manifest: dict) -> dict:
    """Carica i fill-rate dello stesso manifest validato per i file."""
    copertura = manifest.get("coverage") or {}
    if copertura:
        con.executemany("INSERT INTO copertura VALUES (?, ?)",
                        [(k, float(v)) for k, v in copertura.items()])
    # la copertura delle aziende viaggia nella stessa tabella, col
    # prefisso che la distingue (27/09/2026): `az:domain` ecc.
    copertura_az = manifest.get("coverage_aziende") or {}
    if copertura_az:
        con.executemany("INSERT INTO copertura VALUES (?, ?)",
                        [("az:" + k, float(v)) for k, v in copertura_az.items()])
    # Anche copertura_shadow porta i fill-rate delle offerte (stessi di
    # `copertura`) accanto agli `az:*` golden: senza i campi offerta,
    # leggerla in modalita' shadow lasciava /v1/coverage senza percentuali.
    righe_shadow = [(k, float(v)) for k, v in copertura.items()]
    copertura_shadow = (manifest.get("coverage_shadow")
                        or manifest.get("coverage_aziende") or {})
    righe_shadow += [("az:" + k, float(v)) for k, v in copertura_shadow.items()]
    if righe_shadow:
        con.executemany("INSERT INTO copertura_shadow VALUES (?, ?)", righe_shadow)
    return manifest


def _meta_live(db_path: str) -> dict:
    """La tabella meta del db live ({} se manca, non si apre o e' vecchia).

    Serve alla guardia «gia' aggiornato»: se il db live dichiara di essere
    stato costruito sugli STESSI file che costruiremmo ora, ricostruire e'
    solo 20 minuti di CPU e 70 GB riscritti per un risultato identico.
    """
    try:
        con = duckdb.connect(db_path, read_only=True)
    except Exception:                            # noqa: BLE001
        return {}
    try:
        return {k: v for k, v in
                con.execute("SELECT chiave, valore FROM meta").fetchall()}
    except Exception:                            # noqa: BLE001
        return {}
    finally:
        con.close()


def _tabella_non_vuota(db_path: str, tabella: str) -> bool:
    """La build live attuale ha righe in quella tabella? (False anche se
    il db non esiste o non si apre: in quel caso non c'e' nulla da
    proteggere e si costruisce normalmente.)"""
    try:
        con = duckdb.connect(db_path, read_only=True)
    except Exception:                            # noqa: BLE001
        return False
    try:
        return con.execute(f"SELECT 1 FROM {tabella} LIMIT 1"
                           ).fetchone() is not None
    except Exception:                            # noqa: BLE001
        return False
    finally:
        con.close()


def _sql_stringa(valore: str) -> str:
    return "'" + valore.replace("'", "''") + "'"


def _configura(con: duckdb.DuckDBPyConnection, temp_dir: str) -> None:
    memoria = os.environ.get("AGG_MEMORIA")
    if not memoria:
        try:
            ram = (os.sysconf("SC_PHYS_PAGES")
                   * os.sysconf("SC_PAGE_SIZE"))
            memoria = f"{max(512, int(ram * 0.55 / 1048576))}MB"
        except (ValueError, OSError):
            memoria = "3GB"
    thread = int(os.environ.get("AGG_THREADS", "2"))
    if thread < 1:
        raise ValueError("AGG_THREADS deve essere almeno 1")
    con.execute("SET memory_limit = " + _sql_stringa(memoria))
    con.execute("SET preserve_insertion_order = false")
    con.execute(f"SET threads = {thread}")
    con.execute("SET temp_directory = " + _sql_stringa(temp_dir))
    con.execute("SET TimeZone = 'UTC'")


def _manifest(cartella: str) -> dict:
    try:
        with open(os.path.join(cartella, "manifest-ultimo.json")) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def _ultima_coppia_valida(cartella: str) -> tuple[str | None, str | None]:
    candidate = []
    for offerte in glob.glob(os.path.join(cartella, "offerte-attive-*.jsonl.gz")):
        nome = os.path.basename(offerte)
        if not _DATA_RX.search(nome) or "-campione" in nome:
            continue
        suffisso = nome.removeprefix("offerte-attive-")
        aziende = os.path.join(cartella, "aziende-segnali-" + suffisso)
        if _file_valido(offerte) and _file_valido(aziende):
            candidate.append((suffisso, offerte, aziende))
    if not candidate:
        return None, None
    _, offerte, aziende = max(candidate)
    return offerte, aziende


def _sorgenti_export(cartella: str) -> tuple[str | None, str | None, dict]:
    manifest = _manifest(cartella)
    files = manifest.get("files") or {}
    if manifest.get("state") == "ready" and files:
        def percorso(*nomi):
            nome = next((files.get(n) for n in nomi if files.get(n)), None)
            if not nome or os.path.basename(nome) != nome:
                raise ValueError("nome file non sicuro nel manifest")
            return os.path.join(cartella, nome)
        offerte = percorso("jobs", "offerte")
        aziende = percorso("companies", "aziende")
        if _file_valido(offerte) and _file_valido(aziende):
            return offerte, aziende, manifest
        log.warning("manifest ready con file assenti o vuoti: cerco una coppia valida")
    offerte, aziende = _ultima_coppia_valida(cartella)
    return offerte, aziende, {}


def _file_manifest(cartella: str, manifest: dict, chiave: str) -> str | None:
    if manifest.get("state") != "ready":
        return None
    nome = (manifest.get("files") or {}).get(chiave)
    if not nome:
        return None
    if os.path.basename(nome) != nome:
        raise ValueError("nome file non sicuro nel manifest")
    percorso = os.path.join(cartella, nome)
    return percorso if _file_valido(percorso) else None


def _prepara_tech_actual(con: duckdb.DuckDBPyConnection, *,
                         persistente: bool = False) -> None:
    con.execute("DROP TABLE IF EXISTS _dq_actual")
    con.execute(f"""CREATE {'TABLE' if persistente else 'TEMP TABLE'} _dq_actual AS
        SELECT ats,company_slug,trim(t) technology,count(distinct id) n
        FROM offerte,UNNEST(technologies) u(t) WHERE trim(t)<>''
        GROUP BY 1,2,3""")
    if persistente:
        con.execute("CHECKPOINT")


def _prepara_tech_declared(con: duckdb.DuckDBPyConnection, *,
                           persistente: bool = False,
                           percorso: str | None = None) -> None:
    con.execute("DROP TABLE IF EXISTS _dq_declared")
    tabella = "TABLE" if persistente else "TEMP TABLE"
    if percorso:
        con.execute(f"""CREATE {tabella} _dq_declared AS
            SELECT ats,company_slug,trim(t.technology) technology,t.active_jobs n
            FROM read_json(?,format='newline_delimited',compression='gzip',columns={{
                'ats':'VARCHAR','company_slug':'VARCHAR',
                'technologies':'STRUCT(technology VARCHAR,active_jobs BIGINT)[]'}},
                union_by_name=true),UNNEST(technologies) u(t)
            WHERE trim(t.technology)<>''""", [percorso])
    else:
        con.execute(f"""CREATE {tabella} _dq_declared AS
            SELECT ats,company_slug,trim(t->>'technology') technology,
                   TRY_CAST(t->>'active_jobs' AS BIGINT) n
            FROM aziende,UNNEST(CAST(json_extract(raw,'$.technologies') AS JSON[])) u(t)
            WHERE trim(t->>'technology')<>''""")
    if persistente:
        con.execute("CHECKPOINT")


def _tech_count_mismatch(con: duckdb.DuckDBPyConnection) -> int:
    return con.execute(
        "SELECT count(*) FROM _dq_declared d LEFT JOIN _dq_actual a "
        "USING(ats,company_slug,technology) "
        "WHERE coalesce(a.n,0)<>d.n").fetchone()[0]


def _controlla_invarianti(con: duckdb.DuckDBPyConnection, *,
                          aggregati_pronti: bool = False) -> dict[str, int]:
    conteggi = {}
    try:
        if aggregati_pronti:
            conteggi["tech_count_mismatch"] = _tech_count_mismatch(con)
            con.execute("DROP TABLE _dq_declared")
            con.execute("DROP TABLE _dq_actual")
        conteggi["orphan_jobs"] = con.execute(
            "SELECT count(*) FROM offerte o LEFT JOIN aziende a "
            "ON a.ats=o.ats AND a.company_slug=o.company_slug "
            "WHERE a.company_slug IS NULL").fetchone()[0]
        conteggi["companies_without_jobs"] = con.execute(
            "SELECT count(*) FROM aziende a LEFT JOIN offerte o "
            "ON a.ats=o.ats AND a.company_slug=o.company_slug "
            "WHERE o.id IS NULL").fetchone()[0]
        job_tec = ("SELECT DISTINCT ats,company_slug,trim(t) technology "
                   "FROM offerte,UNNEST(technologies) u(t) WHERE trim(t)<>''")
        co_tec = ("SELECT DISTINCT ats,company_slug,trim(t) technology "
                  "FROM aziende,UNNEST(technologies) u(t) WHERE trim(t)<>''")
        conteggi["missing_tech_pairs"] = con.execute(
            f"WITH j AS ({job_tec}), c AS ({co_tec}) "
            "SELECT count(*) FROM j LEFT JOIN c USING(ats,company_slug,technology) "
            "WHERE c.technology IS NULL").fetchone()[0]
        conteggi["ghost_tech_pairs"] = con.execute(
            f"WITH j AS ({job_tec}), c AS ({co_tec}) "
            "SELECT count(*) FROM c LEFT JOIN j USING(ats,company_slug,technology) "
            "WHERE j.technology IS NULL").fetchone()[0]
        conteggi["company_count_mismatch"] = con.execute(
            "WITH n AS (SELECT ats,company_slug,count(*) n FROM offerte GROUP BY 1,2) "
            "SELECT count(*) FROM aziende a LEFT JOIN n "
            "ON a.ats=n.ats AND a.company_slug=n.company_slug "
            "WHERE coalesce(n.n,0)<>TRY_CAST(json_extract_string(a.raw,'$.active_jobs') AS BIGINT)").fetchone()[0]
        if not aggregati_pronti:
            _prepara_tech_actual(con)
            _prepara_tech_declared(con)
            conteggi["tech_count_mismatch"] = _tech_count_mismatch(con)
    finally:
        con.execute("DROP TABLE IF EXISTS _dq_declared")
        con.execute("DROP TABLE IF EXISTS _dq_actual")
    return conteggi


def _file_valido(percorso: str | None) -> bool:
    return bool(percorso and os.path.isfile(percorso) and os.path.getsize(percorso) > 0)


def costruisci(cartella: str = CARTELLA, flusso_giorni: int = 7,
               db_path: str | None = None, attesa_minuti: int = 60,
               forza: bool = False) -> dict:
    destinazione = (db_path or os.environ.get("API_CLIENTI_DB")
                    or os.path.join(cartella, NOME_DB))
    cartella_dest = os.path.dirname(os.path.abspath(destinazione))
    if cartella_dest.startswith("/mnt/") and not os.path.ismount(cartella_dest):
        raise SystemExit(f"il volume {cartella_dest} non e' montato: "
                         "non costruisco il db sul disco di root")
    os.makedirs(cartella_dest, exist_ok=True)
    tmp = destinazione + ".tmp"
    for p in (tmp, tmp + ".wal"):
        try:
            os.remove(p)
        except OSError:
            pass
    _aspetta_export_oggi(cartella, attesa_minuti)
    f_offerte, f_aziende, manifest = _sorgenti_export(cartella)
    mancanti = [nome for nome, p in (("offerte-attive", f_offerte),
                                     ("aziende-segnali", f_aziende))
                if p is None]
    data_offerte = _DATA_RX.search(f_offerte).group(1) if f_offerte else None
    data_aziende = _DATA_RX.search(f_aziende).group(1) if f_aziende else None
    if data_offerte and data_aziende and data_offerte != data_aziende \
            and manifest.get("publish_mode") != "companies_only":
        raise SystemExit(f"export non allineati: offerte {data_offerte}, "
                         f"aziende {data_aziende} — non sostituisco il db live")
    data_export = data_offerte or data_aziende
    if not mancanti and (not _file_valido(f_offerte) or not _file_valido(f_aziende)):
        raise FileNotFoundError("file referenziati dal manifest assenti o vuoti")
    # Guardia «gia' aggiornato»: la rete di sicurezza del pomeriggio (cron
    # delle 14:30) deve costare secondi, non una seconda build da 70 GB,
    # quando la catena esporta && aggiorna ha gia' fatto il suo corso. Il
    # confronto e' sui FILE sorgente registrati in meta alla build: un
    # export rifatto (nuovo suffisso nel nome) o un --flusso-giorni diverso
    # fanno ripartire la build; --forza la impone a mano. Il flusso delta
    # resta quello della prima build del giorno: stessa freschezza di prima
    # che la rete esistesse.
    if not forza and _file_valido(f_offerte) and _file_valido(f_aziende):
        live = _meta_live(destinazione)
        if (live.get("file_offerte") == f_offerte
                and live.get("file_aziende") == f_aziende
                and live.get("flusso_giorni") == str(flusso_giorni)):
            log.info("db gia' costruito su questi export (%s + %s): "
                     "niente da fare", os.path.basename(f_offerte),
                     os.path.basename(f_aziende))
            live["stato"] = "saltato: db gia' aggiornato a questi export"
            return live
    # Pre-volo sullo spazio (10/12/2026): il .tmp nasce accanto al db vivo e
    # al picco pesa ~1,1 volte il db — senza db*1,10 + margine liberi NON si
    # costruisce: il db live resta, il log dice i numeri e il chiamante esce
    # non-zero (main stampa meta e ritorna 2).
    fs_db = _fs_del_db(destinazione)
    margine = _env_gb("AGG_MARGINE_DISCO_GB", MARGINE_DISCO_GB)
    db_gb = os.path.getsize(destinazione) / 2**30 if os.path.exists(destinazione) else 0.0
    richiesto_gb = db_gb * 1.10 + margine
    try:
        libero_gb = _libero_gb(fs_db)
    except OSError as e:
        raise SystemExit(f"impossibile misurare lo spazio su {fs_db}: {e}")
    if libero_gb < richiesto_gb:
        meta = {
            "stato": "spazio insufficiente: conservato il db precedente",
            "filesystem": fs_db,
            "spazio_libero_gb": round(libero_gb, 1),
            "spazio_richiesto_gb": round(richiesto_gb, 1),
            "dimensione_db_gb": round(db_gb, 1),
            "margine_gb": margine,
            "generato_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        }
        log.error("pre-volo spazio: su %s liberi %.1f GB, richiesti %.1f "
                  "(db %.1f x1.10 + margine %.0f GB): non costruisco, il "
                  "db live resta al suo posto", fs_db, libero_gb,
                  richiesto_gb, db_gb, margine)
        raise SpazioInsufficiente(meta)
    volume_temp = "/mnt/HC_Volume_106941692"
    temp_radice = os.environ.get(
        "DUCKDB_TEMP_DIR",
        os.path.join(volume_temp, "duckdb-tmp")
        if os.path.ismount(volume_temp) else cartella_dest)
    os.makedirs(temp_radice, exist_ok=True)
    soglia_abort = _env_gb("AGG_SOGLIA_ABORT_GB", SOGLIA_ABORT_GB)
    guardia = _GuardiaDisco(
        fs_db, soglia_abort,
        _env_gb("AGG_GUARDIA_INTERVALLO_S", GUARDIA_INTERVALLO_S))

    def _meta_abort(libero: float | None = None) -> dict:
        if libero is None:
            try:
                libero = _libero_gb(fs_db)
            except OSError:
                libero = -1.0
        return {
            "stato": "spazio insufficiente: conservato il db precedente",
            "filesystem": fs_db,
            "spazio_libero_gb": round(libero, 1),
            "spazio_soglia_abort_gb": soglia_abort,
            "dimensione_db_gb": round(db_gb, 1),
            "generato_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        }

    # controlli sincroni fra le fasi: il thread copre l'interno delle query
    # lunghe, questi coprono i passaggi fra fase e fase
    def _controllo_guardia() -> None:
        if guardia.scattata:
            raise SpazioInsufficiente(_meta_abort())
        try:
            libero = _libero_gb(fs_db)
        except OSError:
            return
        if libero < soglia_abort:
            guardia.scattata = True
            raise SpazioInsufficiente(_meta_abort(libero))

    def _pulisci_tmp() -> None:
        for p in (tmp, tmp + ".wal"):
            try:
                os.remove(p)
            except OSError:
                pass

    try:
        guardia.avvia()
        with tempfile.TemporaryDirectory(prefix="build-", dir=temp_radice) as temp_dir:
            log.info("DuckDB temp_directory: %s", temp_dir)
            con = duckdb.connect(tmp)
            guardia.con = con
            _configura(con, temp_dir)
            _controllo_guardia()
            _crea_tabelle(con)
            n_offerte = _carica_nativa(con, f_offerte, "offerte",
                                       _COLONNE_OFFERTE) if f_offerte else 0
            _controllo_guardia()
            n_aziende = _carica_nativa(con, f_aziende, "aziende",
                                       _COLONNE_AZIENDE) if f_aziende else 0
            f_golden = _file_manifest(cartella, manifest, "golden_companies")
            f_aliases = _file_manifest(cartella, manifest, "aliases")
            n_golden = (_carica_nativa(con, f_golden, "aziende_golden", _COLONNE_AZIENDE)
                        if f_golden else 0)
            n_aliases = (_carica_nativa(con, f_aliases, "aziende_aliases", _COLONNE_ALIASES)
                         if f_aliases else 0)
            _controllo_guardia()
            con.execute("CHECKPOINT")
            con.close()
            con = duckdb.connect(tmp)
            guardia.con = con
            _configura(con, temp_dir)
            invarianti = {}
            if n_offerte and n_aziende:
                _prepara_tech_actual(con, persistente=True)
                con.close()
                con = duckdb.connect(tmp)
                guardia.con = con
                _configura(con, temp_dir)
                _prepara_tech_declared(con, persistente=True, percorso=f_aziende)
                con.close()
                con = duckdb.connect(tmp)
                guardia.con = con
                _configura(con, temp_dir)
                invarianti = _controlla_invarianti(con, aggregati_pronti=True)
            if any(invarianti.values()):
                raise ValueError(f"invarianti export falliti: {invarianti}")
            _controllo_guardia()
            con.close()
            con = duckdb.connect(tmp)
            guardia.con = con
            _configura(con, temp_dir)
            n_flusso = _carica_flusso(con, cartella, flusso_giorni, temp_dir,
                                      controlla=_controllo_guardia)
            _controllo_guardia()
            manifest = _carica_copertura(con, manifest)
            inizio_flusso = dt.datetime.combine(
                dt.date.today() - dt.timedelta(days=flusso_giorni), dt.time.min,
                tzinfo=dt.UTC)
            meta = {
                "stato": "mancano gli export di oggi" if mancanti else "ok",
                "data_export": data_export or "",
                "offerte": n_offerte,
                "aziende": n_aziende,
                "aziende_golden": n_golden,
                "aziende_aliases": n_aliases,
                "flusso": n_flusso,
                "flusso_giorni": flusso_giorni,
                "flusso_dal": inizio_flusso.isoformat(),
                "file_offerte": f_offerte or "",
                "file_aziende": f_aziende or "",
                "technology_source": manifest.get("technology_source", "tecnologie_v1"),
                "technology_fallback": manifest.get("technology_fallback", True),
                "technology_fallback_reason": manifest.get("technology_fallback_reason") or "",
                "invarianti": json.dumps(invarianti, sort_keys=True),
                "generato_at": dt.datetime.now(dt.UTC)
                               .isoformat(timespec="seconds"),
                # le attribuzioni delle fonti di terzi dichiarate nel manifest
                # dell'export (campo nuovo: si aggiunge, mai si rinominano o
                # tolgono chiavi): le espone /v1/coverage senza leggere JSON
                "third_party_attributions": json.dumps(
                    manifest.get("third_party_attributions") or [], sort_keys=True),
            }
            # copertura golden sulle aziende con offerte aperte (chiavi
            # nuove del manifest): solo se presenti, il ripiego sta in dati.py
            if manifest.get("coverage_shadow_hiring"):
                meta["coverage_shadow_hiring"] = json.dumps(
                    manifest["coverage_shadow_hiring"], sort_keys=True)
                meta["companies_total"] = manifest.get("companies_total")
                meta["companies_hiring"] = manifest.get("companies_hiring")
            con.executemany("INSERT INTO meta VALUES (?, ?)",
                            [(k, str(v)) for k, v in meta.items()])
            con.close()
        svuotate = [t for t, n in (("offerte", n_offerte), ("aziende", n_aziende))
                    if n == 0 and _tabella_non_vuota(destinazione, t)]
        n_cop = len(manifest.get("coverage") or {}) + \
            len(manifest.get("coverage_aziende") or {})
        if n_cop == 0 and _tabella_non_vuota(destinazione, "copertura"):
            svuotate.append("copertura")
        if svuotate:
            os.remove(tmp)
            log.error("tabelle che diventerebbero vuote: %s — il db live "
                      "precedente resta al suo posto", svuotate)
            meta["stato"] = ("export mancanti: conservato il db precedente "
                             "con le tabelle piene")
            return meta
        if not mancanti and (not _file_valido(f_offerte) or not _file_valido(f_aziende)):
            raise FileNotFoundError("file referenziati dal manifest assenti o vuoti")
        expected_jobs = manifest.get("rows") if manifest.get("state") == "ready" else None
        expected_companies = (manifest.get("companies_rows")
                              if manifest.get("state") == "ready" else None)
        if expected_jobs is not None and int(expected_jobs) != n_offerte:
            raise ValueError(f"righe jobs diverse dal manifest: {expected_jobs} != {n_offerte}")
        if expected_companies is not None and int(expected_companies) != n_aziende:
            raise ValueError(
                f"righe companies diverse dal manifest: {expected_companies} != {n_aziende}")
        os.replace(tmp, destinazione)
    except SpazioInsufficiente:
        # la guardia (sincrona o thread) ha fermato il build: il .tmp e i
        # suoi temporanei vanno via, il db live non e' mai stato toccato
        _pulisci_tmp()
        raise
    except Exception as e:
        _pulisci_tmp()
        if guardia.scattata:
            raise SpazioInsufficiente(_meta_abort()) from e
        raise
    finally:
        guardia.ferma()
    log.info("api-clienti.duckdb: %d offerte, %d aziende, %d eventi flusso, "
             "copertura %d campi, export del %s — %.1f MB",
             n_offerte, n_aziende, n_flusso, len(manifest.get("coverage") or {}),
             data_export, os.path.getsize(destinazione) / 1e6)
    return meta


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="nivult.api_clienti.aggiorna")
    ap.add_argument("--cartella", default=CARTELLA,
                    help="dove stanno gli export (default %(default)s)")
    ap.add_argument("--flusso-giorni", type=int, default=7,
                    help="quanti giorni di delta feed tenere (default %(default)s; "
                         "il cron conserva i file novita per 7 giorni)")
    ap.add_argument("--attesa-export", type=int, default=60, metavar="MINUTI",
                    help="quanto aspettare gli export di oggi prima di "
                         "costruire comunque (default %(default)s; 0 = subito)")
    ap.add_argument("--forza", action="store_true",
                    help="ricostruisci anche se il db live risulta gia' "
                         "costruito sugli stessi export")
    args = ap.parse_args(argv)
    try:
        meta = costruisci(args.cartella, args.flusso_giorni,
                          attesa_minuti=args.attesa_export,
                          forza=args.forza)
    except SpazioInsufficiente as e:
        # rifiutato o interrotto per mancanza di spazio: il db live resta,
        # l'esito e' JSON come al solito ma il codice NON e' zero
        print(json.dumps(e.meta, ensure_ascii=False))
        return 2
    print(json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
