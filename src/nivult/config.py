"""Configurazione da variabili d'ambiente.

Nessun segreto nel codice. Il file .env viene letto solo se presente e non
sovrascrive mai una variabile già esportata nell'ambiente: sul server comanda
l'ambiente, il .env è una comodità locale.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "migrations"

ENV_VAR = "DATABASE_URL"
MIGRATOR_ENV_VAR = "MIGRATOR_DATABASE_URL"


def load_dotenv(path: Path | None = None) -> None:
    """Carica KEY=VALUE da un file .env, senza sovrascrivere l'ambiente."""
    path = path or REPO_ROOT / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        os.environ.setdefault(key, value)


def database_url() -> str:
    """Connessione dell'applicazione: ruolo nivult_app, solo DML."""
    load_dotenv()
    url = os.environ.get(ENV_VAR)
    if not url:
        raise SystemExit(
            f"{ENV_VAR} non impostata.\n"
            f"  Locale : copia .env.example in .env e compilala\n"
            f"  Server : la stringa di connessione sta in /opt/nivult/.env"
        )
    return url


def migrator_database_url() -> str:
    """Connessione del runner di migrazioni: ruolo nivult_migrator, con DDL.

    Ricade su DATABASE_URL quando non è impostata, perché in sviluppo c'è un
    ruolo solo. In produzione le due sono distinte, ed è il punto: il ruolo che
    l'applicazione usa tutti i giorni non può alterare lo schema.
    """
    load_dotenv()
    return os.environ.get(MIGRATOR_ENV_VAR) or database_url()


def ats_migrator_database_url() -> str:
    """Connessione DDL al solo database ATS, senza fallback al motore."""
    load_dotenv()
    url = os.environ.get("ATS_MIGRATOR_DATABASE_URL") or os.environ.get("ATS_DATABASE_URL")
    if not url:
        raise SystemExit(
            "ATS_MIGRATOR_DATABASE_URL o ATS_DATABASE_URL non impostata; "
            "DATABASE_URL non viene usata per le migrazioni ATS."
        )
    return url


def database_name(url: str | None = None) -> str:
    """Nome del database dalla stringa di connessione.

    Passa da psycopg invece di spezzare l'URL a mano: con le URL a socket
    (postgresql:///nome?host=/tmp) l'ultimo segmento dopo '/' è la directory
    del socket, non il database.
    """
    from psycopg.conninfo import conninfo_to_dict

    return str(conninfo_to_dict(url or database_url()).get("dbname", ""))


def product_name() -> str:
    return os.environ.get("PRODUCT_NAME", "Nivult").strip() or "Nivult"


def site_url() -> str:
    return os.environ.get("SITE_URL", "https://nivult.com").strip().rstrip("/") \
        or "https://nivult.com"


def support_email() -> str:
    return os.environ.get("SUPPORT_EMAIL", "hello@nivult.com").strip() \
        or "hello@nivult.com"


def default_delivery_channels() -> list[str]:
    grezzo = os.environ.get("DEFAULT_DELIVERY_CHANNELS", "email")
    canali = list(dict.fromkeys(
        c.strip().lower() for c in grezzo.split(",") if c.strip()))
    if not canali:
        return ["email"]
    ammessi = {"email", "telegram", "whatsapp", "app"}
    sconosciuti = sorted(set(canali) - ammessi)
    if sconosciuti:
        raise ValueError("DEFAULT_DELIVERY_CHANNELS contiene canali sconosciuti: "
                         + ", ".join(sconosciuti))
    return canali


def b2b_enabled() -> bool:
    valore = os.environ.get("B2B_ENABLED", "1").strip().lower()
    if valore in {"1", "true", "yes", "on"}:
        return True
    if valore in {"0", "false", "no", "off"}:
        return False
    raise ValueError("B2B_ENABLED deve essere 1/0, true/false, yes/no oppure on/off")


def export_dir() -> Path:
    return Path(os.environ.get("EXPORT_DIR", "/opt/nivult/exports").strip()
                or "/opt/nivult/exports")


def safe_dsn(url: str) -> str:
    """DSN con la password oscurata, per i log."""
    if "@" not in url:
        return url
    head, _, tail = url.rpartition("@")
    scheme, sep, creds = head.partition("://")
    if ":" in creds:
        user, _, _ = creds.partition(":")
        creds = f"{user}:***"
    return f"{scheme}{sep}{creds}@{tail}"

# La revisione dei documenti che l'utente accetta creando l'account.
# SI ALZA A MANO quando termini o privacy cambiano nella sostanza, e deve
# coincidere con la data «last updated» di vetrina/terms.html: il test
# scripts/test_versione_termini.py vieta che le due date divergano.
#
# La base giuridica del trattamento del CV e' il contratto, non il
# consenso (art. 6(1)(b)): e' la scelta giusta, perche' senza CV non c'e'
# prodotto. Ma di un contratto bisogna poter mostrare CHE COSA e' stato
# accettato e QUANDO, e cambiare i documenti senza alzare questa stringa
# significa perdere la risposta per tutti gli iscritti precedenti.
#
# Come PRODUCT_NAME/SITE_URL si legge dall'ambiente: il codice e' condiviso
# con Mavult, che ha termini propri e NON deve ereditare la data dei termini
# Nivult. L'istanza Mavult tiene il suo valore attuale esportando
# VERSIONE_TERMINI=2026-08-28 nel proprio ambiente.
def versione_termini() -> str:
    return os.environ.get("VERSIONE_TERMINI", "2026-12-16").strip() or "2026-12-16"
