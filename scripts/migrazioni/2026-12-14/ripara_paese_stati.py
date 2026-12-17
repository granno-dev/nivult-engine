"""Riparazione storico «paesi finti» (14/12/2026) — dry-run di default.

Ripara SOLO la fascia A (prova diretta: paese/stato dichiarato nel raw del feed
oppure suddivisione/paese esplicito nella localita' a piu' segmenti o forma
esplicita D4.1). La fascia B (citta' singola omonima senza riscontro raw) non
viene toccata; il paese non si azzera mai (se il nuovo resolver non risolve,
`country` resta quello storico).

Saltate e contate a parte (giro 2, D1/D2/D4.2):
  - conflitto feed-vs-localita': la localita' nomina un altro paese o una
    citta' che non esiste nel paese del feed (`saltate_conflitto_feed`);
  - multi-paese: 2+ paesi distinti nella stessa stringa (`saltate_multi_paese`);
  - micro-territorio storico con prova solo cittadina singola: resta e viene
    contato (`residuo_micro_fascia_b`).

Per ogni offerta riparata aggiorna nella stessa transazione del lotto:
  - ats_jobs: country, city, geoname_id, geo_status, geo_snapshot_version,
    remote_scope, dq_version, dq_normalized_at (trg_zz_content_updated attivo:
    gli `updated` escono in /v1/changes);
  - offerte_dettagli: state, postal_code, latitude, longitude, geo_da
    (trg_delta_dettagli attivo). Se geo_da='dichiarato' (GPS dal feed) le
    coordinate dichiarate non vengono sovrascritte.

G3 — riaccodamento a profilo/tecnologie (via (2), 15/12): il trigger
`trg_wave3a_enrichment_invalidation` (BEFORE UPDATE OF title, location,
country, city, salary..., raw) azzera NEW.profiled_at/tec_v1_at DOPO i SET
dello statement: ripristinarli nello STESSO UPDATE verrebbe riazzerato.
Lo script esegue quindi un SECONDO UPDATE nella stessa transazione sui soli
profiled_at/tec_v1_at, ripristinando i valori precedenti registrati
nell'audit (prev_profiled_at/prev_tec_v1_at, migrazione 0137). Il secondo
UPDATE non tocca nessuna colonna della lista `UPDATE OF` del trigger (che
non scatta) ne' di trg_zz_content_updated; trg_opensearch_jobs scatta ma
con diff vuoto sulle sue colonne -> nessuna coda. Il profilo (seniority/
remote/skills) legge `coalesce(location, city)` + raw: location e raw NON
cambiano, quindi ripristinando i marcatori resta «fresco» salvo le righe
con location NULL dove entra la colonna city; tec_v1 legge solo il raw.
Disattivabile con --no-ripristina-marcatori. Nota: esiste anche la
variabile di sessione `nivult.skip_enrichment_invalidation` ('SET LOCAL'
nella transazione del lotto) gia' usata dai backfill wave3: e' la
via alternativa senza secondo UPDATE (meno WAL); qui si e' scelta la via
richiesta da Giuseppe (ripristino, audit incluso).

Pre-volo (sola lettura, prima di scansionare): elenca i trigger live su
ats_jobs/offerte_dettagli e rifiuta (con --conferma) se compare un trigger
non atteso o se l'outbox Fast-Track ats_jobs_export_raw_outbox non e' piu'
inerte (funzione no-op della 0123); legge pg_replication_slots e rifiuta
se uno slot trattiene xmin/catalog_xmin o piu' di --max-wal-slot-gb di WAL
(replica N5). Stima i GB di WAL dei doppi UPDATE + offerte_dettagli.

Scandisce TUTTE le offerte attive in due passaggi: prima colonne strette
(senza detoast di `raw`) per selezionare le candidate — cambio paese senza raw
oppure localita' vuota/remota/singolo segmento non univoca su feed con paese
strutturato — poi `raw` + `offerte_dettagli` solo sulle candidate.
Così copre anche i falsi finiti fuori dai 44 sospetti (es. `München, DE`->US,
`Paris, FR`->CH, `Emmen LU`->LU, `Cambridge, MA`->GB).

Prerequisito per --conferma: migrazione 0137 applicata
(`ats_jobs_geo_repair_audit`). Lotti 1.000–2.000 (default 1.000) con
`ORDER BY id FOR UPDATE SKIP LOCKED`, connessione dedicata e commit per lotto,
cursore su file per riprendere, audit ON CONFLICT per idempotenza. Nel lotto
`SET LOCAL synchronous_commit = 'off'`: niente attesa fsync a ogni commit
(durata stimata dimezzata); a parita' di WAL un crash subito dopo il commit
perde al piu' l'ack, non i record gia' scritti (durabilita' ripristinata dal
commit successivo o dal checkpoint).

    python scripts/migrazioni/2026-12-14/ripara_paese_stati.py [--dry-run]
    python scripts/migrazioni/2026-12-14/ripara_paese_stati.py --conferma
    python scripts/migrazioni/2026-12-14/ripara_paese_stati.py --annulla [--conferma --batch UUID]

--annulla NON richiede lo snapshot GeoNames: ripristina i valori `prev_*`
dell'audit e non ricalcola niente (giro 12).

--salva-righe FILE.jsonl.gz (dry-run) scrive per ogni offerta di fascia A:
job_id, regola, location, paese_raw, stato_raw, prev/new country/state/city:
dal prossimo dry-run i campioni a mano si pescano da li' senza rileggere il DB
(giro 4, 15/12).

Giro 4b (16/12 notte):
  --solo-chiavi FILE[.gz] limita dry-run/scrittura ai job_id elencati (uno
    per riga, '#' commento): scrittura incrementale del sottoinsieme sicuro.
  Concorrenza per campo a scrittura: l'UPDATE di ats_jobs vale solo se
    country/city/location sono IS NOT DISTINCT FROM i valori letti nel
    lotto; offerte_dettagli viene aggiornato con la stessa guardia su
    state/postal_code/latitude/longitude/geo_da (UPDATE, e INSERT solo se
    la riga mancava). Righe cambiate nel frattempo: saltate e contate in
    saltate_concorrenza — niente audit, niente sovrascrittura.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import logging
import os
import re
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

import psycopg

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))
from nivult.ats.geonames import (
    _CONTEE_GB,
    _PAROLE_NO_STATO,
    _RESIDUO_MICRO,
    _SUDDIVISIONI_ISO,
    _VIA_INDICATORI,
    GeoNamesResolver,
    _chiave,
    resolver_globale,
    risolvi_paese,
)
from nivult.ats.gleif_bulk import _dsn_ats
from nivult.ats.normalizzazione import (
    geo_dichiarata_raw,
    geografia_pubblica,
)

log = logging.getLogger("ripara_paese_stati")

SOSPETTE_44 = frozenset({
    "CO", "CA", "IN", "DE", "PA", "AL", "GA", "MD", "ID", "IL", "LA", "MA",
    "ME", "MT", "NE", "SC", "SD", "TN", "MX", "JE", "BZ", "LB", "ST", "FO",
    "GN", "TK", "NF", "IM", "JM", "VC", "GD", "MS", "MQ", "GP", "RE", "SK",
    "TO", "NI", "OM", "KE", "BY", "AF", "GR", "RU",
})
PID_CON_RAW = frozenset({
    "jsonld", "bamboohr", "workable", "smartrecruiters", "breezy", "ashby",
    "oracle", "lever", "softgarden", "recruiterbox", "teamtailor",
    "cornerstone", "icims", "jibe",
})
JOB_BLOCCANTI = (
    re.compile(r"nivult\.ats\.[e]sporta"),
    re.compile(r"[p]g_basebackup"),
    re.compile(r"[c]ompany_shadow"),
    re.compile(r"api_clienti\.[a]ggiorna"),
    re.compile(r"[a]ts-nightly"),
)
CURSORE_DEFAULT = "/opt/nivult/ats-nightly-state/ripara-paese-stati-cursore.json"
TABELLA_AUDIT = "ats_jobs_geo_repair_audit"

# Passo A: scansione stretta di TUTTE le attive (niente detoast di raw).
SQL_CANDIDATI = """
SELECT j.id, j.platform_id, j.location, j.city, j.country
  FROM ats_jobs j
 WHERE j.expired_at IS NULL
   AND j.id > %s
 ORDER BY j.id
 LIMIT %s
"""

# Passo B: raw + offerte_dettagli solo per le candidate (in --conferma con lock).
SQL_RIGHE_PER_ID = """
SELECT j.id, j.platform_id, j.slug, j.location, j.city, j.country,
       j.geoname_id, j.geo_status, j.geo_snapshot_version, j.remote_scope,
       j.dq_version, j.dq_normalized_at, j.content_updated_at, j.raw,
       j.profiled_at, j.tec_v1_at,
       d.job_id AS detail_job_id, d.state, d.postal_code, d.latitude,
       d.longitude, d.geo_da
  FROM ats_jobs j
  LEFT JOIN offerte_dettagli d ON d.job_id = j.id
 WHERE j.id = ANY(%s::uuid[])
   AND j.expired_at IS NULL
"""

SQL_LOCK_LOTTO = """
SELECT j.id
  FROM ats_jobs j
 WHERE j.id = ANY(%s::uuid[])
   AND j.expired_at IS NULL
 ORDER BY j.id
 FOR UPDATE SKIP LOCKED
"""

SQL_INSERT_AUDIT = f"""
INSERT INTO {TABELLA_AUDIT} (
    job_id, batch_id, regola,
    prev_country, prev_city, prev_geoname_id, prev_geo_status,
    prev_geo_snapshot_version, prev_remote_scope, prev_dq_version,
    prev_dq_normalized_at, prev_content_updated_at, prev_detail_exists,
    prev_state, prev_postal_code, prev_latitude, prev_longitude, prev_geo_da,
    new_country, new_city, new_geoname_id, new_geo_status,
    new_geo_snapshot_version, new_remote_scope, new_dq_version,
    new_state, new_postal_code, new_latitude, new_longitude, new_geo_da,
    prev_profiled_at, prev_tec_v1_at
) VALUES (
    %(job_id)s, %(batch_id)s, %(regola)s,
    %(prev_country)s, %(prev_city)s, %(prev_geoname_id)s, %(prev_geo_status)s,
    %(prev_geo_snapshot_version)s, %(prev_remote_scope)s, %(prev_dq_version)s,
    %(prev_dq_normalized_at)s, %(prev_content_updated_at)s, %(prev_detail_exists)s,
    %(prev_state)s, %(prev_postal_code)s, %(prev_latitude)s, %(prev_longitude)s,
    %(prev_geo_da)s,
    %(new_country)s, %(new_city)s, %(new_geoname_id)s, %(new_geo_status)s,
    %(new_geo_snapshot_version)s, %(new_remote_scope)s, %(new_dq_version)s,
    %(new_state)s, %(new_postal_code)s, %(new_latitude)s, %(new_longitude)s,
    %(new_geo_da)s,
    %(prev_profiled_at)s, %(prev_tec_v1_at)s
)
ON CONFLICT (job_id) DO NOTHING
"""
# Giro 8: la chiave dell'audit e' il solo job_id (0137) e nessuna migrazione
# nuova e' ammessa. Riparazione -> annullamento -> nuova riparazione riusa la
# riga CHIUSA (rolled_back_at valorizzato) col batch del nuovo giro; una riga
# con audit APERTO non si tocca: rowcount 0 -> la riga intera si annulla. Il
# contenuto dell'audit chiuso sovrascritto va nel file storico (applica_piano).
_COLONNE_AUDIT = re.findall(r"%\((\w+)\)s", SQL_INSERT_AUDIT)
SQL_UPSERT_AUDIT = SQL_INSERT_AUDIT.replace(
    "ON CONFLICT (job_id) DO NOTHING",
    "ON CONFLICT (job_id) DO UPDATE SET "
    + ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLONNE_AUDIT if c != "job_id")
    + ", repaired_at = now(), rolled_back_at = NULL"
    f" WHERE {TABELLA_AUDIT}.rolled_back_at IS NOT NULL")

# G3: secondo UPDATE nella stessa transazione. Il trigger
# trg_wave3a_enrichment_invalidation e' BEFORE e azzera NEW.profiled_at/
# tec_v1_at DOPO i SET dello statement principale: lo stesso statement non
# puo' ripristinarli. Questo UPDATE tocca solo le due colonne marcatori:
# nessuna colonna della lista `UPDATE OF` del trigger (non scatta), nessuna
# di trg_zz_content_updated; trg_opensearch_jobs scatta con diff vuoto.
# Il WHERE `IS NULL` rende il ripristino idempotente e lascia NULL cio' che
# era gia' NULL (il trigger non distingue: azzera sempre al cambio).
SQL_RIPRISTINA_MARCATORI = """
UPDATE ats_jobs
   SET profiled_at = %(prev_profiled_at)s,
       tec_v1_at = %(prev_tec_v1_at)s
 WHERE id = %(job_id)s
   AND profiled_at IS NULL
   AND tec_v1_at IS NULL
"""

# Invariante «mai degradare» (17/12): Python (valuta_fascia_a) calcola il valore
# finale UNA volta e lo statement scrive esattamente new_*, lo stesso valore
# dell'audit. `keep_*` dice che il valore attuale era giudicato coerente: se
# new_* fosse NULL la riga non si scrive (rowcount 0, contata) invece di
# svuotarlo.
SQL_UPDATE_JOB = """
UPDATE ats_jobs
   SET country = %(new_country)s,
       city = %(new_city)s,
       geoname_id = %(new_geoname_id)s,
       geo_status = %(new_geo_status)s,
       geo_snapshot_version = %(new_geo_snapshot_version)s,
       remote_scope = %(new_remote_scope)s,
       dq_version = %(new_dq_version)s,
       dq_normalized_at = now()
 WHERE id = %(job_id)s
   AND country IS NOT DISTINCT FROM %(prev_country)s
   AND city IS NOT DISTINCT FROM %(prev_city)s
   AND location IS NOT DISTINCT FROM %(prev_location)s
   AND geoname_id IS NOT DISTINCT FROM %(prev_geoname_id)s
   AND geo_status IS NOT DISTINCT FROM %(prev_geo_status)s
   AND geo_snapshot_version IS NOT DISTINCT FROM %(prev_geo_snapshot_version)s
   AND remote_scope IS NOT DISTINCT FROM %(prev_remote_scope)s
   AND dq_version IS NOT DISTINCT FROM %(prev_dq_version)s
   AND NOT (%(new_city)s::text IS NULL AND city IS NOT NULL AND %(keep_city)s::boolean)
"""

# Concorrenza per campo (giro 4b): l'upsert aggiorna solo se le colonne geo
# del dettaglio sono ancora quelle lette nel dry-run/lotto; una riga cambiata
# nel frattempo da un altro scrittore non viene toccata (rowcount 0 -> la
# INSERT ON CONFLICT non fa nulla e la riga viene contata come saltata).
SQL_UPDATE_DETTAGLIO = """
UPDATE offerte_dettagli
   SET state = %(new_state)s,
       postal_code = %(new_postal_code)s,
       latitude = %(new_latitude)s,
       longitude = %(new_longitude)s,
       geo_da = %(new_geo_da)s,
       calcolato_at = now()
 WHERE job_id = %(job_id)s
   AND state IS NOT DISTINCT FROM %(prev_state)s
   AND postal_code IS NOT DISTINCT FROM %(prev_postal_code)s
   AND latitude IS NOT DISTINCT FROM %(prev_latitude)s
   AND longitude IS NOT DISTINCT FROM %(prev_longitude)s
   AND geo_da IS NOT DISTINCT FROM %(prev_geo_da)s
   AND NOT (%(new_state)s::text IS NULL AND state IS NOT NULL AND %(keep_state)s::boolean)
"""

SQL_INSERT_DETTAGLIO = """
INSERT INTO offerte_dettagli (job_id, state, postal_code, latitude, longitude, geo_da, calcolato_at)
VALUES (%(job_id)s, %(new_state)s, %(new_postal_code)s, %(new_latitude)s,
        %(new_longitude)s, %(new_geo_da)s, now())
ON CONFLICT (job_id) DO NOTHING
"""

# Annullamento (giro 6): tutto o niente per riga. Prima si scelgono le righe
# in cui job E dettaglio scritto sono ancora esattamente new_* (righe bloccate
# FOR UPDATE), poi UPDATE/DELETE e marcatura SOLO su quelle. Il dettaglio e'
# stato scritto dalla riparazione se esisteva (UPDATE) o se e' stato inserito
# (prev_detail_exists = false e geo risolta): l'inserito si cancella.
_DETTAGLIO_SCRITTO = "(a.prev_detail_exists OR a.new_geo_status = 'resolved')"
SQL_ROLLBACK_IDONEE = f"""
SELECT a.job_id, {_DETTAGLIO_SCRITTO}
  FROM {TABELLA_AUDIT} a
  JOIN ats_jobs j ON j.id = a.job_id
  LEFT JOIN offerte_dettagli d ON d.job_id = a.job_id
 WHERE a.job_id = ANY(%s::uuid[])
   AND a.rolled_back_at IS NULL
   AND j.country IS NOT DISTINCT FROM a.new_country
   AND j.city IS NOT DISTINCT FROM a.new_city
   AND j.geoname_id IS NOT DISTINCT FROM a.new_geoname_id
   AND j.geo_status IS NOT DISTINCT FROM a.new_geo_status
   AND (NOT {_DETTAGLIO_SCRITTO} OR (
        d.job_id IS NOT NULL
        AND d.state IS NOT DISTINCT FROM a.new_state
        AND d.postal_code IS NOT DISTINCT FROM a.new_postal_code
        AND d.latitude IS NOT DISTINCT FROM a.new_latitude
        AND d.longitude IS NOT DISTINCT FROM a.new_longitude
        AND d.geo_da IS NOT DISTINCT FROM a.new_geo_da))
"""

SQL_ROLLBACK_JOB = f"""
UPDATE ats_jobs j
   SET country = a.prev_country,
       city = a.prev_city,
       geoname_id = a.prev_geoname_id,
       geo_status = a.prev_geo_status,
       geo_snapshot_version = a.prev_geo_snapshot_version,
       remote_scope = a.prev_remote_scope,
       dq_version = a.prev_dq_version,
       dq_normalized_at = a.prev_dq_normalized_at
  FROM {TABELLA_AUDIT} a
 WHERE a.job_id = j.id
   AND a.rolled_back_at IS NULL
   AND j.id = ANY(%s::uuid[])
"""

SQL_ROLLBACK_DETTAGLIO = f"""
UPDATE offerte_dettagli d
   SET state = a.prev_state,
       postal_code = a.prev_postal_code,
       latitude = a.prev_latitude,
       longitude = a.prev_longitude,
       geo_da = a.prev_geo_da
  FROM {TABELLA_AUDIT} a
 WHERE a.job_id = d.job_id
   AND a.prev_detail_exists
   AND a.rolled_back_at IS NULL
   AND a.job_id = ANY(%s::uuid[])
"""

# colonne di offerte_dettagli che solo il cron scrive (nivult.ats.dettagli.COLONNE
# meno job_id e le cinque geo): un test le confronta col modulo.
COLONNE_DETTAGLIO_NON_GEO = (
    "management_level", "is_decision_maker", "shift_schedule", "shift_testo",
    "work_hours", "is_urgently_hiring", "benefits", "benefits_dichiarati",
    "salary_text", "valid_through", "applicants_count", "is_easy_apply", "recruiter")
_NON_GEO_VUOTE = "(" + " AND ".join(f"d.{c} IS NULL" for c in COLONNE_DETTAGLIO_NON_GEO) + ")"
SQL_ROLLBACK_DETTAGLIO_INSERITO = f"""
DELETE FROM offerte_dettagli d
 USING {TABELLA_AUDIT} a
 WHERE a.job_id = d.job_id
   AND NOT a.prev_detail_exists
   AND a.new_geo_status = 'resolved'
   AND a.rolled_back_at IS NULL
   AND a.job_id = ANY(%s::uuid[])
   AND {_NON_GEO_VUOTE}
"""

# Giro 8: dettaglio inserito dalla riparazione e poi arricchito dal cron
# (qualunque colonna non geo valorizzata): non si cancella, si azzerano solo
# le colonne geo che la riparazione ha scritto.
SQL_ROLLBACK_DETTAGLIO_ARRICCHITO = f"""
UPDATE offerte_dettagli d
   SET state = NULL, postal_code = NULL, latitude = NULL, longitude = NULL,
       geo_da = NULL
  FROM {TABELLA_AUDIT} a
 WHERE a.job_id = d.job_id
   AND NOT a.prev_detail_exists
   AND a.new_geo_status = 'resolved'
   AND a.rolled_back_at IS NULL
   AND a.job_id = ANY(%s::uuid[])
   AND NOT {_NON_GEO_VUOTE}
"""


class _RigaSaltata(Exception):
    """Annulla il SAVEPOINT della riga: niente job, dettaglio o audit."""


def scrivi_riga(conn, p: dict, st: Counter, *, ripristina_marcatori: bool = False) -> bool:
    """Scrive UNA riga tutta o per niente (SAVEPOINT): job, dettaglio, audit,
    marcatori. Il dettaglio si scrive se esisteva (UPDATE condizionato ai
    valori letti) o se la geo e' risolta (INSERT di una riga nuova): se
    l'altro scrittore lo ha cambiato/inserito nel frattempo, la riga intera
    si salta e l'audit non registra un valore mai scritto."""
    try:
        with conn.transaction():
            if conn.execute(SQL_UPDATE_JOB, p).rowcount != 1:
                st["saltate_concorrenza"] += 1
                raise _RigaSaltata
            if p["prev_detail_exists"]:
                if conn.execute(SQL_UPDATE_DETTAGLIO, p).rowcount != 1:
                    st["saltate_concorrenza_dettaglio"] += 1
                    raise _RigaSaltata
            elif (p["new_geo_status"] == "resolved"
                  and conn.execute(SQL_INSERT_DETTAGLIO, p).rowcount != 1):
                st["saltate_concorrenza_dettaglio"] += 1
                raise _RigaSaltata
            if conn.execute(SQL_UPSERT_AUDIT, p).rowcount != 1:
                st["saltate_audit_aperto"] += 1
                raise _RigaSaltata
            if ripristina_marcatori:
                st["marcatori_ripristinati"] += conn.execute(
                    SQL_RIPRISTINA_MARCATORI, p).rowcount
    except _RigaSaltata:
        return False
    return True



def processi_bloccanti(proc_root: Path = Path("/proc"), escludi_pid: int | None = None) -> list[str]:
    """Guardia job via /proc/*/cmdline (niente falsi positivi su pgrep)."""
    escludi = {os.getpid() if escludi_pid is None else escludi_pid}
    trovati = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit() or int(entry.name) in escludi:
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if not cmd.strip() or "--flusso" in cmd:
            continue
        if any(rx.search(cmd) for rx in JOB_BLOCCANTI):
            trovati.append(f"{entry.name}: {cmd.strip()[:120]}")
    return trovati


def nella_finestra(adesso: dt.datetime, finestra: str) -> bool:
    """Finestra oraria UTC «HH:MM-HH:MM»; mai oltre le 23:00 UTC."""
    m = re.fullmatch(r"(\d{2}):(\d{2})-(\d{2}):(\d{2})", finestra)
    if not m:
        raise ValueError(f"finestra non valida: {finestra!r} (atteso HH:MM-HH:MM)")
    h1, m1, h2, m2 = map(int, m.groups())
    inizio = h1 * 60 + m1
    fine = min(h2 * 60 + m2, 23 * 60)
    minuti = adesso.hour * 60 + adesso.minute
    return inizio <= minuti < fine


_VALORI_GEO_NON_VALIDI = frozenset({
    "not specified", "n a", "na", "none", "null", "other", "other non us",
    "unknown", "tbd", "tba", "tbc", "various", "remote", "anywhere",
    "worldwide", "home based", "confidential", "unavailable", "state",
    "region", "province", "non specificato", "non precise", "nicht angegeben",
    "no especificado", "all regions", "national", "nazionale", "n d", "nd",
    "sconosciuto", "inconnu", "unbekannt", "desconocido", "palazzo",
    "building", "house", "tower", "center", "plaza", "complex",
})
# Province vere che GeoNames non ha (admin2): in BE e ES l'admin1 e' la
# regione/comunita', ma i feed scrivono la provincia (giro 6, punto B7).
_PROVINCE_NON_ADMIN1 = {
    "FR": ("Centre",),
    "BE": ("Antwerpen", "Anvers", "Antwerp", "Limburg", "Limbourg", "Luxembourg",
           "Luxemburg", "Namur", "Namen", "Liege", "Luik", "Luttich", "Hainaut",
           "Henegouwen", "Brabant wallon", "Waals-Brabant", "Vlaams-Brabant",
           "Brabant flamand", "Oost-Vlaanderen", "Flandre-Orientale",
           "West-Vlaanderen", "Flandre-Occidentale"),
    "ES": ("A Coruna", "La Coruna", "Alava", "Araba", "Albacete", "Alicante",
           "Alacant", "Almeria", "Avila", "Badajoz", "Barcelona", "Burgos",
           "Caceres", "Cadiz", "Castellon", "Castello", "Ciudad Real", "Cordoba",
           "Cuenca", "Girona", "Gerona", "Granada", "Guadalajara", "Gipuzkoa",
           "Guipuzcoa", "Huelva", "Huesca", "Jaen", "Leon", "Lleida", "Lerida",
           "Lugo", "Malaga", "Ourense", "Orense", "Palencia", "Pontevedra",
           "Salamanca", "Santa Cruz de Tenerife", "Las Palmas", "Segovia",
           "Sevilla", "Soria", "Tarragona", "Teruel", "Toledo", "Valencia",
           "Valladolid", "Bizkaia", "Vizcaya", "Zamora", "Zaragoza"),
}
_PROVINCE_CHIAVI = frozenset(
    (paese, _chiave(n)) for paese, nomi in _PROVINCE_NON_ADMIN1.items() for n in nomi)
_VIA_EXTRA = frozenset({
    "via", "rue", "strasse", "str", "calle", "carrer", "corso", "piazza",
    "weg", "gasse", "ring", "allee", "avenida", "dr", "ct", "sq", "pkwy",
    "parkway", "cir", "circle", "pl", "ter", "tpke", "pike", "trl",
})
_CONTEE_GB_EXTRA = frozenset({
    "yorkshire", "north yorkshire", "south yorkshire", "west yorkshire",
    "east yorkshire", "lincolnshire", "county durham", "tyne and wear",
    "greater manchester", "merseyside", "west midlands", "greater london",
    "east sussex", "west sussex", "rutland", "isle of wight", "south east",
    "south west", "east midlands", "east of england", "north east", "north west",
    "east anglia", "lanarkshire", "renfrewshire", "ayrshire", "fife", "angus",
    "perthshire", "stirlingshire", "aberdeenshire", "midlothian",
    "east lothian", "west lothian", "carmarthenshire", "pembrokeshire",
    "ceredigion", "gwynedd", "powys", "glamorgan", "monmouthshire",
    "flintshire", "denbighshire", "antrim", "armagh", "down", "fermanagh",
    "londonderry", "derry", "tyrone", "gwent",
})
_ALIAS_REGIONI_EXTRA = frozenset({
    ("DE", "baden wuerttemberg"), ("DE", "nrw"), ("DE", "nordrhein westfalen"),
    ("DE", "thueringen"), ("CH", "genf"), ("CH", "zuerich"), ("CH", "zurigo"),
})
_RE_CAP_TESTA = re.compile(r"^\s*\d{3,5}(?:-\d{3,4})?\s+")
_RE_PAREN_SIGLA = re.compile(r"^(.*?)\s*\(([A-Z]{2,3})\)\s*$")
_RE_CONTEA = re.compile(r"^(?:(?:county|co\.?)\s+(.+)|(.+?)\s+county)$", re.IGNORECASE)
_RE_CODA_SIGLA = re.compile(r"^(.*?)[\s,]+([A-Z]{2})$")


def _sembra_indirizzo(testo: str) -> bool:
    """Indirizzo = numero civico o CAP PIU' una parola di via (giro 6): senza
    cifre «CT», «Hartford, CT», «Ste-Julie», «Ter Apel» sono luoghi."""
    if not re.search(r"\d", testo):
        return False
    tok = set(_chiave(testo).split())
    if tok & (_VIA_INDICATORI | _VIA_EXTRA):
        return True
    return bool(re.search(
        r"(?i)(strasse|str\.|weg|gasse|allee|ring|platz|anlage|straat|laan|"
        r"street|road|avenue|boulevard|blvd|drive|lane|via|rue|calle)\b", testo))


def _riga_citta_coerente(resolver: GeoNamesResolver, country: str | None,
                         valore: str | None, stato_row=None):
    if not country or not valore:
        return None
    grezzo = valore.strip()
    chiave = _chiave(grezzo)
    if (not chiave or chiave in _VALORI_GEO_NON_VALIDI or chiave in _PAROLE_NO_STATO
            or _sembra_indirizzo(grezzo) or len(grezzo) > 60):
        return None
    if len(grezzo) <= 3 and grezzo.upper() in _SUDDIVISIONI_ISO.get(country, {}):
        return None
    return resolver._citta(grezzo, country, stato_row)


ESITO_COERENTE = "coerente"
ESITO_ALTRO_PAESE = "altro_paese"
ESITO_SPAZZATURA = "spazzatura"
ESITO_DUBBIO = "dubbio"
_RE_PREFISSO_REGIONE = re.compile(
    r"(?i)^(?:region|regione|provincia|province|state of|comune di)\s+(.+)$")


def _candidati_geo(grezzo: str, country: str) -> list[str]:
    """Forme del valore da provare: intero, senza CAP/sigla, base della
    contea, senza prefisso «Region», ultimo segmento dopo la virgola."""
    out = [grezzo]
    resolver = resolver_globale()
    senza_cap = _RE_CAP_TESTA.sub("", grezzo).strip()
    m = _RE_PAREN_SIGLA.match(senza_cap) or _RE_CODA_SIGLA.match(senza_cap)
    if m and resolver is not None and resolver._suddivisioni_da_codice(m.group(2), country):
        out.append(m.group(1).strip())
    elif senza_cap != grezzo:
        out.append(senza_cap)
    mc = _RE_CONTEA.match(grezzo)
    if mc:
        out.append((mc.group(1) or mc.group(2)).strip())
    mr = _RE_PREFISSO_REGIONE.match(grezzo)
    if mr:
        out.append(mr.group(1).strip())
    if "," in grezzo:
        out.append(grezzo.rsplit(",", 1)[1].strip())
    visti: list[str] = []
    for c in out:
        if c and c not in visti and not _sembra_indirizzo(c):
            visti.append(c)
    return visti


def classifica_valore_geo(resolver: GeoNamesResolver, nuovo: str | None,
                          vecchio: str | None, valore: str | None, *,
                          campo: str, st_row=None) -> tuple[str, str]:
    """Giudica una regione/citta' storica rispetto al paese NUOVO.

    Quattro esiti (17/12): ``coerente`` (si conserva), ``altro_paese`` (prova
    di un altro paese o di un'altra regione: si toglie), ``spazzatura``
    (segnaposto, indirizzo, edificio: si toglie), ``dubbio`` (non
    riconosciuto o ambiguo: l'INTERA offerta esce dalla riparazione).
    «Non riconosciuta» non vuol dire «sbagliata»: niente si svuota senza prova.
    Una regione e' coerente solo se e' una suddivisione (admin1) del paese
    nuovo; un omonimo che nel paese nuovo e' solo una citta' («Victoria» AU->CA,
    «Ontario» CA->US, «Limburg» NL->DE) e' di un altro paese. Una suddivisione
    omonima in piu' paesi («La Rioja», «Punjab») senza altra prova e' dubbia.
    """
    if not nuovo or not valore or not valore.strip():
        return ("vuoto", "")
    grezzo = valore.strip()
    chiave = _chiave(grezzo)
    if campo == "city" and len(grezzo) <= 3 and (
            grezzo.upper() in _SUDDIVISIONI_ISO.get(nuovo, {})
            or (grezzo.isalpha() and grezzo.isascii()
                and resolver._suddivisioni_da_codice(grezzo.upper(), nuovo))):
        return (ESITO_DUBBIO, "sigla di suddivisione nel campo citta'")
    if (not chiave or chiave in _VALORI_GEO_NON_VALIDI or chiave in _PAROLE_NO_STATO
            or _sembra_indirizzo(grezzo) or len(grezzo) > 60):
        return (ESITO_SPAZZATURA, "segnaposto/indirizzo/edificio/troppo lungo")
    if chiave.replace(" ", "").isdigit():
        return (ESITO_DUBBIO, "solo cifre (dipartimento? CAP?)")
    cands = _candidati_geo(grezzo, nuovo)
    omonimo = False
    for c in cands:
        k = _chiave(c)
        if (nuovo, k) in _ALIAS_REGIONI_EXTRA or (nuovo, k) in _PROVINCE_CHIAVI:
            return (ESITO_COERENTE, "alias/provincia nota")
        if nuovo == "GB" and k in (_CONTEE_GB | _CONTEE_GB_EXTRA):
            return (ESITO_COERENTE, "contea GB")
        p = resolver._paese(c, strutturato=True)
        if p is not None and p["country"] == nuovo:
            return (ESITO_COERENTE, "nome del paese nuovo")
        if campo == "state":
            if resolver._stati(c, nuovo) or resolver._suddivisioni_da_codice(c, nuovo):
                # giro 6: omonimo conta solo se e' una regione del VECCHIO
                # («La Rioja» AR->ES, «Punjab» PK->IN); un terzo paese
                # («Maryland» LR) non e' prova contro il nuovo
                if not (vecchio and vecchio != nuovo and (
                        resolver._stati(c, vecchio)
                        or resolver._suddivisioni_da_codice(c, vecchio))):
                    return (ESITO_COERENTE, "suddivisione del paese nuovo")
                omonimo = True
        elif resolver._citta(c, nuovo, st_row) is not None:
            return (ESITO_COERENTE, "citta' del paese nuovo")
    if omonimo:
        return (ESITO_DUBBIO, "suddivisione omonima in piu' paesi")

    def del_vecchio(c: str) -> bool:
        return bool(vecchio and vecchio != nuovo and (
            resolver._stati(c, vecchio) or resolver._suddivisioni_da_codice(c, vecchio)))

    # Giro 6 (B7/B8): «altro paese» SOLO se il valore e' una suddivisione del
    # paese VECCHIO che nel nuovo non esiste; un omonimo in un terzo paese non
    # e' prova. Una citta' del paese nuovo usata come regione («Manchester»,
    # «Southampton» in GB) si conserva, salvo che sia una regione del vecchio
    # («Victoria» AU->CA, «Limburg» NL->DE): allora e' dubbia.
    if campo == "state":
        for c in cands:
            if resolver._citta(c, nuovo, None) is not None:
                if del_vecchio(c):
                    return (ESITO_DUBBIO, "regione del paese vecchio, citta' omonima nel nuovo")
                return (ESITO_COERENTE, "citta' del paese nuovo usata come regione")
    for c in cands:
        p = resolver._paese(c, strutturato=True)
        if p is not None and p["country"] != nuovo:
            return (ESITO_ALTRO_PAESE, f"paese {p['country']}")
        if campo == "state" and del_vecchio(c):
            return (ESITO_ALTRO_PAESE, f"suddivisione di {vecchio}, assente nel nuovo")
        if campo == "city":
            nel_nuovo = resolver._citta_righe(c, nuovo, None)
            if st_row is not None and nel_nuovo and not resolver._citta_righe(c, nuovo, st_row):
                return (ESITO_ALTRO_PAESE, "citta' omonima in un'altra regione")
            if (not nel_nuovo and vecchio and vecchio != nuovo
                    and (resolver._citta_righe(c, vecchio, None) or del_vecchio(c))):
                return (ESITO_ALTRO_PAESE, f"citta' di {vecchio}, assente nel nuovo")
    return (ESITO_DUBBIO, "non riconosciuto")


def _valore_geo_coerente(resolver: GeoNamesResolver, country: str | None,
                         valore: str | None, *, campo: str,
                         vecchio: str | None = None, st_row=None) -> bool:
    return classifica_valore_geo(resolver, country, vecchio, valore, campo=campo,
                                 st_row=st_row)[0] == ESITO_COERENTE


_RE_PEZZI_LOC = re.compile(r"[,/|;:()]+|\s*[\u2013\u2014]\s*|(?:\s+-\s*|\s*-\s+)")
_SEGNAPOSTO_LOC = frozenset({
    "n a", "na", "n/a", "various", "multiple locations", "multiple location",
    "multiple", "remote", "hybrid", "any", "field", "tbd", "*", "anywhere"})
_RE_DIPARTIMENTO_FR = re.compile(r"^(?:0[1-9]|[1-8]\d|9[0-5]|2[AB]|97[1-8])$")
_METRO_FINALE = re.compile(r"(?i)\s+(?:metro|metropolitan area|area)$")


def nome_solo_del_vecchio(resolver, location: str | None, vecchio: str | None) -> str | None:
    """Giro 6/7 (C): la localita' INTERA, tolti i segnaposto (N/A, Various,
    Multiple Locations, Remote, Hybrid, Any, Field, TBD, *), e' UN nome solo
    che esiste come citta' o suddivisione anche nel paese VECCHIO (o, se sigla di
    due lettere, e' uno stato USA). Senza paese nel feed non e' prova:
    «Columbia» US->CO, «Various, VA» US->VA, «Remote - KY» GB->KY.
    NON e' nome solo (None): dipartimento francese valido col nome («29 - Brest»,
    «974 - Saint-Denis»), CAP piu' nome («79108 Freiburg»), sigla piu' CAP o
    codice («SG, 048583», «75, FR»), piu' pezzi veri («G, EC»). «606 - Douglas»
    non e' un dipartimento: il numero cade e resta un nome solo."""
    if resolver is None or not location or not vecchio:
        return None
    resto: list[str] = []
    testo = re.sub(r"(?i)\bn\s*/\s*a\b", " ", str(location))
    for pezzo in _RE_PEZZI_LOC.split(testo):
        pezzo = pezzo.strip(" \t-")
        if not pezzo or _chiave(pezzo) in _SEGNAPOSTO_LOC or pezzo == "*":
            continue
        if pezzo.isdigit():
            if _RE_DIPARTIMENTO_FR.match(pezzo) or len(pezzo) >= 4:
                return None  # dipartimento valido o CAP/codice
            continue  # numero che non prova niente («606»)
        if re.search(r"\d", pezzo):
            return None  # CAP piu' nome, civico, codice misto
        resto.append(pezzo)
    if len(resto) != 1:
        return None
    nome = resto[0]
    if _RE_PAREN_SIGLA.match(nome) or _RE_CODA_SIGLA.match(nome):
        return None
    if re.fullmatch(r"[A-Z]{2}", nome) and resolver._stati(nome, "US"):
        return nome  # sigla da sola che e' anche uno stato USA: non prova un paese
    base = _METRO_FINALE.sub("", nome).strip() or nome
    for cand in dict.fromkeys((nome, base)):
        if resolver._citta(cand, vecchio, None) is not None or resolver._stati(cand, vecchio):
            return nome
    return None


# Territori e micro-stati che la localita' puo' evocare per omonimia di una
# citta' («Southampton» BM, «Warwick» BM, «Marshall Way» MH): senza paese nel
# feed servono prova del nome o sigla in coda con una citta' del territorio.
_TERRITORI_PICCOLI = frozenset({
    "BM", "MH", "VI", "VG", "GG", "JE", "IM", "MC", "KY", "AI", "AS", "GU", "MP",
    "FM", "PW", "TC", "MS", "SH", "FK", "GI", "FO", "LI", "SM", "VA", "AD", "NF",
    "TK", "MQ", "GP", "RE", "YT", "GF", "PM", "WF", "PF", "NC", "BL", "MF", "SX",
    "CW", "AW", "BZ", "JM", "VC", "ST", "NU", "CK", "NR", "TV", "KI", "PN"})


_NOMI_TERRITORIO = {
    "VI": ("us virgin islands", "u s virgin islands", "united states virgin islands",
           "virgin islands", "usvi"),
    "VG": ("british virgin islands", "bvi"),
    "MH": ("marshall islands",), "GG": ("guernsey",), "JE": ("jersey",),
    "BM": ("bermuda",), "MC": ("monaco",), "KY": ("cayman islands", "grand cayman"),
}


def territorio_provato(resolver, location: str | None, nuovo: str | None) -> bool:
    """Giro 7 (punto 2): per un territorio piccolo dedotto dalla sola localita'
    (R1-R4, nessun paese nel feed) la stringa deve NOMINARE il territorio
    («Charlotte Amalie, US Virgin Islands», «St Martins, Guernsey») oppure
    portarne la sigla in coda insieme a una sua citta' («Cruz Bay, VI»,
    «St Peter Port, GG, GY1 1HB»). Altri paesi: sempre True."""
    if nuovo not in _TERRITORI_PICCOLI:
        return True
    if resolver is None or not location:
        return False
    chiave_loc = " " + _chiave(str(location)) + " "
    if any(f" {n} " in chiave_loc for n in _NOMI_TERRITORIO.get(nuovo, ())):
        return True
    segmenti = GeoNamesResolver._segmenti(str(location))
    for seg in segmenti:
        p = resolver._paese(seg)
        if p is not None and p["country"] == nuovo and len(seg) > 2:
            return True
    for coda in (re.findall(r"[A-Za-z][A-Za-z .'\-]{2,}", str(location))):
        c = coda.strip()
        p = resolver._paese(c) if len(c.split()) <= 4 else None
        if p is not None and p["country"] == nuovo and len(c) > 2:
            return True
    if len(segmenti) >= 2 and segmenti[-1] == nuovo:
        return any(resolver._citta(seg, nuovo, None) is not None for seg in segmenti[:-1])
    return False


def valuta_fascia_a(riga: dict, versione_snapshot: str | None,
                    contatori: Counter | None = None, *,
                    _geo: dict | None = None,
                    conserva_coerenti: bool = True,
                    _registro: dict | None = None) -> dict | None:
    """Ricalcola la riga e decide se c'e' prova diretta (fascia A).

    Ritorna None se non c'e' prova diretta (fascia B: citta' singola senza
    country nel raw) o se il paese non cambierebbe, oppure se la riga va
    saltata e contata a parte (conflitto feed-vs-localita' D1, multi-paese D2,
    residuo micro-territorio D4.2) — il paese non si azzera mai.
    ``_geo`` e' il risultato gia' calcolato di ``geografia_pubblica`` sugli
    stessi argomenti (riuso del dry-run con --salva-varianti).
    """
    loc = riga.get("location")
    raw = riga.get("raw")
    feed_c, feed_s, _ = geo_dichiarata_raw(raw)
    feed_ok = risolvi_paese(feed_c) if feed_c else None
    feed_valido = feed_ok is not None and feed_ok.status == "resolved"
    segmenti = GeoNamesResolver._segmenti(str(loc or "")) if loc else []
    vecchio_db = riga.get("country")

    geo = _geo if _geo is not None else geografia_pubblica(
        loc, vecchio_db, riga.get("state"), riga.get("city"), raw=raw)
    motivo_salto = geo.get("motivo_salto")
    if motivo_salto:
        if contatori is not None:
            contatori[f"saltate_{motivo_salto}"] += 1
        return None
    nuovo_c = geo["country"]
    if feed_valido:
        if nuovo_c != feed_ok.country:
            return None
        resolver = resolver_globale()
        if resolver is not None and segmenti:
            senza_feed, _ = resolver.resolve_con_evidenza(loc)
            if (senza_feed is not None and senza_feed.status == "resolved"
                    and senza_feed.country != feed_ok.country):
                if len(segmenti) >= 2:
                    return None
                if not (feed_s and resolver._stato(feed_s, feed_ok.country)):
                    return None
        regola = "R5_feed_raw" if vecchio_db != nuovo_c else None
    else:
        regola = None
    if regola is None and vecchio_db != nuovo_c and nuovo_c is not None:
        # Prova testuale diretta: suddivisione/paese esplicito in location a
        # piu' segmenti («City, ST», «City, State», «City, Country», multi-sede)
        # o segmento singolo che e' esso stesso uno stato/provincia/paese, oppure
        # una delle forme esplicite riconosciute dal resolver (D4.1: prefissi
        # ATS, «Città XX», «NN - COMUNE», contee note non in GeoNames).
        esplicito = len(segmenti) >= 2
        resolver = resolver_globale()
        if not esplicito and segmenti and resolver is not None:
            esplicito = bool(resolver._stati(segmenti[0]) or resolver._paese(segmenti[0]))
        if not esplicito and resolver is not None:
            esplicito, _motivo_esplicito = resolver.prova_esplicita(loc)
        if esplicito:
            regola = "R1_R2_R3_R4_localita_esplicita"
            if not territorio_provato(resolver, loc, nuovo_c):
                if contatori is not None:
                    contatori["saltate_territorio_non_provato"] += 1
                if _registro is not None:
                    _registro.setdefault("territorio", Counter())[
                        (loc, vecchio_db, nuovo_c, "location", "territorio non provato")] += 1
                return None
            nome_solo = nome_solo_del_vecchio(resolver, loc, vecchio_db)
            if nome_solo is not None:
                if contatori is not None:
                    contatori["saltate_nome_solo_vecchio"] += 1
                if _registro is not None:
                    _registro.setdefault("nome_solo", Counter())[
                        (nome_solo, vecchio_db, nuovo_c, "location", "nome solo del vecchio")] += 1
                return None
    if regola is None:
        if (contatori is not None and vecchio_db in _RESIDUO_MICRO
                and len(segmenti) <= 1):
            contatori["residuo_micro_fascia_b"] += 1
        return None

    # «Il paese non si azzera mai»: senza nuovo paese non si tocca la riga.
    if nuovo_c is None:
        return None
    geo_status = geo["geo_status"]
    geoname_id = geo["geoname_id"]
    remote_scope = geo["remote_scope"]
    resolver = resolver_globale()
    snap_version = resolver.version if resolver is not None else versione_snapshot
    if snap_version is None:
        snap_version = riga.get("geo_snapshot_version") or "pending"

    prev_lat = riga.get("latitude")
    prev_lon = riga.get("longitude")
    prev_geo_da = riga.get("geo_da")
    if prev_geo_da == "dichiarato" and prev_lat is not None:
        lat, lon, geo_da = prev_lat, prev_lon, prev_geo_da
    elif geo_status == "resolved" and geo["latitude"] is not None:
        lat, lon, geo_da = geo["latitude"], geo["longitude"], "geonames"
    elif geo_status == "resolved":
        lat, lon, geo_da = None, None, None
    else:
        lat, lon, geo_da = prev_lat, prev_lon, prev_geo_da

    nuovo_city = geo["city"] or (riga.get("city") if len(segmenti) <= 1 else None)
    # Giro 6 (A5): la regione storica non si conserva senza giudizio quando la
    # localita' non e' risolta («Jalisco» con paese nuovo US): passa dalla
    # classificazione qui sotto come ogni altro valore non sostituito.
    nuovo_stato = geo["state"] if geo_status == "resolved" else None
    # Il valore finale si calcola UNA volta e lo stesso valore va in UPDATE,
    # audit e contatori. Regione/citta' storiche che il nuovo valore non
    # sostituisce sono giudicate: coerente -> conservata; altro paese o
    # spazzatura -> tolta; dubbia -> l'INTERA offerta esce (niente si svuota
    # senza prova).
    classe_stato = classe_city = None
    if conserva_coerenti and resolver is not None:
        st_row = resolver._stato(nuovo_stato, nuovo_c) if nuovo_stato else None
        giudizi = []
        if nuovo_stato is None and riga.get("state"):
            classe_stato, motivo_s = classifica_valore_geo(
                resolver, nuovo_c, vecchio_db, riga.get("state"), campo="state")
            giudizi.append(("state", riga.get("state"), classe_stato, motivo_s))
            if classe_stato == ESITO_COERENTE:
                nuovo_stato = riga.get("state")
                senza_cap = _RE_CAP_TESTA.sub("", nuovo_stato.strip()).strip()
                m = _RE_PAREN_SIGLA.match(senza_cap) or _RE_CODA_SIGLA.match(senza_cap)
                base_st = (m.group(1).strip()
                           if m and resolver._suddivisioni_da_codice(m.group(2), nuovo_c)
                           else senza_cap)
                st_row = (resolver._stato(nuovo_stato, nuovo_c)
                          or resolver._stato(base_st, nuovo_c))
                # l'id della regione vale solo se la citta' non e' risolta
                if st_row is not None and nuovo_city is None and geo_status == "resolved":
                    geoname_id = st_row["geonameid"]
        if nuovo_city is None and riga.get("city"):
            classe_city, motivo_c = classifica_valore_geo(
                resolver, nuovo_c, vecchio_db, riga.get("city"), campo="city",
                st_row=st_row)
            giudizi.append(("city", riga.get("city"), classe_city, motivo_c))
            if classe_city == ESITO_COERENTE:
                nuovo_city = riga.get("city")
                ct_row = _riga_citta_coerente(resolver, nuovo_c, nuovo_city, st_row)
                if ct_row is not None and geo_status == "resolved":
                    geoname_id = ct_row["geonameid"]
                    if prev_geo_da != "dichiarato" or prev_lat is None:
                        lat, lon, geo_da = ct_row["lat"], ct_row["lon"], "geonames"
        for campo, valore, classe, motivo in giudizi:
            if _registro is not None and classe != ESITO_COERENTE:
                chiave_r = {ESITO_SPAZZATURA: "spazzatura", ESITO_ALTRO_PAESE: "altro",
                            ESITO_DUBBIO: "dubbie"}[classe]
                _registro.setdefault(chiave_r, Counter())[
                    (valore, vecchio_db, nuovo_c, campo, motivo)] += 1
        if any(g[2] == ESITO_DUBBIO for g in giudizi):
            if contatori is not None:
                contatori["saltate_dubbie_geo"] += 1
            return None
    nuovo_cap = riga.get("postal_code")

    job_cambia = any((
        vecchio_db != nuovo_c,
        riga.get("city") != nuovo_city,
        riga.get("geoname_id") != geoname_id,
        riga.get("geo_status") != geo_status,
        riga.get("geo_snapshot_version") != snap_version,
        riga.get("remote_scope") != remote_scope,
        riga.get("dq_version") != ("3A.1" if resolver is not None else riga.get("dq_version")),
    ))
    det_cambia = (
        riga.get("state") != nuovo_stato
        or riga.get("latitude") != lat
        or riga.get("longitude") != lon
        or riga.get("geo_da") != geo_da
    )
    if not job_cambia and not det_cambia:
        return None
    # keep_* = il valore ATTUALE era giudicato coerente: nello statement fa da
    # controllo (mai svuotarlo), non decide il valore finale.
    keep_state = classe_stato == ESITO_COERENTE
    keep_city = classe_city == ESITO_COERENTE
    if (keep_state and nuovo_stato is None) or (keep_city and nuovo_city is None):
        if contatori is not None:
            contatori["saltate_svuota_coerente"] += 1
        return None
    return {
        "job_id": str(riga["id"]),
        "regola": regola,
        "keep_state": keep_state,
        "keep_city": keep_city,
        "prev_country": vecchio_db,
        "prev_city": riga.get("city"),
        "prev_location": riga.get("location"),
        "prev_geoname_id": riga.get("geoname_id"),
        "prev_geo_status": riga.get("geo_status"),
        "prev_geo_snapshot_version": riga.get("geo_snapshot_version"),
        "prev_remote_scope": riga.get("remote_scope"),
        "prev_dq_version": riga.get("dq_version"),
        "prev_dq_normalized_at": riga.get("dq_normalized_at"),
        "prev_content_updated_at": riga.get("content_updated_at"),
        "prev_detail_exists": riga.get("detail_job_id") is not None,
        "prev_state": riga.get("state"),
        "prev_postal_code": riga.get("postal_code"),
        "prev_latitude": prev_lat,
        "prev_longitude": prev_lon,
        "prev_geo_da": prev_geo_da,
        "new_country": nuovo_c,
        "new_city": nuovo_city,
        "new_geoname_id": geoname_id,
        "new_geo_status": geo_status,
        "new_geo_snapshot_version": snap_version,
        "new_remote_scope": remote_scope,
        "new_dq_version": "3A.1" if resolver is not None else riga.get("dq_version"),
        "new_state": nuovo_stato,
        "new_postal_code": nuovo_cap,
        "new_latitude": lat,
        "new_longitude": lon,
        "new_geo_da": geo_da,
        "prev_profiled_at": riga.get("profiled_at"),
        "prev_tec_v1_at": riga.get("tec_v1_at"),
        "feed_country": feed_ok.country if feed_valido else None,
        "fascia_a_piena": bool(feed_valido or len(segmenti) >= 2),
    }


def _riga_da_tuple(t: tuple) -> dict:
    chiavi = (
        "id", "platform_id", "slug", "location", "city", "country",
        "geoname_id", "geo_status", "geo_snapshot_version", "remote_scope",
        "dq_version", "dq_normalized_at", "content_updated_at", "raw",
        "profiled_at", "tec_v1_at",
        "detail_job_id", "state", "postal_code", "latitude", "longitude", "geo_da",
    )
    return dict(zip(chiavi, t))


def _leggi_cursore(percorso: str) -> str:
    try:
        return json.loads(Path(percorso).read_text())["last_id"]
    except (OSError, ValueError, KeyError):
        return "00000000-0000-0000-0000-000000000000"


def _scrivi_cursore(percorso: str, last_id: str, batch_id: str) -> None:
    p = Path(percorso)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"last_id": last_id, "batch_id": batch_id,
                               "updated_at": dt.datetime.now(dt.UTC).isoformat()}))
    os.replace(tmp, p)


def _tabella_audit_presente(conn) -> bool:
    return conn.execute("SELECT to_regclass(%s)", (f"public.{TABELLA_AUDIT}",)).fetchone()[0] is not None


def _puo_vacuum(conn) -> bool:
    row = conn.execute("""
        SELECT pg_has_role(current_user, 'pg_maintain', 'member')
            OR pg_get_userbyid(relowner) = current_user
          FROM pg_class WHERE oid = 'public.ats_jobs'::regclass
    """).fetchone()
    return bool(row and row[0])


# Trigger attesi su ats_jobs/offerte_dettagli (migrazioni 0101/0103/0104/0117/
# 0122/0123). Il pre-volo rifiuta la scrittura se compare un trigger non
# atteso (possibile scrittore nascosto di code) o se manca uno atteso.
TRIGGER_ATTESI = {
    "ats_jobs": {
        "trg_valida_country",           # 0117: upper/trim + validazione iso_paesi
        "trg_riempi_posted_at",         # 0101/0117
        "trg_sanifica_posted_at_insert",  # 0101/0117
        "trg_ats_ciclo_vita_guardia",   # 0101/0117
        "trg_zz_content_updated",       # 0101/0117: content_updated_at -> /v1/changes
        "trg_wave3a_enrichment_invalidation",  # 0103/0117: azzera profiled_at/tec_v1_at
        "trg_tecnologie_ricerca_posted_at",    # 0117
        "trg_opensearch_jobs",          # 0117: outbox ricerca (con skip flag)
        "ats_jobs_export_raw_outbox",   # 0122, reso INERTE dalla 0123 (no-op)
    },
    "offerte_dettagli": {
        "trg_delta_dettagli",           # 0117: content_updated_at del job
        "trg_opensearch_dettagli",      # 0117: outbox ricerca
    },
}

# Colonne che fanno scattare trg_wave3a_enrichment_invalidation
# (BEFORE UPDATE OF, migrazione 0117): il secondo UPDATE G3 non deve
# toccarne nessuna, altrimenti il ripristino dei marcatori verrebbe
# riazzerato dal trigger.
COLONNE_TRIGGER_INVALIDAZIONE = {
    "title", "location", "country", "city", "salary_min", "salary_max",
    "salary_currency", "salary_period", "raw",
}

SQL_TRIGGER_LIVE = """
SELECT c.relname, t.tgname, p.prosrc
  FROM pg_trigger t
  JOIN pg_class c ON c.oid = t.tgrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_proc p ON p.oid = t.tgfoid
 WHERE n.nspname = 'public'
   AND c.relname = ANY(%s)
   AND NOT t.tgisinternal
 ORDER BY 1, 2
"""

SQL_SLOT_REPLICA = """
SELECT slot_name, active,
       xmin IS NOT NULL OR catalog_xmin IS NOT NULL AS trattiene_xmin,
       pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn) AS wal_retenuto_bytes
  FROM pg_replication_slots
 ORDER BY slot_name
"""

SQL_SLOT_REPLICA_SAFE = SQL_SLOT_REPLICA.replace(
    "FROM pg_replication_slots",
    ", safe_wal_size FROM pg_replication_slots")


def preflight_trigger_e_replica(conn, *, conferma: bool,
                                max_wal_slot_gb: float = 8.0) -> dict:
    """Pre-volo in sola lettura (15/12, precisazioni Giuseppe): nessuna coda
    nascosta su ats_jobs/offerte_dettagli e replica N5 in salute. Rifiuta la
    partenza con conferma=True se (a) compare un trigger non atteso, (b) il
    trigger dell'outbox Fast-Track non e' piu' inerte (la 0123 lo ha reso
    no-op: con 308k UPDATE riconsegnerebbe tutto alla coda), (c) uno slot
    replica trattiene xmin/catalog_xmin, (d) uno slot trattiene piu' di
    max_wal_slot_gb di WAL. In dry-run solo segnalato."""
    problemi = []
    attesi = {tab: set(v) for tab, v in TRIGGER_ATTESI.items()}
    trovati: dict[str, dict[str, str]] = {tab: {} for tab in attesi}
    for tabella, nome, corpo in conn.execute(
            SQL_TRIGGER_LIVE, (list(attesi),)).fetchall():
        trovati[tabella][nome] = corpo
        if nome not in attesi[tabella]:
            problemi.append(f"trigger non atteso su {tabella}: {nome}")
    for tabella, nomi in attesi.items():
        for nome in sorted(nomi - set(trovati[tabella])):
            problemi.append(f"trigger atteso assente su {tabella}: {nome}")
    corpo_outbox = trovati["ats_jobs"].get("ats_jobs_export_raw_outbox", "")
    outbox_inerte = "ats_jobs_export_outbox" not in corpo_outbox
    if not outbox_inerte:
        problemi.append(
            "outbox Fast-Track NON inerte: ats_jobs_export_raw_outbox "
            "riconsegnerebbe i job a ats_jobs_export_outbox (chi la svuota? "
            "il sidecar e' spento dal Gate 100K/200K, migrazione 0123)")
    try:
        righe_slot = conn.execute(SQL_SLOT_REPLICA_SAFE).fetchall()
        safe_disponibile = True
    except psycopg.errors.UndefinedColumn:
        righe_slot = [(s, a, x, w) for s, a, x, w in conn.execute(
            SQL_SLOT_REPLICA).fetchall()]
        safe_disponibile = False
    slot = []
    for riga in righe_slot:
        if safe_disponibile:
            nome, attivo, xmin, wal_bytes, safe = riga
            safe_gb = (safe / 1024**3) if safe is not None else None
        else:
            nome, attivo, xmin, wal_bytes = riga
            safe_gb = None
        gb = (wal_bytes or 0) / 1024**3
        slot.append({"slot": nome, "attivo": attivo, "trattiene_xmin": xmin,
                     "wal_retenuto_gb": round(gb, 3), "safe_wal_size_gb": safe_gb})
        if xmin:
            problemi.append(f"slot {nome} trattiene xmin/catalog_xmin: "
                            "il WAL non verrebbe riciclato")
        if gb > max_wal_slot_gb:
            problemi.append(f"slot {nome} trattiene {gb:.1f} GB di WAL "
                            f"(soglia {max_wal_slot_gb} GB)")
    esito = {"trigger_inattesi_o_mancanti_e_outbox_ok": not any(
                 "trigger" in p or "outbox" in p for p in problemi),
             "outbox_fast_track_inerte": outbox_inerte,
             "slot": slot,
             "safe_wal_size_disponibile": safe_disponibile,
             "problemi": problemi}
    if conferma and problemi:
        raise SystemExit("Pre-volo fallito, riparazione rifiutata: "
                         + "; ".join(problemi))
    return esito


def stima_wal_gb(conn, n_job: int, n_dettagli: int) -> dict:
    """Stima a secco del WAL: n_job UPDATE doppi su ats_jobs (geografia +
    ripristino marcatori, entrambi riscrivono la riga e TUTTI gli indici per
    il nuovo ctid; i TOAST non toccati non vengono riscritti) piu' n_dettagli
    upsert su offerte_dettagli. Larghezza media = (tabella + indici)/righe."""
    def larghezza(tabella: str) -> float:
        row = conn.execute("""
            SELECT (pg_relation_size(c.oid)
                    + COALESCE((SELECT sum(pg_relation_size(i.indexrelid))
                                  FROM pg_index i WHERE i.indrelid = c.oid), 0))
                   / NULLIF(GREATEST(c.reltuples, 1), 0)
              FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relname = %s
        """, (tabella,)).fetchone()
        return float(row[0]) if row and row[0] else 8000.0

    w_job = larghezza("ats_jobs")
    w_det = larghezza("offerte_dettagli")
    gb = (n_job * 2 * w_job + n_dettagli * w_det) / 1024**3
    return {
        "larghezza_media_ats_jobs_bytes": round(w_job),
        "larghezza_media_dettagli_bytes": round(w_det),
        "update_ats_jobs_stimati": n_job * 2,
        "upsert_dettagli_stimati": n_dettagli,
        "wal_stimato_gb": round(gb, 2),
        "nota": ("2 UPDATE/ats_jobs (geografia + ripristino marcatori); "
                 "larghezze da pg_relation_size/reltuples (indici inclusi, "
                 "TOAST escluso): margine reale +-50%."),
    }


def _riepilogo_aziende_e_ponte(conn, job_ids: list[str]) -> dict:
    """Conta a secco l'effetto a valle su aziende (dominante >=90%) e ponte."""
    if not job_ids:
        return {"aziende_candidate": 0, "aziende_da_rivalutare": 0}
    tenants = conn.execute("""
        SELECT DISTINCT platform_id, slug FROM ats_jobs WHERE id = ANY(%s::uuid[])
    """, (job_ids,)).fetchall()
    n_aziende = 0
    if tenants:
        pids = [t[0] for t in tenants]
        slugs = [t[1] for t in tenants]
        n_aziende = conn.execute("""
            SELECT count(*) FROM ats_companies
             WHERE (platform_id, slug) IN (
                 SELECT unnest(%s::text[]), unnest(%s::text[]))
               AND country_source = 'dominante annunci (>=90%%)'
        """, (pids, slugs)).fetchone()[0]
    return {
        "tenant_coinvolti": len(tenants),
        "aziende_con_country_da_dominante_da_rivalutare": n_aziende,
        "nota_ponte": ("ponte_ats._scadi_sparite scollega al giro successivo le jobs "
                       "il cui (family, country) non combacia piu' con ats_jobs; "
                       "_idonee le reimporta nel cluster giusto se fresche <=30 gg"),
    }


def carica_solo_chiavi(percorso: str) -> set[str]:
    """``--solo-chiavi``: job_id ammessi (uno per riga, ``#`` = commento);
    accetta anche file ``.gz``. Serve per la scrittura incrementale del
    sottoinsieme sicuro senza riscansionare tutto."""
    apri = gzip.open if percorso.endswith(".gz") else open
    with apri(percorso, "rt", encoding="utf-8") as f:
        return {riga.strip() for riga in f
                if riga.strip() and not riga.lstrip().startswith("#")}


def serve_raw_check(pid: str, loc: str | None, old_country: str | None) -> bool:
    """Filtro senza raw: cambio paese, oppure localita' non univoca (vuota,
    remota, segnaposto, singolo segmento o citta' omonima) su feed con paese
    strutturato. Se gia' risolve a un'unica citta' nel paese corrente, il raw
    non ha omonimie da sciogliere (es. «Detmold»->DE, «München»->DE)."""
    nuovo_c = geografia_pubblica(loc, old_country, None, None)["country"]
    if nuovo_c != old_country:
        return True
    if pid not in PID_CON_RAW:
        return False
    segmenti = GeoNamesResolver._segmenti(str(loc or "")) if loc else []
    if not loc or not loc.strip() or len(segmenti) <= 1:
        resolver = resolver_globale()
        if resolver is not None and segmenti:
            citta = resolver._citta(segmenti[0], None, None)
            if citta is not None and citta["country"] == old_country:
                return False
        return True
    return False


def riga_salvataggio(esito: dict, location: str | None,
                     paese_raw: str | None, stato_raw: str | None) -> dict:
    """Riga per --salva-righe: il minimo per pescare i campioni a mano e
    rifare i conteggi per regola SENZA rileggere il DB (giro 4, 15/12)."""
    return {
        "job_id": esito["job_id"],
        "regola": esito["regola"],
        "location": location,
        "paese_raw": paese_raw,
        "stato_raw": stato_raw,
        "prev_country": esito["prev_country"],
        "new_country": esito["new_country"],
        "prev_state": esito["prev_state"],
        "new_state": esito["new_state"],
        "prev_city": esito["prev_city"],
        "new_city": esito["new_city"],
    }


def _conta_riga(esito: dict, st: Counter, paesi_da: Counter, paesi_a: Counter,
                regole: Counter, coppie: Counter, ripristina_marcatori: bool) -> None:
    """Contatori di una riga PREPARATA: si chiamano solo sulle righe davvero
    scritte (conferma) o da scrivere (dry-run), mai sulle saltate."""
    if esito["prev_country"] not in SOSPETTE_44:
        st["fuori_44_sospetti"] += 1
    if esito["prev_state"] is not None and esito["new_state"] == esito["prev_state"]:
        st["regioni_conservate"] += 1
    if esito["prev_city"] is not None and esito["new_city"] == esito["prev_city"]:
        st["citta_conservate"] += 1
    if not esito["fascia_a_piena"]:
        st["fascia_a_solo_stato_singolo"] += 1
    paesi_da[esito["prev_country"]] += 1
    paesi_a[esito["new_country"]] += 1
    regole[esito["regola"]] += 1
    coppie[(esito["prev_country"], esito["new_country"])] += 1
    if esito["new_country"] is None:
        st["a_non_risolto"] += 1
    if esito["prev_detail_exists"] and (
            esito["prev_state"] != esito["new_state"]
            or esito["prev_latitude"] != esito["new_latitude"]
            or esito["prev_longitude"] != esito["new_longitude"]
            or esito["prev_geo_da"] != esito["new_geo_da"]):
        st["dettagli_da_aggiornare"] += 1
    if ripristina_marcatori and (
            esito["prev_profiled_at"] is not None
            or esito["prev_tec_v1_at"] is not None):
        st["marcatori_da_ripristinare"] += 1


def ripara(dsn: str, *, lotto: int = 1000, conferma: bool = False,
           annulla: bool = False, pausa_ms: int = 100, finestra: str = "08:00-22:30",
           cursore: str = CURSORE_DEFAULT, limite: int | None = None,
           ripristina_marcatori: bool = True,
           conserva_coerenti: bool = True,
           max_wal_slot_gb: float = 8.0,
           salva_righe: str | None = None,
           salva_varianti: str | None = None,
           solo_chiavi: set[str] | None = None,
           batch: str | None = None,
           _senza_piano_solo_test: bool = False) -> dict:
    if not 1000 <= lotto <= 2000:
        raise ValueError("lotto deve essere fra 1000 e 2000")
    if annulla and conferma and not batch:
        raise SystemExit("--annulla --conferma richiede --batch: si annulla un batch alla volta")
    if conferma and not conserva_coerenti:
        raise SystemExit("--no-conserva-coerenti salta la classificazione: vietato con --conferma")
    if salva_righe and conferma:
        raise ValueError("--salva-righe e' pensato per il dry-run: in "
                         "--conferma l'audit e' la fonte dei campioni")
    if salva_varianti and conferma:
        raise ValueError("--salva-varianti e' pensato per il dry-run")
    if conferma and not annulla and not _senza_piano_solo_test:
        raise SystemExit("--conferma scrive solo da un piano: usare --piano e --sha256 "
                         "(applica_piano), non il ricalcolo")
    bloccanti = processi_bloccanti()
    if bloccanti and conferma:
        raise SystemExit(f"Job in corso, riparazione rifiutata: {bloccanti}")
    if bloccanti:
        log.warning("Job in corso (in dry-run proseguo in sola lettura): %s", bloccanti)

    fh_righe = None
    if salva_righe:
        percorso = Path(salva_righe)
        percorso.parent.mkdir(parents=True, exist_ok=True)
        # il file resta aperto per tutta la scansione: chiuso nel finally di
        # ripara() insieme alla connessione (indentare tutto il corpo in un
        # with renderebbe il diff illeggibile).
        fh_righe = gzip.open(percorso, "wt", encoding="utf-8")  # noqa: SIM115
        log.info("Righe di fascia A in dry-run -> %s", percorso)
    fh_varianti = None
    cache_sf: dict = {}
    cache_serve: dict[tuple[bool, str | None, str | None], bool] = {}
    conteggio_no_raw: Counter = Counter()
    if salva_varianti:
        percorso_v = Path(salva_varianti)
        percorso_v.parent.mkdir(parents=True, exist_ok=True)
        fh_varianti = gzip.open(percorso_v, "wt", encoding="utf-8")  # noqa: SIM115
        log.info("Varianti valutate (fascia A + non + senza raw) -> %s", percorso_v)

    registro_geo: dict = {}
    st = Counter()
    t0 = time.time()
    paesi_da = Counter()
    paesi_a = Counter()
    regole = Counter()
    coppie = Counter()
    conn = psycopg.connect(dsn, autocommit=True)
    try:
        if not conferma:
            conn.execute("SET default_transaction_read_only = on")
        conn.execute("SET statement_timeout = '60s'")
        if conferma and conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            raise SystemExit("Connessione con transazione gia' aperta: rifiutata")
        if not _tabella_audit_presente(conn):
            msg = f"Tabella {TABELLA_AUDIT} assente: applicare prima migrations/0137"
            if conferma:
                raise SystemExit(msg)
            log.warning("%s (in dry-run proseguo senza scrivere)", msg)
        versione_snapshot = None
        resolver = resolver_globale()
        if resolver is not None:
            versione_snapshot = resolver.version
        elif not annulla:
            raise SystemExit(
                "Snapshot GeoNames non configurato (NIVULT_GEONAMES_SNAPSHOT): "
                "senza resolver la riparazione sarebbe un no-op silenzioso")

        esito_preflight = preflight_trigger_e_replica(
            conn, conferma=conferma, max_wal_slot_gb=max_wal_slot_gb)
        if esito_preflight["problemi"]:
            log.warning("Pre-volo trigger/replica: %s", esito_preflight["problemi"])
        else:
            log.info("Pre-volo trigger/replica ok: %s",
                     [(s["slot"], s["wal_retenuto_gb"]) for s in esito_preflight["slot"]])

        if annulla:
            if conferma:
                # la prova in sola lettura non vale piu' da quando si scrive
                Path(str(cursore) + ".piano.prova").unlink(missing_ok=True)
            esito_annulla = _annulla(conn, lotto=lotto, conferma=conferma, pausa_ms=pausa_ms,
                                     finestra=finestra, st=st, t0=t0, batch=batch)
            esito_annulla["preflight"] = esito_preflight
            return esito_annulla

        last_id = _leggi_cursore(cursore) if conferma else "00000000-0000-0000-0000-000000000000"
        batch_id = str(uuid.uuid4())
        job_ids_cambiati: list[str] = []
        while True:
            if conferma and not nella_finestra(dt.datetime.now(dt.UTC), finestra):
                log.warning("Fuori finestra %s UTC: stop pulito al cursore %s", finestra, last_id)
                break
            if limite is not None and st["viste"] >= limite:
                break
            righe = conn.execute(SQL_CANDIDATI, (last_id, lotto)).fetchall()
            if not righe:
                break
            last_id = str(righe[-1][0])
            st["viste"] += len(righe)
            cand_ids = []
            for jid, pid, loc, _city, old_country in righe:
                if solo_chiavi is not None and str(jid) not in solo_chiavi:
                    continue
                chiave_serve = (pid in PID_CON_RAW, loc, old_country)
                serve = cache_serve.get(chiave_serve)
                if serve is None:
                    serve = serve_raw_check(pid, loc, old_country)
                    cache_serve[chiave_serve] = serve
                if fh_varianti is not None:
                    if loc not in cache_sf:
                        cache_sf[loc] = resolver.resolve_con_evidenza(loc)
                    if not serve:
                        conteggio_no_raw[(loc, old_country)] += 1
                if serve:
                    cand_ids.append(str(jid))
            st["candidate_da_raw"] += len(cand_ids)
            preparati = []
            if cand_ids:
                complete = conn.execute(SQL_RIGHE_PER_ID, (cand_ids,)).fetchall()
                for t in complete:
                    riga = _riga_da_tuple(t)
                    geo_eff = None
                    if fh_varianti is not None:
                        geo_eff = geografia_pubblica(
                            riga.get("location"), riga.get("country"),
                            riga.get("state"), riga.get("city"), raw=riga.get("raw"))
                    esito = valuta_fascia_a(riga, versione_snapshot, contatori=st, _geo=geo_eff,
                                            conserva_coerenti=conserva_coerenti,
                                            _registro=registro_geo)
                    if fh_varianti is not None:
                        rc_v, rs_v, _ = geo_dichiarata_raw(riga.get("raw"))
                        res_sf, ev_sf = cache_sf[riga.get("location")]
                        fh_varianti.write(json.dumps({
                            "tipo": "candidato",
                            "job_id": str(riga["id"]),
                            "location": riga.get("location"),
                            "paese_raw": rc_v, "stato_raw": rs_v,
                            "old_db": riga.get("country"),
                            "sf_c": res_sf.country if res_sf else None,
                            "sf_s": res_sf.state if res_sf else None,
                            "sf_city": res_sf.city if res_sf else None,
                            "sf_status": res_sf.status if res_sf else "unresolved",
                            "sf_evidenza": ev_sf,
                            "eff_c": geo_eff.get("country"),
                            "eff_s": geo_eff.get("state"),
                            "eff_city": geo_eff.get("city"),
                            "motivo_salto": geo_eff.get("motivo_salto"),
                            "fascia_a": esito is not None,
                            "regola": esito["regola"] if esito else None,
                            "new_country": esito["new_country"] if esito else None,
                            "new_state": esito["new_state"] if esito else None,
                            "new_city": esito["new_city"] if esito else None,
                        }, ensure_ascii=False, default=str) + "\n")
                    if esito is None:
                        continue
                    st["fascia_a"] += 1
                    if fh_righe is not None:
                        rc_r, rs_r, _rc = geo_dichiarata_raw(riga.get("raw"))
                        fh_righe.write(json.dumps(
                            riga_salvataggio(esito, riga.get("location"),
                                             rc_r, rs_r),
                            ensure_ascii=False, default=str) + "\n")
                    preparati.append(esito)

            if preparati and conferma:
                bloccanti = processi_bloccanti()
                if bloccanti:
                    raise SystemExit(f"Job partito durante la riparazione: stop: {bloccanti}")
                ids = [p["job_id"] for p in preparati]
                for tentativo in range(5):
                    st_t: Counter = Counter()
                    try:
                        with conn.transaction():
                            # Giro 6: niente attesa fsync a commit di lotto
                            # (vale solo per questo lotto; il dry-run non
                            # arriva mai qui). WAL identico, replica N5 non
                            # toccata: al massimo perde l'ack del commit.
                            conn.execute("SET LOCAL synchronous_commit = 'off'")
                            sbloccate = {str(r[0]) for r in conn.execute(
                                SQL_LOCK_LOTTO, (ids,)).fetchall()}
                            scrivibili = [p for p in preparati if p["job_id"] in sbloccate]
                            st_t["saltate_lock"] += len(preparati) - len(scrivibili)
                            scritte = [p for p in scrivibili if scrivi_riga(
                                conn, p, st_t, ripristina_marcatori=ripristina_marcatori)]
                        st.update(st_t)  # solo dopo il commit: un retry non riconta
                        break
                    except psycopg.errors.DeadlockDetected:
                        time.sleep(1 + 2 * tentativo)
                else:
                    raise RuntimeError("deadlock persistente sul lotto")
            if conferma:
                # contatori solo sulle righe davvero scritte (giro 6)
                preparati = scritte if preparati else []
            for esito in preparati:
                _conta_riga(esito, st, paesi_da, paesi_a, regole, coppie,
                            ripristina_marcatori)
            st["riparate" if conferma else "da_riparare"] += len(preparati)
            job_ids_cambiati.extend(p["job_id"] for p in preparati)
            if conferma:
                _scrivi_cursore(cursore, last_id, batch_id)
            if st["viste"] % 100_000 < lotto:
                log.info("progresso: %s (%.0f s)", dict(st), time.time() - t0)
            if pausa_ms and conferma:
                time.sleep(pausa_ms / 1000)

        if fh_varianti is not None:
            for (loc, old_db), n in conteggio_no_raw.items():
                res_sf, ev_sf = cache_sf[loc]
                fh_varianti.write(json.dumps({
                    "tipo": "no_raw", "location": loc, "old_db": old_db, "n": n,
                    "sf_c": res_sf.country if res_sf else None,
                    "sf_s": res_sf.state if res_sf else None,
                    "sf_city": res_sf.city if res_sf else None,
                    "sf_status": res_sf.status if res_sf else "unresolved",
                    "sf_evidenza": ev_sf,
                }, ensure_ascii=False) + "\n")

        esito_cascata = _riepilogo_aziende_e_ponte(conn, job_ids_cambiati)
        wal = stima_wal_gb(conn, st["riparate" if conferma else "da_riparare"],
                           st["dettagli_da_aggiornare"])
        vacuum_eseguito = False
        if conferma and not annulla and _puo_vacuum(conn):
            conn.execute("VACUUM (ANALYZE) public.ats_jobs")
            conn.execute("VACUUM (ANALYZE) public.offerte_dettagli")
            vacuum_eseguito = True
        elif conferma:
            log.warning("Ruolo senza privilegio VACUUM: segnalato, nessun GRANT manuale")
    finally:
        if fh_righe is not None:
            fh_righe.close()
        if fh_varianti is not None:
            fh_varianti.close()
        conn.close()

    matrice = [{"da": a, "a": b, "offerte": n} for (a, b), n in coppie.most_common(40)]
    return {
        "modalita": "conferma" if conferma else ("annulla_dry_run" if annulla else "dry_run"),
        "secondi": round(time.time() - t0, 1),
        "conteggi": dict(st),
        "da_paese": dict(paesi_da.most_common()),
        "a_paese": dict(paesi_a.most_common()),
        "regole": dict(regole.most_common()),
        "matrice_top40": matrice,
        "valori_geo_tolti_dubbi_top30": {
            k: [[list(v), n] for v, n in c.most_common(30)] for k, c in registro_geo.items()},
        "updated_stimati_v1_changes": st["riparate" if conferma else "da_riparare"],
        "g3_ripristino_marcatori": {
            "attivo": ripristina_marcatori,
            "secondo_update": "SQL_RIPRISTINA_MARCATORI nella stessa transazione "
                              "(il trigger BEFORE riazzererebbe un ripristino "
                              "nello stesso statement)",
            "trigger_verificato_solo_a_leggere": (
                "trg_wave3a_enrichment_invalidation e' BEFORE UPDATE OF title, "
                "location, country, city, salary*, raw: il secondo UPDATE "
                "(solo profiled_at/tec_v1_at) non rientra nella lista e non "
                "scatta; trg_zz_content_updated idem; trg_opensearch_jobs "
                "scatta con diff vuoto. Da provare su UNA riga in transazione "
                "con ROLLBACK al momento della scrittura autorizzata."),
            "marcatori_da_ripristinare": st["marcatori_da_ripristinare"],
            "marcatori_ripristinati": st["marcatori_ripristinati"],
            "cosa_resterebbe_stantio": (
                "profilo: input coalesce(location, city) + raw; location e raw "
                "non cambiano -> nulla di stale salvo righe con location NULL "
                "dove entra la colonna city (remote/hybrid potrebbe derivare "
                "dal vecchio testo); seniority/skills da titolo+descrizione "
                "(invariati). tec_v1: solo testo del raw -> nulla di stale."),
        },
        "preflight": esito_preflight,
        "wal_stima": wal,
        "cascata": {
            **esito_cascata,
            "vacuum_eseguito": vacuum_eseguito,
            "stipendi_benchmark": "ricalcolare con python -m nivult.ats.benchmark_salari; "
                                  "salary_estimate_* sono calcolate all'export/API da stipendi_benchmark",
            "golden": "build shadow successivo rilegge ats_companies.country e riemette i claim ats",
        },
    }


RITENTABILI = (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled,
               psycopg.errors.DeadlockDetected)
# Lotto dell'applicazione del piano: 100 righe = 100 SAVEPOINT da pochi ms
# (stima < 1 s per lotto); lock_timeout 400 ms sul singolo statement: il cron
# di dettagli, che scrive offerte_dettagli e poi ats_jobs.dettagli_at in
# autocommit, aspetta al massimo un lotto.
LOTTO_PIANO = 100
LOTTO_ANNULLA = 200
# 400 ms < deadlock_timeout (1 s): a un conflitto di lock con il cron di
# dettagli (che prende offerte_dettagli e poi ats_jobs, noi l'inverso) scade
# SEMPRE il nostro lock_timeout prima che Postgres cerchi il deadlock, quindi
# la vittima siamo noi e mai il cron.
LOCK_TIMEOUT_PIANO_MS = 400
MAX_PASSATE_RITENTA = 3


def _batch_aperti(conn) -> list[dict]:
    return [{"batch_id": str(r[0]), "righe_aperte": r[1]} for r in conn.execute(
        f"SELECT batch_id, count(*) FROM {TABELLA_AUDIT} WHERE rolled_back_at IS NULL "
        "GROUP BY batch_id ORDER BY min(repaired_at), batch_id").fetchall()]


def _annulla_lotto(conn, ids: list[str], st: Counter, batch: str | None) -> list[str]:
    """Un lotto di annullamento in UNA transazione, con SKIP LOCKED: le righe
    (job o dettaglio) tenute da altri si saltano e si ritornano per un nuovo
    tentativo. Ritorna gli id saltati per lock."""
    saltate: list[str] = []
    with conn.transaction():
        conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_PIANO_MS}ms'")
        liberi = [str(r[0]) for r in conn.execute(
            "SELECT id FROM ats_jobs WHERE id = ANY(%s::uuid[]) "
            "ORDER BY id FOR UPDATE SKIP LOCKED", (ids,)).fetchall()]
        esistono = {str(r[0]) for r in conn.execute(
            "SELECT job_id FROM offerte_dettagli WHERE job_id = ANY(%s::uuid[])",
            (liberi,)).fetchall()}
        det_liberi = {str(r[0]) for r in conn.execute(
            "SELECT job_id FROM offerte_dettagli WHERE job_id = ANY(%s::uuid[]) "
            "ORDER BY job_id FOR UPDATE SKIP LOCKED", (liberi,)).fetchall()}
        proc = [j for j in liberi if j not in esistono or j in det_liberi]
        presi = set(proc)
        non_liberi = [j for j in ids if j not in set(liberi)]
        presenti = {str(r[0]) for r in conn.execute(
            "SELECT id FROM ats_jobs WHERE id = ANY(%s::uuid[])", (non_liberi,)).fetchall()}
        assenti = [j for j in non_liberi if j not in presenti]
        sparite = set(assenti)
        saltate = [j for j in ids if j not in presi and j not in sparite]
        idonee = conn.execute(SQL_ROLLBACK_IDONEE, (proc,)).fetchall() if proc else []
        ok = [str(r[0]) for r in idonee]
        n_det = sum(1 for r in idonee if r[1])
        n_job = n_det_fatti = 0
        if ok:
            # marcatori correnti: il trigger wave3a li azzera al cambio
            # di country/city; si rimettono come fa la scrittura
            marc = conn.execute("SELECT id, profiled_at, tec_v1_at FROM ats_jobs "
                                "WHERE id = ANY(%s::uuid[])", (ok,)).fetchall()
            n_job = conn.execute(SQL_ROLLBACK_JOB, (ok,)).rowcount
            with conn.cursor() as cur:
                cur.executemany(SQL_RIPRISTINA_MARCATORI, [
                    {"job_id": r[0], "prev_profiled_at": r[1], "prev_tec_v1_at": r[2]}
                    for r in marc if r[1] is not None or r[2] is not None])
            n_det_fatti = (conn.execute(SQL_ROLLBACK_DETTAGLIO, (ok,)).rowcount
                           + conn.execute(SQL_ROLLBACK_DETTAGLIO_INSERITO, (ok,)).rowcount
                           + conn.execute(SQL_ROLLBACK_DETTAGLIO_ARRICCHITO, (ok,)).rowcount)
            if n_job != len(ok) or n_det_fatti != n_det:
                raise RuntimeError(
                    f"annullamento incoerente: job {n_job}/{len(ok)}, "
                    f"dettagli {n_det_fatti}/{n_det}: lotto NON annullato")
            conn.execute(f"""
                UPDATE {TABELLA_AUDIT} SET rolled_back_at = now()
                 WHERE job_id = ANY(%s::uuid[]) AND rolled_back_at IS NULL
                   AND (%s::uuid IS NULL OR batch_id = %s::uuid)
            """, (ok, batch, batch))
        if assenti:
            # job spariti da ats_jobs: nulla da ripristinare, l'audit si chiude.
            # Anche il dettaglio e' sparito con loro: offerte_dettagli.job_id e'
            # PRIMARY KEY REFERENCES ats_jobs(id) ON DELETE CASCADE
            # (migrations/0117_ats_runtime_consolidation.sql:1440), quindi non
            # resta un dettaglio orfano da ripristinare dai prev_*.
            conn.execute(f"""
                UPDATE {TABELLA_AUDIT} SET rolled_back_at = now()
                 WHERE job_id = ANY(%s::uuid[]) AND rolled_back_at IS NULL
                   AND (%s::uuid IS NULL OR batch_id = %s::uuid)
            """, (assenti, batch, batch))
    st["annulla_job_assenti"] += len(assenti)     # solo dopo il commit del lotto
    if len(ok) < len(proc):
        st["rollback_non_ripristinati"] += len(proc) - len(ok)
        log.warning("Annullamento: %s righe NON ripristinate (restano aperte "
                    "nell'audit: job o dettaglio cambiati dopo la riparazione)",
                    len(proc) - len(ok))
    st["rollback_eseguiti"] += n_job
    st["rollback_dettagli"] += n_det_fatti
    return saltate


def _annulla(conn, *, lotto: int, conferma: bool, pausa_ms: int,
             finestra: str, st: Counter, t0: float, batch: str | None = None) -> dict:
    if not _tabella_audit_presente(conn):
        raise SystemExit(f"Tabella {TABELLA_AUDIT} assente: nulla da annullare")
    if not conferma:
        # elenco dei batch aperti con i conteggi; con --batch anche le righe
        # che oggi sarebbero davvero annullabili
        out = {"modalita": "annulla_dry_run", "batch_aperti": _batch_aperti(conn),
               "secondi": round(time.time() - t0, 1), "conteggi": dict(st)}
        if batch:
            last_id = "00000000-0000-0000-0000-000000000000"
            while True:
                righe = conn.execute(f"""
                    SELECT job_id FROM {TABELLA_AUDIT}
                     WHERE rolled_back_at IS NULL AND job_id > %s
                       AND (%s::uuid IS NULL OR batch_id = %s::uuid)
                     ORDER BY job_id LIMIT %s
                """, (last_id, batch, batch, lotto)).fetchall()
                if not righe:
                    break
                ids = [str(r[0]) for r in righe]
                last_id = ids[-1]
                st["audit_esaminati"] += len(ids)
                st["rollback_possibili"] += len(
                    conn.execute(SQL_ROLLBACK_IDONEE, (ids,)).fetchall())
            out["conteggi"] = dict(st)
        return out
    lotto = min(lotto, LOTTO_ANNULLA)
    last_id = "00000000-0000-0000-0000-000000000000"
    saltate_tot: list[str] = []
    interrotto = False
    while True:
        if not nella_finestra(dt.datetime.now(dt.UTC), finestra):
            interrotto = True
            break
        righe = conn.execute(f"""
            SELECT job_id FROM {TABELLA_AUDIT}
             WHERE rolled_back_at IS NULL AND job_id > %s
               AND (%s::uuid IS NULL OR batch_id = %s::uuid)
             ORDER BY job_id LIMIT %s
        """, (last_id, batch, batch, lotto)).fetchall()
        if not righe:
            break
        ids = [str(r[0]) for r in righe]
        last_id = ids[-1]
        st["audit_esaminati"] += len(ids)
        try:
            saltate_tot.extend(_annulla_lotto(conn, ids, st, batch))
        except RITENTABILI as e:
            # lotto intero tornato indietro: resta aperto e si ritenta
            st[f"annulla_lotti_rinviati_{type(e).__name__}"] += 1
            saltate_tot.extend(ids)
        if pausa_ms:
            time.sleep(pausa_ms / 1000)
    st["annulla_righe_saltate_lock"] += len(saltate_tot)
    passate = 0
    while saltate_tot and passate < MAX_PASSATE_RITENTA:
        if not nella_finestra(dt.datetime.now(dt.UTC), finestra):
            interrotto = True
            break
        passate += 1
        time.sleep(1 + passate)
        prossime: list[str] = []
        for i in range(0, len(saltate_tot), lotto):
            pezzo = saltate_tot[i:i + lotto]
            try:
                prossime.extend(_annulla_lotto(conn, pezzo, st, batch))
            except RITENTABILI as e:
                st[f"annulla_lotti_rinviati_{type(e).__name__}"] += 1
                prossime.extend(pezzo)
        saltate_tot = prossime
    completo = not interrotto and not saltate_tot
    if interrotto:
        messaggio = ("ANNULLAMENTO INTERROTTO dalla finestra oraria: NON completo, le righe "
                     "restanti sono ancora aperte nell'audit; rilanciare dentro la finestra")
    elif saltate_tot:
        messaggio = (f"ANNULLAMENTO NON completo: {len(saltate_tot)} righe ancora tenute da "
                     "altri dopo i tentativi; rilanciare")
    else:
        messaggio = "annullamento completo"
    log.info(messaggio)
    return {"modalita": "annulla_conferma", "batch_id": batch, "completo": completo,
            "messaggio": messaggio,
            "secondi": round(time.time() - t0, 1), "righe_ancora_saltate": len(saltate_tot),
            "passate_ritenta": passate, "conteggi": dict(st)}


# --- Giro 8: esclusioni del capocantiere (G) --------------------------------
_RE_PEZZI_G = re.compile(r"[,/|;()]+|\s+(?:or|and|o|et|und|y|ou|oder)\s+", re.IGNORECASE)
_SIGLE_USA = frozenset({"US", "USA", "U.S.", "U.S.A.", "UNITED STATES",
                        "UNITED STATES OF AMERICA"})


def _pezzi_g(loc: str) -> list[str]:
    return [p.strip(" .-…") for p in _RE_PEZZI_G.split(loc) if p and p.strip(" .-…")]


def esclusione_giro8(resolver, location: str | None, vecchio: str | None,
                     nuovo: str | None, *, feed_valido: bool = False) -> str | None:
    """Motivo per cui la riga esce dal piano (None = resta).

    1. la localita' porta la sigla del paese VECCHIO come pezzo a se' subito
       dopo uno stato di quel paese, per nome o per sigla maiuscola: GeoNames
       non conosce le sigle brasiliane («Sao Paulo JK, SP, BR, +2 more»);
    2. GB->US senza stato USA ne' sigla US («North Wales», «Talacre, North Wales»),
       solo senza paese valido nel feed: dove il feed dichiara US la prova c'e';
    3. due paesi diversi nominati per esteso e il vecchio e' fra loro
       («Barcelona, Spain or Amsterdam, Netherlands»). Un nome di paese
       seguito da uno stato del paese nuovo e' una citta' («Denmark, WI»).
    """
    if not location or not vecchio or not nuovo:
        return None
    pezzi = _pezzi_g(location)
    for i in range(1, len(pezzi)):
        if pezzi[i].upper() == vecchio.upper() and (
                re.fullmatch(r"[A-Z]{2,3}", pezzi[i - 1])  # «SP»: sigla di stato
                or resolver._stato(pezzi[i - 1], vecchio)):
            return "sigla_vecchio_dopo_stato"
    if vecchio == "GB" and nuovo == "US" and not feed_valido:
        fini = [t.strip() for p in pezzi for t in re.split(r"\s*-\s*|\s+", p)] + pezzi
        if not any(t.upper() in _SIGLE_USA or resolver._stato(t, "US") for t in fini if t):
            return "gb_us_senza_stato_usa"
    paesi = set()
    for i, p in enumerate(pezzi):
        if len(p) <= 3:
            continue
        r = risolvi_paese(p)
        if r is None or r.status != "resolved":
            continue
        if i + 1 < len(pezzi) and resolver._stato(pezzi[i + 1], nuovo):
            continue
        paesi.add(r.country)
    if len(paesi) >= 2 and vecchio in paesi:
        return "due_paesi_vecchio_fra_loro"
    return None


# --- Giro 8: si applica un PIANO, non un ricalcolo ---------------------------
def sha256_file(percorso: str | Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(percorso, "rb") as f:
        for blocco in iter(lambda: f.read(1 << 20), b""):
            h.update(blocco)
    return h.hexdigest()


def verifica_piano(percorso: str, sha_atteso: str | None) -> list[dict]:
    """Hash e numero di righe del piano, PRIMA di aprire la connessione."""
    if not percorso or not sha_atteso:
        raise SystemExit("--conferma richiede --piano e --sha256")
    p = Path(percorso)
    sha = sha256_file(p)
    if sha != sha_atteso.strip().lower():
        raise SystemExit(f"sha256 del piano {sha} diverso da quello atteso: fermo")
    meta = json.loads(Path(str(p) + ".meta.json").read_text(encoding="utf-8"))
    if meta.get("sha256") != sha:
        raise SystemExit("sha256 del piano diverso dal suo meta: fermo")
    with gzip.open(p, "rt", encoding="utf-8") as f:
        voci = [json.loads(r) for r in f if r.strip()]
    if len(voci) != meta.get("righe"):
        raise SystemExit(f"righe del piano {len(voci)} != meta {meta.get('righe')}: fermo")
    ids = [v["job_id"] for v in voci]
    if len(set(ids)) != len(ids) or ids != sorted(ids):
        raise SystemExit("piano con job_id duplicati o non ordinati: fermo")
    return voci


def _leggi_cursore_piano(percorso: str, sha: str) -> dict:
    p = Path(percorso)
    if not p.exists():
        return {"piano_sha256": sha, "indice": 0, "ritenta": []}
    cur = json.loads(p.read_text())
    if cur.get("piano_sha256") != sha:
        raise SystemExit(f"cursore {percorso} legato a un altro piano "
                         f"({cur.get('piano_sha256')}): fermo")
    return cur


def _scrivi_storico_durevole(percorso: str, righe: list[str]) -> None:
    """Storico degli audit sovrascritti: flush + fsync PRIMA del commit del
    lotto, cosi' un crollo non puo' lasciare scritto il lotto e perso lo
    storico. Al peggio il file ha righe di un lotto poi annullato (innocue)."""
    if not righe:
        return
    with open(percorso, "a", encoding="utf-8") as fh:
        fh.writelines(s + "\n" for s in righe)
        fh.flush()
        os.fsync(fh.fileno())


def _scrivi_cursore_piano(percorso: str, cur: dict) -> None:
    p = Path(percorso)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur))
    tmp.replace(p)


SQL_LOCK_JOB_UNO = """
SELECT id FROM ats_jobs WHERE id = %s AND expired_at IS NULL FOR UPDATE
"""
SQL_LOCK_DETTAGLIO_UNO = "SELECT job_id FROM offerte_dettagli WHERE job_id = %s FOR UPDATE"
SQL_AUDIT_UNO = f"""
SELECT rolled_back_at IS NULL, row_to_json(a)::text
  FROM {TABELLA_AUDIT} a WHERE job_id = %s FOR UPDATE
"""
_CAMPI_PIANO = (("country", "country"), ("state", "state"), ("city", "city"))


def applica_riga_piano(conn, voce: dict, versione_snapshot: str | None, batch_id: str,
                       st: Counter, storico: list, *, ripristina_marcatori: bool = True) -> str:
    """Una riga del piano in un SAVEPOINT. Errori di lock/deadlock risalgono
    (savepoint gia' annullato) e il chiamante la rinvia."""
    jid = voce["job_id"]
    with conn.transaction():
        if conn.execute(SQL_LOCK_JOB_UNO, (jid,)).fetchone() is None:
            return "saltata_non_attiva"
        conn.execute(SQL_LOCK_DETTAGLIO_UNO, (jid,))
        aud = conn.execute(SQL_AUDIT_UNO, (jid,)).fetchone()
        # rilettura completa a riga bloccata (raw, geoname_id, geo_status,
        # remote_scope, dq_* compresi): l'UPDATE e' condizionato su tutti
        riga = _riga_da_tuple(conn.execute(SQL_RIGHE_PER_ID, ([jid],)).fetchone())
        prima = voce["prima"]
        if aud is not None and aud[0]:
            # audit aperto: gia' applicata da QUESTO piano se l'audit e la riga
            # viva coincidono col «dopo»; altrimenti e' di un altro tipo
            nuovo = json.loads(aud[1])
            dopo_v = voce["dopo"]
            if all(nuovo.get(f"new_{c}") == dopo_v.get(k) and riga.get(c) == dopo_v.get(k)
                   for k, c in _CAMPI_PIANO):
                return "gia_applicata"
            return "saltata_audit_aperto"
        if any(riga.get(c) != prima.get(k) for k, c in _CAMPI_PIANO):
            return "saltata_prima_diverso"
        esito = valuta_fascia_a(riga, versione_snapshot, conserva_coerenti=True)
        dopo = voce["dopo"]
        if esito is None or any(esito.get(f"new_{c}") != dopo.get(k) for k, c in _CAMPI_PIANO):
            return "saltata_dopo_diverso"
        esito["batch_id"] = batch_id
        if not scrivi_riga(conn, esito, st, ripristina_marcatori=ripristina_marcatori):
            return "saltata_concorrenza"
        if aud is not None:
            storico.append(aud[1])
        return "scritta"


def _prova_piano(conn, voci: list[dict], sha: str, versione: str | None, cursore: str,
                 lotto: int, t0: float, ricomincia: bool = False) -> dict:
    """Prova in SOLA LETTURA di un piano: confronta ogni voce con la riga viva,
    senza lock e senza scrivere (la connessione e' read-only), a lotti, con
    ripresa legata allo sha del piano (file `<cursore>.prova`, mai sul DB).
    Conteggi: da_scrivere, saltata_prima_diverso, saltata_dopo_diverso,
    gia_applicata (audit aperto con new_* = dopo del piano e riga viva = dopo),
    saltata_audit_aperto (audit aperto di altro tipo), inesistenti (non piu'
    attiva o sparita). `ricomincia` scarta il cursore di prova."""
    prova = Path(str(cursore) + ".prova")
    if ricomincia:
        prova.unlink(missing_ok=True)
    cur = {"piano_sha256": sha, "indice": 0, "conteggi": {}}
    if prova.exists():
        vecchio = json.loads(prova.read_text())
        if vecchio.get("piano_sha256") != sha:
            raise SystemExit(f"cursore di prova {prova} legato a un altro piano: fermo")
        if vecchio.get("indice", 0) < len(voci):    # a fine piano si riparte da zero
            cur = vecchio
    st = Counter(cur["conteggi"])
    for i in range(cur["indice"], len(voci), lotto):
        pezzo = voci[i:i + lotto]
        ids = [v["job_id"] for v in pezzo]
        vive = {str(t[0]): _riga_da_tuple(t)
                for t in conn.execute(SQL_RIGHE_PER_ID, (ids,)).fetchall()}
        aperti = {str(r[0]): {"country": r[1], "state": r[2], "city": r[3]}
                  for r in conn.execute(
            f"SELECT job_id, new_country, new_state, new_city FROM {TABELLA_AUDIT}"
            " WHERE job_id = ANY(%s::uuid[]) AND rolled_back_at IS NULL", (ids,)).fetchall()}
        for v in pezzo:
            riga = vive.get(v["job_id"])
            if riga is None:
                st["inesistenti"] += 1
            elif v["job_id"] in aperti:
                a = aperti[v["job_id"]]
                if all(a[k] == v["dopo"].get(k) and riga.get(c) == v["dopo"].get(k)
                       for k, c in _CAMPI_PIANO):
                    st["gia_applicata"] += 1
                else:
                    st["saltata_audit_aperto"] += 1
            elif any(riga.get(c) != v["prima"].get(k) for k, c in _CAMPI_PIANO):
                st["saltata_prima_diverso"] += 1
            else:
                esito = valuta_fascia_a(riga, versione, conserva_coerenti=True)
                if esito is None or any(esito.get(f"new_{c}") != v["dopo"].get(k)
                                        for k, c in _CAMPI_PIANO):
                    st["saltata_dopo_diverso"] += 1
                else:
                    st["da_scrivere"] += 1
        cur = {"piano_sha256": sha, "indice": i + len(pezzo), "conteggi": dict(st)}
        _scrivi_cursore_piano(str(prova), cur)
    return {"modalita": "piano_dry_run", "conteggi": dict(st), "righe": len(voci),
            "secondi": round(time.time() - t0, 1)}


def applica_piano(dsn: str, piano: str, sha256: str | None, *, conferma: bool,
                  cursore: str, lotto: int = LOTTO_PIANO, pausa_ms: int = 100,
                  finestra: str = "08:00-22:30", ripristina_marcatori: bool = True,
                  controlla_ambiente: bool = True, ricomincia_prova: bool = False,
                  riapplica_dopo_annullamento: bool = False,
                  accetta_non_ripristinate: bool = False) -> dict:
    """Applica (o in dry-run confronta) un piano congelato. Ogni differenza fra
    vivo e piano -> riga saltata e contata per motivo, mai ricalcolo libero."""
    if not 10 <= lotto <= 500:
        raise ValueError("lotto del piano fra 10 e 500")
    voci = verifica_piano(piano, sha256)          # prima della connessione
    sha = sha256.strip().lower()
    if conferma:
        # la prova di prima non vale piu' appena si scrive (anche se si interrompe)
        Path(str(cursore) + ".prova").unlink(missing_ok=True)
    cur = _leggi_cursore_piano(cursore, sha) if conferma else {"indice": 0, "ritenta": []}
    if conferma and cur.get("indice", 0) >= len(voci) and voci:
        # cursore a fine piano: dopo un crash di Postgres (synchronous_commit off)
        # puo' esserci scritto meno di quanto dica il cursore. Si riscorre tutto:
        # le gia' applicate si contano `gia_applicata` senza toccarle.
        log.warning("Cursore a fine piano: riscorro tutte le voci da zero "
                    "(le gia' applicate non si toccano)")
        cur["indice"] = 0
        cur["ritenta"] = []
        cur["saltate"] = 0
    per_id = {v["job_id"]: v for v in voci}
    if controlla_ambiente and conferma and processi_bloccanti():
        raise SystemExit(f"Job in corso, riparazione rifiutata: {processi_bloccanti()}")
    resolver = resolver_globale()
    if resolver is None:
        raise SystemExit("Snapshot GeoNames non configurato (NIVULT_GEONAMES_SNAPSHOT)")
    st: Counter = Counter()
    batch_id = cur.get("batch_id") or str(uuid.uuid4())
    non_ripristinate = 0
    t0 = time.time()
    conn = psycopg.connect(dsn, autocommit=True)
    try:
        conn.execute("SET statement_timeout = '60s'")
        if not conferma:
            conn.execute("SET default_transaction_read_only = on")
        elif controlla_ambiente:
            if not _tabella_audit_presente(conn):
                raise SystemExit(f"Tabella {TABELLA_AUDIT} assente: applicare prima 0137")
            pf = preflight_trigger_e_replica(conn, conferma=True, max_wal_slot_gb=8.0)
            if pf["problemi"]:
                log.warning("Pre-volo: %s", pf["problemi"])
        if not conferma:
            return _prova_piano(conn, voci, sha, resolver.version, cursore, lotto, t0,
                                ricomincia=ricomincia_prova)

        if cur.get("batch_id"):
            # SEMPRE, non solo a cursore completo: una scrittura interrotta e poi
            # annullata lascia nel cursore un batch con righe annullate
            annullate = conn.execute(
                f"SELECT count(*) FROM {TABELLA_AUDIT} WHERE batch_id = %s::uuid "
                "AND rolled_back_at IS NOT NULL", (cur["batch_id"],)).fetchone()[0]
            if annullate:
                if not riapplica_dopo_annullamento:
                    raise SystemExit(
                        f"Il batch {cur['batch_id']} del cursore ha {annullate} righe "
                        "ANNULLATE: il piano non si riapplica per sbaglio. Per riscriverlo "
                        "apposta usare --riapplica-dopo-annullamento (nuovo batch).")
                aperte = [str(r[0]) for r in conn.execute(
                    f"SELECT job_id FROM {TABELLA_AUDIT} WHERE batch_id = %s::uuid "
                    "AND rolled_back_at IS NULL", (cur["batch_id"],)).fetchall()]
                if aperte:
                    # annullamento parziale: le righe ancora ripristinabili (o con
                    # job sparito, che l'annulla chiude) vanno completate prima
                    ripristinabili = {str(r[0]) for r in conn.execute(
                        SQL_ROLLBACK_IDONEE, (aperte,)).fetchall()}
                    presenti = {str(r[0]) for r in conn.execute(
                        "SELECT id FROM ats_jobs WHERE id = ANY(%s::uuid[])",
                        (aperte,)).fetchall()}
                    da_completare = [j for j in aperte
                                     if j in ripristinabili or j not in presenti]
                    if da_completare:
                        raise SystemExit(
                            f"Il batch {cur['batch_id']} ha ancora {len(aperte)} righe di audit "
                            f"APERTE ({len(da_completare)} ancora annullabili): annullamento "
                            "parziale. Completarlo prima con --annulla --conferma --batch "
                            f"{cur['batch_id']}; nessuna riga toccata.")
                    if not accetta_non_ripristinate:
                        raise SystemExit(
                            f"Il batch {cur['batch_id']} ha {len(aperte)} righe di audit aperte "
                            "NON ripristinabili (il vivo e' cambiato dopo la riparazione). "
                            "Per riapplicare lo stesso accettandole usare anche "
                            "--accetta-non-ripristinate; nessuna riga toccata.")
                    non_ripristinate = len(aperte)
                batch_id = str(uuid.uuid4())
                cur["indice"] = 0
                cur["ritenta"] = []
                cur["saltate"] = 0
                log.warning("Riapplico dopo annullamento: nuovo batch %s, piano da capo",
                            batch_id)
        cur["batch_id"] = batch_id
        file_storico = str(cursore) + ".storico-audit.jsonl"
        _scrivi_cursore_piano(cursore, cur)      # il batch e' nel cursore da subito
        da_voci: set[str] = set()                # righe prese da `voci` in questo giro

        def giro(da_fare: list[str], prima_passata: bool) -> tuple[list[str], bool]:
            rinviate: list[str] = []
            for i in range(0, len(da_fare), lotto):
                if not nella_finestra(dt.datetime.now(dt.UTC), finestra):
                    return rinviate + da_fare[i:], False
                pezzo = da_fare[i:i + lotto]
                ultimo = i + lotto >= len(da_fare)
                st_t: Counter = Counter()
                ritardate: list[str] = []
                sto_t: list[str] = []
                with conn.transaction():
                    conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_PIANO_MS}ms'")
                    if not ultimo:
                        conn.execute("SET LOCAL synchronous_commit = 'off'")
                    # ultimo lotto del giro: commit sincrono, che rende durevoli
                    # anche i lotti asincroni precedenti
                    for k, jid in enumerate(pezzo):
                        try:
                            esito = applica_riga_piano(
                                conn, per_id[jid], resolver.version, batch_id, st_t, sto_t,
                                ripristina_marcatori=ripristina_marcatori)
                        except RITENTABILI as e:
                            # al primo timeout il resto del lotto si rinvia e il
                            # lotto si chiude col commit di quanto gia' scritto
                            ritardate.extend(pezzo[k:])
                            st_t[f"rinviata_{type(e).__name__}"] += 1
                            st_t["rinviate_resto_lotto"] += len(pezzo) - k - 1
                            break
                        st_t[esito] += 1
                    _scrivi_storico_durevole(file_storico, sto_t)   # prima del commit
                st.update(st_t)          # solo dopo il commit
                cur["saltate"] = cur.get("saltate", 0) + sum(
                    n for k, n in st_t.items() if k.startswith("saltata"))
                rinviate.extend(ritardate)
                if prima_passata:
                    # l'indice avanza solo per le righe di `voci`, non per quelle
                    # riprese dalla lista da ritentare
                    cur["indice"] = min(cur["indice"] + sum(1 for j in pezzo if j in da_voci),
                                        len(voci))
                cur["ritenta"] = sorted(set(cur.get("ritenta", [])) - set(pezzo)
                                        | set(rinviate))
                _scrivi_cursore_piano(cursore, cur)
                if pausa_ms:
                    time.sleep(pausa_ms / 1000)
            return rinviate, True

        ids = [v["job_id"] for v in voci[cur["indice"]:]]
        da_voci.update(ids)
        precedenti = [j for j in cur.get("ritenta", []) if j in per_id and j not in da_voci]
        rinviate, completo = giro(precedenti + ids, True)
        passate = 0
        while rinviate and completo and passate < MAX_PASSATE_RITENTA:
            passate += 1
            time.sleep(1 + passate)
            rinviate, completo = giro(rinviate, False)
    finally:
        conn.close()
    log.info("Batch di questa scrittura: %s (annullabile con --annulla --conferma --batch %s)",
             batch_id, batch_id)
    # la prova di prima non vale piu': il vivo e' cambiato (e se ne parte una nuova)
    Path(str(cursore) + ".prova").unlink(missing_ok=True)
    completo_giro = bool(completo and not rinviate)
    if completo_giro:
        saltate = cur.get("saltate", 0)       # cumulate fra i giri ripresi
        attesa = len(voci) - saltate
        prossimo = ("PROSSIMO PASSO: ripetere il comando SENZA --conferma (prova in sola lettura) "
                    f"e verificare che da_scrivere = 0 e gia_applicata = {attesa} "
                    f"(righe del piano {len(voci)} meno {saltate} saltate contate "
                    f"in tutti i giri; scritte in questo giro: {st['scritta']}); "
                    "se da_scrivere > 0 ripartire.")
    else:
        prossimo = ("GIRO NON COMPLETO (finestra chiusa o righe rinviate): nessun atteso "
                    "gia_applicata da verificare. Riprendere ripetendo lo stesso comando "
                    "--conferma con lo stesso --cursore; la prova si fa solo a giro completo.")
    if non_ripristinate:
        prossimo += (f" ATTENZIONE: {non_ripristinate} righe del batch precedente restano "
                     "aperte nell'audit, non ripristinabili (accettate con "
                     "--accetta-non-ripristinate).")
    log.info(prossimo)
    return {"modalita": "piano_conferma", "batch_id": batch_id, "conteggi": dict(st),
            "righe": len(voci), "passate_ritenta": passate,
            "non_applicate_dopo_ritenta": rinviate, "completo": completo,
            "secondi": round(time.time() - t0, 1), "prossimo_passo": prossimo}


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="default: nessuna scrittura")
    ap.add_argument("--conferma", action="store_true", help="scrive davvero (richiede migrazione 0137)")
    ap.add_argument("--annulla", action="store_true", help="rollback delle sole righe ancora riparate")
    ap.add_argument("--lotto", type=int, default=1000, help="righe per transazione (1000–2000)")
    ap.add_argument("--pausa-ms", type=int, default=100, help="pausa fra lotti in scrittura")
    ap.add_argument("--finestra", default="08:00-22:30", help="finestra UTC HH:MM-HH:MM (max 23:00)")
    ap.add_argument("--cursore", default=CURSORE_DEFAULT, help="file JSON di ripresa")
    ap.add_argument("--limite", type=int, default=None, help="max righe da esaminare (test)")
    ap.add_argument("--no-ripristina-marcatori", dest="ripristina_marcatori",
                    action="store_false", help="G3: non ripristinare profiled_at/"
                    "tec_v1_at dopo l'UPDATE (default: ripristino attivo)")
    ap.add_argument("--no-conserva-coerenti", dest="conserva_coerenti",
                    action="store_false", help="non conservare regione/citta' "
                    "attuali coerenti col paese nuovo quando il resolver non "
                    "le ricalcola (default: conserva)")
    ap.add_argument("--max-wal-slot-gb", type=float, default=8.0,
                    help="pre-volo: rifiuta se uno slot replica trattiene "
                         "piu' di questo valore di WAL (default 8)")
    ap.add_argument("--salva-righe", metavar="FILE.jsonl.gz", default=None,
                    help="dry-run: scrive una riga JSON per ogni offerta di "
                         "fascia A (job_id, regola, location, paese_raw, "
                         "stato_raw, prev/new country/state/city) così i "
                         "campioni si pescano senza rileggere il DB")
    ap.add_argument("--solo-chiavi", metavar="FILE[.gz]", default=None,
                    help="limita dry-run/scrittura ai job_id elencati (uno per "
                         "riga, '#' = commento): scrittura incrementale del "
                         "sottoinsieme sicuro")
    ap.add_argument("--salva-varianti", metavar="FILE.jsonl.gz", default=None,
                    help="dry-run: dump di tutte le varianti valutate (con e "
                         "senza raw, fascia A e invariato) per il dizionario "
                         "del confronto Placeholder")
    ap.add_argument("--piano", default=None, help="piano congelato .jsonl.gz (obbligatorio con --conferma)")
    ap.add_argument("--sha256", default=None, help="sha256 atteso del piano")
    ap.add_argument("--lotto-piano", type=int, default=LOTTO_PIANO)
    ap.add_argument("--ricomincia-prova", action="store_true",
                    help="senza --conferma: scarta il cursore di prova e rilegge il piano da capo")
    ap.add_argument("--riapplica-dopo-annullamento", action="store_true",
                    help="con --piano --conferma: consente di riscrivere un piano il cui "
                    "batch e' stato annullato (genera un batch nuovo)")
    ap.add_argument("--accetta-non-ripristinate", action="store_true",
                    help="con --riapplica-dopo-annullamento: accetta righe aperte del batch "
                    "vecchio solo non ripristinabili (il vivo e' cambiato)")
    ap.add_argument("--batch", default=None, help="con --annulla --conferma: l'unico "
                    "batch da annullare (senza --conferma: elenco dei batch aperti)")
    args = ap.parse_args(argv)
    if args.conferma and args.dry_run:
        ap.error("--conferma e --dry-run sono mutuamente esclusivi")
    if args.conferma and not args.annulla and not (args.piano and args.sha256):
        ap.error("--conferma richiede --piano e --sha256")
    if args.annulla and args.piano:
        ap.error("--annulla e --piano sono incompatibili: nessuna modifica")
    if args.batch:
        try:
            uuid.UUID(args.batch)
        except ValueError:
            ap.error("--batch deve essere un UUID")
    if args.annulla and args.conferma and not args.batch:
        ap.error("--annulla --conferma richiede --batch (si annulla un batch alla volta)")
    if args.piano:
        out = applica_piano(_dsn_ats(), args.piano, args.sha256, conferma=args.conferma,
                            cursore=args.cursore + ".piano", lotto=args.lotto_piano,
                            pausa_ms=args.pausa_ms, finestra=args.finestra,
                            ripristina_marcatori=args.ripristina_marcatori,
                            ricomincia_prova=args.ricomincia_prova,
                            riapplica_dopo_annullamento=args.riapplica_dopo_annullamento,
                            accetta_non_ripristinate=args.accetta_non_ripristinate)
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
        return 0
    if not nella_finestra(dt.datetime.now(dt.UTC), args.finestra):
        raise SystemExit(f"Fuori finestra oraria UTC configurata ({args.finestra})")
    solo = carica_solo_chiavi(args.solo_chiavi) if args.solo_chiavi else None
    out = ripara(_dsn_ats(), lotto=args.lotto, conferma=args.conferma,
                 annulla=args.annulla, pausa_ms=args.pausa_ms, finestra=args.finestra,
                 cursore=args.cursore, limite=args.limite,
                 ripristina_marcatori=args.ripristina_marcatori,
                 conserva_coerenti=args.conserva_coerenti,
                 max_wal_slot_gb=args.max_wal_slot_gb,
                 salva_righe=args.salva_righe, salva_varianti=args.salva_varianti,
                 solo_chiavi=solo, batch=args.batch)
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
