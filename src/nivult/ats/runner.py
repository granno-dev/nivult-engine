"""Il runner del sistema ATS autonomo: scarica, arricchisce, classifica.

    python -m nivult.ats.runner                    # tutti i job pendenti
    python -m nivult.ats.runner --piattaforma greenhouse   # solo una piattaforma
    python -m nivult.ats.runner --stats            # solo statistiche

Il database è nivult_ats, separato dal motore principale. Nessuna scrittura
su nivult: i due sistemi si parlano solo tramite il risultato finale.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime

import psycopg
from psycopg.rows import dict_row

from nivult.ats.adapters import ADAPTERS, RATE_PER_SECOND, LetturaFallita
from nivult.ats.enrichment import cerca_wikidata
from nivult.ats.qualita_dati import crollo_sospetto
from nivult.domain_guard import normalize_company_domain

log = logging.getLogger("nivult.ats.runner")

# ── Rate-limiter per-piattaforma, solo per gli ATS a ENDPOINT CONDIVISO
# (greenhouse, lever, smartrecruiters, ashby, recruitee: tutti i tenant
# passano dallo stesso host API). Gli altri ATS hanno un host per-tenant
# ({slug}.dominio) — server diversi — e non vanno limitati: i thread li
# parallelizzano liberi. Cosi' si puo' alzare la concorrenza senza rischiare
# il ban sui pochi condivisi. Il gate serializza al ritmo di RATE_PER_SECOND.
_rate_lock = threading.Lock()
_rate_next: dict[str, float] = {}
PAUSA_429_SECONDI = float(os.environ.get("PAUSA_429_SECONDI", "1800"))
PAUSA_429_DIR = os.environ.get("PAUSA_429_DIR", "/tmp")


def _pausa_429_file(platform_id: str) -> str:
    pulito = re.sub(r"[^a-z0-9_-]", "", platform_id.lower())
    return os.path.join(PAUSA_429_DIR, f"nivult-429-{pulito}")


def _pausa_429_attiva(platform_id: str) -> bool:
    f = _pausa_429_file(platform_id)
    try:
        scade = os.path.getmtime(f) + PAUSA_429_SECONDI
    except OSError:
        return False
    if scade <= time.time():
        try:
            os.remove(f)
        except OSError:
            pass
        return False
    return True


def _piattaforme_in_pausa() -> set[str]:
    try:
        nomi = os.listdir(PAUSA_429_DIR)
    except OSError:
        return set()
    return {
        nome[11:] for nome in nomi
        if nome.startswith("nivult-429-") and _pausa_429_attiva(nome[11:])
    }


def _rate_gate(platform_id: str) -> None:
    rate = RATE_PER_SECOND.get(platform_id)
    if not rate:
        return
    intervallo = 1.0 / rate
    with _rate_lock:
        ora = time.monotonic()
        prossimo = _rate_next.get(platform_id, 0.0)
        attesa = prossimo - ora if prossimo > ora else 0.0
        _rate_next[platform_id] = max(ora, prossimo) + intervallo
    if attesa > 0:
        time.sleep(attesa)


def _rate_penalizza(platform_id: str, secondi: float = 20.0) -> None:
    """Un 429 sposta in avanti il prossimo turno di TUTTA la piattaforma:
    e' il server che dice «troppo», e insistere con gli altri thread
    trasforma un limite in un ban."""
    with _rate_lock:
        ora = time.monotonic()
        _rate_next[platform_id] = max(_rate_next.get(platform_id, 0.0), ora) + secondi
    try:
        with open(_pausa_429_file(platform_id), "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


def _errore_dns(exc: BaseException) -> bool:
    corrente = exc
    for _ in range(5):
        if isinstance(corrente, socket.gaierror):
            return True
        testo = str(corrente).lower()
        if any(marker in testo for marker in (
                "name or service not known", "temporary failure in name resolution",
                "nodename nor servname", "getaddrinfo failed")):
            return True
        corrente = corrente.__cause__ or corrente.__context__
        if corrente is None:
            break
    return False


def _backoff_seconds(errore, fallimenti: int) -> int:
    if errore in (404, 410, "dns"):
        return 30 * 86400
    base, tetto = ((1800, 6 * 3600) if errore == 429 else
                   (3600, 12 * 3600) if errore == 403 else (900, 6 * 3600))
    return min(tetto, base * 2 ** min(max(fallimenti - 1, 0), 6))


def _registra_errore_fetch(conn, az: dict, errore) -> None:
    fallimenti = int(az.get("fetch_failures") or 0) + 1
    secondi = _backoff_seconds(errore, fallimenti)
    conn.execute("""
        UPDATE ats_companies
           SET last_fetch_at=now(), fetch_failures=%s, fetch_error=%s,
               next_fetch_at=now() + %s * interval '1 second'
         WHERE platform_id=%s AND slug=%s
    """, (fallimenti, str(errore)[:80], secondi, az["platform_id"], az["slug"]))


def _meta_nome_azienda(az: dict, jobs, client) -> dict | None:
    """Nome del datore per un tenant senza nome valido: dal raw delle offerte,
    poi UNA volta dalla bacheca (il marcatore `company_name_source` evita la
    seconda richiesta). Ritorna None se il nome attuale e' valido o non c'e'
    niente da scrivere; `company_name` None = non toccare quello esistente."""
    from .company_names import board_url, nome_da_html, nome_unico, nome_valido
    pid, slug = az["platform_id"], az["slug"]
    if nome_valido(az.get("company_name"), pid, slug):
        return None
    if (az.get("company_name_source") or "").startswith("ripara:"):
        return None   # nome tolto da una riparazione rivista: non si rimette

    nome = nome_unico([j.raw for j in jobs], pid, slug)
    fonte = "raw" if nome else None
    if not nome and not az.get("company_name_source"):
        url = board_url(pid, slug)
        if pid == "workday" and az.get("wd_server"):
            url = (f"https://{slug}.{az['wd_server']}.myworkdayjobs.com/"
                   f"{az.get('wd_instance') or ''}")
        if url:
            # Il marcatore 'unresolved' solo su una risposta 200 senza nome:
            # su 5xx, 429, timeout si riprova al giro dopo (come in main).
            try:
                r = client.get(url)
                if r.status_code == 200:
                    nome = nome_da_html(r.text, pid, slug)
                    fonte = "board" if nome else "unresolved"
            except Exception as exc:  # noqa: BLE001
                log.debug("metadata azienda non letti %s/%s: %s", pid, slug, exc)
    if nome or fonte == "unresolved":
        return {"company_name": nome, "company_name_source": fonte}
    return None


_FONTI_NOME_CHIUSE = ("unresolved", "board")


def _ukg_da_leggere(az: dict, sporco: bool) -> bool:
    """La bacheca UKG si legge una volta sola: dopo una risposta 200 (anche senza
    nome) il marcatore `company_name_source` ferma la richiesta; un errore no,
    come nel percorso generico. Una riparazione rivista ('ripara:') non si rimette."""
    fonte = az.get("company_name_source") or ""
    if fonte.startswith("ripara:") or fonte in _FONTI_NOME_CHIUSE:
        return False
    return bool(sporco or not az.get("site_domain"))


def _leggi_meta_ukg(adapter, slug: str) -> dict | None:
    """None su errore (5xx, 429, timeout: `raise_for_status`): nessun marcatore,
    si riprova al giro dopo. 'unresolved' solo su una risposta 200 senza nome."""
    from .ukg_nomi import leggi_board
    try:
        meta = dict(leggi_board(adapter.client, slug))
    except Exception as exc:  # noqa: BLE001 - mai perdere le offerte gia' lette
        log.debug("bacheca UKG non letta %s: %s", slug, exc)
        return None
    meta["company_name_source"] = "board" if meta.get("company_name") else "unresolved"
    return meta


def _paese_all_ingresso(j) -> str | None:
    """Il paese dalla localita', al momento della scrittura.

    Prima veniva assegnato SOLO dal passo notturno «arricchisci paese»:
    se quello falliva (deadlock, 07/09/2026) le offerte del giorno —
    57.927 JazzHR con «Atlanta, GA» e simili — restavano senza paese e
    fuori da ogni cluster. Stesse regole del passo notturno, che resta
    come correzione e ripiego (paese dominante dell'azienda)."""
    if j.country:
        return j.country
    from .normalizzazione import geo_dichiarata_raw
    feed_country, _, _ = geo_dichiarata_raw(j.raw)
    if feed_country:
        from .geonames import risolvi_paese, snapshot_configurato
        if snapshot_configurato():
            esito = risolvi_paese(feed_country)
            if esito is not None and esito.status == "resolved":
                return esito.country
    testo = ((j.location or "") + " " + (j.city or "")).strip()
    if not testo:
        return None
    try:
        from .arricchisci import _paese_dal_testo
        from .geografia import paese_da_localita
    except Exception:  # noqa: BLE001 — geonamescache assente: si resta senza
        return None
    return (paese_da_localita(j.location) or paese_da_localita(j.city)
            or _paese_dal_testo(testo.lower()))

ATS_DSN = os.environ.get(
    "ATS_DATABASE_URL",
    "postgresql://giusepperanno@127.0.0.1:5432/nivult_ats")


def semina_aziende(dsn: str, dsn_produzione: str) -> int:
    """Estrae le aziende dai domini degli URL nel database di produzione
    (SOLA LETTURA) e le registra nel database ATS.

    Gli URL delle offerte contengono lo slug dell'azienda sulla piattaforma:
    https://job-boards.greenhouse.io/{slug}/jobs/...
    https://jobs.smartrecruiters.com/{slug}/...
    https://jobs.lever.co/{slug}/...
    https://{slug}.recruitee.com/o/...
    https://jobs.ashbyhq.com/{slug}/...
    """
    PATTERN = {
        "greenhouse": r"job-boards\.(?:eu\.)?greenhouse\.io/([^/]+)/",
        "smartrecruiters": r"jobs\.smartrecruiters\.com/([^/]+)/",
        "lever": r"jobs\.lever\.co/([^/]+)/",
        "recruitee": r"https://([^/]+)\.recruitee\.com/",
        "ashby": r"jobs\.ashbyhq\.com/([^/.]+)",
    }

    estratti: list[tuple[str, str]] = []   # (platform_id, slug)
    with psycopg.connect(dsn_produzione) as prod:
        cur = prod.cursor()
        if not prod.closed:
            for platform_id, pattern in PATTERN.items():
                cur.execute(
                    f"SELECT DISTINCT substring(url from '{pattern}') "
                    f"FROM jobs WHERE url ~ '{pattern}' AND status = 'active'")
                for (slug,) in cur.fetchall():
                    if slug and "/" not in slug and len(slug) > 1:
                        estratti.append((platform_id, slug))

    with psycopg.connect(dsn) as ats:
        cur = ats.cursor()
        if not ats.closed:
            for platform_id, slug in estratti:
                cur.execute(
                    "INSERT INTO ats_companies (platform_id, slug, discovered_from) "
                    "VALUES (%s, %s, 'existing_db') "
                    "ON CONFLICT (platform_id, slug) DO NOTHING",
                    (platform_id, slug))
        ats.commit()
    return len(estratti)


CAMPIONI_DIR = "/opt/nivult/campioni"


def _lettura_vuota(conn, az: dict, pagina: str | None, campioni_ora: dict) -> tuple[int, int]:
    """L'adapter ha detto «zero» con HTTP 200. Ritorna (attive_in_archivio,
    confermate_dal_ripiego). Se ne conferma almeno una, la lettura e'
    sospetta e viene registrata con un campione della pagina (uno per
    piattaforma l'ora: basta a chi ripara, non riempie il disco)."""
    from . import ripiego
    pid, slug = az["platform_id"], az["slug"]
    attive, confermate = ripiego.conferma(conn, pid, slug, pagina or "")
    # Una pagina «vuota» e' credibile se e' JSON (le API dicono [] e
    # basta) o se e' una pagina vera (con dei link). Un 200 da 800 byte
    # senza un solo <a> e' un muro di consenso o una pagina d'errore
    # cortese, e da quello non si deduce niente.
    p = (pagina or "").lstrip()
    credibile = p[:1] in "{[" or (len(p) >= 1500 and "<a" in p.lower())
    if attive < 3 or (not confermate and credibile):
        return attive, 0
    if not confermate and not credibile:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO letture_sospette (platform_id, slug, attive_prima, trovate, confermate, http_status, campione) "
                        "VALUES (%s, %s, %s, 0, 0, 200, NULL)", (pid, slug, attive))
        conn.commit()
        log.warning("  %s/%s: pagina non credibile (%d byte) con %d offerte in archivio: non la conto come vuota",
                    pid, slug, len(p), attive)
        return attive, -1
    campione = None
    if pagina and time.time() - campioni_ora.get(pid, 0) > 3600:
        campioni_ora[pid] = time.time()
        try:
            d = os.path.join(CAMPIONI_DIR, pid)
            os.makedirs(d, exist_ok=True)
            campione = os.path.join(d, f"{slug[:60]}-{time.strftime('%Y%m%d-%H%M')}.html")
            with open(campione, "w") as f:
                f.write(pagina[:2_000_000])
        except OSError:
            campione = None
    with conn.cursor() as cur:
        cur.execute("INSERT INTO letture_sospette (platform_id, slug, attive_prima, trovate, confermate, http_status, campione) "
                    "VALUES (%s, %s, %s, 0, %s, 200, %s)", (pid, slug, attive, confermate, campione))
    conn.commit()
    log.warning("  %s/%s: adapter MUTO? 0 trovate, %d/%d d'archivio ancora nella pagina",
                pid, slug, confermate, attive)
    return attive, confermate


def _quarantena_crollo(conn, az: dict, trovate: int) -> bool:
    pid, slug = az["platform_id"], az["slug"]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM ats_jobs "
            "WHERE platform_id = %s AND slug = %s AND expired_at IS NULL",
            (pid, slug),
        )
        attive = cur.fetchone()[0]
    if not crollo_sospetto(attive, trovate):
        return False
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO letture_sospette "
            "(platform_id, slug, attive_prima, trovate, confermate, http_status, campione) "
            "VALUES (%s, %s, %s, %s, 0, 200, NULL)",
            (pid, slug, attive, trovate),
        )
        cur.execute(
            "UPDATE ats_companies SET last_fetch_at = now(), lettura_parziale = true, "
            "lettura_parziale_causa = 'quarantena' WHERE platform_id = %s AND slug = %s",
            (pid, slug),
        )
    conn.commit()
    log.warning(
        "  %s/%s: lettura in quarantena, %d -> %d offerte; last_ok_at invariato",
        pid,
        slug,
        attive,
        trovate,
    )
    return True


UPSERT_BATCH_SIZE = 300


def _citta_o_none(city) -> str | None:
    if not isinstance(city, str):
        return None
    city = city.strip()
    return None if len(city) > 50 or any(c.isdigit() for c in city) else city or None


def _normalizza_ingresso(j) -> bool:
    j.title = j.title.strip() if isinstance(j.title, str) else ""
    j.city = _citta_o_none(j.city)
    return bool(j.title)


def _scrivi_offerta(conn, j, stats: dict[str, int]) -> None:
    if not _normalizza_ingresso(j):
        stats["escluse"] = stats.get("escluse", 0) + 1
        return
    j.country = _paese_all_ingresso(j)
    from .geonames import resolver_globale
    from .normalizzazione import geografia_pubblica

    geo = geografia_pubblica(j.location, j.country, None, j.city, raw=j.raw)
    geo["city"] = _citta_o_none(geo.get("city"))
    resolver = resolver_globale()
    geo_version = resolver.version if resolver is not None else "pending"
    geo_status = geo["geo_status"] if resolver is not None else "unresolved"
    dq_version = "3A.1" if resolver is not None else None
    # Regola d'autorita' (flip-flop A -> vuoto -> A, analisi 10/12/2026),
    # correzione di revisione (geo-fix2): la non-azzeratura vale SOLO a
    # localita' invariata. Se la fonte cambia la localita' e il resolver non
    # la risolve, la vecchia citta'/geoname resterebbe accanto alla location
    # nuova: dato sbagliato, peggio del vuoto. loc_invariata := location IS
    # NOT DISTINCT FROM (NULL = NULL incluso: phenom non dichiara location).
    loc_invariata = ("ats_jobs.location"
                     " IS NOT DISTINCT FROM EXCLUDED.location")
    # Il paese non si azzera mai (CLAUDE.md). La pagina gia' letta
    # (`dettaglio_letto`) batte la derivazione dall'URL SOLO a localita'
    # invariata: a localita' cambiata la pagina si riferiva all'annuncio
    # precedente, vale il resolver.
    country_update = (
        "CASE WHEN ats_jobs.raw ? 'dettaglio_letto'"
        f" AND {loc_invariata}"
        " THEN COALESCE(ats_jobs.country, EXCLUDED.country)"
        " ELSE COALESCE(EXCLUDED.country, ats_jobs.country) END"
    )

    def _geoc(col: str) -> str:
        if resolver is not None:
            # Con snapshot: a localita' invariata il nuovo valore non nullo
            # vince ma non azzera (passaggio senza evidenza); a localita'
            # cambiata vince EXCLUDED anche se NULL — la citta' vecchia non
            # descrive la nuova localita'.
            return (f"CASE WHEN {loc_invariata}"
                    f" THEN COALESCE(EXCLUDED.{col}, ats_jobs.{col})"
                    f" ELSE EXCLUDED.{col} END")
        # Senza snapshot non c'e' autorita' geo (regola «riempi, non azzera»):
        # a localita' invariata il valore gia' scritto (e la sua provenienza)
        # non viene degradato; a localita' cambiata la citta' dichiarata
        # dall'annuncio batte la vecchia, geoname/remote restano perche'
        # nessuno li ha risolti per la nuova (NULL-safe, mai azzerati).
        return (f"CASE WHEN {loc_invariata}"
                f" THEN COALESCE(ats_jobs.{col}, EXCLUDED.{col})"
                f" ELSE COALESCE(EXCLUDED.{col}, ats_jobs.{col}) END")

    def _provenienza(col: str) -> str:
        # geo_status/versione/dq seguono i campi geo. Con snapshot, a
        # localita' invariata senza risultato (EXCLUDED.geoname_id IS NULL):
        # riscrivere 'unresolved' sopra una riga gia' resolved lascerebbe
        # geoname/city vecchi con provenienza persa (riga incoerente), quindi
        # lo stato resta quello vecchio — MA solo se la riga e' davvero gia'
        # resolved con geoname: una riga mai risolta (pending/dq NULL o esito
        # solo-paese/remote/unresolved) deve ricevere versione/stato/dq di
        # EXCLUDED, altrimenti resterebbe «pending» per sempre (regressione
        # rispetto a main, dove con resolver vinceva EXCLUDED). Il resolver
        # e' deterministico a parita' di evidenza e snapshot (sqlite
        # immutable), quindi il caso e' solo snapshot nuovo o evidenza
        # diversa: il CASE lo copre comunque.
        if resolver is None:
            return _geoc(col)
        return (f"CASE WHEN {loc_invariata} AND EXCLUDED.geoname_id IS NULL"
                f" AND ats_jobs.geo_status = 'resolved'"
                f" AND ats_jobs.geoname_id IS NOT NULL"
                f" THEN ats_jobs.{col} ELSE EXCLUDED.{col} END")

    with conn.cursor() as cur:
        cur.execute(f"""
            INSERT INTO ats_jobs (platform_id, slug, external_id, title,
              url, location, country, city, posted_at, department, raw,
              posted_at_estimated, dq_version, geo_status,
              geo_snapshot_version, geoname_id, remote_scope,
              dq_normalized_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,COALESCE(%s::timestamptz, now()),%s,%s,(%s::timestamptz IS NULL),
              %s,%s,%s,%s,%s,
              CASE WHEN %s::text IS NOT NULL THEN now() ELSE NULL END)
            ON CONFLICT (platform_id, slug, external_id) DO UPDATE SET
              title = EXCLUDED.title, url = EXCLUDED.url,
              location = EXCLUDED.location,
              country = {country_update},
              city = {_geoc('city')},
              posted_at = CASE WHEN NOT EXCLUDED.posted_at_estimated THEN EXCLUDED.posted_at ELSE ats_jobs.posted_at END,
              posted_at_estimated = CASE WHEN NOT EXCLUDED.posted_at_estimated THEN false ELSE ats_jobs.posted_at_estimated END,
              department = EXCLUDED.department, raw = (CASE WHEN ats_jobs.raw ? 'description' AND NOT (EXCLUDED.raw ? 'description') THEN EXCLUDED.raw || jsonb_build_object('description', ats_jobs.raw->'description') ELSE EXCLUDED.raw END)
                || (CASE WHEN ats_jobs.raw ? 'dettaglio_letto' AND NOT (EXCLUDED.raw ? 'dettaglio_letto') THEN '{{"dettaglio_letto": true}}'::jsonb ELSE '{{}}'::jsonb END),
              expired_at = NULL,
              fetched_at = now(),
              absent_since = NULL,
              absence_count = 0,
              dq_version = {_provenienza('dq_version')},
              geo_status = {_provenienza('geo_status')},
              geo_snapshot_version = {_provenienza('geo_snapshot_version')},
              geoname_id = {_geoc('geoname_id')},
              remote_scope = {_geoc('remote_scope')},
              dq_normalized_at = CASE
                WHEN EXCLUDED.dq_version IS NOT NULL
                 AND ats_jobs.dq_version IS DISTINCT FROM EXCLUDED.dq_version
                THEN now() ELSE ats_jobs.dq_normalized_at END
            RETURNING (xmax = 0) AS is_new
        """, (j.platform_id, j.slug, j.external_id, j.title, j.url,
              j.location, geo["country"], geo["city"], j.posted_at,
              j.department, psycopg.types.json.Json(j.raw), j.posted_at,
              dq_version, geo_status, geo_version, geo["geoname_id"],
              geo["remote_scope"], dq_version))
        r = cur.fetchone()
        if r and r[0]:
            stats["nuove"] += 1
        else:
            stats["aggiornate"] += 1
    stats["offerte"] += 1


def _scrivi_offerte(conn, jobs: list, stats: dict[str, int]) -> int:
    scritture_fallite = 0
    ordinate = sorted(
        jobs, key=lambda j: (j.platform_id, j.slug, str(j.external_id)))
    for inizio in range(0, len(ordinate), UPSERT_BATCH_SIZE):
        blocco = ordinate[inizio:inizio + UPSERT_BATCH_SIZE]
        prima = stats.copy()
        try:
            with conn.transaction():
                for j in blocco:
                    _scrivi_offerta(conn, j, stats)
        except psycopg.Error as exc:
            stats.clear()
            stats.update(prima)
            log.warning("batch di %d offerte annullato (%s); fallback riga per riga",
                        len(blocco), str(exc).splitlines()[0][:160])
            for j in blocco:
                try:
                    with conn.transaction():
                        _scrivi_offerta(conn, j, stats)
                except psycopg.Error as exc:
                    scritture_fallite += 1
                    stats["saltate"] = stats.get("saltate", 0) + 1
                    log.warning("offerta saltata (%s/%s/%s): %s",
                                j.platform_id, j.slug, j.external_id,
                                str(exc).splitlines()[0][:160])
    return scritture_fallite


def scrape(dsn: str, piattaforma: str | None = None,
           thread: int = 10, limite: int | None = None,
           solo_attivi: bool = False,
           salta: set[str] | None = None,
           tenant: list[tuple[str, str]] | None = None) -> dict[str, int]:
    """Scarica le offerte di tutte le aziende attive (o di una piattaforma).

    Il fetch delle aziende va in parallelo: quasi tutto il tempo di uno
    scrape e' attesa di rete, e mentre si aspetta una azienda se ne
    interrogano altre. La connessione e' in autocommit: nessuna selezione
    resta aperta durante la rete. Le scritture sono serializzate nel thread
    principale e committate in blocchi ordinati da 300 offerte.

    Con `limite` scarica solo le prime N aziende per priorita': serve al
    demone che gira in continuo a piccoli lotti invece di un giro unico
    da ore. La priorita' e' l'ordine qui sotto.

    `salta` indica le piattaforme da NON toccare in questa corsia.
    """
    stats = {"aziende": 0, "offerte": 0, "nuove": 0, "aggiornate": 0,
             "fallite": 0}
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            sql = ("SELECT ac.slug, ac.platform_id, ac.company_name, ac.site_domain, "
                   "       ac.company_name_source, ac.wd_server, ac.wd_instance, "
                   "       ac.pub_key, ac.sorgente_url, ac.fetch_failures "
                   "FROM ats_companies ac "
                   "JOIN ats_platforms ap ON ap.id = ac.platform_id "
                   "WHERE ac.is_active AND ap.is_active "
                   "  AND (ac.next_fetch_at IS NULL OR ac.next_fetch_at <= now())")
            params: list = []
            if piattaforma:
                # 13/10/2026: l'elenco con virgole — la corsia di Hetzner
                # copre gli endpoint condivisi in un processo solo, cosi'
                # il rate gate resta unico per piattaforma.
                lista = [p.strip() for p in piattaforma.split(",") if p.strip()]
                sql += " AND ac.platform_id = ANY(%s)"
                params.append(lista)
            if tenant:
                sql += " AND (" + " OR ".join(
                    "(ac.platform_id = %s AND ac.slug = %s)"
                    for _ in tenant) + ")"
                for coppia in tenant:
                    params.extend(coppia)
            if salta:
                sql += " AND NOT (ac.platform_id = ANY(%s))"
                params.append(sorted(salta))
            in_pausa = _piattaforme_in_pausa()
            if in_pausa:
                sql += " AND NOT (ac.platform_id = ANY(%s))"
                params.append(sorted(in_pausa))
            if solo_attivi:
                # corsia veloce: solo i tenant che HANNO offerte, rivisitati
                # di continuo dal piu' stantio — cosi' le posizioni appena
                # pubblicate compaiono in minuti, non in ore.
                sql += " AND ac.job_count > 0"
            # Priorita' di visita, in quattro scaglioni:
            #  1. le MAI viste (last_fetch NULL): il tesoro non ancora
            #     scavato — le aziende appena scoperte;
            #  2. lo SPAZZINO del codone: chiunque non sia visto da oltre
            #     SOGLIA_STANTIO, attivo o vuoto. Senza questo scaglione i
            #     118mila tenant vuoti restavano affamati dietro i 30mila
            #     attivi, e le posizioni aperte su un tenant prima vuoto si
            #     perdevano per giorni. Cosi' l'intero codone e' rivisitato
            #     entro la soglia: non si perde nulla.
            #  3. tra i visti di recente, prima i vivi (job_count>0) e piu'
            #     stantii: la capacita' avanzata li tiene extra-freschi;
            #  4. poi i vuoti recenti, che rendono meno.
            sql += (" ORDER BY (ac.last_fetch_at IS NULL) DESC, "
                    "(ac.last_fetch_at < now() - interval '12 hours') DESC, "
                    "(ac.job_count > 0) DESC, "
                    "ac.last_fetch_at ASC NULLS FIRST, "
                    "ac.platform_id, ac.slug")
            if limite:
                sql += " LIMIT %s"
                params.append(limite)
            cur.execute(sql, params)
            aziende = cur.fetchall()

        def _fetch(az):
            """Solo rete: nessun tocco al DB, cosi' gira in parallelo.

            Ritorna (azienda, offerte, pagina): `pagina` e' il testo
            dell'ultima risposta 200, che serve al ripiego se l'adapter
            e' tornato vuoto. Un blocco o un errore del server e' una
            LetturaFallita e arriva qui come `None`, mai come lista vuota.
            """
            adapter_cls = ADAPTERS.get(az["platform_id"])
            if not adapter_cls:
                return az, None, None, False, None
            _rate_gate(az["platform_id"])   # gate solo per gli endpoint condivisi
            try:
                with adapter_cls() as adapter:
                    if az["platform_id"] == "workday":
                        jobs = adapter.jobs(az["slug"], az["wd_server"], az["wd_instance"])
                    elif az["platform_id"] == "inrecruiting":
                        jobs = adapter.jobs(az["slug"], az["pub_key"])
                    elif az["platform_id"] == "jsonld":
                        jobs = adapter.jobs(az["slug"], az.get("sorgente_url"))
                    elif az["platform_id"] == "ukg":
                        try:
                            from .ukg_nomi import nome_sporco
                        except ImportError:
                            nome_sporco = None
                        jobs = adapter.jobs(az["slug"])
                        sporco = (nome_sporco(az.get("company_name"), az["slug"])
                                  if nome_sporco else not (az.get("company_name") or "").strip())
                        if _ukg_da_leggere(az, sporco):
                            az["_ukg_meta"] = _leggi_meta_ukg(adapter, az["slug"])
                    else:
                        jobs = adapter.jobs(az["slug"])
                    from .company_names import nome_da_url
                    nome_url = nome_da_url(az.get("company_name"))
                    if nome_url:
                        az["_company_meta"] = {"company_name": nome_url,
                                               "company_name_source": "domain"}
                    elif az["platform_id"] != "ukg":
                        meta = _meta_nome_azienda(az, jobs, adapter.client)
                        if meta:
                            az["_company_meta"] = meta
                    az["_http_status"] = adapter.ultimo_status
                    return (az, jobs, adapter.ultima_pagina if not jobs else None,
                            adapter.lettura_parziale, adapter.lettura_parziale_causa)
            except LetturaFallita as exc:
                if exc.status == 429:
                    _rate_penalizza(az["platform_id"])
                az["_fetch_error"] = exc.status
                log.warning("%s/%s: fetch fallita: %s",
                            az["platform_id"], az["slug"], exc)
                return az, None, None, False, None
            except Exception as exc:  # noqa: BLE001
                az["_fetch_error"] = "dns" if _errore_dns(exc) else type(exc).__name__
                log.warning("%s/%s: fetch fallita: %s",
                            az["platform_id"], az["slug"], exc)
                return az, None, None, False, None

        campioni_ora: dict[str, float] = {}   # un campione per piattaforma l'ora, non uno per tenant

        with ThreadPoolExecutor(max_workers=thread) as pool:
            futuri = [pool.submit(_fetch, az) for az in aziende]
            for fut in as_completed(futuri):
                az, jobs, pagina, parziale, causa_parziale = fut.result()
                if jobs is None:
                    # Fetch fallita (rete, slug morto, piattaforma senza
                    # adapter). Va segnata comunque come tentata: senza
                    # questo, un'azienda che fallisce resta last_fetch NULL,
                    # torna in testa alla coda a ogni lotto e blocca per
                    # sempre le altre mai-viste dietro di lei — era la causa
                    # dei lotti «0 aziende» col tesoro fermo. Segnandola, va
                    # in fondo alla coda e si riprova solo molto piu' tardi.
                    _registra_errore_fetch(conn, az, az.get("_fetch_error") or "sconosciuto")
                    conn.commit()
                    stats["fallite"] = stats.get("fallite", 0) + 1
                    continue
                if az.get("_http_status") in (404, 410):
                    _registra_errore_fetch(conn, az, az["_http_status"])
                    conn.commit()
                    stats["fallite"] = stats.get("fallite", 0) + 1
                    continue
                stats["aziende"] += 1

                if az.get("_ukg_meta"):
                    meta = az["_ukg_meta"]
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE ats_companies SET "
                            "company_name=COALESCE(%s, company_name), "
                            "site_domain=COALESCE(site_domain,%s), "
                            "company_name_source=%s "
                            "WHERE platform_id=%s AND slug=%s",
                            (meta["company_name"],
                             normalize_company_domain(meta["site_domain"]),
                             meta.get("company_name_source") or "unresolved",
                             az["platform_id"], az["slug"]))
                    conn.commit()
                if az.get("_company_meta"):
                    meta = az["_company_meta"]
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE ats_companies SET "
                            "company_name=COALESCE(%s, company_name), "
                            "company_name_source=%s WHERE platform_id=%s AND slug=%s",
                            (meta["company_name"], meta["company_name_source"],
                             az["platform_id"], az["slug"]))
                    conn.commit()
                if not jobs:
                    # Zero con HTTP 200. Se il tenant aveva offerte, non ci
                    # si crede sulla parola: il ripiego cerca nella pagina
                    # le offerte d'archivio. Se ne ritrova, l'adapter e'
                    # MUTO (template cambiato): le offerte si rinfrescano,
                    # job_count resta, la lettura finisce in
                    # letture_sospette con un campione della pagina per
                    # chi dovra' riparare. Se non ne ritrova, la bacheca
                    # e' vuota davvero e si registra come tale.
                    _attive, confermate = _lettura_vuota(conn, az, pagina, campioni_ora)
                    if confermate:   # > 0 ritrovate, oppure -1 = pagina non credibile: mai «vuota»
                        stats["sospette"] = stats.get("sospette", 0) + 1
                        with conn.cursor() as cur:
                            cur.execute("UPDATE ats_companies SET last_fetch_at = now() "
                                        "WHERE platform_id = %s AND slug = %s",
                                        (az["platform_id"], az["slug"]))
                        conn.commit()
                        continue

                if _quarantena_crollo(conn, az, len(jobs)):
                    stats["quarantene"] = stats.get("quarantene", 0) + 1
                    continue
                lettura_iniziata = datetime.now(UTC)
                scritture_fallite = _scrivi_offerte(conn, jobs, stats)

                with conn.transaction(), conn.cursor() as cur:
                    if parziale or scritture_fallite:
                        cur.execute(
                            "UPDATE ats_companies SET last_fetch_at = now(), "
                            "lettura_parziale = true, lettura_parziale_causa = %s "
                            "WHERE platform_id = %s AND slug = %s",
                            ("scritture" if scritture_fallite else causa_parziale or "errore",
                             az["platform_id"], az["slug"]),
                        )
                    else:
                        cur.execute(
                            "UPDATE ats_jobs j SET "
                            "absent_since = COALESCE(j.absent_since, now()), "
                            "absence_count = j.absence_count + 1 "
                            "WHERE j.platform_id = %s AND j.slug = %s "
                            "AND j.expired_at IS NULL AND j.fetched_at < %s",
                            (az["platform_id"], az["slug"], lettura_iniziata),
                        )
                        stats["assenze_registrate"] = (
                            stats.get("assenze_registrate", 0) + cur.rowcount
                        )
                        cur.execute(
                            "UPDATE ats_companies SET last_fetch_at = now(), last_ok_at = now(), "
                            "job_count = %s, lettura_parziale = false, "
                            "lettura_parziale_causa = NULL, next_fetch_at = NULL, "
                            "fetch_failures = 0, fetch_error = NULL "
                            "WHERE platform_id = %s AND slug = %s",
                            (len(jobs), az["platform_id"], az["slug"]),
                        )
                if len(jobs):
                    log.info("  %s/%s: %d offerte",
                             az["platform_id"], az["slug"], len(jobs))

    return stats


def arricchisci(dsn: str, limite: int = 50) -> int:
    """Arricchisce le aziende che non hanno ancora dati Wikidata.

    Estrae i nomi azienda distinti dalle offerte, li cerca su Wikidata,
    mette in cache in organizations.
    """
    arricchite = 0
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            # Le aziende tracciate che non sono ancora in organizations.
            # Prima il nome leggibile, poi lo slug come ripiego.
            cur.execute("""
                SELECT COALESCE(ac.company_name, ac.slug) AS nome
                  FROM ats_companies ac
                 WHERE ac.is_active
                   AND COALESCE(ac.company_name, ac.slug) NOT IN (SELECT name FROM organizations)
                 ORDER BY ac.last_fetch_at DESC NULLS LAST
                 LIMIT %s
            """, (limite,))
            nomi = [r[0] for r in cur.fetchall() if r[0]]

        for nome in nomi:
            dati = cerca_wikidata(nome)
            if dati:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO organizations (name, wikidata_id, employees,
                          industry, logo_url, website, country)
                        VALUES (%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (name) DO UPDATE SET
                          wikidata_id = EXCLUDED.wikidata_id,
                          employees = EXCLUDED.employees,
                          industry = EXCLUDED.industry,
                          logo_url = EXCLUDED.logo_url,
                          website = EXCLUDED.website,
                          country = EXCLUDED.country,
                          enriched_at = now()
                    """, (nome, dati.get("wikidata_id"), dati.get("employees"),
                          dati.get("industry"), dati.get("logo_url"),
                          normalize_company_domain(dati.get("website")),
                          dati.get("country")))
                conn.commit()
                arricchite += 1
                log.info("  %s → %s (%s dipendenti)",
                         nome, dati.get("wikidata_id"), dati.get("employees"))
            else:
                log.info("  %s → non trovata su Wikidata", nome)

    return arricchite


def stats(dsn: str) -> None:
    with psycopg.connect(dsn) as conn:
        cur = conn.cursor()
        if not conn.closed:
            cur.execute("SELECT platform_id, count(*) FROM ats_jobs GROUP BY 1 ORDER BY 2 DESC")
            print("\nOfferte per piattaforma:")
            for platform, n in cur.fetchall():
                print(f"  {platform:<18} {n:>6}")
            cur.execute("SELECT count(*) FROM ats_companies")
            print(f"\nAziende tracciate: {cur.fetchone()[0]}")
            cur.execute("SELECT count(*) FROM organizations")
            print(f"Aziende arricchite: {cur.fetchone()[0]}")
            cur.execute("SELECT count(*) FROM job_classifications")
            print(f"Offerte classificate: {cur.fetchone()[0]}")
            cur.execute("""
                SELECT country, count(*) FROM ats_jobs
                WHERE country IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 10""")
            print("\nOfferte per paese:")
            for country, n in cur.fetchall():
                print(f"  {country:<6} {n:>6}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nivult.ats.runner", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--piattaforma", help="solo queste piattaforme (elenco con virgole: greenhouse,ashby,…)")
    ap.add_argument("--tenant", action="append", default=[], metavar="PIATTAFORMA:SLUG",
                    help="leggi solo questo tenant; ripetibile per un onboarding mirato")
    ap.add_argument("--salta", default=None,
                    help="MAI queste piattaforme (elenco con virgole): la "
                         "corsia di casa le lascia a Hetzner e viceversa")
    ap.add_argument("--stats", action="store_true", help="solo statistiche")
    ap.add_argument("--semina", action="store_true",
                    help="estrai aziende dal database di produzione (sola lettura)")
    ap.add_argument("--arricchisci", type=int, default=0, metavar="N",
                    help="arricchisci N aziende da Wikidata")
    ap.add_argument("--thread", type=int, default=10,
                    help="aziende interrogate in parallelo (default 10)")
    ap.add_argument("--solo-attivi", action="store_true",
                    help="corsia veloce: rivisita solo i tenant con offerte")
    ap.add_argument("--continuo", action="store_true",
                    help="cicla in continuo (per la corsia veloce)")
    ap.add_argument("--limite", type=int, default=None,
                    help="scarica solo le prime N aziende per priorita' "
                         "(per il demone a lotti; vuoto = tutte)")
    ap.add_argument("--schema", action="store_true",
                    help="dismesso: usa python -m nivult.migrate up --scope ats")
    args = ap.parse_args(argv)
    if args.schema:
        ap.error("--schema non applica più DDL runtime; "
                 "usa `python -m nivult.migrate up --scope ats`")
    tenant = []
    for valore in args.tenant:
        pid, sep, slug = valore.partition(":")
        if not sep or not pid.strip() or not slug.strip():
            ap.error(f"--tenant non valido: {valore!r}; atteso PIATTAFORMA:SLUG")
        tenant.append((pid.strip(), slug.strip()))

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s",
                        stream=sys.stderr)
    dsn = ATS_DSN
    print("database ATS:", re.sub(r"://([^:]+):[^@]*@", r"://\1:***@", dsn))   # mai la password in chiaro nei log

    if args.semina:
        dsn_prod = os.environ.get("DATABASE_URL",
                                  "postgresql://giusepperanno@127.0.0.1:5432/nivult_dev")
        n = semina_aziende(dsn, dsn_prod)
        print(f"seminate {n} aziende dal database di produzione")

    if not args.stats:
        salta = set(args.salta.split(",")) if args.salta else None
        if args.continuo:
            import time as _t
            while True:
                s = scrape(dsn, args.piattaforma, thread=args.thread,
                           limite=args.limite, solo_attivi=args.solo_attivi,
                           salta=salta, tenant=tenant)
                print("scrape:", s, flush=True)
                _t.sleep(5)
        s = scrape(dsn, args.piattaforma, thread=args.thread,
                   limite=args.limite, solo_attivi=args.solo_attivi,
                   salta=salta, tenant=tenant)
        if s.get("sospette"):
            print(f"\n⚠ {s['sospette']} letture SOSPETTE (adapter a zero su tenant con offerte ancora in pagina)")
        print(f"\nscrape: {s['aziende']} aziende, {s['offerte']} offerte "
              f"({s['nuove']} nuove, {s['aggiornate']} aggiornate, "
              f"{s.get('fallite', 0)} fallite)")

    if args.arricchisci:
        n = arricchisci(dsn, args.arricchisci)
        print(f"\narricchite {n} aziende da Wikidata")

    stats(dsn)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
