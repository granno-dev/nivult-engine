"""La sentinella, seconda versione: GESTIONE DI INCIDENTI, non lista di
sintomi. Riprogettata il 2026-09-06 sera su richiesta di Giuseppe
(«ricevo notifiche, poi mi dici che va tutto bene e devo aspettare che
sparisca da sola; se intervieni, l'allarme deve sparire»).

Principi:
  1. Ogni controllo misura IL PRESENTE: «e' rotto adesso?». Niente finestre
     di 24 ore che restano accese a guasto risolto.
  2. Ogni incidente ha una scheda nel database (`incidenti`): chiave stabile,
     gravita', stato (sospetto / aperto / in_cura / risolto), chi l'ha
     risolto, quando. Il cruscotto la legge; a risolto, sparisce dal
     riquadro rosso e resta nello storico.
  3. Un incidente = un messaggio Telegram, che viene MODIFICATO quando si
     risolve. Niente «rientrato» separati.
  4. Tre gravita': critica (Telegram + mail subito), avviso (Telegram),
     info (solo cruscotto + riepilogo delle 07:00).
  5. Dopo una cura (pronto soccorso, medico, o Giuseppe che rilancia la
     sentinella) i controlli si rifanno nello stesso giro: se la
     condizione e' sparita, l'incidente si chiude subito.
  6. Un demone visto giu' una volta e' un sospetto; al secondo giro
     consecutivo diventa incidente (i riavvii da deploy non fanno rumore).

Gira da cron ogni 5 minuti come root. Log: /var/log/nivult-sentinella.log.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import smtplib
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from email.mime.text import MIMEText
from pathlib import Path

ENV = "/opt/nivult/.env"
DESTINATARIO = "g.ranno@outlook.com"
ESCALAZIONE_ORE = 6          # un critico ancora aperto dopo 6h: un solo richiamo

DEMONI = ["nivult-scrape", "nivult-scrape-veloce", "nivult-scrape-cpx52",
          "nivult-profonda", "nivult-scoperta", "nivult-arricchisci",
          "nivult-volano", "nivult-certificati", "nivult-api",
          "nivult-testi"]
BOLLINO = {"critica": "🔴", "avviso": "🟠", "info": "⚪"}
# catena notturna + export: i log che la sentinella legge per i controlli di
# freschezza, e il file-epoch della pausa catena. Sono costanti (non letterali
# nel codice) perche' i test di scripts/test_pausa_catena.py li reindirizzino.
LOG_NIGHTLY_CRON = "/opt/nivult/engine/logs/ats-cron.log"
LOG_NIGHTLY = "/opt/nivult/engine/logs/ats-nightly.log"
PAUSA_CATENA = "/opt/nivult/pausa-catena-fino"
# salto export deliberato (17/12/2026): date YYYY-MM-DD in export-salta, con
# tetto di 2 giorni sull'ultimo manifest. Costante (non letterale) come
# PAUSA_CATENA perche' i test la reindirizzino.
EXPORT_SALTA = "/opt/nivult/export-salta"
# 10/12/2026: il rebuild di api-clienti scrive ~90 GB di .tmp su / e il suo
# pre-volo rifiuta di partire sotto i ~100 GB liberi: sotto i 40 GB liberi
# su / (dove vive anche Postgres) la situazione e' gia' un incidente da
# presidiare PRIMA che il nightly rischi di nuovo (22/09/2026: disco pieno,
# checkpointer morto). Soglia assoluta, oltre alla percentuale sotto.
DISCO_ROOT_MIN_LIBERO_GB = 40


def _soglia_env(nome: str, default: float) -> float:
    """Soglie tarabili via env con default nel codice; un valore malformato
    non deve mai impedire alla sentinella di partire (vale il default)."""
    try:
        return float(os.environ.get(nome, default))
    except (TypeError, ValueError):
        return default


# BUILD SHADOW (13/12/2026): dal 09 al 12/12 il build e' caduto tre notti
# di fila per una riga di registro senza identificativo e nessuno ha
# chiamato. Fonte di verita': il report JSON — scritto atomicamente e SOLO
# al successo (`--output` di company_shadow), quindi la sua mtime E'
# l'istante dell'ultimo build riuscito. Lo stato dell'ultimo tentativo
# (anche fallito) lo lascia ats-nightly.sh in company-shadow-stato.json e
# il build precedente sopravvive in company-shadow-report-prev.json: in
# questo modo freschezza, errore fermo e calo volumi si leggono senza
# toccare il DB, dove una tabella di stato non esiste (e non serve).
SHADOW_REPORT = "/opt/nivult/ats-nightly-state/company-shadow-report.json"
SHADOW_REPORT_PREV = "/opt/nivult/ats-nightly-state/company-shadow-report-prev.json"
SHADOW_STATO = "/opt/nivult/ats-nightly-state/company-shadow-stato.json"
SHADOW_MAX_ETA_S = _soglia_env("NIVULT_SHADOW_MAX_ETA_H", 26) * 3600
SHADOW_CALO_MAX_PCT = _soglia_env("NIVULT_SHADOW_CALO_MAX_PCT", 2.0)


@dataclass
class Condizione:
    chiave: str          # stabile: senza numeri
    gravita: str         # critica | avviso | info
    titolo: str
    dettaglio: str = ""
    grazia: bool = False # vero = serve la conferma al giro dopo (demoni)


def _env() -> dict:
    out = {}
    for f in (ENV, "/opt/nivult/engine/.env"):
        try:
            for riga in open(f):
                m = re.match(r"^([A-Z_]+)=(.*)$", riga.strip())
                if m and m.group(1) not in out:
                    out[m.group(1)] = m.group(2)
        except OSError:
            pass
    return out


def _db():
    import psycopg
    return psycopg.connect(host="127.0.0.1", port=5432, user="nivult",
                           password=_env().get("POSTGRES_PASSWORD", ""),
                           dbname="nivult_ats", connect_timeout=10, autocommit=True)


def _manda_mail(oggetto: str, corpo: str) -> bool:
    e = _env()
    host, porta = e.get("SMTP_HOST"), int(e.get("SMTP_PORT") or 587)
    utente, password = e.get("SMTP_USER"), e.get("SMTP_PASSWORD")
    if not (host and utente and password):
        return False
    msg = MIMEText(corpo, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = oggetto, e.get("SMTP_FROM") or utente, DESTINATARIO
    try:
        s = smtplib.SMTP_SSL(host, porta, timeout=20) if porta == 465 else smtplib.SMTP(host, porta, timeout=20)
        if porta != 465:
            s.starttls()
        s.login(utente, password); s.sendmail(utente, [DESTINATARIO], msg.as_string()); s.quit()
        return True
    except Exception:                                # noqa: BLE001
        return False


def _file_export_valido(cartella: Path, nome, oggi: str) -> Path | None:
    if not isinstance(nome, str) or Path(nome).name != nome:
        return None
    legacy = f"offerte-attive-{oggi}.jsonl.gz"
    if nome != legacy and not (nome.startswith(f"offerte-attive-{oggi}-")
                               and nome.endswith(".jsonl.gz")):
        return None
    percorso = cartella / nome
    try:
        if percorso.is_file() and percorso.stat().st_size > 0:
            return percorso
    except OSError:
        pass
    return None


def _export_del_giorno(cartella: Path, oggi: str) -> Path | None:
    try:
        manifest = json.loads((cartella / "manifest-ultimo.json").read_text())
    except (OSError, json.JSONDecodeError):
        manifest = None
    if isinstance(manifest, dict) and manifest.get("date") == oggi \
            and manifest.get("state") == "ready" \
            and isinstance(manifest.get("files"), dict):
        trovato = _file_export_valido(cartella, manifest["files"].get("jobs"), oggi)
        if trovato:
            return trovato
    for candidato in sorted(cartella.glob(f"offerte-attive-{oggi}-*.jsonl.gz"),
                            reverse=True):
        if _file_export_valido(cartella, candidato.name, oggi):
            return candidato
    return _file_export_valido(cartella, f"offerte-attive-{oggi}.jsonl.gz", oggi)


# ── build company shadow: fresco, ultimo tentativo, volumi ─────────────

def _shadow_report() -> tuple[dict, float] | None:
    """Contenuto e mtime del report dell'ultimo build RIUSCITO (scritto
    atomicamente, solo al successo)."""
    try:
        percorso = Path(SHADOW_REPORT)
        dati = json.loads(percorso.read_text())
        return dati, percorso.stat().st_mtime
    except (OSError, ValueError):
        return None


def _shadow_stato() -> dict | None:
    try:
        dati = json.loads(Path(SHADOW_STATO).read_text())
        return dati if isinstance(dati, dict) else None
    except (OSError, ValueError):
        return None


def _shadow_in_corso() -> bool:
    return bool(subprocess.run(
        ["pgrep", "-f", "nivult.ats.company_shadow"],
        check=False, capture_output=True).stdout.strip())


def _shadow_soppresso_da_pausa(pausa_attiva: float | None,
                               stato: dict | None) -> bool:
    """Come «giro notturno non partito»: durante la pausa catena niente
    allarme, e neppure al PRIMO giro dopo — finche' dalla scadenza della
    pausa non e' finito un tentativo, per al massimo SHADOW_MAX_ETA_S.
    Così una pausa di un giro non urla per un build che semplicemente non
    e' ancora tornato di notte; ma una pausa scaduta da giorni con il
    nightly morto torna a suonare."""
    if pausa_attiva is not None:
        return True
    try:
        fino = float(Path(PAUSA_CATENA).read_text().strip())
    except (OSError, ValueError):
        return False
    if not 0 <= time.time() - fino <= SHADOW_MAX_ETA_S:
        return False
    tentativo = (stato or {}).get("tentativo_at")
    if not tentativo:
        return True
    try:
        return datetime.fromisoformat(str(tentativo)).timestamp() < fino
    except ValueError:
        return True


def _controlli_shadow(pausa: float | None) -> list[Condizione]:
    out: list[Condizione] = []
    report = _shadow_report()
    stato = _shadow_stato()
    # scarti di registro oltre soglia: lo dichiara il CAMPO del report — il
    # build e' proseguito, le righe senza identificativo sono escluse, ma
    # il buco e' dichiarato (circuit breaker, 13/12/2026). Vale anche con
    # report vecchio: finche' il campo c'e', il buco non e' stato curato.
    if report:
        dati, quando = report
        ingresso = dati.get("input") or {}
        if ingresso.get("registro_senza_id_allarme"):
            fonti = ingresso.get("registro_senza_id_per_fonte") or {}
            top = ", ".join(f"{nome}={n}" for nome, n in
                            sorted(fonti.items(), key=lambda kv: -kv[1])[:5]) or "-"
            out.append(Condizione(
                "scarti registro", "avviso", "scarti registro oltre soglia",
                f"{ingresso.get('registro_senza_id')} righe senza identificativo su "
                f"{ingresso.get('registro_candidati', '?')} candidate, top fonti: "
                f"{top}; report del "
                f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(quando))}"))
    if _shadow_soppresso_da_pausa(pausa, stato) or _shadow_in_corso():
        return out
    # fresco: l'ultimo RIUSCITO non piu' vecchio della soglia
    if report:
        eta_h = (time.time() - report[1]) / 3600
        if eta_h * 3600 > SHADOW_MAX_ETA_S:
            out.append(Condizione(
                "shadow build fermo", "avviso", "build shadow fermo",
                f"l'ultimo build riuscito e' di {int(eta_h)}h fa (soglia "
                f"{int(SHADOW_MAX_ETA_S // 3600)}h): fallisce da notti o il "
                "giro non parte?"))
    # l'ultimo tentativo e' finito in ERRORE dopo l'ultimo riuscito
    if (stato or {}).get("esito") == "errore":
        try:
            ts = datetime.fromisoformat(str(stato.get("tentativo_at"))).timestamp()
        except (TypeError, ValueError):
            ts = 0
        if ts > (report[1] if report else 0):
            out.append(Condizione(
                "shadow build errore", "avviso", "build shadow in errore",
                f"tentativo del {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(ts))} "
                "fallito; lo shadow pubblicato resta quello precedente — "
                "guardare ats-nightly.log e company-shadow.log"))
    # volume: golden total / claims total in calo oltre soglia rispetto al
    # build riuscito precedente (report-prev copiato dallo script)
    try:
        precedente = json.loads(Path(SHADOW_REPORT_PREV).read_text())
    except (OSError, ValueError):
        precedente = None
    if report and precedente:
        cali = []
        for nome, attuale, prima in (
            ("golden", (report[0].get("golden") or {}).get("total"),
             (precedente.get("golden") or {}).get("total")),
            ("claims", (report[0].get("input") or {}).get("claims"),
             (precedente.get("input") or {}).get("claims")),
        ):
            if isinstance(attuale, int) and isinstance(prima, int) and prima > 0:
                calo = 100.0 * (prima - attuale) / prima
                if calo > SHADOW_CALO_MAX_PCT:
                    cali.append(f"{nome} {prima} -> {attuale} (-{calo:.1f}%)")
        if cali:
            out.append(Condizione(
                "shadow build calo", "avviso", "build shadow in calo anomalo",
                "rispetto al build riuscito precedente: " + "; ".join(cali)))
    return out


# ── i controlli: ognuno risponde «e' rotto ADESSO?» ────────────────────

def _controlli() -> list[Condizione]:
    c: list[Condizione] = []
    sub = lambda cmd, t=10: subprocess.run(cmd, capture_output=True, text=True, timeout=t).stdout.strip()

    # PAUSA CATENA (12/12/2026): durante la pausa le due condizioni legate al
    # giro notturno/export («export mancante», «giro notturno non partito»)
    # non si emettono — niente incidenti, niente medico — e al loro posto c'e'
    # questa info, che il cruscotto mostra e basta. Tutto il resto dei
    # controlli resta attivo: la pausa non e' un silenzio globale.
    pausa = _pausa_catena()
    if pausa:
        c.append(Condizione("catena in pausa", "info", "catena in pausa",
                            f"nightly ATS ed export saltati fino al "
                            f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(pausa))}: "
                            "«export mancante» e «giro notturno non e' partito» sospese"))

    # demoni (con grazia: un riavvio da deploy non e' un incidente)
    for d in DEMONI:
        st = sub(["systemctl", "is-active", d])
        if st != "active":
            c.append(Condizione(f"demone {d}", "critica" if d == "nivult-api" else "avviso",
                                f"demone {d} giu'", f"stato systemd: {st or 'assente'}", grazia=True))

    # Il ricalcolo nasce dai tick HTTP: a cruscotto chiuso la cache invecchia
    # senza essere rotta. Allarme solo se un tentativo e' FALLITO dopo
    # l'ultima scrittura riuscita; prima bastava non aprire la pagina per
    # un'ora per avere un falso incidente (14/10/2026).
    try:
        cache = "/opt/nivult/cruscotto-cache.json"
        eta_cache = time.time() - os.path.getmtime(cache)
        if eta_cache > 3600:
            try:
                with open("/opt/nivult/cruscotto-ricalcolo-errore.json") as f:
                    errore = json.load(f)
            except (OSError, ValueError):
                errore = None
            if (isinstance(errore, dict)
                    and errore.get("at", 0) >= os.path.getmtime(cache)):
                c.append(Condizione("cruscotto stantio", "avviso",
                                    "cruscotto con numeri vecchi",
                                    f"cache ferma a {int(eta_cache // 60)} min fa; "
                                    "ricalcolo fallito: "
                                    f"{errore.get('errore', 'causa non registrata')[:160]}"))
    except OSError:
        pass

    # il dato
    try:
        with _db() as db:
            eta = db.execute("SELECT extract(epoch FROM now()-max(fetched_at)) FROM ats_jobs").fetchone()[0]
            if eta is None or eta > 1800:
                c.append(Condizione("scrape fermo", "critica", "raccolta ferma",
                                    f"ultima offerta raccolta {int((eta or 0)//60)} min fa"))
            eta = db.execute("SELECT extract(epoch FROM now()-max(classified_at)) FROM job_classifications").fetchone()[0]
            if eta is None or eta > 7200:
                c.append(Condizione("classificatore fermo", "avviso", "classificazione ferma",
                                    f"ultima famiglia scritta {int((eta or 0)//60)} min fa (N5 o sprint)"))
            o24 = db.execute("""SELECT count(*) FROM ats_companies ac JOIN ats_platforms ap ON ap.id=ac.platform_id
                WHERE ac.is_active AND ap.is_active AND ac.last_fetch_at < now()-interval '24 hours'
                  -- SOLO chi ha offerte: i tenant vuoti si rivedono a cadenza piu' lenta per
                  -- scelta, e contarli teneva aperto da giorni un incidente su 99.309
                  -- tenant di cui zero con offerte e zero piu' vecchi di 7 giorni (21/09/2026)
                  AND ac.job_count > 0""").fetchone()[0]
            # 13/10/2026: soglia da 20.000 a 35.000. La capacita' MISURATA del
            # giro di rivisita e' ~1.100 tenant/ora — con ~70.000 attivi con
            # offerte il giro completo dura ~64 ore per costruzione, quindi
            # ~25.000 oltre le 24h sono la normalita', non un incidente. Il
            # rumore quotidiano nascondeva i guasti veri; sotto i 35.000 non
            # si grida piu'.
            if o24 > 35000:
                c.append(Condizione("codone affamato", "info", "aziende non riviste da 24h",
                                    f"{o24} tenant oltre 24h"))
            # scadenze anomale: viste di recente E scadute negli ultimi 15 minuti
            attive, anom = db.execute("""SELECT count(*) FILTER (WHERE expired_at IS NULL),
                count(*) FILTER (WHERE expired_at > now()-interval '15 minutes' AND fetched_at > now()-interval '3 days')
                FROM ats_jobs""").fetchone()
            if attive and anom * 1000 > attive * 3:        # oltre lo 0,3% in un quarto d'ora
                c.append(Condizione("scadenze anomale", "critica", "scadenze anomale in corso",
                                    f"{anom} offerte viste di recente scadute negli ultimi 15 min ({100*anom/attive:.1f}% delle attive)"))
            # 14/09/2026: scadenze precoci = lettura parziale dell'adapter (SmartRecruiters
            # leggeva 100 offerte e faceva scadere il resto: mediana 7 giorni di vita).
            # Un'offerta vera vive ~30 giorni: sotto i 10 per una piattaforma con
            # almeno 500 scadenze in 6 ore, qualcosa legge a meta'.
            # Eccezione misurata il 14/10: jobgether ruota davvero in ~9 giorni.
            # Su 1.083 scadute insieme, 12 campionate erano tutte 404 e nessuna
            # era piu' nel feed: la sua vita breve non e' una lettura parziale.
            for pid, n, med in db.execute("""SELECT platform_id, count(*),
                    percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM expired_at-posted_at)/86400)
                  FROM ats_jobs
                 WHERE expired_at > now()-interval '6 hours' AND posted_at IS NOT NULL
                   AND NOT coalesce(posted_at_estimated, false)
                   AND NOT (platform_id = 'lever' AND slug = 'jobgether')
                 GROUP BY 1 HAVING count(*) >= 500""").fetchall():
                if med is not None and med < 10:
                    c.append(Condizione(f"scadenze precoci {pid}", "avviso", f"scadenze precoci su {pid}",
                                        f"{n} scadute in 6h con vita mediana {med:.0f} giorni: l'adapter legge tutto l'elenco?"))
            # 13/10/2026: fuori dal conto chi il tetto lo tocca per
            # COSTRUZIONE (i portali-aggregatori con piu' pagine del tetto,
            # ~14.000+ offerte: qualitycontracts, mozibox e simili) — sono
            # undici, non guariranno mai, e tenerli nel numero copriva il
            # segnale dei parziali veri (errori a meta' giro, curabili).
            cause = dict(db.execute("""SELECT COALESCE(lettura_parziale_causa, 'errore'), count(*)
                FROM ats_companies
                WHERE lettura_parziale AND job_count > 0 AND job_count < 14000
                GROUP BY 1""").fetchall())
            parz = sum(cause.values())
            if parz > 300:
                dettaglio = ", ".join(f"{cause.get(k, 0)} {etichetta}" for k, etichetta in (
                    ("tetto", "per tetto"), ("errore", "per errori"),
                    ("scritture", "per scritture fallite"), ("quarantena", "in quarantena")))
                c.append(Condizione(
                    "letture parziali", "info", "tenant letti a meta'",
                    f"{parz} tenant: {dettaglio}; expiry per assenza sospesa, prova HTTP attiva"))
            # completezza delle nuove (info: si giudica al riepilogo, non di notte)
            tot, con_d, con_p = db.execute("""SELECT count(*),
                count(*) FILTER (WHERE raw ?| array['description','descriptionHtml','descriptionPlain','jobDescription','job_description','content','externalDescription']),
                count(country) FROM ats_jobs
                WHERE posted_at > now()-interval '30 hours' AND posted_at < now()-interval '6 hours'
                  AND NOT coalesce(posted_at_estimated,false)""").fetchone()
            if tot and tot >= 2000 and con_d * 100 < tot * 40:
                c.append(Condizione("nuove senza descrizione", "info", "nuove offerte quasi senza descrizione",
                                    f"{100*con_d//tot}% su {tot} nelle 24h"))
            # v1 RALLENTATO: la scheda del N5 si blocca (11/09 e 17/09/2026) e torch
            # ripiega sulla CPU senza dirlo. Su GPU v1 vede ~40.000 offerte l'ora; se ne
            # vede poche mentre la coda e' lunga, o e' sulla CPU o la scheda e' persa.
            # Nella coda contano solo le offerte lavorabili ORA: i differiti in attesa
            # del testo e chi aspetta `dichiarati` non lo sono. Il 18/10/2026 questa
            # distinzione mancava e 35.861 attese hanno simulato un guasto alla GPU.
            from nivult.ats.dichiarati import PIATTAFORME
            viste_ora, in_coda = db.execute("""SELECT
                    count(*) FILTER (WHERE locale_v1_at > now() - interval '1 hour'),
                    count(*) FILTER (WHERE expired_at IS NULL AND locale_v1_at IS NULL
                                     AND (differito_v1_at IS NULL OR differito_v1_at < now() - interval '6 hours')
                                     AND (dichiarati_at IS NOT NULL OR NOT (platform_id = ANY(%s::text[]))))
                FROM ats_jobs WHERE locale_v1_at > now() - interval '1 hour'
                   OR (expired_at IS NULL AND locale_v1_at IS NULL
                       AND (differito_v1_at IS NULL OR differito_v1_at < now() - interval '6 hours')
                       AND (dichiarati_at IS NOT NULL OR NOT (platform_id = ANY(%s::text[]))))""",
                       (list(PIATTAFORME), list(PIATTAFORME))).fetchone()
            # 13/10/2026: soglia da 3000 a 1500. Da oggi l'N5 ospita anche la
            # corsia di casa e il maestro: in contesa v1 fa ~2.200/h ed e' SANO
            # (il caso morto lo copre la guardia dell'operaio, che riparte da
            # sola sotto ~430/h). Il ripiego CPU misurato fa ~1.080/h.
            if in_coda > 5000 and viste_ora < 1500:
                # 17/10/2026: il messaggio non punta piu' alla scheda a
                # priori. Quel giorno l'allarme disse «GPU o CPU, riavviare
                # il N5» e la causa vera era un lock sul database piu' una
                # connessione caduta: due ore a cercare nel posto sbagliato.
                # La sessione di v1 in pg_stat_activity distingue le tre
                # cause. I pattern colgono le query di LAVORO di v1 (il
                # marcatore con alias j., gli UPDATE di scrittura, l'INSERT
                # col modello 'nivult-v1'): la sentinella stessa e la
                # guardia dell'operaio usano locale_v1_at senza alias e non
                # si contano da sole.
                sess = db.execute("""
                    SELECT state, wait_event_type,
                           extract(epoch FROM now() - state_change)::int
                      FROM pg_stat_activity
                     WHERE pid <> pg_backend_pid()
                       AND datname = current_database()
                       AND (query LIKE 'UPDATE ats_jobs SET locale_v1_at%'
                            OR query LIKE 'UPDATE ats_jobs SET differito_v1_at%'
                            OR query ILIKE '%nivult-v1%'
                            OR query LIKE '%j.locale_v1_at IS NULL%')
                      ORDER BY state_change""").fetchall()
                lock = [s for s in sess if s[1] == "Lock"]
                if lock:
                    causa = (f"v1 e' fermo su un LOCK del database da {lock[0][2] // 60} min: "
                             "contesa con chi scrive riga per riga, non la scheda. NON riavviare "
                             "il N5: guardare pg_locks e chi tiene quel lock")
                elif not sess:
                    causa = ("il demone non ha una sessione aperta: processo fermo o link "
                             "Tailscale giu'. La guardia dell'operaio lo riparte da sola; se "
                             "l'allarme torna, riavviare il container nivult-operaio")
                else:
                    causa = ("il demone e' connesso e risponde: la lentezza e' sulla scheda "
                             "del N5 (GPU persa o ripiego CPU) — riavviare il N5")
                c.append(Condizione("v1 lento", "avviso", "nivult-v1 rallentato",
                                    f"{viste_ora} offerte viste in un'ora con {in_coda} in coda: {causa}"))
            # Il MAGAZZINO senza testo, non solo il flusso. Il 16/09/2026 il 26% delle
            # offerte attive non aveva descrizione e il controllo qui sotto non lo vedeva,
            # perche' guarda solo le ultime 24 ore. Stima su un campione dell'1%: la conta
            # esatta costa minuti e qui si passa ogni 5.
            camp = db.execute("""SELECT count(*), count(*) FILTER (WHERE raw ?| array[
                    'description','content','descriptionHtml','descriptionPlain','externalDescription',
                    'jobDescription','job_description','body','text'])
                FROM ats_jobs TABLESAMPLE SYSTEM (1) WHERE expired_at IS NULL""").fetchone()
            if camp and camp[0] >= 3000 and camp[1] * 100 < camp[0] * 85:
                senza = 100 - (100 * camp[1] // camp[0])
                c.append(Condizione("magazzino senza testo", "avviso", "offerte attive senza descrizione",
                                    f"~{senza}% delle attive non ha testo: senza testo non c'e' sintesi, "
                                    f"tecnologie, salario ne' lingua. Guardare nivult-testi e arricchisci --dettaglio"))
            # …e PER PIATTAFORMA, non solo in media: il 29/09/2026 SuccessFactors
            # aveva il 62% delle attive senza testo da settimane e la media del
            # magazzino non lo vedeva (SF pesa il 4% del totale). Stessa passata
            # campionata, raggruppata: salta chi crolla sotto il 10% con almeno
            # 300 offerte nel campione (sotto, il rumore statistico spara nel
            # mucchio). Le chiavi sono TUTTE quelle dell'export (_DESCR), non
            # solo 'description': Oracle porta ShortDescriptionStr e con la
            # lista corta suonerebbe il falso allarme.
            for pid, pn, pcon in db.execute("""SELECT platform_id, count(*),
                    count(*) FILTER (WHERE raw ?| array[
                        'description','content','descriptionHtml','descriptionPlain','externalDescription',
                        'jobDescription','job_description','Job_Description','body','content_html',
                        'description_html','descriptionBody','text','ShortDescriptionStr'])
                    FROM ats_jobs TABLESAMPLE SYSTEM (1) WHERE expired_at IS NULL
                    GROUP BY 1 HAVING count(*) >= 300""").fetchall():
                if pcon * 100 < pn * 10:
                    c.append(Condizione(f"piattaforma senza testo {pid}", "avviso",
                                        f"{pid}: le attive sono quasi tutte senza descrizione",
                                        f"~{100 - 100*pcon//pn}% senza (campione 1%, {pn} offerte): "
                                        "l'adapter non porta piu' il testo o manca il fetcher di dettaglio"))
            if tot and tot >= 2000 and con_p * 100 < tot * 70:
                c.append(Condizione("nuove senza paese", "info", "nuove offerte quasi senza paese",
                                    f"{100*con_p//tot}% su {tot} nelle 24h"))
            # l'operaio a casa
            for nome, eta_s, nota in db.execute("SELECT nome, extract(epoch FROM now()-battito), note FROM operaio_battiti"):
                # 28/09/2026: la fase «dettaglio» puo' durare ore per legge —
                # 8 thread su siti lenti o appesi, col ciclo VIVO che
                # lavorava e la sentinella che gridava «muto». La soglia
                # dipende dalla fase, e il messaggio la nomina.
                try:
                    fase = (json.loads(nota or "{}") or {}).get("fase") or ""
                except (TypeError, ValueError):
                    fase = ""
                soglia = 4 * 3600 if fase.startswith("dettaglio") else 2 * 3600
                if eta_s > soglia:
                    c.append(Condizione(f"operaio {nome} muto", "avviso", f"operaio {nome} muto",
                                        f"ultimo battito {int(eta_s//3600)}h fa (fase {fase or '?'}): N5 spento, Tailscale giu' o ciclo bloccato"))
            # lo sprint: unita' giu' con coda piena e non per fine/credito
            if sub(["systemctl", "is-active", "nivult-sprint"]) != "active" \
                    and not os.path.exists("/opt/nivult/glm-corpus.spento") \
                    and db.execute("SELECT to_regclass('sprint_coda')").fetchone()[0]:
                n = db.execute("SELECT count(*) FROM sprint_coda").fetchone()[0]
                coda = open("/opt/nivult/engine/logs/sprint-glm.log", errors="replace").read()[-1500:]
                fine = any(k in coda for k in ("FINE:", "FINITO", '"1113"', "Insufficient balance"))
                if n > 1000 and not fine:
                    c.append(Condizione("sprint fermo", "avviso", "sprint GLM morto con coda piena",
                                        f"{n} offerte in coda; ultima riga: {coda.strip().splitlines()[-1][:100] if coda.strip() else '-'}"))
    except Exception as exc:                          # noqa: BLE001
        c.append(Condizione("database ATS", "critica", "database delle offerte irraggiungibile", repr(exc)[:160]))

    # il DuckDB dei clienti: stamattina (29/09/2026) e' nato con la tabella
    # aziende VUOTA (l'export aveva sforato l'orario del builder) e i reveal
    # dei clienti hanno pagato il vuoto per ore. Il builder ora aspetta e
    # conserva — questo controllo e' la terza guardia: se il prodotto che
    # vendiamo e' vuoto, e' una critica, non un avviso.
    try:
        import duckdb
        _dbk = _env().get("API_CLIENTI_DB") or \
            "/mnt/HC_Volume_106941692/api-clienti.duckdb"
        con = duckdb.connect(_dbk, read_only=True)
        try:
            meta = dict(con.execute("SELECT chiave, valore FROM meta").fetchall())
            n_cop = con.execute("SELECT count(*) FROM copertura").fetchone()[0]
        finally:
            con.close()
        if not meta.get("offerte") or int(meta.get("offerte") or 0) == 0 \
                or int(meta.get("aziende") or 0) == 0:
            c.append(Condizione("api-clienti vuoto", "critica",
                                "il db dei clienti e' vuoto",
                                f"offerte={meta.get('offerte')}, aziende={meta.get('aziende')}, "
                                f"stato={meta.get('stato')!r}: i clienti stanno vedendo il nulla"))
        elif n_cop == 0:
            # la copertura vuota non si vede nel db ma sul sito (il
            # fallback vecchio prende il suo posto, in silenzio): successo
            # il 07/10/2026 dopo la build eccezionale sull'N5
            c.append(Condizione("copertura vuota", "critica",
                                "il db dei clienti non ha i fill-rate",
                                "la landing mostra il fallback vecchio: "
                                "il manifest dell'export mancava alla build"))
        elif str(meta.get("stato", "")).startswith("export mancanti"):
            c.append(Condizione("api-clienti stale", "avviso",
                                "il db dei clienti e' vecchio di un giorno",
                                f"stato={meta.get('stato')!r}: l'export di oggi manca, "
                                "il builder tiene su quello di ieri"))
    except Exception:                                   # noqa: BLE001
        # volume smontato o duckdb assente: non e' un incidente della
        # sentinella — il volume controlla il builder, qui si tace
        pass

    # il ponte
    try:
        log = "/var/log/nivult-ponte-ats.log"
        eta = time.time() - os.path.getmtime(log)
        if eta > 5400:
            c.append(Condizione("ponte fermo", "avviso", "ponte verso il motore fermo", f"log vecchio di {int(eta//60)} min"))
        else:
            ultima = open(log, errors="replace").read()[-4000:].rsplit("=== fine ===", 1)[-1]
            if "ERRORE" in ultima:
                c.append(Condizione("ponte errore", "avviso", "ponte in ERRORE nell'ultima corsa", ""))
    except OSError:
        pass

    # export del giorno (05/10/2026): e' il PRODOTTO B2B — per due giorni
    # e' fallito per DiskFull e nessuno lo sapeva (il builder DuckDB si
    # difendeva da solo). Il cron parte alle 05:45 e dura ~1h: alle 08:00
    # il file deve esserci.
    # SALTO EXPORT (17/12/2026): se oggi e' elencato in export-salta (e il
    # tetto dei 2 giorni consente il salto) «export mancante» non si emette:
    # un'info, come per la pausa catena. Dopo il tetto la condizione torna.
    try:
        from datetime import datetime as _dt
        oggi = _dt.now().strftime("%Y-%m-%d")
        # 10/10/2026: l'export ormai dura ~4 ore (parte 05:45, finisce
        # ~09:50) — l'allarme delle 08:00 suonava OGNI mattina su un giro
        # sano. La domanda giusta non e' «e' tardi?» ma «e' morto?»:
        # manca il file E nessun processo esporta sta lavorando.
        esporta_vivo = bool(subprocess.run(
            ["pgrep", "-f", "nivult.ats.esporta"], capture_output=True
        ).stdout.strip())
        if pausa is None and _export_salta_oggi(oggi):
            c.append(Condizione(
                "export saltato", "info", "export di oggi saltato per decisione",
                f"oggi elencato in {EXPORT_SALTA} e tetto dei 2 giorni "
                "rispettato: la catena riprende da sola domani"))
        elif pausa is None and _dt.now().hour >= 8 and not esporta_vivo and not _export_del_giorno(
                Path("/opt/nivult/exports"), oggi):
            c.append(Condizione(
                "export mancante", "critica", "l'export del giorno non c'e'",
                f"manifest e offerte-attive-{oggi}-*.jsonl.gz assenti dopo le 08:00; "
                "nessun processo esporta in corso: "
                "guardare /var/log/nivult-esporta.log"))
    except OSError:
        pass

    # digest B2C falliti (05/10/2026): un mese di «Insufficient balance»
    # senza un bip — scoperto a mano. L'ultima corsa deve avere zero
    # errori, e una corsa ci deve essere stata.
    try:
        ld = open("/var/log/nivult-digests.log", errors="replace").read()[-30000:]
        blocchi = ld.rsplit("=== digest ===", 1)
        if len(blocchi) < 2 or time.time() - os.path.getmtime(
                "/var/log/nivult-digests.log") > 26 * 3600:
            c.append(Condizione("digest fermo", "avviso",
                                "il giro dei digest non parte", "da oltre 26h"))
        else:
            corpo = blocchi[1]
            falliti = len(re.findall(r"digest di .* fallito", corpo))
            if falliti:
                perche = re.findall(r"fallito: ([^\n]{0,80})", corpo)
                c.append(Condizione(
                    "digest falliti", "critica",
                    f"{falliti} digest falliti nell'ultima corsa",
                    (perche[0] if perche else "")[:120]))
    except OSError:
        pass

    # manutenzione notturna: passi falliti (info: si sistema di giorno)
    try:
        lc = open(LOG_NIGHTLY_CRON, errors="replace").read()[-40000:]
        avvii = re.findall(r"=== ATS nightly (20\S+) ===", lc)
        completati = re.findall(r"=== ATS nightly completato(?: con \d+ passi FALLITI)? (20\S+) ===", lc)
        blocco = lc.rsplit("=== ATS nightly 20", 1)[-1]
        # 26/09/2026: il giro che non e' partito NON si vedeva: la regex
        # misurava solo i passi falliti dentro un giro avvenuto oggi, e
        # una riga di cron sparita taceva per costruzione. Controlla il
        # giro entro 26 ore, senza accusare un giro lungo che avanza ancora.
        # Un giro appena COMPLETATO e' prova di attivita' anche se il suo
        # avvio, magari dal giorno prima, supera gia' le 26 ore.
        if avvii:
            segni = avvii + completati
            ultimo_testo = max(segni, key=lambda v: datetime.fromisoformat(v).timestamp())
            ultimo = datetime.fromisoformat(ultimo_testo).timestamp()
            nightly_vivo = bool(subprocess.run(
                ["pgrep", "-f", "/opt/nivult/ats-nightly.sh"], capture_output=True
            ).stdout.strip())
            nightly_avanza = time.time() - os.path.getmtime(LOG_NIGHTLY) < 3600
            # durante la pausa catena il giro non partito e' voluto: la
            # condizione resta soppressa fino alla scadenza (info sopra)
            if pausa is None and time.time() - ultimo > 26 * 3600 \
                    and not (nightly_vivo and nightly_avanza):
                dettaglio = f"ultimo avvio {avvii[-1]}"
                if completati:
                    dettaglio += f"; ultimo completamento {completati[-1]}"
                c.append(Condizione("manutenzione", "avviso", "il giro notturno non e' partito",
                                    dettaglio))
        if avvii and "completato" in blocco:
            falliti = [n.split("(")[0].strip() for n, e in re.findall(r"── ([^\n]+)\n\s+(ok|FALLITO)", blocco) if e == "FALLITO"]
            if falliti and avvii[-1][:10] == time.strftime("%Y-%m-%d"):
                c.append(Condizione("manutenzione", "info", "passi falliti nella manutenzione notturna", ", ".join(falliti[:5])))
    except OSError:
        pass

    # build company shadow (13/12/2026): tre notti di fila caduto e nessuno
    # ha chiamato — ora la sentinella guarda freschezza (26h), errore fermo
    # e calo volumi (2%) sul report, e apre «scarti registro» sul campo che
    # il circuit breaker dichiara. In pausa catena tace come il giro
    # notturno; il canarino ne fa il controllo giornaliero grezzo.
    try:
        c.extend(_controlli_shadow(pausa))
    except Exception as exc:                          # noqa: BLE001
        # un guasto in questo controllo non deve zittire gli altri
        print(f"sentinella: controllo build shadow fallito: {exc!r}")

    # passi diurni fermi (info)
    # «lingue» non c'e' piu': il passo diurno delle lingue richieste e' stato
    # assorbito dalla testa lingue di nivult-v1 (classifica_v1 scrive
    # languages_required; al 21/09/2026 restavano 26 offerte attive senza
    # lingue_at su 2,7 milioni). Il controllo teneva aperto dal 07/09 un
    # incidente su un passo che non doveva piu' girare.
    for nome_log, ore in (("registri", 26), ("domini", 26), ("scheda-sito", 26), ("organico", 8 * 24)):
        p = f"/opt/nivult/engine/logs/{nome_log}.log"
        try:
            eta_h = (time.time() - os.path.getmtime(p)) / 3600
            if eta_h > ore:
                c.append(Condizione(f"passo {nome_log}", "info", f"passo diurno {nome_log} fermo", f"da {int(eta_h)}h (atteso ogni {ore}h)"))
        except OSError:
            c.append(Condizione(f"passo {nome_log}", "info", f"passo diurno {nome_log} mai partito", "log assente"))

    # credito GLM. Con /opt/nivult/glm.spento il credito a zero e' una SCELTA, non un
    # guasto: senza utenti non ci sono digest da consegnare, e ricaricare sarebbe spesa
    # inutile (17/09/2026). Il file si toglie il giorno in cui si ricarica.
    glm_spento = os.path.exists("/opt/nivult/glm.spento")
    chiave = _env().get("GLM_API_KEY")
    if chiave and not glm_spento:
        try:
            import httpx
            r = httpx.post("https://api.z.ai/api/paas/v4/chat/completions",
                           headers={"Authorization": f"Bearer {chiave}"},
                           json={"model": "glm-5.2", "max_tokens": 1, "messages": [{"role": "user", "content": "ok"}]}, timeout=20)
            if r.status_code == 429 and '"1113"' in r.text:
                c.append(Condizione("credito GLM", "critica", "credito GLM a zero", "digest e CV fermi: ricaricare su z.ai"))
        except Exception:                             # noqa: BLE001
            pass

    # l'API risponde DAVVERO? (non «il servizio e' acceso»)
    try:
        import httpx
        t0 = time.time()
        # Qui misuriamo l'origine, non Cloudflare: dal server il giro pubblico
        # puo' prendere 10-20 s con l'applicazione locale sana (21/10/2026).
        # Il percorso pubblico resta presidiato dal guardiano sul N5.
        r = httpx.get("http://127.0.0.1:8000/cruscotto", timeout=5, follow_redirects=True)
        ms = int((time.time() - t0) * 1000)
        if r.status_code >= 500:
            c.append(Condizione("api errore", "critica", "l'API risponde con errore", f"HTTP {r.status_code} in {ms} ms"))
        elif ms > 5000:
            c.append(Condizione("api lenta", "avviso", "l'API risponde lentamente", f"{ms} ms per /cruscotto"))
    except Exception as exc:                          # noqa: BLE001
        c.append(Condizione("api giu", "critica", "l'API non risponde", repr(exc)[:120]))
    # certificato HTTPS
    try:
        out = subprocess.run("echo | openssl s_client -servername api.nivult.com -connect api.nivult.com:443 2>/dev/null | openssl x509 -noout -enddate",
                             shell=True, capture_output=True, text=True, timeout=20).stdout.strip()
        m = re.search(r"notAfter=(.+)", out)
        if m:
            scad = time.mktime(time.strptime(m.group(1).strip(), "%b %d %H:%M:%S %Y %Z"))
            giorni = (scad - time.time()) / 86400
            if giorni < 10:
                c.append(Condizione("certificato", "critica" if giorni < 3 else "avviso",
                                    "certificato HTTPS in scadenza", f"api.nivult.com scade fra {int(giorni)} giorni"))
    except Exception:                                 # noqa: BLE001
        pass
    # i digest del motore (il prodotto): falliti nelle ultime 24h.
    # Se GLM e' spento di proposito, i digest falliscono per quel motivo e basta:
    # segnalarlo ogni cinque minuti e' rumore che copre gli allarmi veri.
    try:
        import psycopg
        url = _env().get("DATABASE_URL")
        if url and not glm_spento:
            with psycopg.connect(url, connect_timeout=10) as m_:
                falliti = m_.execute("SELECT count(*) FROM digests WHERE started_at > now()-interval '24 hours' AND status='failed'").fetchone()[0]
                if falliti:
                    c.append(Condizione("digest falliti", "critica", "digest falliti", f"{falliti} nelle ultime 24h (utenti senza consegna)"))
    except Exception:                                 # noqa: BLE001
        pass
    # temperatura del N5, dal suo battito
    try:
        with _db() as db:
            nota = db.execute("SELECT note FROM operaio_battiti WHERE nome='n5' AND battito > now()-interval '30 minutes'").fetchone()
            if nota and nota[0]:
                t_ = json.loads(nota[0]).get("temp_c")
                if t_ and t_ >= 92:
                    c.append(Condizione("n5 caldo", "avviso", "N5 troppo caldo", f"{t_} °C: abbassare i core (operaio-n5.sh --cpus)"))
    except Exception:                                 # noqa: BLE001
        pass
    # scadenze di massa per VOLUME, a prescindere da quando furono viste:
    # il controllo «viste di recente» qui sopra non puo' vedere un lotto
    # scaricato 3 giorni fa e mai rivisto (JazzHR, 33.344 in un'ora, 06/09)
    try:
        with _db() as db:
            att_, m15 = db.execute("""SELECT count(*) FILTER (WHERE expired_at IS NULL),
                count(*) FILTER (WHERE expired_at > now()-interval '15 minutes') FROM ats_jobs""").fetchone()
            if att_ and m15 > max(2000, att_ * 0.005):
                c.append(Condizione("scadenze di massa", "avviso", "scadenze di massa negli ultimi 15 minuti",
                                    f"{m15:,} scadute ({100.0*m15/att_:.1f}% delle attive) — le pagine sono vive?".replace(",", ".")))
    except Exception:                                 # noqa: BLE001
        pass
    # ADAPTER ROTTO: i canarini (3 tenant di riferimento per piattaforma,
    # ogni ora) danno tutti zero. Il file lo scrive nivult.ats.canarini.
    try:
        cf = "/opt/nivult/canarini.json"
        if time.time() - os.path.getmtime(cf) < 2 * 3600:
            d_ = json.load(open(cf))
            confermate = {r["piattaforma"] for r in d_.get("rotte_confermate", [])}
            for r_ in d_.get("rotte", []):
                pid = r_["piattaforma"]
                att = ", ".join(f"{k['slug']} (attese {k['attese']})" for k in r_["canarini"][:3])
                if pid in confermate:
                    # due giri orari a zero: l'officina si apre (pronto soccorso)
                    c.append(Condizione(f"adapter rotto {pid}", "avviso", f"adapter rotto: {pid}",
                                        f"canarini a zero da due giri: {att}"))
                else:
                    # un giro solo: si segna, si aspetta il prossimo (info = solo cruscotto)
                    c.append(Condizione(f"adapter a zero {pid}", "info", f"adapter a zero: {pid}",
                                        f"canarini a zero in questo giro: {att} — se persiste, officina"))
    except (OSError, ValueError, KeyError):
        pass
    # ADAPTER MUTO: nell'ultima ora l'adapter ha detto «zero» su tenant le
    # cui offerte stanno ANCORA nella pagina (letture_sospette, scritte
    # dal runner col ripiego). Dal 5 in su e almeno meta' delle visite.
    try:
        with _db() as db:
            for pid, sosp, vis in db.execute("""
                WITH s AS (SELECT platform_id, count(DISTINCT slug) n FROM letture_sospette
                            WHERE at > now()-interval '60 minutes' GROUP BY 1),
                     v AS (SELECT platform_id, count(*) n FROM ats_companies
                            WHERE last_fetch_at > now()-interval '60 minutes' AND job_count > 0 GROUP BY 1)
                SELECT s.platform_id, s.n, coalesce(v.n, 0) FROM s LEFT JOIN v USING (platform_id)
                 WHERE s.n >= 5 AND s.n >= coalesce(v.n, 0) * 0.5""").fetchall():
                c.append(Condizione(f"adapter muto {pid}", "avviso", f"adapter muto: {pid}",
                                    f"{sosp} tenant a zero nell'ultima ora con offerte ancora in pagina ({vis} letti bene)"))
    except Exception:                                 # noqa: BLE001
        pass
    # scadenze di massa RIFIUTATE da expira (adapter muto su una piattaforma):
    # il file lo scrive mantenimento.expira e lo toglie quando il rifiuto cessa
    try:
        rf = "/opt/nivult/expira-rifiutata.json"
        if time.time() - os.path.getmtime(rf) < 1800:
            d_ = json.load(open(rf))
            pz = ", ".join(f"{p['piattaforma']} ({p['scadrebbero']:,} di {p['attive']:,})".replace(",", ".")
                           for p in d_.get("piattaforme", []))
            c.append(Condizione("scadenze rifiutate", "avviso", "scadenze di massa rifiutate: adapter muto?",
                                f"{pz} — le pagine sono vive? l'adapter legge ancora il template?"))
    except (OSError, ValueError, KeyError):
        pass

    # errori 5xx dell'API negli ultimi 15 minuti
    try:
        out = subprocess.run(["journalctl", "-u", "nivult-api", "--since", "-15min", "--no-pager", "-q"],
                             capture_output=True, text=True, timeout=20).stdout
        n5xx = len(re.findall(r'" 5\d\d ', out))
        if n5xx >= 5:
            c.append(Condizione("api 5xx", "avviso", "errori 5xx dell'API", f"{n5xx} negli ultimi 15 minuti"))
    except Exception:                                 # noqa: BLE001
        pass

    # disco, memoria adesso, uccisioni recenti
    # 09/10/2026: il disastro dell'export e' nato sul VOLUME (99% pieno,
    # pgdata + duckdb + backup), ma la guardia misurava solo "/" — l'allarme
    # parlava del disco sbagliato. Ora li guarda tutti e due e dice quale.
    for percorso, nome in (("/", "disco root"),
                           ("/mnt/HC_Volume_106941692", "volume dati")):
        try:
            d = shutil.disk_usage(percorso)
        except OSError:
            continue
        problemi = []
        if d.free / d.total < 0.10:
            problemi.append(f"{d.free // 2**30} GB liberi "
                            f"({100 * d.free // d.total}%)")
        if percorso == "/" and d.free < DISCO_ROOT_MIN_LIBERO_GB * 2**30:
            problemi.append(
                f"sotto i {DISCO_ROOT_MIN_LIBERO_GB} GB liberi assoluti: "
                "il rebuild di api-clienti ne chiede ~100 al picco, Postgres "
                "ci vive sopra")
        if problemi:
            c.append(Condizione("disco root" if percorso == "/" else "disco volume",
                                "avviso", f"{nome} quasi pieno",
                                "; ".join(problemi)))
    try:
        m = {}
        for riga in open("/proc/meminfo"):
            k, v = riga.split(":"); m[k] = int(v.split()[0])
        if m["MemAvailable"] < 700 * 1024:
            c.append(Condizione("memoria bassa", "avviso", "memoria quasi esaurita adesso", f"{m['MemAvailable']//1024} MB disponibili"))
    except Exception:                                 # noqa: BLE001
        pass
    try:
        out = subprocess.run(["journalctl", "-k", "--since", "-60min", "--no-pager", "-q"], capture_output=True, text=True, timeout=20).stdout
        vittime = re.findall(r"Killed process \d+ \((\S+)\)", out)
        if vittime:
            gravi = [v for v in vittime if v in ("postgres", "uvicorn", "python3")]
            c.append(Condizione("oom", "critica" if gravi else "avviso",
                                "processi uccisi per memoria nell'ultima ora", ", ".join(sorted(set(vittime))[:5])))
    except Exception:                                 # noqa: BLE001
        pass

    # backup
    try:
        riga = open("/opt/nivult/backup-state").read().strip()
        esito, quando = riga.split("\t")[:2]
        eta_h = (time.time() - time.mktime(time.strptime(quando[:19], "%Y-%m-%dT%H:%M:%S"))) / 3600
        if esito != "ok":
            c.append(Condizione("backup fallito", "critica", "backup fallito", riga[:140]))
        elif eta_h > 30:
            c.append(Condizione("backup vecchio", "avviso", "backup non fatto", f"ultimo ok {int(eta_h)}h fa"))
    except Exception as exc:                          # noqa: BLE001
        c.append(Condizione("backup stato", "avviso", "stato del backup illeggibile", repr(exc)[:100]))
    return c


# ── la scheda degli incidenti ──────────────────────────────────────────

def _telegram(titolo: str, righe: list[str]) -> str | None:
    from nivult.ats import pronto_soccorso as ps
    return ps.telegram_id(titolo, righe)


def _telegram_modifica(mid: str, titolo: str, righe: list[str]) -> None:
    from nivult.ats import pronto_soccorso as ps
    ps.telegram_modifica(mid, titolo, righe)


def _testo(inc: dict, condizione: Condizione | None = None) -> tuple[str, list[str]]:
    b = BOLLINO.get(inc["gravita"], "⚪")
    titolo = f"{b} {inc['titolo']}"
    righe = [inc["dettaglio"] or ""]
    if inc.get("cura"):
        righe.append(f"Fatto: {inc['cura']}")
    if inc["stato"] == "risolto":
        titolo = f"🟢 risolto · {inc['titolo']}"
        righe.append(f"risolto alle {inc['risolto_at'].strftime('%H:%M')} UTC da {inc['risolto_da']}")
    elif inc["stato"] == "in_cura":
        righe.append("in cura: il medico sta guardando")
    return titolo, [r for r in righe if r]


SILENZIO = "/opt/nivult/silenzio-fino"


def _in_silenzio() -> bool:
    """`/silenzio 30m` dal bot (o `runbook.sh silenzio 30`): finche' dura,
    gli avvisi e le info non aprono incidenti. Le critiche passano sempre:
    un silenzio che nasconde un database giu' non e' manutenzione."""
    try:
        return time.time() < float(open(SILENZIO).read().strip())
    except (OSError, ValueError):
        return False


def _pausa_catena() -> float | None:
    """Pausa della catena notturna/export scritta in /opt/nivult/pausa-catena-fino
    (un epoch, stesso formato di silenzio-fino): fino a quell'ora gli script
    della catena escono subito 0 con una riga di log e la sentinella non grida
    «export mancante» ne' «giro notturno non partito». Diverso dal silenzio: non tocca le altre
    condizioni (backup, demoni, digest... restano guardati) ed e' info, non
    zittisce critiche. File assente, illeggibile o scaduto = catena normale
    (fail-open verso il comportamento abituale)."""
    try:
        fino = float(Path(PAUSA_CATENA).read_text().strip())
    except (OSError, ValueError):
        return None
    return fino if time.time() < fino else None


def _export_salta_oggi(oggi: str, percorso: str | None = None,
                       cartella: Path | None = None) -> bool:
    """Oggi va saltato per decisione (file export-salta, una data YYYY-MM-DD
    per riga) E il tetto dei 2 giorni lo consente: l'ultimo manifest pubblicato
    non puo' risalere a piu' di 2 giorni di calendario prima di oggi. E' il
    duale di _pausa_catena per il salto deliberato di SOLO l'export (la
    raccolta notturna e il volano girano): quando e' True «export mancante»
    non si emette e al suo posto c'e' un'info. File assente, illeggibile,
    vuoto, senza date valide, o con oggi non elencato = False (fail-open);
    manifest assente o non valutabile = False (la freschezza del prodotto
    prima del risparmio)."""
    try:
        righe = Path(percorso or EXPORT_SALTA).read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    elencate = []
    for riga in righe:
        data = riga.split("#", 1)[0].strip()
        try:
            datetime.strptime(data, "%Y-%m-%d")
        except ValueError:
            continue
        elencate.append(data)
    if oggi not in elencate:
        return False
    try:
        manifest = json.loads((cartella or Path("/opt/nivult/exports"))
                              .joinpath("manifest-ultimo.json").read_text(encoding="utf-8"))
        manifest_data = datetime.strptime(str(manifest.get("date")), "%Y-%m-%d").date()
        oggi_data = datetime.strptime(oggi, "%Y-%m-%d").date()
    except (OSError, ValueError, TypeError):
        return False
    return (oggi_data - manifest_data).days <= 2


def _battito(db) -> None:
    """La sentinella lascia il proprio battito: il guardiano sul N5 lo
    legge per accorgersi se e' LEI a essere morta (cron fermo, server giu')."""
    db.execute("INSERT INTO operaio_battiti (nome, battito, note) VALUES ('sentinella', now(), NULL) "
               "ON CONFLICT (nome) DO UPDATE SET battito = now()")


def main() -> int:
    from nivult.ats import pronto_soccorso as ps
    cond = {c.chiave: c for c in _controlli()}
    if _in_silenzio():
        cond = {k: c for k, c in cond.items() if c.gravita == "critica"}
    with _db() as db:
        _battito(db)
        aperti = {r[0]: dict(zip(("chiave", "id", "gravita", "titolo", "dettaglio", "stato", "aperto_at", "telegram_id", "escalato", "cura"), r))
                  for r in db.execute("SELECT chiave, id, gravita, titolo, dettaglio, stato, aperto_at, telegram_id, escalato, cura "
                                      "FROM incidenti WHERE stato <> 'risolto'").fetchall()}
        nuovi_da_curare: list[tuple[Condizione, dict]] = []
        # 1. condizioni attive: aggiorna o apri
        for chiave, c in cond.items():
            inc = aperti.get(chiave)
            if inc:
                db.execute("UPDATE incidenti SET dettaglio=%s, aggiornato_at=now() WHERE id=%s", (c.dettaglio, inc["id"]))
                if inc["stato"] == "sospetto":
                    # seconda vista consecutiva: diventa un incidente vero
                    db.execute("UPDATE incidenti SET stato='aperto', aperto_at=now() WHERE id=%s", (inc["id"],))
                    inc.update(stato="aperto", dettaglio=c.dettaglio)
                    nuovi_da_curare.append((c, inc))
                elif inc["gravita"] == "critica" and not inc["escalato"] \
                        and (time.time() - inc["aperto_at"].timestamp()) > ESCALAZIONE_ORE * 3600:
                    db.execute("UPDATE incidenti SET escalato=true WHERE id=%s", (inc["id"],))
                    _telegram(f"⏰ ancora aperto da {ESCALAZIONE_ORE}h: {inc['titolo']}", [c.dettaglio, "serve una mano umana"])
                continue
            stato = "sospetto" if c.grazia else "aperto"
            rid = db.execute("INSERT INTO incidenti (chiave, gravita, titolo, dettaglio, stato) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                             (chiave, c.gravita, c.titolo, c.dettaglio, stato)).fetchone()[0]
            inc = {"id": rid, "chiave": chiave, "gravita": c.gravita, "titolo": c.titolo, "dettaglio": c.dettaglio,
                   "stato": stato, "telegram_id": None, "cura": None}
            aperti[chiave] = inc
            if stato == "aperto":
                nuovi_da_curare.append((c, inc))
        # 2. i nuovi: notifica, cura, medico
        for c, inc in nuovi_da_curare:
            if c.gravita in ("critica", "avviso"):
                mid = _telegram(*_testo(inc))
                if mid:
                    db.execute("UPDATE incidenti SET telegram_id=%s WHERE id=%s", (mid, inc["id"]))
                    inc["telegram_id"] = mid
            if c.gravita == "critica":
                _manda_mail(f"[Nivult] {c.titolo}", f"{c.titolo}\n\n{c.dettaglio}\n\nCruscotto: /cruscotto")
            fatte = ps.cura([_prefisso_cura(c)]) if ps.curabile(_prefisso_cura(c)) else []
            if fatte:
                db.execute("UPDATE incidenti SET cura=%s, stato='in_cura' WHERE id=%s", ("; ".join(fatte), inc["id"]))
                inc.update(cura="; ".join(fatte), stato="in_cura")
            elif c.gravita != "info" and ps.chiama_medico([f"{c.titolo}: {c.dettaglio}"]):
                db.execute("UPDATE incidenti SET cura=%s, stato='in_cura' WHERE id=%s", ("chiamato il medico", inc["id"]))
                inc.update(cura="chiamato il medico", stato="in_cura")
        # 3. dopo le cure: si ricontrolla SUBITO
        if any(inc["cura"] and not inc["cura"].startswith("chiamato") for _, inc in nuovi_da_curare):
            time.sleep(3)
            cond = {c.chiave: c for c in _controlli()}
            if _in_silenzio():
                cond = {k: c for k, c in cond.items() if c.gravita == "critica"}
        # 4. incidenti aperti la cui condizione e' sparita: risolti
        for chiave, inc in list(aperti.items()):
            if chiave in cond:
                continue
            if inc["stato"] == "sospetto":
                db.execute("DELETE FROM incidenti WHERE id=%s", (inc["id"],)); continue
            da = "pronto soccorso" if (inc.get("cura") and not inc["cura"].startswith("chiamato")) \
                else "rientro dopo la visita del medico" if inc.get("cura") else "rientro spontaneo"
            db.execute("UPDATE incidenti SET stato='risolto', risolto_at=now(), risolto_da=%s WHERE id=%s", (da, inc["id"]))
            r = db.execute("SELECT risolto_at FROM incidenti WHERE id=%s", (inc["id"],)).fetchone()
            inc.update(stato="risolto", risolto_at=r[0], risolto_da=da)
            if inc.get("telegram_id"):
                _telegram_modifica(inc["telegram_id"], *_testo(inc))
        # 5. il riepilogo delle 07:00 (una volta: il giro fra 07:00 e 07:05 UTC)
        t = time.gmtime()
        if t.tm_hour == 7 and t.tm_min < 5:
            ap = db.execute("SELECT gravita, titolo, dettaglio FROM incidenti WHERE stato <> 'risolto' ORDER BY gravita").fetchall()
            ri = db.execute("SELECT titolo, risolto_da FROM incidenti WHERE risolto_at > now()-interval '24 hours' ORDER BY risolto_at DESC LIMIT 12").fetchall()
            att = db.execute("SELECT count(*) FROM ats_jobs WHERE expired_at IS NULL").fetchone()[0]
            righe = [f"offerte attive: {att:,}".replace(",", "."),
                     f"aperti: {len(ap)}" + ("".join(f"\n  {BOLLINO[g]} {ti} — {de}" for g, ti, de in ap) if ap else " — nessuno"),
                     f"risolti nelle 24h: {len(ri)}" + ("".join(f"\n  🟢 {ti} ({da})" for ti, da in ri) if ri else "")]
            _telegram("☀️ Riepilogo delle 7", righe)
        aperti_ora = [(i["gravita"], i["titolo"]) for i in aperti.values() if i["stato"] != "risolto"]
    print("INCIDENTI APERTI:", "; ".join(f"{BOLLINO[g]} {t}" for g, t in aperti_ora) if aperti_ora else "nessuno")
    return 0


def _prefisso_cura(c: Condizione) -> str:
    """Il pronto soccorso riconosce i guasti dal prefisso del vecchio testo:
    qui si traduce la chiave nuova in quel prefisso."""
    return {"scrape fermo": "scrape fermo", "sprint fermo": "sprint fermo",
            "backup fallito": "BACKUP FALLITO", "backup vecchio": "backup: vecchio",
            "ponte fermo": "ponte fermo", "ponte errore": "ponte in ERRORE"}.get(
        c.chiave, c.chiave + ":" if c.chiave.startswith("demone ") else c.chiave)


# le chiavi «adapter rotto <pid>» / «adapter muto <pid>» passano intere:
# il pronto soccorso ne estrae la piattaforma con un'espressione regolare


if __name__ == "__main__":
    raise SystemExit(main())
