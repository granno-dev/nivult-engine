"""17/12/2026 (seconda stretta): omonimi attivi >1 e cancello UK/FR.

Casi reali dal NO-GO del censimento UK/FR: il nome esatto da solo lasciava
passare Joko (-> Bourg-les-Valence), Horace (-> Cahors), Field (-> autofficina
Malvern). Ora:
- >1 candidato attivo col nocciolo esatto -> niente match in TUTTI gli adapter;
- per GB/FR niente match senza una prova di luogo indipendente GIA' in casa
  (B1 CAP sede non-registro non domiciliatario, B2 citta' PDL/sede escluse
  Londra/Parigi): l'anno da solo (B3) non basta piu' (R1), e una forma
  giuridica straniera nel nome azienda blocca il match (R2).

Solo test offline (MockTransport / connessione finta), nessuna rete o DB.
"""
from __future__ import annotations

import os
import socket
from unittest import mock

import httpx
import pytest

from nivult.ats import registri_imprese as ri


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)


def test_scegli_unico():
    assert ri._scegli_unico([]) is None
    assert ri._scegli_unico([("1", "a")]) == "a"
    assert ri._scegli_unico([("1", "a"), ("1", "b")]) == "a"
    assert ri._scegli_unico([("1", "a"), ("2", "b")]) is None


def test_gb_due_attivi_omonimi_niente_match():
    payload = {"items": [
        {"company_number": "05460232", "title": "FIELD LIMITED", "company_status": "active"},
        {"company_number": "09999999", "title": "FIELD LIMITED", "company_status": "active"},
        {"company_number": "01111111", "title": "FIELD LIMITED", "company_status": "dissolved"},
    ]}
    with mock.patch.dict(os.environ, {"COMPANIES_HOUSE_KEY": "x"}), \
            httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))) as cli:
        assert ri._gb(cli, "Field") is None
    # un solo attivo: passa la ricerca (il cancello indipendente e' in arricchisci)
    payload["items"] = [payload["items"][0], payload["items"][2]]
    with mock.patch.dict(os.environ, {"COMPANIES_HOUSE_KEY": "x"}), \
            httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))) as cli:
        esito = ri._gb(cli, "Field")
    assert esito is not None and esito[3]["registro_id"] == "05460232"


def _fr_row(siren, nome="JOKO", nat="5710"):
    return {"siren": siren, "nom_raison_sociale": nome, "nom_complet": nome,
            "nature_juridique": nat, "statut_diffusion": "O", "etat_administratif": "A",
            "complements": {"est_entrepreneur_individuel": False}, "siege": {}}


def test_fr_due_attivi_omonimi_niente_match():
    payload = {"results": [_fr_row("485012017"), _fr_row("819163383")]}
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))) as cli:
        assert ri._fr(cli, "Joko") is None
    payload["results"] = [_fr_row("485012017"), _fr_row("111111111", nat="1000")]
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))) as cli:
        assert ri._fr(cli, "Joko") is not None


def test_no_e_be_due_attivi_niente_match():
    no_payload = {"_embedded": {"enheter": [
        {"organisasjonsnummer": "111111111", "navn": "HORACE"},
        {"organisasjonsnummer": "222222222", "navn": "HORACE"},
    ]}}
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=no_payload))) as cli:
        assert ri._no(cli, "Horace") is None

    cur = mock.Mock()
    cur.fetchall.return_value = [
        ("0001", "AC", "014", "SA", None, "HORACE", "", None, None, "1000", "Bruxelles", "62"),
        ("0002", "AC", "014", "SA", None, "HORACE", "", None, None, "2000", "Anvers", "62"),
    ]
    conn = mock.Mock()
    conn.execute.return_value = cur
    with mock.patch.object(ri, "_DB_LOCALE", conn):
        assert ri._be(None, "Horace") is None


def _scheda_uk(**kw):
    base = {"registro_id": "12345678", "legal_name": "ACME LTD", "city": "Manchester",
            "postal_code": "M1 1AE", "founded": "2016-05-10"}
    base.update(kw)
    return base


def test_ukfr_senza_prova_indipendente_niente_match():
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {}, [], []) is None
    # sede/fondazione da companies_house/sirene sono circolari: ignorate
    circ = [{"city": "Manchester", "zipcode": "M1 1AE", "country": "GB", "fonte": "companies_house"}]
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {}, circ, circ) is None


def test_ukfr_prove_indipendenti_b1_b2():
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {"pdl_locality": "manchester", "pdl_country": "united kingdom"}, [], []) == "B2:pdl_locality"
    assert ri._valuta_prove_ukfr("FR", _scheda_uk(city="Chalampé", postal_code="68490"),
                                 {"pdl_locality": "CHALAMPE", "pdl_country": "france"}, [], []) == "B2:pdl_locality"
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {}, [{"city": "Manchester", "zipcode": "", "country": "GB", "fonte": "offerte"}], []) == "B2:offerte"
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {}, [{"city": "", "zipcode": "M1 1AE", "country": "GB", "fonte": "site"}], []) == "B1:site"


def test_ukfr_r1_anno_da_solo_non_basta():
    # R1: l'anno di fondazione da solo (anche ripetuto da due fonti) non
    # conferma: servono B1/B2 (il nome esatto unico e' il biglietto
    # d'ingresso, non una prova).
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {"pdl_founded": "2017"}, [], []) is None
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {}, [], [{"fonte": "gleif", "founded": "2015-01-01"}]) is None
    # B3 corrobota la prova di luogo quando c'e'
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(),
                                 {"pdl_locality": "manchester", "pdl_country": "united kingdom",
                                  "pdl_founded": "2017"}, [], []) == "B2:pdl_locality+B3:pdl_founded"
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {"pdl_founded": "2017"},
                                 [{"city": "Manchester", "zipcode": "", "country": "GB",
                                   "fonte": "offerte"}], []) == "B2:offerte+B3:pdl_founded"
    # ...ma B1 vince su B2 nello stesso ordine di prima
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {"pdl_founded": "2017"},
                                 [{"city": "", "zipcode": "M1 1AE", "country": "GB",
                                   "fonte": "site"}], []) == "B1:site+B3:pdl_founded"


def test_ukfr_r2_forma_giuridica_estera_niente_match():
    # R2: «Coeo Group Gmbh» su registro GB -> niente prova, niente match,
    # anche se l'anno PDL coincide. Forma come prima parola (AG BARR) ok.
    class _Cur:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

    class _Conn:
        def __init__(self, nome_az):
            self.nome_az = nome_az

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=None):
            if "to_regclass" in sql:
                return _Cur([(None,)])
            if "pdl_locality" in sql:
                return _Cur([("Manchester", "united kingdom", "2017")])
            return _Cur([])

    def _prova(nome_az):
        conn = _Conn(nome_az)
        scheda = _scheda_uk()
        return ri.prova_indipendente_ukfr(conn, "111", "greenhouse", "acme",
                                          "GB", scheda, nome_az)

    assert _prova("Coeo Group Gmbh") is None
    assert _prova("Acme") == "B2:pdl_locality+B3:pdl_founded"
    assert _prova("AG BARR") == "B2:pdl_locality+B3:pdl_founded"


def test_londra_parigi_e_domiciliatari_non_contano():
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(city="London"), {"pdl_locality": "London"}, [], []) is None
    assert ri._valuta_prove_ukfr("FR", _scheda_uk(city="Paris", postal_code="75002"), {"pdl_locality": "paris"}, [], []) is None
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(city="London", postal_code="WC2H 9JQ"),
                                 {}, [{"city": "London", "zipcode": "WC2H 9JQ", "fonte": "offerte"}], []) is None


def test_arricchisci_boccia_uk_senza_prova_indipendente():
    class _Cur:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

    class _Conn:
        def __init__(self):
            self.insert_scheda = 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=None):
            if "SELECT to_regclass" in sql:
                return _Cur([(None,)])
            if "FROM ats_companies ac" in sql:
                return _Cur([("greenhouse", "acme", "Acme", "GB", "11111111-1111-1111-1111-111111111111")])
            if "INSERT INTO aziende_registro" in sql:
                self.insert_scheda += 1
            return _Cur([])

    conn = _Conn()
    conn_cm = mock.Mock()
    conn_cm.__enter__ = mock.Mock(return_value=conn)
    conn_cm.__exit__ = mock.Mock(return_value=False)
    risposta_gb = (None, None, None, _scheda_uk())
    with mock.patch.object(ri.psycopg, "connect", return_value=conn_cm), \
            mock.patch.dict(ri._PAESI, {"GB": (mock.Mock(return_value=risposta_gb), 0.0)}), \
            mock.patch.object(ri.httpx, "Client"), \
            mock.patch.object(ri.time, "sleep"):
        stats = ri.arricchisci("postgresql://x", limite=1, paesi=["GB"])
    assert stats["ukfr_bocciate_senza_prova"] == 1
    assert stats["schede"] == 0
    assert conn.insert_scheda == 0
