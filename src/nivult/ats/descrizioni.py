"""Descrizioni mancanti: il fetch di dettaglio, incrementale e gentile.

Meta' delle piattaforme mette la descrizione gia' nella lista; l'altra
meta' la tiene solo nella pagina di dettaglio, una chiamata per offerta.
Qui la andiamo a prendere per chi ne e' privo e la salviamo dentro
`raw.description` — cosi' digest, board e arricchimento AI hanno il testo.

- SmartRecruiters (80k senza): `/v1/companies/{slug}/postings/{id}`,
  API CONDIVISA fra tutti i tenant: un solo worker, ~1.4/s, mai di piu'.
- Workday (53k senza): `/wday/cxs/{slug}/{site}{externalPath}` con le
  coordinate (server, site) gia' risolte nel censimento. Ogni tenant e'
  un'istanza enterprise separata: qualche worker in parallelo va bene.

Incrementale: prima le offerte piu' recenti; la chiave si scrive anche
vuota, cosi' un dettaglio senza testo non viene ritentato per sempre.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

import httpx
import psycopg

log = logging.getLogger("nivult.ats.descrizioni")

_UA = "Mozilla/5.0 (compatible; nivult-ats/1.0)"
_RITMO = 1.4          # richieste al secondo verso l'API condivisa


def _testo_jobad(d: dict) -> str | None:
    sezioni = (d.get("jobAd") or {}).get("sections") or {}
    pezzi = []
    for k in ("jobDescription", "qualifications", "additionalInformation",
              "companyDescription"):
        v = sezioni.get(k)
        if isinstance(v, dict) and v.get("text"):
            pezzi.append(str(v["text"]))
    testo = "\n\n".join(pezzi).strip()
    return testo[:30000] or None


def smartrecruiters(dsn: str, limite: int = 3000) -> dict:
    cli = httpx.Client(timeout=15, follow_redirects=True,
                       headers={"User-Agent": _UA,
                                "Accept": "application/json"})
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0}
    intervallo = 1.0 / _RITMO
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, slug, external_id FROM ats_jobs
             WHERE platform_id = 'smartrecruiters' AND expired_at IS NULL
               AND NOT (raw ? 'description')
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (limite,)).fetchall()
        for jid, slug, eid in righe:
            stats["esaminate"] += 1
            t0 = time.monotonic()
            testo = None
            letta = False
            try:
                r = cli.get("https://api.smartrecruiters.com/v1/companies/"
                            f"{slug}/postings/{eid}")
                if r.status_code == 200:
                    testo = _testo_jobad(r.json())
                    letta = True
                elif r.status_code in (404, 410):
                    letta = True        # il dettaglio non c'e' piu': esito definitivo
                elif r.status_code == 429:
                    log.warning("smartrecruiters 429: rallento")
                    time.sleep(20)
                else:
                    stats["errori"] += 1
            except (httpx.HTTPError, ValueError):
                stats["errori"] += 1
            # la chiave si scrive solo su una risposta vera (200, con o senza
            # testo; 404/410 = sparita): un guasto di trasporto non e' un
            # esito, l'offerta resta in coda (regola del 21/09)
            if letta:
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true)
                              WHERE id = %s""", (testo or "", jid))
                if testo:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
            resto = intervallo - (time.monotonic() - t0)
            if resto > 0:
                time.sleep(resto)
    cli.close()
    log.info("descrizioni smartrecruiters: %s", stats)
    return stats


# Piattaforme la cui PAGINA pubblica porta il JSON-LD JobPosting completo
# (verificato a campione, una per una): un solo estrattore le copre tutte,
# e oltre alla descrizione raccoglie paese, citta' e data quando mancano.
# 22/09/2026: aggiunte le sette della «coda lunga a zero testo» la cui
# pagina offerta emette JobPosting (sonda dal vivo: hirehive 48 KB di
# JSON incorporato, join, niceboard, paylocity, jobscore, jobsoid,
# digitalrecruiters).
# 29/09/2026: eploy e radancy — sonda dal vivo sulle pagine senza testo
# (apply.weightmans.com, jobs.veolia.com): JobPosting presente in
# entrambe. Insieme coprono ~5.700 attive rimaste senza.
_DA_PAGINA = ("jazzhr", "breezy", "teamtailor", "applicantstack",
              "freshteam", "vincere", "digitalrecruiters", "hirehive",
              "jobscore", "jobsoid", "join", "niceboard", "paylocity",
              "homerun", "taleez", "eploy", "radancy")

_LD = re.compile(r"<script[^>]*ld\+json[^>]*>(.*?)</script>", re.S | re.I)


def _jobposting(html: str) -> dict | None:
    """Deprecato come copia: il parser e' UNO, in testo.py (22/09/2026).
    Resta il nome per compatibilita' coi chiamanti di questo modulo."""
    from nivult.ats.testo import jobposting_da_html
    return jobposting_da_html(html)


def da_pagina(dsn: str, limite: int = 3000, thread: int = 10,
              piattaforme: tuple | None = None) -> dict:
    """Apre la pagina pubblica delle offerte senza descrizione e legge il
    JSON-LD. Ogni tenant vive sul suo sottodominio: il carico si spalma
    da solo. La chiave si scrive anche vuota SOLO se la pagina ha
    risposto 200 senza JobPosting; un errore di rete non marca niente.

    `piattaforme` sostituisce _DA_PAGINA: serve per la Bundesagentur,
    un host SOLO (un sito federale, non centomila sottodomini): pochi
    thread, per gentilezza e per non farsi bloccare."""
    from concurrent.futures import ThreadPoolExecutor
    piattaforme = piattaforme or _DA_PAGINA
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0,
             "paesi": 0}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, url, country FROM ats_jobs
             WHERE platform_id = ANY(%s) AND expired_at IS NULL
               AND NOT (raw ? 'description') AND url IS NOT NULL
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (list(piattaforme), limite)).fetchall()

        def leggi(riga):
            jid, url, paese = riga
            try:
                with httpx.Client(timeout=12, follow_redirects=True,
                                  headers={"User-Agent": _UA}) as cli:
                    r = cli.get(url)
            except httpx.HTTPError:
                return jid, None, None
            if r.status_code != 200:
                return jid, None, None
            jp = _jobposting(r.text) or {}
            descr = str(jp.get("description") or "")[:30000]
            paese_nuovo = None
            if not paese:
                loc = jp.get("jobLocation") or {}
                if isinstance(loc, list):
                    loc = loc[0] if loc else {}
                cc = ((loc.get("address") or {}).get("addressCountry")
                      if isinstance(loc, dict) else None)
                if isinstance(cc, dict):
                    cc = cc.get("name")
                if isinstance(cc, str) and len(cc.strip()) == 2:
                    paese_nuovo = cc.strip().upper()
            return jid, descr, paese_nuovo

        with ThreadPoolExecutor(max_workers=thread) as pool:
            for jid, descr, paese_nuovo in pool.map(leggi, righe):
                stats["esaminate"] += 1
                if descr is None:
                    stats["errori"] += 1     # rete: si riprovera'
                    continue
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true),
                                    country = COALESCE(country, %s)
                              WHERE id = %s""",
                          (descr, paese_nuovo, jid))
                if descr:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
                if paese_nuovo:
                    stats["paesi"] += 1
                if stats["esaminate"] % 500 == 0:
                    log.info("  … da_pagina %s", stats)
    log.info("descrizioni da_pagina: %s", stats)
    return stats


# Piattaforme dove la pagina NON offre il JSON-LD ma il testo c'e'
# comunque: nell'HTML servito dal server (icims col trucco mobile=true,
# catsone) o in un JSON incorporato negli script (werecruit, zoho;
# comeet: «description»: «\u003Cp\u003E…» nella pagina, 22/09/2026).
# Cornerstone resta fuori: guscio JS puro con API a token, cantiere a parte.
# Personio resta fuori per un motivo opposto (29/09/2026): la descrizione
# e' GIA' nel feed XML dell'adapter — la chiave esiste sempre, corta o
# vuota che sia, e la coda guarda la chiave; rileggere 16k pagine per
# forse 2k testi non vale il ferro.
_TESTO_PIATTAFORME = ("icims", "catsone", "werecruit", "zohorecruit",
                      "comeet")

# "description":"..." dentro gli script: almeno 200 caratteri, con gli
# escape JSON gestiti dal decoder vero (niente unescape a mano).
# 04/10/2026: anche la D maiuscola — UKG incorpora «"Description":"…» nel
# bootstrap della pagina OpportunityDetail.
_JSON_DESCR = re.compile(
    r'"(?:job_?[Dd]escription|[Dd]escription)"\s*:\s*'
    r'("(?:\\.|[^"\\]){200,}?")')


def _paragrafi(html: str) -> str | None:
    """I paragrafi densi della pagina: i nodi di testo lunghi sono la
    descrizione, quelli corti sono menu e briciole. Rozzezza voluta:
    regge il redesign delle piattaforme meglio di qualsiasi selettore."""
    import html as _h
    pulito = re.sub(r"(?s)<(script|style)[^>]*>.*?</\1>", " ", html)
    nodi = (_h.unescape(t).strip() for t in re.findall(r">([^<>]+)<", pulito))
    buoni = [n for n in nodi if len(n) >= 80]
    return "\n\n".join(buoni)[:30000] or None


def _testo_da_finestra(html: str) -> str:
    """HTML → testo conservando i capoversi: i tag di blocco diventano
    a-capo (i punti elenco non si perdono, come invece farebbe la sola
    caccia ai nodi densi), il resto sparisce. Niente dipendenze nuove."""
    import html as _h
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    t = re.sub(r"(?i)</(p|div|li|ul|ol|h[1-6]|tr)\s*>|<br[^>]*>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    righe = (re.sub(r"[ \t]+", " ", r).strip()
             for r in _h.unescape(t).splitlines())
    return "\n".join(r for r in righe if r).strip()


def _estrai_testo(pid: str, html: str) -> str:
    jp = _jobposting(html)
    if jp and jp.get("description"):
        return str(jp["description"])[:30000]
    if pid == "comeet":
        # il testo dell'offerta e' in custom_fields.details[].value;
        # il «description» in cima e' il profilo dell'azienda (misurato:
        # 661 caratteri lui, 4.414 il valore vero — 22/09/2026)
        det = re.search(r'"custom_fields"\s*:', html)
        if det:
            parti = []
            for m in re.finditer(r'"value"\s*:\s*("(?:\\.|[^"\\]){300,}?")',
                                 html[det.start():]):
                try:
                    parti.append(json.loads(m.group(1)))
                except ValueError:
                    pass
            if parti:
                m0 = _JSON_DESCR.search(html)
                testa = json.loads(m0.group(1)) if m0 else ""
                return "\n\n".join([testa] + parti)[:30000]
    m = _JSON_DESCR.search(html)
    if m:
        try:
            return str(json.loads(m.group(1)))[:30000]
        except ValueError:
            pass
    return _paragrafi(html) or ""


def da_testo(dsn: str, limite: int = 3000, thread: int = 8,
             piattaforme: tuple | None = None) -> dict:
    """Descrizioni per le piattaforme senza JSON-LD: si legge la pagina
    e si prende il testo dove sta. Errori di rete non marcano; una
    pagina 200 senza testo si' (niente riesami eterni).

    `piattaforme` restringe l'insieme: UKG (04/10/2026) sta su UN host
    condiviso (recruiting.ultipro.com, migliaia di tenant) e il JSON col
    testo e' incorporato nella pagina OpportunityDetail — si legge piano,
    a due thread, come la Bundesagentur."""
    from concurrent.futures import ThreadPoolExecutor
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, platform_id, url FROM ats_jobs
             WHERE platform_id = ANY(%s) AND expired_at IS NULL
               AND NOT (raw ? 'description') AND url IS NOT NULL
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (list(piattaforme or _TESTO_PIATTAFORME),
                           limite)).fetchall()

        def leggi(riga):
            jid, pid, url = riga
            if pid == "icims":
                # la versione dentro-iframe e' quella renderizzata dal
                # server col testo completo (mobile=true spesso no)
                url = url + ("&" if "?" in url else "?") + "in_iframe=1"
            try:
                with httpx.Client(timeout=15, follow_redirects=True,
                                  headers={"User-Agent": _UA}) as cli:
                    r = cli.get(url)
            except httpx.HTTPError:
                return jid, None
            if r.status_code != 200:
                return jid, None
            return jid, _estrai_testo(pid, r.text)

        with ThreadPoolExecutor(max_workers=thread) as pool:
            for jid, testo in pool.map(leggi, righe):
                stats["esaminate"] += 1
                if testo is None:
                    stats["errori"] += 1
                    continue
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true)
                              WHERE id = %s""", (testo, jid))
                if testo:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
                if stats["esaminate"] % 500 == 0:
                    log.info("  … da_testo %s", stats)
    log.info("descrizioni da_testo: %s", stats)
    return stats


def workday(dsn: str, limite: int = 3000, thread: int = 8) -> dict:
    from concurrent.futures import ThreadPoolExecutor
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT j.id, j.slug, ac.wd_server, ac.wd_instance,
                   j.raw->>'externalPath'
              FROM ats_jobs j
              JOIN ats_companies ac ON ac.platform_id = j.platform_id
                                   AND ac.slug = j.slug
             WHERE j.platform_id = 'workday' AND j.expired_at IS NULL
               AND NOT (j.raw ? 'description')
               AND ac.wd_server IS NOT NULL AND ac.wd_instance IS NOT NULL
               AND j.raw->>'externalPath' IS NOT NULL
             ORDER BY j.posted_at DESC NULLS LAST
             LIMIT %s""", (limite,)).fetchall()

        def leggi(riga):
            jid, slug, srv, site, percorso = riga
            url = (f"https://{slug}.{srv}.myworkdayjobs.com/wday/cxs/"
                   f"{slug}/{site}{percorso}")
            try:
                with httpx.Client(timeout=12, headers={
                        "User-Agent": _UA,
                        "Accept": "application/json"}) as cli:
                    r = cli.get(url)
                if r.status_code == 200:
                    testo = (r.json().get("jobPostingInfo") or {}) \
                        .get("jobDescription") or ""
                    return jid, str(testo)[:30000]
                if r.status_code in (404, 410):
                    return jid, ""      # sparita: esito definitivo, si marca
                return jid, None        # altro status: trasporto, si riprova
            except (httpx.HTTPError, ValueError):
                return jid, None

        with ThreadPoolExecutor(max_workers=thread) as pool:
            for jid, testo in pool.map(leggi, righe):
                stats["esaminate"] += 1
                if testo is None:
                    # guasto di trasporto: niente marcatore, l'offerta
                    # resta in coda (regola del 21/09)
                    stats["errori"] += 1
                    continue
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true)
                              WHERE id = %s""", (testo, jid))
                if testo:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
                if stats["esaminate"] % 500 == 0:
                    log.info("  … workday %s", stats)
    log.info("descrizioni workday: %s", stats)
    return stats


def inhire(dsn: str, limite: int = 3000, thread: int = 4) -> dict:
    """InHire: l'elenco pubblico non porta il testo, ma il dettaglio e'
    un JSON pubblico — /job-posts/public/pages/{jobId}/careerPage/default
    con X-Tenant (trovato nel bundle della SPA, 05/10/2026).

    9.800 offerte aspettavano un testo che nessuno leggeva: inhire non
    era fra le piattaforme di dettaglio e v1 le differiva a oltranza.
    L'API e' condivisa fra i tenant: pochi thread, come UKG."""
    from concurrent.futures import ThreadPoolExecutor
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, slug, external_id,
                   coalesce(raw->>'careerPageId', 'default')
              FROM ats_jobs
             WHERE platform_id = 'inhire' AND expired_at IS NULL
               AND NOT (raw ? 'description')
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (limite,)).fetchall()

        def leggi(riga):
            jid, slug, ext, pagina = riga
            url = (f"https://api.inhire.app/job-posts/public/pages/"
                   f"{ext}/careerPage/{pagina or 'default'}")
            try:
                with httpx.Client(timeout=12, headers={
                        "User-Agent": _UA, "Accept": "application/json",
                        "X-Tenant": slug}) as cli:
                    r = cli.get(url)
                if r.status_code == 200:
                    return jid, str(r.json().get("description") or "")[:30000]
                if r.status_code in (404, 410):
                    return jid, ""
                return jid, None
            except (httpx.HTTPError, ValueError):
                return jid, None

        with ThreadPoolExecutor(max_workers=thread) as pool:
            for jid, testo in pool.map(leggi, righe):
                stats["esaminate"] += 1
                if testo is None:
                    stats["errori"] += 1
                    continue
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true)
                              WHERE id = %s""", (testo, jid))
                if testo:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
                if stats["esaminate"] % 500 == 0:
                    log.info("  … inhire %s", stats)
    log.info("descrizioni inhire: %s", stats)
    return stats


def bamboohr(dsn: str, limite: int = 3000, thread: int = 8) -> dict:
    """BambooHR: la lista JSON non porta la descrizione, ma ogni offerta
    risponde in JSON su /careers/{id}/detail (result.jobOpening.description).
    Trovato il 22/09/2026: 60k attive senza testo. Ogni tenant e' un
    sottodominio suo: il carico si spalma da solo."""
    from concurrent.futures import ThreadPoolExecutor
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, url FROM ats_jobs
             WHERE platform_id = 'bamboohr' AND expired_at IS NULL
               AND NOT (raw ? 'description') AND url IS NOT NULL
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (limite,)).fetchall()

        def leggi(riga):
            jid, url = riga
            url = url.split("?")[0].rstrip("/") + "/detail"
            try:
                with httpx.Client(timeout=15, follow_redirects=True,
                                  headers={"User-Agent": _UA,
                                           "Accept": "application/json"}) as cli:
                    r = cli.get(url)
                if r.status_code == 200:
                    d = (r.json().get("result") or {}).get("jobOpening") or {}
                    return jid, str(d.get("description") or "")[:30000]
                if r.status_code in (404, 410):
                    return jid, ""          # sparita: esito definitivo
                return jid, None            # altro status: trasporto
            except (httpx.HTTPError, ValueError):
                return jid, None

        with ThreadPoolExecutor(max_workers=thread) as pool:
            for jid, testo in pool.map(leggi, righe):
                stats["esaminate"] += 1
                if testo is None:
                    stats["errori"] += 1     # trasporto: resta in coda
                    continue
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true)
                              WHERE id = %s""", (testo, jid))
                if testo:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
                if stats["esaminate"] % 500 == 0:
                    log.info("  … bamboohr %s", stats)
    log.info("descrizioni bamboohr: %s", stats)
    return stats


_NEXT_RIP = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def rippling(dsn: str, limite: int = 3000, thread: int = 8) -> dict:
    """Rippling: la lista (NEXT_DATA) non porta il testo, ma la pagina
    dell'offerta si': apiData.jobPost.description.{company,role,...}.
    Trovato il 22/09/2026: 5,5k attive senza testo."""
    from concurrent.futures import ThreadPoolExecutor
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, url FROM ats_jobs
             WHERE platform_id = 'rippling' AND expired_at IS NULL
               AND NOT (raw ? 'description') AND url IS NOT NULL
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (limite,)).fetchall()

        def leggi(riga):
            jid, url = riga
            try:
                with httpx.Client(timeout=15, follow_redirects=True,
                                  headers={"User-Agent": _UA}) as cli:
                    r = cli.get(url)
                if r.status_code != 200:
                    return jid, ("" if r.status_code in (404, 410) else None)
                m = _NEXT_RIP.search(r.text)
                if not m:
                    return jid, ""
                d = json.loads(m.group(1))
                descr = ((d.get("props") or {}).get("pageProps") or {})
                descr = (descr.get("apiData") or {}).get("jobPost") or {}
                descr = descr.get("description") or {}
                pezzi = [str(v) for v in descr.values()
                         if isinstance(v, str) and len(v) > 40]
                return jid, "\n\n".join(pezzi)[:30000]
            except (httpx.HTTPError, ValueError):
                return jid, None

        with ThreadPoolExecutor(max_workers=thread) as pool:
            for jid, testo in pool.map(leggi, righe):
                stats["esaminate"] += 1
                if testo is None:
                    stats["errori"] += 1     # trasporto: resta in coda
                    continue
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true)
                              WHERE id = %s""", (testo, jid))
                if testo:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
                if stats["esaminate"] % 500 == 0:
                    log.info("  … rippling %s", stats)
    log.info("descrizioni rippling: %s", stats)
    return stats


def eightfold(dsn: str, limite: int = 1500, thread: int = 6) -> dict:
    """Eightfold: la search pcsx non porta il testo, ma l'endpoint pubblico
    position_details?domain=…&position_id=… si' (data.jobDescription).
    Il dominio si legge dalla pagina /careers del tenant, come fa
    l'adapter alla raccolta. Trovato il 22/09/2026: 2,2k attive senza
    testo. Un tenant irraggiungibile non avvelena gli altri: il dominio
    si risolve per tenant e un fallimento conta come trasporto."""
    from concurrent.futures import ThreadPoolExecutor
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0}
    domini: dict = {}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, slug, external_id FROM ats_jobs
             WHERE platform_id = 'eightfold' AND expired_at IS NULL
               AND NOT (raw ? 'description')
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (limite,)).fetchall()

        def leggi(riga):
            jid, slug, eid = riga
            try:
                with httpx.Client(timeout=15, follow_redirects=True,
                                  headers={"User-Agent": _UA,
                                           "Accept": "application/json"}) as cli:
                    if slug not in domini:
                        try:
                            r0 = cli.get(f"https://{slug}/careers")
                            m = re.search(r'domain=([a-z0-9.-]+\.[a-z]{2,})',
                                          r0.text) or re.search(
                                r'"domain"\s*:\s*"([^"]+)"', r0.text)
                            domini[slug] = m.group(1) if m else None
                        except httpx.HTTPError:
                            domini[slug] = None
                    dom = domini[slug]
                    if not dom:
                        return jid, None      # tenant irrisolvibile: trasporto
                    r = cli.get(f"https://{slug}/api/pcsx/position_details",
                                params={"domain": dom, "position_id": eid})
                    if r.status_code == 200:
                        d = r.json().get("data") or {}
                        return jid, str(d.get("jobDescription") or "")[:30000]
                    if r.status_code in (404, 410):
                        return jid, ""        # sparita: esito definitivo
                    return jid, None
            except (httpx.HTTPError, ValueError):
                return jid, None

        with ThreadPoolExecutor(max_workers=thread) as pool:
            for jid, testo in pool.map(leggi, righe):
                stats["esaminate"] += 1
                if testo is None:
                    stats["errori"] += 1     # trasporto: resta in coda
                    continue
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true)
                              WHERE id = %s""", (testo, jid))
                if testo:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
                if stats["esaminate"] % 500 == 0:
                    log.info("  … eightfold %s", stats)
    log.info("descrizioni eightfold: %s", stats)
    return stats


def adp(dsn: str, limite: int = 1000, thread: int = 4) -> dict:
    """ADP Workforce Now: la lista job-requisitions non porta il testo,
    ma il dettaglio pubblico si': /job-requisitions/{itemID}?cid=… da'
    requisitionDescription. Il cid si ricava dalla pagina carriere del
    tenant, come fa l'adapter alla raccolta (22/09/2026)."""
    from concurrent.futures import ThreadPoolExecutor
    from nivult.ats.adapters import ADP
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0}
    cids: dict = {}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, slug, external_id FROM ats_jobs
             WHERE platform_id = 'adp' AND expired_at IS NULL
               AND NOT (raw ? 'description')
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (limite,)).fetchall()

        def leggi(riga):
            jid, slug, eid = riga
            try:
                with httpx.Client(timeout=15, follow_redirects=True,
                                  headers={"User-Agent": _UA}) as cli:
                    if slug not in cids:
                        cid = None
                        for host in (f"https://{slug}", f"https://www.{slug}"):
                            for path in ADP.PERCORSI:
                                try:
                                    r0 = cli.get(f"{host}{path}")
                                except httpx.HTTPError:
                                    continue
                                m = re.search(
                                    r'workforcenow\.adp\.com[^"]*?cid=([0-9a-f-]{36})',
                                    r0.text)
                                if m:
                                    cid = m.group(1)
                                    break
                            if cid:
                                break
                        cids[slug] = cid
                    cid = cids[slug]
                    if not cid:
                        return jid, None    # tenant irrisolvibile: trasporto
                    r = cli.get("https://workforcenow.adp.com/mascsr/default/"
                                "careercenter/public/events/staffing/v1/"
                                f"job-requisitions/{eid}", params={"cid": cid})
                    if r.status_code == 200:
                        return jid, str((r.json() or {}).get(
                            "requisitionDescription") or "")[:30000]
                    if r.status_code in (404, 410):
                        return jid, ""
                    return jid, None
            except (httpx.HTTPError, ValueError):
                return jid, None

        with ThreadPoolExecutor(max_workers=thread) as pool:
            for jid, testo in pool.map(leggi, righe):
                stats["esaminate"] += 1
                if testo is None:
                    stats["errori"] += 1     # trasporto: resta in coda
                    continue
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true)
                              WHERE id = %s""", (testo, jid))
                if testo:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
    log.info("descrizioni adp: %s", stats)
    return stats


def _finestra_sf(html: str) -> str:
    """Il testo di una pagina Career Site Builder, in entrambi i template
    server-rendered (misurati dal vivo il 29/09/2026):

    - variante NUOVA (careers.recordati.com): un blocco solo col
      marcatore data-careersite-propertyid="description";
    - variante VECCHIA (bertrandt.jobs.hr.cloud.sap): tante sezioni
      itemprop="description" una dopo l'altra — la finestra parte dalla
      prima e il bottone apply che la PRECEDE va ignorato (si cerca il
      marcatori di fine solo dopo l'inizio).

    La finestra finisce al primo fra aside «similar jobs», footer e
    bottone apply: oltre c'e' chrome di pagina, non annuncio. Il guscio
    solo-JS (canaldeempleo.es, meta tag e basta) qui non ha testo:
    pagina 200 senza marcatore = esito definitivo, come in da_pagina."""
    m = re.search(r'data-careersite-propertyid="description"', html)
    if not m:
        m = re.search(r'itemprop="description"', html)
    if not m:
        return ""
    inizio = html.find(">", m.end()) + 1   # si parte DOPO il tag del marcatore
    if inizio <= 0:
        return ""
    fini = [f for f in (html.find('<aside id="similar-jobs"', inizio),
                        html.find('id="footer"', inizio)) if f > inizio]
    ma = re.search(r'<a[^>]*class="[^"]*\bapply\b', html[inizio:], re.I)
    if ma:
        fini.append(inizio + ma.start())
    fine = min(fini) if fini else min(inizio + 80000, len(html))
    return _testo_da_finestra(html[inizio:fine])[:30000]


def successfactors(dsn: str, limite: int = 3000, thread: int = 8) -> dict:
    """SuccessFactors: l'elenco CSB non porta mai il testo e fin qui il
    dettaglio non lo leggeva NESSUNO (29/09/2026: 129.717 attive, 80.706
    senza descrizione — Recordati compresa). La pagina pubblica ha il
    blocco server-rendered: una chiamata per offerta, ogni tenant sul suo
    host e il carico si spalma da solo. Attenzione: il NUOVO CSB (Unified
    Data Model, jobs.sap.com) e' dietro Cloudflare e risponde 403 —
    trasporto, resta in coda; e' il prezzo della regola del 21/09."""
    from concurrent.futures import ThreadPoolExecutor
    stats = {"esaminate": 0, "riempite": 0, "vuote": 0, "errori": 0}
    with psycopg.connect(dsn, autocommit=True) as c:
        righe = c.execute("""
            SELECT id, url FROM ats_jobs
             WHERE platform_id = 'successfactors' AND expired_at IS NULL
               AND NOT (raw ? 'description') AND url IS NOT NULL
             ORDER BY posted_at DESC NULLS LAST
             LIMIT %s""", (limite,)).fetchall()

        def leggi(riga):
            jid, url = riga
            try:
                with httpx.Client(timeout=15, follow_redirects=True,
                                  headers={"User-Agent": _UA}) as cli:
                    r = cli.get(url)
                if r.status_code == 200:
                    return jid, _finestra_sf(r.text)
                if r.status_code in (404, 410):
                    return jid, ""          # sparita: esito definitivo
                return jid, None            # 403 Cloudflare e simili: trasporto
            except httpx.HTTPError:
                return jid, None

        with ThreadPoolExecutor(max_workers=thread) as pool:
            for jid, testo in pool.map(leggi, righe):
                stats["esaminate"] += 1
                if testo is None:
                    stats["errori"] += 1     # trasporto: resta in coda
                    continue
                c.execute("""UPDATE ats_jobs
                                SET raw = jsonb_set(raw, '{description}',
                                                    to_jsonb(%s::text), true)
                              WHERE id = %s""", (testo, jid))
                if testo:
                    stats["riempite"] += 1
                else:
                    stats["vuote"] += 1
                if stats["esaminate"] % 500 == 0:
                    log.info("  … successfactors %s", stats)
    log.info("descrizioni successfactors: %s", stats)
    return stats


def main(argv: list[str] | None = None) -> int:
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="nivult.ats.descrizioni")
    ap.add_argument("--smartrecruiters", action="store_true")
    ap.add_argument("--workday", action="store_true")
    ap.add_argument("--bamboohr", action="store_true")
    ap.add_argument("--rippling", action="store_true")
    ap.add_argument("--bundesanstellung", action="store_true",
                    help="DISATTIVATA il 16/12/2026 (compliance: fonte esclusa)")
    ap.add_argument("--eightfold", action="store_true",
                    help="position_details pcsx di Eightfold (dettaglio per offerta)")
    ap.add_argument("--adp", action="store_true",
                    help="requisitionDescription di ADP Workforce Now (dettaglio per offerta)")
    ap.add_argument("--successfactors", action="store_true",
                    help="blocco description server-rendered delle pagine CSB")
    ap.add_argument("--da-pagina", action="store_true")
    ap.add_argument("--da-testo", action="store_true")
    ap.add_argument("--ukg", action="store_true",
                    help="UKG: il testo e' nel JSON incorporato della pagina; "
                         "host unico condiviso, pochi thread per gentilezza")
    ap.add_argument("--inhire", action="store_true",
                    help="InHire: dettaglio JSON pubblico con X-Tenant")
    ap.add_argument("--limite", type=int, default=3000)
    args = ap.parse_args(argv)
    if args.bundesanstellung:
        from .servizi_pubblici import _MOTIVO_ESCLUSIONE
        ap.error(f"bundesanstellung: {_MOTIVO_ESCLUSIONE}")
    dsn = os.environ.get(
        "ATS_DATABASE_URL",
        "postgresql://giusepperanno@127.0.0.1:5432/nivult_ats")
    if args.workday:
        print(workday(dsn, args.limite))
    if args.bamboohr:
        print(bamboohr(dsn, args.limite))
    if args.rippling:
        print(rippling(dsn, args.limite))
    if args.eightfold:
        print(eightfold(dsn, args.limite))
    if args.adp:
        print(adp(dsn, args.limite))
    if args.successfactors:
        print(successfactors(dsn, args.limite))
    if args.bundesanstellung:
        print(da_pagina(dsn, args.limite, thread=2,
                        piattaforme=("bundesanstellung",)))
    if args.da_pagina:
        print(da_pagina(dsn, args.limite))
    if args.da_testo:
        print(da_testo(dsn, args.limite))
    if args.ukg:
        print(da_testo(dsn, args.limite, thread=2, piattaforme=("ukg",)))
    if args.inhire:
        print(inhire(dsn, args.limite))
    if args.smartrecruiters or not (args.workday or args.da_pagina
                                    or args.da_testo or args.bamboohr
                                    or args.rippling or args.bundesanstellung
                                    or args.eightfold or args.adp
                                    or args.successfactors or args.ukg
                                    or args.inhire):
        print(smartrecruiters(dsn, args.limite))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
