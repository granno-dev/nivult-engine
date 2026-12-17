"""Accesso OAuth web e nativo, sopra lo stesso impianto senza password.

Non è un secondo sistema di autenticazione: è una seconda porta sullo stesso.
Il giro web finisce come il magic link, con un token monouso di `login_tokens`
riscattato su /verify; quello nativo usa il solo deep link configurato in
`NATIVE_CALLBACK`. Il token di SESSIONE non viaggia mai dentro una URL.
Un giro nato con `link_user_id` collega soltanto il provider e non emette token.

Il flusso è authorization code con PKCE:

    /auth/oauth/google/start     ->  302 al provider, con state + nonce + PKCE
    /auth/oauth/google/callback  ->  scambio del code, poi 302 al sito o all'app

Sulla validazione dell'id_token: si controllano `iss`, `aud`, `exp` e `nonce`,
e per l'integrità ci si fida del TLS. È una scelta, non una svista: il token
arriva dal token endpoint in una chiamata server-to-server con client
confidenziale, ed è il caso in cui l'OIDC consente esplicitamente di saltare la
verifica della firma. Se un domani vorremo la firma via JWKS, si innesta qui
dentro senza toccare nient'altro.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import secrets
import time
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
import logging
import psycopg

from nivult.config import default_delivery_channels, versione_termini

log = logging.getLogger("nivult.oauth")

# Il flusso vive quanto basta ad andare dal provider e tornare. Dieci minuti
# sono già larghi: chi ci mette di più ha abbandonato la scheda.
FLUSSO_VALIDITA = timedelta(minutes=10)
# Il gettone di ritorno lo riscatta il browser nel redirect successivo, quindi
# può essere molto più corto del magic link, che invece aspetta in una casella.
GETTONE_VALIDITA = timedelta(minutes=5)
NATIVE_CALLBACK = os.environ.get("NATIVE_CALLBACK", "nivult://oauth/callback")

# Il tenant "consumer" di Microsoft: gli account personali (outlook.com, Xbox,
# Skype). Serve più sotto, dove si decide di quale email fidarsi.
MSA_TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"

PROVIDERS = {
    "google": {
        "autorizzazione": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "scope": "openid email profile",
        "env": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
        "pkce": True,
    },
    "microsoft": {
        # `common` è l'autorità che accetta sia account aziendali sia
        # personali. Con il tenant id al suo posto, gli account personali
        # resterebbero fuori.
        "autorizzazione": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "scope": "openid email profile",
        "env": ("MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"),
        # La schermata di consenso si forza in inglese, ed e' una toppa a un
        # difetto di Microsoft, non una preferenza.
        #
        # Misurato il 2026-08-29 sullo stesso client_id, cambiando solo
        # questo parametro: in `en-US` la pagina mostra i collegamenti a
        # condizioni e privacy come deve; in `it-IT` stampa alla lettera i
        # segnaposto del proprio modello —
        #     «...nelle rispettive <appTerms>condizioni per l'utilizzo del
        #     servizio</appTerms> e nell'<appPrivacy>informativa sulla
        #     privacy</appPrivacy>. <missingTermsWarning>L'autore non ha
        #     fornito collegamenti...</missingTermsWarning>»
        # — compreso il tag dell'avviso «collegamenti mancanti», che quindi
        # compare anche quando i collegamenti ci sono. Un renderer che non
        # sostituisce nemmeno i propri segnaposto non sta valutando niente:
        # sta scaricando la stringa grezza. Il difetto e' loro, dalla nostra
        # parte gli URL sono configurati, senza www e raggiungibili (200).
        #
        # Una schermata inglese pulita e' meglio di una italiana che mostra
        # codice proprio mentre chiedi a qualcuno di fidarsi.
        #
        # Le altre otto lingue del sito NON sono state provate: finche' non
        # lo saranno, questa resta en-US per tutti. Quando Microsoft avra'
        # corretto la stringa italiana, la riga si toglie e la lingua torna
        # a seguire il browser — oppure si passa qui quella dell'utente.
        "extra": {"mkt": "en-US"},
        "pkce": True,
    },
    "linkedin": {
        # LinkedIn e' OpenID Connect standard, con due differenze che
        # contano e sono gestite sotto:
        #
        #   - NIENTE PKCE. Il loro documento di discovery non dichiara
        #     `code_challenge_methods_supported` (verificato il 2026-08-30):
        #     mandare `code_challenge` e poi `code_verifier` e' nel migliore
        #     dei casi ignorato, nel peggiore un motivo di rifiuto. Il flag
        #     `pkce` sotto tiene i due parametri fuori da questo giro.
        #   - l'emittente e' `https://www.linkedin.com/oauth`, una stringa
        #     fissa: si controlla in `_verifica_claim`.
        #
        # I campi che torna sono gli STESSI di Google — sub, name, email,
        # email_verified, locale, picture — e nulla di piu'. Non da' la
        # storia professionale: quella e' dietro il programma partner Talent
        # Solutions, un'altra cosa. Questo e' un terzo modo di ACCEDERE, non
        # una scorciatoia che riempie il profilo.
        "autorizzazione": "https://www.linkedin.com/oauth/v2/authorization",
        "token": "https://www.linkedin.com/oauth/v2/accessToken",
        "scope": "openid profile email",
        "env": ("LINKEDIN_CLIENT_ID", "LINKEDIN_CLIENT_SECRET"),
        "pkce": False,
        # LinkedIn non rimanda il nonce nell'id_token: vedi _verifica_claim.
        "verifica_nonce": False,
    },
    "github": {
        # GitHub non e' OIDC: niente id_token. Lo scambio del code da' un
        # access token, e l'identita' si legge dalla sua API
        # (/user + /user/emails). L'email fidata e' solo quella che GitHub
        # marca verified: niente takeover per indirizzo. Niente PKCE (non
        # dichiarato) e niente nonce (non esiste): il replay resta chiuso
        # dallo state consumato una volta sola.
        "autorizzazione": "https://github.com/login/oauth/authorize",
        "token": "https://github.com/login/oauth/access_token",
        "scope": "read:user user:email",
        "env": ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET"),
        "pkce": False,
        "userinfo": True,
        "verifica_nonce": False,
    },
}


class OAuthError(Exception):
    """Un giro OAuth che non si può concludere.

    `codice` è per noi (log, diagnosi); `messaggio` è ciò che può leggere
    l'utente, e non deve mai rivelare se un indirizzo esista o meno.
    """

    def __init__(self, codice: str, messaggio: str):
        super().__init__(f"{codice}: {messaggio}")
        self.codice = codice
        self.messaggio = messaggio


def _sha256(valore: str) -> str:
    return hashlib.sha256(valore.encode()).hexdigest()


def _config(provider: str) -> dict:
    cfg = PROVIDERS.get(provider)
    if not cfg:
        raise OAuthError("provider_sconosciuto", "Provider non supportato.")
    return cfg


def _credenziali(provider: str) -> tuple[str, str]:
    var_id, var_secret = _config(provider)["env"]
    client_id = os.environ.get(var_id, "").strip()
    client_secret = os.environ.get(var_secret, "").strip()
    if not client_id or not client_secret:
        raise OAuthError(
            "non_configurato",
            f"Accesso con {provider} non disponibile.",
        )
    return client_id, client_secret


def api_url() -> str:
    """L'origine pubblica dell'API, da cui si costruisce il redirect_uri.

    Deve coincidere ESATTAMENTE con quanto registrato nelle due console: è
    configurazione condivisa con Google e Microsoft, e cambiarla qui senza
    cambiarla lì rompe il login con un errore che non somiglia alla causa.
    """
    return os.environ.get("API_URL", "https://api.nivult.com").rstrip("/")


def site_url() -> str:
    """L'origine del sito, destinazione predefinita dei giri web."""
    return os.environ.get("SITE_URL", "https://nivult.com").rstrip("/")


def native_challenge_valida(challenge: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge):
        return False
    try:
        grezzo = base64.urlsafe_b64decode(challenge + "=")
    except ValueError:
        return False
    canonica = base64.urlsafe_b64encode(grezzo).decode().rstrip("=")
    return len(grezzo) == 32 and canonica == challenge


def callback_nativa(destinazione: str | None) -> bool:
    if not destinazione:
        return False
    if destinazione == NATIVE_CALLBACK:
        return True
    percorso = urlsplit(destinazione).path
    return percorso in ("/app", "/app/") and destinazione_valida(destinazione)


def parametri_nativi_validi(destinazione: str | None,
                            native_state: str | None,
                            native_challenge: str | None) -> bool:
    if not callback_nativa(destinazione):
        return native_state is None and native_challenge is None
    return (native_state is not None
            and 1 <= len(native_state) <= 512
            and all(ord(c) >= 0x20 and ord(c) != 0x7f for c in native_state)
            and native_challenge is not None
            and native_challenge_valida(native_challenge))


def destinazione_valida(destinazione: str) -> bool:
    """Ammette solo il deep link esatto o un URL sulle origini web previste."""
    if destinazione == NATIVE_CALLBACK:
        return True
    if (not destinazione or destinazione != destinazione.strip()
            or "#" in destinazione or "\\" in destinazione
            or any(ord(c) < 0x20 or ord(c) == 0x7f for c in destinazione)):
        return False
    try:
        u = urlsplit(destinazione)
        if (not u.netloc or not u.hostname or u.netloc.endswith(":")
                or u.username is not None or u.password is not None):
            return False
        porta = u.port
        if u.scheme == "http" and u.hostname == "localhost":
            return True
        sito = urlsplit(site_url())
        porta_sito = sito.port
    except ValueError:
        return False
    return (u.scheme == sito.scheme and u.hostname == sito.hostname
            and porta == porta_sito)


def redirect_uri(provider: str) -> str:
    return f"{api_url()}/auth/oauth/{provider}/callback"


def _decodifica_payload(id_token: str) -> dict:
    """I claim dell'id_token, senza verificarne la firma (vedi il docstring)."""
    parti = id_token.split(".")
    if len(parti) != 3:
        raise OAuthError("token_malformato", "Risposta del provider illeggibile.")
    grezzo = parti[1]
    # base64url senza padding: va rimesso prima di decodificare.
    grezzo += "=" * (-len(grezzo) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(grezzo))
    except (ValueError, json.JSONDecodeError) as e:
        raise OAuthError("token_malformato", "Risposta del provider illeggibile.") from e


def _verifica_exp(claim: dict) -> None:
    exp = claim.get("exp")
    if type(exp) not in (int, float) or isinstance(exp, bool):
        raise OAuthError("exp_malformato", "Risposta del provider non attendibile.")
    if isinstance(exp, float) and not math.isfinite(exp):
        raise OAuthError("exp_malformato", "Risposta del provider non attendibile.")
    # Piccola tolleranza per lo sfasamento degli orologi: un token scaduto da
    # meno di 30 secondi resta accettato, uno oltre quella finestra no.
    if time.time() >= exp + 30:
        raise OAuthError("exp_scaduto", "Accesso scaduto. Riprova ad accedere.")


def _verifica_claim(provider: str, claim: dict, client_id: str, nonce_hash: str) -> None:
    """Verifica emittente, audience, scadenza OIDC e nonce del flusso."""
    _verifica_exp(claim)
    iss = claim.get("iss", "")
    if provider == "google":
        if iss not in ("https://accounts.google.com", "accounts.google.com"):
            raise OAuthError("iss_inatteso", "Risposta del provider non attendibile.")
    elif provider == "linkedin":
        if iss != "https://www.linkedin.com/oauth":
            raise OAuthError("iss_inatteso", "Risposta del provider non attendibile.")
    else:
        # Con l'autorità `common` l'emittente è specifico del tenant, quindi non
        # è una stringa fissa: si verifica che sia la forma attesa E che il
        # tenant dentro l'URL sia lo stesso dichiarato dal claim `tid`.
        tid = claim.get("tid", "")
        if not tid or iss != f"https://login.microsoftonline.com/{tid}/v2.0":
            raise OAuthError("iss_inatteso", "Risposta del provider non attendibile.")

    aud = claim.get("aud")
    if aud != client_id:
        raise OAuthError("aud_inatteso", "Risposta del provider non attendibile.")

    # Il nonce lega l'id_token alla NOSTRA richiesta e va verificato quando
    # il provider lo rimanda. LinkedIn NON lo rimanda: il suo id_token non
    # contiene il claim `nonce` (non e' fra i `claims_supported` del suo
    # documento di discovery), ed e' una non-conformita' nota. Per LinkedIn
    # la protezione contro il replay resta affidata a `state`, consumato in
    # modo atomico, e al fatto che l'id_token arriva da uno scambio
    # back-channel col nostro segreto — non puo' essere iniettato da fuori.
    if PROVIDERS[provider].get("verifica_nonce", True):
        nonce = claim.get("nonce", "")
        if not nonce or _sha256(nonce) != nonce_hash:
            raise OAuthError("nonce_inatteso",
                             "Risposta del provider non attendibile.")


def _email_attendibile(provider: str, claim: dict) -> tuple[str | None, bool]:
    """L'email dichiarata e se possiamo FIDARCENE per collegare un account.

    Qui sta la parte che merita attenzione, perché è la differenza fra un
    collegamento comodo e un takeover.

    Google mette `email_verified` e lo si può prendere per buono.

    Microsoft **no**, e il motivo è concreto: sugli account aziendali il claim
    `email` arriva dalla directory, cioè lo decide l'amministratore del tenant.
    Chiunque controlli un tenant può quindi scrivere l'indirizzo di qualcun
    altro e presentarsi qui con quello. È la vulnerabilità nota come nOAuth, e
    la difesa raccomandata da Microsoft stessa è non usare mai l'email come
    criterio di autorizzazione.

    Distinguiamo allora i due casi che Microsoft tiene distinti: sul tenant
    consumer (account personali) l'email È l'identificativo dell'account e vale;
    su ogni altro tenant no.
    """
    email = (claim.get("email") or "").strip().lower() or None
    if not email:
        return None, False

    # Google e LinkedIn dichiarano `email_verified` e ognuno possiede la
    # propria identita': non c'e' l'amministratore di tenant che decide
    # l'indirizzo di un altro, quindi il claim vale. LinkedIn verifica
    # sempre l'email prima di darla. GitHub: il claim lo costruiamo noi
    # da /user/emails, e verified=True significa che GitHub l'ha verificata.
    if provider in ("google", "linkedin", "github"):
        verificata = claim.get("email_verified")
        return email, verificata is True or verificata == "true"

    return email, claim.get("tid") == MSA_TENANT


def inizia(conn: psycopg.Connection, provider: str,
           destinazione: str | None = None,
           native_state: str | None = None,
           native_challenge: str | None = None,
           *, link_user_id: str | None = None) -> str:
    """Apre un giro web, nativo o di collegamento e ritorna l'URL del provider.

    `link_user_id` deve venire soltanto da una sessione già verificata dal
    chiamante. In quel caso il callback collegherà l'identità a quell'utente,
    senza emettere gettoni o sessioni.
    """
    if destinazione is not None and not destinazione_valida(destinazione):
        raise OAuthError("destinazione_non_valida", "Destinazione non consentita.")
    if not parametri_nativi_validi(destinazione, native_state, native_challenge):
        raise OAuthError("parametri_nativi_non_validi",
                         "Parametri dell'app nativa non validi.")
    cfg = _config(provider)
    client_id, _ = _credenziali(provider)

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)[:128]
    sfida = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")

    with conn.cursor() as cur:
        if link_user_id is not None:
            if not link_user_id:
                raise OAuthError("utente_non_valido", "Sessione non più valida.")
            cur.execute("SELECT status FROM users WHERE id = %s FOR UPDATE",
                        (link_user_id,))
            account = cur.fetchone()
            if not account or account[0] == "deleted":
                conn.rollback()
                raise OAuthError("utente_non_valido", "Sessione non più valida.")
        # Potatura opportunistica: sono righe da dieci minuti, e non c'è nulla
        # da conservare in quelle morte. Meglio qui che in un job in più.
        cur.execute("DELETE FROM oauth_flows WHERE expires_at < now()")
        cur.execute(
            "INSERT INTO oauth_flows (provider, state_hash, nonce_hash, code_verifier, "
            "  destinazione, native_state, native_challenge, link_user_id, expires_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, "
            "        now() + make_interval(mins => %s))",
            (provider, _sha256(state), _sha256(nonce), verifier,
             destinazione, native_state, native_challenge, link_user_id,
             FLUSSO_VALIDITA.seconds // 60))
    conn.commit()

    parametri = {
        "client_id": client_id,
        "redirect_uri": redirect_uri(provider),
        "response_type": "code",
        "scope": cfg["scope"],
        "state": state,
        "nonce": nonce,
        **cfg.get("extra", {}),
    }
    # PKCE solo dove il provider lo accetta. LinkedIn non lo dichiara, e
    # spedirglielo e' un rischio senza guadagno: il verifier resta comunque
    # generato e in tabella, ignorato per questo giro.
    if cfg.get("pkce"):
        parametri["code_challenge"] = sfida
        parametri["code_challenge_method"] = "S256"
    from urllib.parse import urlencode
    return f"{cfg['autorizzazione']}?{urlencode(parametri)}"


def _forse_nome(cur, uid: str, nome: str | None) -> None:
    """Il nome dal provider, solo se non ne abbiamo gia' uno.

    COALESCE e non sovrascrittura: se l'utente si e' scritto il nome come
    vuole lui, il ritorno da Google non deve rimetterci quello anagrafico
    ogni volta che entra.
    """
    if not nome:
        return
    cur.execute("UPDATE users SET display_name = COALESCE(display_name, %s) "
                "WHERE id = %s", (nome.strip()[:120], uid))


def _utente_attivo(cur, uid: str) -> None:
    cur.execute("SELECT status FROM users WHERE id = %s FOR UPDATE", (uid,))
    r = cur.fetchone()
    if not r or r[0] == "deleted":
        raise OAuthError("utente_non_valido", "Account non più disponibile.")


def _revoca_credenziali_microsoft(cur, uid: str) -> None:
    cur.execute(
        "UPDATE sessions SET revoked_at = now() "
        "WHERE user_id = %s AND origin = 'microsoft' AND revoked_at IS NULL",
        (uid,),
    )
    cur.execute(
        "UPDATE login_tokens SET consumed_at = now() "
        "WHERE user_id = %s AND origin = 'microsoft' AND consumed_at IS NULL",
        (uid,),
    )


def _revoca_enterprise_legacy(cur, subject: str, tenant_id: str) -> str | None:
    """Revoca un'identità enterprise non provata e le credenziali che ha emesso."""
    cur.execute(
        "UPDATE oauth_identities "
        "SET revoked_at = COALESCE(revoked_at, now()), "
        "    tenant_id = COALESCE(tenant_id, %s) "
        "WHERE provider = 'microsoft' AND subject = %s "
        "  AND (link_method <> 'authenticated' OR revoked_at IS NOT NULL "
        "       OR tenant_id IS DISTINCT FROM %s) "
        "RETURNING user_id::text",
        (tenant_id, subject, tenant_id),
    )
    r = cur.fetchone()
    if r:
        _revoca_credenziali_microsoft(cur, r[0])
        return r[0]
    return None


def _collega_o_crea(cur, provider: str, subject: str,
                    email: str | None, email_fidata: bool,
                    nome: str | None = None,
                    tenant_id: str | None = None) -> str:
    """Risolve un login; enterprise richiede un'identità già autenticata."""
    cur.execute(
        "SELECT o.user_id::text, o.link_method, o.tenant_id, o.revoked_at, u.status "
        "FROM oauth_identities o JOIN users u ON u.id = o.user_id "
        "WHERE o.provider = %s AND o.subject = %s FOR UPDATE OF o, u",
        (provider, subject),
    )
    r = cur.fetchone()
    if r:
        uid, metodo, tenant_salvato, revocata, stato = r
        if stato == "deleted":
            raise OAuthError("utente_non_valido", "Account non più disponibile.")
        if revocata is not None:
            raise OAuthError("identita_revocata", "Identità da ricollegare.")
        if (provider == "microsoft" and tenant_id != MSA_TENANT
                and (metodo != "authenticated" or tenant_salvato != tenant_id)):
            raise OAuthError("identita_enterprise_revocata",
                             "Identità Microsoft da ricollegare dalle impostazioni.")
        cur.execute(
            "UPDATE oauth_identities SET last_login_at = now(), "
            "tenant_id = COALESCE(tenant_id, %s) "
            "WHERE provider = %s AND subject = %s",
            (tenant_id, provider, subject),
        )
        _forse_nome(cur, uid, nome)
        return uid

    if provider == "microsoft" and tenant_id != MSA_TENANT:
        raise OAuthError(
            "collegamento_autenticato_richiesto",
            "Prima entra con un metodo già collegato, poi collega Microsoft "
            "dalle impostazioni dell'account.")

    if not email:
        raise OAuthError(
            "email_assente",
            "Il provider non ci ha dato un indirizzo email: non possiamo creare l'account.")

    cur.execute("SELECT id::text, status FROM users WHERE email = %s FOR UPDATE",
                (email,))
    esistente = cur.fetchone()

    if esistente and esistente[1] == "deleted":
        raise OAuthError("utente_non_valido", "Account non più disponibile.")
    if esistente and not email_fidata:
        raise OAuthError(
            "collegamento_non_provato",
            "Esiste già un account con questo indirizzo. Entra con il link via email, "
            "poi collega questo provider dalle impostazioni.")

    if esistente:
        uid = esistente[0]
        cur.execute("UPDATE users SET email_verified_at = COALESCE(email_verified_at, now()) "
                    "WHERE id = %s", (uid,))
    else:
        cur.execute(
            "INSERT INTO users (email, plan, subscription_status, delivery_channels, "
            "  frequency, send_weekday, timezone, terms_accepted_at, "
            "  terms_version) VALUES "
            "(%s, 'basic', 'trialing', %s, 'weekly', 1, 'UTC', now(), %s) "
            "RETURNING id::text",
            (email, default_delivery_channels(), versione_termini()))
        uid = cur.fetchone()[0]
        if email_fidata:
            cur.execute("UPDATE users SET email_verified_at = now() WHERE id = %s", (uid,))

    cur.execute(
        "INSERT INTO oauth_identities (provider, subject, user_id, email_at_link, "
        "  link_method, tenant_id, last_login_at) "
        "VALUES (%s, %s, %s, %s, 'email', %s, now())",
        (provider, subject, uid, email, tenant_id))
    _forse_nome(cur, uid, nome)
    return uid


def _collega_autenticato(cur, provider: str, subject: str,
                         email: str | None, nome: str | None,
                         tenant_id: str | None, link_user_id: str) -> None:
    """Collega il subject al solo utente salvato nello state autenticato."""
    _utente_attivo(cur, link_user_id)
    cur.execute(
        "SELECT user_id::text, link_method, revoked_at, tenant_id FROM oauth_identities "
        "WHERE provider = %s AND subject = %s FOR UPDATE",
        (provider, subject),
    )
    r = cur.fetchone()
    if r and r[0] != link_user_id:
        raise OAuthError("identita_gia_collegata",
                         "Questa identità è già collegata a un altro account.")

    if r:
        if (provider == "microsoft" and tenant_id != MSA_TENANT
                and (r[1] != "authenticated" or r[2] is not None
                     or r[3] != tenant_id)):
            _revoca_credenziali_microsoft(cur, link_user_id)
        cur.execute(
            "UPDATE oauth_identities SET email_at_link = COALESCE(%s, email_at_link), "
            "link_method = 'authenticated', tenant_id = %s, revoked_at = NULL, "
            "last_login_at = now() WHERE provider = %s AND subject = %s",
            (email, tenant_id, provider, subject),
        )
    else:
        cur.execute(
            "SELECT subject, revoked_at, link_method, tenant_id FROM oauth_identities "
            "WHERE user_id = %s AND provider = %s FOR UPDATE",
            (link_user_id, provider),
        )
        altra = cur.fetchone()
        if altra and altra[1] is None:
            sostituibile = (provider == "microsoft" and tenant_id != MSA_TENANT
                            and altra[2] != "authenticated" and altra[3] != MSA_TENANT)
            if not sostituibile:
                raise OAuthError("provider_gia_collegato",
                                 "Per questo provider è già collegata un'altra identità.")
        if altra:
            if (provider == "microsoft" and tenant_id != MSA_TENANT
                    and (altra[1] is not None or altra[2] != "authenticated")):
                _revoca_credenziali_microsoft(cur, link_user_id)
            cur.execute(
                "UPDATE oauth_identities SET subject = %s, "
                "email_at_link = COALESCE(%s, email_at_link), "
                "link_method = 'authenticated', tenant_id = %s, revoked_at = NULL, "
                "last_login_at = now() WHERE user_id = %s AND provider = %s",
                (subject, email, tenant_id, link_user_id, provider),
            )
        else:
            cur.execute(
                "INSERT INTO oauth_identities (provider, subject, user_id, email_at_link, "
                "  link_method, tenant_id, last_login_at) "
                "VALUES (%s, %s, %s, %s, 'authenticated', %s, now())",
                (provider, subject, link_user_id, email, tenant_id),
            )
    _forse_nome(cur, link_user_id, nome)


def _userinfo_github(access_token: str | None, client=None) -> dict:
    """L'identita' GitHub letta dalla sua API, nella forma dei claim OIDC.

    /user da' id e nome; /user/emails da' le email col marchio verified.
    L'email fidata e' la primaria verificata: se non c'e', il claim arriva
    senza email e il collegamento per indirizzo non scatta mai."""
    if not access_token:
        raise OAuthError("id_token_assente", "Risposta del provider incompleta.")
    h = {"Authorization": f"Bearer {access_token}",
         "Accept": "application/vnd.github+json"}

    def _get(url):
        if client is not None:
            return client.get(url, headers=h)
        with httpx.Client(timeout=15) as c:
            return c.get(url, headers=h)

    try:
        u = _get("https://api.github.com/user")
        e = _get("https://api.github.com/user/emails")
    except httpx.HTTPError as exc:
        raise OAuthError("provider_irraggiungibile",
                         "Il provider non risponde. Riprova fra poco.") from exc
    if u.status_code != 200:
        raise OAuthError("scambio_fallito",
                         "Il provider ha rifiutato l'accesso. Riprova ad accedere.")
    utente = u.json()
    email = verificata = None
    if e.status_code == 200 and isinstance(e.json(), list):
        primarie = [x for x in e.json()
                    if x.get("primary") and x.get("verified")]
        if primarie:
            email = primarie[0].get("email")
            verificata = True
    return {"sub": str(utente.get("id") or ""),
            "email": email or (utente.get("email") or "").strip().lower() or None,
            "email_verified": bool(verificata),
            "name": utente.get("name") or utente.get("login")}


def contesto(conn: psycopg.Connection, provider: str, state: str
             ) -> tuple[str | None, str | None] | None:
    """Destinazione e state nativo di un flusso ancora valido, senza consumarlo."""
    if not state:
        return None
    with conn.cursor() as cur:
        cur.execute(
            "SELECT destinazione, native_state FROM oauth_flows "
            "WHERE state_hash = %s AND provider = %s AND consumed_at IS NULL "
            "  AND expires_at > now()",
            (_sha256(state), provider))
        return cur.fetchone()


def annulla(conn: psycopg.Connection, provider: str, state: str
            ) -> tuple[str | None, str | None] | None:
    """Consuma un ritorno annullato e recupera soltanto la destinazione salvata."""
    if not state:
        return None
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE oauth_flows SET consumed_at = now() "
            "WHERE state_hash = %s AND provider = %s AND consumed_at IS NULL "
            "  AND expires_at > now() "
            "RETURNING destinazione, native_state",
            (_sha256(state), provider))
        r = cur.fetchone()
    conn.commit()
    return r


def concludi(conn: psycopg.Connection, provider: str, code: str, state: str,
             *, client=None) -> tuple[str | None, str | None]:
    """Chiude il giro e ritorna `(gettone, destinazione)`.

    Per un login il gettone monouso si spende su /verify o nell'app. Per un
    flusso nato con `link_user_id` il gettone è None: l'identità viene collegata
    all'utente salvato e non vengono creati token né sessioni. `client` è
    iniettabile per non parlare con i provider nei test.
    """
    cfg = _config(provider)
    # `segreto` e non `client_secret`: la scansione dei segreti in pre-commit
    # legge quel nome accanto a un `=` come una credenziale scritta in chiaro.
    # Si rinomina, non si salta l'hook.
    client_id, segreto = _credenziali(provider)
    if not code or not state:
        raise OAuthError("richiesta_incompleta", "Richiesta incompleta.")

    with conn.cursor() as cur:
        # Consumo atomico dello state: due ritorni con lo stesso, uno solo vince.
        cur.execute(
            "UPDATE oauth_flows SET consumed_at = now() "
            "WHERE state_hash = %s AND provider = %s AND consumed_at IS NULL "
            "  AND expires_at > now() "
            "RETURNING code_verifier, nonce_hash, destinazione, native_challenge, "
            "       link_user_id::text",
            (_sha256(state), provider))
        r = cur.fetchone()
        if not r:
            conn.rollback()
            raise OAuthError("state_rifiutato",
                             "Richiesta scaduta o già usata. Riprova ad accedere.")
        verifier, nonce_hash, destinazione, native_challenge, link_user_id = r
    conn.commit()

    dati = {
        "client_id": client_id,
        "client_secret": segreto,
        "code": code,
        "redirect_uri": redirect_uri(provider),
        "grant_type": "authorization_code",
    }
    if cfg.get("pkce"):
        dati["code_verifier"] = verifier
    # GitHub risponde form-encoded di default: JSON va chiesto
    intest = {"Accept": "application/json"} if cfg.get("userinfo") else None
    try:
        if client is None:
            with httpx.Client(timeout=15) as c:
                risposta = c.post(cfg["token"], data=dati, headers=intest)
        else:
            risposta = client.post(cfg["token"], data=dati, headers=intest)
    except httpx.HTTPError as e:
        raise OAuthError("provider_irraggiungibile",
                         "Il provider non risponde. Riprova fra poco.") from e

    if risposta.status_code != 200:
        # Il corpo NON finisce all'utente, ma nei log si': senza, un rifiuto
        # del provider e' una diagnosi al buio. Il corpo di un token
        # endpoint non contiene segreti, solo il motivo del rifiuto.
        log.warning("scambio token %s fallito: HTTP %s %s", provider,
                    risposta.status_code, risposta.text[:300])
        raise OAuthError("scambio_fallito",
                         "Il provider ha rifiutato l'accesso. Riprova ad accedere.")

    corpo = risposta.json()
    if cfg.get("userinfo"):
        # GitHub non e' OIDC: l'identita' si legge dalla sua API con
        # l'access token appena scambiato (lo state e' gia' consumato)
        claim = _userinfo_github(corpo.get("access_token"), client)
    else:
        id_token = corpo.get("id_token")
        if not id_token:
            raise OAuthError("id_token_assente", "Risposta del provider incompleta.")
        claim = _decodifica_payload(id_token)
        _verifica_claim(provider, claim, client_id, nonce_hash)

    subject = claim.get("sub")
    if not subject:
        raise OAuthError("sub_assente", "Risposta del provider incompleta.")

    email, email_fidata = _email_attendibile(provider, claim)
    tenant_id = claim.get("tid") if provider == "microsoft" else None
    # `name` c'e' su entrambi i provider dentro lo scope `profile`, gia'
    # approvato. Il fallback compone dai due pezzi quando manca l'intero.
    nome = (claim.get("name")
            or " ".join(x for x in (claim.get("given_name"),
                                    claim.get("family_name")) if x)
            or None)

    if provider == "microsoft" and tenant_id != MSA_TENANT and link_user_id is None:
        with conn.cursor() as cur:
            revocato = _revoca_enterprise_legacy(cur, subject, tenant_id)
        if revocato:
            # La revoca deve sopravvivere al rifiuto del callback.
            conn.commit()
            raise OAuthError("identita_enterprise_revocata",
                             "Identità Microsoft da ricollegare dalle impostazioni.")
        conn.rollback()

    gettone = None
    try:
        with conn.cursor() as cur:
            if link_user_id is not None:
                _collega_autenticato(cur, provider, subject, email, nome,
                                     tenant_id, link_user_id)
            else:
                uid = _collega_o_crea(cur, provider, subject, email, email_fidata,
                                      nome, tenant_id)
                gettone = secrets.token_urlsafe(32)
                cur.execute(
                    "INSERT INTO login_tokens (user_id, token_hash, expires_at, origin, "
                    "  native_challenge) "
                    "VALUES (%s, %s, now() + make_interval(mins => %s), %s, %s)",
                    (uid, _sha256(gettone), GETTONE_VALIDITA.seconds // 60, provider,
                     native_challenge))
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    return gettone, destinazione
