import json
from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest

from nivult.ats import tech_observability as obs

ADESSO = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def _pg(fetchone=(), fetchall=()):
    conn = mock.MagicMock()
    conn.__enter__.return_value = conn
    cur = mock.MagicMock()
    cur.__enter__.return_value = cur
    cur.fetchone.side_effect = fetchone
    cur.fetchall.return_value = fetchall
    conn.cursor.return_value = cur
    return conn, cur


def _manifest(valore=80.0):
    return {
        "coverage": {
            campo: valore
            for campo in ("technologies", "country", "salary_estimate", "remote", "seniority")
        },
        "coverage_aziende": {"domain": valore, "website": valore},
    }


def test_postgres_fresco_e_copertura_al_limite_passano():
    esito = obs.valuta_postgres(ADESSO - timedelta(hours=23, minutes=59), 100, 10, ADESSO)

    assert esito.ok
    assert any("<24h" in nota for nota in esito.note)
    assert any("10/100" in nota and "10.0%" in nota for nota in esito.note)


def test_postgres_24h_esatte_e_copertura_sotto_soglia_allarmano():
    esito = obs.valuta_postgres(ADESSO - timedelta(hours=24), 1000, 99, ADESSO)

    assert len(esito.allarmi) == 2
    assert any("24.0h" in allarme for allarme in esito.allarmi)
    assert any("9.9%" in allarme and "99/1000" in allarme
               for allarme in esito.allarmi)


def test_postgres_zero_nuove_rende_la_copertura_invalida():
    esito = obs.valuta_postgres(ADESSO, 0, 0, ADESSO)

    assert not esito.ok
    assert "0 offerte create" in esito.allarmi[0]
    assert "non misurabile" in esito.allarmi[0]


@pytest.mark.parametrize("nuove,coperte", [(-1, 0), (10, 11), (True, 0)])
def test_postgres_rifiuta_conteggi_non_validi(nuove, coperte):
    esito = obs.valuta_postgres(ADESSO, nuove, coperte, ADESSO)

    assert any("conteggi copertura invalidi" in allarme for allarme in esito.allarmi)


def test_adapter_postgres_apre_read_only_e_misura_solo_jt_published():
    conn, cur = _pg(fetchone=[(ADESSO - timedelta(hours=1),), (200, 20)])
    connect = mock.Mock(return_value=conn)

    esito = obs.controlla_postgres("dsn-sintetico", adesso=ADESSO, pg_connect=connect)

    assert esito.ok
    connect.assert_called_once_with("dsn-sintetico", options=obs.PG_READ_ONLY)
    assert "default_transaction_read_only=on" in connect.call_args.kwargs["options"]
    prima, seconda = [call.args[0] for call in cur.execute.call_args_list]
    assert "max(jt.created_at)" in prima and "tc.status = 'published'" in prima
    assert "j.created_at >= %s" in seconda and "EXISTS" in seconda
    assert "tc.status = 'published'" in seconda
    assert cur.execute.call_args_list[1].args[1] == (ADESSO - timedelta(days=3),)


def test_manifest_calo_di_esattamente_quattro_punti_passa():
    esito = obs.confronta_manifest(_manifest(80.0), _manifest(84.0))

    assert esito.ok
    assert "7/7" in esito.note[0]


def test_manifest_calo_oltre_quattro_punti_allarma_con_metriche():
    ultimo = _manifest(80.0)
    precedente = _manifest(80.0)
    ultimo["coverage"]["technologies"] = 75.9
    precedente["coverage"]["technologies"] = 80.0

    esito = obs.confronta_manifest(ultimo, precedente)

    assert len(esito.allarmi) == 1
    assert "coverage.technologies" in esito.allarmi[0]
    assert "4.1 pp" in esito.allarmi[0]
    assert "80.0% -> 75.9%" in esito.allarmi[0]
    assert not esito.note


@pytest.mark.parametrize("valore", [None, "80", True, float("nan"), float("inf")])
def test_manifest_valori_non_numerici_sono_errori(valore):
    ultimo = _manifest()
    ultimo["coverage"]["remote"] = valore

    esito = obs.confronta_manifest(ultimo, _manifest())

    assert len(esito.allarmi) == 1
    assert "coverage.remote" in esito.allarmi[0]
    if valore is None:
        assert "non numerico" in esito.allarmi[0]


def test_manifest_campo_assente_e_precedente_invalido_non_vengono_confrontati():
    ultimo = _manifest()
    precedente = _manifest()
    del ultimo["coverage"]["country"]
    precedente["coverage_aziende"]["website"] = "90"

    esito = obs.confronta_manifest(ultimo, precedente)

    assert len(esito.allarmi) == 2
    assert any("coverage.country" in testo and "assente" in testo
               for testo in esito.allarmi)
    assert any("coverage_aziende.website" in testo and "non numerico" in testo
               for testo in esito.allarmi)


def test_adapter_manifest_legge_ultimo_e_precedente(tmp_path):
    (tmp_path / "manifest-ultimo.json").write_text(json.dumps(_manifest(80)))
    (tmp_path / "manifest-precedente.json").write_text(json.dumps(_manifest(84)))

    assert obs.controlla_manifest(tmp_path).ok

    (tmp_path / "manifest-precedente.json").unlink()
    esito = obs.controlla_manifest(tmp_path)
    assert not esito.ok
    assert "manifest-precedente.json" in esito.allarmi[0]


def test_coerenza_sottoinsieme_esatto_passa():
    esito = obs.valuta_coerenza(
        "job_technologies", {"Python", "SAP"}, ["Python", "Python", "SAP"]
    )

    assert esito.ok
    assert "2 nomi" in esito.note[0]
    assert "2 canonical_name published" in esito.note[0]


def test_coerenza_zero_published_e_nomi_estranei_allarmano():
    vuoto = obs.valuta_coerenza("job_technologies", [], [])
    estraneo = obs.valuta_coerenza("job_technologies", {"Python"}, ["Python", "VBA"])

    assert "0 canonical_name published" in vuoto.allarmi[0]
    assert "1 nomi" in estraneo.allarmi[0]
    assert "'VBA'" in estraneo.allarmi[0]
    assert "export=2, published=1" in estraneo.allarmi[0]


@pytest.mark.parametrize("sorgente", [None, "tecnologie_v1", "job_technologies/fallback"])
def test_fallback_non_apre_db_e_non_dichiara_coerenza_jt(sorgente):
    pg_connect = mock.Mock()
    duckdb_connect = mock.Mock()
    manifest = {} if sorgente is None else {"technologies_source": sorgente}

    esito = obs.controlla_coerenza(
        "dsn-sintetico", manifest, pg_connect=pg_connect, duckdb_connect=duckdb_connect
    )

    assert not esito.ok
    assert "coerenza JT NON verificata" in esito.allarmi[0]
    pg_connect.assert_not_called()
    duckdb_connect.assert_not_called()


def test_adapter_coerenza_usa_duckdb_read_only_e_path_ambiente(monkeypatch):
    conn, cur = _pg(fetchall=[("Python",), ("SAP",)])
    pg_connect = mock.Mock(return_value=conn)
    duck = mock.MagicMock()
    duck.execute.return_value.fetchall.return_value = [("Python",), ("SAP",)]
    duckdb_connect = mock.Mock(return_value=duck)
    monkeypatch.setenv("API_CLIENTI_DB", "/tmp/export-sintetico.duckdb")

    esito = obs.controlla_coerenza(
        "dsn-sintetico", {"technologies_source": "job_technologies"},
        pg_connect=pg_connect, duckdb_connect=duckdb_connect,
    )

    assert esito.ok
    pg_connect.assert_called_once_with("dsn-sintetico", options=obs.PG_READ_ONLY)
    assert "WHERE status = 'published'" in cur.execute.call_args.args[0]
    duckdb_connect.assert_called_once_with("/tmp/export-sintetico.duckdb", read_only=True)
    assert "SELECT DISTINCT t" in duck.execute.call_args.args[0]
    assert "UNNEST(technologies)" in duck.execute.call_args.args[0]
    duck.close.assert_called_once_with()


def test_adapter_coerenza_usa_il_default_duckdb(monkeypatch):
    conn, _ = _pg(fetchall=[("Python",)])
    duck = mock.MagicMock()
    duck.execute.return_value.fetchall.return_value = [("Python",)]
    duckdb_connect = mock.Mock(return_value=duck)
    monkeypatch.delenv("API_CLIENTI_DB", raising=False)

    esito = obs.controlla_coerenza(
        "dsn-sintetico", {"sources": {"technologies": "job_technologies"}},
        pg_connect=mock.Mock(return_value=conn), duckdb_connect=duckdb_connect,
    )

    assert esito.ok
    duckdb_connect.assert_called_once_with(obs.DUCKDB_PATH, read_only=True)


def test_flag_fallback_vince_sulla_sorgente_jt_dichiarata():
    pg_connect = mock.Mock()
    duckdb_connect = mock.Mock()

    esito = obs.controlla_coerenza(
        "dsn-sintetico", {
            "technology_source": "job_technologies",
            "technology_fallback": True,
            "technology_fallback_reason": "catalogo vuoto",
        }, pg_connect=pg_connect, duckdb_connect=duckdb_connect,
    )

    assert not esito.ok
    assert "catalogo vuoto" in esito.allarmi[0]
    assert "coerenza JT NON verificata" in esito.allarmi[0]
    pg_connect.assert_not_called()
    duckdb_connect.assert_not_called()


def test_zero_published_non_apre_duckdb():
    conn, _ = _pg(fetchall=[])
    duckdb_connect = mock.Mock()

    esito = obs.controlla_coerenza(
        "dsn-sintetico", {"technology_source": "job_technologies"},
        pg_connect=mock.Mock(return_value=conn), duckdb_connect=duckdb_connect,
    )

    assert "0 canonical_name published" in esito.allarmi[0]
    duckdb_connect.assert_not_called()
