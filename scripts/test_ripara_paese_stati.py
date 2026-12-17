"""Test senza DB per scripts/migrazioni/2026-12-14/ripara_paese_stati.py."""
import datetime as dt
import gzip
import importlib.util
import os
from collections import Counter
from pathlib import Path

import pytest

from nivult.ats.geonames import configura_snapshot, resolver_globale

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
    if base["country"] != "MX" and "state" not in kw:
        base["state"] = None  # «Guerrero» e' del default MX, non degli altri paesi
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


def test_lotto_fuori_misura_rifiutato():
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


# ── G3 (15/12): ripristino marcatori nel secondo UPDATE + pre-volo trigger ──

def test_g3_secondo_update_tocca_solo_marcatori():
    """Il secondo UPDATE deve toccare SOLO profiled_at/tec_v1_at: se toccasse
    una colonna della lista `UPDATE OF` di trg_wave3a_enrichment_invalidation
    (BEFORE), il trigger lo riazzererebbe nello stesso statement."""
    sql = ripara_mod.SQL_RIPRISTINA_MARCATORI
    set_clause = sql.split("SET", 1)[1].split("WHERE", 1)[0]
    assegnate = {riga.split("=")[0].strip() for riga in set_clause.split(",")}
    assert assegnate == {"profiled_at", "tec_v1_at"}
    assert not (assegnate & ripara_mod.COLONNE_TRIGGER_INVALIDAZIONE), \
        f"colonne che riattiverebbero il trigger: {assegnate & ripara_mod.COLONNE_TRIGGER_INVALIDAZIONE}"
    # idempotente: ripristina solo se azzerati dal trigger
    assert "profiled_at IS NULL" in sql and "tec_v1_at IS NULL" in sql


def test_g3_audit_e_select_portano_i_marcatori():
    assert "prev_profiled_at" in ripara_mod.SQL_INSERT_AUDIT
    assert "prev_tec_v1_at" in ripara_mod.SQL_INSERT_AUDIT
    assert "j.profiled_at" in ripara_mod.SQL_RIGHE_PER_ID
    assert "j.tec_v1_at" in ripara_mod.SQL_RIGHE_PER_ID
    sql = MIGRATION_PATH.read_text(encoding="utf-8")
    assert "prev_profiled_at TIMESTAMPTZ" in sql
    assert "prev_tec_v1_at TIMESTAMPTZ" in sql


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_g3_valuta_fascia_a_riporta_i_marcatori():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        quando = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
        out = ripara_mod.valuta_fascia_a(
            _riga(profiled_at=quando, tec_v1_at=quando), None)
        assert out is not None
        assert out["prev_profiled_at"] == quando
        assert out["prev_tec_v1_at"] == quando
    finally:
        configura_snapshot(None)


class _ConnFinto:
    """Connessione finta per il pre-volo: risponde alle query del pre-volo."""

    def __init__(self, trigger, slot):
        self._trigger = trigger
        self._slot = slot

    def execute(self, sql, params=None):
        assert "FOR UPDATE" not in sql
        if "FROM pg_trigger" in sql:
            return _Righe(self._trigger)
        if "FROM pg_replication_slots" in sql:
            return _Righe(self._slot)
        raise AssertionError(f"query non prevista dal finto: {sql[:60]}")


class _Righe:
    def __init__(self, righe):
        self._righe = righe

    def fetchall(self):
        return self._righe

    def fetchone(self):
        return self._righe[0] if self._righe else None


def _trigger_ok():
    corpo_noop = "BEGIN\n    RETURN NULL;\nEND;"
    return [(tab, nome, corpo_noop if nome == "ats_jobs_export_raw_outbox" else "BEGIN RETURN NEW; END;")
            for tab, nomi in ripara_mod.TRIGGER_ATTESI.items() for nome in nomi]


def _slot_ok(wal_bytes=500_000_000):
    return [("n5_replica_v2", True, False, wal_bytes, None)]


def test_preflight_ok_con_trigger_e_slot_sani():
    esito = ripara_mod.preflight_trigger_e_replica(
        _ConnFinto(_trigger_ok(), _slot_ok()), conferma=False)
    assert esito["problemi"] == []
    assert esito["outbox_fast_track_inerte"] is True
    assert esito["slot"][0]["slot"] == "n5_replica_v2"


def test_preflight_blocca_trigger_non_atteso_e_outbox_attivo():
    trigger = _trigger_ok() + [("ats_jobs", "trg_coda_nascosta", "BEGIN INSERT INTO coda VALUES (NEW.id); RETURN NEW; END;")]
    esito = ripara_mod.preflight_trigger_e_replica(
        _ConnFinto(trigger, _slot_ok()), conferma=False)
    assert any("trg_coda_nascosta" in p for p in esito["problemi"])
    with pytest.raises(SystemExit):
        ripara_mod.preflight_trigger_e_replica(
            _ConnFinto(trigger, _slot_ok()), conferma=True)

    trigger_outbox = [("ats_jobs", "ats_jobs_export_raw_outbox",
                       "BEGIN INSERT INTO ats_jobs_export_outbox VALUES (NEW.id) ON CONFLICT (job_id) DO UPDATE SET queued_at = now(); RETURN NEW; END;")] \
        + [t for t in _trigger_ok() if t[1] != "ats_jobs_export_raw_outbox"]
    esito = ripara_mod.preflight_trigger_e_replica(
        _ConnFinto(trigger_outbox, _slot_ok()), conferma=False)
    assert any("outbox" in p.lower() for p in esito["problemi"])
    assert esito["outbox_fast_track_inerte"] is False


def test_preflight_blocca_slot_con_xmin_o_troppo_wal():
    slot_xmin = [("n5_replica_v2", True, True, 400_000, None)]
    esito = ripara_mod.preflight_trigger_e_replica(
        _ConnFinto(_trigger_ok(), slot_xmin), conferma=False)
    assert any("xmin" in p for p in esito["problemi"])
    with pytest.raises(SystemExit):
        ripara_mod.preflight_trigger_e_replica(
            _ConnFinto(_trigger_ok(), slot_xmin), conferma=True)

    slot_wal = _slot_ok(wal_bytes=20 * 1024**3)  # 20 GB trattenuti
    esito = ripara_mod.preflight_trigger_e_replica(
        _ConnFinto(_trigger_ok(), slot_wal), conferma=False, max_wal_slot_gb=8.0)
    assert any("GB di WAL" in p for p in esito["problemi"])
    with pytest.raises(SystemExit):
        ripara_mod.preflight_trigger_e_replica(
            _ConnFinto(_trigger_ok(), slot_wal), conferma=True, max_wal_slot_gb=8.0)


# ── Giro 4 (15/12 sera): --salva-righe per campioni senza rileggere il DB ──

def test_giro4_salva_righe_formato_riga():
    esito = {
        "job_id": "11111111-1111-1111-1111-111111111111",
        "regola": "R5_feed_raw",
        "prev_country": "MX", "new_country": "US",
        "prev_state": "Guerrero", "new_state": "New Mexico",
        "prev_city": None, "new_city": "Albuquerque",
    }
    riga = ripara_mod.riga_salvataggio(
        esito, "Albuquerque, New Mexico", "United States", "New Mexico")
    assert riga == {
        "job_id": "11111111-1111-1111-1111-111111111111",
        "regola": "R5_feed_raw",
        "location": "Albuquerque, New Mexico",
        "paese_raw": "United States",
        "stato_raw": "New Mexico",
        "prev_country": "MX", "new_country": "US",
        "prev_state": "Guerrero", "new_state": "New Mexico",
        "prev_city": None, "new_city": "Albuquerque",
    }


def test_giro4_salva_righe_rifiutato_con_conferma():
    with pytest.raises(ValueError, match="salva-righe"):
        ripara_mod.ripara("postgresql://finto", conferma=True,
                          salva_righe="/tmp/x.jsonl.gz")


# ── Giro 4b (16/12 notte): --solo-chiavi e concorrenza per campo ──

def test_giro4b_solo_chiavi_caricamento_plain_e_gz(tmp_path):
    plain = tmp_path / "chiavi.txt"
    plain.write_text(
        "11111111-1111-1111-1111-111111111111\n"
        "# commento\n"
        "\n"
        "  22222222-2222-2222-2222-222222222222  \n")
    assert ripara_mod.carica_solo_chiavi(str(plain)) == {
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
    }
    gz = tmp_path / "chiavi.txt.gz"
    with gzip.open(gz, "wt", encoding="utf-8") as f:
        f.write("33333333-3333-3333-3333-333333333333\n")
    assert ripara_mod.carica_solo_chiavi(str(gz)) == {
        "33333333-3333-3333-3333-333333333333"}


def test_giro4b_concorrenza_per_campo_sql():
    # ats_jobs: l'UPDATE vale solo se anche location e' quella letta
    sql = ripara_mod.SQL_UPDATE_JOB
    for guardia in ("country IS NOT DISTINCT FROM %(prev_country)s",
                    "city IS NOT DISTINCT FROM %(prev_city)s",
                    "location IS NOT DISTINCT FROM %(prev_location)s"):
        assert guardia in sql
    # offerte_dettagli: UPDATE condizionato su tutti i campi geo letti
    sql = ripara_mod.SQL_UPDATE_DETTAGLIO
    for guardia in ("state IS NOT DISTINCT FROM %(prev_state)s",
                    "postal_code IS NOT DISTINCT FROM %(prev_postal_code)s",
                    "latitude IS NOT DISTINCT FROM %(prev_latitude)s",
                    "longitude IS NOT DISTINCT FROM %(prev_longitude)s",
                    "geo_da IS NOT DISTINCT FROM %(prev_geo_da)s"):
        assert guardia in sql
    # INSERT solo per il dettaglio mancante (riga cambiata -> ON CONFLICT
    # DO NOTHING, nessuna sovrascrittura)
    assert "ON CONFLICT (job_id) DO NOTHING" in ripara_mod.SQL_INSERT_DETTAGLIO
    # il vecchio upsert incondizionato non deve piu' esserci
    assert not hasattr(ripara_mod, "SQL_UPSERT_DETTAGLIO")


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_giro4b_valuta_fascia_a_riporta_location():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        out = ripara_mod.valuta_fascia_a(_riga(location="München, DE", country="US"), None)
        assert out is not None
        assert out["prev_location"] == "München, DE"
        assert out["new_country"] == "DE"
    finally:
        configura_snapshot(None)


# ── Giro 5 (16/12): --salva-varianti per il dizionario Placeholder ──

def test_giro5_salva_varianti_rifiutato_con_conferma():
    with pytest.raises(ValueError, match="salva-varianti"):
        ripara_mod.ripara("postgresql://finto", conferma=True,
                          salva_varianti="/tmp/v.jsonl.gz")


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_giro5_salva_varianti_cattura_fascia_a_invariato_e_no_raw(tmp_path, monkeypatch):
    import json

    id_a = "11111111-1111-1111-1111-111111111111"
    id_b = "22222222-2222-2222-2222-222222222222"
    id_c = "33333333-3333-3333-3333-333333333333"
    riga_a = _riga(id=id_a, location="München, DE", country="US", raw={})
    riga_b = _riga(id=id_b, location="London", city=None, country="NP",
                   platform_id="workable", raw={})
    tuple_a = tuple(riga_a.get(k) for k in (
        "id", "platform_id", "slug", "location", "city", "country",
        "geoname_id", "geo_status", "geo_snapshot_version", "remote_scope",
        "dq_version", "dq_normalized_at", "content_updated_at", "raw",
        "profiled_at", "tec_v1_at", "detail_job_id", "state", "postal_code",
        "latitude", "longitude", "geo_da"))
    tuple_b = tuple(riga_b.get(k) for k in (
        "id", "platform_id", "slug", "location", "city", "country",
        "geoname_id", "geo_status", "geo_snapshot_version", "remote_scope",
        "dq_version", "dq_normalized_at", "content_updated_at", "raw",
        "profiled_at", "tec_v1_at", "detail_job_id", "state", "postal_code",
        "latitude", "longitude", "geo_da"))

    class _Conn:
        def execute(self, sql, params=None):
            if "SET " in sql:
                return _Righe([])
            if "FROM ats_jobs j\n WHERE j.expired_at IS NULL\n   AND j.id >" in sql:
                if params[0] == "00000000-0000-0000-0000-000000000000":
                    return _Righe([(id_a, "bamboohr", "München, DE", None, "US"),
                                   (id_b, "workable", "London", None, "NP"),
                                   (id_c, "greenhouse", "Detmold", "Detmold", "DE")])
                return _Righe([])
            if "WHERE j.id = ANY(%s::uuid[])" in sql:
                per_id = {id_a: tuple_a, id_b: tuple_b}
                return _Righe([per_id[i] for i in params[0] if i in per_id])
            if "to_regclass" in sql:
                return _Righe([(None,)])
            raise AssertionError(sql[:80])

        def close(self):
            pass

    monkeypatch.setattr(ripara_mod.psycopg, "connect", lambda *a, **k: _Conn())
    monkeypatch.setattr(ripara_mod, "processi_bloccanti", list)
    monkeypatch.setattr(ripara_mod, "preflight_trigger_e_replica",
                        lambda *a, **k: {"problemi": [], "slot": []})
    monkeypatch.setattr(ripara_mod, "_riepilogo_aziende_e_ponte", lambda *a: {})
    monkeypatch.setattr(ripara_mod, "stima_wal_gb", lambda *a: {})
    configura_snapshot(SNAPSHOT_REALE)
    out_path = tmp_path / "varianti.jsonl.gz"
    try:
        out = ripara_mod.ripara("postgresql://finto", salva_varianti=str(out_path))
        assert out["conteggi"]["viste"] == 3
        assert out["conteggi"]["fascia_a"] == 1
    finally:
        configura_snapshot(None)
    with gzip.open(out_path, "rt", encoding="utf-8") as f:
        recs = [json.loads(line) for line in f]
    cand = {r["job_id"]: r for r in recs if r["tipo"] == "candidato"}
    no_raw = [r for r in recs if r["tipo"] == "no_raw"]
    assert cand[id_a]["fascia_a"] is True
    assert cand[id_a]["new_country"] == "DE"
    assert cand[id_a]["sf_c"] == "DE"
    assert cand[id_b]["fascia_a"] is False
    assert cand[id_b]["sf_status"] == "unresolved"
    assert cand[id_b]["eff_c"] == "NP"
    assert len(no_raw) == 1
    assert no_raw[0]["location"] == "Detmold"
    assert no_raw[0]["n"] == 1
    assert no_raw[0]["sf_c"] == "DE"


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_giro5_geo_precalcolata_e_cache_serve_equivalenti(monkeypatch):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        riga = _riga(location="München, DE", country="US")
        geo = ripara_mod.geografia_pubblica(
            riga["location"], riga["country"], riga["state"], riga["city"], raw=riga["raw"])
        assert ripara_mod.valuta_fascia_a(riga, None) == ripara_mod.valuta_fascia_a(riga, None, _geo=geo)

        chiamate = []
        originale = ripara_mod.serve_raw_check

        def spia(pid, loc, old):
            chiamate.append((pid in ripara_mod.PID_CON_RAW, loc, old))
            return originale(pid, loc, old)

        monkeypatch.setattr(ripara_mod, "serve_raw_check", spia)
        lotti = [[("11111111-1111-1111-1111-111111111111", "bamboohr", "München, DE", None, "US")
                  for _ in range(1000)] for _ in range(3)]
        lotti.append([])

        class _Conn:
            def execute(self, sql, params=None):
                if "SET " in sql:
                    return _Righe([])
                if "FROM ats_jobs j\n WHERE j.expired_at IS NULL\n   AND j.id >" in sql:
                    return _Righe(lotti.pop(0))
                if "WHERE j.id = ANY(%s::uuid[])" in sql:
                    return _Righe([])
                if "to_regclass" in sql:
                    return _Righe([(None,)])
                raise AssertionError(sql[:80])

            def close(self):
                pass

        monkeypatch.setattr(ripara_mod.psycopg, "connect", lambda *a, **k: _Conn())
        monkeypatch.setattr(ripara_mod, "processi_bloccanti", list)
        monkeypatch.setattr(ripara_mod, "preflight_trigger_e_replica",
                            lambda *a, **k: {"problemi": [], "slot": []})
        monkeypatch.setattr(ripara_mod, "_riepilogo_aziende_e_ponte", lambda *a: {})
        monkeypatch.setattr(ripara_mod, "stima_wal_gb", lambda *a: {})
        out = ripara_mod.ripara("postgresql://finto", limite=2500)
        assert out["conteggi"]["viste"] == 3000
        assert chiamate == [(True, "München, DE", "US")]
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_giro6_set_local_synchronous_commit_solo_nel_lotto_conferma(
        monkeypatch, tmp_path):
    configura_snapshot(SNAPSHOT_REALE)
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)  # non dipende dall'ora
    statements = []

    class _RigheTx:
        def __init__(self, righe):
            self._righe = righe
            self.rowcount = len(righe)

        def fetchall(self):
            return self._righe

        def fetchone(self):
            return self._righe[0] if self._righe else None

    class _Tx:
        def __enter__(self):
            statements.append(("BEGIN", None))
            return self

        def __exit__(self, *exc):
            statements.append(("COMMIT", None))
            return False

    id_x = "11111111-1111-1111-1111-111111111111"
    r = _riga(profiled_at=None, tec_v1_at=None)
    tupla = tuple(r[k] for k in [
        "id", "platform_id", "slug", "location", "city", "country",
        "geoname_id", "geo_status", "geo_snapshot_version", "remote_scope",
        "dq_version", "dq_normalized_at", "content_updated_at", "raw",
        "profiled_at", "tec_v1_at", "detail_job_id", "state", "postal_code",
        "latitude", "longitude", "geo_da"])

    class _Conn:
        info = type("Info", (), {
            "transaction_status": ripara_mod.psycopg.pq.TransactionStatus.IDLE})

        def execute(self, sql, params=None):
            statements.append((sql, params))
            if sql.startswith("SET "):
                return _RigheTx([])
            if "to_regclass" in sql:
                return _RigheTx([("ats_jobs_geo_repair_audit",)])
            if "j.id >" in sql:
                if params[0] != "00000000-0000-0000-0000-000000000000":
                    return _RigheTx([])
                return _RigheTx([(id_x, "jsonld", "Albuquerque, New Mexico",
                                  None, "MX")])
            if "FOR UPDATE" in sql:
                return _RigheTx([(id_x,)])
            if "j.id = ANY(%s::uuid[])" in sql:
                return _RigheTx([tupla])
            if "UPDATE ats_jobs" in sql and "SET country" in sql:
                return _RigheTx([(1,)])
            if "UPDATE ats_jobs" in sql and "SET profiled_at" in sql:
                return _RigheTx([(1,)])
            if "UPDATE offerte_dettagli" in sql:
                return _RigheTx([(1,)])
            if "INSERT INTO" in sql:
                return _RigheTx([(1,)])
            raise AssertionError(sql[:80])

        def transaction(self):
            return _Tx()

        def close(self):
            pass

    monkeypatch.setattr(ripara_mod.psycopg, "connect", lambda *a, **k: _Conn())
    monkeypatch.setattr(ripara_mod, "processi_bloccanti", list)
    monkeypatch.setattr(ripara_mod, "preflight_trigger_e_replica",
                        lambda *a, **k: {"problemi": [], "slot": []})
    monkeypatch.setattr(ripara_mod, "_riepilogo_aziende_e_ponte", lambda *a: {})
    monkeypatch.setattr(ripara_mod, "stima_wal_gb", lambda *a: {})
    monkeypatch.setattr(ripara_mod, "_puo_vacuum", lambda *a: False)
    try:
        out = ripara_mod.ripara("postgresql://finto", conferma=True, pausa_ms=0, _senza_piano_solo_test=True,
                                cursore=str(tmp_path / "cursore.json"),
                                finestra="00:00-23:00")
        assert out["conteggi"]["riparate"] == 1
    finally:
        configura_snapshot(None)

    sqls = [s for s, _p in statements]
    idx_set = [i for i, s in enumerate(sqls)
               if "SET LOCAL synchronous_commit" in s]
    assert len(idx_set) == 1, sqls
    i_set = idx_set[0]
    assert sqls[i_set - 1] == "BEGIN"
    assert any("UPDATE ats_jobs" in s and "SET country" in s
               for s in sqls[i_set:])
    assert any(s == "COMMIT" for s in sqls[i_set:])

    statements.clear()
    configura_snapshot(SNAPSHOT_REALE)
    try:
        ripara_mod.ripara("postgresql://finto", pausa_ms=0,
                          cursore=str(tmp_path / "cursore2.json"))
    finally:
        configura_snapshot(None)
    assert not any("SET LOCAL synchronous_commit" in s for s, _p in statements)


# ── Giro 8 (17/12): conservazione di regione/citta' coerenti col paese nuovo ──

def _riga_g8(**kw):
    base = {
        "id": "11111111-1111-1111-1111-111111111111",
        "platform_id": "bamboohr", "slug": "acme",
        "location": None, "city": None, "country": None,
        "geoname_id": None, "geo_status": None, "geo_snapshot_version": None,
        "remote_scope": None, "dq_version": None, "dq_normalized_at": None,
        "content_updated_at": None, "raw": {}, "detail_job_id": None,
        "state": None, "postal_code": None,
        "latitude": None, "longitude": None, "geo_da": None,
    }
    base.update(kw)
    return base


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("kw,paese,regione_attesa", [
    ({"location": None, "state": "London",
      "raw": {"countryCode": "GB", "state": "London"}}, "GB", "London"),
    ({"location": None, "state": "東京",
      "raw": {"countryCode": "JP", "state": "東京"}}, "JP", "東京"),
    ({"location": "Islandwide", "state": "Singapore",
      "raw": {"countryCode": "SG", "state": "Singapore"}}, "SG", "Singapore"),
    ({"location": "IVORYDALE INNOVATION CENTER", "state": "Ohio (OH)",
      "raw": {"countryCode": "US"}}, "US", "Ohio (OH)"),
    ({"location": "Keltern", "state": "Baden-Wuerttemberg",
      "raw": {"countryCode": "DE", "state": "Baden-Wuerttemberg"}}, "DE", "Baden-Wuerttemberg"),
    ({"location": None, "state": "Genf GE",
      "raw": {"countryCode": "CH", "state": "Genf GE"}}, "CH", "Genf GE"),
    ({"location": "[Gloucestershire] Thornbury", "state": "Gloucestershire",
      "raw": {"countryCode": "GB"}}, "GB", "Gloucestershire"),
])
def test_g8_conserva_regione_coerente(kw, paese, regione_attesa):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        out = ripara_mod.valuta_fascia_a(_riga_g8(**kw), None)
        assert out is not None
        assert out["new_country"] == paese
        assert out["new_state"] == regione_attesa
        senza = ripara_mod.valuta_fascia_a(_riga_g8(**kw), None, conserva_coerenti=False)
        assert senza is not None and senza["new_state"] is None
    finally:
        configura_snapshot(None)


def _geo_risolto_senza_citta(paese, regione, geonameid):
    return {
        "country": paese, "state": regione, "city": None,
        "geoname_id": geonameid, "geo_status": "resolved", "remote_scope": None,
        "latitude": None, "longitude": None, "conflitto": False, "motivo_salto": None,
    }


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("kw,geo,paese,citta_attesa,geonameid_atteso", [
    ({"location": "Toledo, OH", "city": "Toledo", "country": "MX", "state": "Ohio"},
     _geo_risolto_senza_citta("US", "Ohio", 5165418), "US", "Toledo", 5174035),
    ({"location": "London, Ohio", "city": "London", "country": "GB"},
     _geo_risolto_senza_citta("US", "Ohio", 5165418), "US", "London", 4517009),
    ({"location": "Hong Kong SAR, Wan Chai", "city": "Hong Kong", "country": "GB"},
     _geo_risolto_senza_citta("HK", None, 1819729), "HK", "Hong Kong", 1819729),
])
def test_g8_conserva_citta_coerente_e_geoname(kw, geo, paese, citta_attesa, geonameid_atteso):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        r = _riga_g8(**kw)
        out = ripara_mod.valuta_fascia_a(r, None, _geo=geo)
        assert out is not None
        assert out["new_country"] == paese
        assert out["new_city"] == citta_attesa
        assert out["new_geoname_id"] == geonameid_atteso
        senza = ripara_mod.valuta_fascia_a(r, None, _geo=geo, conserva_coerenti=False)
        assert senza is not None and senza["new_city"] is None
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_g8_non_conserva_citta_in_regione_diversa():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        r = _riga_g8(location="Toledo, Michigan", city="Toledo", country="MX", state="Michigan")
        out = ripara_mod.valuta_fascia_a(
            r, None, _geo=_geo_risolto_senza_citta("US", "Michigan", 5267773))
        assert out is not None
        assert out["new_city"] is None
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("stato,paese", [
    ("Not specified", "US"),
    ("Other / Non-US", "US"),
    ("Anywhere", "HK"),
    ("Remote", "US"),
    ("UNAVAILABLE", "US"),
    ("Freiburgstrasse 20, 3010 Bern BE", "CH"),
])
def test_g8_non_conserva_regione_incoerente_o_spazzatura(stato, paese):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        out = ripara_mod.valuta_fascia_a(
            _riga_g8(location=None, state=stato, raw={"countryCode": paese}), None)
        assert out is not None
        assert out["new_country"] == paese
        assert out["new_state"] is None
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("citta,loc,paese,raw,geo", [
    ("Palazzo", "Milano, Lombardia", "IT", {"countryCode": "IT"},
     _geo_risolto_senza_citta("IT", "Lombardy", 3174619)),
])
def test_g8_non_conserva_citta_edificio(citta, loc, paese, raw, geo):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        out = ripara_mod.valuta_fascia_a(
            _riga_g8(location=loc, city=citta, country="MX", raw=raw), None, _geo=geo)
        assert out is not None
        assert out["new_country"] == paese
        assert out["new_city"] is None
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("citta,loc,paese,raw,geo", [
    ("On", "Scarborough,ON", "CA", {"countryCode": "CA", "state": "ON"},
     _geo_risolto_senza_citta("CA", "Ontario", 6093943)),
    ("Me", "Portsmouth, ME", "US", {"countryCode": "US"},
     _geo_risolto_senza_citta("US", "Maine", 4972902)),
])
def test_g8_sigla_nel_campo_citta_e_dubbia_esce_offerta(citta, loc, paese, raw, geo):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        cont, reg = Counter(), {}
        out = ripara_mod.valuta_fascia_a(
            _riga_g8(location=loc, city=citta, country="MX", raw=raw), None, _geo=geo,
            contatori=cont, _registro=reg)
        assert out is None
        assert cont["saltate_dubbie_geo"] == 1
        assert next(iter(reg["dubbie"]))[0] == citta
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("campo,valore,vecchio,nuovo,atteso", [
    ("state", "Victoria", "AU", "CA", "dubbio"),
    ("state", "Ontario", "CA", "US", "dubbio"),
    ("state", "Limburg", "NL", "DE", "altro_paese"),
    ("state", "Córdoba", "AR", "ES", "coerente"),
    ("state", "Ohio", "US", "FR", "altro_paese"),
    ("state", "La Rioja", "AR", "ES", "dubbio"),
    ("state", "Punjab", "PK", "IN", "dubbio"),
    ("state", "London", None, "GB", "coerente"),
    ("state", "東京", None, "JP", "coerente"),
    ("state", "Region Hovedstaden", None, "DK", "coerente"),
    ("state", "Co. Dublin", None, "IE", "coerente"),
    ("state", "Gwent", None, "GB", "coerente"),
    ("state", "Dubai, United Arab Emirates", None, "AE", "coerente"),
    ("state", "Not specified", None, "US", "spazzatura"),
    ("city", "On", "MX", "CA", "dubbio"),
    ("city", "Palazzo", "MX", "IT", "spazzatura"),
])
def test_g8_classifica_valore_geo_tre_esiti(campo, valore, vecchio, nuovo, atteso):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        esito, _ = ripara_mod.classifica_valore_geo(
            resolver_globale(), nuovo, vecchio, valore, campo=campo)
        assert esito == atteso
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_g8_valore_finale_unico_toledo_michigan():
    """Python e' l'unica autorita': citta' NULL in new_city e keep_city falso."""
    configura_snapshot(SNAPSHOT_REALE)
    try:
        r = _riga_g8(location="Toledo, Michigan", city="Toledo", country="MX", state="Michigan")
        out = ripara_mod.valuta_fascia_a(
            r, None, _geo=_geo_risolto_senza_citta("US", "Michigan", 5267773))
        assert out["new_city"] is None and out["keep_city"] is False
        assert "keep_city" in ripara_mod.SQL_UPDATE_JOB  # solo come controllo
        assert "CASE WHEN" not in ripara_mod.SQL_UPDATE_JOB
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
def test_g8_id_regione_non_sostituisce_geoname_citta_risolta():
    configura_snapshot(SNAPSHOT_REALE)
    try:
        geo = {"country": "US", "state": None, "city": "Toledo", "geoname_id": 5174035,
               "geo_status": "resolved", "remote_scope": None, "latitude": 41.6, "longitude": -83.5,
               "conflitto": False, "motivo_salto": None}
        r = _riga_g8(location="Toledo, OH", city=None, country="MX", state="Ohio")
        out = ripara_mod.valuta_fascia_a(r, None, _geo=geo)
        assert out["new_city"] == "Toledo" and out["new_geoname_id"] == 5174035
        assert out["new_state"] == "Ohio"
    finally:
        configura_snapshot(None)


# --- Invariante «mai degradare» nell'UPDATE SQL (Postgres usa-e-getta) -------
# Si esegue solo con NIVULT_TEST_PG_DSN (un Postgres con «usa-e-getta» nel nome,
# mai la produzione); altrimenti e' saltato.
def _dsn_usa_e_getta():
    import psycopg
    dsn = os.environ["NIVULT_TEST_PG_DSN"]
    nome = psycopg.conninfo.conninfo_to_dict(dsn).get("dbname", "")
    if "usa_e_getta" not in nome:
        pytest.exit(f"database '{nome}' non e' usa_e_getta: stop prima del DROP")
    return dsn


_CASI_E2E = [
    ("toledo-michigan", {"location": "Toledo, Michigan", "city": "Toledo", "country": "MX",
                             "state": "Michigan", "raw": {"countryCode": "US"}}, "US"),
    ("london", {"location": None, "city": None, "country": None, "state": "London",
                    "raw": {"countryCode": "GB", "state": "London"}}, "GB"),
    ("tokyo", {"location": None, "city": None, "country": None, "state": "東京",
                   "raw": {"countryCode": "JP", "state": "東京"}}, "JP"),
    ("ohio-fr", {"location": None, "city": None, "country": "US", "state": "Ohio",
                     "raw": {"countryCode": "FR"}}, "FR"),
    ("victoria-ca", {"location": None, "city": None, "country": "AU", "state": "Victoria",
                         "raw": {"countryCode": "CA"}}, "CA"),
]


@pytest.mark.skipif(not os.environ.get("NIVULT_TEST_PG_DSN"), reason="serve un Postgres usa-e-getta")
@pytest.mark.parametrize("nome,kw,paese", _CASI_E2E, ids=[c[0] for c in _CASI_E2E])
def test_g8_giro_vero_valuta_update_audit_annulla(nome, kw, paese, monkeypatch):
    """Giro completo su Postgres usa-e-getta: valuta -> UPDATE -> audit -> annulla
    -> ripristino identico. Il valore in DB, nell'audit e nel dizionario e' lo stesso."""
    import psycopg
    configura_snapshot(SNAPSHOT_REALE)
    dsn = _dsn_usa_e_getta()
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    try:
        with psycopg.connect(dsn, autocommit=True) as c:
            _schema_usa_e_getta(c)
            jid = "00000000-0000-0000-0000-0000000000a1"
            _ins_job(c, jid, kw["country"], kw["city"], kw["location"], kw["raw"])
            c.execute("INSERT INTO offerte_dettagli (job_id, state) VALUES (%s,%s)", (jid, kw["state"]))
            q_job = "SELECT country, city, location, geoname_id, geo_status, geo_snapshot_version," \
                    " remote_scope, dq_version, dq_normalized_at FROM ats_jobs"
            q_det = "SELECT state, postal_code, latitude, longitude, geo_da FROM offerte_dettagli"
            prima = (c.execute(q_job).fetchone(), c.execute(q_det).fetchone())
            riga = _riga_db(c, jid)  # come in produzione: riga letta dal DB vero
            p = ripara_mod.valuta_fascia_a(riga, None)
            if nome == "victoria-ca":
                # giro 7: «Victoria» e' regione AU e CA: dubbia, l'offerta esce
                # e il DB resta identico
                assert p is None
                assert (c.execute(q_job).fetchone(), c.execute(q_det).fetchone()) == prima
                return
            assert p is not None and p["new_country"] == paese, nome
            p = {**p, "batch_id": str(__import__("uuid").uuid4())}
            assert c.execute(ripara_mod.SQL_UPDATE_JOB, p).rowcount == 1
            c.execute(ripara_mod.SQL_INSERT_AUDIT, p)
            assert c.execute(ripara_mod.SQL_UPDATE_DETTAGLIO, p).rowcount == 1
            # valore in DB == audit == dizionario
            db_city = c.execute("SELECT city FROM ats_jobs").fetchone()[0]
            db_state = c.execute("SELECT state FROM offerte_dettagli").fetchone()[0]
            a_city, a_state = c.execute(
                "SELECT new_city, new_state FROM ats_jobs_geo_repair_audit").fetchone()
            assert (db_city, db_state) == (p["new_city"], p["new_state"]) == (a_city, a_state)
            esiti = {"toledo-michigan": (None, "Michigan"), "london": (None, "London"),
                     "tokyo": (None, "東京"), "ohio-fr": (None, None)}
            if nome in esiti:
                assert (db_city, db_state) == esiti[nome], nome
            st = Counter()
            ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0, finestra="00:00-23:59",
                                st=st, t0=0)
            assert st["rollback_non_ripristinati"] == 0
            dopo = (c.execute(q_job).fetchone(), c.execute(q_det).fetchone())
            assert dopo == prima, nome
            assert c.execute("SELECT rolled_back_at IS NOT NULL FROM ats_jobs_geo_repair_audit").fetchone()[0]
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not os.environ.get("NIVULT_TEST_PG_DSN"), reason="serve un Postgres usa-e-getta")
def test_g8_annulla_non_marca_se_non_ripristina(monkeypatch):
    import psycopg
    dsn = _dsn_usa_e_getta()
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    with psycopg.connect(dsn, autocommit=True) as c:
        _schema_usa_e_getta(c)
        jid = "00000000-0000-0000-0000-0000000000a2"
        _ins_job(c, jid, "US", "Altrove", None, {})
        c.execute("""INSERT INTO ats_jobs_geo_repair_audit (job_id, batch_id, regola, prev_country,
                     new_country, new_city, prev_detail_exists)
                     VALUES (%s, gen_random_uuid(), 'x', 'MX', 'US', 'Toledo', false)""", (jid,))
        st = Counter()
        ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0, finestra="00:00-23:59",
                            st=st, t0=0)
        assert st["rollback_non_ripristinati"] == 1
        assert c.execute("SELECT rolled_back_at IS NULL FROM ats_jobs_geo_repair_audit").fetchone()[0]


# --- Giro 6 ------------------------------------------------------------------
@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("campo,valore,vecchio,nuovo,attesi", [
    ("state", "CT", "IT", "US", {"dubbio"}),
    ("state", "Catania (CT)", "US", "IT", {"coerente", "dubbio"}),
    ("state", "Hartford, CT", None, "US", {"coerente", "dubbio"}),
    ("city", "Ste-Julie", "US", "CA", {"coerente", "dubbio"}),
    ("city", "Ter Apel", "DE", "NL", {"coerente", "dubbio"}),
    ("state", "Centre", None, "FR", {"coerente"}),
    ("state", "84", None, "FR", {"dubbio"}),
    ("state", "Manchester", "US", "GB", {"coerente"}),
    ("state", "Southampton", "US", "GB", {"coerente"}),
    ("state", "Limburg", "NL", "BE", {"coerente"}),
    ("state", "Luxembourg", "LU", "BE", {"coerente"}),
    ("state", "Córdoba", None, "ES", {"coerente"}),
    ("state", "Ohio", "US", "FR", {"altro_paese"}),
    ("state", "Ohio", None, "FR", {"dubbio"}),
    ("state", "12 Main Street", None, "US", {"spazzatura"}),
    ("state", "Maryland", None, "US", {"coerente"}),
    ("state", "Maryland", "GB", "US", {"coerente"}),
])
def test_giro6_classifica_nel_dubbio_mai_tolto(campo, valore, vecchio, nuovo, attesi):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        esito, motivo = ripara_mod.classifica_valore_geo(
            resolver_globale(), nuovo, vecchio, valore, campo=campo)
        assert esito in attesi, (valore, esito, motivo)
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("loc,vecchio,atteso", [
    ("Columbia", "US", "Columbia"), ("Odessa", "US", "Odessa"),
    ("Freiburg", "DE", "Freiburg"), ("Normandie", "FR", "Normandie"),
    ("Castel san giovanni", "GG", None), ("Atlanta GA", "GA", None),
    ("Pfäffikon SZ", "SZ", None), ("La Châtre", "LA", None),
    ("Columbia, SC", "US", None),
    ("29 - Brest", "BY", None), ("SG, 048583", "CH", None),
    ("64 - Bayonne", "FR", None), ("974 - Saint-Denis", "FR", None),
    ("978 - Saint-Martin", "FR", None), ("47550 BOE", "FR", None),
    ("79108 Freiburg", "DE", None), ("48149 Münster", "DE", None),
    ("FR, 31560", "FR", None), ("DE, 18198", "DE", None),
    ("75, FR", "FR", None), ("G, EC", "GB", None),
    ("Various, VA", "US", "VA"), ("Various, CO", "US", "CO"),
    ("Various, Georgia", "US", "Georgia"), ("N/A, WA", "US", "WA"),
    ("N/A, IN", "US", "IN"), ("Hybrid, VA", "US", "VA"),
    ("Remote - KY", "GB", "KY"), ("NC- Remote", "US", "NC"),
    ("Multiple Locations - Portland Metro", "US", "Portland Metro"),
    ("606 - Douglas", "US", "Douglas"),
    ("Ontario", "CA", "Ontario"), ("South Holland", "NL", "South Holland"),
    ("Lombardia", "IT", "Lombardia"),
])

def test_giro6_nome_solo_del_vecchio(loc, vecchio, atteso):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        assert ripara_mod.nome_solo_del_vecchio(resolver_globale(), loc, vecchio) == atteso
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("loc,nuovo,atteso", [
    ("1100 Marshall Way, Laboratory - Hospital", "MH", False),
    ("Southampton, Southampton", "BM", False),
    ("Saltisford Office Park, Ansell Way, Warwick, England", "BM", False),
    ("St Peter Port, GG, GY1 1HB", "GG", True), ("St. Croix, VI", "VI", True),
    ("Cruz Bay, VI", "VI", True), ("Charlotte Amalie, US Virgin Islands", "VI", True),
    ("Scrub Island, British Virgin Islands", "VG", True), ("Montecarlo, MC", "MC", True),
    ("St Martins, Guernsey", "GG", True), ("Paris, France", "FR", True),
])
def test_giro7_territorio_provato(loc, nuovo, atteso):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        assert ripara_mod.territorio_provato(resolver_globale(), loc, nuovo) is atteso
    finally:
        configura_snapshot(None)


def test_giro6_no_conserva_coerenti_vietato_con_conferma():
    with pytest.raises(SystemExit):
        ripara_mod.ripara("dbname=mai_usato", conferma=True, conserva_coerenti=False)


_MIGR_DIR = Path(__file__).resolve().parent.parent / "migrations"


def _schema_usa_e_getta(c):
    """Schema ATS VERO (0117 + 0137, trigger compresi), mai colonne finte."""
    c.execute("DROP SCHEMA public CASCADE"); c.execute("CREATE SCHEMA public")
    c.execute((_MIGR_DIR / "0117_ats_runtime_consolidation.sql").read_text())
    c.execute((_MIGR_DIR / "0137_ats_jobs_geo_repair_audit.sql").read_text())
    c.execute("INSERT INTO ats_platforms (id, name, api_type) VALUES ('jsonld', 'jsonld', 'json')"
              " ON CONFLICT DO NOTHING")


def _riga_db(c, jid):
    return ripara_mod._riga_da_tuple(c.execute(ripara_mod.SQL_RIGHE_PER_ID, ([jid],)).fetchone())


def _ins_job(c, jid, country, city, location, raw):
    import json as _j
    c.execute("INSERT INTO ats_jobs (id, platform_id, slug, external_id, title, url, location, city,"
              " country, raw) VALUES (%s, 'jsonld', 's', %s, 't', %s, %s, %s, %s, %s::jsonb)",
              (jid, jid, f"https://x.test/{jid}", location, city, country, _j.dumps(raw or {})))


_Q_JOB = "SELECT country, city, geoname_id, geo_status, dq_version FROM ats_jobs"
_Q_DET = "SELECT state, postal_code, latitude, longitude, geo_da FROM offerte_dettagli"


def _prepara_toledo(c, con_dettaglio: bool):
    jid = "00000000-0000-0000-0000-0000000000b1"
    kw = {"location": "Toledo, Michigan", "city": "Toledo", "country": "MX", "state": None,
          "raw": {"countryCode": "US"}}
    _ins_job(c, jid, kw["country"], kw["city"], kw["location"], kw["raw"])
    if con_dettaglio:
        kw["state"] = "Michigan"
        c.execute("INSERT INTO offerte_dettagli (job_id, state) VALUES (%s,%s)", (jid, "Michigan"))
    riga = _riga_db(c, jid)
    p = ripara_mod.valuta_fascia_a(riga, None)
    assert p is not None and p["new_country"] == "US"
    return jid, {**p, "batch_id": str(__import__("uuid").uuid4())}


_PG = pytest.mark.skipif(not os.environ.get("NIVULT_TEST_PG_DSN"), reason="serve un Postgres usa-e-getta")


@_PG
def test_giro6_caso3_dettaglio_riscritto_fra_lettura_e_scrittura(monkeypatch):
    import psycopg
    configura_snapshot(SNAPSHOT_REALE)
    try:
        with psycopg.connect(_dsn_usa_e_getta(), autocommit=True) as c:
            _schema_usa_e_getta(c)
            _jid, p = _prepara_toledo(c, con_dettaglio=True)
            prima = (c.execute(_Q_JOB).fetchone(), c.execute(_Q_DET).fetchone())
            c.execute("UPDATE offerte_dettagli SET state = 'Ohio'")  # il cron dettagli
            st = Counter()
            assert ripara_mod.scrivi_riga(c, p, st) is False
            assert st["saltate_concorrenza_dettaglio"] == 1
            assert c.execute(_Q_JOB).fetchone() == prima[0]  # job NON aggiornato
            assert c.execute("SELECT count(*) FROM ats_jobs_geo_repair_audit").fetchone()[0] == 0
    finally:
        configura_snapshot(None)


@_PG
def test_giro6_caso2_dettaglio_inserito_si_cancella(monkeypatch):
    import psycopg
    configura_snapshot(SNAPSHOT_REALE)
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    try:
        with psycopg.connect(_dsn_usa_e_getta(), autocommit=True) as c:
            _schema_usa_e_getta(c)
            _jid, p = _prepara_toledo(c, con_dettaglio=False)
            assert p["new_geo_status"] == "resolved"
            prima = c.execute(_Q_JOB).fetchone()
            assert ripara_mod.scrivi_riga(c, p, Counter()) is True
            assert c.execute("SELECT count(*) FROM offerte_dettagli").fetchone()[0] == 1
            st = Counter()
            ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0,
                                finestra="00:00-23:59", st=st, t0=0)
            assert st["rollback_non_ripristinati"] == 0 and st["rollback_dettagli"] == 1
            assert c.execute(_Q_JOB).fetchone() == prima
            assert c.execute("SELECT count(*) FROM offerte_dettagli").fetchone()[0] == 0
            assert c.execute("SELECT rolled_back_at IS NOT NULL FROM ats_jobs_geo_repair_audit"
                             ).fetchone()[0]
    finally:
        configura_snapshot(None)


@_PG
def test_giro6_caso1_dettaglio_cambiato_prima_dell_annullamento(monkeypatch):
    import psycopg
    configura_snapshot(SNAPSHOT_REALE)
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    try:
        with psycopg.connect(_dsn_usa_e_getta(), autocommit=True) as c:
            _schema_usa_e_getta(c)
            _jid, p = _prepara_toledo(c, con_dettaglio=True)
            assert ripara_mod.scrivi_riga(c, p, Counter()) is True
            dopo_scrittura = c.execute(_Q_JOB).fetchone()
            c.execute("UPDATE offerte_dettagli SET state = 'Ohio'")  # il cron dettagli
            st = Counter()
            ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0,
                                finestra="00:00-23:59", st=st, t0=0)
            assert st["rollback_non_ripristinati"] == 1 and st["rollback_eseguiti"] == 0
            assert c.execute(_Q_JOB).fetchone() == dopo_scrittura  # job NON toccato
            assert c.execute("SELECT state FROM offerte_dettagli").fetchone()[0] == "Ohio"
            assert c.execute("SELECT rolled_back_at IS NULL FROM ats_jobs_geo_repair_audit"
                             ).fetchone()[0]
    finally:
        configura_snapshot(None)


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("stato,paese", [
    ("Koshi", "CH"), ("Madhesh", "IE"), ("Niger State", "NE"),
    ("Kantonsspital 37, 6004 Luzern LU", "CH"),
])
def test_giro6_regione_di_terzo_paese_o_non_indirizzo_e_dubbia(stato, paese):
    """Regione di un paese che non e' il vecchio, o cifre senza parola di via:
    nel dubbio l'offerta esce (giro 6, B6/B7), il valore non si toglie."""
    configura_snapshot(SNAPSHOT_REALE)
    try:
        cont = Counter()
        out = ripara_mod.valuta_fascia_a(
            _riga_g8(location=None, state=stato, raw={"countryCode": paese}), None, cont)
        assert out is None and cont["saltate_dubbie_geo"] == 1
    finally:
        configura_snapshot(None)


# ── Giro 8: si applica un PIANO (test di comportamento) ────────────────────
def _scrivi_piano(tmp_path, voci, nome="piano.jsonl.gz"):
    import json as _j
    p = tmp_path / nome
    with gzip.open(p, "wt", encoding="utf-8") as f:
        for v in voci:
            f.write(_j.dumps(v) + "\n")
    sha = ripara_mod.sha256_file(p)
    Path(str(p) + ".meta.json").write_text(_j.dumps({"sha256": sha, "righe": len(voci)}))
    return str(p), sha


_VOCE = {"job_id": "00000000-0000-0000-0000-0000000000b1", "regola": "R5_feed_raw",
         "prima": {"country": "MX", "state": None, "city": "Toledo"},
         "dopo": {"country": "US", "state": "Michigan", "city": None}}


def test_giro8_sha_sbagliato_e_righe_fermano_prima_della_connessione(tmp_path):
    p, sha = _scrivi_piano(tmp_path, [_VOCE])
    with pytest.raises(SystemExit, match="sha256"):
        ripara_mod.applica_piano("dbname=mai_usato", p, "0" * 64, conferma=True,
                                 cursore=str(tmp_path / "c.json"))
    Path(p + ".meta.json").write_text(f'{{"sha256": "{sha}", "righe": 2}}')
    with pytest.raises(SystemExit, match="righe"):
        ripara_mod.applica_piano("dbname=mai_usato", p, sha, conferma=True,
                                 cursore=str(tmp_path / "c.json"))


def test_giro8_conferma_senza_piano_si_ferma():
    with pytest.raises(SystemExit):
        ripara_mod.main(["--conferma"])
    with pytest.raises(SystemExit, match="piano"):
        ripara_mod.ripara("dbname=mai_usato", conferma=True)
    with pytest.raises(SystemExit, match="--piano"):
        ripara_mod.verifica_piano(None, None)


def test_giro8_cursore_di_un_altro_piano(tmp_path):
    p, sha = _scrivi_piano(tmp_path, [_VOCE])
    c = tmp_path / "c.json"
    c.write_text('{"piano_sha256": "' + 'f' * 64 + '", "indice": 0, "ritenta": []}')
    with pytest.raises(SystemExit, match="un altro piano"):
        ripara_mod.applica_piano("dbname=mai_usato", p, sha, conferma=True, cursore=str(c))


def test_giro8_colonne_non_geo_come_il_cron():
    from nivult.ats.dettagli import COLONNE
    geo = {"job_id", "state", "postal_code", "latitude", "longitude", "geo_da"}
    assert set(ripara_mod.COLONNE_DETTAGLIO_NON_GEO) == set(COLONNE) - geo


@pytest.mark.skipif(not SNAPSHOT_REALE.exists(), reason="snapshot GeoNames assente")
@pytest.mark.parametrize("loc,vecchio,nuovo,feed,atteso", [
    ("São Paulo JK, SP, BR, +2 more…", "BR", "IN", False, "sigla_vecchio_dopo_stato"),
    ("São Paulo JK, SP, BR", "BR", "IN", False, "sigla_vecchio_dopo_stato"),
    ("North Wales", "GB", "US", False, "gb_us_senza_stato_usa"),
    ("Talacre, North Wales", "GB", "US", False, "gb_us_senza_stato_usa"),
    ("North Wales, PA", "GB", "US", False, None),
    ("US-PA-North Wales", "GB", "US", False, None),
    ("Cambridge", "GB", "US", True, None),
    ("Barcelona, Spain or Amsterdam, Netherlands", "ES", "NL", False,
     "due_paesi_vecchio_fra_loro"),
    ("Lebanon, TN", "LB", "US", False, None),
    ("Jersey City", "JE", "US", False, None),
    ("Albuquerque, New Mexico", "MX", "US", False, None),
    ("Jamaica, NY", "JM", "US", False, None),
    ("Denmark, WI, US", "DK", "US", False, None),
])
def test_giro8_esclusioni_capocantiere(loc, vecchio, nuovo, feed, atteso):
    configura_snapshot(SNAPSHOT_REALE)
    try:
        assert ripara_mod.esclusione_giro8(resolver_globale(), loc, vecchio, nuovo,
                                           feed_valido=feed) == atteso
    finally:
        configura_snapshot(None)


_MIGR = Path(__file__).resolve().parent.parent / "migrations"
_JID = _VOCE["job_id"]
_HASH_JOB = ("SELECT md5(string_agg(concat_ws('|', id, country, city, location, geoname_id,"
             " geo_status, geo_snapshot_version, remote_scope, dq_version, dq_normalized_at,"
             " profiled_at, tec_v1_at, raw::text), ';' ORDER BY id)) FROM ats_jobs")
_HASH_DET = ("SELECT md5(coalesce(string_agg(concat_ws('|', job_id, state, postal_code,"
             " latitude, longitude, geo_da, management_level, recruiter::text), ';'"
             " ORDER BY job_id), '')) FROM offerte_dettagli")


@pytest.fixture
def ats_vero(monkeypatch):
    """Schema ATS VERO (0117 + 0137, trigger compresi) su Postgres usa-e-getta."""
    if not os.environ.get("NIVULT_TEST_PG_DSN"):
        pytest.skip("serve un Postgres usa-e-getta")
    import psycopg
    dsn = _dsn_usa_e_getta()
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")
        c.execute((_MIGR / "0117_ats_runtime_consolidation.sql").read_text())
        c.execute((_MIGR / "0137_ats_jobs_geo_repair_audit.sql").read_text())
        c.execute("INSERT INTO ats_platforms (id, name, api_type) VALUES ('jsonld', 'jsonld', 'json') ON CONFLICT DO NOTHING")
        c.execute("INSERT INTO ats_jobs (id, platform_id, slug, external_id, title, url, location,"
                  " city, country, raw, profiled_at, tec_v1_at) VALUES (%s, 'jsonld', 's', 'e1',"
                  " 't', 'https://x.test/1', 'Toledo, Michigan', 'Toledo', 'MX',"
                  " '{\"countryCode\": \"US\"}', now(), now())", (_JID,))
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a: True)
    configura_snapshot(SNAPSHOT_REALE)
    yield dsn
    configura_snapshot(None)


def _applica(dsn, tmp_path, nome="c.json", voci=(_VOCE,)):
    p, sha = _scrivi_piano(tmp_path, list(voci), nome=nome + ".gz")
    return ripara_mod.applica_piano(dsn, p, sha, conferma=True, cursore=str(tmp_path / nome),
                                    lotto=10, pausa_ms=0, controlla_ambiente=False)


def _annulla(dsn):
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as c:
        return ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0,
                                   finestra="00:00-23:00", st=Counter(), t0=0.0)


def _hash(dsn):
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as c:
        return c.execute(_HASH_JOB).fetchone()[0], c.execute(_HASH_DET).fetchone()[0]


def _q(dsn, sql, *a):
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as c:
        return c.execute(sql, a).fetchall()


def test_giro8_pg_doppio_ciclo_e_hash_identico(ats_vero, tmp_path):
    h0 = _hash(ats_vero)
    out = _applica(ats_vero, tmp_path, "c1.json")
    assert out["conteggi"] == {"scritta": 1, "marcatori_ripristinati": 1}, out
    assert _q(ats_vero, "SELECT country, profiled_at IS NOT NULL FROM ats_jobs")[0] == ("US", True)
    b1 = _q(ats_vero, "SELECT batch_id FROM ats_jobs_geo_repair_audit")[0][0]
    assert _annulla(ats_vero)["conteggi"]["rollback_eseguiti"] == 1
    assert _hash(ats_vero) == h0
    out = _applica(ats_vero, tmp_path, "c2.json")
    assert out["conteggi"] == {"scritta": 1, "marcatori_ripristinati": 1}, out
    b2 = _q(ats_vero, "SELECT batch_id FROM ats_jobs_geo_repair_audit")[0][0]
    assert b1 != b2
    assert _annulla(ats_vero)["conteggi"]["rollback_eseguiti"] == 1
    assert _hash(ats_vero) == h0
    assert (tmp_path / "c2.json.storico-audit.jsonl").read_text().count("\n") == 1


def test_giro8_pg_raw_cambiato_dal_crawler(ats_vero, tmp_path):
    _q(ats_vero, "UPDATE ats_jobs SET raw = '{\"countryCode\": \"MX\"}' RETURNING id")
    h0 = _hash(ats_vero)
    out = _applica(ats_vero, tmp_path)
    assert out["conteggi"] == {"saltata_dopo_diverso": 1}, out
    assert _hash(ats_vero) == h0


def test_giro8_pg_prima_diverso_e_audit_aperto(ats_vero, tmp_path):
    voce = {**_VOCE, "prima": {**_VOCE["prima"], "city": "Altro"}}
    assert _applica(ats_vero, tmp_path, "a.json", [voce])["conteggi"] == {
        "saltata_prima_diverso": 1}
    _q(ats_vero, "INSERT INTO ats_jobs_geo_repair_audit (job_id, batch_id, regola)"
                 " VALUES (%s, gen_random_uuid(), 'x') RETURNING job_id", _JID)
    h0 = _hash(ats_vero)
    assert _applica(ats_vero, tmp_path, "b.json")["conteggi"] == {"saltata_audit_aperto": 1}
    assert _hash(ats_vero) == h0


def test_giro8_pg_dettaglio_inserito_arricchito_non_si_cancella(ats_vero, tmp_path):
    h0 = _hash(ats_vero)
    assert _applica(ats_vero, tmp_path)["conteggi"] == {"scritta": 1, "marcatori_ripristinati": 1}
    assert _q(ats_vero, "SELECT count(*) FROM offerte_dettagli")[0][0] == 1
    _q(ats_vero, "UPDATE offerte_dettagli SET management_level = 'senior' RETURNING job_id")
    assert _annulla(ats_vero)["conteggi"]["rollback_eseguiti"] == 1
    det = _q(ats_vero, "SELECT management_level, state, latitude, geo_da FROM offerte_dettagli")
    assert det == [("senior", None, None, None)]
    assert _hash(ats_vero)[0] == h0[0]


def test_giro8_pg_dettaglio_inserito_non_arricchito_si_cancella(ats_vero, tmp_path):
    h0 = _hash(ats_vero)
    assert _applica(ats_vero, tmp_path)["conteggi"] == {"scritta": 1, "marcatori_ripristinati": 1}
    _annulla(ats_vero)
    assert _q(ats_vero, "SELECT count(*) FROM offerte_dettagli")[0][0] == 0
    assert _hash(ats_vero) == h0


def test_giro8_pg_lock_tenuto_da_altri_poi_ritentato(ats_vero, tmp_path, monkeypatch):
    """Deterministico: il lock viene rilasciato quando la NOSTRA riga ha subito
    il primo LockNotAvailable (evento), non dopo un tempo fisso."""
    import threading

    import psycopg
    pronto = threading.Event()
    rilascia = threading.Event()

    def tieni():
        with psycopg.connect(ats_vero) as c:
            c.execute("SELECT id FROM ats_jobs WHERE id = %s FOR UPDATE", (_JID,))
            pronto.set()
            rilascia.wait(30)
        # uscita dal with: commit, lock rilasciato
    vera = ripara_mod.applica_riga_piano

    def finta(*a, **k):
        try:
            return vera(*a, **k)
        except psycopg.errors.LockNotAvailable:
            rilascia.set()
            raise
    monkeypatch.setattr(ripara_mod, "applica_riga_piano", finta)
    th = threading.Thread(target=tieni)
    th.start()
    assert pronto.wait(10)
    out = _applica(ats_vero, tmp_path)
    th.join()
    assert out["conteggi"].get("rinviata_LockNotAvailable") == 1, out
    assert out["conteggi"].get("scritta") == 1 and out["non_applicate_dopo_ritenta"] == []


def test_giro8_pg_deadlock_provocato_con_due_connessioni(ats_vero, tmp_path):
    """Il cron di dettagli fa il VERO INSERT multiriga (dettagli.SQL_SCRIVI in
    executemany: due offerte, la nostra per seconda) e solo dopo aggiorna
    ats_jobs: l'inverso del nostro ordine. Deve scadere il NOSTRO lock_timeout."""
    import threading
    import time as _t

    import psycopg

    from nivult.ats import dettagli
    _J2 = "00000000-0000-0000-0000-0000000000b2"
    _q(ats_vero, "INSERT INTO ats_jobs (id, platform_id, slug, external_id, title, url, location,"
       " city, country, raw) VALUES (%s, 'jsonld', 's', 'e2', 't', 'https://x.test/2', 'Roma',"
       " 'Roma', 'IT', '{}') RETURNING id", _J2)
    _q(ats_vero, "INSERT INTO offerte_dettagli (job_id) VALUES (%s) RETURNING job_id", _JID)
    voce = {**_VOCE, "dopo": dict(_VOCE["dopo"])}
    esiti = {}
    righe = [tuple([j] + [None] * (len(dettagli.COLONNE) - 1)) for j in (_J2, _JID)]

    def altro():
        try:
            with psycopg.connect(ats_vero) as c:
                with c.cursor() as cur:
                    cur.executemany(dettagli.SQL_SCRIVI, righe)
                _t.sleep(1.2)
                c.execute("UPDATE ats_jobs SET dettagli_at = now() WHERE id = %s", (_JID,))
                c.commit()
                esiti["altro"] = "ok"
        except psycopg.errors.DeadlockDetected:
            esiti["altro"] = "deadlock"
    th = threading.Thread(target=altro)
    th.start()
    _t.sleep(0.5)
    out = _applica(ats_vero, tmp_path, voci=[voce])
    th.join()
    # il cron (che prende offerte_dettagli e poi ats_jobs) non e' MAI la vittima:
    # il nostro lock_timeout (400 ms) scade prima del deadlock_timeout (1 s)
    assert esiti.get("altro") == "ok", (out, esiti)
    assert out["conteggi"].get("rinviata_LockNotAvailable") == 1, out
    assert not out["conteggi"].get("rinviata_DeadlockDetected"), out
    assert out["conteggi"].get("scritta") == 1, out


def _prova(dsn, tmp_path, voci, nome="pr.json", piano=None):
    p, sha = piano or _scrivi_piano(tmp_path, list(voci), nome=nome + ".gz")
    return ripara_mod.applica_piano(dsn, p, sha, conferma=False, cursore=str(tmp_path / nome),
                                    lotto=10, pausa_ms=0, controlla_ambiente=False)


def test_giro9_pg_prova_sola_lettura_conteggi_e_ripresa(ats_vero, tmp_path):
    """Senza --conferma: conta le cinque categorie, non scrive niente (hash
    identico, nessun audit), e riprende dal cursore legato allo sha del piano."""
    def jid(n):
        return f"00000000-0000-0000-0000-0000000000c{n}"
    for n in (2, 3):
        _q(ats_vero, "INSERT INTO ats_jobs (id, platform_id, slug, external_id, title, url, location,"
           " city, country, raw) VALUES (%s, 'jsonld', 's', %s, 't', %s, 'Toledo, Michigan',"
           " 'Toledo', 'MX', '{\"countryCode\": \"US\"}') RETURNING id", jid(n), f"e{n}", f"https://x.test/{n}")
    _q(ats_vero, "INSERT INTO ats_jobs_geo_repair_audit (job_id, batch_id, regola)"
       " VALUES (%s, gen_random_uuid(), 'x') RETURNING job_id", jid(3))
    voci = [
        dict(_VOCE),                                                        # da_scrivere
        {**_VOCE, "job_id": jid(2), "prima": {**_VOCE["prima"], "country": "CA"}},  # prima diverso
        {**_VOCE, "job_id": jid(3)},                                        # audit aperto
        {**_VOCE, "job_id": jid(4)},                                        # inesistente
        {**_VOCE, "job_id": jid(5), "dopo": {**_VOCE["dopo"], "country": "CA"}},  # inesistente
    ]
    voci.sort(key=lambda v: v["job_id"])
    _q(ats_vero, "INSERT INTO ats_jobs (id, platform_id, slug, external_id, title, url, location, city,"
       " country, raw) VALUES (%s, 'jsonld', 's', 'e9', 't', 'https://x.test/9', 'Toledo, Michigan',"
       " 'Toledo', 'MX', '{\"countryCode\": \"US\"}') RETURNING id", jid(5))
    h0 = _hash(ats_vero)
    n_audit = _q(ats_vero, "SELECT count(*) FROM ats_jobs_geo_repair_audit")[0][0]
    piano = _scrivi_piano(tmp_path, voci, nome="pr.json.gz")
    out = _prova(ats_vero, tmp_path, voci, piano=piano)
    assert out["modalita"] == "piano_dry_run"
    assert out["conteggi"] == {"da_scrivere": 1, "saltata_prima_diverso": 1,
                               "saltata_audit_aperto": 1, "inesistenti": 1,
                               "saltata_dopo_diverso": 1}, out
    assert _hash(ats_vero) == h0
    assert _q(ats_vero, "SELECT count(*) FROM ats_jobs_geo_repair_audit")[0][0] == n_audit
    # ripresa: cursore gia' alla fine, secondo giro non ricontaglia
    assert _prova(ats_vero, tmp_path, voci, piano=piano)["conteggi"] == out["conteggi"]
    # altro piano con lo stesso cursore: errore
    with pytest.raises(SystemExit, match="un altro piano"):
        _prova(ats_vero, tmp_path, voci[:2])


# ── Giro 10: cursore, storico durevole, batch, lotti ───────────────────────
class _Stop(BaseException):
    """Interruzione brusca (come un kill): non e' un'Exception."""


def _molte(ats_vero, n, base=0x1000):
    voci = []
    for k in range(n):
        jid = f"00000000-0000-0000-0000-{base + k:012x}"
        _q(ats_vero, "INSERT INTO ats_jobs (id, platform_id, slug, external_id, title, url, location,"
           " city, country, raw) VALUES (%s, 'jsonld', 's', %s, 't', %s, 'Toledo, Michigan',"
           " 'Toledo', 'MX', '{\"countryCode\": \"US\"}') RETURNING id",
           jid, f"m{base}-{k}", f"https://x.test/m{base}-{k}")
        voci.append({**_VOCE, "job_id": jid, "prima": dict(_VOCE["prima"]),
                     "dopo": dict(_VOCE["dopo"])})
    return voci


def _lotti(dsn, tmp_path, voci, nome, piano=None, lotto=10):
    p, sha = piano or _scrivi_piano(tmp_path, list(voci), nome=nome + ".gz")
    return ripara_mod.applica_piano(dsn, p, sha, conferma=True, cursore=str(tmp_path / nome),
                                    lotto=lotto, pausa_ms=0, controlla_ambiente=False), (p, sha)


def test_giro10_cursore_non_salta_righe_con_ritenta_e_interruzioni(ats_vero, tmp_path, monkeypatch):
    import psycopg
    monkeypatch.setattr(ripara_mod.time, "sleep", lambda s: None)
    voci = _molte(ats_vero, 25)
    ids = [v["job_id"] for v in voci]
    piano = _scrivi_piano(tmp_path, voci, nome="p.jsonl.gz")
    vere = ripara_mod.applica_riga_piano
    scritte = Counter()
    modo = {}

    def finta(conn, voce, *a, **k):
        jid = voce["job_id"]
        if modo.get("lock") == jid:
            raise psycopg.errors.LockNotAvailable("finto")
        if modo.get("stop") == jid:
            raise _Stop()
        esito = vere(conn, voce, *a, **k)
        if esito == "scritta":
            scritte[jid] += 1
        return esito
    monkeypatch.setattr(ripara_mod, "applica_riga_piano", finta)
    # giro 1: la riga 3 non si scrive mai e il giro si interrompe a meta' (riga 15)
    modo.update(lock=ids[3], stop=ids[15])
    with pytest.raises(_Stop):
        _lotti(ats_vero, tmp_path, voci, "c", piano)
    cur = ripara_mod._leggi_cursore_piano(str(tmp_path / "c"), piano[1])
    assert cur["indice"] == 10 and cur["ritenta"] == sorted(ids[3:10])   # G: resto del lotto rinviato
    # giro 2: 7 righe da ritentare + voci dall'indice; interrotto di nuovo nel 2o lotto
    modo.clear()
    modo.update(stop=ids[20])
    with pytest.raises(_Stop):
        _lotti(ats_vero, tmp_path, voci, "c", piano)
    cur = ripara_mod._leggi_cursore_piano(str(tmp_path / "c"), piano[1])
    assert cur["indice"] == 13 and cur["ritenta"] == [], cur   # 7 ritenta + 3 voci, non +10
    # giro 3: nessun guasto
    modo.clear()
    out, _ = _lotti(ats_vero, tmp_path, voci, "c", piano)
    assert out["completo"] and not out["non_applicate_dopo_ritenta"]
    # i lotti interrotti sono tornati indietro: conta lo stato committato
    assert set(scritte) == set(ids)
    assert not [k for k in out["conteggi"] if k.startswith("saltata_")], out["conteggi"]
    assert _q(ats_vero, "SELECT count(*) FROM ats_jobs WHERE id = ANY(%s::uuid[]) AND country = 'US'",
              ids)[0][0] == 25
    assert _q(ats_vero, "SELECT count(*) FROM ats_jobs_geo_repair_audit WHERE job_id = ANY(%s::uuid[])",
              ids)[0][0] == 25
    cur = ripara_mod._leggi_cursore_piano(str(tmp_path / "c"), piano[1])
    assert cur["indice"] == 25 and cur["ritenta"] == [] and cur["batch_id"] == out["batch_id"]


def test_giro10_storico_audit_durevole_prima_del_commit(ats_vero, tmp_path, monkeypatch):
    voci = _molte(ats_vero, 25, base=0x2000)
    ids = [v["job_id"] for v in voci]
    for j in ids:      # audit gia' annullati: la nuova scrittura li sovrascrive
        _q(ats_vero, "INSERT INTO ats_jobs_geo_repair_audit (job_id, batch_id, regola, rolled_back_at)"
           " VALUES (%s, gen_random_uuid(), 'x', now()) RETURNING job_id", j)
    vere = ripara_mod.applica_riga_piano

    def finta(conn, voce, *a, **k):
        if voce["job_id"] == ids[15]:
            raise _Stop()
        return vere(conn, voce, *a, **k)
    monkeypatch.setattr(ripara_mod, "applica_riga_piano", finta)
    with pytest.raises(_Stop):
        _lotti(ats_vero, tmp_path, voci, "s")
    f = Path(str(tmp_path / "s") + ".storico-audit.jsonl")
    righe = f.read_text().splitlines()
    assert len(righe) == 10          # il lotto 1 e' li' anche se il processo e' morto nel 2o


def test_giro10_commit_sincrono_solo_nell_ultimo_lotto(ats_vero, tmp_path, monkeypatch):
    voci = _molte(ats_vero, 25, base=0x3000)
    vere = ripara_mod.applica_riga_piano
    visto = []

    def finta(conn, voce, *a, **k):
        visto.append(conn.execute("SHOW synchronous_commit").fetchone()[0])
        return vere(conn, voce, *a, **k)
    monkeypatch.setattr(ripara_mod, "applica_riga_piano", finta)
    out, _ = _lotti(ats_vero, tmp_path, voci, "y")
    assert visto == ["off"] * 20 + ["on"] * 5, visto
    assert "da_scrivere = 0" in out["prossimo_passo"]


def test_giro10_annulla_con_piano_e_conferma_senza_batch_sono_errori(monkeypatch):
    def mai(*a, **k):
        raise AssertionError("niente deve essere toccato")
    monkeypatch.setattr(ripara_mod, "_dsn_ats", mai)
    monkeypatch.setattr(ripara_mod.psycopg, "connect", mai)
    monkeypatch.setattr(ripara_mod, "applica_piano", mai)
    monkeypatch.setattr(ripara_mod, "ripara", mai)
    for argv in (["--annulla", "--piano", "x.jsonl.gz"],
                 ["--annulla", "--piano", "x.jsonl.gz", "--sha256", "ab", "--conferma"],
                 ["--annulla", "--conferma"]):
        with pytest.raises(SystemExit) as e:
            ripara_mod.main(argv)
        assert e.value.code == 2, argv


def test_giro10_due_piani_si_annulla_un_solo_batch(ats_vero, tmp_path):
    import psycopg
    v1 = _molte(ats_vero, 12, base=0x4000)
    v2 = _molte(ats_vero, 12, base=0x5000)
    o1, _ = _lotti(ats_vero, tmp_path, v1, "u1")
    o2, _ = _lotti(ats_vero, tmp_path, v2, "u2")
    assert o1["batch_id"] != o2["batch_id"]
    import json as _j
    assert _j.loads((tmp_path / "u1").read_text())["batch_id"] == o1["batch_id"]
    with psycopg.connect(ats_vero, autocommit=True) as c:
        elenco = ripara_mod._annulla(c, lotto=1000, conferma=False, pausa_ms=0, finestra="00:00-23:00",
                                     st=Counter(), t0=0.0)
        aperti = {b["batch_id"]: b["righe_aperte"] for b in elenco["batch_aperti"]}
        assert aperti[o1["batch_id"]] == 12 and aperti[o2["batch_id"]] == 12
    with pytest.raises(SystemExit):
        ripara_mod.ripara(ats_vero, annulla=True, conferma=True, pausa_ms=0)
    with psycopg.connect(ats_vero, autocommit=True) as c:
        out = ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0, finestra="00:00-23:00",
                                  st=Counter(), t0=0.0, batch=o1["batch_id"])
        assert out["conteggi"]["rollback_eseguiti"] == 12
        aperti = _q(ats_vero, "SELECT batch_id::text, count(*) FROM ats_jobs_geo_repair_audit "
                    "WHERE rolled_back_at IS NULL GROUP BY 1")
        assert aperti == [(o2["batch_id"], 12)]


def test_giro10_annulla_skip_locked_riprende_le_righe_tenute(ats_vero, tmp_path):
    import threading
    import time as _t

    import psycopg
    voci = _molte(ats_vero, 25, base=0x6000)
    o, _ = _lotti(ats_vero, tmp_path, voci, "k")
    tenuta = voci[7]["job_id"]
    pronto = threading.Event()

    def tieni():
        with psycopg.connect(ats_vero) as c:
            c.execute("SELECT id FROM ats_jobs WHERE id = %s FOR UPDATE", (tenuta,))
            pronto.set()
            _t.sleep(1.0)
            c.commit()
    th = threading.Thread(target=tieni)
    th.start()
    pronto.wait(10)
    with psycopg.connect(ats_vero, autocommit=True) as c:
        t0 = _t.time()
        out = ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0, finestra="00:00-23:00",
                                  st=Counter(), t0=0.0, batch=o["batch_id"])
        assert _t.time() - t0 < 10
    th.join()
    assert out["conteggi"]["annulla_righe_saltate_lock"] == 1, out
    assert out["righe_ancora_saltate"] == 0 and out["conteggi"]["rollback_eseguiti"] == 25, out


# ── Giro 12 ────────────────────────────────────────────────────────────────
def test_giro12_prova_scrittura_prova_rilegge_il_db(ats_vero, tmp_path):
    voci = _molte(ats_vero, 12, base=0x7000)
    piano = _scrivi_piano(tmp_path, voci, nome="g.gz")
    pr = tmp_path / "g.prova"
    o = _prova(ats_vero, tmp_path, voci, nome="g", piano=piano)
    assert o["conteggi"] == {"da_scrivere": 12}, o
    assert pr.exists()
    w, _ = _lotti(ats_vero, tmp_path, voci, "g", piano)
    assert w["conteggi"]["scritta"] == 12
    assert "da_scrivere = 0" in w["prossimo_passo"] and "gia_applicata = 12" in w["prossimo_passo"]
    assert "meno 0 saltate" in w["prossimo_passo"]
    assert not pr.exists()                       # cancellato a fine scrittura
    o = _prova(ats_vero, tmp_path, voci, nome="g", piano=piano)
    assert o["conteggi"] == {"gia_applicata": 12}, o      # ha riletto davvero il DB
    assert o["conteggi"].get("da_scrivere", 0) == 0
    # audit aperto di altro tipo: resta saltata_audit_aperto
    _q(ats_vero, "UPDATE ats_jobs_geo_repair_audit SET new_city = 'Altra' WHERE job_id = %s "
       "RETURNING job_id", voci[0]["job_id"])
    # prova a fine piano: riparte sempre da zero rileggendo il DB
    ripara_mod_prova = _prova(ats_vero, tmp_path, voci, nome="g", piano=piano)
    assert ripara_mod_prova["conteggi"] == {"gia_applicata": 11, "saltata_audit_aperto": 1}
    p, sha = piano
    out = ripara_mod.applica_piano(ats_vero, p, sha, conferma=False, cursore=str(tmp_path / "g"),
                                   lotto=10, controlla_ambiente=False, ricomincia_prova=True)
    assert out["conteggi"] == {"gia_applicata": 11, "saltata_audit_aperto": 1}, out


def test_giro12_cursore_a_fine_piano_ma_righe_non_scritte_si_riscrivono(ats_vero, tmp_path):
    voci = _molte(ats_vero, 25, base=0x8000)
    out, piano = _lotti(ats_vero, tmp_path, voci, "f")
    assert out["conteggi"]["scritta"] == 25
    persi = [v["job_id"] for v in voci[3:13]]       # come dopo un crash con commit asincroni
    _q(ats_vero, "UPDATE ats_jobs SET country = 'MX', city = 'Toledo' WHERE id = ANY(%s::uuid[]) "
       "RETURNING id", persi)
    _q(ats_vero, "DELETE FROM ats_jobs_geo_repair_audit WHERE job_id = ANY(%s::uuid[]) "
       "RETURNING job_id", persi)
    _q(ats_vero, "DELETE FROM offerte_dettagli WHERE job_id = ANY(%s::uuid[]) RETURNING job_id", persi)
    out2, _ = _lotti(ats_vero, tmp_path, voci, "f", piano)
    assert out2["conteggi"]["scritta"] == 10 and out2["conteggi"]["gia_applicata"] == 15, out2
    assert _q(ats_vero, "SELECT count(*) FROM ats_jobs WHERE id = ANY(%s::uuid[]) AND country = 'US'",
              [v["job_id"] for v in voci])[0][0] == 25
    assert _q(ats_vero, "SELECT count(*) FROM ats_jobs_geo_repair_audit WHERE rolled_back_at IS NULL")[0][0] == 25


def test_giro12_annulla_job_assenti_e_completo(ats_vero, tmp_path, monkeypatch):
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    voci = _molte(ats_vero, 12, base=0x9000)
    o, _ = _lotti(ats_vero, tmp_path, voci, "a")
    spariti = [v["job_id"] for v in voci[:3]]
    _q(ats_vero, "DELETE FROM offerte_dettagli WHERE job_id = ANY(%s::uuid[]) RETURNING job_id", spariti)
    _q(ats_vero, "DELETE FROM ats_jobs WHERE id = ANY(%s::uuid[]) RETURNING id", spariti)
    import psycopg
    with psycopg.connect(ats_vero, autocommit=True) as c:
        out = ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0, finestra="00:00-23:00",
                                  st=Counter(), t0=0.0, batch=o["batch_id"])
    cn = out["conteggi"]
    assert cn["annulla_job_assenti"] == 3 and cn["rollback_eseguiti"] == 9, out
    assert not cn.get("annulla_righe_saltate_lock") and out["righe_ancora_saltate"] == 0
    assert out["completo"] is True and out["passate_ritenta"] == 0
    with psycopg.connect(ats_vero, autocommit=True) as c:      # D4: audit chiuso
        assert o["batch_id"] not in {b["batch_id"] for b in ripara_mod._batch_aperti(c)}
    assert _q(ats_vero, "SELECT count(*) FROM ats_jobs_geo_repair_audit WHERE rolled_back_at IS NULL")[0][0] == 0


def test_giro12_annulla_interrotto_dalla_finestra_non_e_completo(ats_vero, tmp_path, monkeypatch):
    import psycopg
    voci = _molte(ats_vero, 5, base=0xa000)
    o, _ = _lotti(ats_vero, tmp_path, voci, "w")
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a: False)
    with psycopg.connect(ats_vero, autocommit=True) as c:
        out = ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0, finestra="00:00-00:01",
                                  st=Counter(), t0=0.0, batch=o["batch_id"])
    assert out["completo"] is False and "INTERROTTO" in out["messaggio"], out
    assert _q(ats_vero, "SELECT count(*) FROM ats_jobs_geo_repair_audit WHERE rolled_back_at IS NULL")[0][0] == 5


def test_giro12_annulla_non_richiede_snapshot_e_cancella_la_prova(ats_vero, tmp_path, monkeypatch):
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    monkeypatch.setattr(ripara_mod, "preflight_trigger_e_replica",
                        lambda *a, **k: {"problemi": [], "slot": []})
    monkeypatch.setattr(ripara_mod, "processi_bloccanti", list)
    voci = _molte(ats_vero, 4, base=0xb000)
    o, _piano = _lotti(ats_vero, tmp_path, voci, "x.piano")
    prova = tmp_path / "x.piano.prova"
    prova.write_text("{}")
    configura_snapshot(None)
    out = ripara_mod.ripara(ats_vero, annulla=True, conferma=True, pausa_ms=0,
                            finestra="00:00-23:00", cursore=str(tmp_path / "x"),
                            batch=o["batch_id"])
    assert out["completo"] is True and out["conteggi"]["rollback_eseguiti"] == 4, out
    assert not prova.exists()


def test_giro13_riscrittura_dopo_annullamento_rifiutata_salvo_opzione(ats_vero, tmp_path, monkeypatch):
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    monkeypatch.setattr(ripara_mod, "preflight_trigger_e_replica",
                        lambda *a, **k: {"problemi": [], "slot": []})
    monkeypatch.setattr(ripara_mod, "processi_bloccanti", list)
    voci = _molte(ats_vero, 12, base=0xc000)
    o, piano = _lotti(ats_vero, tmp_path, voci, "x.piano")
    # prova vera del piano (X.piano.prova), poi annullamento con il cursore X
    _prova(ats_vero, tmp_path, voci, nome="x.piano", piano=piano)
    prova = tmp_path / "x.piano.prova"
    assert prova.exists()
    out = ripara_mod.ripara(ats_vero, annulla=True, conferma=True, pausa_ms=0,
                            finestra="00:00-23:00", cursore=str(tmp_path / "x"), batch=o["batch_id"])
    assert out["completo"] is True and not prova.exists()
    ids = [v["job_id"] for v in voci]
    def us():
        return _q(ats_vero, "SELECT count(*) FROM ats_jobs WHERE id = ANY(%s::uuid[]) AND country = 'US'",
                  ids)[0][0]
    assert us() == 0
    with pytest.raises(SystemExit) as e:
        _lotti(ats_vero, tmp_path, voci, "x.piano", piano)
    assert "ANNULLATE" in str(e.value) and us() == 0
    assert _q(ats_vero, "SELECT count(*) FROM ats_jobs_geo_repair_audit WHERE rolled_back_at IS NULL")[0][0] == 0
    p, sha = piano
    w = ripara_mod.applica_piano(ats_vero, p, sha, conferma=True, cursore=str(tmp_path / "x.piano"),
                                 lotto=10, pausa_ms=0, controlla_ambiente=False,
                                 riapplica_dopo_annullamento=True)
    assert w["batch_id"] != o["batch_id"] and w["conteggi"]["scritta"] == 12, w
    assert us() == 12
    assert _q(ats_vero, "SELECT count(DISTINCT batch_id) FROM ats_jobs_geo_repair_audit "
              "WHERE rolled_back_at IS NULL")[0][0] == 1
    out = ripara_mod.ripara(ats_vero, annulla=True, conferma=True, pausa_ms=0,
                            finestra="00:00-23:00", cursore=str(tmp_path / "x"), batch=w["batch_id"])
    assert out["completo"] is True and us() == 0


def test_giro13_prova_cancellata_all_inizio_di_conferma(ats_vero, tmp_path, monkeypatch):
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    monkeypatch.setattr(ripara_mod, "preflight_trigger_e_replica",
                        lambda *a, **k: {"problemi": [], "slot": []})
    monkeypatch.setattr(ripara_mod, "processi_bloccanti", list)
    voci = _molte(ats_vero, 12, base=0xd000)
    piano = _scrivi_piano(tmp_path, voci, nome="e.piano.gz")
    _prova(ats_vero, tmp_path, voci, nome="e.piano", piano=piano)
    pr = tmp_path / "e.piano.prova"
    assert pr.exists()
    def boom(*a, **k):
        raise RuntimeError("interrotta")
    vera = ripara_mod.applica_riga_piano
    monkeypatch.setattr(ripara_mod, "applica_riga_piano", boom)
    with pytest.raises(RuntimeError):
        _lotti(ats_vero, tmp_path, voci, "e.piano", piano)
    assert not pr.exists()                      # scrittura interrotta: prova da rifare
    o = _prova(ats_vero, tmp_path, voci, nome="e.piano", piano=piano)
    assert o["conteggi"] == {"da_scrivere": 12}, o
    monkeypatch.setattr(ripara_mod, "applica_riga_piano", vera)
    w, _ = _lotti(ats_vero, tmp_path, voci, "e.piano", piano)
    assert w["batch_id"]
    # annullamento interrotto: la prova e' stata cancellata all'inizio
    _prova(ats_vero, tmp_path, voci, nome="e.piano", piano=piano)
    pa = tmp_path / "e.piano.prova"
    assert pa.exists()                          # prova vera, non un file finto
    monkeypatch.setattr(ripara_mod, "_annulla", boom)
    with pytest.raises(RuntimeError):
        ripara_mod.ripara(ats_vero, annulla=True, conferma=True, pausa_ms=0,
                          finestra="00:00-23:00", cursore=str(tmp_path / "e"), batch=w["batch_id"])
    assert not pa.exists()


def _interrompi_dopo(monkeypatch, n):
    vera = ripara_mod.applica_riga_piano
    k = {"n": 0}

    def f(*a, **kw):
        k["n"] += 1
        if k["n"] > n:
            raise RuntimeError("interrotta")
        return vera(*a, **kw)
    monkeypatch.setattr(ripara_mod, "applica_riga_piano", f)
    return vera


def _ambiente(monkeypatch):
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    monkeypatch.setattr(ripara_mod, "preflight_trigger_e_replica",
                        lambda *a, **k: {"problemi": [], "slot": []})
    monkeypatch.setattr(ripara_mod, "processi_bloccanti", list)


def test_giro14_scrittura_interrotta_annullata_si_rifiuta_salvo_opzione(ats_vero, tmp_path, monkeypatch):
    _ambiente(monkeypatch)
    voci = _molte(ats_vero, 25, base=0xe000)
    piano = _scrivi_piano(tmp_path, voci, nome="i.piano.gz")
    vera = _interrompi_dopo(monkeypatch, 12)          # un lotto da 10 committato, il secondo no
    with pytest.raises(RuntimeError):
        _lotti(ats_vero, tmp_path, voci, "i.piano", piano)
    monkeypatch.setattr(ripara_mod, "applica_riga_piano", vera)
    cur = ripara_mod._leggi_cursore_piano(str(tmp_path / "i.piano"), piano[1])
    assert 0 < cur["indice"] < 25 and cur["batch_id"]       # cursore NON a fine piano
    ids = [v["job_id"] for v in voci]

    def us():
        return _q(ats_vero, "SELECT count(*) FROM ats_jobs WHERE id = ANY(%s::uuid[]) AND country = 'US'",
                  ids)[0][0]
    assert us() == 10
    out = ripara_mod.ripara(ats_vero, annulla=True, conferma=True, pausa_ms=0, finestra="00:00-23:00",
                            cursore=str(tmp_path / "i"), batch=cur["batch_id"])
    assert out["completo"] is True and us() == 0
    with pytest.raises(SystemExit) as e:
        _lotti(ats_vero, tmp_path, voci, "i.piano", piano)
    assert "ANNULLATE" in str(e.value) and us() == 0           # zero righe toccate
    w = ripara_mod.applica_piano(ats_vero, piano[0], piano[1], conferma=True,
                                 cursore=str(tmp_path / "i.piano"), lotto=10, pausa_ms=0,
                                 controlla_ambiente=False, riapplica_dopo_annullamento=True)
    assert w["batch_id"] != cur["batch_id"] and w["conteggi"]["scritta"] == 25, w
    assert us() == 25
    out = ripara_mod.ripara(ats_vero, annulla=True, conferma=True, pausa_ms=0, finestra="00:00-23:00",
                            cursore=str(tmp_path / "i"), batch=w["batch_id"])
    assert out["completo"] is True and us() == 0


def test_giro14_saltate_cumulate_fra_i_giri_e_atteso_solo_a_giro_completo(ats_vero, tmp_path, monkeypatch):
    _ambiente(monkeypatch)
    voci = _molte(ats_vero, 25, base=0xf000)
    # due righe del primo lotto: il vivo non e' piu' quello del piano
    _q(ats_vero, "UPDATE ats_jobs SET country = 'FR' WHERE id = ANY(%s::uuid[]) RETURNING id",
       [voci[1]["job_id"], voci[2]["job_id"]])
    piano = _scrivi_piano(tmp_path, voci, nome="g.piano.gz")
    vera = _interrompi_dopo(monkeypatch, 12)
    with pytest.raises(RuntimeError):
        _lotti(ats_vero, tmp_path, voci, "g.piano", piano)
    monkeypatch.setattr(ripara_mod, "applica_riga_piano", vera)
    cur = ripara_mod._leggi_cursore_piano(str(tmp_path / "g.piano"), piano[1])
    assert cur["saltate"] == 2
    # giro ripreso ma interrotto dalla finestra: niente atteso gia_applicata
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: False)
    o, _ = _lotti(ats_vero, tmp_path, voci, "g.piano", piano)
    assert o["completo"] is False and "NON COMPLETO" in o["prossimo_passo"]
    assert "gia_applicata =" not in o["prossimo_passo"], o
    # giro ripreso e completo: atteso = 25 - 2 saltate del primo giro
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    o, _ = _lotti(ats_vero, tmp_path, voci, "g.piano", piano)
    assert o["completo"] is True and "gia_applicata = 23" in o["prossimo_passo"], o
    pr = _prova(ats_vero, tmp_path, voci, nome="g.piano", piano=piano)
    assert pr["conteggi"].get("gia_applicata") == 23 and "da_scrivere" not in pr["conteggi"], pr



def test_giro15_riapplica_rifiutata_con_annullamento_parziale(ats_vero, tmp_path, monkeypatch):
    import psycopg
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    monkeypatch.setattr(ripara_mod, "preflight_trigger_e_replica",
                        lambda *a, **k: {"problemi": [], "slot": []})
    monkeypatch.setattr(ripara_mod, "processi_bloccanti", list)
    voci = _molte(ats_vero, 6, base=0xd100)
    o, piano = _lotti(ats_vero, tmp_path, voci, "p.piano")
    ids = [v["job_id"] for v in voci]
    # annullamento interrotto dalla finestra: zero righe annullate
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a: False)
    with psycopg.connect(ats_vero, autocommit=True) as c:
        ripara_mod._annulla(c, lotto=1000, conferma=True, pausa_ms=0, finestra="00:00-00:01",
                            st=Counter(), t0=0.0, batch=o["batch_id"])
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    # annullamento parziale: una riga chiusa a mano, cosi' il batch ha annullate E aperte
    with psycopg.connect(ats_vero, autocommit=True) as c:
        c.execute("UPDATE ats_jobs_geo_repair_audit SET rolled_back_at = now() "
                  "WHERE job_id = %s::uuid", (ids[0],))
    def us():
        return _q(ats_vero, "SELECT count(*) FROM ats_jobs WHERE id = ANY(%s::uuid[]) AND country = 'US'",
                  ids)[0][0]
    prima = us()
    with pytest.raises(SystemExit) as e:
        ripara_mod.applica_piano(ats_vero, piano[0], piano[1], conferma=True,
                                 cursore=str(tmp_path / "p.piano"), lotto=10, pausa_ms=0,
                                 controlla_ambiente=False, riapplica_dopo_annullamento=True)
    assert "--annulla --conferma --batch" in str(e.value) and o["batch_id"] in str(e.value)
    assert us() == prima
    assert _q(ats_vero, "SELECT count(DISTINCT batch_id) FROM ats_jobs_geo_repair_audit")[0][0] == 1
    # completato l'annullamento: passa con batch nuovo
    out = ripara_mod.ripara(ats_vero, annulla=True, conferma=True, pausa_ms=0,
                            finestra="00:00-23:00", cursore=str(tmp_path / "p"), batch=o["batch_id"])
    assert out["completo"] is True
    w = ripara_mod.applica_piano(ats_vero, piano[0], piano[1], conferma=True,
                                 cursore=str(tmp_path / "p.piano"), lotto=10, pausa_ms=0,
                                 controlla_ambiente=False, riapplica_dopo_annullamento=True)
    assert w["batch_id"] != o["batch_id"] and "ATTENZIONE" not in w["prossimo_passo"], w


def test_giro15_non_ripristinabili_richiedono_opzione_e_si_riportano(ats_vero, tmp_path, monkeypatch):
    import psycopg
    monkeypatch.setattr(ripara_mod, "nella_finestra", lambda *a, **k: True)
    monkeypatch.setattr(ripara_mod, "preflight_trigger_e_replica",
                        lambda *a, **k: {"problemi": [], "slot": []})
    monkeypatch.setattr(ripara_mod, "processi_bloccanti", list)
    voci = _molte(ats_vero, 6, base=0xd200)
    o, piano = _lotti(ats_vero, tmp_path, voci, "q.piano")
    ids = [v["job_id"] for v in voci]
    # una riga: il vivo cambia dopo la riparazione (non ripristinabile)
    with psycopg.connect(ats_vero, autocommit=True) as c:
        c.execute("UPDATE ats_jobs SET city = 'Cambiata Dopo' WHERE id = %s::uuid", (ids[0],))
    ripara_mod.ripara(ats_vero, annulla=True, conferma=True, pausa_ms=0,
                      finestra="00:00-23:00", cursore=str(tmp_path / "q"), batch=o["batch_id"])
    assert _q(ats_vero, "SELECT count(*) FROM ats_jobs_geo_repair_audit "
              "WHERE batch_id = %s::uuid AND rolled_back_at IS NULL", o["batch_id"])[0][0] == 1
    kw = {"conferma": True, "cursore": str(tmp_path / "q.piano"), "lotto": 10, "pausa_ms": 0,
          "controlla_ambiente": False, "riapplica_dopo_annullamento": True}
    with pytest.raises(SystemExit) as e:
        ripara_mod.applica_piano(ats_vero, piano[0], piano[1], **kw)
    assert "--accetta-non-ripristinate" in str(e.value)
    w = ripara_mod.applica_piano(ats_vero, piano[0], piano[1], accetta_non_ripristinate=True, **kw)
    assert w["batch_id"] != o["batch_id"] and "1 righe" in w["prossimo_passo"], w
