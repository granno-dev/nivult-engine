"""I dataset da vendere: il magazzino si riempie prima di aprire la porta.

Tre confezioni, nello stile dei venditori di dati (TheirStack, Coresignal)
ma coi nostri argomenti — solo fonti dirette del datore, lingua
dell'annuncio, scadenze oneste, e l'ATS usato da ogni azienda (il
"technographic" che loro vendono caro e noi abbiamo per costruzione):

  attive   — le offerte vive, un JSON per riga, con ciclo di vita
             (first_seen/last_seen), lingua, competenze, salario, testo.
  aziende  — una riga per azienda che assume: ATS usato, dominio, logo,
             dipendenti (dove Wikidata li sa), ritmo di assunzione a 30
             giorni e le tecnologie/competenze più chieste nei SUOI
             annunci — l'aggregato che trasforma offerte in segnali.
  scadute  — lo storico delle chiusure: quando è apparsa, quando è
             sparita. Il tempo-di-riempimento è un dato che pochi hanno.

Lettura keyset a blocchi in autocommit: memoria limitata senza trattenere
lo xmin di autovacuum. File .jsonl.gz datati + link "-ultimo" stabile.
Con NIVULT_EXPORT_WORKERS=N (>1) attive/aziende/scadute leggono in N processi
su intervalli disgiunti della stessa chiave e concatenano i membri gzip in
ordine; default 1 = percorso seriale invariato.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import gzip
import json
import logging
import os
import re
import shutil
import socket
import stat
import tempfile
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass

import psycopg

from nivult.ats.aziende_dettagli import dipendenti
from nivult.ats.aziende_pdl import DATASET as PDL_DATASET
from nivult.ats.company_names import nome_uscita
from nivult.ats.export_fast import merge_indice, stream_fast
from nivult.ats.export_io import PigzWriter, riga_orjson
from nivult.ats.export_parallel import (
    concatena_gzip,
    confini_intervalli,
    esegui_parallelo,
    rimuovi_file,
    somma_contatori,
    workers_da_env,
)
from nivult.ats.export_quality import (
    InvariantError,
    aggiorna_indice,
    carica_indice,
    imposta_indice_now,
    indice_nuovo,
    pubblica_generazione,
    scrivi_indice,
    valida_job_sample,
)
from nivult.ats.fonti_escluse import PIATTAFORME_ESCLUSE_PUBBLICO, escludi_sql
from nivult.ats.fx import valuta_benchmark
from nivult.ats.normalizzazione import (
    categoria_canonica,
    geografia_pubblica,
    normalizza_dominio,
    normalizza_employment,
    normalizza_seniority,
    normalizza_source_type,
    remote_da_localita,
    titolo_pubblico,
)
from nivult.ats.pdl_gate import CancelloPdl
from nivult.ats.qualita_dati import campi_esportati, valuta_updated
from nivult.ats.shadow_export import (
    build_shadow_projection,
)
from nivult.ats.shadow_export import (
    provenienze_terze_parti as _provenienze_terze_parti,
)
from nivult.ats.source_type import COMPANY_SQL, SOURCE_TYPE_SQL, classifica
from nivult.ats.tech_projection import (
    carica_proiezione_sicura,
    filtra_skills,
    filtra_tecnologie,
)
from nivult.ats.testo import pulito

log = logging.getLogger("nivult.ats.esporta")

CARTELLA = os.environ.get("NIVULT_EXPORT_DIR", "/opt/nivult/exports")
LOCK_PATH = os.environ.get("NIVULT_EXPORT_LOCK", "/var/lock/nivult-export.lock")
OWNER_STAGING = "staging-owner.json"
ETA_MIN_ORFANO_S = 24 * 3600
RUN_ID = uuid.uuid4().hex[:12]
RUN_DATE = dt.date.today().isoformat()


class StagingSparitaError(RuntimeError):
    """La staging dell'export e' stata rimossa o sostituita durante la corsa."""


# Attribuzioni delle fonti aperte di terzi, a livello di manifest (non di
# riga): la licenza CC BY 4.0 di PDL richiede nome della fonte, link,
# link alla licenza, indicazione delle modifiche e disclaimer di assenza di
# garanzie; Wikidata e GLEIF sono CC0 (pubblico dominio, nessun obbligo:
# voci informative). UNA sola costante: esporta.py la scrive nel manifest
# degli export, api_clienti la espone nell'endpoint /v1/coverage — niente
# copie testuali. La chiave `_key` e' interna: non entra nel JSON.
ATTRIBUZIONI_TERZE_PARTI: tuple[dict, ...] = (
    {"_key": "pdl",
     "source": "People Data Labs — Free Company Dataset",
     "url": "https://www.peopledatalabs.com/free-company-dataset",
     "license": "CC BY 4.0",
     "license_url": "https://creativecommons.org/licenses/by/4.0/",
     "changes": "filtered, normalized, and combined with other sources",
     "disclaimer": "provided without warranty of any kind, express or implied",
     "dataset": PDL_DATASET},
    {"_key": "wikidata",
     "source": "Wikidata",
     "url": "https://www.wikidata.org/",
     "license": "CC0 1.0",
     "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
     "changes": "filtered, normalized, and combined with other sources",
     "disclaimer": "provided without warranty of any kind, express or implied"},
    {"_key": "gleif",
     "source": "GLEIF — Global Legal Entity Identifier Foundation (LEI data)",
     "url": "https://www.gleif.org/",
     "license": "CC0 1.0",
     "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
     "changes": "filtered, normalized, and combined with other sources",
     "disclaimer": "provided without warranty of any kind, express or implied"},
)


def _chiavi_da_attribuzioni(voci) -> set[str]:
    """Le chiavi interne {'pdl','wikidata','gleif'} da una lista di voci
    gia' visibili di third_party_attributions (match sul nome della fonte)."""
    per_fonte = {voce["source"]: voce["_key"] for voce in ATTRIBUZIONI_TERZE_PARTI}
    return {per_fonte[v["source"]] for v in (voci or []) if v.get("source") in per_fonte}


def _provenienze_manifest(manifest: dict, provenienze_extra) -> None:
    """Ricalcola third_party_attributions unendo le provenienze gia'
    presenti (percorso legacy) con quelle delle righe shadow: la voce PDL
    entra SOLO se un'etichetta di qualche riga dichiara davvero 'pdl'."""
    chiavi = _chiavi_da_attribuzioni(manifest.get("third_party_attributions"))
    manifest["third_party_attributions"] = attribuzioni_visibili(
        chiavi | set(provenienze_extra or set()))


def attribuzioni_visibili(provenienze: set[str]) -> list[dict]:
    """Le voci di ATTRIBUZIONI_TERZE_PARTI per le fonti presenti nell'export:
    la voce PDL entra nel manifest SOLO se l'export contiene campi di
    provenienza PDL (come `size_range_source: 'pdl (free dataset)'`)."""
    return [{k: v for k, v in voce.items() if not k.startswith("_")}
            for voce in ATTRIBUZIONI_TERZE_PARTI if voce["_key"] in provenienze]

_DESCR = "coalesce((SELECT v FROM unnest(ARRAY[raw->>'description', raw->>'content', raw->>'descriptionHtml', raw->>'descriptionPlain', raw->>'externalDescription', raw->>'jobDescription', raw->>'job_description', raw->>'Job_Description', raw->>'body', raw->>'content_html', raw->>'description_html', raw->>'descriptionBody', raw->>'text', raw->'_jobposting'->>'description', raw->>'ShortDescriptionStr']) v WHERE length(v) >= 80 LIMIT 1), '')"

_JOIN_TECNOLOGIE_LEGACY = "      LEFT JOIN tecnologie_v1 t ON t.job_id = j.id\n"
_JOIN_TECNOLOGIE_JT = """      LEFT JOIN LATERAL (
           SELECT array_agg(DISTINCT c.canonical_name ORDER BY c.canonical_name) AS tecnologie
             FROM job_technologies jt
             JOIN technology_catalog c ON c.technology_id = jt.technology_id
            WHERE jt.job_id = j.id AND c.status = 'published') t ON true
"""


@dataclass(frozen=True, slots=True)
class SorgenteTecnologie:
    nome: str
    motivo_fallback: str | None = None
    canonici_pubblicati: frozenset[str] = frozenset()

    @property
    def job_technologies(self) -> bool:
        return self.nome == "job_technologies"


def sorgente_tecnologie(conn) -> SorgenteTecnologie:
    schema = conn.execute("""
        SELECT to_regclass('job_technologies') AS job_technologies,
               to_regclass('technology_catalog') AS technology_catalog
    """).fetchone()
    if isinstance(schema, dict):
        presenti = schema["job_technologies"] and schema["technology_catalog"]
    else:
        presenti = schema[0] and schema[1]
    if not presenti:
        motivo = "schema JT assente: servono job_technologies e technology_catalog"
        log.warning("tecnologie: fallback globale a tecnologie_v1 (%s)", motivo)
        return SorgenteTecnologie("tecnologie_v1", motivo)
    stato = conn.execute("""
        SELECT (SELECT count(*) FROM technology_catalog WHERE status = 'published') AS pubblicate,
               (SELECT count(*) FROM job_technologies) AS collegamenti,
               COALESCE((SELECT array_agg(c.canonical_name ORDER BY c.canonical_name)
                           FROM technology_catalog c WHERE c.status = 'published'), '{}') AS canonici
    """).fetchone()
    if isinstance(stato, dict):
        pubblicate = stato["pubblicate"]
        collegamenti = stato["collegamenti"]
        canonici = stato["canonici"]
    else:
        pubblicate, collegamenti, canonici = stato
    if not pubblicate or not collegamenti:
        motivo = ("technology_catalog senza voci published" if not pubblicate
                  else "job_technologies vuota")
        log.warning("tecnologie: fallback globale a tecnologie_v1 (%s)", motivo)
        return SorgenteTecnologie("tecnologie_v1", motivo)
    return SorgenteTecnologie(
        "job_technologies", canonici_pubblicati=frozenset(canonici or []))


def select_tecnologie(select: str, sorgente: SorgenteTecnologie) -> str:
    join = _JOIN_TECNOLOGIE_JT if sorgente.job_technologies else _JOIN_TECNOLOGIE_LEGACY
    trasformata = select.replace(_JOIN_TECNOLOGIE_LEGACY, join)
    if sorgente.job_technologies and trasformata == select:
        raise RuntimeError("select JT senza join tecnologie sostituibile")
    return trasformata


_ATTIVE_SELECT = f"""
    SELECT j.id, j.title, j.platform_id, j.slug,
           {COMPANY_SQL},
           j.url, j.country, j.city, j.location, j.lang,
           j.seniority, j.remote, j.skills,
           j.salary_min, j.salary_max, j.salary_currency,
           j.posted_at, COALESCE(j.created_at, j.posted_at, j.fetched_at),
           j.fetched_at, {_DESCR}, x.family,
           j.employment_type, j.languages_required,
           j.external_id, j.department, j.orario, j.durata,
           j.salary_period, j.salary_da, j.posted_at_estimated,
           t.tecnologie, sf.sintesi, sf.da,
           d.management_level, d.is_decision_maker,
           d.shift_schedule, d.work_hours, d.is_urgently_hiring,
           d.benefits, d.salary_text, d.valid_through, d.state,
           d.postal_code, d.latitude, d.longitude, d.geo_da,
           d.applicants_count, d.is_easy_apply,
           fo.job_sources, j.content_updated_at,
           {SOURCE_TYPE_SQL} AS source_type, co.site_domain, NULL AS content_hash
      FROM ats_jobs j
      LEFT JOIN ats_companies co
             ON co.platform_id = j.platform_id AND co.slug = j.slug
      LEFT JOIN job_classifications x ON x.job_id = j.id
      LEFT JOIN tecnologie_v1 t ON t.job_id = j.id
      LEFT JOIN sintesi_finali sf ON sf.job_id = j.id
      LEFT JOIN offerte_dettagli d ON d.job_id = j.id
      LEFT JOIN LATERAL (
           SELECT jsonb_agg(jsonb_build_object(
                    'id', k.id, 'ats', k.platform_id,
                    'company_slug', k.slug, 'url', k.url,
                    'posted_at', k.posted_at,
                    'status', CASE WHEN k.expired_at IS NULL
                                   THEN 'active' ELSE 'expired' END)
                    ORDER BY k.posted_at DESC NULLS LAST, k.id) AS job_sources
             FROM ats_jobs k
            WHERE j.duplicate_key IS NOT NULL
              AND k.duplicate_key = j.duplicate_key
              AND k.id <> j.id) fo ON true
"""

_ATTIVE_SELECT_DELTA = _ATTIVE_SELECT.replace(
    "      LEFT JOIN ats_companies co\n",
    "      LEFT JOIN ats_delta_hash h ON h.job_id = j.id\n"
    "      LEFT JOIN ats_companies co\n",
).replace("NULL AS content_hash", "h.content_hash")


def _ultimo_file(cartella: str, prefisso: str) -> str | None:
    candidati = [os.path.join(cartella, nome) for nome in os.listdir(cartella)
                 if nome.startswith(prefisso + "-")
                 and re.search(r"-\d{4}-\d{2}-\d{2}(?:-[0-9a-f]{12})?\.jsonl\.gz$", nome)
                 and (prefisso.endswith("campione") or "-campione-" not in nome)]
    return max(candidati) if candidati else None


def _e_staging(percorso: str) -> bool:
    return os.path.basename(os.path.normpath(percorso)).startswith(".staging-")


def _avvio_processo(pid: int) -> int | None:
    """Starttime (campo 22 di /proc/<pid>/stat, tick dal boot) del processo.

    Distingue un processo vivo da un PID riciclato. None = processo morto;
    -1 = esiste ma starttime non verificabile (in dubbio si tratta da vivo)."""
    if not os.path.isdir("/proc"):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except OSError:
            pass
        return -1
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            dati = f.read()
    except FileNotFoundError:
        return None
    except OSError:
        return -1
    chiusa = dati.rfind(")")
    if chiusa < 0:
        return -1
    campi = dati[chiusa + 2:].split()
    if len(campi) <= 19:
        return -1
    try:
        return int(campi[19])
    except ValueError:
        return -1


def _scrivi_owner_staging(staging: str) -> None:
    owner = {
        "pid": os.getpid(),
        "avvio": _avvio_processo(os.getpid()),
        "host": socket.gethostname(),
        "creato": dt.datetime.now(dt.UTC).isoformat(),
        "run_id": RUN_ID,
    }
    percorso = os.path.join(staging, OWNER_STAGING)
    tmp = percorso + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(owner, f, indent=1)
    os.replace(tmp, percorso)


def _verifica_staging(staging: str) -> None:
    if not os.path.isdir(staging) or not os.path.isfile(
            os.path.join(staging, OWNER_STAGING)):
        raise StagingSparitaError(
            f"esporta: staging sparita o sostituita durante la corsa: {staging} "
            f"(manca {OWNER_STAGING}); interrompo subito senza pubblicare")


def _verifica_parte(part_path: str) -> None:
    if not os.path.isfile(part_path):
        raise StagingSparitaError(
            f"esporta: file di parte sparito durante la scrittura: {part_path}")


def _apri(nome: str, fast: bool = False):
    if _e_staging(CARTELLA):
        _verifica_staging(CARTELLA)
    else:
        os.makedirs(CARTELLA, exist_ok=True)
    oggi = f"{RUN_DATE}-{RUN_ID}"
    percorso = f"{CARTELLA}/{nome}-{oggi}.jsonl.gz"
    try:
        if fast:
            return percorso, PigzWriter(percorso + ".tmp")
        return percorso, gzip.open(
            percorso + ".tmp", "wt", encoding="utf-8", compresslevel=1)
    except FileNotFoundError as exc:
        if _e_staging(CARTELLA):
            raise StagingSparitaError(
                f"esporta: staging sparita prima di aprire {percorso}") from exc
        raise


def _acquisisci_lock() -> int | None:
    fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def _lock_tenuto_da_noi(lock_fd: int | None) -> bool:
    """Prova che lock_fd sia il flock esclusivo vivo sull'inode di LOCK_PATH.

    Un secondo open sullo stesso file e' un open file description distinto:
    se il nostro flock e' ancora attivo, LOCK_EX|LOCK_NB sul secondo fd
    fallisce con BlockingIOError. Se invece riesce, il lock e' libero (o e'
    stato rilasciato/sostituito) e non si cancella nulla."""
    if lock_fd is None:
        return False
    try:
        nostro = os.fstat(lock_fd)
        sul_disco = os.stat(LOCK_PATH)
    except OSError:
        return False
    inode = (nostro.st_dev, nostro.st_ino)
    if (sul_disco.st_dev, sul_disco.st_ino) != inode:
        return False
    try:
        sonda = os.open(LOCK_PATH, os.O_RDWR)
    except OSError:
        return False
    try:
        sonda_stat = os.fstat(sonda)
        if (sonda_stat.st_dev, sonda_stat.st_ino) != inode:
            return False
        try:
            fcntl.flock(sonda, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(sonda, fcntl.LOCK_UN)
        return False
    finally:
        os.close(sonda)


def _staging_da_cancellare(percorso: str, adesso: float) -> tuple[bool, str]:
    """(True, motivo) solo con prova completa di orfano; altrimenti (False, perche')."""
    try:
        st_dir = os.lstat(percorso)
    except OSError as exc:
        return False, f"non leggibile ({exc})"
    if not stat.S_ISDIR(st_dir.st_mode) or stat.S_ISLNK(st_dir.st_mode):
        return False, "non e' una directory reale"
    owner_path = os.path.join(percorso, OWNER_STAGING)
    try:
        with open(owner_path, encoding="utf-8") as f:
            owner = json.load(f)
    except FileNotFoundError:
        return False, f"manca {OWNER_STAGING}: la lascio allo spazzino (>24h)"
    except (OSError, ValueError) as exc:
        return False, f"{OWNER_STAGING} illeggibile ({exc})"
    if not isinstance(owner, dict):
        return False, f"{OWNER_STAGING} non e' un oggetto JSON"
    pid = owner.get("pid")
    avvio = owner.get("avvio")
    host = owner.get("host")
    if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0
            or not isinstance(avvio, int) or isinstance(avvio, bool) or avvio < 0
            or not isinstance(host, str) or not host):
        return False, f"{OWNER_STAGING} incompleto o non valido"
    host_corrente = socket.gethostname()
    if host != host_corrente:
        return False, f"appartiene all'host {host!r} (qui {host_corrente!r})"
    attuale = _avvio_processo(pid)
    if attuale is not None:
        if avvio < 0 or attuale == -1 or attuale == avvio:
            return False, f"processo {pid} ancora vivo"
        motivo_pid = f"pid {pid} riciclato (avvio {attuale} != {avvio})"
    else:
        motivo_pid = f"processo {pid} terminato"
    limite = adesso - ETA_MIN_ORFANO_S

    def _errore_walk(exc: OSError) -> None:
        raise exc

    try:
        for radice, dirs, files in os.walk(percorso, onerror=_errore_walk, followlinks=False):
            for nome in [*dirs, *files]:
                p = os.path.join(radice, nome)
                st = os.lstat(p)
                if st.st_dev != st_dir.st_dev:
                    return False, f"mountpoint diverso dentro staging: {p}"
                if st.st_mtime > limite:
                    return False, f"file giovane (<24h): {os.path.relpath(p, percorso)}"
    except OSError as exc:
        return False, f"scansione incompleta ({exc})"
    if st_dir.st_mtime > limite:
        return False, "staging modificata da meno di 24h"
    return True, f"{motivo_pid}, nessun file modificato da >=24h"


def _pulisce_resti_orfani(lock_fd: int | None = None) -> None:
    # Dopo un kill -9 restano staging, .part-*.gz e .tmp. Si tocca SOLO cio'
    # che dimostra di essere orfano (incidente 17/12/2026: una pulizia basata
    # sul solo lock cancellava una staging viva): lock reale su LOCK_PATH
    # tenuto da noi, owner (pid + avvio processo + host) con processo morto
    # e nessun file dentro modificato da almeno 24h. Staging senza owner:
    # solo riga di log, ci pensa lo spazzino dopo 24h. Mai tmp/part giovani.
    if not _lock_tenuto_da_noi(lock_fd):
        log.info("pulizia resti saltata: lock esclusivo su %s non tenuto da noi", LOCK_PATH)
        return
    if not os.path.isdir(CARTELLA):
        return
    adesso = time.time()
    limite = adesso - ETA_MIN_ORFANO_S
    for nome in sorted(os.listdir(CARTELLA)):
        percorso = os.path.join(CARTELLA, nome)
        if nome.startswith(".staging-"):
            if os.path.islink(percorso) or not os.path.isdir(percorso):
                continue
            cancellabile, motivo = _staging_da_cancellare(percorso, adesso)
            if not cancellabile:
                log.info("staging %s NON rimossa: %s", percorso, motivo)
                continue
            try:
                shutil.rmtree(percorso)
            except OSError as exc:
                log.warning("rimozione staging orfana %s fallita: %s", percorso, exc)
            else:
                log.info("rimossa staging orfana (%s): %s", motivo, percorso)
        elif (".part-" in nome and nome.endswith(".gz")) or nome.endswith(".tmp"):
            try:
                st = os.lstat(percorso)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if st.st_mtime > limite:
                log.info("resto giovane (<24h) NON rimosso: %s", percorso)
                continue
            try:
                os.remove(percorso)
            except OSError as exc:
                log.warning("rimozione resto orfano %s fallita: %s", percorso, exc)
            else:
                log.info("rimosso resto orfano (>=24h): %s", percorso)


_VOLUME_PGDATA = "/mnt/HC_Volume_106941692"


def _stesso_volume(percorso: str, volume: str) -> bool:
    return os.stat(percorso).st_dev == os.stat(volume).st_dev


def _preflight_spazio(workers: int) -> None:
    # 09/10/2026: l'export e' morto a META' per DiskFull — la query
    # principale riversa diversi GB di temporanei in pgdata (volume) e il
    # file finisce in exports. Il preflight misura i dischi PRIMA: se non
    # c'e' spazio si fallisce subito e in chiaro, non dopo ore a meta'
    # file. La sentinella allarma per l'export mancante: il messaggio nel
    # log dice il perche'.
    # 17/12/2026, export parallelo: le parti .part-NNN.gz convivono col
    # .tmp per tutta la concatenazione — il picco e' il DOPPIO del file
    # attive (~12 GB; ~24 GB con piu' worker), non il file solo. Gli export
    # stanno sul filesystem di CARTELLA: oggi e' lo STESSO volume di
    # pgdata, quindi il filesystem vero di CARTELLA viene misurato e, se
    # coincide col volume, i due fabbisogni si SOMMANO sullo stesso disco
    # (10 GB temporanei Postgres + 12/24 GB di file attive).
    necessari_export = 12 if workers <= 1 else 24
    percorso_export = CARTELLA if os.path.isdir(CARTELLA) else "/"
    vol = shutil.disk_usage(_VOLUME_PGDATA).free / 2**30
    exp = shutil.disk_usage(percorso_export).free / 2**30
    if _stesso_volume(percorso_export, _VOLUME_PGDATA):
        necessari_vol = 10 + necessari_export
        vol_ok = vol >= necessari_vol
        exp_ok = True
        misura = (f"{_VOLUME_PGDATA}: pgdata ed export sullo stesso filesystem, "
                  f"{vol:.0f} GB liberi (servono ~{necessari_vol:.0f} = 10 temporanei "
                  f"+ {necessari_export} export)")
    else:
        necessari_vol = 10
        vol_ok = vol >= necessari_vol
        exp_ok = exp >= necessari_export
        misura = (f"volume pgdata {vol:.0f}/{necessari_vol} GB, export su "
                  f"{percorso_export} {exp:.0f}/{necessari_export} GB")
    if not (vol_ok and exp_ok):
        raise SystemExit(
            f"esporta: spazio insufficiente — {misura} con "
            f"{max(workers, 1)} worker. Liberare spazio e rilanciare: "
            f"l'export NON parte a meta'.")


def _chiudi(percorso: str, f, righe: int) -> None:
    f.close()
    _pubblica_file(percorso, righe)


def _pubblica_file(percorso: str, righe: int) -> None:
    if _e_staging(CARTELLA):
        _verifica_staging(CARTELLA)
    try:
        os.replace(percorso + ".tmp", percorso)
        stabile = percorso.rsplit("-", 3)[0] + "-ultimo.jsonl.gz"
        tmp = stabile + ".tmp"
        try:
            os.remove(tmp)
        except OSError:
            pass
        os.symlink(os.path.basename(percorso), tmp)
        os.replace(tmp, stabile)
        dimensione = os.path.getsize(percorso) / 1e6
    except FileNotFoundError as exc:
        if _e_staging(CARTELLA):
            raise StagingSparitaError(
                f"esporta: staging sparita prima di pubblicare {percorso}") from exc
        raise
    log.info("%s: %d righe, %.1f MB", percorso, righe, dimensione)


_SKILL_NO = {"dental", "vision", "medical", "life insurance", "401k", "401(k)", "pto", "benefits",
             "english", "german", "french", "spanish", "italian", "dutch", "portuguese", "chinese", "japanese",
             "swedish", "norwegian", "danish", "finnish", "polish", "russian", "arabic", "georgian",
             "computer science", "bachelor", "master", "phd", "degree", "geography", "history"}
_SKILL_PAR_RX = re.compile(r"\s*\((computer programming|programming language|software|framework|database|tool|technology|methodology)\)\s*$", re.IGNORECASE)


def _skills_pulite(valori, proiezione=None) -> list[str]:
    ripulite = []
    for valore in valori or []:
        if not isinstance(valore, str):
            continue
        testo = _SKILL_PAR_RX.sub("", valore.strip())
        if len(testo) >= 2 and testo.casefold() not in _SKILL_NO:
            ripulite.append(testo)
    return filtra_skills(ripulite, proiezione)


def _riga(**kv) -> str:
    return json.dumps(campi_esportati(kv), ensure_ascii=False, default=str) + "\n"


def _indice_chiave_keyset(description, chiave: str) -> int:
    """Indice della colonna di ripresa keyset per NOME da ``cur.description``:
    prima un alias dedicato ``_chiave``, altrimenti il nome nudo della colonna
    (``ac.id`` -> ``id``). Mai una posizione fissa: aggiungere colonne in coda
    alla SELECT non sposta la chiave. Zero o piu' colonne omonime = errore."""
    nomi = [getattr(col, "name", None) or col[0] for col in description or ()]
    candidati = [i for i, nome in enumerate(nomi) if nome == "_chiave"]
    if not candidati:
        colonna = chiave.rsplit(".", 1)[-1].strip().strip('"')
        candidati = [i for i, nome in enumerate(nomi) if nome == colonna]
    if len(candidati) != 1:
        raise InvariantError(
            f"chiave keyset {chiave!r}: attesa 1 colonna di ripresa, "
            f"trovate {len(candidati)} in {nomi}")
    return candidati[0]


def _blocchi_keyset(conn, select: str, where: str, params=(), *, chiave: str,
                    dimensione: int = 2000, massimo: int | None = None):
    dopo = None
    indice_id = None
    while True:
        limite = min(dimensione, massimo) if massimo is not None else dimensione
        seguito = f" AND {chiave} > %s" if dopo is not None else ""
        valori = (*params, *((dopo,) if dopo is not None else ()), limite)
        with conn.cursor() as cur:
            cur.execute(
                f"{select} {where}{seguito} ORDER BY {chiave} LIMIT %s", valori)
            righe = cur.fetchall()
            if righe and indice_id is None:
                indice_id = _indice_chiave_keyset(cur.description, chiave)
        if not righe:
            break
        yield righe
        if len(righe) < limite or massimo is not None:
            break
        dopo = righe[-1][indice_id]


def _where_attive() -> str:
    return f"""j.expired_at IS NULL
               AND {escludi_sql("j.platform_id")}
               AND NOT EXISTS (SELECT 1 FROM ats_jobs d
                                WHERE d.duplicate_key = j.duplicate_key
                                  AND d.expired_at IS NULL
                                  AND (COALESCE(d.created_at, d.posted_at, d.fetched_at), d.id)
                                      < (COALESCE(j.created_at, j.posted_at, j.fetched_at), j.id))"""


def _copertura_attive_vuota() -> dict[str, int]:
    return {k: 0 for k in ("salary_observed", "salary_estimate",
                           "description", "language", "category",
                           "country", "skills", "employment_type",
                           "seniority", "remote",
                           "technologies", "summary", "benefits",
                           "shift_schedule", "work_hours",
                           "management_level", "valid_through",
                           "state", "geo", "job_sources",
                           "department", "salary_text")}


def _aggiorna_copertura_attiva(copertura: dict, riga: dict,
                               source_type_n: dict[str, int] | None = None) -> None:
    copertura["salary_observed"] += bool(riga["has_salary"])
    copertura["salary_estimate"] += bool(riga.get("salary_is_estimate"))
    copertura["description"] += bool(riga.get("description"))
    copertura["salary_text"] += bool(riga.get("salary_text"))
    if source_type_n is not None:
        st = riga.get("source_type") or "direct"
        source_type_n[st] = source_type_n.get(st, 0) + 1
    for chiave, campo in (("language", "language"), ("category", "category"),
                          ("country", "country"), ("employment_type", "employment_type"),
                          ("seniority", "seniority"), ("remote", "remote"),
                          ("valid_through", "valid_through"), ("state", "state"),
                          ("geo", "geo"), ("department", "department"),
                          ("management_level", "management_level"),
                          ("shift_schedule", "shift_schedule"), ("work_hours", "work_hours")):
        copertura[chiave] += riga.get(campo) is not None
    for chiave, campo in (("skills", "skills"), ("technologies", "technologies"),
                          ("summary", "summary"), ("benefits", "benefits"),
                          ("job_sources", "job_sources")):
        copertura[chiave] += bool(riga.get(campo))


def _vetrina_riga_attiva(riga: dict, soglia_24h: dt.datetime,
                         vet_paesi: set, vet_piattaforme: set) -> int:
    if riga.get("country"):
        vet_paesi.add(riga["country"])
    if riga.get("ats"):
        vet_piattaforme.add(riga["ats"])
    fs = riga.get("first_seen")
    if fs:
        if not isinstance(fs, dt.datetime):
            fs = dt.datetime.combine(fs, dt.time.min, tzinfo=dt.UTC)
        elif fs.tzinfo is None:
            fs = fs.replace(tzinfo=dt.UTC)
        if fs >= soglia_24h:
            return 1
    return 0


def _benchmark(conn) -> dict:
    bench = {}
    with conn.cursor() as cur:
        cur.execute("""SELECT country, currency, family, seniority,
                              p25, p50, p75, n
                         FROM stipendi_benchmark""")
        for r in cur:
            bench[(r[0], r[1], r[2], r[3])] = (r[1], r[4], r[5], r[6], r[7])
    return bench


def _riga_attiva(r, bench: dict, proiezione=None, *,
                 technology_source: str = "tecnologie_v1",
                 precleaned: bool = False) -> dict:
    pulisci = (lambda value: value or "") if precleaned else pulito
    stima = {}
    if r[13] is None and r[14] is None and r[6] and r[20]:
        valuta = valuta_benchmark(r[6], r[15])
        cella = bench.get((r[6], valuta, r[20], r[10] or ""))
        livello = f"{r[6]} x {valuta} x {r[20]} x {r[10]}"
        if not cella:
            cella = bench.get((r[6], valuta, r[20], ""))
            livello = f"{r[6]} x {valuta} x {r[20]}, all seniorities"
        if cella:
            val, p25, p50, p75, camp = cella
            stima = {
                "salary_is_estimate": True,
                "salary_estimate_min": p25,
                "salary_estimate_median": p50,
                "salary_estimate_max": p75,
                "salary_estimate_currency": val,
                "salary_estimate_basis": f"Nivult benchmark: {camp} observed "
                                         f"postings, {livello}"}
    (ext_id, department, orario, durata, sal_period, sal_da,
     posted_est, tecnologie, sintesi, sintesi_da, mgmt,
     decisore, turni, ore, urgente, benefits, sal_testo,
     valid_through, state, cap, lat, lon, geo_da, candidati,
     easy, fonti) = r[23:49]
    luogo = geografia_pubblica(r[8], r[6], state, r[7])
    if lat is None and luogo["latitude"] is not None:
        lat, lon, geo_da = luogo["latitude"], luogo["longitude"], "geonames"
    geo = ({"latitude": lat, "longitude": lon, "source": geo_da}
           if lat is not None else None)
    tecnologie_export = (list(tecnologie or []) if technology_source == "job_technologies"
                         else filtra_tecnologie(tecnologie, proiezione))
    return {
        "id": str(r[0]), "title": titolo_pubblico(r[1], r[5]), "ats": r[2],
        "company_slug": r[3],
        "company": pulisci(nome_uscita(r[4], r[2], r[3])), "url": r[5],
        "country": luogo["country"], "city": luogo["city"],
        "location": r[8], "language": r[9],
        "seniority": normalizza_seniority(r[10]),
        "remote": remote_da_localita(r[8], r[11]),
        "skills": _skills_pulite(r[12], proiezione),
        "company_domain": normalizza_dominio(r[51] if len(r) > 51 else None),
        "has_salary": r[13] is not None or r[14] is not None,
        "salary_min": float(r[13]) if r[13] is not None else None,
        "salary_max": float(r[14]) if r[14] is not None else None,
        "salary_currency": r[15], "posted_at": r[16],
        "first_seen": r[17], "last_seen": r[18],
        "description": pulisci(r[19]), "category": categoria_canonica(r[20]),
        "employment_type": normalizza_employment(r[21]),
        "languages_required": list(r[22] or []), **stima,
        "external_id": ext_id, "department": department,
        "hours_type": orario, "duration_type": durata,
        "salary_period": sal_period, "salary_source": sal_da,
        "salary_text": pulisci(sal_testo),
        "posted_at_estimated": True if posted_est else None,
        "technologies": tecnologie_export,
        "summary": pulisci(sintesi), "summary_source": sintesi_da,
        "management_level": mgmt,
        "is_decision_maker": True if decisore else None,
        "shift_schedule": turni, "work_hours": ore,
        "is_urgently_hiring": True if urgente else None,
        "benefits": list(benefits or []), "valid_through": valid_through,
        "state": luogo["state"], "postal_code": cap, "geo": geo,
        "applicants_count": candidati,
        "is_easy_apply": True if easy else None,
        "job_sources": list(fonti or []),
        "updated_at": r[49] if len(r) > 49 else None,
        "source_type": normalizza_source_type(r[50] if len(r) > 50 else None) or "direct",
    }


def _vetrina_merge(campi: dict) -> None:
    """Il blocco `vetrina` del manifest: i contatori del sito pubblico.

    08/10/2026 — prima i numeri della landing nascevano da DUE fonti di
    freschezza diversa (la cache del cruscotto, ogni 4 minuti, e l'export
    del giorno): dentro la stessa pagina il titolo e le scatole potevano
    raccontare indici diversi, e fra un'apertura e l'altra i numeri
    ballavano. Ora ogni fase dell'export scrive qui i suoi conteggi, dal
    suo stesso passaggio sul database: una fonte sola, tutta dello stesso
    mattino, che si muove tutta insieme una volta al giorno. Il merge
    per-giorno evita che un giro parziale (solo --aziende, per dire)
    mescoli ieri e oggi."""
    if _e_staging(CARTELLA):
        _verifica_staging(CARTELLA)
    nome = f"{CARTELLA}/manifest-ultimo.json"
    try:
        with open(nome) as f:
            manifest = json.load(f)
    except (OSError, json.JSONDecodeError):
        manifest = {"date": dt.date.today().isoformat()}
    vet = manifest.get("vetrina") or {}
    if vet.get("date") != manifest.get("date"):
        vet = {"date": manifest["date"]}
    vet.update(campi)
    manifest["vetrina"] = vet
    try:
        with open(nome + ".tmp", "w") as f:
            json.dump(manifest, f, indent=1)
        os.replace(nome + ".tmp", nome)
    except FileNotFoundError as exc:
        if _e_staging(CARTELLA):
            raise StagingSparitaError(
                f"esporta: staging sparita durante la scrittura del manifest {nome}") from exc
        raise


def attive(dsn: str, campione: int | None = None, *, return_index: bool = False,
           fast: bool | None = None, page_size: int = 10000,
           selection_ids: list | None = None, snapshot: str | None = None,
           index_now=None, workers: int | None = None,
           intervallo: tuple | None = None, now_ref: dt.datetime | None = None):
    imposta_indice_now(index_now)
    fast = os.environ.get("NIVULT_EXPORT_FAST") == "1" if fast is None else fast
    if fast and campione:
        raise ValueError("il fast path campione richiede selection_ids")
    if workers is None:
        workers = workers_da_env()
    if campione is not None or selection_ids is not None or fast:
        workers = 1
    if not campione and selection_ids is None:
        _preflight_spazio(workers)
    if workers > 1:
        return _attive_parallela(
            dsn, return_index=return_index, snapshot=snapshot, index_now=index_now,
            workers=workers, intervallo=intervallo, now_ref=now_ref)
    percorso, f = _apri("offerte-attive" + ("-campione" if campione else ""), fast=fast)
    n = 0
    # i contatori della vetrina si accumulano nel passaggio che c'e' gia':
    # paesi e piattaforme come insiemi, le nuove dal first_seen di riga
    vet_paesi: set = set()
    vet_piattaforme: set = set()
    vet_nuove = 0
    soglia_24h = (now_ref or dt.datetime.now(dt.UTC)) - dt.timedelta(days=1)
    copertura = _copertura_attive_vuota()
    source_type_n: dict[str, int] = {}
    indice = indice_nuovo()
    inizio = time.monotonic()
    ultimo_avanzamento = inizio

    def scrivi(riga: dict, serialized: bytes | None = None, indicizza: bool = True) -> None:
        nonlocal n, vet_nuove, ultimo_avanzamento
        vet_nuove += _vetrina_riga_attiva(riga, soglia_24h, vet_paesi, vet_piattaforme)
        if serialized is not None:
            if serialized:
                f.write(serialized)
        else:
            f.write(riga_orjson(riga) if fast else _riga(**riga))
        if indicizza:
            aggiorna_indice(indice, riga)
        n += 1
        if not campione and n % 2000 == 0:
            if _e_staging(CARTELLA):
                _verifica_staging(CARTELLA)
            adesso = time.monotonic()
            if adesso - ultimo_avanzamento >= 60:
                secondi = adesso - inizio
                mb = os.path.getsize(percorso + ".tmp") / 1e6
                log.info("attive avanzamento: %d righe, %.0f righe/s, "
                         "%.1f MB (%.1f MB/min)", n, n / secondi, mb,
                         60 * mb / secondi)
                ultimo_avanzamento = adesso
        _aggiorna_copertura_attiva(copertura, riga, source_type_n)

    with psycopg.connect(dsn, autocommit=True) as conn:
        if snapshot:
            from psycopg import sql as pg_sql
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                pg_sql.Literal(snapshot)))
        sorgente = sorgente_tecnologie(conn)
        fast_sql = fast and sorgente.job_technologies
        if not fast_sql:
            conn.execute("SET enable_mergejoin = off")
        select_attive = select_tecnologie(_ATTIVE_SELECT, sorgente)
        bench = _benchmark(conn)
        proiezione = carica_proiezione_sicura(conn)
        where = _where_attive()
        filtri_campione = f"""
               AND j.country ~ '^[A-Za-z]{{2}}$'
               AND j.posted_at IS NOT NULL
               AND btrim(j.title) <> '' AND btrim(j.url) <> ''
               AND ({COMPANY_SQL}) IS NOT NULL
               AND length({_DESCR}) >= 80""" if campione else ""
        params = ()
        if selection_ids is not None:
            filtri_campione += " AND j.id=ANY(%s)"
            params = (selection_ids,)
        if intervallo is not None:
            filtri_campione += " AND j.id >= %s AND j.id <= %s"
            params = (*params, intervallo[0], intervallo[1])
        if fast_sql:
            for output, indice_parziale, records in stream_fast(
                    dsn, selection_ids, bench, proiezione, snapshot=snapshot):
                f.write(output)
                merge_indice(indice, indice_parziale)
                for riga in records:
                    scrivi(riga, serialized=b"", indicizza=False)
            blocchi = []
        else:
            blocchi = _blocchi_keyset(
                conn, select_attive, "WHERE " + where + filtri_campione, params,
                chiave="j.id", massimo=campione * 4 if campione else None)
        for blocco in blocchi:
            for r in blocco:
                riga = _riga_attiva(
                    r, bench, proiezione, technology_source=sorgente.nome)
                if campione:
                    try:
                        valida_job_sample(riga, n)
                    except InvariantError:
                        continue
                scrivi(riga)
                if campione and n >= campione:
                    break
            if campione and n >= campione:
                break
        if campione and n < campione:
            raise InvariantError(f"sample: solo {n} righe valide su {campione}")
        if snapshot:
            conn.execute("COMMIT")
    scrivi_indice(percorso + ".indice.json.gz", indice)
    _chiudi(percorso, f, n)
    _scrivi_manifest_attive(percorso, n, sorgente, source_type_n, copertura, campione)
    if not campione:
        _vetrina_merge({"offerte": n, "paesi": len(vet_paesi),
                        "piattaforme": len(vet_piattaforme),
                        "nuove_24h": vet_nuove})
    return (n, percorso + ".indice.json.gz") if return_index else n


def _scrivi_manifest_attive(percorso: str, n: int, sorgente: SorgenteTecnologie,
                            source_type_n: dict[str, int], copertura: dict,
                            campione: int | None) -> None:
    # il manifest: la copertura di ogni campo, dichiarata. I venditori
    # seri pubblicano i fill-rate; i buchi dichiarati sono un argomento
    # di vendita, quelli scoperti dal cliente sono un rimborso.
    manifest = {"date": RUN_DATE, "rows": n, "job_index": os.path.basename(percorso + ".indice.json.gz"),
                "technology_source": sorgente.nome,
                "technology_fallback": not sorgente.job_technologies,
                "technology_fallback_reason": sorgente.motivo_fallback,
                "source_type_counts": dict(sorted(source_type_n.items())),
                "coverage": {k: round(100 * v / max(n, 1), 1)
                             for k, v in copertura.items()}}
    if sorgente.job_technologies:
        manifest["_technology_catalog"] = sorted(sorgente.canonici_pubblicati)
    if _e_staging(CARTELLA):
        _verifica_staging(CARTELLA)
    nome_manifest = "manifest-campione" if campione else "manifest-ultimo"
    try:
        with open(f"{CARTELLA}/{nome_manifest}.json.tmp", "w") as mf:
            json.dump(manifest, mf, indent=1)
        os.replace(f"{CARTELLA}/{nome_manifest}.json.tmp",
                   f"{CARTELLA}/{nome_manifest}.json")
    except FileNotFoundError as exc:
        if _e_staging(CARTELLA):
            raise StagingSparitaError(
                f"esporta: staging sparita durante la scrittura di {nome_manifest}") from exc
        raise
    log.info("manifest: %s", manifest["coverage"])


def _worker_attive(task: dict) -> dict:
    sorgente = SorgenteTecnologie(**task["sorgente"])
    imposta_indice_now(task["index_now"])
    copertura = _copertura_attive_vuota()
    source_type_n: dict[str, int] = {}
    indice = indice_nuovo()
    vet_paesi: set = set()
    vet_piattaforme: set = set()
    vet_nuove = 0
    n = 0
    inizio = time.monotonic()
    ultimo_avanzamento = inizio
    part_path = task["part_path"]
    with psycopg.connect(task["dsn"], autocommit=True) as conn:
        if task["snapshot"]:
            from psycopg import sql as pg_sql
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                pg_sql.Literal(task["snapshot"])))
        conn.execute("SET enable_mergejoin = off")
        blocchi = _blocchi_keyset(
            conn, task["select"], "WHERE " + task["where"], task["params"], chiave="j.id")
        with gzip.open(part_path, "wt", encoding="utf-8", compresslevel=1) as f:
            for blocco in blocchi:
                for r in blocco:
                    riga = _riga_attiva(
                        r, task["bench"], task["proiezione"], technology_source=sorgente.nome)
                    vet_nuove += _vetrina_riga_attiva(
                        riga, task["soglia_24h"], vet_paesi, vet_piattaforme)
                    f.write(_riga(**riga))
                    aggiorna_indice(indice, riga)
                    n += 1
                    _aggiorna_copertura_attiva(copertura, riga, source_type_n)
                    if n % 2000 == 0:
                        _verifica_parte(part_path)
                        adesso = time.monotonic()
                        if adesso - ultimo_avanzamento >= 60:
                            log.info("attive worker %d avanzamento: %d righe, %.0f righe/s",
                                     task["indice"], n, n / (adesso - inizio))
                            ultimo_avanzamento = adesso
        if task["snapshot"]:
            conn.execute("COMMIT")
    _verifica_parte(part_path)
    return {"n": n, "copertura": copertura, "source_type_n": source_type_n,
            "vet_paesi": vet_paesi, "vet_piattaforme": vet_piattaforme,
            "vet_nuove": vet_nuove, "indice": indice,
            "secondi": round(time.monotonic() - inizio, 3)}


def _attive_parallela(dsn: str, *, return_index: bool, snapshot: str | None,
                      index_now, workers: int, intervallo: tuple | None,
                      now_ref: dt.datetime | None = None):
    os.makedirs(CARTELLA, exist_ok=True)
    percorso = f"{CARTELLA}/offerte-attive-{RUN_DATE}-{RUN_ID}.jsonl.gz"
    riferimento = now_ref or dt.datetime.now(dt.UTC)
    soglia_24h = riferimento - dt.timedelta(days=1)
    indice_now = index_now if index_now is not None else riferimento
    inizio = time.monotonic()
    with psycopg.connect(dsn, autocommit=True) as conn:
        if snapshot:
            from psycopg import sql as pg_sql
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                pg_sql.Literal(snapshot)))
        sorgente = sorgente_tecnologie(conn)
        bench = _benchmark(conn)
        proiezione = carica_proiezione_sicura(conn)
        if intervallo is None:
            intervalli = confini_intervalli(conn, "ats_jobs", "j.id", workers)
        else:
            intervalli = confini_intervalli(
                conn, "ats_jobs", "j.id", workers,
                minimo=intervallo[0], massimo=intervallo[1])
    select_attive = select_tecnologie(_ATTIVE_SELECT, sorgente)
    where = _where_attive()
    parti = []
    tasks = []
    for inter in intervalli:
        range_sql, range_params = inter.filtro_sql("j.id")
        part_path = f"{percorso}.part-{inter.indice:03d}.gz"
        parti.append(part_path)
        tasks.append({
            "indice": inter.indice, "dsn": dsn, "snapshot": snapshot,
            "select": select_attive, "where": where + range_sql,
            "params": (*range_params,), "sorgente": {
                "nome": sorgente.nome, "motivo_fallback": sorgente.motivo_fallback,
                "canonici_pubblicati": sorgente.canonici_pubblicati},
            "bench": bench, "proiezione": proiezione,
            "soglia_24h": soglia_24h, "index_now": indice_now, "part_path": part_path,
        })
    try:
        parziali = esegui_parallelo(_worker_attive, tasks)
        n = 0
        copertura = _copertura_attive_vuota()
        source_type_n: dict[str, int] = {}
        vet_paesi: set = set()
        vet_piattaforme: set = set()
        vet_nuove = 0
        indice = indice_nuovo()
        for idx, p in enumerate(parziali):
            n += p["n"]
            somma_contatori(copertura, p["copertura"])
            somma_contatori(source_type_n, p["source_type_n"])
            vet_paesi |= p["vet_paesi"]
            vet_piattaforme |= p["vet_piattaforme"]
            vet_nuove += p["vet_nuove"]
            merge_indice(indice, p["indice"])
            log.info("attive worker %d concluso: %d righe in %.1fs", idx, p["n"], p["secondi"])
        if _e_staging(CARTELLA):
            _verifica_staging(CARTELLA)
        concatena_gzip(parti, percorso + ".tmp")
        rimuovi_file(parti)
        scrivi_indice(percorso + ".indice.json.gz", indice)
        _pubblica_file(percorso, n)
    except FileNotFoundError as exc:
        rimuovi_file([*parti, percorso + ".tmp"])
        if _e_staging(CARTELLA):
            raise StagingSparitaError(
                f"esporta: staging sparita o parti mancanti per {percorso}") from exc
        raise
    except BaseException:
        rimuovi_file([*parti, percorso + ".tmp"])
        raise
    _scrivi_manifest_attive(percorso, n, sorgente, source_type_n, copertura, None)
    _vetrina_merge({"offerte": n, "paesi": len(vet_paesi),
                    "piattaforme": len(vet_piattaforme),
                    "nuove_24h": vet_nuove})
    log.info("attive parallele (%d worker): %d righe in %.1fs",
             workers, n, time.monotonic() - inizio)
    return (n, percorso + ".indice.json.gz") if return_index else n


AZIENDE_SELECT = """
            SELECT ac.platform_id, ac.slug, ac.company_name, ac.country,
                   ac.logo_domain, ac.logo_url, ac.job_count,
                   COALESCE(ac.employees_reg, ac.employees_wd,
                            ac.employees_site, ac.employees_self, cd.employees),
                   COALESCE(ac.industry_reg, ac.industry, ac.industry_site,
                            ac.pdl_industry, ac.industry_mix),
                   ac.employees_reg_band, ac.reg_source, ac.reg_source,
                   CASE WHEN ac.industry_reg IS NOT NULL THEN ac.reg_source
                        WHEN ac.industry IS NOT NULL THEN 'wikidata'
                        WHEN ac.industry_site IS NOT NULL THEN 'company_site'
                        WHEN ac.pdl_industry IS NOT NULL THEN 'pdl (free dataset)'
                        WHEN ac.industry_mix IS NOT NULL THEN 'job_mix' END,
                   NULL, NULL,
                   ac.site_domain, ac.lei, ac.company_name_source,
                   ad.size_range, ad.size_da, ad.locations, ad.n_locations,
                   ad.hq_country, ad.hq_state, ad.hq_city, ad.hq_street,
                   ad.hq_zipcode, ad.hq_full_address, ad.hq_da, ad.description,
                   ad.description_da, ad.external_urls, ad.keywords,
                   ad.employees_best, ad.employees_scope, ad.legal_name,
                   ad.legal_form, ad.legal_form_code, ad.registration_id,
                   ad.founded, ad.hq_latitude, ad.hq_longitude,
                   ac.employees_reg, ac.employees_wd, ac.employees_site,
                   ac.employees_self, ac.industry_mix_share, ad.founded_da,
                   ac.pdl_size, ac.id,
                   ac.country_source,
                   CASE WHEN ac.industry_reg IS NOT NULL THEN ac.industry_reg
                        WHEN ac.industry IS NOT NULL THEN ac.industry
                        WHEN ac.industry_site IS NOT NULL THEN ac.industry_site
                        ELSE ac.industry_mix END AS industry_senza_pdl,
                   CASE WHEN ac.industry_reg IS NOT NULL THEN ac.reg_source
                        WHEN ac.industry IS NOT NULL THEN 'wikidata'
                        WHEN ac.industry_site IS NOT NULL THEN 'company_site'
                        WHEN ac.industry_mix IS NOT NULL THEN 'job_mix' END
                        AS industry_source_senza_pdl,
                   reg.country AS reg_country
              FROM ats_companies ac{join_campione}
              LEFT JOIN company_domains cd ON cd.domain = ac.logo_domain
              LEFT JOIN aziende_dettagli ad ON ad.company_id = ac.id
              LEFT JOIN LATERAL (
                  SELECT ar.country FROM aziende_registro ar
                   WHERE ar.company_id = ac.id
                   ORDER BY CASE ar.fonte WHEN 'gleif' THEN 0 ELSE 1 END,
                            ar.fetched_at DESC
                   LIMIT 1
              ) reg ON true"""


_I_COUNTRY = 3
_I_LOGO_DOMAIN = 4
_I_INDUSTRY = 8
_I_INDUSTRY_SOURCE = 12
_I_SITE_DOMAIN = 15
_I_SIZE_RANGE = 18
_I_SIZE_DA = 19
_I_LOCATIONS = 20
_I_HQ_PAESE = 22
_I_HQ_DA = 28
_I_FONDATA = 39
_I_FONDATA_DA = 47
_I_PDL_SIZE = 48
_I_COMPANY_ID = 49
_I_COUNTRY_SOURCE = 50
_I_INDUSTRY_SENZA_PDL = 51
_I_INDUSTRY_SOURCE_SENZA_PDL = 52
_I_REG_COUNTRY = 53
_N_COLONNE_AZIENDE = 54


def _applica_cancello_pdl_legacy(r: list, cancello, *, company_id) -> bool:
    """Strada 2: azzera sul record legacy i soli valori di provenienza PDL
    quando la coppia `(golden_id, dominio)` del tenant NON e' nel piano
    guardato (o il campo e' escluso dal piano/lista esclusioni). Ritorna True
    se il tenant ha una coppia PDL guardata. Non tocca mai campi non-PDL."""
    if cancello is None:
        return True
    decisione = cancello.per_tenant(
        company_id, site_domain=r[_I_SITE_DOMAIN], logo_domain=r[_I_LOGO_DOMAIN])
    paese_ats_da_pdl = (
        str(r[_I_COUNTRY_SOURCE] or "").strip().casefold() == "pdl (free dataset)"
    )
    if not decisione.ammesso:
        if paese_ats_da_pdl:
            hq_da = r[_I_HQ_DA]
            if r[_I_HQ_PAESE] is not None and r[_I_HQ_PAESE] == r[_I_COUNTRY] and hq_da:
                sedi = r[_I_LOCATIONS]
                da_offerte_pdl = (
                    hq_da == "offerte" and (not sedi or not sedi[0].get("country"))
                )
                da_ripiego_reg_pdl = (
                    not hq_da.startswith("offerte")
                    and hq_da != "dominio (cctld)"
                    and r[_I_REG_COUNTRY] is None
                )
                if da_offerte_pdl or da_ripiego_reg_pdl:
                    r[_I_HQ_PAESE] = None
            r[_I_COUNTRY] = None
        if r[_I_INDUSTRY_SOURCE] == "pdl (free dataset)":
            r[_I_INDUSTRY] = r[_I_INDUSTRY_SENZA_PDL]
            r[_I_INDUSTRY_SOURCE] = r[_I_INDUSTRY_SOURCE_SENZA_PDL]
        if r[_I_SIZE_DA] == "pdl (free dataset)":
            r[_I_SIZE_RANGE] = None
            r[_I_SIZE_DA] = None
        r[_I_PDL_SIZE] = None
        if r[_I_FONDATA_DA] and "pdl" in str(r[_I_FONDATA_DA]).casefold():
            r[_I_FONDATA] = None
            r[_I_FONDATA_DA] = None
        return False
    if decisione.fascia_pdl_esclusa:
        if r[_I_SIZE_DA] == "pdl (free dataset)":
            r[_I_SIZE_RANGE] = None
            r[_I_SIZE_DA] = None
        r[_I_PDL_SIZE] = None
    return True


def riga_azienda_da_record(r, canon: dict, cancello=None) -> tuple[dict, set[str]]:
    """Costruisce il dizionario della riga `aziende-segnali` (e le fonti di
    terzi dichiarate) da un record SQL e dall'aggregato offerte `canon`.
    Con `cancello=None` riproduce byte-per-byte la logica storica."""
    r = (list(r) if len(r) >= _N_COLONNE_AZIENDE
         else list(r) + [None] * (_N_COLONNE_AZIENDE - len(r)))
    pdl_ammesso = _applica_cancello_pdl_legacy(
        r, cancello, company_id=r[_I_COMPANY_ID])
    r[0], r[1] = canon["ats"], canon["company_slug"]
    cime = canon["top_skills"]
    tec = canon["technologies"]
    (sito, lei, nome_da, size_range, size_da, sedi, n_sedi,
     hq_paese, hq_stato, hq_citta, hq_via, hq_cap, hq_indirizzo,
     hq_da, descr, descr_da, urls, keywords, dip_best, dip_scope,
     legal_name, legal_form, legal_form_code, reg_id, fondata,
     hq_lat, hq_lon, e_reg, e_wd, e_site, e_self) = r[15:46]
    if dip_best is None and size_range is None:
        dip_best, dip_da, dip_scope, size_range, size_da = dipendenti(
            e_reg, e_site, e_self, e_wd, r[9], None, r[48])
    else:
        dip_da = next((fonte for fonte, numero in (("wikidata", e_wd), ("sito", e_site),
                      ("registro", e_reg), ("dichiarato", e_self))
                      if numero and int(numero) == dip_best), None)
    provenienze = _provenienze_terze_parti(
        size_da, r[12], r[47], dip_da, r[50] if pdl_ammesso else None)
    hq = ({"country": hq_paese, "state": hq_stato, "city": hq_citta,
           "street": hq_via, "zipcode": hq_cap, "full_address": hq_indirizzo,
           "latitude": hq_lat, "longitude": hq_lon, "source": hq_da}
          if hq_da else None)
    dominio = normalizza_dominio(
        (sito or "").lstrip("'") or r[4] or canon.get("domain"))
    company = pulito(canon.get("company") or r[2])
    country = canon.get("country") or r[3]
    riga = {
        "ats": canon["ats"], "company_slug": canon["company_slug"], "company": company,
        "country": country, "domain": dominio, "logo": r[5],
        "source_type": classifica(canon["ats"], canon["company_slug"]),
        "active_jobs": canon["active_jobs"], "open_jobs_count": canon["active_jobs"],
        "employees": dip_best,
        "employees_scope": dip_scope, "employees_source": dip_da, "industry": r[8],
        "employees_legal_entity": e_reg, "employees_legal_entity_band": r[9],
        "employees_legal_entity_source": r[11], "industry_source": r[12],
        "industry_mix_share": r[46], "founded_source": r[47], "legal_name": legal_name,
        "legal_form": legal_form, "legal_form_code": legal_form_code,
        "registration_id": reg_id, "founded": fondata,
        "jobs_posted_30d": canon["jobs_posted_30d"],
        "languages": canon["languages"], "top_skills": cime, "website": dominio, "lei": lei,
        "company_name_source": nome_da, "size_range": size_range,
        "size_range_source": size_da, "locations": list(sedi or []),
        "n_locations": n_sedi, "headquarters": hq, "description": pulito(descr) or None,
        "description_source": descr_da, "external_urls": list(urls or []),
        "keywords": keywords, "technologies": tec,
    }
    return riga, provenienze


def _worker_aziende(task: dict) -> dict:
    archivio_chiavi = task["archivio_chiavi"]
    arricchite = {}
    with psycopg.connect(task["dsn"], autocommit=True) as conn:
        if task["snapshot"]:
            from psycopg import sql as pg_sql
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                pg_sql.Literal(task["snapshot"])))
        blocchi = _blocchi_keyset(
            conn, AZIENDE_SELECT.format(join_campione=""),
            task["where"], task["params"], chiave="ac.id")
        for blocco in blocchi:
            for r in blocco:
                key = f"{r[0]}\0{r[1]}"
                if key in archivio_chiavi:
                    arricchite[key] = r
        if task["snapshot"]:
            conn.execute("COMMIT")
    return {"arricchite": arricchite}


def aziende(dsn: str, campione: int | None = None, indice_path: str | None = None, *,
            workers: int | None = None, snapshot: str | None = None,
            intervallo: tuple | None = None) -> int:
    if workers is None:
        workers = workers_da_env()
    if campione is not None:
        workers = 1
    percorso, f = _apri("aziende-segnali" + ("-campione" if campione else ""))
    if indice_path is None:
        indice_path = percorso.replace("aziende-segnali", "offerte-attive") + ".indice.json.gz"
    archivio = carica_indice(indice_path)
    n = 0
    copertura: dict[str, int] = {}
    source_type_az: dict[str, int] = {}
    provenienze_tp: set[str] = set()
    join_campione = ""
    parametri = ()
    if campione:
        coppie = sorted(key.split("\0", 1) for key in archivio)
        join_campione = """
              JOIN unnest(%s::text[], %s::text[]) AS richieste(platform_id, slug)
                ON richieste.platform_id = ac.platform_id
               AND richieste.slug = ac.slug"""
        parametri = ([c[0] for c in coppie], [c[1] for c in coppie])
    with psycopg.connect(dsn, autocommit=True) as conn:
        if snapshot:
            from psycopg import sql as pg_sql
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                pg_sql.Literal(snapshot)))
        cancello = CancelloPdl.da_connessione(conn)
        where_az = f"WHERE {escludi_sql('ac.platform_id')}"
        if workers > 1:
            if intervallo is None:
                intervalli = confini_intervalli(conn, "ats_companies", "ac.id", workers)
            else:
                intervalli = confini_intervalli(
                    conn, "ats_companies", "ac.id", workers,
                    minimo=intervallo[0], massimo=intervallo[1])
            chiavi = frozenset(archivio)
            tasks = []
            for inter in intervalli:
                range_sql, range_params = inter.filtro_sql("ac.id")
                tasks.append({
                    "dsn": dsn, "snapshot": snapshot, "where": where_az + range_sql,
                    "params": range_params, "archivio_chiavi": chiavi})
            arricchite = {}
            for parziale in esegui_parallelo(_worker_aziende, tasks):
                arricchite.update(parziale["arricchite"])
        else:
            if intervallo is not None:
                where_az += " AND ac.id >= %s AND ac.id <= %s"
                parametri = (*parametri, intervallo[0], intervallo[1])
            blocchi = _blocchi_keyset(
                conn, AZIENDE_SELECT.format(join_campione=join_campione),
                where_az, parametri, chiave="ac.id")
            arricchite = {}
            for blocco in blocchi:
                for r in blocco:
                    key = f"{r[0]}\0{r[1]}"
                    if key in archivio:
                        arricchite[key] = r
        if snapshot:
            conn.execute("COMMIT")

    for key, canon in archivio.items():
        if canon["ats"] in PIATTAFORME_ESCLUSE_PUBBLICO:
            continue
        r = arricchite.get(key) or [None] * 54
        sito = r[15] if len(r) > 15 else None
        riga, provenienze_riga = riga_azienda_da_record(r, canon, cancello=cancello)
        provenienze_tp |= provenienze_riga
        f.write(_riga(**riga))
        n += 1
        copertura["country"] = copertura.get("country", 0) + (riga["country"] is not None)
        copertura["domain"] = copertura.get("domain", 0) + bool(riga["domain"])
        copertura["website"] = copertura.get("website", 0) + bool(sito)
        st = riga.get("source_type") or "direct"
        source_type_az[st] = source_type_az.get(st, 0) + 1
        copertura["industry"] = copertura.get("industry", 0) + bool(riga["industry"])
        copertura["size_range"] = copertura.get("size_range", 0) + bool(riga["size_range"])
        copertura["employees"] = copertura.get("employees", 0) + (riga["employees"] is not None)
        copertura["legal_name"] = copertura.get("legal_name", 0) + bool(riga["legal_name"])
        copertura["legal_form"] = copertura.get("legal_form", 0) + bool(riga["legal_form"])
        copertura["registration_id"] = copertura.get("registration_id", 0) + bool(riga["registration_id"])
        copertura["founded"] = copertura.get("founded", 0) + bool(riga["founded"])
        copertura["headquarters"] = copertura.get("headquarters", 0) + bool(riga["headquarters"])
        copertura["description"] = copertura.get("description", 0) + bool(riga["description"])
        copertura["technologies"] = copertura.get("technologies", 0) + bool(riga["technologies"])
        copertura["top_skills"] = copertura.get("top_skills", 0) + bool(riga["top_skills"])
        copertura["locations"] = copertura.get("locations", 0) + bool(riga["locations"])
        copertura["external_urls"] = copertura.get("external_urls", 0) + bool(riga["external_urls"])
        copertura["lei"] = copertura.get("lei", 0) + bool(riga["lei"])
        copertura["languages"] = copertura.get("languages", 0) + bool(riga["languages"])
    _chiudi(percorso, f, n)
    if _e_staging(CARTELLA):
        _verifica_staging(CARTELLA)
    nome_manifest = f"{CARTELLA}/manifest-campione.json" if campione else f"{CARTELLA}/manifest-ultimo.json"
    try:
        with open(nome_manifest) as mf:
            manifest = json.load(mf)
    except (OSError, json.JSONDecodeError):
        manifest = {"date": RUN_DATE}
    manifest["companies_rows"] = n
    manifest["source_type_counts_companies"] = dict(sorted(source_type_az.items()))
    if not campione:
        manifest["coverage_aziende"] = {k: round(100 * v / max(n, 1), 1)
                                        for k, v in copertura.items()}
    # le attribuzioni delle fonti aperte di terzi presenti nell'export
    # (voce PDL solo se l'export dichiara davvero campi di provenienza PDL)
    manifest["third_party_attributions"] = attribuzioni_visibili(provenienze_tp)
    try:
        with open(nome_manifest + ".tmp", "w") as mf:
            json.dump(manifest, mf, indent=1, default=str)
        os.replace(nome_manifest + ".tmp", nome_manifest)
    except FileNotFoundError as exc:
        if _e_staging(CARTELLA):
            raise StagingSparitaError(
                f"esporta: staging sparita durante la scrittura di {nome_manifest}") from exc
        raise
    if not campione:
        _vetrina_merge({"aziende": n})
    return n


def _chiavi_hiring(manifest: dict, hiring: dict | None) -> None:
    """Chiavi NUOVE del manifest: copertura golden sulle aziende con offerte
    aperte e i due denominatori. Non tocca coverage_shadow/coverage_aziende."""
    for k in ("companies_total", "companies_hiring", "coverage_shadow_hiring"):
        manifest.pop(k, None)             # mai numeri di un export precedente
    if not hiring:
        return
    manifest["companies_total"] = hiring["companies_total"]
    manifest["companies_hiring"] = hiring["companies_hiring"]
    manifest["coverage_shadow_hiring"] = hiring["coverage_shadow_hiring"]


def proiezione_shadow(dsn: str, campione: int | None = None) -> tuple[dict[str, str], dict, dict, set]:
    suffisso = "-campione" if campione else ""
    legacy_path = _ultimo_file(CARTELLA, "aziende-segnali" + suffisso)
    if not legacy_path:
        return {}, {}, {}, set()
    with psycopg.connect(dsn, autocommit=True) as conn:
        projection = build_shadow_projection(conn, legacy_path)
    if projection is None:
        return {}, {}, {}, set()
    names = {}
    for key, prefix in (("golden_companies", "aziende-golden"),
                        ("aliases", "aziende-aliases")):
        percorso, output = _apri(prefix + suffisso)
        for row in projection["golden" if key == "golden_companies" else "aliases"]:
            output.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        count = len(projection["golden" if key == "golden_companies" else "aliases"])
        _chiudi(percorso, output, count)
        names[key] = os.path.basename(percorso)
    return (names, projection["summary"], projection["coverage_shadow"],
            projection.get("provenienze_tp") or set())


def companies_only(dsn: str, rebaseline_coverage=(),
                   rebaseline_reason: str | None = None) -> int:
    global CARTELLA
    radice = CARTELLA
    with open(os.path.join(radice, "manifest-ultimo.json")) as source:
        manifest = json.load(source)
    files = manifest.get("files") or {}
    jobs_name = files.get("jobs")
    if manifest.get("state") != "ready" or not jobs_name or os.path.basename(jobs_name) != jobs_name:
        raise InvariantError("nessuna generazione jobs ready riutilizzabile")
    jobs_path = os.path.join(radice, jobs_name)
    if not os.path.isfile(jobs_path):
        raise FileNotFoundError(jobs_path)
    index_name = files.get("job_index")
    if index_name and os.path.basename(index_name) != index_name:
        raise ValueError("job_index non sicuro nel manifest")
    index_path = os.path.join(radice, index_name) if index_name else None
    staging = tempfile.mkdtemp(prefix=".staging-companies-", dir=radice)
    _scrivi_owner_staging(staging)
    try:
        CARTELLA = staging
        with open(os.path.join(staging, "manifest-ultimo.json"), "w") as output:
            json.dump(manifest, output, indent=1, default=str)
        if index_path is None or not os.path.isfile(index_path):
            indice = indice_nuovo()
            with gzip.open(jobs_path, "rt", encoding="utf-8") as source:
                for linea in source:
                    aggiorna_indice(indice, json.loads(linea))
            index_path = os.path.join(radice, jobs_name + ".indice.json.gz")
            scrivi_indice(index_path, indice)
            del indice
        n_aziende = aziende(dsn, indice_path=index_path)
        _verifica_staging(staging)
        extra_files, shadow_summary, coverage_shadow, provenienze_shadow = proiezione_shadow(dsn)
        _verifica_staging(staging)
        extra_files["job_index"] = index_path
        with open(os.path.join(staging, "manifest-ultimo.json")) as source:
            manifest = json.load(source)
        shadow_summary = dict(shadow_summary or {})
        _chiavi_hiring(manifest, shadow_summary.pop("hiring", None))
        if shadow_summary:
            manifest["legacy_vs_shadow"] = shadow_summary
            manifest["coverage_shadow"] = coverage_shadow
            _provenienze_manifest(manifest, provenienze_shadow)
        companies_path = _ultimo_file(staging, "aziende-segnali")
        try:
            pubblica_generazione(
                staging, radice, manifest, jobs_name, os.path.basename(companies_path),
                "manifest-ultimo.json", extra_files=extra_files, jobs_in_place=True,
                rebaseline_coverage=rebaseline_coverage, rebaseline_reason=rebaseline_reason,
            )
        except FileNotFoundError:
            _verifica_staging(staging)
            raise
        return n_aziende
    finally:
        CARTELLA = radice
        if os.path.isdir(staging):
            shutil.rmtree(staging)


def _esporta_coppia(dsn: str, campione: int | None = None) -> tuple[int, int]:
    global CARTELLA
    radice = CARTELLA
    if _e_staging(radice):
        _verifica_staging(radice)
    else:
        os.makedirs(radice, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".staging-", dir=radice)
    _scrivi_owner_staging(staging)
    try:
        CARTELLA = staging
        n_jobs, indice_path = attive(dsn, campione, return_index=True)
        _verifica_staging(staging)
        n_aziende = aziende(dsn, campione, indice_path=indice_path)
        _verifica_staging(staging)
        extra_files, shadow_summary, coverage_shadow, provenienze_shadow = proiezione_shadow(dsn, campione)
        _verifica_staging(staging)
        extra_files["job_index"] = os.path.basename(indice_path)
        nome_manifest = "manifest-campione.json" if campione else "manifest-ultimo.json"
        with open(os.path.join(staging, nome_manifest)) as f:
            manifest = json.load(f)
        shadow_summary = dict(shadow_summary or {})
        _chiavi_hiring(manifest, shadow_summary.pop("hiring", None))
        if shadow_summary:
            manifest["legacy_vs_shadow"] = shadow_summary
            manifest["coverage_shadow"] = coverage_shadow
            _provenienze_manifest(manifest, provenienze_shadow)
        jobs_path = _ultimo_file(staging, "offerte-attive-campione" if campione else "offerte-attive")
        companies_path = _ultimo_file(staging, "aziende-segnali-campione" if campione else "aziende-segnali")
        try:
            pubblica_generazione(staging, radice, manifest, os.path.basename(jobs_path),
                                 os.path.basename(companies_path), nome_manifest,
                                 extra_files=extra_files)
        except FileNotFoundError:
            _verifica_staging(staging)
            raise
        return n_jobs, n_aziende
    finally:
        CARTELLA = radice
        if os.path.isdir(staging):
            shutil.rmtree(staging)


def esporta_coppia(dsn: str, campione: int | None = None) -> tuple[int, int]:
    for tentativo in range(2):
        try:
            return _esporta_coppia(dsn, campione)
        except psycopg.errors.AdminShutdown:
            if tentativo:
                raise
            log.warning("PostgreSQL ha chiuso la connessione: nuovo export pulito fra 15s")
            time.sleep(15)
    raise AssertionError("unreachable")


_SELECT_SCADUTE = """
                SELECT id, title, platform_id, slug, url, country, city,
                       lang, seniority, posted_at, expired_at,
                       COALESCE(created_at, posted_at, fetched_at)
                  FROM ats_jobs"""


def _riga_scaduta(r) -> str:
    return _riga(
        id=str(r[0]), title=pulito(r[1]), ats=r[2], company_slug=r[3],
        url=r[4], country=r[5], city=r[6], language=r[7],
        seniority=r[8], posted_at=r[9], closed_at=r[10],
        first_seen=r[11])


def _worker_scadute(task: dict) -> dict:
    n = 0
    with psycopg.connect(task["dsn"], autocommit=True) as conn:
        if task["snapshot"]:
            from psycopg import sql as pg_sql
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                pg_sql.Literal(task["snapshot"])))
        blocchi = _blocchi_keyset(
            conn, _SELECT_SCADUTE, task["where"], task["params"], chiave="id")
        with gzip.open(task["part_path"], "wt", encoding="utf-8", compresslevel=1) as f:
            for blocco in blocchi:
                for r in blocco:
                    f.write(_riga_scaduta(r))
                    n += 1
                    if n % 2000 == 0:
                        _verifica_parte(task["part_path"])
        if task["snapshot"]:
            conn.execute("COMMIT")
    _verifica_parte(task["part_path"])
    return {"n": n}


def _scadute_parallela(dsn: str, giorni: int | None, *, workers: int,
                       snapshot: str | None, intervallo: tuple | None) -> int:
    os.makedirs(CARTELLA, exist_ok=True)
    percorso = f"{CARTELLA}/offerte-chiuse-{RUN_DATE}-{RUN_ID}.jsonl.gz"
    filtro = ("AND expired_at > now() - make_interval(days => %s)"
              if giorni else "")
    params = (giorni,) if giorni else ()
    with psycopg.connect(dsn, autocommit=True) as conn:
        if snapshot:
            from psycopg import sql as pg_sql
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                pg_sql.Literal(snapshot)))
        with conn.cursor() as cur:
            cur.execute(f"""SELECT count(*),
                                  count(*) FILTER (WHERE expired_at >=
                                     now() - make_interval(days => 1))
                             FROM ats_jobs WHERE expired_at IS NOT NULL
                               AND {escludi_sql('platform_id')}""")
            storico_tot, chiuse_oggi_db = cur.fetchone()
        if intervallo is None:
            intervalli = confini_intervalli(conn, "ats_jobs", "id", workers)
        else:
            intervalli = confini_intervalli(
                conn, "ats_jobs", "id", workers,
                minimo=intervallo[0], massimo=intervallo[1])
    where_base = f"WHERE expired_at IS NOT NULL {filtro} AND {escludi_sql('platform_id')}"
    parti = []
    tasks = []
    for inter in intervalli:
        range_sql, range_params = inter.filtro_sql("id")
        part_path = f"{percorso}.part-{inter.indice:03d}.gz"
        parti.append(part_path)
        tasks.append({
            "dsn": dsn, "snapshot": snapshot, "where": where_base + range_sql,
            "params": (*params, *range_params), "part_path": part_path})
    try:
        parziali = esegui_parallelo(_worker_scadute, tasks)
        n = sum(p["n"] for p in parziali)
        if _e_staging(CARTELLA):
            _verifica_staging(CARTELLA)
        concatena_gzip(parti, percorso + ".tmp")
        rimuovi_file(parti)
        _pubblica_file(percorso, n)
    except FileNotFoundError as exc:
        rimuovi_file([*parti, percorso + ".tmp"])
        if _e_staging(CARTELLA):
            raise StagingSparitaError(
                f"esporta: staging sparita o parti mancanti per {percorso}") from exc
        raise
    except BaseException:
        rimuovi_file([*parti, percorso + ".tmp"])
        raise
    _vetrina_merge({"chiuse_storico": storico_tot,
                    "chiuse_24h": chiuse_oggi_db})
    return n


def scadute(dsn: str, giorni: int | None = None, *, workers: int | None = None,
            snapshot: str | None = None, intervallo: tuple | None = None) -> int:
    if workers is None:
        workers = workers_da_env()
    if workers > 1:
        return _scadute_parallela(
            dsn, giorni, workers=workers, snapshot=snapshot, intervallo=intervallo)
    percorso, f = _apri("offerte-chiuse")
    filtro = ("AND expired_at > now() - make_interval(days => %s)"
              if giorni else "")
    n = 0
    chiuse_24h = 0
    soglia_24h = dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
    with psycopg.connect(dsn, autocommit=True) as conn:
        if snapshot:
            from psycopg import sql as pg_sql
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            conn.execute(pg_sql.SQL("SET TRANSACTION SNAPSHOT {}").format(
                pg_sql.Literal(snapshot)))
        # 09/10/2026: i contatori della vetrina NON possono venire dal
        # conteggio del file — il giro notturno scrive solo le chiuse
        # degli ultimi 7 giorni (--giorni), e lo storico si misura sul
        # database intero. Due conteggi SQL a parte: il file resta la
        # settimana, il manifest dice il totale vero.
        with conn.cursor() as cur:
            cur.execute(f"""SELECT count(*),
                                  count(*) FILTER (WHERE expired_at >=
                                     now() - make_interval(days => 1))
                             FROM ats_jobs WHERE expired_at IS NOT NULL
                               AND {escludi_sql('platform_id')}""")
            storico_tot, chiuse_oggi_db = cur.fetchone()
        where_sc = f"WHERE expired_at IS NOT NULL {filtro} AND {escludi_sql('platform_id')}"
        params = (giorni,) if giorni else ()
        if intervallo is not None:
            where_sc += " AND id >= %s AND id <= %s"
            params = (*params, intervallo[0], intervallo[1])
        blocchi = _blocchi_keyset(conn, _SELECT_SCADUTE, where_sc, params, chiave="id")
        for blocco in blocchi:
            for r in blocco:
                f.write(_riga_scaduta(r))
                n += 1
                if r[10] and r[10] >= soglia_24h:
                    chiuse_24h += 1
        if snapshot:
            conn.execute("COMMIT")
    _chiudi(percorso, f, n)
    _vetrina_merge({"chiuse_storico": storico_tot,
                    "chiuse_24h": chiuse_oggi_db})
    return n


class _NullOutput:
    def write(self, value: str) -> int:
        return len(value)


def _salva_hash(conn, batch: list[tuple]) -> None:
    if not batch:
        return
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO ats_delta_hash (job_id, content_hash, last_emitted_at)
            VALUES (%s, %s, CASE WHEN %s THEN now() END)
            ON CONFLICT (job_id) DO UPDATE SET
                content_hash = EXCLUDED.content_hash,
                updated_at = now(),
                last_emitted_at = CASE WHEN %s THEN now()
                                       ELSE ats_delta_hash.last_emitted_at END
            """,
            batch,
        )
    batch.clear()


def _chiusure_massive_delta(conn, da: str, adesso: dt.datetime) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            WITH chiusi AS (
                SELECT platform_id, slug, count(*) AS n FROM ats_jobs
                 WHERE expired_at > %s::timestamptz
                   AND expired_at <= %s::timestamptz
                   AND {escludi_sql('platform_id')}
                   AND COALESCE(closure_reason, '') NOT IN
                       ('zombie_365d', 'zombie_365d_backlog', 'last_seen_7d_backlog')
                 GROUP BY 1, 2),
            tot_tenant AS (
                SELECT platform_id, slug, count(*) AS tot FROM ats_jobs
                 WHERE (expired_at IS NULL OR expired_at > %s::timestamptz)
                   AND {escludi_sql('platform_id')}
                 GROUP BY 1, 2),
            rifiuto_tenant AS (
                SELECT c.platform_id, c.slug, c.n, t.tot
                  FROM chiusi c JOIN tot_tenant t USING (platform_id, slug)
                 WHERE c.n >= %s AND c.n > t.tot * %s),
            chiusi_platform AS (
                SELECT platform_id, sum(n) AS n FROM chiusi GROUP BY 1),
            tot_platform AS (
                SELECT platform_id, count(*) AS tot FROM ats_jobs
                 WHERE (expired_at IS NULL OR expired_at > %s::timestamptz)
                   AND {escludi_sql('platform_id')}
                 GROUP BY 1)
            SELECT platform_id || '/' || slug, n, tot FROM rifiuto_tenant
            UNION ALL
            SELECT c.platform_id, c.n, t.tot
              FROM chiusi_platform c JOIN tot_platform t USING (platform_id)
             WHERE c.n >= %s AND c.n > t.tot * %s
            """,
            (da, adesso, da, 100, 0.30, da, 500, 0.30),
        )
        return cur.fetchall()


def _leggi_cursore(conn, fallback: str) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT valore FROM ats_delta_state WHERE chiave = 'flusso'")
        row = cur.fetchone()
    return row[0] if row else fallback


def _salva_cursore(conn, adesso: dt.datetime) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ats_delta_state (chiave, valore, updated_at)
            VALUES ('flusso', %s, now())
            ON CONFLICT (chiave) DO UPDATE SET
                valore = EXCLUDED.valore, updated_at = now()
            """,
            (adesso.isoformat(),),
        )


def _blocchi_delta_keyset(conn, select: str, where: str, params=(), *,
                          chiave: str, dimensione: int = 2000):
    dopo = None
    while True:
        seguito = f" AND ({chiave}, j.id) > (%s, %s)" if dopo is not None else ""
        valori = (*params, *(dopo or ()), dimensione)
        with conn.cursor() as cur:
            cur.execute(
                f"{select} {where}{seguito} "
                f"ORDER BY {chiave}, j.id LIMIT %s", valori)
            righe = cur.fetchall()
        if not righe:
            break
        yield [r[2:] for r in righe]
        if len(righe) < dimensione:
            break
        dopo = righe[-1][:2]


def flusso(dsn: str, *, dry_run: bool = False) -> dict:
    """Delta in pagine keyset autocommit, con cutoff stabile e cursore atomico."""
    cartella = f"{CARTELLA}/flusso"
    if not dry_run:
        os.makedirs(cartella, exist_ok=True)
    cursore_file = f"{cartella}/cursore.json"
    try:
        with open(cursore_file) as f:
            da = json.load(f)["t"]
    except Exception:  # noqa: BLE001
        da = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=15)).isoformat()
    stats = {
        "nuove": 0,
        "aggiornate": 0,
        "chiuse": 0,
        "hash_baseline": 0,
        "hash_immutati": 0,
        "hash_ribaseline": 0,
    }
    hash_batch: list[tuple] = []
    conn = psycopg.connect(dsn, autocommit=True)
    output = None
    percorso = None
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT now()")
            cutoff_ts = cur.fetchone()[0]
        marca = cutoff_ts.strftime("%Y%m%d-%H%M%S")
        percorso = f"{cartella}/novita-{marca}.jsonl.gz"
        output = (
            nullcontext(_NullOutput())
            if dry_run
            else gzip.open(percorso + ".tmp", "wt", encoding="utf-8",  # noqa: SIM115
                           compresslevel=1)
        )
        f = output.__enter__()
        da = _leggi_cursore(conn, da)
        sorgente = sorgente_tecnologie(conn)
        select_delta = select_tecnologie(_ATTIVE_SELECT_DELTA, sorgente)
        stats.update({
            "technology_source": sorgente.nome,
            "technology_fallback": not sorgente.job_technologies,
            "technology_fallback_reason": sorgente.motivo_fallback,
        })
        bench = _benchmark(conn)
        proiezione = carica_proiezione_sicura(conn)
        bloccate = _chiusure_massive_delta(conn, da, cutoff_ts)
        if bloccate:
            dettaglio = ", ".join(f"{p}: {n}/{tot}" for p, n, tot in bloccate)
            raise RuntimeError(f"Delta fermo: chiusure massive {dettaglio}")

        chiave = "j.created_at"
        select = select_delta.replace(
            "SELECT ", f"SELECT {chiave}, j.id, ", 1)
        blocchi = _blocchi_delta_keyset(
            conn, select,
            f"WHERE j.created_at > %s::timestamptz "
            f"AND j.created_at <= %s::timestamptz AND j.expired_at IS NULL "
            f"AND {escludi_sql('j.platform_id')}",
            (da, cutoff_ts), chiave=chiave)
        for blocco in blocchi:
            for r in blocco:
                record = _riga_attiva(
                    r, bench, proiezione, technology_source=sorgente.nome)
                f.write(_riga(event="new", **record))
                stats["nuove"] += 1
                if not dry_run:
                    digest = valuta_updated(None, record).digest
                    hash_batch.append((str(record["id"]), digest, True, True))
                if len(hash_batch) >= 1000:
                    _salva_hash(conn, hash_batch)

        chiave = "j.content_updated_at"
        select = select_delta.replace(
            "SELECT ", f"SELECT {chiave}, j.id, ", 1)
        blocchi = _blocchi_delta_keyset(
            conn, select,
            f"WHERE j.content_updated_at > %s::timestamptz "
            f"AND j.content_updated_at <= %s::timestamptz "
            f"AND COALESCE(j.created_at, j.posted_at, j.fetched_at) "
            f"<= %s::timestamptz AND j.expired_at IS NULL "
            f"AND {escludi_sql('j.platform_id')} "
            f"AND NOT EXISTS (SELECT 1 FROM ats_jobs d "
            f"WHERE d.duplicate_key = j.duplicate_key "
            f"AND j.duplicate_key IS NOT NULL AND d.expired_at IS NULL "
            f"AND (COALESCE(d.created_at, d.posted_at, d.fetched_at), d.id) "
            f"< (COALESCE(j.created_at, j.posted_at, j.fetched_at), j.id))",
            (da, cutoff_ts, da), chiave=chiave)
        for blocco in blocchi:
            for r in blocco:
                record = _riga_attiva(
                    r, bench, proiezione, technology_source=sorgente.nome)
                precedente = r[52] if len(r) > 52 else None
                decisione = valuta_updated(precedente, record)
                if decisione.motivo == "immutato":
                    stats["hash_immutati"] += 1
                    continue
                if not dry_run:
                    hash_batch.append((
                        str(record["id"]), decisione.digest,
                        decisione.emetti, decisione.emetti,
                    ))
                if decisione.motivo == "baseline":
                    stats["hash_baseline"] += 1
                elif decisione.motivo == "ribaseline":
                    stats["hash_ribaseline"] += 1
                else:
                    f.write(_riga(event="updated", **record))
                    stats["aggiornate"] += 1
                if len(hash_batch) >= 1000:
                    _salva_hash(conn, hash_batch)
        if not dry_run:
            _salva_hash(conn, hash_batch)

        chiave = "j.expired_at"
        select = """SELECT j.expired_at, j.id, j.id, j.title, j.platform_id,
                           j.slug, j.url, j.country, j.posted_at, j.expired_at
                      FROM ats_jobs j"""
        blocchi = _blocchi_delta_keyset(
            conn, select,
            f"WHERE j.expired_at > %s::timestamptz "
            f"AND j.expired_at <= %s::timestamptz "
            f"AND {escludi_sql('j.platform_id')}",
            (da, cutoff_ts), chiave=chiave)
        for blocco in blocchi:
            for r in blocco:
                f.write(_riga(
                    event="closed", id=str(r[0]), title=pulito(r[1]), ats=r[2],
                    company_slug=r[3], url=r[4], country=r[5],
                    posted_at=r[6], closed_at=r[7]))
                stats["chiuse"] += 1

        output.__exit__(None, None, None)
        output = None
        if not dry_run:
            os.replace(percorso + ".tmp", percorso)
            _salva_cursore(conn, cutoff_ts)
    except Exception as exc:
        if output is not None:
            output.__exit__(type(exc), exc, exc.__traceback__)
        if not dry_run and percorso is not None:
            try:
                os.remove(percorso + ".tmp")
            except OSError:
                pass
        raise
    finally:
        conn.close()
    log.info("flusso %s%s: %s", marca, " dry-run" if dry_run else "", stats)
    return stats

def main(argv: list[str] | None = None) -> int:
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="nivult.ats.esporta")
    ap.add_argument("--attive", action="store_true")
    ap.add_argument("--aziende", action="store_true")
    ap.add_argument("--companies-only", action="store_true",
                    help="rigenera aziende/golden/aliases riusando jobs e indice ready")
    ap.add_argument("--rebaseline-coverage", action="append", default=[],
                    help="campo coverage da ribaselinare una tantum (ripetibile/CSV)")
    ap.add_argument("--rebaseline-reason",
                    help="motivo obbligatorio del rebaseline, registrato nel manifest")
    ap.add_argument("--scadute", action="store_true")
    ap.add_argument("--flusso", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="per --flusso: conta gli eventi senza file, cursore o hash")
    ap.add_argument("--giorni", type=int, default=None,
                    help="per --scadute: solo le chiuse negli ultimi N giorni")
    ap.add_argument("--campione", type=int, default=None,
                    help="per --attive/--aziende: solo N righe, in un file "
                         "«-campione» a parte (collaudo o assaggio)")
    args = ap.parse_args(argv)
    if args.companies_only and (args.attive or args.aziende or args.scadute or args.flusso):
        ap.error("--companies-only non è combinabile con gli altri task")
    rebaseline = [field.strip() for value in args.rebaseline_coverage
                  for field in value.split(",") if field.strip()]
    if rebaseline and not (args.rebaseline_reason or "").strip():
        ap.error("--rebaseline-reason è obbligatorio con --rebaseline-coverage")
    if args.rebaseline_reason and not rebaseline:
        ap.error("--rebaseline-reason richiede --rebaseline-coverage")
    if rebaseline and not args.companies_only:
        ap.error("il rebaseline one-shot è supportato solo con --companies-only")
    serve_lock = args.attive or args.aziende or args.scadute or args.companies_only
    lock_fd = _acquisisci_lock() if serve_lock else None
    if serve_lock and lock_fd is None:
        log.info("export già in corso: questo lancio si ferma (%s)", LOCK_PATH)
        return 0
    try:
        if serve_lock:
            _pulisce_resti_orfani(lock_fd)
        dsn = os.environ.get(
            "ATS_DATABASE_URL",
            "postgresql://giusepperanno@127.0.0.1:5432/nivult_ats")
        if args.companies_only:
            print("aziende:", companies_only(
                dsn, rebaseline, args.rebaseline_reason))
        elif args.attive and args.aziende:
            print("attive e aziende:", esporta_coppia(dsn, args.campione))
        else:
            if args.attive:
                print("attive:", attive(dsn, args.campione))
            if args.aziende:
                print("aziende:", aziende(dsn, args.campione))
        if args.scadute:
            print("scadute:", scadute(dsn, args.giorni))
        if args.flusso:
            print("flusso:", flusso(dsn, dry_run=args.dry_run))
        return 0
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == "__main__":
    raise SystemExit(main())
