#!/usr/bin/env python3
"""Il canarino: un controllo di salute al giorno, un messaggio solo se serve.

Controlla tutta la catena dei due prodotti (Nivult B2B, Mavult B2C) e scrive
su Telegram SOLO se trova qualcosa di rotto. Il lunedì manda comunque un
riepilogo settimanale, così il silenzio e' una notizia verificata e non un
canarino morto.

Controlli (ognuno e' indipendente: se uno esplode, diventa un allarme, mai un
canarino muto):
  - API Nivult e Mavult: radice, vocabolari, cluster e rotta digest presente
  - campioni B2B: gzip valido, JSONL leggibile e file delle ultime 30 ore
  - B2B Mavult chiuso: rotte rappresentative rispondono 404
  - servizi systemd chiave attivi
  - disco < 80%, RAM disponibile > 2 GB, load < core * 2
  - digest consegnati/falliti su entrambi i DB
  - ruoli Postgres applicativi con rolcanlogin = true
  - backup di stanotte completato (ok non piu' vecchio di 26 ore)
  - company shadow: il dataset pubblicato non e' vuoto (freschezza e
    calo volumi sono della sentinella, qui non si duplicano)
  - riavvio in attesa (/var/run/reboot-required) da oltre 24 ore
  - replica streaming verso il N5 attesa ma assente (arma: NIVULT_REPLICA_ATTESA=1)
  - archiviazione verso l'N5 ferma da oltre 36 ore
  - pre-scorer, retrieval E5 v3 e scrittore sull'N5: salute e inferenza sintetica
  - errori gravi nei soli log delle ultime 24 ore (soglia, non singola riga)
  - technographics: freschezza/copertura JT, fill-rate manifest e coerenza DuckDB
"""
from __future__ import annotations

import argparse
import gzip
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
import psycopg

from nivult.ats import tech_observability

API_NIVULT = "http://127.0.0.1:8000"
API_MAVULT = "http://127.0.0.1:8001"
PRESCORE_URL = "http://100.119.200.7:8092"
PRESCORE_V3_URL = "http://100.119.200.7:8095"
LOG_FILES = ("/var/log/nivult-digests.log", "/var/log/mavult-digests.log",
             "/var/log/nivult-nightly.log")
STATO_BACKUP = Path("/opt/nivult/backup-state")
REPORT_SHADOW = Path("/opt/nivult/ats-nightly-state/company-shadow-report.json")
REBOOT_REQUIRED = Path("/var/run/reboot-required")
SEGNALAZIONE_REPLICA = Path("/opt/nivult/canarino-replica-segnalata")
LOG_ARCHIVIO_N5 = Path("/var/log/nivult-archivio.log")
ORE_MAX_BACKUP = 26
ORE_MAX_RIAVVIO = 24
ORE_MAX_N5 = 36
LIMITE_TELEGRAM = 4096
RUOLI_CON_LOGIN = ("nivult_app", "nivult_migrator", "nivult_api_lettura",
                   "nivult_opensearch_sync", "mavult_app")
ALLARMI: list[str] = []
NOTE: list[str] = []


def allarme(testo: str) -> None:
    ALLARMI.append(testo)


def nota(testo: str) -> None:
    NOTE.append(testo)


def env_di(percorso: str) -> dict[str, str]:
    out = {}
    for riga in Path(percorso).read_text().splitlines():
        if "=" in riga and not riga.strip().startswith("#"):
            k, _, v = riga.partition("=")
            out[k.strip()] = v.strip().strip("'\"")
    return out


def prova(nome: str, fn) -> None:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        allarme(f"{nome}: il controllo stesso e' fallito ({exc})")


def _json_get(url: str, timeout: float = 10):
    r = httpx.get(url, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    try:
        return r, r.json()
    except Exception:  # noqa: BLE001
        raise RuntimeError("JSON non valido") from None


def check_api() -> None:
    for nome, base, servizio in (("nivult", API_NIVULT, "nivult-api"),
                                 ("mavult", API_MAVULT, "mavult-api")):
        try:
            _, dati = _json_get(base + "/")
            if dati.get("stato") != "ok" or dati.get("servizio") != servizio:
                allarme(f"api {nome}: radice con contratto inatteso")
        except Exception as exc:  # noqa: BLE001
            allarme(f"api {nome} /: {exc}")

        for percorso in ("/vocabolari", "/cluster"):
            try:
                _, dati = _json_get(base + percorso)
                if percorso == "/vocabolari" and not isinstance(dati.get("famiglie"), list):
                    raise RuntimeError("vocabolari senza famiglie")
                if percorso == "/cluster" and not isinstance(dati, list):
                    raise RuntimeError("cluster non e' una lista")
            except Exception as exc:  # noqa: BLE001
                allarme(f"api {nome} {percorso}: {exc}")

        try:
            r = httpx.get(base + "/me/digest", timeout=10)
            if r.status_code != 401:
                allarme(f"api {nome} /me/digest: atteso 401 senza sessione, "
                        f"ricevuto {r.status_code}")
        except Exception as exc:  # noqa: BLE001
            allarme(f"api {nome} /me/digest: {exc}")


def check_mavult_b2b() -> None:
    percorsi = ("/v1/jobs", "/v1/demo/export-campione?tipo=offerte",
                "/portale/uso", "/me/chiavi", "/me/volumi",
                "/booking/conferma/canarino-rotta-b2b")
    for percorso in percorsi:
        try:
            r = httpx.get(API_MAVULT + percorso, timeout=10)
            if r.status_code != 404:
                allarme(f"B2B Mavult {percorso}: atteso 404, ricevuto {r.status_code}")
        except Exception as exc:  # noqa: BLE001
            allarme(f"B2B Mavult {percorso}: {exc}")


def check_campione(adesso: datetime | None = None) -> None:
    adesso = adesso or datetime.now(UTC)
    for tipo in ("offerte", "aziende"):
        nome = f"campione {tipo}"
        try:
            r = httpx.get(API_NIVULT + "/v1/demo/export-campione",
                          params={"tipo": tipo}, timeout=30)
            if r.status_code != 200:
                allarme(f"{nome}: HTTP {r.status_code}")
                continue
            try:
                grezzo = gzip.decompress(r.content)
                # JSONL separa solo con LF; gli altri separatori Unicode sono contenuto.
                righe = [riga for riga in grezzo.decode("utf-8").split("\n") if riga.strip()]
                if not righe:
                    raise ValueError("vuoto")
                for riga in righe:
                    if not isinstance(json.loads(riga), dict):
                        raise TypeError("riga non oggetto")
            except Exception:  # noqa: BLE001
                allarme(f"{nome}: non e' un gzip JSONL valido e non vuoto")
                continue

            intestazione = r.headers.get("Last-Modified")
            if not intestazione:
                allarme(f"{nome}: Last-Modified assente, freschezza non verificabile")
                continue
            modificato = parsedate_to_datetime(intestazione)
            if modificato.tzinfo is None:
                modificato = modificato.replace(tzinfo=UTC)
            eta = adesso - modificato.astimezone(UTC)
            if eta > timedelta(hours=30) or eta < timedelta(minutes=-5):
                allarme(f"{nome}: file non fresco ({intestazione})")
            else:
                nota(f"{nome}: {len(righe)} righe JSONL, gzip fresco")
        except Exception as exc:  # noqa: BLE001
            allarme(f"{nome}: {exc}")


def check_servizi() -> None:
    for unita in ("nivult-api", "mavult-api", "nivult-scrape-cpx52", "cloudflared"):
        r = subprocess.run(["systemctl", "is-active", unita],
                           capture_output=True, text=True, check=False)
        if r.stdout.strip() != "active":
            allarme(f"servizio {unita}: {r.stdout.strip() or r.stderr.strip()}")


def check_risorse() -> None:
    disco = shutil.disk_usage("/")
    if disco.used / disco.total > 0.80:
        allarme(f"disco oltre l'80% ({disco.used / disco.total:.0%})")
    mem = {}
    for riga in Path("/proc/meminfo").read_text().splitlines():
        k, _, v = riga.partition(":")
        mem[k] = int(v.strip().split()[0])
    disponibili_mb = mem.get("MemAvailable", 0) / 1024
    if disponibili_mb < 2048:
        allarme(f"RAM disponibile sotto 2 GB ({disponibili_mb:.0f} MB)")
    load = float(Path("/proc/loadavg").read_text().split()[1])
    core = os.cpu_count() or 16
    if load > core * 2:
        allarme(f"load media 5 min {load:.1f} (sopra {core * 2})")


def check_digest(env_niv: dict, env_mav: dict) -> None:
    adesso = datetime.now(UTC)
    for nome, url in (("nivult", env_niv["DATABASE_URL"]),
                      ("mavult", env_mav["DATABASE_URL"])):
        with psycopg.connect(url) as c, c.cursor() as cur:
            cur.execute("""SELECT count(*) FROM digests
                           WHERE sent_at > %s AND status = 'sent'""",
                        (adesso - timedelta(hours=30),))
            inviati = cur.fetchone()[0]
            cur.execute("""SELECT
                             count(*) FILTER (
                               WHERE coalesce(error_message, '') NOT LIKE %s),
                             count(*) FILTER (
                               WHERE coalesce(error_message, '') LIKE %s)
                           FROM digests
                           WHERE started_at > %s AND status = 'failed'""",
                        ("budget di valutazione esaurito%",
                         "budget di valutazione esaurito%",
                         adesso - timedelta(hours=24),))
            falliti, budget_esaurito = cur.fetchone()
            cur.execute("""SELECT count(*) FROM users u
                           WHERE u.status = 'active'
                             AND ((u.next_digest_at < %s AND EXISTS (
                               SELECT 1 FROM user_clusters uc_e
                               JOIN clusters c_e ON c_e.id = uc_e.cluster_id
                               WHERE uc_e.user_id = u.id
                                 AND uc_e.frequency IS NULL
                                 AND NOT uc_e.is_paused
                                 AND c_e.status = 'active'))
                               OR EXISTS (
                               SELECT 1 FROM user_clusters uc_o
                               JOIN clusters c_o ON c_o.id = uc_o.cluster_id
                               WHERE uc_o.user_id = u.id
                                 AND uc_o.frequency IS NOT NULL
                                 AND NOT uc_o.is_paused
                                 AND c_o.status = 'active'
                                 AND uc_o.next_digest_at < %s))""",
                        (adesso - timedelta(hours=6),
                         adesso - timedelta(hours=6)))
            dovuti = cur.fetchone()[0]
            if inviati == 0 and dovuti > 0 and not budget_esaurito:
                allarme(f"digest {nome}: {dovuti} utenti dovuti, 0 consegnati in 30 ore")
            else:
                nota(f"digest {nome}: {inviati} consegnati in 30 ore")
            if budget_esaurito:
                nota(f"digest {nome}: {budget_esaurito} non valutati per budget "
                     "mensile esaurito, non un guasto del motore")
            if falliti:
                allarme(f"digest {nome}: {falliti} falliti in 24 ore")


def _dsn_admin(env_niv: dict) -> str:
    password = env_niv.get("POSTGRES_PASSWORD")
    if not password:
        return env_niv["DATABASE_URL"]
    return f"postgresql://nivult:{password}@127.0.0.1:5432/nivult"


def check_ruoli(env_niv: dict) -> None:
    # Connessione da superutente: se nivult_app perde LOGIN il canarino deve
    # poter entrare lo stesso e dire QUALE ruolo e' spento. pg_roles e' del
    # cluster, quindi copre anche mavult_app che vive sullo stesso Postgres.
    with psycopg.connect(_dsn_admin(env_niv), connect_timeout=10) as c, c.cursor() as cur:
        cur.execute("SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname = ANY(%s)",
                    (list(RUOLI_CON_LOGIN),))
        stato = dict(cur.fetchall())
    problemi = [f"{r} assente" if r not in stato else f"{r} senza LOGIN"
                for r in RUOLI_CON_LOGIN if not stato.get(r, False)]
    if problemi:
        allarme("ruoli Postgres: " + ", ".join(problemi))
    else:
        nota(f"ruoli Postgres: LOGIN attivo su {len(RUOLI_CON_LOGIN)} ruoli")


def check_backup() -> None:
    # 26 ore, non 30: alle 08:35 il backup di stanotte ha ~4 ore, quindi oltre
    # le 26 l'ultimo ok e' di due notti fa — la notte scorsa e' saltata e la
    # si scopre il mattino stesso, non il giorno dopo.
    stato = STATO_BACKUP
    if not stato.exists():
        allarme("backup-state mancante")
        return
    parti = stato.read_text().strip().split("\t")
    quando = datetime.fromisoformat(parti[1].strip()) if len(parti) > 1 else None
    if parti[0].strip() != "ok" or not quando or \
            quando < datetime.now(UTC) - timedelta(hours=ORE_MAX_BACKUP):
        allarme(f"backup non fresco o fallito ({parti})")


def check_company_shadow() -> None:
    # 13/12/2026: una riga sola, il controllo giornaliero piu' grezzo — il
    # dataset pubblicato non e' vuoto (la lezione di api-clienti). Freschezza
    # (26h), errore fermo e calo volumi (2%) sono della sentinella: qui non
    # si duplicano le soglie, si guarda solo che il build non si sia
    # svuotato sotto i piedi di chi legge lo shadow.
    percorso = REPORT_SHADOW
    try:
        dati = json.loads(percorso.read_text())
    except (OSError, ValueError) as exc:
        nota(f"company shadow: report non leggibile ({exc}) — la freschezza "
             "e degli allarmi veri e' della sentinella")
        return
    totale = (dati.get("golden") or {}).get("total")
    if not isinstance(totale, int) or totale <= 0:
        allarme(f"company shadow: golden total assente o zero ({totale!r})")


def check_riavvio(adesso: datetime | None = None) -> None:
    """11/12/2026: unattended-upgrades non riavvia piu' da solo alle 04:00
    (ha troncato il backup delle 03:17). Un riavvio rimandato va pero'
    segnalato se resta in attesa da oltre 24 ore."""
    adesso = adesso or datetime.now(UTC)
    if not REBOOT_REQUIRED.exists():
        return
    try:
        quando = datetime.fromtimestamp(REBOOT_REQUIRED.stat().st_mtime, UTC)
    except OSError:
        return
    ore = (adesso - quando).total_seconds() / 3600
    if ore <= ORE_MAX_RIAVVIO:
        nota(f"riavvio in attesa da {int(ore)}h (<={ORE_MAX_RIAVVIO}h)")
        return
    pkgs = REBOOT_REQUIRED.with_name(REBOOT_REQUIRED.name + ".pkgs")
    try:
        pacchetti = [r.strip() for r in pkgs.read_text().splitlines() if r.strip()]
    except OSError:
        pacchetti = []
    if pacchetti:
        elenco = ", ".join(pacchetti[:15])
        if len(pacchetti) > 15:
            elenco += f" (+{len(pacchetti) - 15} altri)"
    else:
        elenco = "elenco pacchetti non leggibile"
    allarme(f"riavvio in attesa da {int(ore)}h: {elenco}")


def check_replica(env_niv: dict, adesso: datetime | None = None) -> None:
    """Replica streaming verso il N5. Ferma dal 30/11/2026 per causa nota
    (slot n5_replica_v2 perso al riavvio del primario e mai ricreato), quindi
    il controllo e' DISARMATO di default: si arma con NIVULT_REPLICA_ATTESA=1
    in /opt/nivult/.env (o nell'ambiente del cron) quando la replica sara' di
    nuovo attesa — finche' non lo e', pg_stat_replication vuota e' lo stato
    documentato, non un guasto. Armato, l'allarme suona al massimo una volta
    al giorno (marcatore in SEGNALAZIONE_REPLICA)."""
    attesa = env_niv.get("NIVULT_REPLICA_ATTESA") == "1" \
        or os.environ.get("NIVULT_REPLICA_ATTESA") == "1"
    if not attesa:
        nota("replica N5: controllo disattivato (NIVULT_REPLICA_ATTESA non 1; "
             "replica ferma per causa nota dal 30/11/2026)")
        return
    adesso = adesso or datetime.now(UTC)
    with psycopg.connect(_dsn_ats(env_niv), connect_timeout=10) as c, c.cursor() as cur:
        cur.execute("SELECT count(*) FROM pg_stat_replication")
        repliche = cur.fetchone()[0]
    if repliche:
        nota(f"replica N5: {repliche} walsender attivi")
        SEGNALAZIONE_REPLICA.unlink(missing_ok=True)
        return
    oggi = adesso.strftime("%Y-%m-%d")
    if SEGNALAZIONE_REPLICA.exists() \
            and SEGNALAZIONE_REPLICA.read_text().strip() == oggi:
        nota("replica N5: pg_stat_replication vuota (gia' segnalata oggi)")
        return
    allarme("replica N5: attesa (NIVULT_REPLICA_ATTESA=1) ma "
            "pg_stat_replication e' vuota: la replica non streamma")
    SEGNALAZIONE_REPLICA.write_text(oggi)


def check_n5(adesso: datetime | None = None) -> None:
    """L'N5 e' vivo se archivia-sul-n5.sh riesce a parlarlo: lo script scrive
    su /var/log/nivult-archivio.log e, quando l'N5 non risponde, lo dice
    («N5 non raggiungibile: non tocco niente») senza fallire ne' toccare
    nulla. L'ultimo «fine: disco libero» e' quindi il segnale piu' semplice e
    affidabile: oltre le 36 ore senza successi il nodo e' fermo da ieri (sshd
    muto il 09/12/2026), non un singolo giro andato male."""
    adesso = adesso or datetime.now(UTC)
    if not LOG_ARCHIVIO_N5.exists():
        return
    ultimo_ok = None
    primo_rifiuto = None
    try:
        with LOG_ARCHIVIO_N5.open(encoding="utf-8", errors="replace") as f:
            for riga in f:
                quando = _data_log(riga)
                if quando is None:
                    continue
                if "fine: disco libero" in riga:
                    ultimo_ok = quando
                    primo_rifiuto = None
                elif "N5 non raggiungibile" in riga and primo_rifiuto is None:
                    primo_rifiuto = quando
    except OSError:
        return
    riferimento = ultimo_ok or primo_rifiuto
    if riferimento is None:
        return
    ore = (adesso - riferimento.astimezone(UTC)).total_seconds() / 3600
    if ore <= ORE_MAX_N5:
        if ultimo_ok is not None:
            nota(f"archiviazione N5: ultimo successo {int(ore)}h fa")
        else:
            nota(f"archiviazione N5: solo rifiuti nel log, ultimo {int(ore)}h fa")
        return
    when = riferimento.strftime("%Y-%m-%d %H:%M")
    if ultimo_ok is not None:
        allarme(f"archiviazione verso l'N5 ferma da {int(ore)}h: ultimo "
                f"successo il {when} UTC e i tentativi dopo dicono «N5 non "
                f"raggiungibile» (ssh non risponde?)")
    else:
        allarme(f"archiviazione verso l'N5 ferma da {int(ore)}h: solo «N5 non "
                f"raggiungibile» nel log, dal {when} UTC")


def check_prescore(env_mav: dict | None = None) -> None:
    base = ((env_mav or {}).get("PRESCORE_URL") or PRESCORE_URL).rstrip("/")
    try:
        _, salute = _json_get(base + "/salute", timeout=15)
        if not salute.get("ok"):
            allarme("pre-scorer N5: risponde ma non ok")
            return
        r = httpx.post(base + "/prescore", timeout=30, json={"pairs": [[
            "Synthetic candidate profile with project management experience.",
            "Synthetic project manager job posting requiring project management.",
        ]]})
        if r.status_code != 200:
            allarme(f"pre-scorer N5: inferenza HTTP {r.status_code}")
            return
        punteggi = r.json().get("scores")
        if (not isinstance(punteggi, list) or len(punteggi) != 1
                or isinstance(punteggi[0], bool) or not isinstance(punteggi[0], (int, float))
                or not math.isfinite(punteggi[0]) or not 0 <= punteggi[0] <= 100):
            allarme("pre-scorer N5: inferenza con scores invalido")
        else:
            nota("pre-scorer N5: salute e inferenza ok")
    except Exception:  # noqa: BLE001
        allarme("pre-scorer N5: salute o inferenza irraggiungibile/invalida")


def check_retrieval_v3() -> None:
    base = (env_di("/opt/nivult/engine/.env").get("PRESCORE_V3_URL")
            or PRESCORE_V3_URL).rstrip("/")
    try:
        _, salute = _json_get(base + "/salute", timeout=15)
        if salute.get("ok") is not True:
            allarme("retrieval E5 v3: risponde ma non ok")
            return
        r = httpx.post(base + "/rank", timeout=30, json={
            "profile": "[1] Ruolo cercato: HR Business Partner\n[2] Seniority: 5-10",
            "jobs": [{"title": "HR Business Partner"}, {"title": "Carpenter"}],
        })
        if r.status_code != 200:
            allarme(f"retrieval E5 v3: inferenza HTTP {r.status_code}")
            return
        punteggi = r.json().get("scores")
        if (not isinstance(punteggi, list) or len(punteggi) != 2
                or any(isinstance(v, bool) or not isinstance(v, (int, float))
                       or not math.isfinite(v) or not -1 <= v <= 1 for v in punteggi)):
            allarme("retrieval E5 v3: inferenza con scores invalido")
        elif punteggi[0] <= punteggi[1]:
            allarme("retrieval E5 v3: non distingue un ruolo pertinente da uno estraneo")
        else:
            nota("retrieval E5 v3: salute e inferenza ok")
    except Exception:  # noqa: BLE001
        allarme("retrieval E5 v3: salute o inferenza irraggiungibile/invalida")


def check_scrittore() -> None:
    base = env_di("/opt/nivult/engine/.env").get("SCRITTORE_URL", "").rstrip("/")
    if not base:
        nota("scrittore N5 non configurato")
        return
    try:
        _, salute = _json_get(base + "/health", timeout=15)
        if salute.get("ok") is not True and salute.get("status") != "ok":
            allarme("scrittore N5: risponde ma non e' sano")
            return
        r = httpx.post(base + "/chat/completions", timeout=60,
                       headers={"Authorization": "Bearer locale"},
                       json={
                           "model": "qwen3.6-35b-locale",
                           "messages": [
                               {"role": "system", "content": "Return only a JSON object, without markdown."},
                               {"role": "user", "content": "Return exactly this JSON: {\"ok\": true}"},
                           ],
                           "temperature": 0,
                           "max_tokens": 32,
                           "chat_template_kwargs": {"enable_thinking": False},
                       })
        if r.status_code != 200:
            allarme(f"scrittore N5: inferenza HTTP {r.status_code}")
            return
        scelte = r.json().get("choices")
        if not isinstance(scelte, list) or not scelte:
            raise ValueError("choices assente")
        contenuto = scelte[0].get("message", {}).get("content")
        if not isinstance(contenuto, str) or json.loads(contenuto).get("ok") is not True:
            raise ValueError("risposta non valida")
        nota("scrittore N5: salute e inferenza ok")
    except Exception:  # noqa: BLE001
        allarme("scrittore N5: salute o inferenza irraggiungibile/invalida")


def _data_log(riga: str) -> datetime | None:
    match = re.match(
        r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?"
        r"(?:Z|[+-]\d{2}:?\d{2})?)", riga)
    if not match:
        return None
    grezzo = match.group(1).replace(",", ".").replace("Z", "+00:00")
    try:
        quando = datetime.fromisoformat(grezzo)
    except ValueError:
        return None
    return quando.replace(tzinfo=UTC) if quando.tzinfo is None else quando


def check_log_errori(adesso: datetime | None = None,
                     percorsi=LOG_FILES) -> None:
    ieri = (adesso or datetime.now(UTC)) - timedelta(hours=24)
    for log in percorsi:
        p = Path(log)
        if not p.exists():
            continue
        conta = 0
        autenticazione = 0
        avvisi_rete = 0
        non_datati = 0
        quando_riga = None
        with p.open(encoding="utf-8", errors="replace") as f:
            for riga in f:
                quando = _data_log(riga)
                if quando is not None:
                    quando_riga = quando.astimezone(UTC)
                bassa = riga.lower()
                avviso_rete = re.search(r"(?:^|\s)warning\s", bassa) and "errore di rete" in bassa
                livello = re.search(r"(?:^|\s)(?:error|critical)\b", bassa)
                http_401 = re.search(r'"http/\d(?:\.\d)? 401\b', bassa)
                errore_auth = (
                    http_401 or "invalid_client" in bassa
                    or "insufficient balance" in bassa
                    or (livello and re.search(r"\b401\b", bassa)))
                grave = livello or "traceback" in bassa or errore_auth
                if not grave and not avviso_rete:
                    continue
                if quando_riga is None:
                    if grave:
                        non_datati += 1
                elif quando_riga >= ieri:
                    if grave:
                        conta += 1
                    else:
                        avvisi_rete += 1
                    if errore_auth:
                        autenticazione += 1
        if autenticazione:
            allarme(f"{p.name}: {autenticazione} errori di autenticazione provider in 24 ore")
        if conta > 20:
            allarme(f"{p.name}: {conta} errori in 24 ore (soglia 20)")
        elif conta:
            nota(f"{p.name}: {conta} errori in 24 ore")
        if avvisi_rete:
            nota(f"{p.name}: {avvisi_rete} avvisi di rete in 24 ore")
        if non_datati:
            nota(f"{p.name}: {non_datati} errori senza data esclusi dalla finestra")


def _dsn_ats(env_niv: dict) -> str:
    dsn = env_niv.get("ATS_DATABASE_URL") or os.environ.get("ATS_DATABASE_URL")
    if dsn:
        return dsn
    password = env_niv.get("POSTGRES_PASSWORD")
    if not password:
        raise RuntimeError("mancano ATS_DATABASE_URL e POSTGRES_PASSWORD")
    return f"postgresql://nivult:{password}@127.0.0.1:5432/nivult_ats"


def check_technographics(env_niv: dict) -> None:
    export_dir = (env_niv.get("NIVULT_EXPORT_DIR")
                  or os.environ.get("NIVULT_EXPORT_DIR")
                  or tech_observability.EXPORT_DIR)
    duckdb_path = env_niv.get("API_CLIENTI_DB") or os.environ.get("API_CLIENTI_DB")
    controlli = (
        ("PostgreSQL", lambda: tech_observability.controlla_postgres(_dsn_ats(env_niv))),
        ("manifest", lambda: tech_observability.controlla_manifest(export_dir)),
        ("coerenza sorgente", lambda: tech_observability.controlla_coerenza(
            _dsn_ats(env_niv),
            manifest_path=Path(export_dir) / "manifest-ultimo.json",
            duckdb_path=duckdb_path,
        )),
    )
    for nome, controllo in controlli:
        try:
            esito = controllo()
        except Exception as exc:  # noqa: BLE001
            allarme(f"technographics {nome}: il controllo stesso e' fallito ({exc})")
            continue
        for testo in esito.allarmi:
            allarme(testo)
        for testo in esito.note:
            nota(testo)


def _esc(testo: str) -> str:
    return html.escape(testo, quote=False)


def componi_messaggio(allarmi: list[str], note: list[str], lunedi: bool) -> str:
    """HTML valido per Telegram: ogni voce e' escaped (<24h rompeva il 400)
    e il totale resta sotto i 4096 caratteri senza tagliare tag o entita'."""
    if allarmi:
        testa = "🚨 <b>Canarino Nivult/Mavult</b>\n\n"
        voci = [f"• {_esc(a)}" for a in allarmi]
        note_finali = note
    else:
        testa = ("✅ <b>Canarino — riepilogo del lunedì</b>\n\nTutto in ordine: "
                 "API, B2B, campioni, servizi, digest, ruoli, backup, shadow, "
                 "riavvio, replica, N5, pre-scorer, risorse, technographics.\n\n")
        voci = [f"• {_esc(n)}" for n in note]
        note_finali = []
    testo = testa
    for i, voce in enumerate(voci):
        pezzo = voce if i == 0 else "\n" + voce
        if len(testo) + len(pezzo) > LIMITE_TELEGRAM - 300:
            testo += f"\n• … altri {len(voci) - i} elementi omessi"
            break
        testo += pezzo
    if note_finali:
        escaped = [_esc(n) for n in note_finali]
        incluse: list[str] = []
        for n in escaped:
            coda = " · …" if len(incluse) < len(escaped) - 1 else ""
            prova = "\n\n<i>" + " · ".join([*incluse, n]) + coda + "</i>"
            if len(testo) + len(prova) > LIMITE_TELEGRAM:
                break
            incluse.append(n)
        if incluse:
            if len(incluse) < len(escaped):
                incluse.append("…")
            testo += "\n\n<i>" + " · ".join(incluse) + "</i>"
        else:
            testo += "\n\n<i>… note omesse per lunghezza</i>"
    return testo


def telegram(token: str, chat_id: str, testo: str) -> None:
    r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                   json={"chat_id": chat_id, "text": testo,
                         "parse_mode": "HTML", "disable_web_page_preview": True},
                   timeout=15)
    try:
        dati = r.json()
    except Exception:  # noqa: BLE001
        dati = {}
    desc = str(dati.get("description") or "")[:200] if isinstance(dati, dict) else ""
    if r.status_code != 200 or not isinstance(dati, dict) or dati.get("ok") is not True:
        dettaglio = f"HTTP {r.status_code}" + (f": {desc}" if desc else "")
        raise RuntimeError(dettaglio)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-notify", action="store_true",
                        help="esegue i controlli senza inviare Telegram")
    args = parser.parse_args(argv)
    ALLARMI.clear()
    NOTE.clear()
    env_niv = env_di("/opt/nivult/.env")
    env_mav = env_di("/opt/mavult/.env")

    prova("API", check_api)
    prova("B2B Mavult", check_mavult_b2b)
    prova("campioni", check_campione)
    prova("servizi", check_servizi)
    prova("risorse", check_risorse)
    prova("digest", lambda: check_digest(env_niv, env_mav))
    prova("ruoli", lambda: check_ruoli(env_niv))
    prova("backup", check_backup)
    prova("company shadow", check_company_shadow)
    prova("riavvio", check_riavvio)
    prova("replica", lambda: check_replica(env_niv))
    prova("archiviazione N5", check_n5)
    prova("pre-scorer", lambda: check_prescore(env_mav))
    prova("retrieval v3", check_retrieval_v3)
    prova("scrittore", check_scrittore)
    prova("log", check_log_errori)
    prova("technographics", lambda: check_technographics(env_niv))

    if args.no_notify:
        for riga in ALLARMI:
            print(f"ALLARME: {riga}", file=sys.stderr)
        for riga in NOTE:
            print(f"ok: {riga}")
        if not ALLARMI:
            print("Canarino: nessun allarme.")
        return 1 if ALLARMI else 0

    lunedi = datetime.now().weekday() == 0
    if not ALLARMI and not lunedi:
        return 0  # silenzio verificato: e' la risposta giusta

    testo = componi_messaggio(ALLARMI, NOTE, lunedi)

    token = env_niv.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        print(testo, file=sys.stderr)
        return 1
    # la chat di Giuseppe dal DB nivult (il suo account, anche se in pausa)
    with psycopg.connect(env_niv["DATABASE_URL"]) as c, c.cursor() as cur:
        cur.execute("""SELECT telegram_chat_id FROM users
                       WHERE email = 'g.ranno@outlook.com'""")
        riga = cur.fetchone()
    chat = str(riga[0]) if riga and riga[0] else ""
    if not chat:
        print(testo, file=sys.stderr)
        return 1
    try:
        telegram(token, chat, testo)
    except Exception as exc:  # noqa: BLE001 — l'eccezione HTTP contiene l'URL col token
        motivo = str(exc).replace(token, "***")
        print(f"Canarino: invio notifica Telegram fallito ({motivo[:250]})", file=sys.stderr)
        return 1
    return 1 if ALLARMI else 0


if __name__ == "__main__":
    sys.exit(main())
