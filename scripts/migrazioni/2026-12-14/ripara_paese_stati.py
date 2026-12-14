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

Scandisce TUTTE le offerte attive in due passaggi: prima colonne strette
(senza detoast di `raw`) per selezionare le candidate — cambio paese senza raw
oppure localita' vuota/remota/singolo segmento non univoca su feed con paese
strutturato — poi `raw` + `offerte_dettagli` solo sulle candidate.
Così copre anche i falsi finiti fuori dai 44 sospetti (es. `München, DE`->US,
`Paris, FR`->CH, `Emmen LU`->LU, `Cambridge, MA`->GB).

Prerequisito per --conferma: migrazione 0137 applicata
(`ats_jobs_geo_repair_audit`). Lotti 1.000–2.000 (default 1.000) con
`ORDER BY id FOR UPDATE SKIP LOCKED`, connessione dedicata e commit per lotto,
cursore su file per riprendere, audit ON CONFLICT per idempotenza.

    python scripts/migrazioni/2026-12-14/ripara_paese_stati.py [--dry-run]
    python scripts/migrazioni/2026-12-14/ripara_paese_stati.py --conferma
    python scripts/migrazioni/2026-12-14/ripara_paese_stati.py --annulla [--conferma]
"""
from __future__ import annotations

import argparse
import datetime as dt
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
    _RESIDUO_MICRO,
    GeoNamesResolver,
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
    new_state, new_postal_code, new_latitude, new_longitude, new_geo_da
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
    %(new_geo_da)s
)
ON CONFLICT (job_id) DO NOTHING
"""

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
"""

SQL_UPSERT_DETTAGLIO = """
INSERT INTO offerte_dettagli (job_id, state, postal_code, latitude, longitude, geo_da, calcolato_at)
VALUES (%(job_id)s, %(new_state)s, %(new_postal_code)s, %(new_latitude)s,
        %(new_longitude)s, %(new_geo_da)s, now())
ON CONFLICT (job_id) DO UPDATE SET
    state = EXCLUDED.state,
    postal_code = EXCLUDED.postal_code,
    latitude = EXCLUDED.latitude,
    longitude = EXCLUDED.longitude,
    geo_da = EXCLUDED.geo_da,
    calcolato_at = now()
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
   AND j.country IS NOT DISTINCT FROM a.new_country
   AND j.city IS NOT DISTINCT FROM a.new_city
   AND j.geoname_id IS NOT DISTINCT FROM a.new_geoname_id
   AND j.geo_status IS NOT DISTINCT FROM a.new_geo_status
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
   AND d.state IS NOT DISTINCT FROM a.new_state
   AND d.latitude IS NOT DISTINCT FROM a.new_latitude
   AND d.longitude IS NOT DISTINCT FROM a.new_longitude
   AND d.geo_da IS NOT DISTINCT FROM a.new_geo_da
   AND a.job_id = ANY(%s::uuid[])
"""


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


def valuta_fascia_a(riga: dict, versione_snapshot: str | None,
                    contatori: Counter | None = None) -> dict | None:
    """Ricalcola la riga e decide se c'e' prova diretta (fascia A).

    Ritorna None se non c'e' prova diretta (fascia B: citta' singola senza
    country nel raw) o se il paese non cambierebbe, oppure se la riga va
    saltata e contata a parte (conflitto feed-vs-localita' D1, multi-paese D2,
    residuo micro-territorio D4.2) — il paese non si azzera mai.
    """
    loc = riga.get("location")
    raw = riga.get("raw")
    feed_c, feed_s, _ = geo_dichiarata_raw(raw)
    feed_ok = risolvi_paese(feed_c) if feed_c else None
    feed_valido = feed_ok is not None and feed_ok.status == "resolved"
    segmenti = GeoNamesResolver._segmenti(str(loc or "")) if loc else []
    vecchio_db = riga.get("country")

    geo = geografia_pubblica(loc, vecchio_db, riga.get("state"), riga.get("city"), raw=raw)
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
    nuovo_stato = geo["state"] if geo_status == "resolved" else riga.get("state")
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
    return {
        "job_id": str(riga["id"]),
        "regola": regola,
        "prev_country": vecchio_db,
        "prev_city": riga.get("city"),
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
        "feed_country": feed_ok.country if feed_valido else None,
        "fascia_a_piena": bool(feed_valido or len(segmenti) >= 2),
    }


def _riga_da_tuple(t: tuple) -> dict:
    chiavi = (
        "id", "platform_id", "slug", "location", "city", "country",
        "geoname_id", "geo_status", "geo_snapshot_version", "remote_scope",
        "dq_version", "dq_normalized_at", "content_updated_at", "raw",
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


def ripara(dsn: str, *, lotto: int = 1000, conferma: bool = False,
           annulla: bool = False, pausa_ms: int = 100, finestra: str = "08:00-22:30",
           cursore: str = CURSORE_DEFAULT, limite: int | None = None) -> dict:
    if not 1000 <= lotto <= 2000:
        raise ValueError("lotto deve essere fra 1000 e 2000")
    bloccanti = processi_bloccanti()
    if bloccanti and conferma:
        raise SystemExit(f"Job in corso, riparazione rifiutata: {bloccanti}")
    if bloccanti:
        log.warning("Job in corso (in dry-run proseguo in sola lettura): %s", bloccanti)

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

        if annulla:
            return _annulla(conn, lotto=lotto, conferma=conferma, pausa_ms=pausa_ms,
                            finestra=finestra, st=st, t0=t0)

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
                if serve_raw_check(pid, loc, old_country):
                    cand_ids.append(str(jid))
            st["candidate_da_raw"] += len(cand_ids)
            preparati = []
            if cand_ids:
                complete = conn.execute(SQL_RIGHE_PER_ID, (cand_ids,)).fetchall()
                for t in complete:
                    riga = _riga_da_tuple(t)
                    esito = valuta_fascia_a(riga, versione_snapshot, contatori=st)
                    if esito is None:
                        continue
                    st["fascia_a"] += 1
                    if esito["prev_country"] not in SOSPETTE_44:
                        st["fuori_44_sospetti"] += 1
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
                    preparati.append(esito)

            if preparati and conferma:
                bloccanti = processi_bloccanti()
                if bloccanti:
                    raise SystemExit(f"Job partito durante la riparazione: stop: {bloccanti}")
                ids = [p["job_id"] for p in preparati]
                for tentativo in range(5):
                    try:
                        with conn.transaction():
                            sbloccate = {str(r[0]) for r in conn.execute(
                                SQL_LOCK_LOTTO, (ids,)).fetchall()}
                            scrivibili = [p for p in preparati if p["job_id"] in sbloccate]
                            st["saltate_lock"] += len(preparati) - len(scrivibili)
                            for p in scrivibili:
                                conn.execute(SQL_INSERT_AUDIT, p)
                                conn.execute(SQL_UPDATE_JOB, p)
                                if p["prev_detail_exists"] or p["new_geo_status"] == "resolved":
                                    conn.execute(SQL_UPSERT_DETTAGLIO, p)
                        break
                    except psycopg.errors.DeadlockDetected:
                        time.sleep(1 + 2 * tentativo)
                else:
                    raise RuntimeError("deadlock persistente sul lotto")
            st["riparate" if conferma else "da_riparare"] += len(preparati)
            job_ids_cambiati.extend(p["job_id"] for p in preparati)
            if conferma:
                _scrivi_cursore(cursore, last_id, batch_id)
            if st["viste"] % 100_000 < lotto:
                log.info("progresso: %s (%.0f s)", dict(st), time.time() - t0)
            if pausa_ms and conferma:
                time.sleep(pausa_ms / 1000)

        esito_cascata = _riepilogo_aziende_e_ponte(conn, job_ids_cambiati)
        vacuum_eseguito = False
        if conferma and not annulla and _puo_vacuum(conn):
            conn.execute("VACUUM (ANALYZE) public.ats_jobs")
            conn.execute("VACUUM (ANALYZE) public.offerte_dettagli")
            vacuum_eseguito = True
        elif conferma:
            log.warning("Ruolo senza privilegio VACUUM: segnalato, nessun GRANT manuale")
    finally:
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
        "updated_stimati_v1_changes": st["riparate" if conferma else "da_riparare"],
        "cascata": {
            **esito_cascata,
            "vacuum_eseguito": vacuum_eseguito,
            "stipendi_benchmark": "ricalcolare con python -m nivult.ats.benchmark_salari; "
                                  "salary_estimate_* sono calcolate all'export/API da stipendi_benchmark",
            "golden": "build shadow successivo rilegge ats_companies.country e riemette i claim ats",
        },
    }


def _annulla(conn, *, lotto: int, conferma: bool, pausa_ms: int,
             finestra: str, st: Counter, t0: float) -> dict:
    if not _tabella_audit_presente(conn):
        raise SystemExit(f"Tabella {TABELLA_AUDIT} assente: nulla da annullare")
    last_id = "00000000-0000-0000-0000-000000000000"
    while True:
        if conferma and not nella_finestra(dt.datetime.now(dt.UTC), finestra):
            break
        righe = conn.execute(f"""
            SELECT job_id FROM {TABELLA_AUDIT}
             WHERE rolled_back_at IS NULL AND job_id > %s
             ORDER BY job_id LIMIT %s
        """, (last_id, lotto)).fetchall()
        if not righe:
            break
        ids = [str(r[0]) for r in righe]
        last_id = ids[-1]
        if conferma:
            with conn.transaction():
                n_job = conn.execute(SQL_ROLLBACK_JOB, (ids,)).rowcount
                conn.execute(SQL_ROLLBACK_DETTAGLIO, (ids,))
                conn.execute(f"""
                    UPDATE {TABELLA_AUDIT} SET rolled_back_at = now()
                     WHERE job_id = ANY(%s::uuid[]) AND rolled_back_at IS NULL
                """, (ids,))
            st["rollback_eseguiti"] += n_job
            if pausa_ms:
                time.sleep(pausa_ms / 1000)
        else:
            n_job = conn.execute(f"""
                SELECT count(*) FROM ats_jobs j JOIN {TABELLA_AUDIT} a ON a.job_id = j.id
                 WHERE a.rolled_back_at IS NULL AND a.job_id = ANY(%s::uuid[])
                   AND j.country IS NOT DISTINCT FROM a.new_country
                   AND j.city IS NOT DISTINCT FROM a.new_city
            """, (ids,)).fetchone()[0]
            st["rollback_possibili"] += n_job
        st["audit_esaminati"] += len(ids)
    return {"modalita": "annulla_conferma" if conferma else "annulla_dry_run",
            "secondi": round(time.time() - t0, 1), "conteggi": dict(st)}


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
    args = ap.parse_args(argv)
    if args.conferma and args.dry_run:
        ap.error("--conferma e --dry-run sono mutuamente esclusivi")
    if not nella_finestra(dt.datetime.now(dt.UTC), args.finestra):
        raise SystemExit(f"Fuori finestra oraria UTC configurata ({args.finestra})")
    out = ripara(_dsn_ats(), lotto=args.lotto, conferma=args.conferma,
                 annulla=args.annulla, pausa_ms=args.pausa_ms, finestra=args.finestra,
                 cursore=args.cursore, limite=args.limite)
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
