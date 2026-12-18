"""Snapshot GeoNames locale, importabile in streaming e risoluzione fail-closed.

``costruisci_snapshot(raw_dir, output, ...)`` legge ``cities1000`` (oppure
``cities5000``), ``admin1CodesASCII``, ``countryInfo`` e ``alternateNamesV2``
da file di testo o zip. Il risultato e' un file SQLite versionato, pubblicato
con un symlink atomico. ``NIVULT_GEONAMES_SNAPSHOT`` configura il resolver
condiviso; un percorso assente o un database corrotto producono risultati
``unresolved``, mai un fallback geografico implicito.

Kosovo: GeoNames usa ISO2 ``XK``, ma l'elenco ``iso_paesi`` del database
Nivult non lo comprende. Per coerenza l'import lo ESCLUDE per default, righe
country/admin/citta' e alias compresi. ``kosovo="includi"`` abilita
esplicitamente il supporto; ``kosovo="escludi"`` e' l'unica altra policy.
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
import unicodedata
import weakref
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Self, TextIO

from .paesi_alias import iso_da_nome_intero

ENV_SNAPSHOT = "NIVULT_GEONAMES_SNAPSHOT"
SCHEMA_VERSION = "1"
LINGUE_ALIAS = frozenset({"en", "it", "de", "fr", "es", "pt", "nl", "pl"})
LINGUE_ALIAS_ESCLUSE = frozenset({"iata", "icao", "post", "abbr", "link"})
_BATCH = 5000

_DDL = """
CREATE TABLE meta (chiave TEXT PRIMARY KEY, valore TEXT NOT NULL);
CREATE TABLE luoghi (
    geonameid INTEGER PRIMARY KEY,
    tipo TEXT NOT NULL CHECK (tipo IN ('country', 'admin1', 'city')),
    nome TEXT NOT NULL,
    nome_chiave TEXT NOT NULL,
    country TEXT,
    admin1 TEXT,
    iso3 TEXT,
    lat REAL,
    lon REAL,
    popolazione INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE nomi (
    nome_chiave TEXT NOT NULL,
    geonameid INTEGER NOT NULL,
    lingua TEXT,
    preferito INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (nome_chiave, geonameid)
) WITHOUT ROWID;
CREATE TABLE alias_raw (
    nome_chiave TEXT NOT NULL,
    geonameid INTEGER NOT NULL,
    lingua TEXT,
    preferito INTEGER NOT NULL DEFAULT 0
);
"""


def _chiave(valore: str | None) -> str:
    testo = unicodedata.normalize("NFKD", valore or "")
    testo = "".join(c for c in testo if not unicodedata.combining(c)).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w]+", " ", testo)).strip()


@dataclass(frozen=True, slots=True)
class GeoResult:
    geonameid: int | None = None
    country: str | None = None
    state: str | None = None
    city: str | None = None
    lat: float | None = None
    lon: float | None = None
    remote_scope: str | None = None
    status: str = "unresolved"

    def to_dict(self) -> dict:
        return asdict(self)


@contextmanager
def _testo_sorgente(raw_dir: Path, nome: str) -> Iterator[TextIO]:
    candidato = raw_dir / nome
    if candidato.is_file():
        with candidato.open("r", encoding="utf-8", errors="replace") as f:
            yield f
        return
    archivio = raw_dir / f"{nome}.zip"
    if archivio.is_file():
        with zipfile.ZipFile(archivio) as zf:
            membri = [n for n in zf.namelist()
                      if n.rsplit("/", 1)[-1] in (nome, f"{nome}.txt")]
            if not membri:
                raise FileNotFoundError(f"{nome} non presente in {archivio}")
            with zf.open(membri[0]) as grezzo:
                import io
                with io.TextIOWrapper(grezzo, encoding="utf-8", errors="replace") as f:
                    yield f
        return
    testo = raw_dir / f"{nome}.txt"
    if testo.is_file():
        with testo.open("r", encoding="utf-8", errors="replace") as f:
            yield f
        return
    raise FileNotFoundError(f"manca {nome}[.txt/.zip] in {raw_dir}")


def _lotti(conn: sqlite3.Connection, sql: str, righe: Iterator[tuple]) -> None:
    lotto: list[tuple] = []
    for riga in righe:
        lotto.append(riga)
        if len(lotto) >= _BATCH:
            conn.executemany(sql, lotto)
            lotto.clear()
    if lotto:
        conn.executemany(sql, lotto)


def _intero(valore: str, default: int = 0) -> int:
    try:
        return int(valore)
    except (TypeError, ValueError):
        return default


def _reale(valore: str) -> float | None:
    try:
        return float(valore)
    except (TypeError, ValueError):
        return None


def _importa_citta(conn: sqlite3.Connection, raw_dir: Path, nome: str, xk: bool) -> None:
    sql = """INSERT OR REPLACE INTO luoghi
             (geonameid, tipo, nome, nome_chiave, country, admin1, lat, lon, popolazione)
             VALUES (?, 'city', ?, ?, ?, ?, ?, ?, ?)"""

    def righe() -> Iterator[tuple]:
        with _testo_sorgente(raw_dir, nome) as f:
            for linea in f:
                c = linea.rstrip("\r\n").split("\t")
                if len(c) < 15 or not _intero(c[0]) or not c[1].strip():
                    continue
                if c[8].upper() == "XK" and not xk:
                    continue
                yield (_intero(c[0]), c[1].strip(), _chiave(c[1]),
                       c[8].upper() or None, c[10] or None, _reale(c[4]), _reale(c[5]),
                       _intero(c[14]))

    _lotti(conn, sql, righe())


def _importa_admin1(conn: sqlite3.Connection, raw_dir: Path, xk: bool) -> None:
    sql = """INSERT OR REPLACE INTO luoghi
             (geonameid, tipo, nome, nome_chiave, country, admin1)
             VALUES (?, 'admin1', ?, ?, ?, ?)"""

    def righe() -> Iterator[tuple]:
        with _testo_sorgente(raw_dir, "admin1CodesASCII") as f:
            for linea in f:
                c = linea.rstrip("\r\n").split("\t")
                if len(c) < 4 or "." not in c[0] or not _intero(c[3]):
                    continue
                country, admin1 = c[0].split(".", 1)
                if country.upper() == "XK" and not xk:
                    continue
                yield (_intero(c[3]), c[1].strip(), _chiave(c[1]),
                       country.upper(), admin1)

    _lotti(conn, sql, righe())


def _importa_paesi(conn: sqlite3.Connection, raw_dir: Path, xk: bool) -> None:
    sql = """INSERT OR REPLACE INTO luoghi
             (geonameid, tipo, nome, nome_chiave, country, iso3, popolazione)
             VALUES (?, 'country', ?, ?, ?, ?, ?)"""

    def righe() -> Iterator[tuple]:
        with _testo_sorgente(raw_dir, "countryInfo") as f:
            for linea in f:
                if not linea.strip() or linea.startswith("#"):
                    continue
                c = linea.rstrip("\r\n").split("\t")
                if len(c) < 17:
                    continue
                geonameid = _intero(c[16])
                iso2 = c[0].strip().upper()
                if not geonameid or not iso2 or (iso2 == "XK" and not xk):
                    continue
                yield (geonameid, c[4].strip(), _chiave(c[4]), iso2,
                       c[2].strip().upper() or None, _intero(c[7]))

    _lotti(conn, sql, righe())


def _importa_alias(conn: sqlite3.Connection, raw_dir: Path) -> None:
    sql = "INSERT INTO alias_raw VALUES (?, ?, ?, ?)"

    def righe() -> Iterator[tuple]:
        with _testo_sorgente(raw_dir, "alternateNamesV2") as f:
            for linea in f:
                c = linea.rstrip("\r\n").split("\t")
                if len(c) < 8:
                    continue
                lingua = c[2].strip().casefold()
                preferito = c[4].strip() == "1"
                if (lingua in LINGUE_ALIAS_ESCLUSE or c[7].strip() == "1"
                        or (lingua not in LINGUE_ALIAS and not preferito)):
                    continue
                geonameid = _intero(c[1])
                chiave = _chiave(c[3])
                if geonameid and chiave:
                    yield (chiave, geonameid, lingua or None, int(preferito))

    _lotti(conn, sql, righe())


def _finalizza_nomi(conn: sqlite3.Connection) -> None:
    # Il filtro e' sull'UNIONE degli id importati, senza materializzarla in RAM.
    conn.execute("""DELETE FROM alias_raw
                    WHERE NOT EXISTS (SELECT 1 FROM luoghi l
                                      WHERE l.geonameid = alias_raw.geonameid)""")
    conn.execute("""INSERT OR IGNORE INTO nomi (nome_chiave, geonameid, lingua, preferito)
                    SELECT nome_chiave, geonameid, NULL, 1 FROM luoghi""")
    conn.execute("""INSERT OR IGNORE INTO nomi (nome_chiave, geonameid, lingua, preferito)
                    SELECT nome_chiave, geonameid, lingua, preferito FROM alias_raw""")
    conn.execute("DROP TABLE alias_raw")
    conn.execute("CREATE INDEX nomi_chiave_idx ON nomi (nome_chiave, geonameid)")
    conn.execute("CREATE INDEX luoghi_tipo_country_idx ON luoghi (tipo, country, admin1)")
    conn.execute("CREATE INDEX luoghi_country_pop_idx ON luoghi (country, popolazione DESC)")


def costruisci_snapshot(
        raw_dir: str | os.PathLike,
        output: str | os.PathLike,
        *, cities: str = "cities1000", kosovo: str = "escludi") -> Path:
    """Importa i quattro dump e pubblica atomicamente il symlink ``output``.

    ``raw_dir`` puo' contenere sia file nudi/``.txt`` sia i rispettivi zip.
    Il database nuovo viene completato, analizzato, compattato e reso 0444
    prima della sostituzione del symlink; il precedente resta raggiungibile.
    """
    if cities not in {"cities1000", "cities5000"}:
        raise ValueError("cities deve essere cities1000 o cities5000")
    if kosovo not in {"escludi", "includi"}:
        raise ValueError("kosovo deve essere 'escludi' o 'includi'")
    sorgente = Path(raw_dir)
    destinazione = Path(output)
    destinazione.parent.mkdir(parents=True, exist_ok=True)
    fd, provvisorio_nome = tempfile.mkstemp(
        prefix=".geonames-build-", suffix=".sqlite3", dir=destinazione.parent)
    os.close(fd)
    provvisorio = Path(provvisorio_nome)
    versione_nome = (f"geonames-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}-"
                     f"{os.getpid()}.sqlite3")
    versione = destinazione.parent / versione_nome
    link_nuovo = destinazione.parent / f".{destinazione.name}.{os.getpid()}.tmp"
    try:
        conn = sqlite3.connect(provvisorio)
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute("PRAGMA temp_store=FILE")
            conn.executescript(_DDL)
            conn.executemany("INSERT INTO meta VALUES (?, ?)", (
                ("schema_version", SCHEMA_VERSION), ("cities", cities),
                ("kosovo", kosovo), ("created_utc", datetime.now(UTC).isoformat()),
            ))
            xk = kosovo == "includi"
            _importa_paesi(conn, sorgente, xk)
            _importa_admin1(conn, sorgente, xk)
            _importa_citta(conn, sorgente, cities, xk)
            _importa_alias(conn, sorgente)
            _finalizza_nomi(conn)
            conn.commit()
            conn.execute("ANALYZE")
            conn.commit()
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("integrity_check GeoNames fallito")
            conn.execute("VACUUM")
            conn.commit()
        finally:
            conn.close()
        os.chmod(provvisorio, 0o444)
        os.replace(provvisorio, versione)
        os.symlink(versione.name, link_nuovo)
        os.replace(link_nuovo, destinazione)
        return destinazione
    finally:
        for path in (provvisorio, link_nuovo):
            try:
                path.unlink()
            except FileNotFoundError:
                pass


build_snapshot = costruisci_snapshot
importa_geonames = costruisci_snapshot

_REMOTE = re.compile(
    r"\b(remote|hybrid|worldwide|multiple\s+locations?)\b", re.IGNORECASE)
_WORLDWIDE = re.compile(r"\b(worldwide|multiple\s+locations?)\b", re.IGNORECASE)
_PREFISSO = re.compile(
    r"^\s*(?:greater|metropolitan|metro)(?:\s+(?:area|region))?\s+", re.IGNORECASE)
log = logging.getLogger(__name__)

# NE/NW/SE/SW dopo un numero civico o un tipo di strada, o davanti a una
# localita', sono punti cardinali (Niger/Nebraska non c'entrano).
_CARD = r"(?:NE|NW|SE|SW)"
_STRADA = (r"(?:\d\w*|st|street|ave|avenue|av|blvd|boulevard|rd|road|dr|drive|ln|lane|"
           r"way|ct|court|pl|place|pkwy|parkway|hwy|highway|sq|square|ter|terrace|cir|"
           r"circle|trl|trail)")
_CARD_DOPO_STRADA = re.compile(rf"\b({_STRADA})\.?\s+{_CARD}\b\.?", re.IGNORECASE)
_CARD_INIZIO = re.compile(rf"^\s*{_CARD}\s+(?=\S*[^\W\d_])", re.IGNORECASE)
# indirizzo stradale (numero civico ... tipo di strada [punto cardinale]): non e' una localita'
_INDIRIZZO = re.compile(rf"^\s*\d\S*\s.*\b{_STRADA}\.?(?:\s+{_CARD}\.?)?\s*$", re.IGNORECASE)
_CAP_FINALE = re.compile(r"\s+\d{5}(?:-\d{3,4})?\s*$")  # ZIP USA o CEP brasiliano
# la citta' deve battere l'altra lettura di almeno questo fattore
SOGLIA_POPOLAZIONE_SIGLA = 10
# «Vancouver, CA»: la citta' manca nello stato nominato, ma lo snapshot non ha
# i piccoli centri USA (Brooks, Montrose CA): l'assenza prova solo per una
# citta' grande e piu' grande di ogni omonima USA
POP_MINIMA_SIGLA = 50_000
# senza cifre, «columbia», «/» o «|» nessuna correzione USA puo' scattare
_FILTRO_US = re.compile(r"[\d/|]|columbia", re.IGNORECASE)
_SPECIALI_PAESI = {
    "uk": "GB", "u k": "GB", "el": "GR", "usa": "US", "u s": "US",
    "u s a": "US", "uae": "AE", "u a e": "AE",
}


# tetto della cache dei risultati di resolve(); 0 = nessuna cache (i test di
# concorrenza e di fork lo azzerano perche' ogni chiamata entri davvero in sqlite)
CACHE_MAX = 200_000
_RIPROVA_S = 60.0
_LOG_OGNI_S = 60.0
_ora = time.monotonic  # sostituibile nei test: niente sleep
_resolver_vivi: weakref.WeakSet[GeoNamesResolver] = weakref.WeakSet()
# Connessioni ereditate da un fork: tenute vive di proposito. Distruggerle
# chiama sqlite3_close_v2, che prende un mutex interno che nel padre poteva
# essere tenuto da un altro thread: il figlio resterebbe bloccato per sempre.
_ereditate: list = []
_lock_log = threading.Lock()
_lock_globale = threading.Lock()
_fork_lock = threading.Lock()
_bloccati: list = []


def _prima_fork() -> None:
    # Il lock di ogni resolver vivo e' preso per tutta la durata di ogni sua
    # chiamata (execute+fetch, close): il fork avviene quando nessun thread e'
    # dentro sqlite attraverso un resolver di questo modulo.
    _fork_lock.acquire()
    try:
        for r in list(_resolver_vivi):
            r._lock.acquire()
            _bloccati.append(r)
    except BaseException:
        while _bloccati:
            _bloccati.pop()._lock.release()
        _fork_lock.release()
        raise


def _dopo_fork_padre() -> None:
    while _bloccati:
        _bloccati.pop()._lock.release()
    _fork_lock.release()


def _dopo_fork_figlio() -> None:
    _bloccati.clear()
    _fork_lock._at_fork_reinit()
    # _lock_globale e _lock_log non si prendono nel before (ciclo con
    # resolver_globale -> close()): un thread del padre poteva tenerli, nel
    # figlio quel thread non esiste e vanno rifatti.
    _lock_globale._at_fork_reinit()
    _lock_log._at_fork_reinit()
    # Un altro thread del padre poteva tenere il lock al momento del fork: nel
    # figlio quel thread non esiste piu', quindi lock e connessione si rifanno.
    for r in list(_resolver_vivi):
        r._lock = threading.RLock()
        if r._conn is not None:
            _ereditate.append(r._conn)
        r._conn = None
        r._pid = None
        # lo snapshot puo' essere stato ripubblicato fra padre e figlio: nessun
        # risultato derivato dal vecchio file sopravvive al fork
        r._cache = {}
        r._principale = {}
        r._us_cache = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(before=_prima_fork, after_in_parent=_dopo_fork_padre,
                        after_in_child=_dopo_fork_figlio)


class GeoNamesResolver:
    """Resolver su un solo snapshot; la connessione e' sempre ro+immutable.

    UNA connessione per processo (legata al PID), condivisa fra i thread e
    protetta da un RLock tenuto per tutta la durata di ogni chiamata pubblica
    (execute + fetch insieme). Niente connessioni per thread: i pool che creano
    thread nuovi a ogni giro non fanno crescere ne' descrittori ne' memoria.
    """

    def __init__(self, percorso: str | os.PathLike):
        self.percorso = os.fspath(percorso)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._pid: int | None = None
        self._errore_ts: float | None = None
        self._ultimo_log = -_LOG_OGNI_S
        _resolver_vivi.add(self)
        self._us_cache: tuple[dict, re.Pattern] | None = None
        self._principale: dict[tuple, bool] = {}
        self._cache: dict[tuple, GeoResult | None] = {}
        self._errori = 0  # errori di lettura contati: una risposta con errori non va in cache

    @property
    def version(self) -> str:
        with self._lock:
            row = self._connection().execute(
                "SELECT valore FROM meta WHERE chiave='created_utc'").fetchone()
            if row is None:
                raise sqlite3.DatabaseError("snapshot GeoNames senza created_utc")
            return str(row[0])

    def close(self) -> None:
        with self._lock:
            conn, self._conn, self._pid = self._conn, None, None
            self._errore_ts = None
            if conn is not None:
                # Sotto lock: il fork (che prende questo lock in _prima_fork)
                # non puo' avvenire mentre la connessione si chiude. Non
                # garantisce nulla su sqlite usato fuori da questo resolver.
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def _connection(self) -> sqlite3.Connection:
        """Da chiamare SOLO col lock tenuto."""
        pid = os.getpid()
        if self._conn is not None and self._pid == pid:
            return self._conn
        if self._conn is not None:
            _ereditate.append(self._conn)  # ereditata da un fork: viva, mai chiusa
            self._conn = None
        if self._errore_ts is not None and _ora() - self._errore_ts < _RIPROVA_S:
            raise sqlite3.DatabaseError("snapshot GeoNames invalido")
        real_path = os.path.realpath(self.percorso)
        conn = None
        try:
            conn = sqlite3.connect(f"file:{real_path}?mode=ro&immutable=1", uri=True,
                                   check_same_thread=False)
            conn.row_factory = sqlite3.Row
            tabelle = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            versione = conn.execute(
                "SELECT valore FROM meta WHERE chiave='schema_version'").fetchone()
            if not {"meta", "luoghi", "nomi"} <= tabelle or not versione \
                    or versione[0] != SCHEMA_VERSION:
                raise sqlite3.DatabaseError("schema GeoNames non riconosciuto")
            conn.execute("SELECT geonameid FROM luoghi LIMIT 1").fetchone()
        except (OSError, sqlite3.Error):
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._errore_ts = _ora()
            raise
        self._conn, self._pid, self._errore_ts = conn, pid, None
        return conn

    def _errore_programmazione(self) -> None:
        adesso = _ora()
        with _lock_log:
            if adesso - self._ultimo_log < _LOG_OGNI_S:
                return
            self._ultimo_log = adesso
        log.error("GeoNames: sqlite3.ProgrammingError, risultato unresolved")

    @staticmethod
    def _unresolved(remote_scope: str | None = None) -> GeoResult:
        return GeoResult(remote_scope=remote_scope,
                         status="remote" if remote_scope else "unresolved")

    @staticmethod
    def _country_result(row: sqlite3.Row, remote_scope: str | None = None) -> GeoResult:
        return GeoResult(geonameid=row["geonameid"], country=row["country"],
                         remote_scope=remote_scope, status="resolved")

    @staticmethod
    def _state_result(row: sqlite3.Row, remote_scope: str | None = None) -> GeoResult:
        return GeoResult(geonameid=row["geonameid"], country=row["country"],
                         state=row["nome"], remote_scope=remote_scope, status="resolved")

    def _paese(self, testo: str | None) -> sqlite3.Row | None:
        chiave = _chiave(testo)
        if not chiave:
            return None
        conn = self._connection()
        speciale = _SPECIALI_PAESI.get(chiave)
        codice = speciale or (testo.strip().upper() if testo and re.fullmatch(
            r"[A-Za-z]{2,3}", testo.strip()) else None)
        if codice:
            righe = conn.execute(
                "SELECT * FROM luoghi WHERE tipo='country' AND (country=? OR iso3=?)",
                (codice, codice)).fetchall()
        else:
            righe = conn.execute("""SELECT l.* FROM nomi n JOIN luoghi l USING (geonameid)
                                    WHERE n.nome_chiave=? AND l.tipo='country'""",
                                 (chiave,)).fetchall()
        paesi = {r["country"] for r in righe}
        return righe[0] if len(righe) == 1 and len(paesi) == 1 else None

    def _stati(self, testo: str | None, country: str | None = None) -> list[sqlite3.Row]:
        chiave = _chiave(testo)
        if not chiave:
            return []
        conn = self._connection()
        args: list[object] = [chiave]
        filtro = ""
        if country:
            filtro = " AND l.country=?"
            args.append(country)
        righe = conn.execute(f"""SELECT DISTINCT l.* FROM nomi n JOIN luoghi l USING (geonameid)
                                WHERE n.nome_chiave=? AND l.tipo='admin1'{filtro}""", args).fetchall()
        if not righe and re.fullmatch(r"[A-Za-z0-9]{1,3}", testo.strip()):
            sql = "SELECT * FROM luoghi WHERE tipo='admin1' AND admin1=?"
            params: list[object] = [testo.strip().upper()]
            if country:
                sql += " AND country=?"
                params.append(country)
            righe = conn.execute(sql, params).fetchall()
        return righe

    def _stato(self, testo: str | None, country: str | None = None) -> sqlite3.Row | None:
        righe = self._stati(testo, country)
        return righe[0] if len(righe) == 1 else None

    def _stacca(self, parte: str, funzione) -> tuple[sqlite3.Row | None, str]:
        parte = parte.strip()
        trovato = funzione(parte)
        if trovato is not None:
            return trovato, ""
        parole = parte.split()
        for n in range(min(6, len(parole) - 1), 0, -1):
            trovato = funzione(" ".join(parole[-n:]))
            if trovato is not None:
                return trovato, " ".join(parole[:-n])
            trovato = funzione(" ".join(parole[:n]))
            if trovato is not None:
                return trovato, " ".join(parole[n:])
        return None, parte

    def _citta(self, testo: str, country: str | None,
               stato: sqlite3.Row | None) -> sqlite3.Row | None:
        chiave = _chiave(_PREFISSO.sub("", testo).strip())
        if not chiave:
            return None
        args: list[object] = [chiave]
        filtro = ""
        if country:
            filtro += " AND l.country=?"
            args.append(country)
        if stato is not None:
            filtro += " AND l.admin1=?"
            args.append(stato["admin1"])
        righe = self._connection().execute(f"""
            SELECT DISTINCT l.* FROM nomi n JOIN luoghi l USING (geonameid)
            WHERE n.nome_chiave=? AND l.tipo='city'{filtro}
            ORDER BY l.popolazione DESC, l.geonameid""", args).fetchall()
        if not righe:
            return None
        if country is None and stato is None and len({r["country"] for r in righe}) != 1:
            return None
        if len(righe) > 1 and righe[0]["popolazione"] == righe[1]["popolazione"]:
            return None
        return righe[0]

    def _city_result(self, row: sqlite3.Row, stato: sqlite3.Row | None,
                     remote_scope: str | None) -> GeoResult:
        nome_stato = stato["nome"] if stato is not None else None
        if nome_stato is None and row["admin1"]:
            stato = self._stato(row["admin1"], row["country"])
            nome_stato = stato["nome"] if stato is not None else None
        return GeoResult(geonameid=row["geonameid"], country=row["country"],
                         state=nome_stato, city=row["nome"], lat=row["lat"], lon=row["lon"],
                         remote_scope=remote_scope, status="resolved")

    def _omonimo_con_stato(self, parte: str, paese: str, parti: list[str]) -> bool:
        """True se `parte` e' pure una citta' di un altro paese e un'altra parte
        e' uno stato di quel paese (non del paese nominato) in cui la citta'
        esiste davvero («Nederland, CO»; non «Beirut, Lebanon / Austin, TX»)."""
        citta = self._citta(parte, None, None)
        if citta is None or citta["country"] == paese:
            return False
        for altra in parti:
            if altra is parte:
                continue
            stato = self._stato(altra, citta["country"])
            if (stato is not None and not self._stati(altra, paese)
                    and self._citta(parte, citta["country"], stato) is not None):
                return True
        return False

    def _pop_citta(self, testo: str, country: str, admin1: str | None = None) -> int | None:
        chiave = _chiave(_PREFISSO.sub("", testo).strip())
        if not chiave:
            return None
        sql = """SELECT l.popolazione, l.nome FROM nomi n JOIN luoghi l USING (geonameid)
                 WHERE n.nome_chiave=? AND l.tipo='city' AND l.country=?"""
        args: list[object] = [chiave, country]
        if admin1 is not None:
            sql += " AND l.admin1=?"
            args.append(admin1)
        righe = self._connection().execute(sql, args).fetchall()
        if not righe:
            return None
        self._principale[(chiave, country, admin1)] = any(
            _chiave(r[1]) == chiave for r in righe)
        return max(int(r[0] or 0) for r in righe)

    def _e_principale(self, testo: str, country: str, admin1: str | None = None) -> bool:
        """Dopo _pop_citta: la parte combacia col nome principale, non con un alias."""
        return self._principale.get(
            (_chiave(_PREFISSO.sub("", testo).strip()), country, admin1), False)

    def _piu_grande_in(self, testo: str, paese: str, altro: str) -> bool:
        pe, pa = self._pop_citta(testo, paese), self._pop_citta(testo, altro)
        return pe is not None and (pa is None or pe > pa)

    def _sigla_e_paese(self, parte: str, paese: str, parti: list[str]
                       ) -> tuple[bool | None, sqlite3.Row | None]:
        """«Citta', XX» con XX sia paese ISO sia suddivisione: decide la citta'.
        True = paese, False = suddivisione, None = non si decide (comportamento
        di sempre); con False restituisce anche la suddivisione che contiene
        la citta' (una sola, altrimenti None). Citta' solo in un lato -> quel lato; in entrambi vince chi
        e' almeno SOGLIA_POPOLAZIONE_SIGLA volte piu' popoloso."""
        stati = self._stati(parte)
        for altra in parti:
            if altra is parte:
                continue
            # «Vitória, ES, BR»: un'altra parte e' il paese della suddivisione
            esplicito = self._paese(altra)
            # un'altra sigla a sua volta ambigua («Chennai, TN, IN») e' prova solo
            # se una terza parte e' una citta' piu' grande li' che nel paese della
            # sigla («Córdoba, CO, ES»)
            if esplicito is not None and (not (len(altra) == 2 and self._stati(altra)) or any(
                    self._piu_grande_in(x, esplicito["country"], paese)
                    for x in parti if x is not parte and x is not altra)):
                della_sigla = [st for st in stati if st["country"] == esplicito["country"]]
                if len(della_sigla) == 1:
                    return False, della_sigla[0]
                if not della_sigla and esplicito["country"] != paese:
                    return False, None
        for altra in parti:
            if altra is parte:
                continue
            pc = self._pop_citta(altra, paese)
            ps, scelto, doppio, princ_s = None, None, False, False
            for st in stati:
                p = self._pop_citta(altra, st["country"], st["admin1"])
                if p is None:
                    continue
                if ps is None or p > ps:
                    ps, scelto, doppio = p, st, False
                    princ_s = self._e_principale(altra, st["country"], st["admin1"])
                elif p == ps:
                    doppio = True
            if pc is None and ps is None:
                continue
            stato = None if doppio else scelto
            if pc is None:
                return False, stato
            pus = (self._pop_citta(altra, "US")
                   if any(st["country"] == "US" for st in stati) else None)
            if ps is None:
                # la citta' non esiste nello stato nominato: «Vancouver, CA»
                if pus is None or (pc >= POP_MINIMA_SIGLA and pc > pus):
                    return True, None
                return None, None
            princ_c = self._e_principale(altra, paese)
            if princ_c != princ_s:
                # nome principale contro alias («Zion, IL»): vince il principale
                return (True, None) if princ_c else (False, stato)
            if pc >= SOGLIA_POPOLAZIONE_SIGLA * max(ps, 1):
                # omonima di una citta' USA molto piu' grande (Bridgeport, CA)
                if pus is None or pc >= SOGLIA_POPOLAZIONE_SIGLA * pus:
                    return True, None
                return None, None
            if ps >= SOGLIA_POPOLAZIONE_SIGLA * max(pc, 1):
                return False, stato
            return None, None
        return None, None

    def country(self, nome: str | None) -> GeoResult | None:
        try:
            with self._lock:
                row = self._paese(nome)
                if row is None:
                    # ripiego: nome nella lingua del paese che lo snapshot non
                    # indicizza. Raggiungibile solo a DB sano (fail-closed).
                    iso = iso_da_nome_intero(nome)
                    if iso:
                        righe = self._connection().execute(
                            "SELECT * FROM luoghi WHERE tipo='country' AND country=?",
                            (iso,)).fetchall()
                        row = righe[0] if len(righe) == 1 else None
                return self._country_result(row) if row is not None else self._unresolved()
        except sqlite3.ProgrammingError:
            self._errore_programmazione()
            return self._unresolved()
        except (OSError, sqlite3.Error):
            return self._unresolved()

    def _us(self) -> tuple[dict[str, sqlite3.Row], re.Pattern]:
        if self._us_cache is None:
            righe = self._connection().execute(
                "SELECT * FROM luoghi WHERE tipo='admin1' AND country='US'").fetchall()
            codici = {r["admin1"]: r for r in righe}
            nomi = sorted((r["nome"] for r in righe), key=len, reverse=True)
            alt = "|".join([f"(?i:{'|'.join(re.escape(n) for n in nomi)})",
                            "|".join(sorted(codici, key=len, reverse=True))])
            rx = re.compile(rf"(?<![A-Za-z])({alt}),?\s+(\d{{5}}(?:-\d{{4}})?)(?![-\d])")
            self._us_cache = (codici, rx)
        return self._us_cache

    def _altro_paese_esteso(self, testo: str) -> bool:
        """True se una parte nomina per esteso un paese diverso dagli USA."""
        codici = self._us()[0]
        for p in re.split(r"[,/|]+", testo):
            p = _CAP_FINALE.sub("", p).strip()
            if len(p) == 2 and p.isupper() and p not in codici:
                riga = self._paese(p)
                if riga is not None and riga["country"] != "US":
                    return True  # «..., SC 88010-000, BR»
                continue
            if len(p) <= 3 or self._stati(p, "US"):
                continue
            riga = self._paese(p)
            if riga is not None and riga["country"] != "US":
                return True
        return False

    def _citta_tedesca(self, prima: str) -> sqlite3.Row | None:
        """Citta' tedesca (non del Delaware) nell'ultimo frammento non vuoto
        prima della sigla DE, ignorando un Land o la sua sigla."""
        delaware = self._us()[0]["DE"]
        for f in reversed([f.strip() for f in re.split(r"[,/|]", prima)]):
            if not f or re.fullmatch(r"[A-Z]{2}", f) or self._stato(f, "DE") is not None:
                continue
            parole = f.split()
            for n in range(len(parole), 0, -1):  # «Krefeld North Rhine-Westphalia»
                nome = " ".join(parole[:n])
                riga = self._citta(nome, "DE", None)
                if riga is not None:
                    return riga if self._citta(nome, "US", delaware) is None else None
            return None
        return None

    def _correzione_us(self, testo: str, base: GeoResult | None) -> GeoResult | None:
        """Correzioni USA: stato/nome + CAP a 5 cifre, «District of Columbia»,
        sedi multiple. Cambia il risultato solo con una prova positiva:
        None = resta `base`."""
        if not _FILTRO_US.search(testo):
            return None
        codici, rx = self._us()
        if self._altro_paese_esteso(testo):
            return None
        gia_us = base is not None and base.country == "US"
        for m in rx.finditer(testo):
            etichetta = m.group(1)
            riga = codici.get(etichetta) or next(
                (r for r in codici.values() if r["nome"].lower() == etichetta.lower()), None)
            # con la virgola («Jakarta, ID, 12190») prova solo la Germania
            if riga is None or ("," in m.group(0) and etichetta != "DE"):
                continue
            if etichetta == "DE":
                # «Gotha, DE, 99867»: Germania se la citta' e' tedesca e non del
                # Delaware, o se il CAP non e' del Delaware (19...)
                tedesca = self._citta_tedesca(testo[:m.start()])
                if tedesca is not None or not m.group(2).startswith("19"):
                    if base is not None and base.country == "DE":
                        return None
                    if tedesca is not None:
                        return self._city_result(tedesca, None, None)
                    return self._country_result(self._paese("DE"))
            return None if gia_us else self._state_result(riga)
        if gia_us:
            return None
        if any(re.sub(r"\s+", " ", p).strip().lower() == "district of columbia"
               for p in re.split(r"[,/|]+", testo)):
            return self._state_result(codici["DC"])
        sedi = [x.strip() for x in re.split(r"\s*[/|]\s*", testo) if x.strip()]
        if len(sedi) >= 2:
            esiti = [self._resolve_base(x) for x in sedi]
            for i, sede in enumerate(sedi):
                altre = esiti[:i] + esiti[i + 1:]
                m = re.search(r",\s*([A-Z]{2})\s*$", sede)
                sola = esiti[i]
                # la sede gia' risolta da sola in un altro paese, se il nome
                # e' davvero li' («Tel Aviv, IL»), non diventa uno stato USA;
                # «Hilton Head Island, SC» letta come Islanda invece si'
                if (sola is not None and sola.status == "resolved" and sola.country != "US"
                        and (sola.city or self._citta(sede.rsplit(",", 1)[0], sola.country, None)
                             or self._stato(sede.rsplit(",", 1)[0], sola.country))):
                    continue
                if (m and m.group(1) in codici and all(
                        e is not None and e.country == "US" for e in altre)):
                    return self._state_result(codici[m.group(1)])
        return None

    def resolve(self, location: str | None = None, *, country: str | None = None,
                state: str | None = None, city: str | None = None,
                paese_fonte: str | None = None) -> GeoResult | None:
        """`paese_fonte`: paese dichiarato dalla fonte, solo come prova; se e'
        valido e non USA la correzione USA non si applica."""
        chiave = (location, country, state, city, paese_fonte)
        # Lucchetto tenuto per tutta la risoluzione: tutti i metodi privati che
        # interrogano sqlite (_resolve, _resolve_base, _correzione_us, ...) sono
        # raggiunti solo da qui o da country(), sempre col lock posseduto.
        with self._lock:
            if chiave in self._cache:
                return self._cache[chiave]
            errori = self._errori
            esito = self._resolve(location, country=country, state=state, city=city,
                                  paese_fonte=paese_fonte)
            if self._errori == errori:  # mai in cache un esito dopo un errore di lettura
                if CACHE_MAX <= 0:
                    self._cache.clear()
                    self._principale.clear()
                else:
                    if len(self._cache) >= CACHE_MAX:
                        self._cache.clear()
                        self._principale.clear()
                    self._cache[chiave] = esito
            return esito

    def _resolve(self, location, *, country, state, city, paese_fonte) -> GeoResult | None:
        base = self._resolve_base(location, country=country, state=state, city=city)
        if location and not (country or state):
            try:
                fonte = self._paese(paese_fonte) if paese_fonte else None
                if fonte is not None and fonte["country"] != "US":
                    return base
                corretto = self._correzione_us(_REMOTE.sub(" ", str(location)), base)
            except sqlite3.ProgrammingError:
                self._errori += 1
                self._errore_programmazione()
                corretto = None
            except (OSError, sqlite3.Error):
                self._errori += 1
                corretto = None
            if corretto is not None:
                return corretto
        return base

    def _resolve_base(self, location: str | None = None, *, country: str | None = None,
                      state: str | None = None, city: str | None = None) -> GeoResult | None:
        if not any(v and str(v).strip() for v in (location, country, state, city)):
            return None
        testo = str(location or "")
        remote = bool(_REMOTE.search(testo))
        worldwide = bool(_WORLDWIDE.search(testo))
        testo = _REMOTE.sub(" ", testo)
        remote_scope = "worldwide" if worldwide else ("unknown" if remote else None)
        try:
            paese_row = self._paese(country) if country else None
            if country and paese_row is None:
                return self._unresolved(remote_scope)
            codice = paese_row["country"] if paese_row is not None else None
            stato_row = self._stato(state, codice) if state else None
            if state and stato_row is None:
                return self._unresolved(remote_scope)
            if stato_row is not None:
                if codice and stato_row["country"] != codice:
                    return self._unresolved(remote_scope)
                codice = stato_row["country"]
                paese_row = self._paese(codice)
            parti = []
            indirizzo_scartato = False
            for p in re.split(r"[,/|():]+", testo):
                if _INDIRIZZO.match(p):
                    indirizzo_scartato = True
                    continue
                p = _CARD_DOPO_STRADA.sub(
                    lambda m: m.group(1) if m.group(1)[0].isdigit() else "", p)
                p = _CARD_INIZIO.sub("", p)
                p = _CAP_FINALE.sub("", p).strip()
                if p:
                    parti.append(p)
            if (indirizzo_scartato and len(parti) == 1 and not country and not state
                    and parti[0] in self._us()[0]):
                # «701 South Sixth Street, TN»: via americana + sigla di stato
                return self._state_result(self._us()[0][parti[0]], remote_scope)
            restanti: list[str] = []
            intento_stato = False
            for parte in parti:
                if paese_row is None:
                    candidato, resto = self._stacca(parte, self._paese)
                    if candidato is not None:
                        # Georgia e altre collisioni admin/paese restano admin
                        # quando il contesto contiene una localita' separata.
                        if len(parti) > 1 and not resto and self._stati(parte):
                            esito, stato_sigla = self._sigla_e_paese(
                                parte, candidato["country"], parti)
                            if esito is not True:
                                if (esito is False and stato_row is None and stato_sigla is not None
                                        and len(parti) == 2):
                                    stato_row = stato_sigla
                                    intento_stato = True
                                    codice = stato_sigla["country"]
                                    paese_row = self._paese(codice)
                                else:
                                    restanti.append(parte)
                                continue
                        # «Nederland, CO»: il nome del paese e' anche una citta'
                        # e un altro pezzo e' uno stato di QUELL'altro paese.
                        if len(parti) > 1 and not resto and self._omonimo_con_stato(
                                parte, candidato["country"], parti):
                            restanti.append(parte)
                            continue
                        paese_row = candidato
                        codice = candidato["country"]
                        parte = resto
                if parte:
                    restanti.append(parte)
            residue: list[str] = []
            for parte in restanti:
                if stato_row is not None and (len(parti) > 1 or len(parte.split()) > 1):
                    ripetuto, resto = self._stacca(
                        parte, lambda t, codice=codice: self._stato(t, codice))
                    if ripetuto is not None:
                        if ripetuto["geonameid"] != stato_row["geonameid"]:
                            # «Maryland Heights, MO», «LA, CA»: la parte e' una
                            # citta' dello stato gia' scelto, non un secondo stato
                            if self._citta(parte, codice, stato_row) is not None:
                                residue.append(parte)
                                continue
                            return self._unresolved(remote_scope)
                        if resto:
                            residue.append(resto)
                        continue
                if stato_row is None:
                    candidato, resto = self._stacca(
                        parte, lambda t, codice=codice: self._stato(t, codice))
                    if candidato is not None:
                        stato_row = candidato
                        intento_stato = True
                        if codice and candidato["country"] != codice:
                            return self._unresolved(remote_scope)
                        codice = candidato["country"]
                        paese_row = self._paese(codice)
                        if resto:
                            residue.append(resto)
                        continue
                    if self._stati(_PREFISSO.sub("", parte), codice):
                        intento_stato = True
                if parte:
                    residue.append(parte)
            candidate_citta = ([city] if city else []) + residue
            citta_row = None
            if not intento_stato or city or residue:
                for candidato in candidate_citta:
                    pulito = _PREFISSO.sub("", candidato).strip()
                    if not pulito:
                        continue
                    trovata = self._citta(pulito, codice, stato_row)
                    if trovata is None:
                        continue
                    if citta_row is not None and citta_row["geonameid"] != trovata["geonameid"]:
                        if (stato_row is None and citta_row["country"] == trovata["country"]
                                and citta_row["admin1"] == trovata["admin1"]):
                            # «Ozone Park, Queens»: due citta' dello stesso stato
                            # -> lo stato, senza scegliere la citta'
                            stato_row = self._stato(citta_row["admin1"], citta_row["country"])
                            if stato_row is not None:
                                return self._state_result(stato_row, remote_scope)
                        return self._unresolved(remote_scope)
                    citta_row = trovata
            if citta_row is not None:
                if remote_scope == "unknown":
                    remote_scope = "city"
                return self._city_result(citta_row, stato_row, remote_scope)
            if stato_row is not None:
                if remote_scope == "unknown":
                    remote_scope = "state"
                return self._state_result(stato_row, remote_scope)
            if paese_row is not None:
                if remote_scope == "unknown":
                    remote_scope = "country"
                return self._country_result(paese_row, remote_scope)
            return self._unresolved(remote_scope)
        except sqlite3.ProgrammingError:
            self._errori += 1
            self._errore_programmazione()
            return self._unresolved(remote_scope)
        except (OSError, sqlite3.Error):
            self._errori += 1
            return self._unresolved(remote_scope)

    risolvi = resolve


_resolver: GeoNamesResolver | None = None
_percorso_configurato: str | None = os.environ.get(ENV_SNAPSHOT) or None


def configura_snapshot(percorso: str | os.PathLike | None) -> None:
    """Configura (o disattiva con None) il resolver condiviso, senza aprirlo."""
    global _resolver, _percorso_configurato
    if _resolver is not None:
        _resolver.close()
    _percorso_configurato = os.fspath(percorso) if percorso is not None else None
    _resolver = None


def snapshot_configurato() -> bool:
    return _percorso_configurato is not None


def resolver_globale() -> GeoNamesResolver | None:
    global _resolver
    if _percorso_configurato is None:
        return None
    with _lock_globale:
        if _resolver is None or _resolver.percorso != _percorso_configurato:
            if _resolver is not None:
                _resolver.close()
            _resolver = GeoNamesResolver(_percorso_configurato)
        return _resolver


def risolvi(localita: str | None = None, *, country: str | None = None,
            state: str | None = None, city: str | None = None,
            paese_fonte: str | None = None) -> GeoResult | None:
    resolver = resolver_globale()
    if resolver is None:
        return None
    return resolver.resolve(localita, country=country, state=state, city=city,
                            paese_fonte=paese_fonte)


def risolvi_paese(nome: str | None) -> GeoResult | None:
    resolver = resolver_globale()
    return resolver.country(nome) if resolver is not None else None
