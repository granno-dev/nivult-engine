"""Test senza DB per scripts/migrazioni/2026-12-14/ripara_paese_stati.py."""
import datetime as dt
import importlib.util
from pathlib import Path

import pytest

from nivult.ats.geonames import configura_snapshot

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "migrazioni" / "2026-12-14" / "ripara_paese_stati.py"
MIGRATION_PATH = ROOT / "migrations" / "0137_ats_jobs_geo_repair_audit.sql"
SNAPSHOT_REALE = Path("/opt/nivult/wave3-snapshots/geonames.sqlite3")

spec = importlib.util.spec_from_file_location("ripara_paese_stati", SCRIPT_PATH)
ripara_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ripara_mod)


def _riga(**kw):
    base = {
        "id": "11111111-1111-1111-1111-111111111111",
        "platform_id": "bamboohr", "slug": "acme",
        "location": "Albuquerque, New Mexico", "city": None, "country": "MX",
        "geoname_id": 3996063, "geo_status": "resolved",
        "geo_snapshot_version": "2026-11-29T09:57:53+00:00",
        "remote_scope": None, "dq_version": "3A.1", "dq_normalized_at": None,
        "content_updated_at": None, "raw": {},
        "detail_job_id": "11111111-1111-1111-1111-111111111111",
        "state": "Guerrero", "postal_code": None,
        "latitude": 16.97, "longitude": -99.44, "geo_da": "geonames",
    }
    base.update(kw)
    return base


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("riga,atteso_da,atteso_a,regola", [
    (_riga(), "MX", "US", "R1_R2_R3_R4_localita_esplicita"),
    (_riga(location="Florham Park, New Jersey", country="JE", raw={
        "atsLocation": {"country": "United States", "state": "New Jersey"}}),
     "JE", "US", "R5_feed_raw"),
    (_riga(location="Lebanon", city="Lebanon", country="LB", platform_id="workable",
           raw={"countryCode": "US", "country": "United States", "state": "Ohio"}),
     "LB", "US", "R5_feed_raw"),
    (_riga(location=None, city=None, country="NE", platform_id="jsonld",
           raw={"jobLocation": {"address": {"addressCountry": "Nederland"}}}),
     "NE", "NL", "R5_feed_raw"),
    (_riga(location="Toronto, ON", country="BE", platform_id="breezy",
           raw={"location": {"country": {"id": "CA"}, "state": {"id": "ON"}}}),
     "BE", "CA", "R5_feed_raw"),
    (_riga(location="München, DE", country="US"), "US", "DE", "R1_R2_R3_R4_localita_esplicita"),
    (_riga(location="Napoli, NA", country="NA"), "NA", "IT", "R1_R2_R3_R4_localita_esplicita"),
])
def test_fascia_a_ripara_con_prova(riga, atteso_da, atteso_a, regola):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        out = ripara_mod.valuta_fascia_a(riga, None)
        assert out is not None
        assert out["prev_country"] == atteso_da
        assert out["new_country"] == atteso_a
        assert out["regola"] == regola
        assert out["fascia_a_piena"] is True
        assert out["new_geo_status"] == "resolved"
        # Idempotenza: rieseguire sulla riga gia' riparata non produce nulla
        gia_riparata = {
            **riga, "country": out["new_country"], "city": out["new_city"],
            "geoname_id": out["new_geoname_id"], "geo_status": out["new_geo_status"],
            "geo_snapshot_version": out["new_geo_snapshot_version"],
            "remote_scope": out["new_remote_scope"], "dq_version": out["new_dq_version"],
            "state": out["new_state"], "latitude": out["new_latitude"],
            "longitude": out["new_longitude"], "geo_da": out["new_geo_da"],
        }
        assert ripara_mod.valuta_fascia_a(gia_riparata, None) is None
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("riga", [
    _riga(location="Manchester", country="JM"),          # fascia B ambigua -> non risolta
    _riga(location="Charlotte", country="VC"),           # fascia B citta' singola senza raw
    _riga(location="N/A", country="TK"),                 # mai azzerare il paese
    _riga(location="Puebla", country="MX"),              # gia' corretto
    _riga(location="Berlin, Germany", country="US", raw={"countryCode": "US"}),  # conflitto
    _riga(location="Colombia", city="Colombia", country="CO", platform_id="jsonld",
          state="Huila Department",
          raw={"jobLocation": {"address": {
              "addressCountry": "CU", "addressRegion": "Huila Department",
              "addressLocality": "Colombia"}}}),  # refuso feed CU/CO + regione CO
])
def test_fascia_b_conflitti_e_non_azzeramento_saltati(riga):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        assert ripara_mod.valuta_fascia_a(riga, None) is None
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_coordinate_dichiarate_dal_feed_non_sovrascritte():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        riga = _riga(location="Lebanon", city="Lebanon", country="LB",
                     raw={"countryCode": "US", "state": "Ohio"},
                     latitude=40.0, longitude=-80.0, geo_da="dichiarato")
        out = ripara_mod.valuta_fascia_a(riga, None)
        assert (out["new_latitude"], out["new_longitude"], out["new_geo_da"]) == (
            40.0, -80.0, "dichiarato")
        assert out["new_state"] == "Ohio"
    finally:
        configura_snapshot(None)


def test_finestra_oraria_utc_e_stop_23():
    mezzogiorno = dt.datetime(2026, 12, 14, 12, 0, tzinfo=dt.UTC)
    assert ripara_mod.nella_finestra(mezzogiorno, "08:00-22:30") is True
    assert ripara_mod.nella_finestra(mezzogiorno.replace(hour=7, minute=59), "08:00-22:30") is False
    assert ripara_mod.nella_finestra(mezzogiorno.replace(hour=22, minute=30), "08:00-22:30") is False
    assert ripara_mod.nella_finestra(mezzogiorno.replace(hour=23, minute=0), "08:00-23:59") is False
    with pytest.raises(ValueError):
        ripara_mod.nella_finestra(mezzogiorno, "notte")


def test_guardia_proc_esclude_flusso_e_se_stessi(tmp_path):
    def scrivi(pid, cmd):
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(cmd.replace(" ", "\x00").encode())

    scrivi(101, "/opt/nivult/engine/.venv/bin/python -m nivult.ats.esporta --fast")
    scrivi(102, "/opt/nivult/engine/.venv/bin/python -m nivult.ats.esporta --flusso")
    scrivi(103, "pg_basebackup -D /backup")
    scrivi(104, "python -m nivult.ats.company_shadow")
    scrivi(105, "python -m nivult.api_clienti.aggiorna")
    scrivi(106, "/bin/bash /opt/nivult/ats-nightly.sh")
    scrivi(999, "python -m nivult.ats.esporta")
    trovati = ripara_mod.processi_bloccanti(proc_root=tmp_path, escludi_pid=999)
    assert len(trovati) == 5
    assert all("999" not in t and "--flusso" not in t for t in trovati)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_serve_raw_check_copre_anche_fuori_dai_44():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        assert ripara_mod.serve_raw_check("workday", "München, DE", "US") is True
        assert ripara_mod.serve_raw_check("jsonld", "Emmen LU", "LU") is True
        assert ripara_mod.serve_raw_check("workable", "Lebanon", "LB") is True
        assert ripara_mod.serve_raw_check("jsonld", None, "NE") is True
        assert ripara_mod.serve_raw_check("greenhouse", "Detmold", "DE") is False
        assert ripara_mod.serve_raw_check("bamboohr", "Brandon, Manitoba", "CA") is False
    finally:
        configura_snapshot(None)


def test_sql_lotti_audit_e_rollback_condizionato():
    assert "FOR UPDATE SKIP LOCKED" in ripara_mod.SQL_LOCK_LOTTO
    assert "ORDER BY j.id" in ripara_mod.SQL_LOCK_LOTTO
    assert "ON CONFLICT (job_id) DO NOTHING" in ripara_mod.SQL_INSERT_AUDIT
    assert "j.country IS NOT DISTINCT FROM a.new_country" in ripara_mod.SQL_ROLLBACK_JOB
    assert "d.state IS NOT DISTINCT FROM a.new_state" in ripara_mod.SQL_ROLLBACK_DETTAGLIO
    assert "a.prev_detail_exists" in ripara_mod.SQL_ROLLBACK_DETTAGLIO
    with pytest.raises(ValueError):
        ripara_mod.ripara("postgresql://finto", lotto=500)


def test_migrazione_0137_scope_ats_e_campi_completi():
    sql = MIGRATION_PATH.read_text(encoding="utf-8")
    head = "\n".join(sql.splitlines()[:5])
    assert "-- nivult:scope ats" in head
    assert "-- nivult:require-table public.ats_jobs" in head
    for col in ("prev_country", "prev_city", "prev_geoname_id", "prev_geo_status",
                "prev_geo_snapshot_version", "prev_remote_scope", "prev_dq_version",
                "prev_state", "prev_postal_code", "prev_latitude REAL",
                "prev_longitude REAL", "prev_geo_da", "new_country", "new_state",
                "rolled_back_at"):
        assert col in sql


# ── Giro 2 (14/12 sera): salti D1/D2 contati, D4.1 in fascia A, residui ────

from collections import Counter


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("riga,atteso_a", [
    (_riga(location="Philadelphia PA", country="PA"), "US"),
    (_riga(location="US-NY-Jamaica", country="JM", platform_id="icims"), "US"),
    (_riga(location="MD - Olney", country="MD"), "US"),
    (_riga(location="86 - MIGNE AUXANCES", country="MQ", platform_id="agenzie"), "FR"),
    (_riga(location="Nottinghamshire", country="TK", platform_id="workday"), "GB"),
    (_riga(location="317 Commercial St. NE, Albuquerque NM 87102", country="NE"), "US"),
    (_riga(location="SAINT JEAN DES MAUVRETS", country="JE", platform_id="agenzie"), "FR"),
])
def test_giro2_d4_1_forme_esplicite_in_fascia_a(riga, atteso_a):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        out = ripara_mod.valuta_fascia_a(riga, None)
        assert out is not None
        assert out["new_country"] == atteso_a
        assert out["regola"] == "R1_R2_R3_R4_localita_esplicita"
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("riga,motivo_contatore", [
    # D1: città univoca altrove, feed senza prova -> saltata e contata
    (_riga(location="Berlin", country="NL", platform_id="jsonld",
           raw={"countryCode": "NL"}), "saltate_conflitto_feed"),
    (_riga(location="Beringe Limburg Netherlands", country="DE", platform_id="jsonld",
           raw={"countryCode": "DE"}), "saltate_conflitto_feed"),
    (_riga(location="Latin America", country="US", platform_id="jsonld",
           raw={"countryCode": "IT"}), "saltate_conflitto_feed"),
    # D2: più paesi nella stessa stringa -> saltata e contata
    (_riga(location="Charlotte, New York, Santa Clara, Remote - US, Canada",
           country="US", platform_id="greenhouse"), "saltate_multi_paese"),
    # D4.2: micro-territorio da città singola -> resta e viene conteggiato
    (_riga(location="Norfolk", country="NF", platform_id="jsonld"), "residuo_micro_fascia_b"),
    (_riga(location="Jersey", country="JE", platform_id="jsonld"), "residuo_micro_fascia_b"),
])
def test_giro2_saltate_e_residui_contati(riga, motivo_contatore):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        contatori = Counter()
        assert ripara_mod.valuta_fascia_a(riga, None, contatori=contatori) is None
        assert contatori[motivo_contatore] == 1
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_giro2_conflitto_feed_marcato_nel_geo():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        riga = _riga(location="Berlin", country="NL", platform_id="jsonld",
                     raw={"countryCode": "NL"})
        geo = ripara_mod.geografia_pubblica(
            riga["location"], riga["country"], riga["state"], riga["city"],
            raw=riga["raw"])
        assert geo["country"] == "DE"
        assert geo["motivo_salto"] == "conflitto_feed"
        assert geo["conflitto"] is True
    finally:
        configura_snapshot(None)
