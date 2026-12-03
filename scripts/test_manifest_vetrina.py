import json
from datetime import date

from nivult.ats import esporta


class CursorVuoto:
    itersize = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def execute(self, *args):
        return self

    def __iter__(self):
        return iter(())

    def fetchall(self):
        return []


class ConnessioneFinta:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def cursor(self, **_kwargs):
        return CursorVuoto()


def test_aziende_preserva_vetrina_esistente(tmp_path, monkeypatch):
    oggi = date.today().isoformat()
    iniziale = {
        "date": oggi,
        "rows": 123,
        "vetrina": {
            "date": oggi,
            "offerte": 123,
            "nuove_24h": 45,
            "chiuse_storico": 999,
        },
    }
    (tmp_path / "manifest-ultimo.json").write_text(json.dumps(iniziale))
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))
    monkeypatch.setattr(esporta, "carica_indice", lambda _path: {})
    monkeypatch.setattr(
        esporta.psycopg, "connect", lambda _dsn, **_kwargs: ConnessioneFinta())

    assert esporta.aziende("dsn-finto") == 0

    manifest = json.loads((tmp_path / "manifest-ultimo.json").read_text())
    assert manifest["rows"] == 123
    assert manifest["companies_rows"] == 0
    assert manifest["vetrina"]["offerte"] == 123
    assert manifest["vetrina"]["nuove_24h"] == 45
    assert manifest["vetrina"]["chiuse_storico"] == 999
    assert manifest["vetrina"]["aziende"] == 0
    assert not (tmp_path / "manifest-ultimo.json.tmp").exists()
