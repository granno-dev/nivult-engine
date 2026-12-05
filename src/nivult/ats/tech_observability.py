"""Guardrail di sola lettura per la catena technographics."""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import psycopg

EXPORT_DIR = "/opt/nivult/exports"
DUCKDB_PATH = "/opt/nivult/api-clienti/api-clienti.duckdb"
MASSIMO_CALO_PP = Decimal("4.0")
MINIMO_COPERTURA_JT = 10.0
CAMPI_MANIFEST = (
    ("coverage", "technologies"),
    ("coverage", "country"),
    ("coverage", "salary_estimate"),
    ("coverage", "remote"),
    ("coverage", "seniority"),
    ("coverage_aziende", "domain"),
    ("coverage_aziende", "website"),
)
PG_READ_ONLY = "-c default_transaction_read_only=on"


@dataclass(frozen=True, slots=True)
class Esito:
    allarmi: tuple[str, ...] = ()
    note: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.allarmi


def valuta_postgres(
    ultima_scrittura: datetime | None,
    offerte_nuove: int,
    offerte_con_jt: int,
    adesso: datetime,
) -> Esito:
    """Valuta metriche PostgreSQL senza possedere o aprire connessioni."""
    allarmi = []
    note = []
    if adesso.tzinfo is None:
        adesso = adesso.replace(tzinfo=UTC)
    else:
        adesso = adesso.astimezone(UTC)

    if ultima_scrittura is None:
        allarmi.append(
            "PostgreSQL ATS technographics: nessuna scrittura job_technologies published; "
            "freschezza <24h non verificabile"
        )
    else:
        if ultima_scrittura.tzinfo is None:
            ultima_scrittura = ultima_scrittura.replace(tzinfo=UTC)
        else:
            ultima_scrittura = ultima_scrittura.astimezone(UTC)
        eta = adesso - ultima_scrittura
        ore = eta.total_seconds() / 3600
        if eta < timedelta(0):
            allarmi.append(
                "PostgreSQL ATS technographics: ultima scrittura job_technologies published "
                f"nel futuro ({ultima_scrittura.isoformat()}); misura invalida"
            )
        elif eta >= timedelta(hours=24):
            allarmi.append(
                "PostgreSQL ATS technographics: ultima scrittura job_technologies published "
                f"{ultima_scrittura.isoformat()} ({ore:.1f}h fa; richiesta <24h)"
            )
        else:
            note.append(
                "PostgreSQL ATS technographics: ultima scrittura job_technologies published "
                f"{ultima_scrittura.isoformat()} ({ore:.1f}h fa, <24h)"
            )

    conteggi_validi = all(
        isinstance(valore, int) and not isinstance(valore, bool) and valore >= 0
        for valore in (offerte_nuove, offerte_con_jt)
    )
    if not conteggi_validi or offerte_con_jt > offerte_nuove:
        allarmi.append(
            "PostgreSQL ATS technographics: conteggi copertura invalidi "
            f"(offerte_nuove={offerte_nuove!r}, con JT published={offerte_con_jt!r})"
        )
    elif offerte_nuove == 0:
        allarmi.append(
            "PostgreSQL ATS technographics: 0 offerte create negli ultimi 3 giorni; "
            "copertura JT published non misurabile"
        )
    else:
        copertura = 100.0 * offerte_con_jt / offerte_nuove
        metrica = (
            f"{offerte_con_jt}/{offerte_nuove} offerte create negli ultimi 3 giorni "
            f"con JT published ({copertura:.1f}%; soglia >=10.0%)"
        )
        if copertura < MINIMO_COPERTURA_JT:
            allarmi.append(f"PostgreSQL ATS technographics: copertura insufficiente, {metrica}")
        else:
            note.append(f"PostgreSQL ATS technographics: copertura {metrica}")
    return Esito(tuple(allarmi), tuple(note))


def controlla_postgres(dsn: str, *, adesso: datetime | None = None, pg_connect=None) -> Esito:
    adesso = adesso or datetime.now(UTC)
    connect = pg_connect or psycopg.connect
    with connect(dsn, options=PG_READ_ONLY) as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT max(jt.created_at)
            FROM job_technologies jt
            JOIN technology_catalog tc ON tc.technology_id = jt.technology_id
            WHERE tc.status = 'published'
        """)
        ultima_scrittura = cur.fetchone()[0]
        cur.execute("""
            SELECT count(*),
                   count(*) FILTER (WHERE EXISTS (
                       SELECT 1
                       FROM job_technologies jt
                       JOIN technology_catalog tc ON tc.technology_id = jt.technology_id
                       WHERE jt.job_id = j.id AND tc.status = 'published'
                   ))
            FROM ats_jobs j
            WHERE j.created_at >= %s
        """, (adesso - timedelta(days=3),))
        offerte_nuove, offerte_con_jt = cur.fetchone()
    return valuta_postgres(ultima_scrittura, offerte_nuove, offerte_con_jt, adesso)


def _valore_numerico(manifest: dict, sezione: str, campo: str, lato: str):
    valori = manifest.get(sezione) if isinstance(manifest, dict) else None
    if not isinstance(valori, dict) or campo not in valori:
        return None, f"manifest {sezione}.{campo}: valore {lato} assente"
    valore = valori[campo]
    if (isinstance(valore, bool) or not isinstance(valore, (int, float))
            or not math.isfinite(valore)):
        return None, (
            f"manifest {sezione}.{campo}: valore {lato} non numerico o non finito "
            f"({valore!r})"
        )
    return valore, None


def confronta_manifest(ultimo: dict, precedente: dict) -> Esito:
    """Confronta fill-rate percentuali; un calo di esattamente 4,0 pp passa."""
    allarmi = []
    confrontati = 0
    for sezione, campo in CAMPI_MANIFEST:
        nome = f"{sezione}.{campo}"
        attuale, errore_attuale = _valore_numerico(ultimo, sezione, campo, "ultimo")
        precedente_valore, errore_precedente = _valore_numerico(
            precedente, sezione, campo, "precedente"
        )
        errori = [errore for errore in (errore_attuale, errore_precedente) if errore]
        if errori:
            allarmi.extend(errori)
            continue
        confrontati += 1
        calo = Decimal(str(precedente_valore)) - Decimal(str(attuale))
        if calo > MASSIMO_CALO_PP:
            allarmi.append(
                f"manifest {nome}: calo {calo:.1f} pp "
                f"({precedente_valore:.1f}% -> {attuale:.1f}%; massimo consentito 4.0 pp)"
            )
    note = ()
    if confrontati == len(CAMPI_MANIFEST) and not allarmi:
        note = (
            (
                f"manifest technographics: {confrontati}/{len(CAMPI_MANIFEST)} coperture "
                "numeriche confrontate; nessun calo oltre 4.0 pp"
            ),
        )
    return Esito(tuple(allarmi), note)


def _leggi_manifest(percorso: Path) -> dict:
    manifest = json.loads(percorso.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise TypeError(f"{percorso}: la radice JSON non e' un oggetto")
    return manifest


def _percorso_export(cartella: str | os.PathLike | None) -> Path:
    return Path(cartella or os.environ.get("NIVULT_EXPORT_DIR") or EXPORT_DIR)


def controlla_manifest(cartella: str | os.PathLike | None = None) -> Esito:
    radice = _percorso_export(cartella)
    try:
        ultimo = _leggi_manifest(radice / "manifest-ultimo.json")
        precedente = _leggi_manifest(radice / "manifest-precedente.json")
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return Esito(allarmi=(f"manifest technographics: confronto non disponibile ({exc})",))
    return confronta_manifest(ultimo, precedente)


def sorgente_tecnologie(manifest: dict) -> str | None:
    if manifest.get("technology_fallback") is True:
        motivo = manifest.get("technology_fallback_reason")
        return f"fallback ({motivo})" if motivo else "fallback"
    for chiave in ("technologies_source", "technology_source"):
        valore = manifest.get(chiave)
        if isinstance(valore, str):
            return valore
    sorgenti = manifest.get("sources")
    if isinstance(sorgenti, dict) and isinstance(sorgenti.get("technologies"), str):
        return sorgenti["technologies"]
    return None


def _nomi(valori, origine: str) -> tuple[set[str], str | None]:
    if isinstance(valori, (str, bytes)):
        return set(), f"{origine}: atteso un elenco di nomi, non una stringa"
    try:
        elenco = list(valori)
    except TypeError:
        return set(), f"{origine}: elenco nomi non valido"
    if any(not isinstance(nome, str) or not nome for nome in elenco):
        return set(), f"{origine}: nomi vuoti o non stringa"
    return set(elenco), None


def valuta_coerenza(
    sorgente: str | None,
    canonical_published,
    nomi_export,
) -> Esito:
    """Verifica l'inclusione esatta dei nomi solo per export basati su JT."""
    normalizzata = (sorgente or "").strip().lower()
    if not normalizzata or "tecnologie_v1" in normalizzata or "fallback" in normalizzata:
        origine = sorgente or "assente"
        return Esito(allarmi=(
            (
                f"coerenza technographics: sorgente manifest {origine!r} in fallback/legacy; "
                "l'export non e' dichiarato da job_technologies, coerenza JT NON verificata"
            ),
        ))
    if normalizzata not in {"job_technologies", "job_technologies_published", "jt_published"}:
        return Esito(allarmi=(
            (
                f"coerenza technographics: sorgente manifest {sorgente!r} non riconosciuta; "
                "coerenza JT non verificata"
            ),
        ))

    pubblicati, errore_pubblicati = _nomi(canonical_published, "canonical_name published")
    esportati, errore_export = _nomi(nomi_export, "technologies DuckDB")
    if errore_pubblicati or errore_export:
        return Esito(allarmi=tuple(
            f"coerenza technographics: {errore}"
            for errore in (errore_pubblicati, errore_export) if errore
        ))
    if not pubblicati:
        return Esito(allarmi=(
            "coerenza technographics: 0 canonical_name published; controllo non misurabile",
        ))
    estranei = sorted(esportati - pubblicati)
    if estranei:
        esempi = ", ".join(repr(nome) for nome in estranei[:10])
        return Esito(allarmi=(
            (
                f"coerenza technographics: {len(estranei)} nomi technologies distinti "
                f"nell'export non sono canonical_name published ({esempi}); "
                f"export={len(esportati)}, published={len(pubblicati)}"
            ),
        ))
    return Esito(note=(
        (
            f"coerenza technographics JT: {len(esportati)} nomi technologies distinti "
            f"nell'export sono un sottoinsieme di {len(pubblicati)} canonical_name published "
            f"(sorgente {sorgente})"
        ),
    ))


def controlla_coerenza(
    dsn: str,
    manifest: dict | None = None,
    *,
    manifest_path: str | os.PathLike | None = None,
    duckdb_path: str | os.PathLike | None = None,
    pg_connect=None,
    duckdb_connect=None,
) -> Esito:
    if manifest is None:
        percorso = (Path(manifest_path) if manifest_path
                    else _percorso_export(None) / "manifest-ultimo.json")
        manifest = _leggi_manifest(percorso)
    sorgente = sorgente_tecnologie(manifest)
    normalizzata = (sorgente or "").strip().lower()
    if (not normalizzata or "tecnologie_v1" in normalizzata
            or "fallback" in normalizzata
            or normalizzata not in {
                "job_technologies", "job_technologies_published", "jt_published"
            }):
        return valuta_coerenza(sorgente, (), ())

    connect_pg = pg_connect or psycopg.connect
    with connect_pg(dsn, options=PG_READ_ONLY) as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT canonical_name
            FROM technology_catalog
            WHERE status = 'published'
        """)
        pubblicati = {riga[0] for riga in cur.fetchall()}
    if not pubblicati:
        return valuta_coerenza(sorgente, pubblicati, ())

    percorso_duckdb = str(
        duckdb_path or os.environ.get("API_CLIENTI_DB") or DUCKDB_PATH
    )
    connect_duckdb = duckdb_connect or duckdb.connect
    con = connect_duckdb(percorso_duckdb, read_only=True)
    try:
        righe = con.execute("""
            SELECT DISTINCT t
            FROM offerte, UNNEST(technologies) AS u(t)
            WHERE t IS NOT NULL AND t <> ''
            ORDER BY t
        """).fetchall()
    finally:
        con.close()
    return valuta_coerenza(sorgente, pubblicati, {riga[0] for riga in righe})
