import json
from pathlib import Path

from nivult.ats.sentinella import _export_del_giorno

OGGI = "2026-11-29"


def _manifest(cartella: Path, nome: str) -> None:
    (cartella / "manifest-ultimo.json").write_text(json.dumps({
        "date": OGGI,
        "state": "ready",
        "files": {"jobs": nome},
    }))


def test_manifest_atomico_valido(tmp_path):
    file = tmp_path / f"offerte-attive-{OGGI}-d8dc6d293b52.jsonl.gz"
    file.write_bytes(b"{}\\n")
    _manifest(tmp_path, file.name)

    assert _export_del_giorno(tmp_path, OGGI) == file


def test_manifest_o_file_assente_sono_ko(tmp_path):
    assert _export_del_giorno(tmp_path, OGGI) is None

    _manifest(tmp_path, f"offerte-attive-{OGGI}-mancante.jsonl.gz")
    assert _export_del_giorno(tmp_path, OGGI) is None


def test_file_tmp_ignorato(tmp_path):
    tmp = tmp_path / f"offerte-attive-{OGGI}-d8dc6d293b52.jsonl.gz.tmp"
    tmp.write_bytes(b"{}\\n")

    assert _export_del_giorno(tmp_path, OGGI) is None


def test_fallback_hash_e_legacy_senza_manifest(tmp_path):
    hashed = tmp_path / f"offerte-attive-{OGGI}-d8dc6d293b52.jsonl.gz"
    hashed.write_bytes(b"{}\\n")
    assert _export_del_giorno(tmp_path, OGGI) == hashed

    hashed.unlink()
    legacy = tmp_path / f"offerte-attive-{OGGI}.jsonl.gz"
    legacy.write_bytes(b"{}\\n")
    assert _export_del_giorno(tmp_path, OGGI) == legacy
