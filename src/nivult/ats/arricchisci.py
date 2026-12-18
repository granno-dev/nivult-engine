"""Arricchisce le offerte Phenom (e altre) leggendo le pagine di dettaglio.

    python -m nivult.ats.arricchisci --phenom --limite 5000

Phenom è la piattaforma con più offerte senza paese (40.000+): il sitemap
dà solo titolo e URL, ma la pagina di ogni offerta porta un JSON-LD
JobPosting completo — città, paese, data di pubblicazione. Una richiesta
per offerta, sparse su centinaia di domini aziendali: nessun server
sotto pressione.

Le offerte SuccessFactors e Radancy senza paese prendono come ripiego
il paese dell'azienda dal censimento (ats_companies.country) — meglio
di niente per il ponte, che comunque filtra per soglia.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import httpx
import psycopg
import html as html_mod


def _scrivi_a_lotti(conn, sql: str, righe: list, lotto: int = 200, tentativi: int = 6) -> int:
    """Gli UPDATE su ats_jobs a lotti PICCOLI, in ordine di id, con
    ritentativo sui deadlock.

    Un executemany da migliaia di righe in una transazione sola tiene
    lock di riga in ordine sparso per secondi, mentre lo sprint e lo
    scraper aggiornano le stesse righe nel loro ordine: e' un deadlock
    garantito (07/09/2026: «arricchisci paese» fallito quattro notti di
    fila). Lotti da 200 in ordine di id chiudono in millisecondi, e se
    il kernel di Postgres sceglie noi come vittima si riprova quel lotto
    e basta, senza perdere il lavoro dei precedenti.
    """
    if not righe:
        return 0
    righe = sorted(righe, key=lambda r: str(r[-1]))
    fatte = 0
    for i in range(0, len(righe), lotto):
        parte = righe[i:i + lotto]
        for k in range(tentativi):
            try:
                with conn.cursor() as cur:
                    cur.executemany(sql, parte)
                conn.commit()
                fatte += len(parte)
                break
            except psycopg.errors.DeadlockDetected:
                conn.rollback()
                if k == tentativi - 1:
                    raise
                import time as _t
                _t.sleep(0.5 * (k + 1))
    return fatte

log = logging.getLogger("nivult.ats.arricchisci")

# Il predicato d'autorita' in SQL: la riga e' stata scritta dal resolver con
# snapshot (scrittore A). Stesso significato di
# normalizzazione.geo_autorita_snapshot, sui campi esistenti — lo scrittore
# senza snapshot riempie i vuoti ma non sovrascrive e non azzera.
GEO_AUTORITA_SQL = ("geo_snapshot_version IS DISTINCT FROM 'pending'"
                    " AND geo_status = 'resolved'")

# La scrittura della pagina di dettaglio (costante di modulo: il banco la
# verifica senza DB). La pagina vince sull'URL (Arla mette /gb/en/ anche su
# Utrecht, 1,3%% dei casi misurato), ma su una riga gia' scritta dal resolver
# con snapshot non sostituisce: il paese non rimbalza piu' fra i due scrittori.
SQL_SCRITTURA_DETTAGLIO = f"""
                    UPDATE ats_jobs
                       SET country = CASE WHEN {GEO_AUTORITA_SQL}
                      THEN country ELSE COALESCE(%s, country) END,
                           city = COALESCE(city, %s),
                           location = COALESCE(location, %s),
                           posted_at = COALESCE(posted_at, %s),
                           raw = (CASE WHEN raw ? 'description' OR %s = '' THEN raw
                                  ELSE jsonb_set(raw, '{{description}}',
                                       to_jsonb(%s::text), true) END)
                                 || '{{"dettaglio_letto": true}}'::jsonb
                     WHERE id = %s
                """

ATS_DSN = os.environ.get(
    "ATS_DATABASE_URL",
    "postgresql://giusepperanno@127.0.0.1:5432/nivult_ats")

_NOMI_PAESI = {
    "ITALY": "IT", "FRANCE": "FR", "GERMANY": "DE", "DEUTSCHLAND": "DE",
    "SPAIN": "ES", "ESPANA": "ES", "UNITED KINGDOM": "GB", "NETHERLANDS": "NL",
    "BELGIUM": "BE", "SWEDEN": "SE", "SWITZERLAND": "CH", "AUSTRIA": "AT",
    "POLAND": "PL", "PORTUGAL": "PT", "DENMARK": "DK", "IRELAND": "IE",
    "NORWAY": "NO", "FINLAND": "FI", "UNITED STATES": "US", "USA": "US",
    "CANADA": "CA", "CHINA": "CN", "INDIA": "IN", "AUSTRALIA": "AU",
    "JAPAN": "JP", "BRAZIL": "BR", "MEXICO": "MX", "SINGAPORE": "SG",
    "LUXEMBOURG": "LU", "CZECH REPUBLIC": "CZ", "GREECE": "GR",
    "HUNGARY": "HU", "ROMANIA": "RO", "TURKEY": "TR", "ISRAEL": "IL",
}


def _iso(nome: str | None) -> str | None:
    if not nome:
        return None
    n = nome.strip().upper()
    if len(n) == 2 and n.isalpha():
        return n
    return _NOMI_PAESI.get(n)


def _testo_pulito(frammento: str | None) -> str | None:
    """HTML → testo: via <style>/<script>, via i tag, entita' sciolte.
    Le pagine SuccessFactors mettono un <style> dentro il blocco
    dell'annuncio, e Phenom consegna la descrizione gia' codificata
    (&lt;p&gt;…): senza questa pulizia il modello leggeva CSS."""
    if not frammento:
        return None
    import html as html_mod
    t = str(frammento)
    for _ in range(2):                      # &lt;p&gt; → <p> → via
        t = html_mod.unescape(t)
        t = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", t, flags=re.S | re.I)
        t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:30000] or None


def _estrai_microdata(html: str) -> dict:
    """Il JobPosting in MICRODATA (itemprop), come lo scrive SuccessFactors:
    <meta itemprop="addressCountry" content="US">, <meta itemprop=
    "datePosted" content="Fri Sep 04 00:00:00 UTC 2026">, oppure il solo
    <meta itemprop="streetAddress" content="Milano, IT">."""
    if "schema.org/JobPosting" not in html:
        return {}
    import html as html_mod

    def meta(prop: str) -> str | None:
        m = re.search(r'itemprop="%s"[^>]*\scontent="([^"]*)"' % prop, html)
        return html_mod.unescape(m.group(1)).strip() if m and m.group(1).strip() else None

    paese = _iso(meta("addressCountry"))
    citta = meta("addressLocality")
    via = meta("streetAddress")
    if via and (not paese or not citta):
        pezzi = [p.strip() for p in via.split(",") if p.strip()]
        if not paese:
            sigle = [p for p in pezzi if re.fullmatch(r"[A-Z]{2}", p)]
            paese = _iso(sigle[-1]) if sigle else None
        if not citta and pezzi and not re.fullmatch(r"[A-Z]{2}|\d+", pezzi[0]):
            citta = pezzi[0]
    dt = None
    data = meta("datePosted")
    if data:
        for fmt in ("%a %b %d %H:%M:%S %Z %Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(data.replace("UTC", "UTC"), fmt)
                break
            except ValueError:
                continue
    descr = None
    m = re.search(r'<div class="job">(.*?)<div class="(?:jobDetailsFooter|applylink|share|jobDisplayShell-footer)', html, re.S)
    if m:
        descr = _testo_pulito(m.group(1))
    if paese or citta or dt or descr:
        return {"country": paese, "city": citta, "posted_at": dt, "description": descr}
    return {}


def _estrai_testo_visibile(html: str) -> dict:
    """Ultima spiaggia: il testo visibile della pagina, senza JSON-LD.

    JazzHR pubblica pagine renderizzate dal server col testo nel corpo e
    un JSON-LD che descrive solo l'Organization (misurato il 26/09/2026 su
    applytojob.com): chi legge solo il JobPosting le marca mute e butta
    migliaia di descrizioni vere. Qui si spogliano script, stili, menu e
    piede e si prende il corpo, ma SOLO se e' lungo abbastanza da essere
    un annuncio: sotto i 400 caratteri e' il guscio JS di una pagina che
    non abbiamo saputo leggere, e un guscio non e' un testo."""
    t = html
    for _ in range(2):                      # &lt;p&gt; → <p> → via
        t = html_mod.unescape(t)
        t = re.sub(r"<(style|script|noscript|svg|header|footer|nav)[^>]*>.*?</\1>",
                   " ", t, flags=re.S | re.I)
        t = re.sub(r"<!--.*?-->", " ", t, flags=re.S)
        t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) < 400:
        return {}
    return {"country": None, "city": None, "posted_at": None,
            "description": t[:30000]}


def _estrai_jsonld(html: str) -> dict:
    """Il JSON-LD JobPosting dalla pagina, se c'è (altrimenti il microdata).
    Il parser e' UNO, condiviso (testo.jobposting_da_html): una copia
    divergente che non apriva le liste ha tenuto eploy senza testo per
    settimane (22/09/2026)."""
    from nivult.ats.testo import jobposting_da_html
    d = jobposting_da_html(html)
    if d:
        loc = d.get("jobLocation") or {}
        if isinstance(loc, list):
            loc = loc[0] if loc else {}
        addr = loc.get("address") or {}
        paese = _iso(addr.get("addressCountry"))
        citta = addr.get("addressLocality")
        data = d.get("datePosted")
        try:
            dt = datetime.fromisoformat(data) if data else None
        except ValueError:
            dt = None
        # la stessa guardia di jobposting._data (27/09/2026): gli
        # apprendistati scrivono la data di inizio, non di pubblicazione
        if dt is not None and dt.date() > (datetime.now().date() + timedelta(days=2)):
            dt = None
        # la descrizione viaggia nello stesso JSON-LD: buttarla
        # e' stata la differenza fra 0% e 90% su phenom
        descr = _testo_pulito(d.get("description"))
        if paese or citta or dt or descr:
            return {"country": paese, "city": citta,
                    "posted_at": dt, "description": descr}
    return _estrai_microdata(html)


# Le piattaforme il cui elenco NON porta sede/data/descrizione, e la
# pagina dell'annuncio si': Phenom (sitemap), SuccessFactors (sitemap e
# tile senza sede). La lettura di dettaglio e' cara — una richiesta per
# offerta — e va fatta una volta sola per offerta.
# 08/09/2026: anche chi arriva dall'elenco senza testo (JazzHR dal ripiego,
# CATSone, Recruiterbox, Cornerstone, Zoho): la pagina dell'annuncio porta
# il JSON-LD JobPosting, si legge una volta sola.
PIATTAFORME_DETTAGLIO = ("phenom", "successfactors", "jazzhr", "catsone", "recruiterbox", "cornerstone", "zohorecruit",
                         "breezy", "workday", "smartrecruiters", "oracle", "crelate", "traffit", "eploy", "taleez",
                         "rippling", "radancy", "bamboohr", "vincere", "hiringthing", "teamtailor", "pinpoint")


def arricchisci_phenom(dsn: str, limite: int = 5000, thread: int = 10) -> dict:
    return arricchisci_dettaglio(dsn, ("phenom",), limite, thread)


def arricchisci_dettaglio(dsn: str, piattaforme=PIATTAFORME_DETTAGLIO,
                          limite: int = 5000, thread: int = 10) -> dict:
    """Legge le pagine di dettaglio (JSON-LD o microdata JobPosting) delle
    offerte senza paese o senza descrizione, prima le piu' recenti."""
    stats = {"viste": 0, "paesi": 0, "citta": 0, "date": 0, "errori": 0}
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, url, platform_id FROM ats_jobs
                 WHERE platform_id = ANY(%s) AND expired_at IS NULL
                   AND (country IS NULL OR (SELECT v FROM unnest(ARRAY[raw->>'description', raw->>'content', raw->>'descriptionHtml', raw->>'descriptionPlain', raw->>'externalDescription', raw->>'jobDescription', raw->>'job_description', raw->>'Job_Description', raw->>'body', raw->>'content_html', raw->>'description_html', raw->>'descriptionBody', raw->>'text', raw->'_jobposting'->>'description', raw->>'ShortDescriptionStr']) v WHERE length(v) >= 80 LIMIT 1) IS NULL)
                   AND NOT (raw ? 'dettaglio_letto')
                 ORDER BY fetched_at DESC
                 LIMIT %s
            """, (list(piattaforme), limite))
            righe = cur.fetchall()
    # la lettura e' finita: si chiude qui la transazione (commit esplicito,
    # come in da_localita/da_azienda) in modo che nessun AccessShareLock su
    # ats_jobs resti attaccato al lavoro HTTP che segue.
    conn.commit()

    log.info("dettaglio %s: %d pagine da leggere (%d thread)", ",".join(piattaforme), len(righe), thread)
    per_piatt: dict = {}
    stats["per_piattaforma"] = per_piatt
    if not righe:
        return stats

    def leggi(riga):
        # Tre esiti distinti: il dict (anche {} = 200 senza JobPosting, o
        # 404/410 = pagina sparita: letta davvero, si marca e non si riprova)
        # oppure None = guasto di trasporto (timeout, 403, 429, 5xx): NON e'
        # un esito, l'offerta resta in coda (regola del 21/09).
        jid, url, pid = riga[0], riga[1], (riga[2] if len(riga) > 2 else "?")
        try:
            with httpx.Client(timeout=15, follow_redirects=True,
                              headers={"User-Agent": "nivult-ats/0.1"}) as c:
                r = c.get(url)
        except httpx.HTTPError:
            return jid, None
        if r.status_code == 200:
            d = _estrai_jsonld(r.text)
            if not d:
                # JazzHR e simili: testo nel corpo, JSON-LD solo
                # d'Organization. Il ripiego sul testo visibile e'
                # misurato (26/09): 7-13k caratteri veri per pagina.
                d = _estrai_testo_visibile(r.text)
            st_p = per_piatt.setdefault(pid, {"lette": 0, "testo": 0})
            st_p["lette"] += 1
            st_p["testo"] += 1 if d.get("description") else 0
            return jid, d
        if r.status_code in (404, 410):
            return jid, {}
        return jid, None

    risultati = []
    with ThreadPoolExecutor(max_workers=thread) as pool:
        futures = [pool.submit(leggi, r) for r in righe]
        for i, fut in enumerate(as_completed(futures)):
            try:
                jid, dati = fut.result()
                stats["viste"] += 1
                if dati is None:
                    # trasporto: niente marcatore, si riprova al prossimo giro
                    stats["errori"] += 1
                elif not dati:
                    risultati.append((jid, {}))   # letta e muta: non si riprova
                else:
                    stats["paesi"] += 1 if dati.get("country") else 0
                    stats["citta"] += 1 if dati.get("city") else 0
                    stats["date"] += 1 if dati.get("posted_at") else 0
                    stats["descrizioni"] = stats.get("descrizioni", 0) + (
                        1 if dati.get("description") else 0)
                    risultati.append((jid, dati))
            except Exception:
                stats["errori"] += 1
            if (i + 1) % 500 == 0:
                log.info("  … %d lette: %s", i + 1, stats)

    with psycopg.connect(dsn) as conn:
        _scrivi_a_lotti(conn, SQL_SCRITTURA_DETTAGLIO,
                      [(dati.get("country"), dati.get("city"), dati.get("city"), dati.get("posted_at"),
                       dati.get("description") or "", dati.get("description") or "", jid)
                      for jid, dati in risultati], lotto=50)
    return stats


# Il paese scritto NEL TESTO della localita'. Nomi per esteso nelle
# lingue in cui le piattaforme li scrivono davvero (inglese, lingua
# locale, italiano), piu' le sigle inequivocabili. NIENTE citta': sapere
# che «Boston» sta in America e' conoscenza geografica, e la regola di
# casa vieta di riempire a occhio — qui si legge solo cio' che la fonte
# ha scritto. «Georgia» manca apposta: e' uno stato USA e un paese.
PAESE_NEL_TESTO = {
    "IT": ["italy", "italia", "italien", "italie"],
    "FR": ["france", "francia", "frankreich", "frankrijk"],
    "DE": ["germany", "deutschland", "germania", "allemagne", "alemania"],
    "ES": ["spain", "espana", "españa", "spagna", "espagne", "spanien"],
    "PT": ["portugal", "portogallo"],
    "NL": ["netherlands", "nederland", "paesi bassi", "olanda", "the netherlands", "pays-bas"],
    "BE": ["belgium", "belgique", "belgie", "belgië", "belgio", "belgien"],
    "AT": ["austria", "osterreich", "österreich", "autriche"],
    "CH": ["switzerland", "schweiz", "svizzera", "suisse"],
    "GB": ["united kingdom", "great britain", "england", "scotland", "wales",
           "regno unito", "inghilterra", "uk"],
    "IE": ["ireland", "irlanda", "irland"],
    "SE": ["sweden", "sverige", "svezia", "suede", "suède"],
    "NO": ["norway", "norge", "norvegia"],
    "DK": ["denmark", "danmark", "danimarca"],
    "FI": ["finland", "suomi", "finlandia"],
    "PL": ["poland", "polska", "polonia", "polen"],
    "CZ": ["czech republic", "czechia", "cesko", "česko", "repubblica ceca"],
    "SK": ["slovakia", "slovensko", "slovacchia"],
    "HU": ["hungary", "magyarorszag", "magyarország", "ungheria"],
    "RO": ["romania", "românia"],
    "BG": ["bulgaria"],
    "GR": ["greece", "grecia", "hellas"],
    "HR": ["croatia", "hrvatska", "croazia"],
    "SI": ["slovenia", "slovenija"],
    "EE": ["estonia", "eesti"],
    "LV": ["latvia", "latvija", "lettonia"],
    "LT": ["lithuania", "lietuva", "lituania"],
    "LU": ["luxembourg", "lussemburgo", "luxemburg"],
    "US": ["united states", "usa", "u.s.a", "stati uniti", "estados unidos"],
    "CA": ["canada"],
    "MX": ["mexico", "méxico", "messico"],
    "BR": ["brazil", "brasil", "brasile"],
    "IN": ["india"],
    "CN": ["china", "cina"],
    "JP": ["japan", "giappone"],
    "AU": ["australia"],
    "TW": ["taiwan"],
    "SG": ["singapore"],
    "AE": ["united arab emirates", "uae", "dubai", "emirati arabi"],
    "TR": ["turkey", "turkiye", "türkiye", "turchia"],
}

_RX_PAESE = None


def _paese_dal_testo(testo: str):
    """L'ISO2 se il testo nomina UN paese solo; None se zero o piu' d'uno.

    L'ambiguita' non si scioglie, si salta: una riga che nomina due paesi
    («relocation from France to Germany») non insegna niente di certo.
    """
    import re as _re
    global _RX_PAESE
    if _RX_PAESE is None:
        coppie = []
        for iso, vv in PAESE_NEL_TESTO.items():
            for v in vv:
                # «New Mexico» e' uno stato USA, non il paese Messico.
                prefisso = r"(?<!new )" if iso == "MX" and v in ("mexico", "méxico", "messico") else ""
                coppie.append((_re.compile(prefisso + r"(?<![a-z])" + _re.escape(v) + r"(?![a-z])"),
                               iso))
        _RX_PAESE = coppie
    trovati = {iso for rx, iso in _RX_PAESE if rx.search(testo)}
    return trovati.pop() if len(trovati) == 1 else None


def arricchisci_da_localita(dsn: str) -> dict:
    """Il paese letto dal testo di `location`/`city`: riempie e CORREGGE.

    Nasce da un campione che parlava da solo: «Atlanta, GA, United
    States» con country=ES, «USA, PA, Brier Hill» con country=BE. Erano
    i regali di `--da-azienda`, che da' alle offerte il paese della sede
    del portale: giusto come ripiego, sbagliato quando la riga della
    localita' dichiara il paese per iscritto. Il testo della fonte batte
    la deduzione dalla sede, sempre — percio' questo passo va PRIMA di
    `--da-azienda` nel giro notturno, e in piu' corregge cio' che i giri
    passati hanno gia' sporcato.
    """
    riempiti = corretti = 0
    from .normalizzazione import geo_autorita_snapshot
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, COALESCE(location,'') || ' ' || COALESCE(city,''),
                       country, geo_snapshot_version, geo_status
                  FROM ats_jobs
                 WHERE expired_at IS NULL
                   AND (location IS NOT NULL OR city IS NOT NULL)
            """)
            righe = cur.fetchall()
        # La SELECT ha preso AccessShareLock su ats_jobs e lo terrebbe fino
        # al primo commit: un DDL notturno (AccessExclusive) si metteva in
        # coda dietro di noi, e i nostri UPDATE dietro di lui — deadlock,
        # 6 ritentativi inutili, notte persa (07/09/2026). Si chiude la
        # transazione di lettura PRIMA di scrivere.
        conn.commit()
        aggiorna = []
        for jid, testo, attuale, snap_version, snap_status in righe:
            iso = _paese_dal_testo(testo.lower())
            # Autorita' (flip-flop 10/12/2026): su una riga scritta dal
            # resolver con snapshot il testo non corregge ne' sostituisce:
            # riempie solo i vuoti, il valore non rimbalza piu'.
            if iso and iso != attuale and not geo_autorita_snapshot(
                    snap_version, snap_status):
                aggiorna.append((iso, jid))
                if attuale is None:
                    riempiti += 1
                else:
                    corretti += 1
        _scrivi_a_lotti(conn, "UPDATE ats_jobs SET country = %s WHERE id = %s", aggiorna)
    log.info("da_localita: %d riempiti, %d corretti dal testo",
             riempiti, corretti)
    return {"riempiti": riempiti, "corretti": corretti}


# Le piattaforme il cui raw porta il paese vero: il loro riempimento e'
# compito di mantenimento.arricchisci, e i loro paesi NON NULL non si
# toccano qui — potrebbero venire dal raw, che e' evidenza.
PIATTAFORME_RAW_PAESE = {"lever", "softgarden", "oracle", "cornerstone",
                         "greenhouse", "jibe",
                         # Fonti a paese CERTO o affidabile alla sorgente,
                         # da non azzerare mai: i servizi pubblici sono
                         # nazionali (il paese lo SA il servizio stesso),
                         # SmartRecruiters lo porta nel feed, le agenzie
                         # lo dichiarano, In-recruiting ha il campo nation.
                         # Senza questi in lista, l'arricchimento da-azienda
                         # cancellava il loro paese: era la causa di 200k+
                         # offerte «senza paese» scartate dal ponte.
                         "francetravail", "bundesanstellung",
                         "arbetsformedlingen", "eures", "smartrecruiters",
                         "agenzie", "inrecruiting"}
# Workday non e' in questa lista ma e' comunque intoccabile da da-azienda:
# lo salta del tutto (ha il suo passo, arricchisci_workday, che legge la
# sede dal path). Vedi il `continue` nel loop.


def arricchisci_da_azienda(dsn: str) -> dict:
    """Il paese DOMINANTE dell'azienda, misurato sui suoi annunci — non
    piu' la sede del portale.

    La versione precedente dava a ogni offerta senza paese il paese della
    sede, e il risultato era nel cluster Italia di un utente vero: Perth e
    Brisbane (Australia), Cholet e Tarn (Francia), Queretaro (Messico) —
    circa trenta offerte estere su quarantaquattro, tutte timbrate IT
    perche' il portale era censito in Italia. «Impreciso ma meglio di
    niente» era vero per il ponte di ieri; oggi il ponte consegna a utenti
    paganti, e un'offerta nel paese sbagliato e' peggio di nessuna.

    La regola nuova si fida solo di cio' che misura:

      1. l'EVIDENZA di un annuncio e' il paese scritto nel testo della sua
         localita' (`_paese_dal_testo`);
      2. un'azienda ha un paese DOMINANTE se almeno 3 suoi annunci hanno
         evidenza e almeno il 90%% concorda;
      3. gli annunci SENZA evidenza prendono il dominante dell'azienda —
         o NULL se l'azienda non ne ha uno. Anche quelli gia' timbrati:
         il timbro della sede non era evidenza, e tenerlo significherebbe
         non guarire mai i cluster gia' sporcati.

    NULL non e' una sconfitta: il ponte importa solo paesi certi, e
    un'offerta senza paese resta nell'archivio in attesa di evidenza
    migliore (una localita' compilata, un raw piu' ricco al rifetch).
    """
    from .geografia import paese_da_localita
    from .normalizzazione import geo_autorita_snapshot
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, platform_id, slug, location, city, country,
                       geo_snapshot_version, geo_status
                  FROM ats_jobs
                 WHERE expired_at IS NULL
            """)
            righe = cur.fetchall()
        # La SELECT ha preso AccessShareLock su ats_jobs e lo terrebbe fino
        # al primo commit: un DDL notturno (AccessExclusive) si metteva in
        # coda dietro di noi, e i nostri UPDATE dietro di lui — deadlock,
        # 6 ritentativi inutili, notte persa (07/09/2026). Si chiude la
        # transazione di lettura PRIMA di scrivere.
        conn.commit()

        evidenze: dict[tuple, dict] = {}
        con_evidenza: list[tuple] = []   # (id, paese_attuale, evidenza)
        senza: list[tuple] = []          # (id, azienda, paese_attuale, piattaforma)
        for jid, pid, slug, location, city, paese, snap_version, snap_status in righe:
            # Workday ha il suo passo autorevole (arricchisci_workday, che
            # legge la sede dal path): qui non la si tocca, ne' in
            # evidenza ne' in correzione, o i due passi si rincorrono.
            if pid == "workday":
                continue
            chiave = (pid, slug)
            testo = ((location or "") + " " + (city or "")).strip().lower()
            # Prima la localita' strutturata contro GeoNames (citta', stato,
            # paese da destra a sinistra), poi il paese scritto per esteso nel
            # testo come ripiego: cosi' «Mexico, MO» o «Jersey City, NJ» non
            # vengono letti come Messico o Jersey.
            ev = paese_da_localita(location) or paese_da_localita(city)
            if not ev:
                ev = _paese_dal_testo(testo) if testo else None
            if ev:
                conta = evidenze.setdefault(chiave, {})
                conta[ev] = conta.get(ev, 0) + 1
                # Autorita' (flip-flop 10/12/2026): la tabella legacy (o il
                # testo) non sostituisce un paese gia' scritto dal resolver
                # con snapshot: riempie i vuoti, non rimbalza.
                if ev != paese and not geo_autorita_snapshot(
                        snap_version, snap_status):
                    con_evidenza.append((jid, paese, ev))
            else:
                senza.append((jid, chiave, paese, pid))

        dominante: dict[tuple, str] = {}
        for chiave, conta in evidenze.items():
            tot = sum(conta.values())
            iso, n = max(conta.items(), key=lambda kv: kv[1])
            if tot >= 3 and n / tot >= 0.9:
                dominante[chiave] = iso

        aggiorna: list[tuple] = [(ev, jid) for jid, _, ev in con_evidenza]
        for jid, chiave, paese, pid in senza:
            if paese is not None:
                # Un paese gia' scritto su una riga SENZA localita' non
                # puo' venire dal testo: viene dal raw dell'adapter, dall'URL
                # (Phenom /gb/en/job/), dal servizio nazionale. E' evidenza,
                # non timbro — e il «timbro dalla sede» che questo ramo
                # doveva cancellare non esiste piu' da settimane. Il
                # 07/09/2026 questo azzeramento ha cancellato 37.321 paesi
                # buoni in una notte (15.009 Phenom appena ricavati
                # dall'URL) e le offerte senza paese sono SALITE da 150k a
                # 172k. Non si azzera mai: al massimo si riempie.
                continue
            voluto = dominante.get(chiave)
            if voluto is not None:
                aggiorna.append((voluto, jid))

        _scrivi_a_lotti(conn, "UPDATE ats_jobs SET country = %s WHERE id = %s", aggiorna)

        # Il dominante risale alle AZIENDE senza paese (26/09/2026): chi
        # pubblica il 90%+ delle offerte in un paese e' quasi certamente
        # registrato li', e il paese sblocca la coda dei registri. Fonte
        # dichiarata in country_source; mai sopra un paese gia' scritto.
        if dominante:
            chiavi = list(dominante)
            n_az = 0
            for i in range(0, len(chiavi), 5000):
                pezzo = chiavi[i:i + 5000]
                with conn.cursor() as cur:
                    cur.execute("""
                        UPDATE ats_companies ac
                           SET country = t.iso, country_source = 'dominante annunci (>=90%%)'
                          FROM (SELECT unnest(%s::text[]) AS platform_id,
                                       unnest(%s::text[]) AS slug,
                                       unnest(%s::text[]) AS iso) t
                         WHERE ac.platform_id = t.platform_id AND ac.slug = t.slug
                           AND ac.country IS NULL""",
                        ([k[0] for k in pezzo], [k[1] for k in pezzo],
                         [dominante[k] for k in pezzo]))
                    n_az += cur.rowcount
                conn.commit()
            log.info("da_azienda: %d aziende hanno preso il paese dal "
                     "dominante dei loro annunci", n_az)

    da_evidenza = len(con_evidenza)
    riempiti = len(aggiorna) - da_evidenza
    azzerati = 0
    log.info("da_azienda: %d da evidenza diretta, %d col dominante "
             "dell'azienda, %d senza evidenza azzerati (aziende con "
             "dominante: %d)", da_evidenza, riempiti, azzerati, len(dominante))
    return {"da_evidenza": da_evidenza, "riempiti": riempiti,
            "azzerati": azzerati, "aziende_con_dominante": len(dominante)}


def arricchisci_da_geonames(dsn: str, limite: int = 100_000) -> dict:
    """Ultimo ripiego: il paese dalla CITTA', via GeoNames (offline).

    Gli altri passi leggono un'evidenza — il paese scritto per esteso,
    il raw della fonte, la sede del portale. Restano le offerte la cui
    localita' e' solo una citta' («Delhi», «Studio City, CA», «Montreal,
    QC»): nessun paese scritto, ma la citta' quel paese lo dichiara.
    Questo passo la geocodifica contro i 4,8 milioni di localita' di
    GeoNames e assegna il paese. Tocca SOLO le offerte ancora senza
    paese: non sovrascrive mai un'evidenza gia' raccolta.

    Cio' che un paese non ce l'ha davvero — «Remote», «Worldwide»,
    «Europe», «2 Locations» — resta senza, ed e' giusto cosi'.
    """
    from .geografia import paese_da_localita
    riempiti = 0
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, location, city
                  FROM ats_jobs
                 WHERE expired_at IS NULL AND country IS NULL
                   AND (location IS NOT NULL OR city IS NOT NULL)
                 LIMIT %s
            """, (limite,))
            righe = cur.fetchall()
        aggiorna = []
        for jid, loc, city in righe:
            iso = paese_da_localita(loc) or paese_da_localita(city)
            if iso:
                aggiorna.append((iso, jid))
        riempiti = _scrivi_a_lotti(conn, "UPDATE ats_jobs SET country = %s WHERE id = %s", aggiorna)
    log.info("da_geonames: %d offerte geocodificate su %d senza paese",
             riempiti, len(righe))
    return {"riempiti": riempiti, "esaminate": len(righe)}


_RX_NLOC = re.compile(r"^\d+ Locations?$")


def _loc_da_path_workday(ep: str | None) -> str | None:
    """La sede primaria dall'URL Workday: «/job/<SEDE>/<titolo>_REQ-...».

    Workday scrive «2 Locations» nel campo localita' quando l'annuncio ha
    piu' sedi, ma il path dell'URL porta comunque la sede primaria —
    «New-York-USA---Remote», «Bucharest-Romania». Il primo segmento dopo
    /job/ e' quella sede; «---» separa i pezzi, «-» gli spazi.
    """
    if not ep:
        return None
    parti = [p for p in ep.split("/") if p]
    if len(parti) >= 3 and parti[0] == "job":
        return parti[1].replace("---", ", ").replace("-", " ").strip()
    return None


# I dipartimenti francesi d'oltremare col loro ISO2 proprio; tutti gli
# altri codici (01-95, 2A/2B) sono Francia metropolitana.
_DIP_DOMTOM = {"971": "GP", "972": "MQ", "973": "GF", "974": "RE",
               "975": "PM", "976": "YT", "977": "BL", "978": "MF",
               "984": "TF", "986": "WF", "987": "PF", "988": "NC"}
_RX_DIP_FR = re.compile(r"^\s*(\d{2,3}|2[ab])\s*-\s", re.I)


def arricchisci_francetravail(dsn: str) -> dict:
    """Il paese delle offerte France Travail dal codice dipartimento.

    France Travail scrive la localita' come «31 - Saint-Sulpice-sur-Lèze»:
    il prefisso e' il codice dipartimento, e QUELLO dice il paese in modo
    certo — 971-988 sono i territori d'oltremare (Martinica, Réunion...)
    col loro ISO, tutto il resto e' Francia metropolitana. E' la fonte
    autorevole, non la citta' geocodificata: «...-sur-...» ingannava il
    geocoder («sur» e' anche una citta' in Oman). Le offerte SENZA
    prefisso dipartimento (vere posizioni estere pubblicate da France
    Travail) non si toccano.
    """
    riempiti = corretti = 0
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, location, country FROM ats_jobs
                 WHERE platform_id = 'francetravail' AND expired_at IS NULL
                   AND location IS NOT NULL
            """)
            righe = cur.fetchall()
        aggiorna: list[tuple] = []
        for jid, location, paese in righe:
            m = _RX_DIP_FR.match(location)
            if not m:
                continue
            iso = _DIP_DOMTOM.get(m.group(1), "FR")
            if iso != paese:
                aggiorna.append((iso, jid))
                if paese is None:
                    riempiti += 1
                else:
                    corretti += 1
        _scrivi_a_lotti(conn, "UPDATE ats_jobs SET country=%s WHERE id=%s", aggiorna)
    log.info("francetravail: %d riempiti, %d corretti dal codice dipartimento",
             riempiti, corretti)
    return {"riempiti": riempiti, "corretti": corretti}


def _paese_workday(location: str | None, ep: str | None):
    """Il paese autorevole di un'offerta Workday, e da dove viene.

    Il campo `location` col resolver STRETTO viene prima: gestisce le
    virgole («Florence, SC» -> US, «Mumbai, MH» -> IN) e i nomi di paese
    scritti. Solo se la localita' e' vuota o il placeholder «N
    Locations», si ripiega sulla sede estratta dall'URL, dove citta',
    stato e paese sono parole staccate.
    """
    from .geografia import paese_da_localita, paese_da_testo_libero
    iso = paese_da_localita(location) if location else None
    if iso:
        return iso, "loc"
    if not location or _RX_NLOC.match(location):
        loc = _loc_da_path_workday(ep)
        if loc:
            iso = _paese_dal_testo(loc.lower()) or paese_da_testo_libero(loc)
            if iso:
                return iso, "path"
    return None, None


def arricchisci_workday(dsn: str, limite: int = 100_000) -> dict:
    """Riconcilia il paese delle offerte Workday, «N Locations» comprese.

    Workday e' l'ultimo grande blocco: molte offerte hanno «2 Locations»
    al posto della sede, ma la sede vera sta nel path dell'URL. Questo
    passo ricalcola il paese autorevole (il campo localita' prima, il
    path come ripiego), RIEMPIE cio' che manca e CORREGGE cio' che i giri
    passati hanno sbagliato. Il placeholder «N Locations», ormai inutile,
    viene sostituito dalla sede primaria leggibile. Cio' che non si
    risolve non si tocca qui: lo azzera semmai da-azienda, se senza
    evidenza.
    """
    riempiti = corretti = loc_migliorate = 0
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, location, country, raw->>'externalPath'
                  FROM ats_jobs
                 WHERE platform_id = 'workday' AND expired_at IS NULL
                 LIMIT %s
            """, (limite,))
            righe = cur.fetchall()
        agg_paese: list[tuple] = []
        agg_loc: list[tuple] = []
        for jid, location, paese, ep in righe:
            iso, _via = _paese_workday(location, ep)
            if iso and iso != paese:
                agg_paese.append((iso, jid))
                if paese is None:
                    riempiti += 1
                else:
                    corretti += 1
            # il placeholder «N Locations» non dice niente: al suo posto la
            # sede primaria leggibile, quando l'abbiamo geocodificata
            if iso and location and _RX_NLOC.match(location):
                sede = _loc_da_path_workday(ep)
                if sede:
                    agg_loc.append((sede, jid))
        _scrivi_a_lotti(conn, "UPDATE ats_jobs SET country=%s WHERE id=%s", agg_paese)
        loc_migliorate = _scrivi_a_lotti(conn, "UPDATE ats_jobs SET location=%s WHERE id=%s", agg_loc)
    log.info("workday: %d riempiti, %d corretti, %d localita' «N Locations» "
             "sostituite, su %d esaminate", riempiti, corretti,
             loc_migliorate, len(righe))
    return {"riempiti": riempiti, "corretti": corretti,
            "loc_migliorate": loc_migliorate, "esaminate": len(righe)}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)-8s %(message)s")
    ap = argparse.ArgumentParser(prog="nivult.ats.arricchisci",
                                 description=__doc__)
    ap.add_argument("--phenom", action="store_true",
                    help="(alias) legge le pagine di dettaglio Phenom")
    ap.add_argument("--dettaglio", action="store_true",
                    help="pagine di dettaglio (JSON-LD o microdata) di Phenom e SuccessFactors")
    ap.add_argument("--da-localita", action="store_true",
                    help="paese letto dal testo di location/city: riempie e corregge")
    ap.add_argument("--da-azienda", action="store_true",
                    help="paese del portale carriere come ripiego")
    ap.add_argument("--da-geonames", action="store_true",
                    help="ultimo ripiego: paese dalla citta' via GeoNames")
    ap.add_argument("--workday", action="store_true",
                    help="paese delle offerte Workday «N Locations» dall'URL")
    ap.add_argument("--francetravail", action="store_true",
                    help="paese France Travail dal codice dipartimento")
    ap.add_argument("--limite", type=int, default=5000)
    ap.add_argument("--thread", type=int, default=10)
    args = ap.parse_args(argv)

    if args.dettaglio:
        s = arricchisci_dettaglio(ATS_DSN, PIATTAFORME_DETTAGLIO, args.limite, args.thread)
        print(f"\nDettaglio: {s}")
    elif args.phenom:
        s = arricchisci_phenom(ATS_DSN, args.limite, args.thread)
        print(f"\nPhenom: {s}")
    if args.da_localita:
        esito = arricchisci_da_localita(ATS_DSN)
        print(f"Da localita: {esito}")
    if args.da_azienda:
        esito_a = arricchisci_da_azienda(ATS_DSN)
        print(f"\nDa azienda: {esito_a}")
    if args.da_geonames:
        esito_g = arricchisci_da_geonames(ATS_DSN, args.limite)
        print(f"\nDa geonames: {esito_g}")
    if args.workday:
        esito_w = arricchisci_workday(ATS_DSN, args.limite)
        print(f"\nWorkday dall'URL: {esito_w}")
    if args.francetravail:
        esito_ft = arricchisci_francetravail(ATS_DSN)
        print(f"\nFrance Travail dal dipartimento: {esito_ft}")
    if not (args.phenom or args.dettaglio or args.da_azienda or args.da_localita
            or args.da_geonames or args.workday or args.francetravail):
        ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
