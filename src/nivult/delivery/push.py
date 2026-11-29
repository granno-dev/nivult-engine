"""Notifiche push native via Expo Push API.

L'app (Mavult, Expo) registra un token per dispositivo con
`POST /me/push/token`; quando il digest giornaliero e' consegnato, il
worker chiama `invia_digest_pronto` e ogni dispositivo riceve l'avviso.

La push e' un AVVISO, non la consegna: il digest e' gia' registrato e parte
soltanto se il canale app e' attivo. Nessun guasto di questo modulo puo'
risalire: ogni errore si annota nel log e basta, e un token che Expo
dichiara morto (`DeviceNotRegistered`) viene cancellato subito — tenerlo
significherebbe pagare una chiamata a giro per un dispositivo che non
rispondera' mai piu'.

Nessuna libreria dedicata: l'API di Expo e' una POST JSON, e httpx e'
gia' una dipendenza del motore.

Configurazione: nessuna. L'endpoint pubblico di Expo non chiede credenziali
per i token ExponentPushToken (l'access token Expo serve solo per le ricevute
di consegna, che qui non si consultano: ci basta il ticket immediato).
"""

from __future__ import annotations

import logging
import re

import httpx

log = logging.getLogger("nivult.delivery.push")

# Come in telegram.py: httpx a INFO stampa ogni URL, e qui il corpo della
# richiesta contiene i token dei dispositivi. Nei log non devono finire.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

EXPO_SEND = "https://exp.host/--/api/v2/push/send"
TIMEOUT = 10.0  # secondi: la push non deve mai tenere fermo il worker
CHUNK_SIZE = 100
TOKEN_EXPO = re.compile(r"^(?:ExponentPushToken|ExpoPushToken)\[[A-Za-z0-9_\-]+\]$")

# Tre lingue, non le nove del sito: l'app nativa parla it/en/es. Il testo
# sta qui e non in delivery/testi.py perche' non e' il digest — e' il
# cartello «il digest e' pronto», e tradurlo nelle nove lingue per un
# prodotto che ne parla tre sarebbe peso morto.
TESTI = {
    "it": ("Il tuo digest è pronto", "{n} ruoli selezionati per te oggi"),
    "en": ("Your digest is ready", "{n} roles picked for you today"),
    "es": ("Tu digest está listo", "{n} roles seleccionados para ti hoy"),
}


def _token_corto(token: str) -> str:
    """Il token NON si logga intero: e' un dato quasi-personale."""
    return token[:12] + "…"


def invia_digest_pronto(conn, user_id: str) -> int:
    """Avvisa i dispositivi dell'utente che il digest e' pronto, in chunk da 100.

    -> il numero di token per cui la richiesta e' partita. Mai un'eccezione:
    il digest e' gia' stato consegnato e registrato quando questa funzione
    viene chiamata, e un suo guasto non deve toccare nulla di tutto cio'.
    """
    inviati = 0
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT locale, status, delivery_channels FROM users "
                        "WHERE id = %s", (user_id,))
            r = cur.fetchone()
            # La pausa dell'account e la scelta del canale valgono anche qui:
            # la push non si fida dei filtri applicati dal chiamante.
            if not r or r[1] != "active" or "app" not in (r[2] or []):
                return 0
            locale = r[0]
            cur.execute("SELECT token, platform FROM user_push_tokens "
                        "WHERE user_id = %s ORDER BY created_at, token", (user_id,))
            dispositivi = [(token, platform) for token, platform in cur.fetchall()
                           if len(token) <= 200 and TOKEN_EXPO.fullmatch(token)]
            if not dispositivi:
                return 0
            # I match del digest appena chiuso: l'ultimo 'sent' dell'utente.
            cur.execute(
                "SELECT count(*) FROM digest_items di "
                "WHERE di.user_id = %s AND di.digest_id = ("
                "  SELECT d.id FROM digests d "
                "  WHERE d.user_id = %s AND d.status = 'sent' "
                "  ORDER BY d.sent_at DESC LIMIT 1)",
                (user_id, user_id))
            n_match = cur.fetchone()[0]

        titolo, corpo = TESTI.get(locale, TESTI["en"])
        for inizio in range(0, len(dispositivi), CHUNK_SIZE):
            chunk = dispositivi[inizio:inizio + CHUNK_SIZE]
            messaggi = [{
                "to": token,
                "title": titolo,
                "body": corpo.format(n=n_match),
                "sound": "default",
                "channelId": "digest",
                "badge": n_match,
                "data": {"schermata": "digest"},
            } for token, _platform in chunk]
            try:
                risposta = httpx.post(
                    EXPO_SEND, json=messaggi, timeout=TIMEOUT,
                    headers={"Accept": "application/json"})
                risposta.raise_for_status()
                inviati += len(chunk)
                # Un ticket per messaggio, nello stesso ordine del chunk. Expo
                # risponde 200 anche coi ticket in errore: il guasto sta dentro.
                tickets = (risposta.json() or {}).get("data") or []
            except Exception as exc:  # noqa: BLE001
                log.warning("push: chunk %d per l'utente %s fallito: %s",
                            inizio // CHUNK_SIZE + 1, user_id, exc)
                continue

            morti = []
            for (token, _platform), ticket in zip(chunk, tickets):
                if (isinstance(ticket, dict) and ticket.get("status") == "error"
                        and (ticket.get("details") or {}).get("error")
                        == "DeviceNotRegistered"):
                    morti.append(token)
            if morti:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM user_push_tokens "
                                "WHERE user_id = %s AND token = ANY(%s)",
                                (user_id, morti))
                conn.commit()
                log.info("push: %d token morti cancellati per l'utente %s "
                         "(es. %s)", len(morti), user_id, _token_corto(morti[0]))
        log.info("push digest pronto: %d dispositivi per l'utente %s",
                 inviati, user_id)
        return inviati
    except Exception as exc:  # noqa: BLE001
        # Mai far fallire il digest per una push: rollback per lasciare la
        # connessione pulita al worker, log, e via.
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        log.warning("push digest per l'utente %s non partita: %s",
                    user_id, exc)
        return inviati
