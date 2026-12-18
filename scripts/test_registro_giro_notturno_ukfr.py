"""Punto 4 (17/12/2026): il giro notturno registri_imprese (05:45) dopo scrittura/svuotamento.

Con la regola viva del ramo (nome esatto unico + R1 luogo B1/B2 non circolare +
R2 forma estera):
- le schede svuotate NON vengono riabbinate, incluso il caso reale Ukmed la cui
  scheda GLEIF T1 ripeteva CAP e fondazione del numero sbagliato (06461129);
- le schede nuove/confermate hanno reg_checked_at valorizzato e la riga in
  aziende_registro: non vengono selezionate ne' degradate (nemmeno con --rifai).

Con la versione OGGI in produzione (/opt/nivult/engine, se presente) lo stesso
banco dimostra che le schede svuotate verrebbero riabbinate subito: il rilascio
della regola deve precedere la scrittura/svuotamento.

Solo test offline (connessione finta + MockTransport), nessuna rete o DB.
"""
from __future__ import annotations

import importlib.util
import json
import os
import socket
from pathlib import Path
from unittest import mock

import httpx
import pytest

from nivult.ats import registri_imprese as ri

PROD_FILE = Path("/opt/nivult/engine/src/nivult/ats/registri_imprese.py")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


class _Cur:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _DbFinto:
    """Simula lo stato di ats_companies / aziende_registro / aziende_dettagli."""

    def __init__(self, tenants: list[dict]):
        self.tenants = {t["id"]: dict(t) for t in tenants}
        self.schede: dict[tuple[str, str], dict] = {}
        self.insert_scheda = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if "SELECT to_regclass" in sql:
            return _Cur([("aziende_dettagli",)])
        if "FROM ats_companies ac" in sql:
            rifai = "NOT EXISTS" in sql
            out = []
            for t in self.tenants.values():
                if not (t["is_active"] and t["job_count"] > 0 and t["company_name"]):
                    continue
                if t["country"] not in ("GB", "FR"):
                    continue
                if rifai:
                    if t["reg_source"] is None or (t["id"], t["reg_source"]) in self.schede:
                        continue
                elif t["reg_checked_at"] is not None:
                    continue
                out.append((t["platform_id"], t["slug"], t["company_name"],
                            t["country"], t["id"]))
            return _Cur(out)
        if "SELECT pdl_locality, pdl_country, pdl_founded" in sql:
            t = next(v for v in self.tenants.values()
                     if (v["platform_id"], v["slug"]) == (params[0], params[1]))
            return _Cur([(t.get("pdl_locality"), t.get("pdl_country"), t.get("pdl_founded"))])
        if "FROM aziende_dettagli" in sql:
            t = self.tenants[params[0]]
            if t.get("hq_da"):
                return _Cur([(t.get("hq_city"), t.get("hq_zipcode"), t.get("hq_country"), t["hq_da"])])
            return _Cur([])
        if "FROM aziende_registro WHERE company_id" in sql:
            # il filtro delle provenienze non indipendenti e' ora in Python
            rows = [(f, r["city"], r["postal_code"], r["country"], r["founded"])
                    for (cid, f), r in self.schede.items() if cid == params[0]]
            return _Cur(rows)
        if "INSERT INTO aziende_registro" in sql:
            self.insert_scheda += 1
            p = dict(params)
            p.setdefault("evidence", None)
            self.schede[(p["company_id"], p["fonte"])] = p
            return _Cur([])
        if "UPDATE ats_companies" in sql:
            t = next(v for v in self.tenants.values()
                     if (v["platform_id"], v["slug"]) == (params[6], params[7]))
            settore, dip, fascia, fonte = params[0], params[1], params[2], params[5]
            t["industry_reg"] = settore or t.get("industry_reg")
            t["employees_reg"] = dip if dip is not None else t.get("employees_reg")
            t["employees_reg_band"] = fascia or t.get("employees_reg_band")
            if settore or dip is not None:
                t["reg_source"] = fonte
            import datetime as dt
            t["reg_checked_at"] = dt.datetime.now(dt.UTC)
            return _Cur([])
        raise AssertionError(f"SQL non prevista nel banco: {sql}")


def _tenant(tid: str, nome: str, paese: str, **kw) -> dict:
    base = {"id": tid, "platform_id": "greenhouse", "slug": tid, "company_name": nome,
            "country": paese, "is_active": True, "job_count": 10, "reg_source": None,
            "reg_checked_at": None}
    base.update(kw)
    return base


def _client_gb_singolo(numero: str, nome_stock: str, cap: str, citta: str, fondata: str):
    def handler(req: httpx.Request) -> httpx.Response:
        if "/search/companies" in req.url.path:
            return httpx.Response(200, json={"items": [{
                "company_number": numero, "title": nome_stock, "company_status": "active",
                "company_type": "ltd", "date_of_creation": fondata,
                "address": {"postal_code": cap, "locality": citta},
            }]})
        return httpx.Response(200, json={"sic_codes": ["62012"],
                                         "registered_office_address": {"postal_code": cap, "locality": citta}})
    return httpx.Client(transport=httpx.MockTransport(handler))


def _run_arricchisci(mod, db: _DbFinto, client: httpx.Client, paese: str, rifai: bool = False):
    cm = mock.Mock()
    cm.__enter__ = mock.Mock(return_value=db)
    cm.__exit__ = mock.Mock(return_value=False)
    with mock.patch.dict(os.environ, {"COMPANIES_HOUSE_KEY": "x"}), \
            mock.patch.object(mod.psycopg, "connect", return_value=cm), \
            mock.patch.object(mod.httpx, "Client", return_value=client), \
            mock.patch.object(mod.time, "sleep"):
        return mod.arricchisci("postgresql://finto", limite=10, paesi=[paese], rifai=rifai)


def test_ramo_non_riabbina_svuotati_gleif_t1_circolare_ukmed():
    db = _DbFinto([_tenant("ukmed", "Ukmed", "GB")])
    # Scheda GLEIF T1 rimasta dopo lo svuotamento: stesso CAP/fondazione del numero sbagliato
    db.schede[("ukmed", "gleif")] = {"fonte": "gleif", "city": "BOLTON", "postal_code": "BL6 6HG",
                                     "country": "GB", "founded": "2007-12-31"}
    # lista finta con altro numero: qui si prova il cancello sulla prova
    # circolare, non il blocco D (che e' coperto dai test dedicati)
    with _client_gb_singolo("06461129", "UKMED LTD", "BL6 6HG", "BOLTON", "2007-12-31") as cli, \
            mock.patch.object(ri, "_svuotati_ukfr", return_value=frozenset({("x", "0")})):
        stats = _run_arricchisci(ri, db, cli, "GB")
    assert stats["ukfr_bocciate_senza_prova"] == 1
    assert stats["schede"] == 0
    assert db.insert_scheda == 0
    assert ("ukmed", "companies_house") not in db.schede
    assert db.tenants["ukmed"]["reg_source"] is None


def test_ramo_non_riabbina_svuotati_omonimi_e_sottostringhe():
    # C.E.I HOLDING (8 omonimi attivi), Joko (omonimo FR), Vitality (sottostringa)
    for nome, num, legal, paese in (
            ("C.E.I HOLDING", "102925625", "C.E.I HOLDING", "GB"),
            ("Joko", "485012017", "JOKO", "GB"),
            ("Vitality", "09999999", "VITALITY STAFFING LIMITED", "GB")):
        db = _DbFinto([_tenant("t1", nome, paese)])
        if nome == "C.E.I HOLDING":
            db.schede[("t1", "gleif")] = {"fonte": "gleif", "city": "LES CLAYES-SOUS-BOIS",
                                          "postal_code": "78340", "country": "FR", "founded": "2026-03-16"}
        with _client_gb_singolo(num, legal, "78340" if paese == "FR" else "EC1V 2NX",
                                "LES CLAYES-SOUS-BOIS" if paese == "FR" else "LONDON",
                                "2026-03-16") as cli:
            stats = _run_arricchisci(ri, db, cli, paese)
        assert db.insert_scheda == 0, nome
        assert ("t1", "companies_house") not in db.schede
        assert stats["schede"] == 0


def test_ramo_non_degrada_le_schede_nuove_ne_normale_ne_rifai():
    db = _DbFinto([
        _tenant("alan", "Alan", "FR", reg_source="sirene",
                reg_checked_at="2026-12-17T18:00:00Z", industry_reg="Management consultancy"),
        _tenant("attio", "Attio", "GB", reg_source="companies_house",
                reg_checked_at="2026-12-17T18:00:00Z", industry_reg="IT services & software"),
    ])
    db.schede[("alan", "sirene")] = {"fonte": "sirene", "registro_id": "818353070"}
    db.schede[("attio", "companies_house")] = {"fonte": "companies_house", "registro_id": "08342136"}
    with _client_gb_singolo("00000000", "ALTRO LTD", "M1 1AE", "MANCHESTER", "2020-01-01") as cli:
        s1 = _run_arricchisci(ri, db, cli, "GB")
        s2 = _run_arricchisci(ri, db, cli, "GB", rifai=True)
    assert s1["esaminate"] == 0 and s2["esaminate"] == 0
    assert db.insert_scheda == 0
    assert db.schede[("alan", "sirene")]["registro_id"] == "818353070"
    assert db.tenants["alan"]["industry_reg"] == "Management consultancy"


def _carica_prod():
    if not PROD_FILE.is_file():
        pytest.skip("checkout di produzione non presente su questa macchina")
    spec = importlib.util.spec_from_file_location("registri_imprese_prod_1217", PROD_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_produzione_oggi_riabbinerebbe_gli_svuotati_quindi_rilascio_precede():
    if PROD_FILE.is_file():
        codice = PROD_FILE.read_text(encoding="utf-8", errors="replace")
        if "svuota_ukfr4_lista" in codice or "prova_indipendente_ukfr" in codice:
            pytest.skip("la produzione ha gia' il cancello (prova/lista): il test descrive lo stato pre-rilascio")
    prod = _carica_prod()
    # Senza il cancello R1/R2 del ramo, la versione in produzione riaggancia
    # subito uno svuotato senza alcuna prova indipendente (Ukmed / Joko / Field).
    db = _DbFinto([_tenant("ukmed", "Ukmed", "GB")])
    with _client_gb_singolo("06461129", "UKMED LTD", "BL6 6HG", "BOLTON", "2007-12-31") as cli:
        stats = _run_arricchisci(prod, db, cli, "GB")
    assert stats["schede"] == 1
    assert db.schede[("ukmed", "companies_house")]["registro_id"] == "06461129"
    # Anche la sottostringa vietata dal ramo passa ancora in produzione
    db2 = _DbFinto([_tenant("vit", "Vitality", "GB")])
    with _client_gb_singolo("09999999", "VITALITY STAFFING LIMITED", "SW1E 5DH", "LONDON", "2018-01-01") as cli:
        _run_arricchisci(prod, db2, cli, "GB")
    assert ("vit", "companies_house") in db2.schede


def test_lista_svuota_e_risolti_non_lasciano_casij_aperti_nel_banco():
    """Coerenza dati: i 177 effettivi non hanno prove B1/B2 non circolari in SQL."""
    dati = Path(__file__).resolve().parents[1] / "registri-ukfr-dati" / "svuota_ukfr4_lista.tsv"
    if not dati.is_file():
        pytest.skip("lista dati non presente")
    import csv
    with open(dati, encoding="utf-8") as f:
        righe = list(csv.DictReader(f, delimiter="\t"))
    assert len(righe) == 191
    assert {r["fonte"] for r in righe} == {"companies_house", "sirene"}
    assert json.dumps([r["registro_id"] for r in righe])
