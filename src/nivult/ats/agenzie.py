"""Le agenzie per il lavoro italiane, lette alla fonte.

Le agenzie valgono la fetta piu' grossa del mercato italiano degli
annunci — e pubblicano tutto in chiaro, perche' vogliono stare su
Google for Jobs: sitemap dedicata alle offerte + JSON-LD JobPosting
su ogni pagina di dettaglio. Misurato il 2026-09-03:

    randstad.it      5.000 URL   JSON-LD presente
    gigroup.it       3.361 URL   JSON-LD presente
    umana.it         1.092 URL   JSON-LD presente
    adecco.com/it    6.320 URL   JSON-LD presente (sitemap per paese)
    manpower.it      8.000 URL   JSON-LD presente
    openjobmetis.it  1.916 URL   JSON-LD ASSENTE (parse HTML, dopo)

Il giro e' semplice e onesto: si legge la sitemap delle offerte, si
scaricano solo le pagine MAI viste (le altre si rinfrescano solo nel
timestamp), si estrae il JobPosting. Niente browser, niente login,
nessun termine violato: e' il canale che le agenzie stesse offrono
ai motori di ricerca.
"""

from __future__ import annotations

import argparse
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
import psycopg

from .adapters import senza_nulli
from .contratto import normalizza as normalizza_contratto

# le funzioni pure del JobPosting stanno in jobposting.py, condivise col
# lettore generico delle career page (jsonld.py)
from .jobposting import _data, _estrai_ld, _jobposting, _loc, _luogo, _sitemap_urls  # noqa: F401
from .runner import ATS_DSN

log = logging.getLogger("nivult.ats.agenzie")

UA = {"User-Agent": "Mozilla/5.0 (compatible; nivult-ats/1.0; "
                    "+https://nivult.com)"}

# Solo agenzie con JSON-LD verificato a mano entrano qui; le altre
# aspettano il loro lettore. La sitemap e' quella DELLE OFFERTE, non
# quella generale del sito.
AGENZIE = {
    "randstad": {
        "nome": "Randstad Italia",
        "paese": "IT",
        "sitemaps": [
            "https://www.randstad.it/sitemaps/jobs/it/sitemap-jobdetails.xml",
            "https://www.randstad.it/sitemaps/jobs/it/sitemap-jobdetails-2.xml",
        ],
    },
    "gigroup": {
        "nome": "Gi Group",
        "paese": "IT",
        "sitemaps": ["https://www.gigroup.it/offerte-sitemap.xml"],
    },
    "umana": {
        "nome": "Umana",
        "paese": "IT",
        "sitemaps": ["https://www.umana.it/jobs-sitemap.xml"],
    },
    # Adecco e' migrata sulla piattaforma globale adecco.com: una
    # sitemap-offerte per paese (60 paesi!). Qui l'Italia; Francia,
    # Germania e Spagna sono a un rigo di distanza quando serviranno.
    "adecco": {
        "nome": "Adecco Italia",
        "paese": "IT",
        "sitemaps": ["https://www.adecco.com/sitemap-jobs-italy-it.xml"],
    },
    "manpower": {
        "nome": "Manpower Italia",
        "paese": "IT",
        "thread": 2,   # 429 facile: va preso con calma
        "sitemaps": [("https://www.manpower.it/sitemap/italy/"
                      "it-manpower/sitemap_job-offer.xml")],
    },
    # Helplavoro e' un portale dove le agenzie pubblicano direttamente:
    # 34.482 URL in quattro sitemap, JSON-LD su ogni annuncio. Portera'
    # doppioni delle agenzie che leggiamo gia' alla fonte — e' il ponte
    # e il dedup del motore a doverli riconoscere, non questo lettore.
    "helplavoro": {
        "nome": "Helplavoro (portale agenzie)",
        "paese": "IT",
        "thread": 2,   # 429 facile: va preso con calma
        "sitemaps": [f"https://www.helplavoro.it/xmlofferte{i}/sitemap.xml"
                     for i in (1, 2, 3, 4)],
    },
    # Eurointerim non pubblica JSON-LD: si legge l'HTML, che per fortuna
    # e' statico e ordinato (h1 = titolo, «Luogo di lavoro: Citta' (PR)»).
    "eurointerim": {
        "nome": "Eurointerim",
        "paese": "IT",
        "sitemaps": ["https://www.eurointerim.it/job-sitemap.xml",
                     "https://www.eurointerim.it/job-sitemap2.xml"],
        "html": {
            "titolo": r"<h1[^>]*>(.*?)</h1>",
            "luogo": r"Luogo di lavoro[^:]*:\s*(?:</?\w+>|\s)*([^<]{2,60})",
        },
    },
}


def _estrai_html(html: str, regole: dict):
    """Un JobPosting minimo cavato dall'HTML, per i siti senza JSON-LD."""
    m = re.search(regole["titolo"], html, re.DOTALL | re.IGNORECASE)
    if not m:
        return None
    titolo = re.sub(r"<[^>]+>", "", m.group(1)).strip()
    if not titolo:
        return None
    jp = {"title": titolo}
    ml = re.search(regole["luogo"], html, re.DOTALL | re.IGNORECASE)
    if ml:
        luogo = ml.group(1).strip().strip(":").strip()
        jp["jobLocation"] = {"address": {"addressLocality": luogo}}
    return jp


class _Tetto429:
    """Contatore thread-safe dei 429: oltre il massimo l'agenzia si salta."""

    def __init__(self, massimo: int):
        self.massimo = massimo
        self.n = 0
        self.lock = threading.Lock()

    def troppi(self) -> bool:
        with self.lock:
            self.n += 1
            return self.n > self.massimo


# Marcatore interno: un _scarica lo restituisce quando il contatore 429
# scatta, cosi' il loop principale chiude l'agenzia invece di contarlo
# come semplice errore di pagina.
_TETTO_429 = "tetto retry 429 superato"


def _scarica(client, cfg, contatore_429, stop):
    def _uno(u: str):
        if stop.is_set():
            return u, None, "interrotto"
        try:
            r = client.get(u)
            # 429: il sito chiede di rallentare. Si aspetta il tempo che
            # indica (Retry-After) e si ritenta una volta sola — ma se i
            # 429 diventano una tempesta (oltre il tetto) si chiude
            # l'agenzia: meglio un'agenzia saltata che tre ore ferme.
            if r.status_code == 429:
                if contatore_429.troppi():
                    stop.set()
                    return u, None, _TETTO_429
                pausa = r.headers.get("Retry-After")
                time.sleep(min(float(pausa), 15) if pausa
                           and pausa.isdigit() else 5)
                if stop.is_set():
                    return u, None, "interrotto"
                r = client.get(u)
                if r.status_code == 429 and contatore_429.troppi():
                    stop.set()
                    return u, None, _TETTO_429
            if r.status_code != 200:
                return u, None, f"http {r.status_code}"
            jp = _estrai_ld(r.text)
            if not jp and cfg.get("html"):
                jp = _estrai_html(r.text, cfg["html"])
            return u, jp, None
        except httpx.HTTPError as e:
            return u, None, str(e)
    return _uno


def _scarica_tutti(client, cfg, nuove, thread, scadenza, max_429):
    """Scarica le pagine NUOVE: nessuna connessione al db aperta qui —
    durante la rete non esiste transazione che possa andare in idle."""
    if not nuove:
        return [], None
    stop = threading.Event()
    contatore_429 = _Tetto429(max_429)
    risultati = []
    motivo = None
    with ThreadPoolExecutor(max_workers=cfg.get("thread", thread)) as pool:
        futs = [pool.submit(_scarica(client, cfg, contatore_429, stop), u)
                for u in nuove]
        for f in as_completed(futs):
            if time.monotonic() > scadenza:
                motivo = "tetto tempo esaurito"
                break
            u, jp, err = f.result()
            if err == _TETTO_429:
                motivo = f"tetto retry 429 superato ({max_429})"
                break
            risultati.append((u, jp, err))
        stop.set()
        pool.shutdown(wait=True, cancel_futures=True)
    return risultati, motivo


def _su_db(dsn, slug, cosa, funzione):
    """Esegue funzione(conn) su una connessione fresca e committa alla
    fine. Se il server ha chiuso la connessione, riconnette e riprova una
    volta sola: gli scritti qui sono idempotenti (ON CONFLICT / UPDATE)."""
    for tentativo in (1, 2):
        try:
            with psycopg.connect(dsn) as conn:
                return funzione(conn)
        except psycopg.OperationalError as e:
            log.warning("%s: %s: connessione persa (tentativo %d/2): %s",
                        slug, cosa, tentativo, e)
            if tentativo == 2:
                raise


def _leggi_gia(conn, slug):
    return {r[0] for r in conn.execute(
        "SELECT external_id FROM ats_jobs "
        "WHERE platform_id='agenzie' AND slug=%s", (slug,))}


def _rinfresca(conn, slug, ancora):
    # le offerte gia' viste e ancora in sitemap: vive, si
    # rinfresca il timestamp cosi' la manutenzione non le spegne
    for i in range(0, len(ancora), 500):
        conn.execute(
            "UPDATE ats_jobs SET fetched_at = now() "
            "WHERE platform_id='agenzie' AND slug=%s "
            "AND external_id = ANY(%s)",
            (slug, ancora[i:i + 500]))


def _salva_nuove(conn, slug, cfg, risultati):
    conteggi = {"nuove": 0, "senza_ld": 0, "errori": 0}
    for u, jp, err in risultati:
        if err:
            conteggi["errori"] += 1
            continue
        if not jp:
            conteggi["senza_ld"] += 1
            continue
        titolo = (jp.get("title") or "").strip()
        if not titolo:
            conteggi["senza_ld"] += 1
            continue
        citta, paese = _luogo(jp)
        # se il dato grezzo tace, si eredita il paese DELLA
        # SORGENTE — mai un "IT" cieco: il giorno che Adecco
        # Francia entra, le sue offerte non diventano italiane
        paese = paese or cfg.get("paese")
        org = jp.get("hiringOrganization") or {}
        if isinstance(org, dict) and org.get("name"):
            jp.setdefault("company", {"name": org["name"]})
        conn.execute("""
            INSERT INTO ats_jobs
              (platform_id, slug, external_id, title, url,
               location, country, city, posted_at,
               employment_type, raw)
            VALUES ('agenzie', %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s)
            ON CONFLICT (platform_id, slug, external_id) DO UPDATE SET
              title = EXCLUDED.title,
              city = EXCLUDED.city, raw = CASE WHEN ats_jobs.raw ? 'description' AND NOT (EXCLUDED.raw ? 'description') THEN EXCLUDED.raw || jsonb_build_object('description', ats_jobs.raw->'description') ELSE EXCLUDED.raw END,
              -- COALESCE, non assegnazione secca: un paese
              -- gia' scritto non va perso se oggi arriva vuoto
              country = COALESCE(EXCLUDED.country, ats_jobs.country),
              fetched_at = now()
        """, (slug, u, titolo[:300], u, citta,
              paese, citta, _data(jp),
              normalizza_contratto(str(jp.get("employmentType") or "")),
              psycopg.types.json.Json(senza_nulli(jp))))
        conteggi["nuove"] += 1
    return conteggi


def _un_agenzia(dsn, slug, cfg, stats, limite, thread,
                max_minuti, max_429) -> None:
    """Un'agenzia sola: sitemap, eventuale rinfresco timestamp, download
    delle pagine nuove, salvataggio. I tetti (tempo e 429) la chiudono
    senza far fallire il passo: finisce «saltata» nel riepilogo."""
    scadenza = (time.monotonic() + max_minuti * 60
                if max_minuti and max_minuti > 0 else float("inf"))
    with httpx.Client(timeout=25, headers=UA,
                      follow_redirects=True) as client:
        urls = _sitemap_urls(client, cfg["sitemaps"])
        stats["in_sitemap"] = len(urls)
        if time.monotonic() > scadenza:
            stats["saltata"] = "tetto tempo esaurito (sitemap)"
            return
        gia = _su_db(dsn, slug, "gia-viste",
                     lambda conn: _leggi_gia(conn, slug))
        ancora = list(urls & gia)
        if ancora:
            _su_db(dsn, slug, "rinfresca",
                   lambda conn: _rinfresca(conn, slug, ancora))
        nuove = sorted(urls - gia)[:limite]
        risultati, motivo = _scarica_tutti(
            client, cfg, nuove, thread, scadenza, max_429)
    if risultati:
        conteggi = _su_db(dsn, slug, "salvataggio",
                          lambda conn: _salva_nuove(conn, slug, cfg, risultati))
        stats.update(conteggi)
    if motivo:
        log.warning("%s: %s (%d pagine su %d salvate)", slug, motivo,
                    len(risultati), len(nuove))
        stats["saltata"] = motivo


def raccogli(dsn: str, quali: list[str] | None, limite: int,
             thread: int, max_minuti: float = 15.0,
             max_429: int = 60) -> dict:
    # 09/12/2026: una fonte capricciosa non deve buttare ore al nightly.
    # Per ogni agenzia: commit alla fine, mai una transazione aperta durante
    # la rete, tetto di tempo (max_minuti) e tetto di retry sui 429 (max_429);
    # superati, l'agenzia finisce «saltata» nel riepilogo e le altre
    # proseguono. Connessione chiusa dal server: riconnessione e via.
    _su_db(dsn, "-", "bootstrap", lambda conn: conn.execute("""
        INSERT INTO ats_platforms (id, name, is_active, api_type, notes)
        VALUES ('agenzie', 'Agenzie per il lavoro (sitemap+JSON-LD)',
                true, 'jsonld',
                'il canale che le agenzie offrono a Google for Jobs')
        ON CONFLICT (id) DO NOTHING"""))

    esito: dict = {}
    for slug, cfg in AGENZIE.items():
        if quali and slug not in quali:
            continue
        stats = {"in_sitemap": 0, "nuove": 0, "senza_ld": 0, "errori": 0}
        try:
            _un_agenzia(dsn, slug, cfg, stats, limite, thread,
                        max_minuti, max_429)
        except psycopg.OperationalError as e:
            log.error("%s: database irraggiungibile dopo riconnessione: %s",
                      slug, e)
            stats["saltata"] = f"database: {e}"
        except Exception:
            log.exception("%s: guasto inatteso, salto l'agenzia", slug)
            stats["saltata"] = "guasto inatteso"
        esito[slug] = stats
        log.info("%s: %s", slug, stats)
    return esito


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(message)s")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--agenzie", default="",
                    help="lista separata da virgole; vuoto = tutte")
    ap.add_argument("--limite", type=int, default=6000,
                    help="pagine nuove per agenzia per corsa")
    ap.add_argument("--thread", type=int, default=6)
    ap.add_argument("--max-minuti", type=float, default=15.0,
                    help="minuti di tetto per singola agenzia (0 = nessuno)")
    ap.add_argument("--max-429", type=int, default=60,
                    help="retry su 429 oltre i quali l'agenzia si salta "
                         "(0 = nessuno)")
    args = ap.parse_args()
    quali = [a.strip() for a in args.agenzie.split(",") if a.strip()]
    print(raccogli(ATS_DSN, quali or None, args.limite, args.thread,
                   max_minuti=args.max_minuti, max_429=args.max_429))


if __name__ == "__main__":
    main()
