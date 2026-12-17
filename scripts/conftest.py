"""Guardia strutturale per TUTTI i test del repo (anche lanciati da scripts/).

Incidente 17/12/2026: un test che cambiava solo LOCK_PATH lasciava
esporta.CARTELLA=/opt/nivult/exports e la pulizia orfani cancellava la
staging viva. Qui:
1. export, lock, API clienti, vetrina SEO e file operativi puntano a tmp
   gia' all'import di conftest (prima dei test) e a un tmp_path per test;
2. qualunque tentativo di scrittura/cancellazione/rinomina/mkdir/rmtree
   sotto /opt/nivult o /mnt/HC_Volume_106941692 (anche via symlink o fd)
   solleva subito ScritturaProduzioneVietata, senza toccare il disco reale.
"""
from __future__ import annotations

import builtins
import io
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

RADICI_PRODUZIONE_VIETATE = (Path("/opt/nivult"), Path("/mnt/HC_Volume_106941692"))

ENV_SU_TMP = {
    "NIVULT_EXPORT_DIR": "exports",
    "EXPORT_DIR": "exports",
    "NIVULT_EXPORT_LOCK": "lock/nivult-export.lock",
    "NIVULT_EXPORT_WORKERS_FILE": "operativi/export-workers",
    "NIVULT_EXPORT_SALTA_FILE": "operativi/export-salta",
    "PAUSA_CATENA_FILE": "operativi/pausa-catena-fino",
    "NIVULT_TECH_SYNC_LOCK": "lock/nivult-tech-sync.lock",
    "API_CLIENTI_DB": "api-clienti/api-clienti.duckdb",
    "DUCKDB_TEMP_DIR": "duckdb-tmp",
    "PORTAL_EXPORT_DIR": "exports/filtered",
    "NIVULT_VETRINA_SEO_DIR": "vetrina-seo",
    "NIVULT_LAGO": "lago",
    "MODELLO_V1": "modelli/nivult-v1",
    "NIVULT_LOG_EXPORTA": "log/nivult-esporta.log",
    "NIVULT_LOG_API_CLIENTI": "log/nivult-api-clienti.log",
}

_FLAG_SCRITTURA_OS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


class ScritturaProduzioneVietata(RuntimeError):
    """Un test ha tentato di scrivere/cancellare sotto un percorso reale."""


def _candidati(percorso) -> list[Path]:
    if isinstance(percorso, int) and not isinstance(percorso, bool):
        try:
            link = os.readlink(f"/proc/self/fd/{percorso}")
        except OSError:
            return []
        if not link.startswith("/"):
            return []
        percorso = link
    if isinstance(percorso, bytes):
        percorso = os.fsdecode(percorso)
    if not isinstance(percorso, (str, os.PathLike)):
        return []
    testo = os.fspath(percorso)
    if not testo:
        return []
    try:
        return [Path(os.path.abspath(testo)), Path(os.path.realpath(testo))]
    except (OSError, ValueError):
        return []


def percorso_produzione_vietato(*percorsi) -> Path | None:
    for percorso in percorsi:
        for candidato in _candidati(percorso):
            for radice in RADICI_PRODUZIONE_VIETATE:
                if candidato == radice or radice in candidato.parents:
                    return candidato
    return None


def _controlla(*percorsi) -> None:
    vietato = percorso_produzione_vietato(*percorsi)
    if vietato is not None:
        raise ScritturaProduzioneVietata(
            f"GUARDIA TEST: scrittura/cancellazione vietata sul percorso reale "
            f"{vietato} (sotto /opt/nivult o /mnt/HC_Volume_106941692). "
            f"Usa tmp_path o monkeypatch sulle costanti del modulo.")


def _avvolgi_1path(func):
    if getattr(func, "_nivult_guard", False):
        return func

    def wrapper(percorso, *args, **kwargs):
        _controlla(percorso)
        return func(percorso, *args, **kwargs)

    wrapper._nivult_guard = True
    return wrapper


def _avvolgi_2path(func):
    if getattr(func, "_nivult_guard", False):
        return func

    def wrapper(src, dst, *args, **kwargs):
        _controlla(src, dst)
        return func(src, dst, *args, **kwargs)

    wrapper._nivult_guard = True
    return wrapper


def _avvolgi_dst(func):
    if getattr(func, "_nivult_guard", False):
        return func

    def wrapper(src, dst, *args, **kwargs):
        _controlla(dst)
        return func(src, dst, *args, **kwargs)

    wrapper._nivult_guard = True
    return wrapper


def _open_guardato(func):
    if getattr(func, "_nivult_guard", False):
        return func

    def wrapper(file, mode="r", *args, **kwargs):
        scrive = (any(ch in mode for ch in "wax+") if isinstance(mode, str)
                  else bool(mode & _FLAG_SCRITTURA_OS))
        if scrive:
            _controlla(file)
        return func(file, mode, *args, **kwargs)

    wrapper._nivult_guard = True
    return wrapper


def _os_open_guardato(func):
    if getattr(func, "_nivult_guard", False):
        return func

    def wrapper(percorso, flags, *args, **kwargs):
        if flags & _FLAG_SCRITTURA_OS:
            _controlla(percorso)
        return func(percorso, flags, *args, **kwargs)

    wrapper._nivult_guard = True
    return wrapper


def _dir_kwarg_guardato(func):
    if getattr(func, "_nivult_guard", False):
        return func

    def wrapper(*args, **kwargs):
        if kwargs.get("dir") is not None:
            _controlla(kwargs["dir"])
        return func(*args, **kwargs)

    wrapper._nivult_guard = True
    return wrapper


def _popen_guardato(func):
    if getattr(func, "_nivult_guard", False):
        return func

    def wrapper(*args, **kwargs):
        env = kwargs.get("env")
        if env is not None:
            for chiave in ENV_SU_TMP:
                if env.get(chiave):
                    _controlla(env[chiave])
        return func(*args, **kwargs)

    wrapper._nivult_guard = True
    return wrapper


def _installa_guardie_io() -> None:
    builtins.open = _open_guardato(builtins.open)
    io.open = _open_guardato(io.open)
    os.open = _os_open_guardato(os.open)
    for nome in ("mkdir", "makedirs", "remove", "unlink", "rmdir", "utime",
                 "chmod", "chown", "truncate", "mkfifo", "mknod"):
        if hasattr(os, nome):
            setattr(os, nome, _avvolgi_1path(getattr(os, nome)))
    for nome in ("rename", "replace", "link"):
        setattr(os, nome, _avvolgi_2path(getattr(os, nome)))
    os.symlink = _avvolgi_dst(os.symlink)
    shutil.rmtree = _avvolgi_1path(shutil.rmtree)
    shutil.move = _avvolgi_2path(shutil.move)
    for nome in ("copy", "copy2", "copyfile", "copytree"):
        setattr(shutil, nome, _avvolgi_dst(getattr(shutil, nome)))
    tempfile.mkdtemp = _dir_kwarg_guardato(tempfile.mkdtemp)
    tempfile.mkstemp = _dir_kwarg_guardato(tempfile.mkstemp)
    tempfile.NamedTemporaryFile = _dir_kwarg_guardato(tempfile.NamedTemporaryFile)
    subprocess.Popen = _popen_guardato(subprocess.Popen)


def _radice_sessione() -> Path:
    return Path(tempfile.gettempdir()) / f"nivult-test-guard-{os.getpid()}"


def _reindirizza_moduli_importati(radice: Path, monkeypatch=None) -> None:
    def imposta(modulo, nome: str, valore) -> None:
        if hasattr(modulo, nome):
            if monkeypatch is not None:
                monkeypatch.setattr(modulo, nome, valore)
            else:
                setattr(modulo, nome, valore)

    esporta = sys.modules.get("nivult.ats.esporta")
    if esporta is not None:
        imposta(esporta, "CARTELLA", str(radice / "exports"))
        imposta(esporta, "LOCK_PATH", str(radice / "lock" / "nivult-export.lock"))
    aggiorna = sys.modules.get("nivult.api_clienti.aggiorna")
    if aggiorna is not None:
        imposta(aggiorna, "CARTELLA", str(radice / "exports"))
        imposta(aggiorna, "DB_PATH", str(radice / "api-clienti" / "api-clienti.duckdb"))
    dati = sys.modules.get("nivult.api_clienti.dati")
    if dati is not None:
        imposta(dati, "PERCORSO", str(radice / "api-clienti" / "api-clienti.duckdb"))
    pagine_seo = sys.modules.get("nivult.ats.pagine_seo")
    if pagine_seo is not None:
        imposta(pagine_seo, "VETRINA_SEO_DEFAULT", radice / "vetrina-seo")


_installa_guardie_io()
for _chiave, _rel in ENV_SU_TMP.items():
    _valore = str(_radice_sessione() / _rel)
    if os.environ.get(_chiave) != _valore:
        os.environ[_chiave] = _valore
_reindirizza_moduli_importati(_radice_sessione())


@pytest.fixture(autouse=True)
def _isolamento_percorsi_reali(tmp_path, monkeypatch):
    radice = tmp_path / "_guardia_percorsi"
    for chiave, rel in ENV_SU_TMP.items():
        monkeypatch.setenv(chiave, str(radice / rel))
    _reindirizza_moduli_importati(radice, monkeypatch)
    yield radice
