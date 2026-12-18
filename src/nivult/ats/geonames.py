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

ORDINE DI PRECEDENZA dei segnali (documentato in questo unico punto;
chiesto da Giuseppe, giro 4b 16/12 — il test
``test_giro4b_precedenza_documentata`` lo aggancia nell'ordine):
  1. token rumore/parentesi: «Castrezzato (BS)» (sigla fra parentesi =
     provincia, mai paese ISO), «St»/«Street», «, Norfolk» come contea GB;
  2. nomi di paese PIENI prima della tabella citta': «Remote - Australia»
     non finisce a Cuba sulla micro-localita' «Australia»;
  3. boomerang inverso: «Massachusetts» -> sigla MA -> mai il Marocco;
     «Wareham, MA» e' US Massachusetts anche senza la citta' nello snapshot;
  4. prefissi DOM-TOM: 971-976 (GP/MQ/GF/RE/YT), 975 PM, 977 BL, 978 MF,
     986 WF, 987 PF, 988 NC — anche come CAP a 5 cifre (98701 Papeete) —
     PRIMA della regola dipartimento/CAP FR;
  5. vincolo stato/regione del feed: «Dundee» feed US/OH e' Ohio, mai la
     Florida dall'omonima dominante.
Dopo i segnali, le omonimie restano fail-closed (soglia 10x invariata).
"""
from __future__ import annotations

import functools
import html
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
from dataclasses import asdict, dataclass, replace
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
    conflitto: bool = False
    motivo_salto: str | None = None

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
_SPECIALI_PAESI = {
    "uk": "GB", "u k": "GB", "el": "GR", "usa": "US", "u s": "US",
    "u s a": "US", "uae": "AE", "u a e": "AE",
}
_PLACEHOLDER = re.compile(
    r"^(?:n\s*/\s*a|n\.a\.|n\s*/\s*d|tbd|tbc|various|varie|varios|divers[ei]|"
    r"unbekannt|unknown|indefinit[oa]|non\s+specificat[oa]|sconosciut[oa]|"
    r"da\s+definire|a\s+definirsi|other|altro|sonstige?s?|divers|"
    r"[-–—._?]+)$", re.IGNORECASE)
_CAP = re.compile(
    r"^(?:\d{3,10}(?:-\d{3,4})?|[A-Z]\d[A-Z]\s*\d[A-Z]\d|"
    r"[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})$", re.IGNORECASE)
_RUMORE_STATO = frozenset({
    "greater", "metro", "metropolitan", "area", "region", "regione", "province",
    "provincia", "county", "state", "stato", "land", "canton", "kanton",
    "city", "citta", "municipality", "comune", "departamento", "department",
    "district", "distretto", "prefecture", "oblast", "emirate", "emirates",
})
_CODICE_BREVE = re.compile(r"[A-Za-z]{2,3}")

# Micro-territori: il nome breve da solo («Norfolk», «Jersey», «Guernsey»)
# non assegna mai il paese-territorio (G1/D4.2): serve il nome canonico
# completo («Norfolk Island») o altra prova.
_MICRO_NOMI_BREVI = frozenset({"norfolk", "jersey", "guernsey"})
# Territori minuscoli: un paese storico di questa lista provato solo da una
# cittadina singola resta invariato (non si azzera) e va contato come residuo.
_RESIDUO_MICRO = frozenset({"JE", "GG", "NF", "TK", "VC", "ST", "FO", "MQ", "BZ", "JM"})
# Capitali nazionali (lista esplicita, variante misurata al giro 3): il nome
# di una capitale vale come prova piena per il suo paese anche quando la
# popolazione non arriva a 10x le omonime estere. Aggiornarla e' un evento
# raro (cambio di capitale) e resta visibile qui, non nei dati.
_CAPITALI_NAZIONALI: dict[str, str] = {
    "AD": "Andorra la Vella", "AE": "Abu Dhabi", "AF": "Kabul",
    "AG": "Saint John's", "AI": "The Valley", "AL": "Tirana",
    "AM": "Yerevan", "AO": "Luanda", "AR": "Buenos Aires",
    "AT": "Vienna", "AU": "Canberra", "AZ": "Baku",
    "BA": "Sarajevo", "BB": "Bridgetown", "BD": "Dhaka",
    "BE": "Brussels", "BF": "Ouagadougou", "BG": "Sofia",
    "BH": "Manama", "BI": "Gitega", "BJ": "Porto-Novo",
    "BN": "Bandar Seri Begawan", "BO": "Sucre", "BR": "Brasilia",
    "BS": "Nassau", "BT": "Thimphu", "BW": "Gaborone",
    "BY": "Minsk", "BZ": "Belmopan", "CA": "Ottawa",
    "CD": "Kinshasa", "CF": "Bangui", "CG": "Brazzaville",
    "CH": "Bern", "CI": "Yamoussoukro", "CL": "Santiago",
    "CM": "Yaounde", "CN": "Beijing", "CO": "Bogota",
    "CR": "San Jose", "CU": "Havana", "CV": "Praia",
    "CY": "Nicosia", "CZ": "Prague", "DE": "Berlin",
    "DJ": "Djibouti", "DK": "Copenhagen", "DM": "Roseau",
    "DO": "Santo Domingo", "DZ": "Algiers", "EC": "Quito",
    "EE": "Tallinn", "EG": "Cairo", "ER": "Asmara",
    "ES": "Madrid", "ET": "Addis Ababa", "FI": "Helsinki",
    "FJ": "Suva", "FM": "Palikir", "FR": "Paris",
    "GA": "Libreville", "GB": "London", "GD": "Saint George's",
    "GE": "Tbilisi", "GH": "Accra", "GM": "Banjul",
    "GN": "Conakry", "GQ": "Malabo", "GR": "Athens",
    "GT": "Guatemala City", "GW": "Bissau", "GY": "Georgetown",
    "HN": "Tegucigalpa", "HR": "Zagreb", "HT": "Port-au-Prince",
    "HU": "Budapest", "ID": "Jakarta", "IE": "Dublin",
    "IL": "Jerusalem", "IN": "New Delhi", "IQ": "Baghdad",
    "IR": "Tehran", "IS": "Reykjavik", "IT": "Rome",
    "JM": "Kingston", "JO": "Amman", "JP": "Tokyo",
    "KE": "Nairobi", "KG": "Bishkek", "KH": "Phnom Penh",
    "KM": "Moroni", "KN": "Basseterre", "KP": "Pyongyang",
    "KR": "Seoul", "KW": "Kuwait City", "KZ": "Astana",
    "LA": "Vientiane", "LB": "Beirut", "LC": "Castries",
    "LI": "Vaduz", "LK": "Sri Jayawardenepura Kotte", "LR": "Monrovia",
    "LS": "Maseru", "LT": "Vilnius", "LU": "Luxembourg",
    "LV": "Riga", "LY": "Tripoli", "MA": "Rabat",
    "MC": "Monaco", "MD": "Chisinau", "ME": "Podgorica",
    "MG": "Antananarivo", "MH": "Majuro", "MK": "Skopje",
    "ML": "Bamako", "MM": "Naypyidaw", "MN": "Ulaanbaatar",
    "MR": "Nouakchott", "MT": "Valletta", "MU": "Port Louis",
    "MV": "Male", "MW": "Lilongwe", "MX": "Mexico City",
    "MY": "Kuala Lumpur", "MZ": "Maputo", "NA": "Windhoek",
    "NE": "Niamey", "NG": "Abuja", "NI": "Managua",
    "NL": "Amsterdam", "NO": "Oslo", "NP": "Kathmandu",
    "NR": "Yaren", "NZ": "Wellington", "OM": "Muscat",
    "PA": "Panama City", "PE": "Lima", "PG": "Port Moresby",
    "PH": "Manila", "PK": "Islamabad", "PL": "Warsaw",
    "PT": "Lisbon", "PY": "Asuncion", "QA": "Doha",
    "RO": "Bucharest", "RS": "Belgrade", "RU": "Moscow",
    "RW": "Kigali", "SA": "Riyadh", "SB": "Honiara",
    "SC": "Victoria", "SD": "Khartoum", "SE": "Stockholm",
    "SG": "Singapore", "SI": "Ljubljana", "SK": "Bratislava",
    "SL": "Freetown", "SM": "San Marino", "SN": "Dakar",
    "SO": "Mogadishu", "SR": "Paramaribo", "SS": "Juba",
    "ST": "Sao Tome", "SV": "San Salvador", "SY": "Damascus",
    "SZ": "Mbabane", "TD": "N'Djamena", "TG": "Lome",
    "TH": "Bangkok", "TJ": "Dushanbe", "TL": "Dili",
    "TM": "Ashgabat", "TN": "Tunis", "TO": "Nuku'alofa",
    "TR": "Ankara", "TT": "Port of Spain", "TV": "Funafuti",
    "TZ": "Dodoma", "UA": "Kyiv", "UG": "Kampala",
    "US": "Washington", "UY": "Montevideo", "UZ": "Tashkent",
    "VA": "Vatican City", "VC": "Kingstown", "VE": "Caracas",
    "VN": "Hanoi", "VU": "Port Vila", "WS": "Apia",
    "YE": "Sanaa", "ZA": "Pretoria", "ZM": "Lusaka",
    "ZW": "Harare",
}
_CAPITALE_PER_NOME_CHIAVE = {_chiave(nome): cc for cc, nome in _CAPITALI_NAZIONALI.items()}
# Descrittori d'area: non sono una località; col feed non vincono (D1).
_DESCRITTORI_AREA = frozenset({
    "latin america", "north america", "south america", "central america",
    "europe", "emea", "apac", "middle east", "africa", "asia", "oceania",
})
# Nomi canonici di contee/regioni assenti da GeoNames (D4.1).
_NOMI_REGIONE_EXTRA = {
    "nottinghamshire": "GB",
}
# Dipartimenti metropolitanici e d'oltremare francesi: «NN - COMUNE» con
# NN valido e' prova della Francia anche se il comune manca dallo snapshot.
_DIPARTIMENTI_FR = frozenset(
    {f"{n:02d}" for n in list(range(1, 20)) + list(range(21, 96))}
    | {"2A", "2B", "971", "972", "973", "974", "975", "976"})
# Dipartimenti d'oltremare 971-976: il comune va cercato nel territorio ISO
# proprio (GP/MQ/GF/RE/YT), mai nella Francia metropolitana (campione 4):
# «974 - Saint-Leu» e' Saint-Leu de La Reunion, non il comune della Saone.
# Altri territori francesi con CAP/prefisso propri (giro 4b, conferma b4):
# 975 PM (Saint-Pierre e Miquelon), 977 BL (Saint-Barthélemy),
# 978 MF (Saint-Martin), 986 WF (Wallis e Futuna), 987 PF (Polinesia),
# 988 NC (Nuova Caledonia) — tutti PRIMA della regola dipartimento/CAP FR.
_OLTREMARE_FR = {"971": "GP", "972": "MQ", "973": "GF", "974": "RE",
                 "975": "PM", "976": "YT", "977": "BL", "978": "MF",
                 "986": "WF", "987": "PF", "988": "NC"}
_CAP_DOMTOM = re.compile(r"\b(97[1-6]|975|977|978|98[678])\d{2}\b")
# Parole comuni che NON sono mai sigle di suddivisione: «St»/«St.»/«ST» e'
# «Saint» o «Street», mai uno stato/provincia (Streymoy FO rubava il verdetto
# su «St James Hospital» e «2310 N 1ST ST», campione 4, 15/12).
_PAROLE_NO_STATO = frozenset({"st", "ste", "saint", "street"})
# Contee inglesi assenti da GeoNames admin1 (le contee sono admin2): con una
# citta' che esiste in GB sono prova di GB («Norwich, Norfolk» -> GB, mai NF).
_CONTEE_GB = frozenset({
    "norfolk", "devon", "suffolk", "kent", "essex", "surrey", "sussex",
    "hampshire", "dorset", "somerset", "cornwall", "wiltshire", "oxfordshire",
    "cambridgeshire", "gloucestershire", "leicestershire", "lancashire",
    "cheshire", "staffordshire", "derbyshire", "nottinghamshire",
    "warwickshire", "berkshire", "buckinghamshire", "hertfordshire",
    "bedfordshire", "northamptonshire", "shropshire", "herefordshire",
    "worcestershire", "cumbria",
})
_VIA_INDICATORI = frozenset({
    "street", "road", "avenue", "av", "boulevard", "blvd", "lane", "ln",
    "drive", "suite", "ste", "unit", "building", "garage", "plaza", "floor",
    "highway", "hwy", "terrace", "court", "postbox",
})
# Direzioni e qualificatori di quartiere/di sede: non sono toponimi e non
# fanno scattare la guardia «un solo token con compagno inspiegato» (classe 4).
_QUALIFICATORI = frozenset({
    "north", "south", "east", "west", "nord", "sud", "est", "ovest",
    "central", "centre", "center", "downtown", "midtown", "uptown",
    "branch", "aeroporto", "airport", "afb", "base", "hills", "hill",
    "corporate", "main", "tower", "towers", "offices", "headquarters",
})
_ATS_GERARCHIA = re.compile(r"^\s*([A-Za-z]{2,3})[-\s]([A-Z]{2,3})[-\s](.+?)\s*$")
_ATS_STATO_CITTA = re.compile(r"^\s*([A-Z]{2})\s+-\s+(.+?)\s*$")
_ATS_DIPARTIMENTO = re.compile(r"^\s*(\d{2,3})\s*-\s*(.+?)\s*$")

# Codici standard ISO 3166-2 (e sigle postali in uso nei feed) per i paesi i
# cui `admin1` in GeoNames sono numerici: `admin1CodesASCII` non li porta e
# `alternateNamesV2` non li ha. Mappano la sigla al codice `admin1` GeoNames,
# cosi' la stessa regola citta'->suddivisione vale ovunque, non solo per gli USA.
_SUDDIVISIONI_ISO: dict[str, dict[str, str]] = {
    "CA": {
        "AB": "01", "BC": "02", "MB": "03", "NB": "04", "NL": "05",
        "NS": "07", "ON": "08", "PE": "09", "QC": "10", "SK": "11",
        "YT": "12", "NT": "13", "NU": "14",
    },
    "AU": {
        "ACT": "01", "NSW": "02", "NT": "03", "QLD": "04",
        "SA": "05", "TAS": "06", "VIC": "07", "WA": "08",
    },
    "DE": {
        "BW": "01", "BY": "02", "HB": "03", "HH": "04", "HE": "05",
        "NI": "06", "NW": "07", "RP": "08", "SL": "09", "SH": "10",
        "BB": "11", "MV": "12", "SN": "13", "ST": "14", "TH": "15",
        "BE": "16",
    },
    "BR": {
        "AC": "01", "AL": "02", "AP": "03", "AM": "04", "BA": "05",
        "CE": "06", "DF": "07", "ES": "08", "MS": "11", "MA": "13",
        "MT": "14", "MG": "15", "PA": "16", "PB": "17", "PR": "18",
        "PI": "20", "RJ": "21", "RN": "22", "RS": "23", "RO": "24",
        "RR": "25", "SC": "26", "SP": "27", "SE": "28", "GO": "29",
        "PE": "30", "TO": "31",
    },
    "MX": {
        "AG": "01", "AGU": "01", "BC": "02", "BCN": "02", "BS": "03",
        "BCS": "03", "CM": "04", "CAM": "04", "CS": "05", "CHP": "05",
        "CHH": "06", "CO": "07", "COA": "07", "CL": "08", "COL": "08",
        "DF": "09", "CMX": "09", "DG": "10", "DUR": "10", "GT": "11",
        "GUA": "11", "GR": "12", "GRO": "12", "HG": "13", "HID": "13",
        "JA": "14", "JAL": "14", "MX": "15", "MEX": "15", "MI": "16",
        "MIC": "16", "MO": "17", "MOR": "17", "NA": "18", "NAY": "18",
        "NL": "19", "NLE": "19", "OA": "20", "OAX": "20", "PU": "21",
        "PUE": "21", "QT": "22", "QUE": "22", "QR": "23", "ROO": "23",
        "SLP": "24", "SI": "25", "SIN": "25", "SO": "26", "SON": "26",
        "TB": "27", "TAB": "27", "TM": "28", "TAM": "28", "TL": "29",
        "TLA": "29", "VE": "30", "VER": "30", "YU": "31", "YUC": "31",
        "ZA": "32", "ZAC": "32",
    },
    "IN": {
        "AP": "02", "AR": "30", "AS": "03", "BR": "34", "CH": "05",
        "CT": "37", "CG": "37", "DD": "52", "DL": "07", "GA": "33",
        "GJ": "09", "HP": "11", "HR": "10", "JH": "38", "JK": "12",
        "KA": "19", "KL": "13", "LA": "41", "LD": "14", "MH": "16",
        "ML": "18", "MN": "17", "MP": "35", "MZ": "31", "NL": "20",
        "OD": "21", "OR": "21", "PB": "23", "PY": "22", "RJ": "24",
        "SK": "29", "TN": "25", "TS": "40", "TG": "40", "TR": "26",
        "UP": "36", "UK": "39", "UT": "39", "WB": "28",
    },
    "IT": {
        "ABR": "01", "BAS": "02", "CAL": "03", "CAM": "04", "EMR": "05",
        "FVG": "06", "LAZ": "07", "LIG": "08", "LOM": "09", "MAR": "10",
        "MOL": "11", "PMN": "12", "PUG": "13", "SAR": "14", "SIC": "15",
        "TOS": "16", "TAA": "17", "UMB": "18", "VDA": "19", "VEN": "20",
        "CH": "01", "AQ": "01", "PE": "01", "TE": "01",
        "MT": "02", "PZ": "02",
        "CS": "03", "CZ": "03", "KR": "03", "RC": "03", "VV": "03",
        "AV": "04", "BN": "04", "CE": "04", "NA": "04", "SA": "04",
        "BO": "05", "FC": "05", "FE": "05", "MO": "05", "PC": "05",
        "PR": "05", "RA": "05", "RE": "05", "RN": "05",
        "GO": "06", "PN": "06", "TS": "06", "UD": "06",
        "FR": "07", "LT": "07", "RI": "07", "RM": "07", "VT": "07",
        "GE": "08", "IM": "08", "SP": "08", "SV": "08",
        "BG": "09", "BS": "09", "CO": "09", "CR": "09", "LC": "09",
        "LO": "09", "MB": "09", "MI": "09", "MN": "09", "NO": "09",
        "PV": "09", "SO": "09", "VA": "09",
        "AN": "10", "AP": "10", "FM": "10", "MC": "10", "PU": "10",
        "CB": "11", "IS": "11",
        "AL": "12", "AT": "12", "BI": "12", "CN": "12", "TO": "12",
        "VB": "12", "VC": "12",
        "BA": "13", "BT": "13", "BR": "13", "FG": "13", "LE": "13",
        "TA": "13",
        "CA": "14", "CI": "14", "MD": "14", "NU": "14", "OG": "14",
        "OR": "14", "OT": "14", "SS": "14", "SU": "14", "VS": "14",
        "AG": "15", "CL": "15", "CT": "15", "EN": "15", "ME": "15",
        "PA": "15", "RG": "15", "SR": "15", "TP": "15",
        "AR": "16", "FI": "16", "GR": "16", "LI": "16", "LU": "16",
        "MS": "16", "PI": "16", "PO": "16", "PT": "16", "SI": "16",
        "BZ": "17", "TN": "17",
        "PG": "18", "TR": "18",
        "AO": "19",
        "BL": "20", "PD": "20", "RO": "20", "TV": "20", "VE": "20",
        "VI": "20", "VR": "20",
    },
    "NL": {
        "DR": "01", "FR": "02", "FY": "02", "GE": "03", "GR": "04",
        "LI": "05", "NB": "06", "NH": "07", "UT": "09", "ZE": "10",
        "ZH": "11", "OV": "15", "FL": "16",
    },
    "ES": {
        "AN": "51", "AR": "52", "AS": "34", "CB": "39", "CE": "CE",
        "CL": "55", "CM": "54", "CN": "53", "CT": "56", "EX": "57",
        "GA": "58", "IB": "07", "MC": "31", "MD": "29", "ML": "ML",
        "NC": "32", "PV": "59", "RI": "27", "VC": "60",
    },
}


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
        r._cache_stati = {}
        r._cache_suddivisioni = {}
        r._us_cache = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(before=_prima_fork, after_in_parent=_dopo_fork_padre,
                        after_in_child=_dopo_fork_figlio)


class GeoNamesResolver:
    """Resolver su un solo snapshot; la connessione e' sempre ro+immutable.

    UNA connessione per processo (legata al PID), condivisa fra i thread e
    protetta da un RLock. Ogni metodo del resolver che puo' toccare sqlite o
    una cache e' avvolto da `_sotto_lock` a fine classe (execute + fetch
    insieme, e cache lette/scritte sotto lo stesso lucchetto). Niente
    connessioni per thread.
    """

    def __init__(self, percorso: str | os.PathLike, *,
                 soglia_dominanza: float = 10.0,
                 capitale_sempre_univoca: bool = False):
        self.percorso = os.fspath(percorso)
        self.soglia_dominanza = soglia_dominanza
        self.capitale_sempre_univoca = capitale_sempre_univoca
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._pid: int | None = None
        self._errore_ts: float | None = None
        self._ultimo_log = -_LOG_OGNI_S
        _resolver_vivi.add(self)
        # Cache di processo per le query piu' frequenti nelle scansioni da
        # milioni di righe (riparazione/regressione): i nomi si ripetono.
        self._cache_stati: dict[tuple, list] = {}
        self._cache_suddivisioni: dict[tuple, list] = {}
        self._us_cache: tuple[dict, re.Pattern] | None = None
        self._cache: dict[tuple, tuple] = {}
        self._errori = 0  # errori di lettura contati: un esito con errori non va in cache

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
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def _connection(self) -> sqlite3.Connection:
        """Da chiamare col lock tenuto (e' avvolta da `_sotto_lock`)."""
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

    def _paese(self, testo: str | None, *, strutturato: bool = False) -> sqlite3.Row | None:
        chiave = _chiave(testo)
        if not chiave:
            return None
        conn = self._connection()
        grezzo = (testo or "").strip()
        speciale = _SPECIALI_PAESI.get(chiave)
        # «EL» (Grecia, codice Eurostat) vale solo come codice strutturato o
        # maiuscolo: «El» nei testi liberi e' l'articolo spagnolo (El Paso).
        if speciale == "GR" and not (strutturato or grezzo == "EL"):
            speciale = None
        # Nei testi liberi «La», «St», «De», «Al», «In», «Ca», «Co», «Pa»…
        # sono articoli/preposizioni/titoli, non ISO2: un codice a 2-3 lettere
        # vale come paese solo se maiuscolo («DE», «USA») o minuscolo («de»).
        codice = speciale or (
            grezzo.upper()
            if _CODICE_BREVE.fullmatch(grezzo)
            and (strutturato or grezzo.isupper() or grezzo.islower())
            else None)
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

    def _stati(self, testo: str | None, country: str | None = None,
               *, da_codice: bool = False) -> list[sqlite3.Row]:
        chiave = _chiave(testo)
        if not chiave or chiave in _PAROLE_NO_STATO:
            return []
        # Chiave di cache sul testo GREZZO, non sulla chiave normalizzata:
        # «No» e «No.» hanno la stessa chiave ('no') ma risolvono diverso
        # (il fallback admin1 scatta solo su token alfanumerici puri): con
        # la chiave normalizzata l'ordine di arrivo avvelenava la cache
        # (non-determinismo riprodotto sul ricalcolo giro4b, 16/12).
        chiave_cache = (testo, country, da_codice)
        if chiave_cache in self._cache_stati:
            return self._cache_stati[chiave_cache]
        conn = self._connection()
        args: list[object] = [chiave]
        filtro = ""
        if country:
            filtro = " AND l.country=?"
            args.append(country)
        righe = conn.execute(f"""SELECT DISTINCT l.* FROM nomi n JOIN luoghi l USING (geonameid)
                                WHERE n.nome_chiave=? AND l.tipo='admin1'{filtro}""", args).fetchall()
        if not righe and re.fullmatch(r"[A-Za-z0-9]{1,3}", testo.strip()) \
                and (da_codice or not testo.strip().isdigit()):
            # Codici admin1 numerici (FIPS dei municipi PR/PH) non si
            # risalgono da numeri di civico: «131 PIONEER ROAD» non e'
            # San Sebastian di Puerto Rico (A7, campione 4). Quando invece
            # il codice arriva dal campo admin1 di una citta' gia' trovata
            # (`da_codice`) e' una traduzione legittima, cifre comprese
            # (IT/DE/FR/CA/ES usano admin1 numerici in GeoNames).
            sql = "SELECT * FROM luoghi WHERE tipo='admin1' AND admin1=?"
            params: list[object] = [testo.strip().upper()]
            if country:
                sql += " AND country=?"
                params.append(country)
            righe = conn.execute(sql, params).fetchall()
        if len(self._cache_stati) > 50_000:
            self._cache_stati.clear()
        self._cache_stati[chiave_cache] = righe
        return righe

    def _stato(self, testo: str | None, country: str | None = None,
               *, da_codice: bool = False) -> sqlite3.Row | None:
        righe = self._stati(testo, country, da_codice=da_codice)
        return righe[0] if len(righe) == 1 else None

    def _suddivisioni_da_codice(self, token: str | None,
                                country: str | None = None) -> list[sqlite3.Row]:
        grezzo = (token or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9]{2,3}", grezzo):
            return []
        if not (grezzo.isupper() or grezzo.islower()):
            return []
        codice = grezzo.upper()
        chiave_cache = (codice, country)
        if chiave_cache in self._cache_suddivisioni:
            return self._cache_suddivisioni[chiave_cache]
        conn = self._connection()
        sql = "SELECT * FROM luoghi WHERE tipo='admin1' AND admin1=?"
        params: list[object] = [codice]
        if country:
            sql += " AND country=?"
            params.append(country)
        righe = list(conn.execute(sql, params).fetchall())
        visti = {r["geonameid"] for r in righe}
        for cc, mappa in _SUDDIVISIONI_ISO.items():
            if country and cc != country:
                continue
            admin1 = mappa.get(codice)
            if admin1 is None:
                continue
            for r in conn.execute(
                    "SELECT * FROM luoghi WHERE tipo='admin1' AND country=? AND admin1=?",
                    (cc, admin1)).fetchall():
                if r["geonameid"] not in visti:
                    visti.add(r["geonameid"])
                    righe.append(r)
        if len(self._cache_suddivisioni) > 20_000:
            self._cache_suddivisioni.clear()
        self._cache_suddivisioni[chiave_cache] = righe
        return righe

    @staticmethod
    def _stacca(parte: str, funzione, valida_resto=None) -> tuple[sqlite3.Row | None, str]:
        parte = parte.strip()
        trovato = funzione(parte)
        if trovato is not None:
            return trovato, ""
        parole = parte.split()
        for n in range(min(6, len(parole) - 1), 0, -1):
            for cand, resto in ((" ".join(parole[-n:]), " ".join(parole[:-n])),
                                (" ".join(parole[:n]), " ".join(parole[n:]))):
                if len(cand) < 2:
                    continue
                trovato = funzione(cand)
                if trovato is not None and (valida_resto is None or valida_resto(resto, trovato)):
                    return trovato, resto
        return None, parte

    def _resto_valido(self, resto: str, paese: sqlite3.Row) -> bool:
        resto = _PREFISSO.sub("", resto).strip(" -–—")
        if not resto:
            return True
        parole = _chiave(resto).split()
        rumore = _RUMORE_STATO | {"of", "di", "de", "del", "der", "the", "la", "le", "el"}
        if parole and len(parole) <= 3 and all(p in rumore for p in parole):
            return True
        codice = paese["country"]
        if self._stato(resto, codice) is not None or self._citta(resto, codice, None) is not None:
            return True
        stato, citta_testo = self._stacca(resto, lambda t: self._stato(t, codice))
        return stato is not None and (
            not citta_testo or self._citta(citta_testo, codice, stato) is not None)

    def _citta_righe(self, testo: str, country: str | None,
                     stato: sqlite3.Row | None) -> list[sqlite3.Row]:
        chiave = _chiave(_PREFISSO.sub("", testo).strip())
        if not chiave:
            return []
        righe = self._query_citta(chiave, country, stato)
        if not righe:
            # «St Claude,MB», «St. John»: «St»/«Ste» iniziale vale anche come
            # «Saint»/«Sainte» nello snapshot GeoNames.
            m = re.match(r"^(st|ste)\s+(.+)$", chiave)
            if m:
                espansa = ("saint " if m.group(1) == "st" else "sainte ") + m.group(2)
                righe = self._query_citta(espansa, country, stato)
        return righe

    def _query_citta(self, chiave: str, country: str | None,
                     stato: sqlite3.Row | None) -> list[sqlite3.Row]:
        args: list[object] = [chiave]
        filtro = ""
        if country:
            filtro += " AND l.country=?"
            args.append(country)
        if stato is not None:
            filtro += " AND l.admin1=?"
            args.append(stato["admin1"])
        return self._connection().execute(f"""
            SELECT DISTINCT l.* FROM nomi n JOIN luoghi l USING (geonameid)
            WHERE n.nome_chiave=? AND l.tipo='city'{filtro}
            ORDER BY l.popolazione DESC, l.geonameid""", args).fetchall()

    def _citta_univoca(self, testo: str | None) -> tuple[sqlite3.Row | None, str]:
        """«Univoca» nel senso misurabile di G1: unica in GeoNames per quel
        nome, oppure citta' dominante (la piu' popolosa supera di almeno
        `self.soglia_dominanza` x — default 10, «un ordine di grandezza» —
        tutte le omonime estere). Variante misurata (giro 3): il nome di una
        capitale nazionale vale sempre come prova piena per il suo paese.
        La soglia la decide Giuseppe: 10x e' il default nel codice."""
        righe = self._citta_righe(testo or "", None, None)
        if not righe:
            return None, "assente"
        if len({r["country"] for r in righe}) == 1:
            return righe[0], "unica"
        if self.capitale_sempre_univoca:
            cap = _CAPITALE_PER_NOME_CHIAVE.get(_chiave(testo or ""))
            if cap is not None:
                for r in righe:
                    if r["country"] == cap:
                        return r, "capitale"
        if righe[0]["popolazione"] >= self.soglia_dominanza * max(
                r["popolazione"] for r in righe[1:]):
            return righe[0], "dominante"
        return None, "ambigua"

    def _parse_citta_codice(self, parte: str):
        """«Città XX» anche senza virgola (G1/D4.1): prima (città, admin1=XX)
        in GeoNames/ISO 3166-2; solo dopo XX come paese ISO-2, e solo se la
        città esiste in quel paese. Se la città non esiste in quella
        suddivisione ma esiste altrove: stato = quella suddivisione, città
        vuota (D3); se la testa non è una città riconoscibile: non prova."""
        parole = parte.split()
        if len(parole) < 2:
            return None
        testa = " ".join(parole[:-1])
        codice = parole[-1]
        if not _CODICE_BREVE.fullmatch(codice):
            return None
        subs = self._suddivisioni_da_codice(codice)
        paese = self._paese(codice)
        if not _CODICE_BREVE.fullmatch(testa):
            testa_paese = self._paese(testa)
            if testa_paese is not None:
                # Boomerang (G1-b): «Malta MT», «Georgia GA»: la testa è un
                # nome di paese, la sigla non risale a uno stato d'altro paese;
                # ma se la coppia è davvero (città, suddivisione) vale quella
                # prova diretta («Columbia MD», città del Maryland).
                if paese is not None and paese["country"] == testa_paese["country"]:
                    return paese, None, None, "paese_esplicito"
                for s in subs:
                    citta_row = self._citta(testa, s["country"], s)
                    if citta_row is not None:
                        return (self._paese(s["country"]), s, citta_row,
                                "suddivisione")
                return testa_paese, None, None, "paese_esplicito"
        opzioni = []
        for s in subs:
            citta_row = self._citta(testa, s["country"], s)
            if citta_row is not None:
                opzioni.append((citta_row["popolazione"], s["country"], s, citta_row,
                                "suddivisione"))
        if paese is not None:
            # Nome canonico esatto di una REGIONE del paese della sigla
            # («California US», «Bavaria Germany»): la regione vince sulla
            # cittadina omonima («solo regione non diventa città»).
            st_can = self._stato(testa, paese["country"])
            if st_can is not None and st_can["nome_chiave"] == _chiave(testa):
                return paese, st_can, None, "suddivisione"
            citta_row = self._citta(testa, paese["country"], None)
            if citta_row is not None:
                opzioni.append((citta_row["popolazione"], paese["country"], None,
                                citta_row, "paese_esplicito"))
        if opzioni:
            opzioni.sort(key=lambda x: -x[0])
            if len(opzioni) > 1 and opzioni[0][0] == opzioni[1][0] \
                    and opzioni[0][1] != opzioni[1][1]:
                return None
            _, cc, st, citta_row, ev = opzioni[0]
            return self._paese(cc), st, citta_row, ev
        if len(subs) == 1 and paese is None and self._citta_righe(testa, None, None):
            return self._paese(subs[0]["country"]), subs[0], None, "suddivisione"
        return None

    def _prefissi_ats(self, testo: str):
        """Prefissi gerarchici dei feed ATS, PRIMA di ogni altra regola (G1):
        «US-NY-Jamaica», «US NM Hobbs …» (anche con spazi, giro 4b),
        «Canada-British Columbia», «MD - Olney», «GA - Canton»,
        «86 - Migne Auxances». Ogni forma e' adottata solo con validazione."""
        m_cap = _CAP_DOMTOM.search(testo)
        if m_cap:
            # CAP di un territorio d'oltremare francese (98701 Papeete,
            # 98800 Nouméa, 97500 Saint-Pierre): il comune si risolve in
            # QUEL territorio, mai nella Francia metropolitana (conferma
            # b4 — PRIMA della regola dipartimento/CAP FR). Adottato solo
            # se il comune esiste davvero nel territorio: i CAP a 5 cifre
            # non sono unici (97762 e' Hammelburg DE, non Saint-Barth).
            cc_dom = _OLTREMARE_FR[m_cap.group(1)]
            resto = (testo[:m_cap.start()] + " " + testo[m_cap.end():])
            comune = resto.strip(" ,-–—")
            citta_row = self._citta(comune, cc_dom, None)
            if citta_row is None and comune.split():
                citta_row = self._citta(comune.split()[-1], cc_dom, None)
            if citta_row is not None:
                return self._paese(cc_dom), None, citta_row
        m = _ATS_GERARCHIA.match(testo)
        if m:
            if re.search(r"[|/;]", m.group(3)):
                # «CA-BC-Vancouver | US-NV»: piu' sedi in piu' paesi, la
                # gerarchia non deve inghiottire la coda «| US-NV» (A6).
                return None
            paese = self._paese(m.group(1), strutturato=True)
            if paese is not None:
                cc = paese["country"]
                stato = self._stato(m.group(2), cc)
                if stato is None:
                    subs = self._suddivisioni_da_codice(m.group(2), cc)
                    stato = subs[0] if len(subs) == 1 else None
                if stato is not None:
                    citta = self._citta(m.group(3), cc, stato)
                    return paese, stato, citta
        m = _ATS_STATO_CITTA.match(testo)
        if m:
            subs = self._suddivisioni_da_codice(m.group(1))
            opzioni = []
            for s in subs:
                citta_row = self._citta(m.group(2), s["country"], s)
                if citta_row is not None:
                    opzioni.append((citta_row["popolazione"], s["country"], s, citta_row))
            if opzioni:
                opzioni.sort(key=lambda x: -x[0])
                if len(opzioni) > 1 and opzioni[0][0] == opzioni[1][0] \
                        and opzioni[0][1] != opzioni[1][1]:
                    return None
                _, cc, st, citta_row = opzioni[0]
                return self._paese(cc), st, citta_row
            # La sigla e' anche un paese e la città esiste lì: «FR - Paris»
            # e' Parigi, Francia, non il canton Friborgo (campione 3, 15/12).
            paese = self._paese(m.group(1))
            if paese is not None:
                citta_row = self._citta(m.group(2), paese["country"], None)
                if citta_row is not None:
                    return paese, None, citta_row
        if "-" in testo:
            sinistra, destra = testo.split("-", 1)
            paese = self._paese(sinistra.strip())
            if paese is not None:
                stati = self._stati(destra.strip(), paese["country"])
                if len(stati) == 1:
                    return paese, stati[0], None
        m = _ATS_DIPARTIMENTO.match(testo)
        if m:
            comune = m.group(2)
            # Dipartimenti d'oltremare 971-976: il comune si cerca nel
            # territorio ISO proprio (GP/MQ/GF/RE/YT), mai nella Francia
            # metropolitana («974 - Saint-Leu» -> RE, «971 - Port-Louis» -> GP).
            cc_oltre = _OLTREMARE_FR.get(m.group(1))
            if cc_oltre is not None:
                citta_row = self._citta(comune, cc_oltre, None)
                if citta_row is None and comune.split():
                    citta_row = self._citta(comune.split()[0], cc_oltre, None)
                return self._paese(cc_oltre), None, citta_row
            citta_row = self._citta(comune, "FR", None)
            if citta_row is None and comune.split():
                citta_row = self._citta(comune.split()[0], "FR", None)
            # Il numero di dipartimento valido (01-19, 21-95, 2A/2B, 971-976)
            # e' di per se' prova della Francia (G1/D4.1), anche quando il
            # comune non e' nello snapshot («41 - Chambord», giro 3); il
            # comune deve pero' cominciare con una lettera («24 - 7 ...» no).
            if citta_row is not None or (
                    m.group(1).upper() in _DIPARTIMENTI_FR
                    and comune[:1].isalpha()):
                return self._paese("FR"), None, citta_row
        return None

    def prova_esplicita(self, testo: str | None) -> tuple[bool, str | None]:
        """La località porta una prova geografica esplicita (D4.1): prefissi
        ATS, «Città XX», stato/paese per nome, «NN - COMUNE» francese, contee
        note non in GeoNames. Usata dalla riparazione per la fascia A."""
        testo = html.unescape(str(testo or "")).strip()
        if not testo:
            return False, None
        if self._prefissi_ats(testo) is not None:
            return True, "prefisso_ats"
        segs = self._segmenti(testo)
        if len(segs) >= 2:
            return True, "multi_segmento"
        if not segs:
            return False, None
        parte = segs[0]
        if _chiave(parte) in _NOMI_REGIONE_EXTRA:
            return True, "regione_extra"
        if self._paese(parte) is not None or self._stati(parte):
            return True, "nome_paese_stato"
        if self._parse_citta_codice(parte) is not None:
            return True, "citta_codice"
        # Sigla-prima «XX Citta'» con XX stato USA e citta' in quello stato
        # («NE Omaha» -> US Nebraska, D4 campione 4).
        m = re.match(r"^([A-Z]{2})\s+(\D.+)$", parte)
        if m:
            subs_us = self._suddivisioni_da_codice(m.group(1), "US")
            if len(subs_us) == 1 and self._citta(m.group(2), "US", subs_us[0]) is not None:
                return True, "sigla_prima_us"
        # Città singola che risolve in un solo paese: prova piena (es.
        # «Castelnuovo» IT, «Saint-Jean-des-Mauvrets» FR), non omonimia.
        if self._citta(parte, None, None) is not None:
            return True, "citta_univoca"
        m = _ATS_DIPARTIMENTO.match(testo)
        if m and (self._citta(m.group(2), "FR", None) is not None
                  or (m.group(2).split()
                      and self._citta(m.group(2).split()[0], "FR", None) is not None)):
            return True, "dipartimento_fr"
        return False, None

    def _paesi_menzionati(self, segs: list[str], export: bool = False) -> set[str]:
        """Paesi dichiarati esplicitamente nei segmenti (G1/D2). Un token che
        e' anche nome di suddivisione di un altro paese menzionato («Georgia»
        stato degli US) non conta come paese; nemmeno un token che forma una
        coppia (città, suddivisione) con un'altra sigla («Columbia, MD»:
        «Columbia» e' alias EN di Colombia ma qui e' la città del Maryland)."""
        menz: dict[str, str] = {}
        for seg in segs:
            p = self._paese(seg)
            if p is not None:
                menz[seg] = p["country"]
        for seg, cc in list(menz.items()):
            stati = list(self._stati(seg) or [])
            if export and _CODICE_BREVE.fullmatch(seg):
                # Solo export: sigla che e' codice di regione di un altro
                # paese menzionato E con accanto una citta' di quella regione
                # («Chennai, TN, IN»: TN = Tamil Nadu, non Tunisia). Senza la
                # citta' resta un paese («BR, ES», «PE, BR»).
                stati += [r for r in self._suddivisioni_da_codice(seg) or []
                          if any(v != seg and not _CODICE_BREVE.fullmatch(v)
                                 and self._citta(v, r["country"], r) is not None
                                 for v in segs)]
            if any(s["country"] != cc and s["country"] in set(menz.values())
                   for s in stati):
                del menz[seg]
                continue
            for altro in segs:
                if altro != seg and _CODICE_BREVE.fullmatch(altro):
                    esito = self._valuta_coda(seg, altro)
                    # Vale solo se la sigla ha giocato da SUDDIVISIONE con la
                    # coppia (città, stato): «Columbia, MD». Se la sigla è un
                    # paese («Canada, US») il token resta una menzione.
                    if esito is not None and esito[3] == "suddivisione":
                        del menz[seg]
                        break
        if export:
            menz = self._senza_menzioni_spurie(segs, menz)
        return set(menz.values())

    def _senza_menzioni_spurie(self, segs: list[str],
                               menz: dict[str, str]) -> dict[str, str]:
        """Paese esplicito in coda (nome o ISO) con una citta' di quel paese
        nella stringa: non contano come altri paesi le sigle in mezzo
        («Cologne, NR, Germany», «Tianjin, TJ, CN») ne' i nomi che sono
        citta' di quel paese («Columbia, Maryland, United States», «Salvador,
        BR»). Resta il multi-paese se la sigla in mezzo forma una coppia
        (citta', regione) di un altro paese («Athens, GA, GR»)."""
        nomi = [s for s in segs if not s.isdigit()]
        if len(menz) < 2 or not nomi or nomi[-1] not in menz:
            return menz
        cc = menz[nomi[-1]]
        prove_citta = {s for s in nomi[:-1] if not _CODICE_BREVE.fullmatch(s)
                       and self._citta(s, cc, None) is not None}
        if not prove_citta:
            return menz
        tenuti = dict(menz)
        for seg, altro in menz.items():
            if altro == cc or seg == nomi[-1]:
                continue
            if _CODICE_BREVE.fullmatch(seg):
                coppia = any(
                    s["country"] != cc and self._citta(v, s["country"], s) is not None
                    for s in self._suddivisioni_da_codice(seg) or []
                    for v in nomi if v != seg and not _CODICE_BREVE.fullmatch(v))
                if not coppia:
                    del tenuti[seg]
            elif seg in prove_citta and prove_citta - {seg}:
                # Nome di paese che e' una citta' di cc, con un'ALTRA citta'
                # di cc a confermare («Columbia, Maryland, United States» no:
                # Maryland e' regione; serve un altro segmento-citta').
                del tenuti[seg]
        return tenuti

    def _sembra_indirizzo(self, testo: str, segs: list[str]) -> bool:
        parole = _chiave(testo).split()
        if any(p in _VIA_INDICATORI for p in parole):
            return True
        return any(p.isdigit() for p in parole) and not self._citta(
            segs[0].split()[0] if segs and segs[0].split() else "", None, None)

    def _concilia_feed(self, paese_row: sqlite3.Row, stato_row: sqlite3.Row | None,
                       segmenti: list[str], testo: str, city: str | None,
                       remote_scope: str | None):
        """D1/G1: il paese del feed vale solo se (a) la città/regione della
        località esiste in quel paese, (b) il feed dichiara uno stato/regione
        coerente con la località, o (c) la località è vuota/segnaposto/
        indirizzo senza città riconoscibile. Altrimenti: conflitto — vale la
        località se univoca, altrimenti non risolto (motivo_salto)."""
        feed_cc = paese_row["country"]
        testo_p = testo.strip()
        if not segmenti or _PLACEHOLDER.fullmatch(testo_p):
            r, e = self._finisci(paese_row, stato_row, None, [], city, remote_scope)
            return r, e, None
        res_u, ev_u = self.resolve_con_evidenza(testo_p)
        if res_u is not None and res_u.status == "resolved" and res_u.country:
            if res_u.country == feed_cc:
                return res_u, ev_u, None
            nome = res_u.city or (segmenti[0] if segmenti else None)
            # (a) la città esiste anche nel paese del feed: spareggio -> feed.
            # Vale per la città del verdetto testuale O per il candidato
            # principale del testo: «San Diego - Headquarters» propone
            # Stansted GB, ma San Diego esiste negli US e il feed e' US -> US
            # (campione 4).
            for prova_nome in ([nome] if nome else []) + (
                    [segmenti[0]] if segmenti and segmenti[0] != nome else []):
                if self._citta(prova_nome, feed_cc, None) is not None:
                    r, e = self._finisci(paese_row, stato_row, None,
                                         [prova_nome], city, remote_scope)
                    return r, e, None
            univoca = None
            if nome:
                univoca, _ = self._citta_univoca(nome)
            # Stato del feed coerente col paese del feed = prova sufficiente
            # quando la città non risolve altrove: il verdetto testuale senza
            # città (alias di paese, stato staccato da un indirizzo), una
            # città diversa dal candidato principale («Forest Town» -> GG
            # «Forest»), una città presente nel paese del feed in un ALTRO
            # stato (B: mai l'omonima di un altro stato) oppure una città
            # assente dallo snapshot: tutti paese=feed, regione=stato del feed
            # (Amenia US/NY, La Sal US/UT, Ontario Center US/NY, Shikarpur
            # IN/Karnataka, Forest Town GB, campione 4).
            if stato_row is not None and (
                    res_u.city is None
                    or _chiave(res_u.city) != _chiave(segmenti[0] if segmenti else "")
                    or self._citta(nome, feed_cc, None) is not None
                    or not self._citta_righe(nome, None, None)):
                r, e = self._finisci(paese_row, stato_row, None, [], city,
                                     remote_scope)
                return r, e, None
            if univoca is not None and univoca["country"] == res_u.country:
                return replace(res_u, conflitto=True), ev_u, "conflitto_feed"
            return self._unresolved(remote_scope), "non_risolto", "conflitto_feed"
        # località non risolvibile da sola
        if len(segmenti) == 1 and _chiave(segmenti[0]) in _DESCRITTORI_AREA:
            return self._unresolved(remote_scope), "non_risolto", "conflitto_feed"
        if len(segmenti) >= 3:
            # Conferma a (giro 4b): lista multi-citta' — il paese del feed
            # vale solo se OGNI token con candidati li ha nel paese del feed
            # («Leipzig, Chemnitz, Dresden, Halle» DE -> DE). Un token con
            # candidati solo altrove («Leipzig, Chemnitz, Paris») rende la
            # lista mista: conflitto, mai il paese del feed di default.
            for s in segmenti:
                righe = self._citta_righe(s, None, None)
                if righe and all(r["country"] != feed_cc for r in righe):
                    return (self._unresolved(remote_scope), "non_risolto",
                            "conflitto_feed")
        cand = segmenti[0] if segmenti else None
        if cand is not None:
            if stato_row is not None and (
                    self._citta(cand, feed_cc, stato_row) is not None
                    or _chiave(stato_row["nome"]) in _chiave(testo_p)):
                r, e = self._finisci(paese_row, stato_row, None, [cand], city,
                                     remote_scope)
                return r, e, None
            if stato_row is not None:
                # Elenco di 2+ citta' del paese del feed: NON e' un conflitto —
                # paese = feed, regione/citta' vuote (C, campione 4: «Leipzig,
                # Chemnitz, Dresden, Halle» DE, «Hilversum - Zeewolde -
                # Thuis» NL, «Naumburg/Laucha» DE).
                citta_lista = [s for s in segmenti
                               if self._citta(s, feed_cc, None) is not None]
                if len(citta_lista) >= 2:
                    r, e = self._finisci(paese_row, None, None, [], city,
                                         remote_scope)
                    return r, e, None
                # B/C: stato del feed valido ma la città non è in quello
                # stato: paese=feed, regione=stato del feed, città vuota
                # (Canning CA/NS, Somerton AU/VIC, Lopez US/PA, Ashton US/MD —
                # la città esiste altrove NEL PAESE del feed: mai l'omonima di
                # un altro stato, vince lo stato dichiarato). Se invece la
                # città esiste SOLO in un altro paese e li' e' dominante, il
                # conflitto e' vero e si salta (Malaga con feed AU resta
                # conflitto ES, campione 4).
                univoca_c, _mc = self._citta_univoca(cand)
                if (univoca_c is None or univoca_c["country"] == feed_cc
                        or self._citta(cand, feed_cc, None) is not None):
                    r, e = self._finisci(paese_row, stato_row, None, [], city,
                                         remote_scope)
                    return r, e, None
            if self._citta(cand, feed_cc, None) is not None:
                r = self.resolve(testo_p, country=feed_cc, city=city)
                if r is not None and r.status == "resolved":
                    return r, ev_u, None
            # La località non risolve per fail-closed delle omonimie, ma il
            # nome è univoco altrove e non esiste nel paese del feed: conflitto
            # (D1: «Berlin» con feed NL resta DE e viene segnalato).
            univoca, _motivo_u = self._citta_univoca(cand)
            if univoca is not None and univoca["country"] != feed_cc:
                r = self._city_result(univoca, None, remote_scope)
                return replace(r, conflitto=True), "citta", "conflitto_feed"
        if self._sembra_indirizzo(testo_p, segmenti) or not self._citta_righe(cand, None, None):
            # (c) indirizzo/negozio senza città riconoscibile, o città candidata
            # assente da GeoNames: il feed resta l'unica prova.
            r, e = self._finisci(paese_row, stato_row, None, [], city, remote_scope)
            return r, e, None
        # La città esiste altrove ma non nel paese del feed: conflitto D1.
        return self._unresolved(remote_scope), "non_risolto", "conflitto_feed"

    def _citta(self, testo: str, country: str | None,
               stato: sqlite3.Row | None) -> sqlite3.Row | None:
        righe = self._citta_righe(testo, country, stato)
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
            stato = self._stato(row["admin1"], row["country"], da_codice=True)
            nome_stato = stato["nome"] if stato is not None else None
        return GeoResult(geonameid=row["geonameid"], country=row["country"],
                         state=nome_stato, city=row["nome"], lat=row["lat"], lon=row["lon"],
                         remote_scope=remote_scope, status="resolved")

    @staticmethod
    def _segmenti_info(testo: str) -> tuple[list[str], set[str]]:
        """Segmenti piu' l'insieme delle chiavi dei token racchiusi in
        parentesi: «(BS)» dopo un comune e' una provincia/cantone/Land, mai
        un paese ISO (campione 4) — serve a non far risalire la sigla al
        Bahamas/… quando la coppia (citta', sigla) non si verifica.

        Separatori (giro 4b): virgole/simili ovunque; en/em-dash «–» «—»
        ovunque (non esistono dentro le parole); trattino «-» solo se tocca
        uno spazio (« - », «- », « -»: «United States- Atlanta» si divide,
        «Wilkes-Barre» no). Da ogni segmento si toglie il CAP in coda e —
        classe 2, «Carrer de la Llacuna 161, 08018 Barcelona» — il CAP in
        testa: il CAP non e' mai prova di un paese."""
        out: list[str] = []
        parentesi: set[str] = set()
        for grp in re.findall(r"\(([^()]*)\)", testo):
            for w in grp.split():
                k = _chiave(w)
                if k:
                    parentesi.add(k)
        for p in re.split(r"[,/|():;]+|\s*[–—]\s*|(?:\s+-\s*|\s*-\s+)", testo):
            p = re.sub(
                r"(?:\s+\d{3,10}(?:-\d{3,4})?|"
                r"\s+[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z][A-Z\d])$", "",
                p.strip(" \t-–—"))
            p = re.sub(r"^(?:\d{4}\s?[A-Z]{2}|\d{3,10}(?:-\d{3,4})?|"
                       r"[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z][A-Z\d])(?:\s+|$)", "", p)
            if not p or p.isdigit() or len(p) == 1:
                continue
            if _PLACEHOLDER.fullmatch(p) or _CAP.fullmatch(p):
                continue
            out.append(p)
        return out, parentesi

    @staticmethod
    def _segmenti(testo: str) -> list[str]:
        return GeoNamesResolver._segmenti_info(testo)[0]

    @staticmethod
    def _precedente(segs: list[str], indice: int) -> tuple[int, str | None]:
        for j in range(indice - 1, -1, -1):
            if not _CODICE_BREVE.fullmatch(segs[j]) or len(segs[j]) > 2:
                return j, segs[j]
        return -1, None

    def _valuta_coda(self, precedente: str | None, token: str,
                     country: str | None = None,
                     parentesi: set[str] | None = None):
        subs = self._suddivisioni_da_codice(token, country)
        paese = self._paese(token)
        if parentesi and _chiave(token) in parentesi:
            # Sigla fra parentesi dopo un comune: mai un paese ISO (A1).
            paese = None
        if country and (paese is None or paese["country"] != country):
            paese = None
        if not subs and paese is None:
            return None
        if precedente is None:
            if paese is not None:
                return paese, None, None, "paese_esplicito"
            if len({s["country"] for s in subs}) == 1:
                return self._paese(subs[0]["country"]), subs[0], None, "suddivisione"
            return None
        if not _CODICE_BREVE.fullmatch(precedente):
            prec_paese = self._paese(precedente)
            if prec_paese is not None:
                # Boomerang (G1-b): a sinistra c'e' un nome di paese («Malta»,
                # «Panama», «Georgia»): la sigla a destra non risale MAI a uno
                # stato di un altro paese (Malta->MT->Montana). Se la sigla è
                # il codice ISO del paese di sinistra vale il paese. Se la
                # coppia (nome, sigla) è davvero (città, suddivisione) vale
                # quella prova diretta («Columbia, MD», «Malta, NY»); con una
                # sola sigla possibile e la testa città altrove: stato = sigla,
                # città vuota (D3).
                if paese is not None and paese["country"] == prec_paese["country"]:
                    return paese, None, None, "paese_esplicito"
                # La coppia (nome, sigla) può essere davvero (città,
                # suddivisione) anche se la sigla è anche un paese ISO: «Columbia,
                # MD» (MD=Moldova ISO ma qui è Maryland). Vale solo se la città
                # esiste davvero in quella suddivisione.
                for s in subs:
                    citta_row = self._citta(precedente, s["country"], s)
                    if citta_row is not None:
                        return (self._paese(s["country"]), s, citta_row,
                                "suddivisione")
                if paese is None and len(subs) == 1 \
                        and self._citta_righe(precedente, None, None):
                    return self._paese(subs[0]["country"]), subs[0], None, "suddivisione"
                return prec_paese, None, None, "paese_esplicito"
        opzioni = []
        subs_us = [s for s in subs if s["country"] == "US"]
        if len(subs_us) == 1:
            # A2: con una sigla di STATO USA la prova (citta', stato-US)
            # vince SEMPRE sulle omonime estere («Augusta, ME» e' Maine,
            # non la piu' popolosa Augusta siciliana).
            citta_us = self._citta(precedente, "US", subs_us[0])
            if citta_us is not None:
                return self._paese("US"), subs_us[0], citta_us, "suddivisione"
        for s in subs:
            citta_row = self._citta(precedente, s["country"], s)
            if citta_row is not None:
                opzioni.append((citta_row["popolazione"], s["country"], s, citta_row, "suddivisione"))
        if paese is not None:
            # Nome canonico di regione del paese della sigla: vince la regione.
            # Vale anche quando la sigla e' «occupata» da suddivisioni di ALTRI
            # paesi: «UK» non e' ISO2, ma lo speciale manda a GB e «West
            # Midlands, UK» resta GB nonostante Uttarakhand IN usi il codice.
            st_can = self._stato(precedente, paese["country"])
            if st_can is not None and st_can["nome_chiave"] == _chiave(precedente) \
                    and all(s["country"] != paese["country"] for s in subs):
                return paese, st_can, None, "suddivisione"
            citta_row = self._citta(precedente, paese["country"], None)
            if citta_row is not None:
                opzioni.append((citta_row["popolazione"], paese["country"], None, citta_row,
                                "paese_esplicito"))
        if not opzioni:
            # D3: la città non esiste in quella suddivisione (né il token è un
            # paese con quella città): NON si ricade sull'omonima piu' grande
            # di un altro stato dello stesso paese. Se la testa è una città
            # riconoscibile altrove vale stato = sigla, città vuota.
            if len(subs) == 1 and paese is None and self._citta_righe(precedente, None, None):
                return self._paese(subs[0]["country"]), subs[0], None, "suddivisione"
            if len(subs_us) == 1 and self._citta_righe(precedente, None, None):
                # A2: sigla di STATO USA anche quando NON e' anche un paese
                # ISO (CT, ME, NC...): «Willington, CT» e' Connecticut con
                # citta' vuota, non la Willington inglese.
                return self._paese("US"), subs_us[0], None, "suddivisione"
            if paese is not None:
                # La sigla e' anche un paese ISO: 1) la prova estera e la
                # testa nel paese della sigla sono gia' state provate sopra;
                # 2) sigla ISO esplicita (il codice e' proprio quello del
                # paese, non un alias tipo «UK»->GB) le cui suddivisioni sono
                # tutte estere: vale il paese («Königslutter - Beienrode, …,
                # DE, 38154» -> DE, non Delaware US). Richiede una testa
                # riconoscibile — citta' altrove o indirizzo con cifre —
                # altrimenti resta il comportamento fail-closed del giro 3
                # («National, ZA» -> non risolto, 2+ sigle -> insieme).
                # altrimenti resta il comportamento fail-closed del giro 3
                # («National, ZA» -> non risolto, 2+ sigle -> insieme).
                testa_reale = bool(self._citta_righe(precedente, None, None)) \
                    or any(ch.isdigit() for ch in precedente)
                if (subs and testa_reale
                        and paese["country"] == (token or "").strip().upper()
                        and all(s["country"] != paese["country"] for s in subs)):
                    return paese, None, None, "paese_esplicito"
            return None
        opzioni.sort(key=lambda x: -x[0])
        if len(opzioni) > 1 and opzioni[0][0] == opzioni[1][0] and opzioni[0][1] != opzioni[1][1]:
            return None
        _, cc, st, citta_row, ev = opzioni[0]
        if st is None and citta_row["admin1"]:
            st = self._stato(citta_row["admin1"], cc, da_codice=True)
        return self._paese(cc), st, citta_row, ev

    def _finisci(self, paese_row: sqlite3.Row | None, stato_row: sqlite3.Row | None,
                 citta_row: sqlite3.Row | None, restanti: list[str], city: str | None,
                 remote_scope: str | None, stato_esplicito: bool = False,
                 evidenza_ini: str | None = None) -> tuple[GeoResult, str]:
        codice = paese_row["country"] if paese_row is not None else None
        if stato_row is not None:
            codice = stato_row["country"]
            paese_row = self._paese(codice)
        candidati_citta: list[str] = []
        intento_stato = stato_row is not None
        n_stati_parte = 0
        lista_citta = False
        for parte in restanti:
            if codice is None:
                # «Città XX» senza virgola dentro un testo piu' lungo (G1):
                # «Charlotte NC - 214 North Tryon Street».
                pc = self._parse_citta_codice(parte)
                if pc is not None and (paese_row is None
                                       or pc[0]["country"] == paese_row["country"]):
                    paese_row, stato_row, citta_row, _ev_pc = pc
                    codice = paese_row["country"]
                    intento_stato = True
                    continue
                stati_p = self._stati(_PREFISSO.sub("", parte), None)
                if len({s["country"] for s in stati_p}) > 1:
                    # Nome-regione ambiguo fra paesi («Maryland» US/Liberia):
                    # mai prova di città — la cittadina omonima straniera non
                    # deve rubare il verdetto (campione 3, 15/12).
                    intento_stato = True
                    continue
                # Segmento multi-parola «Citta NomeStato» senza paese noto:
                # «Bellmawr New Jersey, Philadelphia Pennsylvania» -> US New
                # Jersey + Bellmawr (D4, campione 4). Vale solo con prova
                # completa: il resto e' una citta' DENTRO quello stato. Cosi'
                # «Mexico City» resta citta' (resto «City» non e' in MX) e
                # «West Midlands» non diventa la Midlands Province dello ZW.
                if len(parte.split()) > 1:
                    stato_x, resto_x = self._stacca(parte, self._stato)
                    if (stato_x is not None and resto_x.strip()
                            and self._citta(resto_x, stato_x["country"], stato_x)
                            is not None):
                        stato_row = stato_x
                        codice = stato_x["country"]
                        paese_row = self._paese(codice)
                        intento_stato = True
                        candidati_citta.append(resto_x)
                        continue
                candidati_citta.append(parte)
                continue
            if stato_row is None:
                if _CODICE_BREVE.fullmatch(parte):
                    # La sigla non deve essere ambigua fra paesi: «Borroloola,
                    # NT» vincolato al paese storico PA non attacca il «NT» di
                    # Panama quando NT e' anche l'Australia (A2/D4).
                    subs_w = self._suddivisioni_da_codice(parte)
                    if all(s["country"] == codice for s in subs_w):
                        stato_row = self._stato(parte, codice)
                        if stato_row is None:
                            subs = [s for s in subs_w if s["country"] == codice]
                            if len(subs) == 1:
                                stato_row = subs[0]
                else:
                    stato_row = self._stato(parte, codice)
                if stato_row is None and len(parte.split()) > 1:
                    stato_row, resto = self._stacca(
                        parte, lambda t, cc=codice: self._stato(t, cc))
                    if stato_row is not None and resto:
                        candidati_citta.append(resto)
                    if stato_row is not None:
                        intento_stato = True
                        continue
                if stato_row is not None:
                    codice = stato_row["country"]
                    paese_row = self._paese(codice)
                    intento_stato = True
                    continue
            stati_parte = self._stati(_PREFISSO.sub("", parte), codice)
            if stati_parte:
                intento_stato = True
                paesi_stato = {s["country"] for s in stati_parte}
                if len(paesi_stato) > 1 and codice is None:
                    # Nome-regione ambiguo fra paesi («Maryland» = US e Liberia
                    # LR): non e' prova di città — la cittadina omonima
                    # straniera («Maryland» AU) non deve rubare il verdetto
                    # (campione 3, 15/12). Senza città che confermi: non
                    # risolto, il paese storico resta.
                    continue
                if codice is not None and paesi_stato == {codice}:
                    n_stati_parte += 1
            candidati_citta.append(parte)
        if citta_row is None and (not intento_stato or city or candidati_citta):
            for cand in ([city] if city else []) + candidati_citta:
                pulito = _PREFISSO.sub("", cand).strip()
                if not pulito:
                    continue
                if _CODICE_BREVE.fullmatch(pulito) and (
                        pulito == pulito.upper()
                        or self._paese(pulito) is not None
                        or self._paese(pulito.upper()) is not None
                        or self._suddivisioni_da_codice(pulito.upper())):
                    # Sigla isolata: MAI una città. Nello snapshot esistono
                    # micro-località omonime delle sigle («Uk» RU, «Us» FR,
                    # «Za» CI, «Pa» BF): con l'hint city stale della riga
                    # («Us») o la coda «UK» rubavano il verdetto (bug trovato
                    # sul campione 3, 15/12). Il test paese e' case-insensitive
                    # (_paese('Us') e' None perche' richiede maiuscolo: il
                    # francese «Us» resta fuori). Città vere a 2-3 lettere non
                    # sigla («Io», «Ax»...) ammesse.
                    continue
                if self._paese(pulito) is not None:
                    # Un token che e' il nome di un PAESE non si passa mai al
                    # lookup citta': «Remote - Australia: Select locations»
                    # trovava la micro-localita' «Australia» a Cuba (A3).
                    continue
                trovata = self._citta(pulito, codice, stato_row)
                if trovata is None:
                    continue
                if citta_row is not None and citta_row["geonameid"] != trovata["geonameid"]:
                    if citta_row["country"] == trovata["country"]:
                        # Elenco di 2+ citta' dello stesso paese: non e' un
                        # conflitto — paese si', citta' vuota (C, campione 4:
                        # «Leipzig, Chemnitz, Dresden, Halle» DE).
                        lista_citta = True
                        break
                    return self._unresolved(remote_scope), "non_risolto"
                citta_row = trovata
        if lista_citta:
            citta_row = None
        if (stato_row is not None and citta_row is None and n_stati_parte >= 2):
            # Elenco di piu' stati dello stesso paese («California, New
            # Mexico, Florida, Massachusetts»): paese si', regione vuota.
            stato_row = None
            paese_row = self._paese(codice)
        scope = remote_scope
        if citta_row is not None:
            if scope == "unknown":
                scope = "city"
            return self._city_result(citta_row, stato_row, scope), evidenza_ini or "citta"
        if stato_row is not None:
            if scope == "unknown":
                scope = "state"
            return self._state_result(stato_row, scope), evidenza_ini or "suddivisione"
        if paese_row is not None:
            if scope == "unknown":
                scope = "country"
            return self._country_result(paese_row, scope), evidenza_ini or "paese_esplicito"
        # «Northwest, AL and Northeast, MS»: nessun paese e nessuna città, ma
        # 2+ sigle di suddivisione il cui unico paese comune è uno solo. Con
        # UNA sola sigla non vale: «National, ZA» darebbe Zacatecas MX (giro 3).
        insiemi: list[set[str]] = []
        viste: set[str] = set()
        for cand in candidati_citta:
            for w in cand.split():
                # Solo sigle MAIUSCOLE: «de»/«la» degli indirizzi spagnoli/
                # italiani («Carrer de la Llacuna») sono anche i codici
                # admin1 di Delaware/Louisiana e fabricavano gli US di
                # default (classe 2, giro 4b).
                if _CODICE_BREVE.fullmatch(w) and w == w.upper() and w not in viste:
                    viste.add(w)
                    # Solo admin1 «nativi» GeoNames (non la mappa ISO 3166-2):
                    # «AL» e' nativo Alabama US e Aileu TL ma non Alessandria IT.
                    cc_w = {r[0] for r in self._connection().execute(
                        "SELECT DISTINCT country FROM luoghi "
                        "WHERE tipo='admin1' AND admin1=?", (w.upper(),))}
                    if cc_w:
                        insiemi.append(cc_w)
        if len(insiemi) >= 2:
            comuni = set.intersection(*insiemi)
            if len(comuni) == 1:
                paese_row = self._paese(comuni.pop())
                if scope == "unknown":
                    scope = "country"
                return self._country_result(paese_row, scope), "paese_esplicito"
        return self._unresolved(scope), "non_risolto"

    def _singolo(self, parte: str, remote_scope: str | None,
                 parentesi: set[str] | None = None) -> tuple[GeoResult, str]:
        chiave_p = _chiave(parte)
        # Micro-territori (G1/D4.2): il nome breve da solo («Norfolk»,
        # «Jersey», «Guernsey») non assegna il paese-territorio, in nessuna
        # via: non risolito (serve il nome canonico completo o altra prova).
        if chiave_p in _MICRO_NOMI_BREVI:
            return self._unresolved(remote_scope), "non_risolto"
        paese = self._paese(parte)
        if parentesi is not None and chiave_p in parentesi \
                and self._suddivisioni_da_codice(parte):
            # Sigla fra parentesi che e' anche una sigla di suddivisione
            # (provincia/cantone/Land): mai un paese ISO — «(BS)» dopo un
            # comune non e' mai il Bahamas (A1). Un codice da paese puro
            # («(US)» in «Remote (US)», dove non e' una sigla di provincia)
            # resta una menzione di paese.
            paese = None
        if paese is not None:
            return self._finisci(paese, None, None, [], None, remote_scope)
        citta_row = self._citta(parte, None, None)
        righe_citta = self._citta_righe(parte, None, None)
        paesi_citta = {r["country"] for r in righe_citta}
        stato = self._stato(parte)
        if chiave_p in _NOMI_REGIONE_EXTRA:
            return self._finisci(self._paese(_NOMI_REGIONE_EXTRA[chiave_p]), None,
                                 None, [], None, remote_scope)
        if stato is not None and stato["nome_chiave"] == chiave_p:
            # Nome canonico esatto di una regione («Ontario», «New Mexico»,
            # «Puebla»): vince sulle cittadine omonime estere; se invece le
            # citta' omonime spaziano su piu' paesi («Manchester», «Durango»)
            # resta ambiguo e non ricade sull'admin1.
            if len(paesi_citta) > 1:
                return self._unresolved(remote_scope), "non_risolto"
            citta_nel_paese = citta_row if paesi_citta == {stato["country"]} else None
            return self._finisci(self._paese(stato["country"]), stato, citta_nel_paese, [],
                                 None, remote_scope)
        if len(paesi_citta) > 1:
            return self._unresolved(remote_scope), "non_risolto"
        if citta_row is not None:
            return self._finisci(self._paese(citta_row["country"]), None, citta_row, [],
                                 None, remote_scope)
        if paesi_citta:
            # Un solo paese ma pari popolazione (pareggio in _citta): la piu'
            # grande deterministica va bene («Alba» IT non «Alba County» RO).
            return self._finisci(self._paese(righe_citta[0]["country"]), None,
                                 righe_citta[0], [], None, remote_scope)
        if stato is not None:
            return self._finisci(self._paese(stato["country"]), stato, None, [],
                                 None, remote_scope)
        # «Città XX» senza virgola (G1): prima la suddivisione, poi il paese.
        pc = self._parse_citta_codice(parte)
        if pc is not None:
            return self._finisci(pc[0], pc[1], pc[2], [], None, remote_scope,
                                 evidenza_ini=pc[3])
        # Boomerang simmetrico (G1-b): «AI Anguilla», «AT Austria», «AZ
        # Azerbaijan»: se una parola è un nome di paese, la sigla omonima non
        # risale MAI a una suddivisione di un altro paese.
        parole = parte.split()
        if len(parole) >= 2:
            for w in parole:
                pw = self._paese(w)
                if pw is None:
                    continue
                resto = " ".join(p for p in parole if p != w)
                if not resto or _chiave(resto) == _chiave(pw["nome"]) \
                        or resto.strip().upper() == pw["country"]:
                    return self._finisci(pw, None, None, [], None, remote_scope)
        # Sigla-prima «XX Citta'» senza trattino («NE Omaha», «AZ Phoenix»):
        # se XX e' uno stato USA e la citta' esiste in quello stato, vale
        # quello (D4, campione 4). «AZ Phoenix» gia' risolve via _stato
        # unico; questa regola copre le sigle ambigue fra piu' paesi (NE =
        # Nebraska US + Neuchatel CH).
        m = re.match(r"^([A-Z]{2})\s+(\D.+)$", parte)
        if m:
            subs_us = self._suddivisioni_da_codice(m.group(1), "US")
            if len(subs_us) == 1:
                citta_us = self._citta(m.group(2), "US", subs_us[0])
                if citta_us is not None:
                    return self._finisci(self._paese("US"), subs_us[0],
                                         citta_us, [], None, remote_scope)
        paese, resto = self._stacca(parte, self._paese, valida_resto=self._resto_valido)
        if paese is not None:
            return self._finisci(paese, None, None, [resto] if resto else [], None, remote_scope)
        stato, resto = self._stacca(parte, self._stato)
        if stato is not None and not self._resto_via_like(resto):
            return self._finisci(self._paese(stato["country"]), stato, None,
                                 [resto] if resto else [], None, remote_scope)
        return self._unresolved(remote_scope), "non_risolto"

    @staticmethod
    def _resto_via_like(resto: str) -> bool:
        """Il resto dopo aver staccato uno stato sembra un indirizzo (cifre o
        indicatori di via): «CHIN SWEE ROAD» non e' Chin State MM — uno stato
        staccato da una via e' un falso positivo (giro 4b)."""
        parole = (resto or "").split()
        return any(any(ch.isdigit() for ch in p) or p.casefold() in _VIA_INDICATORI
                   for p in parole)

    def _token_spiegato(self, token: str) -> bool:
        """Un token che accompagna la citta' candidata e' «spiegato» (rumore
        d'indirizzo/qualificatore, non un secondo toponimo) quando porta
        cifre (civici/CAP), indicatori di via, sigle di stato/provincia,
        nomi di paese o direzioni/qualificatori (North, Downtown, …)."""
        for p in token.split():
            pl = p.casefold()
            if any(ch.isdigit() for ch in p):
                return True
            if (pl in _VIA_INDICATORI or pl in _RUMORE_STATO
                    or pl in _PAROLE_NO_STATO or pl in _QUALIFICATORI):
                return True
            if len(p) <= 3 and p.isalpha() \
                    and (p.isupper() or self._suddivisioni_da_codice(p.upper())):
                # 2-3 lettere maiuscole = forma di codice ISO/ISO3: «HUN»,
                # «FRA», «IND» nei prefissi «XXX - Citta'» non sono peer
                # (l'iso3 alpha non risolve qui: lo snapshot ha iso3 numerico).
                return True
            if self._paese(p) is not None or pl in _SPECIALI_PAESI:
                return True
        return False

    def _spiegato_in(self, seg: str, cc: str) -> bool:
        """Il segmento e' una citta', una regione o una sigla di regione del
        paese ``cc``."""
        if _CODICE_BREVE.fullmatch(seg):
            return bool(self._suddivisioni_da_codice(seg, cc))
        return (self._citta(seg, cc, None) is not None
                or self._stato(seg, cc) is not None)

    def _paese_esplicito_coerente(self, sinistra: list[str], prec: str | None,
                                  paese, subs, token: str = ""):
        """Paese ISO della sigla in coda se la parte sinistra lo conferma
        (almeno un segmento non sigla dentro quel paese) e la testa non e'
        una citta' di una suddivisione con quella sigla."""
        if paese is None or not sinistra:
            return None
        cc = paese["country"]
        if cc != (token or "").strip().upper():
            # Solo il codice ISO proprio, non alias («UK»): fail-closed.
            return None
        if prec is not None and any(
                s["country"] != cc and self._citta(prec, s["country"], s) is not None
                for s in subs):
            return None
        nomi = [s for s in sinistra if not _CODICE_BREVE.fullmatch(s)]
        if not nomi or not any(self._spiegato_in(s, cc) for s in nomi):
            return None
        return paese

    def _stato_poi_citta(self, regione: str, citta: str):
        """(paese, regione, citta') se ``citta`` e' una citta' della regione
        ``regione`` (nome o sigla) in un solo paese, altrimenti None."""
        if not regione or not citta or _CODICE_BREVE.fullmatch(citta):
            return None
        if self._paese(citta) is not None:
            return None  # «IN, Lebanon»: il nome in coda e' un paese
        if _CODICE_BREVE.fullmatch(regione) and not regione.isupper():
            return None  # solo sigle in maiuscolo
        if _CODICE_BREVE.fullmatch(regione):
            stati = self._suddivisioni_da_codice(regione)
        else:
            stati = self._stati(regione)
        trovati = []
        for st in stati or []:
            riga = self._citta(citta, st["country"], st)
            if riga is not None:
                trovati.append((st, riga))
        if not trovati or len({st["country"] for st, _ in trovati}) != 1:
            return None
        st, riga = trovati[0]
        return self._paese(st["country"]), st, riga

    def _multi(self, segs: list[str], paese_row: sqlite3.Row | None,
               stato_row: sqlite3.Row | None, city: str | None,
               remote_scope: str | None,
               parentesi: set[str] | None = None,
               testo: str | None = None,
               export: bool = False) -> tuple[GeoResult, str]:
        restanti = list(segs)
        citta_row = None
        stato_esplicito = False
        if paese_row is None:
            for i in range(len(segs) - 1, 0, -1):
                token = segs[i]
                j, prec = self._precedente(segs, i)
                if _CODICE_BREVE.fullmatch(token):
                    subs = self._suddivisioni_da_codice(token)
                    paese = self._paese(token)
                    esplicito = (self._paese_esplicito_coerente(
                        segs[:i], prec, paese, subs, token) if export else None)
                    if esplicito is not None:
                        # Se la lettura normale arriva gia' allo stesso paese
                        # (con la sua citta': «Oslo, NO») vale quella.
                        solito = self._valuta_coda(prec, token, parentesi=parentesi)
                        if solito is not None and solito[0] is not None \
                                and solito[0]["country"] == esplicito["country"]:
                            esplicito = None
                    if esplicito is not None:
                        # Sigla ISO in coda (anche fra parentesi) e testo a
                        # sinistra che sta in quel paese: vince il paese
                        # esplicito, regione/citta' si cercano dentro di esso
                        # («Jena, Thüringen, DE», «München (DE)», «…, SP,
                        # BR»). Non vale se la testa e' una citta' della
                        # suddivisione con quella sigla («Dover, DE»).
                        paese_row = esplicito
                        restanti = segs[:i]
                        break
                    if parentesi and _chiave(token) in parentesi:
                        # Sigla fra parentesi: mai un paese ISO (A1).
                        paese = None
                    if paese is not None and not subs:
                        paese_row = paese
                        restanti = segs[:i]
                        break
                    esito = self._valuta_coda(prec, token, parentesi=parentesi)
                    if esito is not None:
                        paese_row, stato_row, citta_row, _ = esito
                        stato_esplicito = stato_row is not None
                        restanti = segs[:j] if citta_row is not None else segs[:i]
                        break
                else:
                    invertito = (self._stato_poi_citta(segs[i - 1], token)
                                 if export else None)
                    if invertito is not None and i >= 2 and self._citta(
                            segs[i - 2], invertito[1]["country"], invertito[1]) is not None:
                        # «Chicago, IL - Oak Park», «Encinitas, CA: El Camino
                        # Real»: c'e' gia' la coppia (citta', regione) a
                        # sinistra; il nome dopo e' un quartiere o una via.
                        invertito = None
                    if invertito is not None:
                        # Ordine regione, citta' («CA, Madera», «Oregon,
                        # Portland», «US - CO - Pueblo»): la citta' sta dentro
                        # la regione appena a sinistra, in un solo paese.
                        paese_row, stato_row, citta_row = invertito
                        stato_esplicito = True
                        restanti = segs[:i - 1]
                        break
                    paese = self._paese(token)
                    stati = self._stati(token)
                    if _chiave(token) in _CONTEE_GB and prec is not None:
                        # Contea inglese non in GeoNames admin1: con la citta'
                        # che esiste in GB e' prova di GB («Norwich, Norfolk»,
                        # «Great Yarmouth, Norfolk», «HMP Norwich, Norfolk
                        # NR1 4LU» — la citta' puo' stare in un testo piu'
                        # lungo, D4 campione 4).
                        citta_contea, _resto = self._stacca(
                            prec, lambda t: self._citta(t, "GB", None))
                        if citta_contea is not None:
                            paese_row = self._paese("GB")
                            citta_row = citta_contea
                            restanti = segs[:j]
                            break
                    if paese is not None and not stati:
                        paese_row = paese
                        restanti = segs[:i]
                        break
                    if stati and prec is not None and (paese is not None or len(stati) > 1):
                        esito = self._valuta_coda_nome(prec, paese, stati)
                        if esito is not None:
                            paese_row, stato_row, citta_row, _ = esito
                            stato_esplicito = stato_row is not None
                            restanti = segs[:j]
                            break
                    if paese is None and len(stati) == 1:
                        st = stati[0]
                        if (prec is not None and stato_row is None
                                and testo
                                and re.search(r"(?:\s[-–—]|[–—]\s|/)", testo)
                                and self._citta(prec, st["country"], st) is None
                                and any(self._citta_righe(s, None, None)
                                        and all(r["country"] != st["country"]
                                                for r in self._citta_righe(s, None, None))
                                        and not (_CODICE_BREVE.fullmatch(s) and s.isupper())
                                        for s in segs[:i])):
                            # Classe 5 (giro 4b): in una lista di 3+ token con
                            # «/» o «-», un admin1 finale non sposta il paese
                            # quando i token precedenti hanno candidati citta'
                            # in ALTRI paesi («Chaguanas/ Caroni/ Freeport»:
                            # Freeport e' admin1 delle BS, ma la lista e'
                            # mista -> non risolto, mai il paese dell'ultimo
                            # token). Committato solo se il predecessore e'
                            # una citta' di QUEL territorio.
                            continue
                        paese_row = self._paese(st["country"])
                        stato_row = st
                        stato_esplicito = True
                        restanti = segs[:i]
                        if prec is not None:
                            # Solo città davvero in quella suddivisione: niente
                            # omonime di altri stati accoppiate (D3/boomerang).
                            citta_row = self._citta(prec, st["country"], st)
                            if citta_row is not None:
                                restanti = segs[:j]
                        break
                    if i == len(segs) - 1:
                        staccato, resto = self._stacca(
                            token, self._paese, valida_resto=self._resto_valido)
                        if staccato is not None:
                            paese_row = staccato
                            restanti = segs[:i] + ([resto] if resto else [])
                            break
        if paese_row is not None and citta_row is None:
            cc = paese_row["country"]
            while restanti and self._paese(restanti[-1]) is not None \
                    and self._paese(restanti[-1])["country"] == cc \
                    and not self._suddivisioni_da_codice(restanti[-1], cc):
                restanti = restanti[:-1]
            if stato_row is None and len(restanti) >= 2:
                token = restanti[-1]
                j, prec = self._precedente(restanti, len(restanti) - 1)
                if _CODICE_BREVE.fullmatch(token):
                    esito = self._valuta_coda(prec, token, country=cc,
                                              parentesi=parentesi)
                    if esito is not None:
                        _, stato_row, citta_row, _ = esito
                        stato_esplicito = stato_row is not None
                        restanti = restanti[:j] if citta_row is not None else restanti[:-1]
                else:
                    stati = [s for s in self._stati(token, cc)]
                    if len(stati) == 1:
                        stato_row = stati[0]
                        stato_esplicito = True
                        if prec is not None:
                            citta_row = self._citta(prec, cc, stato_row)
                            if citta_row is not None:
                                restanti = restanti[:j]
                            else:
                                restanti = restanti[:-1]
        if (paese_row is None and stato_row is None and citta_row is None
                and len(segs) == 2 and _chiave(segs[1]) == "baden"):
            # Coda «Baden» dopo un comune del Baden-Wurttemberg: regione
            # storica tedesca («Walldorf, Baden», «Weingarten (Baden)»), non
            # la cittadina Baden AT/CH. «Baden, Austria» / «Baden, AG» hanno
            # la coda sul paese/cantone e non passano di qui.
            bw = self._stato("Baden-Wurttemberg", "DE")
            citta_bw = self._citta(segs[0], "DE", bw) if bw is not None else None
            if citta_bw is not None:
                return self._finisci(self._paese("DE"), bw, citta_bw, [], city,
                                     remote_scope, stato_esplicito=True)
        if (paese_row is None and stato_row is None and citta_row is None
                and len(segs) >= 2):
            # Classi 4-5 (giro 4b): i token dei segmenti liberi portano
            # «rivendicazioni» (paesi dove esiste una citta' con quel nome).
            rivendicazioni = {s: {r["country"] for r in self._citta_righe(s, None, None)}
                              for s in segs
                              if not (_CODICE_BREVE.fullmatch(s) and s.isupper())}
            rivendicazioni = {s: cc for s, cc in rivendicazioni.items() if cc}
            if len(rivendicazioni) > 1:
                # Lista con candidati in paesi diversi: non risolto — mai
                # il paese dell'ultimo token. Eccezione gerarchica: un token
                # che e' anche ADMIN1 del paese del candidato principale
                # («Montego Bay, St. James»: St. James e' parrocchia JM) e'
                # un qualificatore, non un peer — la coppia vale.
                comuni = set.intersection(*rivendicazioni.values())
                if not comuni:
                    xs = next(iter(rivendicazioni.values()))
                    compatibile = all(
                        (cc & xs)
                        or any(s["country"] in xs for s in self._stati(tok, None))
                        for tok, cc in rivendicazioni.items())
                    if not compatibile:
                        return self._unresolved(remote_scope), "non_risolto"
            elif (len(rivendicazioni) == 1 and testo
                    and re.search(r"(?:\s[-–—]|[–—]\s|/)", testo)):
                # Un SOLO token con candidati e compagni a pari livello non
                # spiegati: «Lavaux - Oron» non e' Oron NG (la citta'
                # dominante di un solo token non vince quando l'altro token
                # non esiste in quel paese). Korinthos, … resta GR: testo
                # con sole virgole = gerarchia (citta', regione, paese).
                # Il separatore deve avere uno spazio accanto: il «-» di
                # «Mercedes-Benz» non e' un separatore di peer.
                unico = next(iter(rivendicazioni))
                if any(s != unico and not self._token_spiegato(s) for s in segs):
                    return self._unresolved(remote_scope), "non_risolto"
        if (paese_row is None and stato_row is None and citta_row is None
                and testo and any(ch.isdigit() for ch in testo)
                and self._sembra_indirizzo(testo, segs)):
            # Classe 2 (giro 4b): indirizzo con citta' finale esplicita —
            # «Carrer de la Llacuna 161, 08018 Barcelona»: il CAP e' gia'
            # stato tolto dai segmenti, l'ultimo segmento con candidati e'
            # la citta' dell'indirizzo (la piu' popolosa: geografia legacy).
            # Servono cifre nel testo: «North Hollywood: Laurel Canyon
            # Blvd/Sylva» non e' un indirizzo, e' area+via.
            for seg in reversed(segs):
                # segmento-sigla («IL») mai una citta': esiste «Il» KE
                if _CODICE_BREVE.fullmatch(seg) and seg == seg.upper():
                    continue
                righe = self._citta_righe(seg, None, None)
                if righe:
                    citta_row = righe[0]
                    break
        return self._finisci(paese_row, stato_row, citta_row, restanti, city,
                             remote_scope, stato_esplicito=stato_esplicito)

    def _valuta_coda_nome(self, precedente: str, paese: sqlite3.Row | None,
                          stati: list[sqlite3.Row]):
        opzioni = []
        for s in stati:
            citta_row = self._citta(precedente, s["country"], s)
            if citta_row is not None:
                opzioni.append((citta_row["popolazione"], s["country"], s, citta_row, "suddivisione"))
        if paese is not None:
            citta_paese = self._citta(precedente, paese["country"], None)
            if citta_paese is not None:
                opzioni.append((citta_paese["popolazione"], paese["country"], None, citta_paese,
                                "paese_esplicito"))
        if not opzioni:
            return None
        opzioni.sort(key=lambda x: -x[0])
        if len(opzioni) > 1 and opzioni[0][0] == opzioni[1][0] and opzioni[0][1] != opzioni[1][1]:
            return None
        _, _, st, citta_row, ev = opzioni[0]
        return self._paese(citta_row["country"]), st, citta_row, ev

    def country(self, nome: str | None) -> GeoResult | None:
        try:
            row = self._paese(nome, strutturato=True)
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

    def _base_sede(self, testo: str) -> GeoResult | None:
        esito, _ = self.resolve_con_evidenza(testo)
        return esito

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
            esiti = [self._base_sede(x) for x in sedi]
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

    def _evidenza_base(self, location: str | None = None, *, country: str | None = None,
                             state: str | None = None, city: str | None = None,
                             country_dichiarato: bool = False,
                             state_dichiarato: bool = False,
                             export: bool = False) -> tuple[GeoResult | None, str]:
        if not any(v and str(v).strip() for v in (location, country, state, city)):
            return None, "non_risolto"
        testo = html.unescape(str(location or ""))
        remote = bool(_REMOTE.search(testo))
        worldwide = bool(_WORLDWIDE.search(testo))
        testo = _REMOTE.sub(" ", testo)
        # Parentesi che contengono separatori di sedi: sono elenco di quartieri
        # («Vancouver (NE Downtown / Harbour Centre / …), Canada»), non sedi
        # multiple — tolte prima dello split per non trattarle come « / » (A6).
        testo = re.sub(r"\([^()]*[/|;][^()]*\)", " ", testo)
        remote_scope = "worldwide" if worldwide else ("unknown" if remote else None)
        try:
            paese_row = self._paese(country, strutturato=True) if country else None
            if country and paese_row is None:
                return self._unresolved(remote_scope), "non_risolto"
            codice = paese_row["country"] if paese_row is not None else None
            stato_row = self._stato(state, codice) if state else None
            if state and stato_row is None and codice:
                subs_stato = self._suddivisioni_da_codice(state, codice)
                if len(subs_stato) == 1:
                    stato_row = subs_stato[0]
            if state and stato_row is None and country and country_dichiarato and state_dichiarato:
                # Se la localita' conferma il paese dichiarato («Uxbridge» + GB),
                # una regione non in GeoNames («South East») si ignora: non deve
                # trascinare l'offerta in BW.SE «South-East». Conflitto vero solo
                # se la localita' non conferma il paese (es. «Colombia» + CU +
                # «Huila Department»).
                segs_loc = self._segmenti(testo)
                p_loc = self._paese(segs_loc[0]) if segs_loc else None
                c_loc = self._citta(segs_loc[0], codice, None) if segs_loc else None
                loc_conferma = ((c_loc is not None and p_loc is None)
                                or (p_loc is not None and p_loc["country"] == codice))
                if not loc_conferma:
                    stati = self._stati(state)
                    if stati and all(s["country"] != codice for s in stati):
                        return self._unresolved(remote_scope), "non_risolto"
            if state and stato_row is None and not country:
                stati = self._stati(state)
                if len({s["country"] for s in stati}) == 1:
                    stato_row = stati[0]
                else:
                    return self._unresolved(remote_scope), "non_risolto"
            if stato_row is not None:
                if codice and stato_row["country"] != codice:
                    return self._unresolved(remote_scope), "non_risolto"
                codice = stato_row["country"]
                paese_row = self._paese(codice)
            alternative = [a.strip() for a in re.split(
                r"\s*;\s*|\s*\|\s*|\s+/\s+", testo) if a.strip()] or [""]
            if len(alternative) > 1:
                risolte = []
                primo_esito = None
                for alt in alternative:
                    res, ev = self.resolve_con_evidenza(
                        alt, country=country, state=state, city=city,
                        country_dichiarato=country_dichiarato,
                        state_dichiarato=state_dichiarato, export=export)
                    if primo_esito is None and res is not None:
                        primo_esito = (res, ev)
                    if res is not None and res.status == "resolved":
                        risolte.append((res, ev))
                if not risolte:
                    return primo_esito or (self._unresolved(remote_scope), "non_risolto")
                if country_dichiarato and paese_row is not None:
                    nel_paese = [x for x in risolte if x[0].country == paese_row["country"]]
                    if nel_paese:
                        return nel_paese[0]
                    # Le alternative risolvono tutte altrove: se in un solo
                    # paese e' il D1 (conflitto feed, la localita' resta e si
                    # conta), se in piu' paesi e' multi-paese. Il feed non
                    # vince MAI di default («Noida, New Delhi / NCR» con feed
                    # US resta conflitto IN, campione 4).
                    unica_cc = {x[0].country for x in risolte}
                    if len(unica_cc) == 1:
                        res0, ev0 = risolte[0]
                        return replace(res0, conflitto=True), ev0
                    return replace(self._unresolved(remote_scope),
                                   motivo_salto="multi_paese"), "multi_paese"
                if len({x[0].country for x in risolte}) > 1:
                    return replace(self._unresolved(remote_scope),
                                   motivo_salto="multi_paese"), "multi_paese"
                return risolte[0]
            segmenti, parentesi = self._segmenti_info(testo)
            if not segmenti:
                if (paese_row is not None and not country_dichiarato and testo.strip()
                        and _PLACEHOLDER.fullmatch(testo.strip())):
                    return self._unresolved(remote_scope), "non_risolto"
                if paese_row is not None and (not testo.strip() or _PLACEHOLDER.fullmatch(testo.strip())
                                              or _REMOTE.fullmatch(str(location or "").strip())):
                    return self._finisci(paese_row, stato_row, None, [], city, remote_scope)
                if country_dichiarato and paese_row is not None:
                    return self._finisci(paese_row, stato_row, None, [], None, remote_scope)
                return self._unresolved(remote_scope), "non_risolto"
            if len(segmenti) == 1 and paese_row is None and stato_row is None and not city:
                ats = self._prefissi_ats(testo.strip())
                if ats is not None:
                    r, _e = self._finisci(ats[0], ats[1], ats[2], [], city,
                                          remote_scope, stato_esplicito=True)
                    return r, "prefisso_ats"
                # CAP in testa al segmento singolo («10117 Berlin»): il CAP
                # non e' mai prova di paese, ma la citta' che segue risolve
                # con la soglia di dominanza come in un indirizzo (classe 2).
                m_cap = re.match(
                    r"^\s*(?:\d{3,10}(?:-\d{3,4})?|"
                    r"[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z][A-Z\d])\s+(.+?)\s*$", testo)
                if m_cap:
                    cap_citta = m_cap.group(1)
                    univoca = None
                    if not (_CODICE_BREVE.fullmatch(cap_citta)
                            and cap_citta == cap_citta.upper()):
                        univoca, _motivo_u = self._citta_univoca(cap_citta)
                        if univoca is None and self._sembra_indirizzo(testo, segmenti):
                            righe = self._citta_righe(cap_citta, None, None)
                            if righe:
                                univoca = righe[0]
                    if univoca is not None:
                        r, _e = self._finisci(self._paese(univoca["country"]),
                                              None, univoca, [], city,
                                              remote_scope)
                        return r, "citta"
                return self._singolo(segmenti[0], remote_scope, parentesi)
            # Prefissi ATS gerarchici anche a piu' segmenti («Canada-British
            # Columbia», «86 - Migne Auxances»), prima delle altre regole e
            # senza paese dichiarato.
            if paese_row is None and stato_row is None:
                ats = self._prefissi_ats(testo.strip())
                if ats is not None:
                    r, _e = self._finisci(ats[0], ats[1], ats[2], [], city,
                                          remote_scope, stato_esplicito=True)
                    return r, "prefisso_ats"
            # Multi-paese (D2/G1): 2+ paesi distinti nella stessa stringa ->
            # non collassare sull'ultimo token. Vale anche per sedi multiple
            # con separatori «;» «|» « / » (lo split in alternative avviene
            # prima: se le alternative risolvono in paesi diversi -> qui).
            if len(self._paesi_menzionati(segmenti, export=export)) >= 2:
                return replace(self._unresolved(remote_scope),
                               motivo_salto="multi_paese"), "multi_paese"
            if country_dichiarato and paese_row is not None:
                esito, evidenza, salto = self._concilia_feed(
                    paese_row, stato_row, segmenti, testo, city, remote_scope)
                if esito is not None and salto:
                    esito = replace(esito, motivo_salto=salto)
                return esito, evidenza
            esito, evidenza = self._multi(segmenti, paese_row, stato_row, city,
                                          remote_scope, parentesi, testo=testo,
                                          export=export)
            if evidenza == "citta":
                evidenza = "suddivisione" if stato_row is not None or len(segmenti) > 1 else "citta"
            return esito, evidenza
        except sqlite3.ProgrammingError:
            self._errori += 1
            self._errore_programmazione()
            return self._unresolved(remote_scope), "non_risolto"
        except (OSError, sqlite3.Error):
            self._errori += 1
            return self._unresolved(remote_scope), "non_risolto"

    def resolve_con_evidenza(self, location: str | None = None, *, country: str | None = None,
                             state: str | None = None, city: str | None = None,
                             country_dichiarato: bool = False,
                             state_dichiarato: bool = False,
                             export: bool = False) -> tuple[GeoResult | None, str]:
        """`export=True` accende le regole in piu' del solo percorso export
        (paese esplicito in coda, ordine regione-citta', menzioni spurie);
        i crawler restano sul lettore del ramo dei paesi."""
        chiave = (location, country, state, city, country_dichiarato, state_dichiarato,
                  export)
        with self._lock:
            if chiave in self._cache:
                return self._cache[chiave]
            errori = self._errori
            esito = self._evidenza_base(
                location, country=country, state=state, city=city,
                country_dichiarato=country_dichiarato, state_dichiarato=state_dichiarato,
                export=export)
            if self._errori == errori:  # mai in cache un esito dopo un errore di lettura
                if CACHE_MAX <= 0:
                    self._cache.clear()
                else:
                    if len(self._cache) >= CACHE_MAX:
                        self._cache.clear()
                    self._cache[chiave] = esito
            return esito

    def resolve(self, location: str | None = None, *, country: str | None = None,
                state: str | None = None, city: str | None = None,
                country_dichiarato: bool = False,
                state_dichiarato: bool = False,
                paese_fonte: str | None = None,
                export: bool = False) -> GeoResult | None:
        """`paese_fonte`: paese dichiarato dalla fonte, solo come prova; se e'
        valido e non USA la correzione USA (stato + CAP) non si applica."""
        esito, _ = self.resolve_con_evidenza(
            location, country=country, state=state, city=city,
            country_dichiarato=country_dichiarato,
            state_dichiarato=state_dichiarato, export=export)
        if location and not (country or state):
            with self._lock:
                try:
                    fonte = self._paese(paese_fonte) if paese_fonte else None
                    if fonte is not None and fonte["country"] != "US":
                        return esito
                    corretto = self._correzione_us(_REMOTE.sub(" ", str(location)), esito)
                except sqlite3.ProgrammingError:
                    self._errori += 1
                    self._errore_programmazione()
                    corretto = None
                except (OSError, sqlite3.Error):
                    self._errori += 1
                    corretto = None
            if corretto is not None:
                return corretto
        return esito

    risolvi = resolve


def _sotto_lock(f):
    @functools.wraps(f)
    def interno(self, *a, **k):
        with self._lock:
            return f(self, *a, **k)
    return interno


# Ogni metodo (non statico) che puo' toccare sqlite o le cache passa dal lucchetto.
# RLock: le chiamate annidate fra metodi non si bloccano. Resta fuori solo cio' che
# non tocca stato condiviso (_unresolved, _country_result, ... sono statici o puri).
_ESCLUSI_DAL_LOCK = frozenset({"__init__", "__enter__", "__exit__", "close",
                               "_errore_programmazione", "_unresolved"})
for _nome, _f in list(vars(GeoNamesResolver).items()):
    if (callable(_f) and not isinstance(_f, (staticmethod, classmethod, property))
            and not (_nome.startswith("__") and _nome.endswith("__"))
            and _nome not in _ESCLUSI_DAL_LOCK and _nome != "risolvi"):
        setattr(GeoNamesResolver, _nome, _sotto_lock(_f))
GeoNamesResolver.risolvi = GeoNamesResolver.resolve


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
            country_dichiarato: bool = False,
            state_dichiarato: bool = False,
            paese_fonte: str | None = None,
            export: bool = False) -> GeoResult | None:
    resolver = resolver_globale()
    if resolver is None:
        return None
    return resolver.resolve(localita, country=country, state=state, city=city,
                            country_dichiarato=country_dichiarato,
                            state_dichiarato=state_dichiarato,
                            paese_fonte=paese_fonte, export=export)


def risolvi_con_evidenza(localita: str | None = None, *, country: str | None = None,
                         state: str | None = None, city: str | None = None,
                         country_dichiarato: bool = False,
                         state_dichiarato: bool = False,
                         export: bool = False):
    resolver = resolver_globale()
    if resolver is None:
        return None, "non_risolto"
    return resolver.resolve_con_evidenza(
        localita, country=country, state=state, city=city,
        country_dichiarato=country_dichiarato,
        state_dichiarato=state_dichiarato, export=export)


def risolvi_paese(nome: str | None) -> GeoResult | None:
    resolver = resolver_globale()
    return resolver.country(nome) if resolver is not None else None
