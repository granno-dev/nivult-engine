#!/usr/bin/env python3
"""Banco del canarino operativo: nessun database, rete o messaggio reale."""
from __future__ import annotations

import contextlib
import gzip
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("canarino", ROOT / "deploy" / "canarino.py")
canarino = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(canarino)

PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, condizione: bool) -> None:
    if condizione:
        PASSED.append(label)
        print(f"  ok    {label}")
    else:
        FAILED.append(label)
        print(f"  FAIL  {label}")


class RispostaFinta:
    def __init__(self, payload=None, content=None, headers=None, status_code=200):
        self.payload = payload if payload is not None else {"ok": True}
        self.content = content
        self.headers = headers or {}
        self.status_code = status_code
        self.controllata = False

    def raise_for_status(self):
        self.controllata = True

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class CursoreFinto:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def execute(self, *args):
        return None

    def fetchone(self):
        return ("chat-sintetica",)


class ConnessioneFinta:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def cursor(self):
        return CursoreFinto()


def _allarme(nome, funzione):
    if nome == "API":
        canarino.ALLARMI.append("guasto sintetico")


def prova_telegram() -> None:
    risposta = RispostaFinta()
    with mock.patch.object(canarino.httpx, "post", return_value=risposta) as post:
        canarino.telegram("token-sintetico", "chat-sintetica", "prova")
    check("Telegram verifica lo status HTTP", risposta.status_code == 200)
    check("Telegram usa il canale atteso", post.call_count == 1)

    with mock.patch.object(canarino.httpx, "post",
                           return_value=RispostaFinta({"ok": False})):
        try:
            canarino.telegram("token-sintetico", "chat-sintetica", "prova")
        except RuntimeError as exc:
            check("payload Telegram negativo rifiutato", "HTTP 200" in str(exc))
        else:
            check("payload Telegram negativo rifiutato", False)

    errore_400 = RispostaFinta(
        {"ok": False, "error_code": 400,
         "description": "Bad Request: can't parse entities: Unsupported start tag"},
        status_code=400)
    with mock.patch.object(canarino.httpx, "post", return_value=errore_400):
        try:
            canarino.telegram("token-sintetico", "chat-sintetica", "<24h")
        except RuntimeError as exc:
            check("errore 400 riporta codice HTTP e descrizione Telegram",
                  "HTTP 400" in str(exc) and "can't parse entities" in str(exc))
        else:
            check("errore 400 riporta codice HTTP e descrizione Telegram", False)

    non_json = RispostaFinta(ValueError("no json"), status_code=502)
    with mock.patch.object(canarino.httpx, "post", return_value=non_json):
        try:
            canarino.telegram("token-sintetico", "chat-sintetica", "prova")
        except RuntimeError as exc:
            check("risposta non JSON riporta comunque il codice HTTP",
                  str(exc) == "HTTP 502")
        else:
            check("risposta non JSON riporta comunque il codice HTTP", False)


def prova_componi_messaggio() -> None:
    testo = canarino.componi_messaggio(
        ["disco < 80% & load > 2"],
        ["ultima scrittura (1.0h fa, <24h)", "copertura >=10.0%"], False)
    check("messaggio canarino escapa <, > e & in allarmi e note",
          "disco &lt; 80% &amp; load &gt; 2" in testo
          and "(1.0h fa, &lt;24h)" in testo and "copertura &gt;=10.0%" in testo
          and "<24h" not in testo)
    check("messaggio canarino mantiene i tag HTML propri",
          testo.count("<b>") == testo.count("</b>") == 1
          and testo.count("<i>") == testo.count("</i>") == 1)

    lungo = canarino.componi_messaggio(
        [f"allarme {i} " + "x" * 300 for i in range(30)],
        [f"nota {i} " + "y" * 300 for i in range(30)], False)
    check("messaggio canarino lungo resta sotto 4096 caratteri",
          len(lungo) <= canarino.LIMITE_TELEGRAM)
    check("messaggio canarino lungo non lascia tag <i> aperti ne' entita' troncate",
          lungo.count("<i>") == lungo.count("</i>") == 1
          and lungo.endswith("</i>") and "&" not in lungo)

    lunedi = canarino.componi_messaggio([], ["tutto <ok> & stabile"] * 40, True)
    check("riepilogo del lunedi' escapa e resta entro il limite",
          len(lunedi) <= canarino.LIMITE_TELEGRAM and "&lt;ok&gt; &amp; stabile" in lunedi)


def prova_no_notify() -> None:
    with (mock.patch.object(canarino, "env_di", return_value={}),
          mock.patch.object(canarino, "prova", side_effect=_allarme),
          mock.patch.object(canarino, "telegram") as invio,
          contextlib.redirect_stdout(io.StringIO()),
          contextlib.redirect_stderr(io.StringIO()) as stderr):
        esito = canarino.main(["--no-notify"])
    check("--no-notify segnala gli allarmi", esito == 1)
    check("--no-notify stampa l'allarme", "guasto sintetico" in stderr.getvalue())
    check("--no-notify non invia mai Telegram", invio.call_count == 0)

    with (mock.patch.object(canarino, "env_di", return_value={}),
          mock.patch.object(canarino, "prova") as controlli,
          mock.patch.object(canarino, "telegram") as invio,
          contextlib.redirect_stdout(io.StringIO()),
          contextlib.redirect_stderr(io.StringIO())):
        esito = canarino.main(["--no-notify"])
    check("--no-notify esegue tutti i controlli", controlli.call_count == 16)
    check("--no-notify sano restituisce zero", esito == 0 and invio.call_count == 0)


def prova_fallimento_notifica() -> None:
    env = {"TELEGRAM_BOT_TOKEN": "token-riservato-test",
           "DATABASE_URL": "postgresql://database-sintetico"}
    with (mock.patch.object(canarino, "env_di", return_value=env),
          mock.patch.object(canarino, "prova", side_effect=_allarme),
          mock.patch.object(canarino.psycopg, "connect", return_value=ConnessioneFinta()),
          mock.patch.object(canarino, "telegram",
                            side_effect=RuntimeError("token-riservato-test")) as invio,
          contextlib.redirect_stdout(io.StringIO()),
          contextlib.redirect_stderr(io.StringIO()) as stderr):
        esito = canarino.main([])
    check("notifica fallita restituisce errore", esito == 1 and invio.call_count == 1)
    check("errore notifica non rivela il token", "token-riservato-test" not in stderr.getvalue())
    check("errore notifica riporta il motivo ripulito dal token",
          "invio notifica Telegram fallito" in stderr.getvalue()
          and "***" in stderr.getvalue())

    with (mock.patch.object(canarino, "env_di", return_value=env),
          mock.patch.object(canarino, "prova", side_effect=_allarme),
          mock.patch.object(canarino.psycopg, "connect", return_value=ConnessioneFinta()),
          mock.patch.object(canarino.httpx, "post",
                            side_effect=canarino.httpx.ConnectError(
                                "https://api.telegram.org/bottoken-riservato-test/sendMessage")),
          contextlib.redirect_stdout(io.StringIO()),
          contextlib.redirect_stderr(io.StringIO()) as stderr_rete):
        esito = canarino.main([])
    check("errore di rete con URL nel messaggio non rivela mai il token",
          esito == 1 and "token-riservato-test" not in stderr_rete.getvalue()
          and "ConnectError" not in stderr_rete.getvalue()
          and "***" in stderr_rete.getvalue())

    with (mock.patch.object(canarino, "env_di", return_value=env),
          mock.patch.object(canarino, "prova", side_effect=_allarme),
          mock.patch.object(canarino.psycopg, "connect", return_value=ConnessioneFinta()),
          mock.patch.object(canarino, "telegram") as invio,
          contextlib.redirect_stdout(io.StringIO()),
          contextlib.redirect_stderr(io.StringIO())):
        esito = canarino.main([])
    check("allarmi notificati restituiscono comunque errore",
          esito == 1 and invio.call_count == 1)


def prova_cron() -> None:
    testo = (ROOT / "deploy" / "cron.sh").read_text()
    blocco = testo.split("RIGHE=$(cat <<'EOF'", 1)[1].split("\nEOF\n)", 1)[0]
    lavori = [r for r in blocco.splitlines() if r and not r.startswith("#")]
    canarini = [r for r in lavori if "deploy/canarino.py" in r]
    # 9/12/2026 (OPS-3): la rete delle 14:30 vive in deploy/rete-aggiorna.sh,
    # che esce subito se la catena export e' ancora in corso: ambiente, lock
    # e guardia si verificano sullo script, non piu' sulla riga cron.
    builder = [r for r in lavori if "rete-aggiorna.sh" in r]
    tech = [r for r in lavori if "nivult.ats.tech_sync" in r]
    export = [r for r in lavori
              if "nivult.ats.esporta --attive --aziende --scadute" in r]
    # 9/12/2026: la catena export->builder non e' piu' in riga cron ma in
    # deploy/export-giornaliero.sh: l'ordine si confronta su quella riga.
    catena = [r for r in lavori if "deploy/export-giornaliero.sh" in r]
    check("cron non contiene duplicati", len(lavori) == len(set(lavori)))
    check("un solo canarino schedulato", len(canarini) == 1)
    check("un solo builder DuckDB schedulato", len(builder) == 1)
    rete_sh = (ROOT / "deploy" / "rete-aggiorna.sh").read_text()
    check("builder con limiti conservativi",
          "AGG_THREADS=1" in rete_sh and "AGG_MEMORIA=4GB" in rete_sh)
    check("builder serializzato col recupero manuale",
          "flock -w 7200 /var/run/nivult-api-clienti-aggiorna.lock" in rete_sh)
    check("rete 14:30 esce subito se la catena export e' ancora in corso",
          'pgrep -f "export-giornaliero.sh"' in rete_sh
          and "nivult\\.ats\\.esporta --attive" in rete_sh)
    check("un solo tech_sync incrementale schedulato",
          len(tech) == 1 and "--mode incremental --apply" in tech[0])
    check("tech_sync alle 04:30 UTC prima dell'export",
          bool(tech and (export or catena)) and tech[0].startswith("30 4 * * * ")
          and lavori.index(tech[0]) < lavori.index((export or catena)[0]))
    if catena and not export:
        catena_sh = (ROOT / "deploy" / "export-giornaliero.sh").read_text()
        check("catena export-giornaliero mantiene l'export attive+aziende+scadute",
              "-m nivult.ats.esporta --attive --aziende --scadute" in catena_sh)
    check("tech_sync sotto limiti, lock e log dedicati",
          bool(tech) and "deploy/sotto-limite.sh" in tech[0]
          and "flock -w 300 /var/run/nivult-tech-sync.lock" in tech[0]
          and ">> /var/log/nivult-tech-sync.log 2>&1" in tech[0])
    check("tech_sync ottiene il DSN come gli altri lavori ATS",
          bool(tech) and 'PW=$(grep -E "^POSTGRES_PASSWORD=" /opt/nivult/.env' in tech[0]
          and 'ATS_DATABASE_URL="postgresql://nivult:${PW}@127.0.0.1:5432/nivult_ats"'
          in tech[0])
    check("quote CPU con percentuale escaped nel crontab",
          all("%" not in r.replace("\\%", "") for r in lavori))
    check("cron conserva le righe di altri prodotti",
          "altrui=$(grep -v '/opt/nivult/'" in testo)


def prova_cron_idempotenza() -> None:
    """Due installazioni di fila non devono duplicare ne' lavori ne' commenti.
    Il 10/12/2026 nel crontab reale lo stesso commento compariva 5 volte: i
    commenti di spiegazione non contengono '/opt/nivult/' e venivano conservati
    fra le righe «altrui» a ogni giro. La prova guida il vero cron.sh in
    --print con un crontab finto via PATH: niente viene installato."""
    testo = (ROOT / "deploy" / "cron.sh").read_text()
    blocco = testo.split("RIGHE=$(cat <<'EOF'", 1)[1].split("\nEOF\n)", 1)[0]
    commenti = [r for r in blocco.splitlines()
                if r.startswith("#") and "/opt/nivult/" not in r]
    lavori = [r for r in blocco.splitlines() if r and not r.startswith("#")]
    # la tabella di ieri: marcatore + RIGHE gia' installati + le copie dei
    # commenti accumulate dai giri precedenti (come il crontab vero)
    attuale = "# nivult\n" + blocco + "\n" + "\n".join(commenti) + "\n"
    with tempfile.TemporaryDirectory() as tmp:
        bin_ = Path(tmp) / "bin"
        bin_.mkdir()
        fixture = Path(tmp) / "crontab-attuale"
        (bin_ / "crontab").write_text(
            "#!/usr/bin/env bash\nexec cat \"${CRON_FIXTURE:?stub}\"\n")
        os.chmod(bin_ / "crontab", 0o755)
        env = dict(os.environ, CRON_FIXTURE=str(fixture),
                   PATH=f"{bin_}{os.pathsep}{os.environ['PATH']}")

        def stampa(tabella: str) -> str:
            fixture.write_text(tabella)
            proc = subprocess.run(
                ["bash", str(ROOT / "deploy" / "cron.sh"), "--print"],
                check=False, capture_output=True, text=True, env=env)
            check("cron.sh --print esce 0 sul crontab finto", proc.returncode == 0)
            return proc.stdout

        prima = stampa(attuale)
        righe = prima.splitlines()
        doppie = [r for r in dict.fromkeys(commenti + lavori)
                  if righe.count(r) != 1]
        check("installazione: una sola copia di ogni commento e ogni lavoro",
              not doppie)
        check("marcatore presente una volta sola", righe.count("# nivult") == 1)
        seconda = stampa(prima)
        check("cron.sh e' idempotente: secondo giro identico al primo",
              seconda == prima)
        esterna = "0 2 * * * /opt/altro/prodotto.sh >> /var/log/altro.log 2>&1"
        check("le righe degli altri prodotti sopravvivono",
              esterna in stampa(esterna + "\n" + attuale).splitlines())
        sconosciuta = ("0 4 * * * /opt/nivult/engine/deploy/futuro.sh "
                       ">> /var/log/futuro.log 2>&1")
        con_ignota = stampa(sconosciuta + "\n" + attuale)
        check("le righe Nivult sconosciute restano conservate e segnalate",
              con_ignota.splitlines().count(sconosciuta) == 1
              and "# righe Nivult non elencate" in con_ignota)


def prova_technographics() -> None:
    esito = canarino.tech_observability.Esito
    env = {"ATS_DATABASE_URL": "postgresql://ats-sintetico",
           "NIVULT_EXPORT_DIR": "/tmp/export-sintetico",
           "API_CLIENTI_DB": "/tmp/clienti-sintetico.duckdb"}
    with (mock.patch.object(canarino.tech_observability, "controlla_postgres",
                            side_effect=RuntimeError("guasto sintetico")) as postgres,
          mock.patch.object(canarino.tech_observability, "controlla_manifest",
                            return_value=esito(note=("manifest sintetico ok",))) as manifest,
          mock.patch.object(canarino.tech_observability, "controlla_coerenza",
                            return_value=esito(allarmi=("fallback sintetico",))) as coerenza):
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_technographics(env)
    check("technographics isola gli errori dei suoi adapter",
          postgres.call_count == 1 and manifest.call_count == 1 and coerenza.call_count == 1)
    check("technographics propaga allarmi e note",
          len(canarino.ALLARMI) == 2 and "fallback sintetico" in canarino.ALLARMI
          and canarino.NOTE == ["manifest sintetico ok"])
    check("technographics passa i percorsi senza aprire risorse nel test",
          manifest.call_args.args == ("/tmp/export-sintetico",)
          and coerenza.call_args.kwargs["duckdb_path"] == "/tmp/clienti-sintetico.duckdb")


def prova_campione() -> None:
    adesso = datetime(2026, 10, 25, 9, 0, tzinfo=UTC)
    testo = json.dumps({"id": "sintetico", "description": "prima\u2028seconda"},
                       ensure_ascii=False) + "\n"
    risposta = RispostaFinta(
        content=gzip.compress(testo.encode("utf-8")),
        headers={"Last-Modified": format_datetime(adesso)})
    with mock.patch.object(canarino.httpx, "get", return_value=risposta):
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_campione(adesso)
    check("campione JSONL con U+2028 nel testo",
          not canarino.ALLARMI and len(canarino.NOTE) == 2)

    rotta = RispostaFinta(content=b"non gzip",
                          headers={"Last-Modified": format_datetime(adesso)})
    with mock.patch.object(canarino.httpx, "get", return_value=rotta):
        canarino.ALLARMI.clear()
        canarino.check_campione(adesso)
    check("campione gzip rotto resta un allarme", len(canarino.ALLARMI) == 2)


def prova_scrittore() -> None:
    risposte = RispostaFinta({"choices": [{"message": {"content": '{"ok": true}'}}]})
    with (mock.patch.object(canarino, "env_di", return_value={"SCRITTORE_URL": "http://scrittore.test"}),
          mock.patch.object(canarino.httpx, "get", return_value=RispostaFinta({"status": "ok"})),
          mock.patch.object(canarino.httpx, "post", return_value=risposte) as post):
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_scrittore()
    check("scrittore sano non allarma", not canarino.ALLARMI and "inferenza ok" in canarino.NOTE[-1])
    check("scrittore usa la chat completions", post.call_args.args[0] == "http://scrittore.test/chat/completions")
    check("scrittore disabilita il pensiero", post.call_args.kwargs["json"]["chat_template_kwargs"]["enable_thinking"] is False)

    with (mock.patch.object(canarino, "env_di", return_value={"SCRITTORE_URL": "http://scrittore.test"}),
          mock.patch.object(canarino.httpx, "get", side_effect=RuntimeError("irraggiungibile"))):
        canarino.ALLARMI.clear()
        canarino.check_scrittore()
    check("scrittore irraggiungibile allarma", len(canarino.ALLARMI) == 1)

    with mock.patch.object(canarino, "env_di", return_value={}):
        canarino.ALLARMI.clear()
        canarino.check_scrittore()
    check("scrittore non configurato non e' un guasto", not canarino.ALLARMI)


def prova_log_errori() -> None:
    adesso = datetime(2026, 10, 26, 12, tzinfo=UTC)
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "digest.log"
        avvisi = ("2026-10-26T07:10:01+00:00 === digest ===\n" +
                  "\n".join([("WARNING scrittore-locale: errore di rete "
                               "(tentativo 4): [Errno 111] Connection refused")] * 25))
        p.write_text(avvisi)
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_log_errori(adesso, [str(p)])
        check("retry di rete non diventano errori gravi", not canarino.ALLARMI)
        check("retry di rete restano visibili come note",
              any("25 avvisi di rete" in riga for riga in canarino.NOTE))

        p.write_text(avvisi + "\n" + "\n".join(["ERROR digest fallito"] * 21))
        canarino.ALLARMI.clear()
        canarino.check_log_errori(adesso, [str(p)])
        check("gli ERROR veri superano la soglia",
              len(canarino.ALLARMI) == 1 and "21 errori" in canarino.ALLARMI[0])

        p.write_text("2026-10-26T08:00:00+00:00 INFO HTTP Request: GET "
                     "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4477714013 "
                     '"HTTP/1.1 200 OK"\n')
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_log_errori(adesso, [str(p)])
        check("un id che contiene 401 non e' un errore HTTP", not canarino.ALLARMI)

        p.write_text("2026-10-26T08:01:00+00:00 INFO HTTP Request: GET "
                     "https://data.fantastic.jobs/v1/expired-ats "
                     '"HTTP/1.1 401 Unauthorized"\n'
                     "2026-10-26T08:01:00+00:00 ERROR fantastic: scadute (401)\n"
                     '  "status": 401,\n')
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_log_errori(adesso, [str(p)])
        check("un 401 del provider allarma subito",
              len(canarino.ALLARMI) == 1 and "autenticazione provider" in canarino.ALLARMI[0])
        check("il dettaglio JSON non viene contato come un altro errore",
              any("2 errori in 24 ore" in riga for riga in canarino.NOTE))

        p.write_text("ERROR senza data\n")
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_log_errori(adesso, [str(p)])
        check("errore senza data resta segnalato ma fuori finestra",
              not canarino.ALLARMI and any("senza data" in riga for riga in canarino.NOTE))


def prova_replica() -> None:
    env = {"ATS_DATABASE_URL": "postgresql://ats-sintetico",
           "NIVULT_REPLICA_ATTESA": "1"}
    connessione = mock.MagicMock()
    connessione.__enter__.return_value = connessione
    cursore = mock.MagicMock()
    cursore.__enter__.return_value = cursore
    connessione.cursor.return_value = cursore
    adesso = datetime(2026, 12, 10, 8, 35, tzinfo=UTC)
    with tempfile.TemporaryDirectory() as tmp:
        marcatore = Path(tmp) / "replica-segnalata"
        with (mock.patch.object(canarino, "SEGNALAZIONE_REPLICA", marcatore),
              mock.patch.object(canarino.psycopg, "connect",
                                return_value=connessione) as connette):
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_replica({})
            check("replica disarmata: nota informativa e nessuna query al DB",
                  not canarino.ALLARMI and connette.call_count == 0
                  and any("NIVULT_REPLICA_ATTESA" in n for n in canarino.NOTE))

            cursore.fetchone.return_value = (0,)
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_replica(env, adesso)
            check("replica attesa ma assente: allarme",
                  len(canarino.ALLARMI) == 1
                  and "pg_stat_replication" in canarino.ALLARMI[0])

            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_replica(env, adesso)
            check("replica assente: una sola segnalazione al giorno",
                  not canarino.ALLARMI
                  and any("gia' segnalata oggi" in n for n in canarino.NOTE))

            domani = adesso + timedelta(days=1)
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_replica(env, domani)
            check("replica assente: il giorno dopo segnala di nuovo",
                  len(canarino.ALLARMI) == 1)

            cursore.fetchone.return_value = (2,)
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_replica(env, domani)
            check("replica tornata: nota e marcatore azzerato",
                  not canarino.ALLARMI and not marcatore.exists()
                  and any("walsender" in n for n in canarino.NOTE))


def prova_backup_26h() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        stato = Path(tmp) / "backup-state"
        with mock.patch.object(canarino, "STATO_BACKUP", stato):
            adesso = datetime.now(UTC)
            stato.write_text(
                f"ok\t{adesso - timedelta(hours=6)}\t80 byte\t1 s\tsha256 x\n")
            canarino.ALLARMI.clear()
            canarino.check_backup()
            check("backup ok di 6 ore fa: silenzio", not canarino.ALLARMI)

            stato.write_text(
                f"ok\t{adesso - timedelta(hours=27)}\t80 byte\t1 s\tsha256 x\n")
            canarino.ALLARMI.clear()
            canarino.check_backup()
            check("backup piu' vecchio di 26 ore: allarme",
                  len(canarino.ALLARMI) == 1
                  and "backup non fresco" in canarino.ALLARMI[0])

            stato.write_text(f"failed\t{adesso}\tmotivo sintetico\n")
            canarino.ALLARMI.clear()
            canarino.check_backup()
            check("backup fallito: allarme", len(canarino.ALLARMI) == 1)

            stato.unlink()
            canarino.ALLARMI.clear()
            canarino.check_backup()
            check("backup-state mancante: allarme", len(canarino.ALLARMI) == 1)


def prova_riavvio() -> None:
    adesso = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
    with tempfile.TemporaryDirectory() as tmp:
        flag = Path(tmp) / "reboot-required"
        pkgs = Path(tmp) / "reboot-required.pkgs"
        with mock.patch.object(canarino, "REBOOT_REQUIRED", flag):
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_riavvio(adesso)
            check("nessun riavvio in attesa: silenzio",
                  not canarino.ALLARMI and not canarino.NOTE)

            flag.write_text("*** System restart required ***\n")
            os.utime(flag, (adesso.timestamp() - 3600, adesso.timestamp() - 3600))
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_riavvio(adesso)
            check("riavvio in attesa da 1h: nota, nessun allarme",
                  not canarino.ALLARMI and any("da 1h" in n for n in canarino.NOTE))

            os.utime(flag, (adesso.timestamp() - 25 * 3600, adesso.timestamp() - 25 * 3600))
            pkgs.write_text("linux-image-6.8.0-156-generic\nlibc6\n\n")
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_riavvio(adesso)
            check("riavvio in attesa da 25h: allarme con elenco pacchetti",
                  len(canarino.ALLARMI) == 1 and "da 25h" in canarino.ALLARMI[0]
                  and "linux-image-6.8.0-156-generic, libc6" in canarino.ALLARMI[0])

            pkgs.unlink()
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_riavvio(adesso)
            check("riavvio in attesa senza .pkgs: allarme comunque",
                  len(canarino.ALLARMI) == 1 and "non leggibile" in canarino.ALLARMI[0])

            pkgs.write_text("".join(f"pkg-{i}\n" for i in range(18)))
            canarino.ALLARMI.clear()
            canarino.check_riavvio(adesso)
            check("riavvio in attesa con molti pacchetti: elenco limitato",
                  len(canarino.ALLARMI) == 1 and "(+3 altri)" in canarino.ALLARMI[0])


def prova_backup_interrotto() -> None:
    """11/12/2026: TERM/INT o uscita anomala devono lasciare failed, non l'ok vecchio."""
    script = (ROOT / "deploy" / "backup-primario.sh").read_text()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "backups").mkdir()
        (base / "bin").mkdir()
        (base / "backup.env").write_text(
            "BACKUP_REMOTE_HOST=box.test\nBACKUP_REMOTE_USER=utente\n")
        (base / "backup-recipient.pem").write_text("certificato finto\n")
        stato = base / "backup-state"
        stato.write_text("ok\t2026-12-10T04:52:24+00:00\t80 byte\t1 s\tsha256 vecchio\n")

        stubs = {
            "flock": "#!/usr/bin/env bash\nexit 0\n",
            "docker": ('#!/usr/bin/env bash\nif [[ "$*" == *psql* ]]; then\n'
                       '  echo 34359738368\n  exit 0\nfi\nsleep 60\n'),
            "ssh": ('#!/usr/bin/env bash\necho "Filesystem 1B-blocks Used Available Mounted"\n'
                    'echo "box 999999999999 0 999999999999 /home"\n'),
            "openssl": ('#!/usr/bin/env bash\nwhile [ $# -gt 0 ]; do\n'
                        '  case "$1" in -keyout|-out) touch "$2"; shift 2;; *) shift;; esac\n'
                        'done\n'),
            "rclone": ('#!/usr/bin/env bash\ncase "$1" in\n'
                       '  copyto|deletefile) exit 0;;\n  rcat) sleep 60;;\nesac\n'),
        }
        for nome, corpo in stubs.items():
            p = base / "bin" / nome
            p.write_text(corpo)
            p.chmod(0o755)

        locale = base / "backup-primario.sh"
        locale.write_text(script.replace("BASE=/opt/nivult", f'BASE="{base}"')
                          .replace("/var/run/nivult-backup-primario.lock",
                                   f"{base}/backup.lock"))
        env = dict(os.environ, PATH=f"{base / 'bin'}{os.pathsep}{os.environ['PATH']}")

        proc = subprocess.Popen(["bash", str(locale)], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, start_new_session=True)
        time.sleep(0.8)
        os.killpg(proc.pid, signal.SIGTERM)
        out, _ = proc.communicate(timeout=10)
        righe = stato.read_text().strip().split("\t")
        check("backup ucciso da SIGTERM scrive failed interrotto (TERM)",
              proc.returncode != 0 and righe[0] == "failed" and "interrotto (TERM)" in righe[2])
        check("backup interrotto non lascia file .tmp di stato",
              not list(base.glob("backup-state.tmp.*")) and "interrotto (TERM)" in out)

        stato.write_text("ok\t2026-12-10T04:52:24+00:00\t80 byte\t1 s\tsha256 vecchio\n")
        (base / "bin" / "chmod").write_text("#!/usr/bin/env bash\nexit 1\n")
        (base / "bin" / "chmod").chmod(0o755)
        anomalo = subprocess.run(["bash", str(locale)], check=False, env=env,
                                 capture_output=True, text=True, timeout=10)
        righe = stato.read_text().strip().split("\t")
        check("backup con uscita anomala (set -e) scrive failed interrotto",
              anomalo.returncode != 0 and righe[0] == "failed"
              and "uscita anomala" in righe[2])
        (base / "bin" / "chmod").unlink()

        stato.write_text("ok\t2026-12-10T04:52:24+00:00\t80 byte\t1 s\tsha256 vecchio\n")
        (base / "bin" / "flock").write_text("#!/usr/bin/env bash\nexit 1\n")
        occupato = subprocess.run(["bash", str(locale)], check=False, env=env,
                                  capture_output=True, text=True, timeout=10)
        check("backup saltato per lock occupato non tocca backup-state",
              occupato.returncode == 0 and stato.read_text().startswith("ok\t2026-12-10"))


def prova_n5() -> None:
    adesso = datetime(2026, 12, 10, 8, 35, tzinfo=UTC)
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "nivult-archivio.log"
        with mock.patch.object(canarino, "LOG_ARCHIVIO_N5", log):
            log.write_text(
                "2026-12-09T15:30:32+00:00 N5 non raggiungibile: non tocco niente\n"
                "2026-12-09T15:35:38+00:00 fine: disco libero 108G -> 120G\n")
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_n5(adesso)
            check("archiviazione N5 riuscita il giorno prima: nota, silenzio",
                  not canarino.ALLARMI
                  and any("ultimo successo 16h fa" in n for n in canarino.NOTE))

            log.write_text(
                "2026-12-08T15:35:38+00:00 fine: disco libero 108G -> 120G\n"
                "2026-12-09T15:30:32+00:00 N5 non raggiungibile: non tocco niente\n")
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_n5(adesso)
            check("N5 senza successi da oltre 36 ore: allarme",
                  len(canarino.ALLARMI) == 1
                  and "ferma da 40h" in canarino.ALLARMI[0])

            log.write_text(
                "2026-12-09T10:35:00+00:00 fine: disco libero 108G -> 120G\n"
                "2026-12-10T04:30:01+00:00 N5 non raggiungibile: non tocco niente\n")
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_n5(adesso)
            check("N5 visto 22 ore fa, rifiuto recente: nessun allarme",
                  not canarino.ALLARMI)

            log.write_text(
                "2026-12-08T10:30:01+00:00 N5 non raggiungibile: non tocco niente\n")
            canarino.ALLARMI.clear()
            canarino.NOTE.clear()
            canarino.check_n5(adesso)
            check("log senza alcun successo: allarme dai rifiuti",
                  len(canarino.ALLARMI) == 1
                  and "solo «N5 non raggiungibile»" in canarino.ALLARMI[0])


def prova_digest_override() -> None:
    cursore = mock.MagicMock()
    cursore.__enter__.return_value = cursore
    cursore.fetchone.side_effect = [(0,), (0, 0), (1,), (0,), (0, 0), (0,)]
    connessione = mock.MagicMock()
    connessione.__enter__.return_value = connessione
    connessione.cursor.return_value = cursore
    with mock.patch.object(canarino.psycopg, "connect", return_value=connessione):
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_digest({"DATABASE_URL": "nivult-sintetico"},
                              {"DATABASE_URL": "mavult-sintetico"})
    query_dovuti = cursore.execute.call_args_list[2]
    sql = query_dovuti.args[0]
    check("canarino considera anche le scadenze degli override",
          "user_clusters" in sql and "EXISTS" in sql
          and len(query_dovuti.args[1]) == 2)
    check("canarino filtra pause e cluster inattivi per override ed ereditate",
          all(clausola in sql for clausola in (
              "NOT uc_o.is_paused", "c_o.status = 'active'",
              "uc_o.frequency IS NOT NULL", "NOT uc_e.is_paused",
              "c_e.status = 'active'", "uc_e.frequency IS NULL")))
    check("un override attivo dovuto senza consegne fa scattare l'allarme",
          any("digest nivult: 1 utenti dovuti" in testo
              for testo in canarino.ALLARMI))


def prova_digest_nessun_falso_dovuto() -> None:
    cursore = mock.MagicMock()
    cursore.__enter__.return_value = cursore
    cursore.fetchone.side_effect = [(0,), (0, 0), (0,), (0,), (0, 0), (0,)]
    connessione = mock.MagicMock()
    connessione.__enter__.return_value = connessione
    connessione.cursor.return_value = cursore
    with mock.patch.object(canarino.psycopg, "connect", return_value=connessione):
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_digest({"DATABASE_URL": "nivult-sintetico"},
                              {"DATABASE_URL": "mavult-sintetico"})
    check("pause, cluster inattivi e globale senza ereditate non danno falsi dovuti",
          not any("utenti dovuti" in testo for testo in canarino.ALLARMI))
    check("senza ricerche attive dovute il canarino resta informativo, non allarmato",
          all("0 consegnati in 30 ore" in testo for testo in canarino.NOTE))


def prova_digest_budget_esaurito() -> None:
    cursore = mock.MagicMock()
    cursore.__enter__.return_value = cursore
    cursore.fetchone.side_effect = [(0,), (2, 3), (1,), (0,), (0, 0), (0,)]
    connessione = mock.MagicMock()
    connessione.__enter__.return_value = connessione
    connessione.cursor.return_value = cursore
    with mock.patch.object(canarino.psycopg, "connect", return_value=connessione):
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_digest({"DATABASE_URL": "nivult-sintetico"},
                              {"DATABASE_URL": "mavult-sintetico"})
    check("budget esaurito non trasforma un utente dovuto in incidente",
          not any("utenti dovuti" in testo for testo in canarino.ALLARMI))
    check("budget esaurito resta visibile come nota",
          any("3 non valutati per budget" in testo for testo in canarino.NOTE))


def prova_ruoli() -> None:
    env = {"POSTGRES_PASSWORD": "throwaway",
           "DATABASE_URL": "postgresql://nivult_app@127.0.0.1:5432/nivult"}
    tutti = [(r, True) for r in canarino.RUOLI_CON_LOGIN]

    def connessione(righe):
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        cur = mock.MagicMock()
        cur.__enter__.return_value = cur
        cur.fetchall.return_value = righe
        conn.cursor.return_value = cur
        return conn

    with mock.patch.object(canarino.psycopg, "connect",
                           return_value=connessione(tutti)) as connette:
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_ruoli(env)
    check("ruoli tutti con LOGIN: nessun allarme",
          not canarino.ALLARMI and len(canarino.NOTE) == 1)
    check("ruoli: il canarino entra come superutente, non come nivult_app",
          connette.call_args.args[0].startswith("postgresql://nivult:throwaway@"))

    spento = [(r, r != "nivult_app") for r in canarino.RUOLI_CON_LOGIN]
    with mock.patch.object(canarino.psycopg, "connect",
                           return_value=connessione(spento)):
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_ruoli(env)
    check("nivult_app senza LOGIN fa scattare l'allarme",
          len(canarino.ALLARMI) == 1 and "nivult_app senza LOGIN" in canarino.ALLARMI[0])

    mancante = [riga for riga in tutti if riga[0] != "mavult_app"]
    with mock.patch.object(canarino.psycopg, "connect",
                           return_value=connessione(mancante)):
        canarino.ALLARMI.clear()
        canarino.NOTE.clear()
        canarino.check_ruoli(env)
    check("ruolo assente dal cluster fa scattare l'allarme",
          len(canarino.ALLARMI) == 1 and "mavult_app assente" in canarino.ALLARMI[0])


def main() -> int:
    prova_telegram()
    prova_componi_messaggio()
    prova_no_notify()
    prova_fallimento_notifica()
    prova_cron()
    prova_cron_idempotenza()
    prova_technographics()
    prova_campione()
    prova_log_errori()
    prova_scrittore()
    prova_replica()
    prova_backup_26h()
    prova_riavvio()
    prova_backup_interrotto()
    prova_n5()
    prova_digest_override()
    prova_digest_nessun_falso_dovuto()
    prova_digest_budget_esaurito()
    prova_ruoli()
    print(f"\n{len(PASSED)} ok, {len(FAILED)} falliti")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
