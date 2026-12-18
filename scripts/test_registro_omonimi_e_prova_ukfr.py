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


# ── 18/12/2026: prova non circolare, evidence, numero gia' svuotato ───

def test_ukmed_hq_gleif_e_anno_gleif_non_sono_prove():
    # Ukmed (CH 06461129): sede e anno letti da GLEIF, che deriva dal
    # registro stesso. Prima passava come B1:gleif+B3:gleif.
    scheda = _scheda_uk(city="Bolton", postal_code="BL6 6HG", founded="2007-12-31")
    det = [{"city": "BOLTON", "zipcode": "BL6 6HG", "country": "GB", "fonte": "gleif"}]
    reg = [{"fonte": "gleif", "founded": "2007-12-31"}]
    assert ri._valuta_prove_ukfr("GB", scheda, {}, det, reg) is None


def test_mersen_solo_gleif_non_passa_piu_costo_dichiarato():
    scheda = {"registro_id": "572060333", "legal_name": "MERSEN", "city": "COURBEVOIE",
              "postal_code": "92400", "founded": "1980-12-01"}
    det = [{"city": "COURBEVOIE", "zipcode": "92400", "country": "FR", "fonte": "gleif"}]
    assert ri._valuta_prove_ukfr("FR", scheda, {"pdl_locality": "tour-en-sologne",
                                                "pdl_country": "france", "pdl_founded": "1891"},
                                 det, []) is None


def test_abc_arbitrage_b1_gleif_piu_anno_pdl_non_passa_per_r1():
    # Il rapporto lo dava passante (B3:pdl_founded), ma R1 (17/12) dice che
    # l'anno da solo non conferma e Parigi non vale come B2: senza B1 non
    # circolare la regola non passa. Non si aggira.
    scheda = {"registro_id": "400343182", "legal_name": "ABC ARBITRAGE", "city": "PARIS",
              "postal_code": "75002", "founded": "1995-03-15"}
    det = [{"city": "PARIS", "zipcode": "75002", "country": "FR", "fonte": "gleif"}]
    pdl = {"pdl_locality": "paris", "pdl_country": "france", "pdl_founded": "1995"}
    assert ri._valuta_prove_ukfr("FR", scheda, pdl, det, []) is None


def test_prova_indipendente_resta_ammessa_e_porta_evidence():
    det = [{"city": "", "zipcode": "M1 1AE", "country": "GB", "fonte": "sito"}]
    cod, ev = ri._valuta_prove_ukfr_ev("GB", _scheda_uk(), {"pdl_founded": "2017"}, det, [])
    assert cod == "B1:sito+B3:pdl_founded"
    assert ev["prova_ukfr"]["regola"] == cod
    assert ev["prova_ukfr"]["prove"] == [
        {"codice": "B1", "fonte": "sito", "valore": "M11AE"},
        {"codice": "B3", "fonte": "pdl_founded", "valore": 2017}]
    # nessuna prova -> nessuna evidence
    assert ri._valuta_prove_ukfr_ev("GB", _scheda_uk(), {}, [], []) == (None, None)


def test_scrivi_scheda_salva_evidence_e_non_tocca_le_chiavi_esistenti():
    import json
    visti = []

    class _C:
        def execute(self, sql, params):
            visti.append((sql, params))

    ev = {"prova_ukfr": {"regola": "B1:sito"}}
    assert ri.scrivi_scheda(_C(), "cid", "companies_house", _scheda_uk(), None, ev)
    sql, par = visti[0]
    assert json.loads(par["evidence"]) == ev
    # l'upsert fonde le chiavi (||) invece di sovrascrivere: 'merge' resta
    assert "aziende_registro.evidence" in sql and "||" in sql
    # senza evidence: parametro NULL, evidence esistente conservata
    visti.clear()
    ri.scrivi_scheda(_C(), "cid", "companies_house", _scheda_uk())
    assert visti[0][1]["evidence"] is None
    assert "EXCLUDED.evidence IS NULL THEN aziende_registro.evidence" in visti[0][0]


def _giro_arricchisci(tmp_path, monkeypatch, registro_id, scrivi_lista=True):
    lista = tmp_path / "svuota.tsv"
    scrivi_lista and lista.write_text("golden_id\tpaese\tcompany\tfonte\tregistro_id\n"
                     "a\tGB\tUkmed\tcompanies_house\t06461129\n"
                     "b\tGB\tThe Birches Nursery\tcompanies_house\t17229769\n")
    scrivi_lista and monkeypatch.setenv("UKFR_SVUOTA_LISTA", str(lista))
    inserti = []

    class _Cur:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=None):
            if "SELECT to_regclass" in sql:
                return _Cur([(None,)])
            if "FROM ats_companies ac" in sql:
                return _Cur([("greenhouse", "acme", "Acme", "GB", "cid-1")])
            if "pdl_locality, pdl_country" in sql:
                return _Cur([("manchester", "united kingdom", "2016")])
            if "INSERT INTO aziende_registro" in sql:
                inserti.append(params)
            return _Cur([])

    cm = mock.Mock()
    cm.__enter__ = mock.Mock(return_value=_Conn())
    cm.__exit__ = mock.Mock(return_value=False)
    risposta = (None, None, None, _scheda_uk(registro_id=registro_id))
    with mock.patch.object(ri.psycopg, "connect", return_value=cm), \
            mock.patch.dict(ri._PAESI, {"GB": (mock.Mock(return_value=risposta), 0.0)}), \
            mock.patch.object(ri.httpx, "Client"), mock.patch.object(ri.time, "sleep"):
        stats = ri.arricchisci("postgresql://x", limite=1, paesi=["GB"])
    return stats, inserti


@pytest.mark.parametrize("numero", ["06461129", "17229769"])
def test_numero_gia_svuotato_non_rientra_nemmeno_con_prova(tmp_path, monkeypatch, numero):
    # la prova PDL c'e' (Manchester + 2016): senza la lista passerebbe
    stats, inserti = _giro_arricchisci(tmp_path, monkeypatch, numero)
    assert inserti == []
    assert stats["ukfr_gia_svuotato"] == 1 and stats["schede"] == 0


def test_numero_diverso_con_prova_non_circolare_resta_ammesso(tmp_path, monkeypatch):
    import json
    stats, inserti = _giro_arricchisci(tmp_path, monkeypatch, "99999999")
    assert stats["schede"] == 1 and len(inserti) == 1
    ev = json.loads(inserti[0]["evidence"])
    assert ev["prova_ukfr"]["regola"] == "B2:pdl_locality+B3:pdl_founded"


# ── 18/12 revisione: provenienze composte, vuote, lista fail-closed ───

@pytest.mark.parametrize("fonte,ok", [
    ("gleif+cctld", False), ("GLEIF", False), ("sirene:bulk", False),
    ("companies_house+cctld", False), ("pdl+cctld", True), ("sito", True),
    ("offerte", True), ("", False), (None, False), ("  ", False), ("+cctld", False)])
def test_fonte_indipendente_composte(fonte, ok):
    assert ri._fonte_indipendente(fonte) is ok


def test_valuta_scarta_provenienze_composte_e_vuote():
    for f in ("gleif+cctld", "GLEIF", "sirene:bulk", "", None):
        det = [{"city": "", "zipcode": "M1 1AE", "country": "GB", "fonte": f}]
        assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {}, det, []) is None
        assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {"pdl_founded": "2017"}, [],
                                     [{"fonte": f, "founded": "2017-01-01"}]) is None
    det = [{"city": "", "zipcode": "M1 1AE", "country": "GB", "fonte": "pdl+cctld"}]
    assert ri._valuta_prove_ukfr("GB", _scheda_uk(), {}, det, []) == "B1:pdl+cctld"


def _conn_dettagli(hq_da):
    class _Cur:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

    class _Conn:
        def execute(self, sql, params=None):
            if "SELECT to_regclass" in sql:
                return _Cur([("aziende_dettagli",)])
            if "pdl_locality, pdl_country" in sql:
                return _Cur([])
            if "FROM aziende_dettagli" in sql:
                return _Cur([("Manchester", "M1 1AE", "GB", hq_da)])
            return _Cur([])
    return _Conn()


@pytest.mark.parametrize("hq_da,atteso", [
    ("gleif+cctld", None), ("companies_house+cctld", None), ("", None),
    (None, None), ("sito", "B1:sito")])
def test_prova_db_hq_da_composto_o_vuoto(hq_da, atteso):
    assert ri.prova_indipendente_ukfr(_conn_dettagli(hq_da), "c", "p", "s", "GB",
                                      _scheda_uk(), "Acme") == atteso


@pytest.mark.parametrize("contenuto", [None, "", "golden_id\tpaese\n", "fonte\tregistro_id\n",
                                       "fonte\tx\ncompanies_house\t1\n"])
def test_lista_assente_illeggibile_vuota_fail_chiuso(tmp_path, monkeypatch, contenuto):
    p = tmp_path / "l.tsv"
    if contenuto is not None:
        p.write_text(contenuto)
    monkeypatch.setenv("UKFR_SVUOTA_LISTA", str(p))
    assert ri._svuotati_ukfr() is None
    stats, inserti = _giro_arricchisci(tmp_path, monkeypatch, "99999999", scrivi_lista=False)
    assert inserti == [] and stats["ukfr_lista_assente"] == 1
    assert "ukfr_bocciate_senza_prova" not in stats and stats["schede"] == 0


def test_lista_binaria_illeggibile_fail_chiuso(tmp_path, monkeypatch):
    p = tmp_path / "l.tsv"
    p.write_bytes(b"\xff\xfe\x00\x80")
    monkeypatch.setenv("UKFR_SVUOTA_LISTA", str(p))
    assert ri._svuotati_ukfr() is None


def test_numero_normalizzato_prefisso_minuscolo(tmp_path, monkeypatch):
    lista = tmp_path / "l.tsv"
    lista.write_text("fonte\tregistro_id\ncompanies_house\t SC 123456\n")
    monkeypatch.setenv("UKFR_SVUOTA_LISTA", str(lista))
    assert ("companies_house", "SC123456") in ri._svuotati_ukfr()
    stats, inserti = _giro_arricchisci(tmp_path, monkeypatch, "sc123456", scrivi_lista=False)
    assert inserti == [] and stats["ukfr_gia_svuotato"] == 1


def test_bloccato_da_lista_conta_solo_in_gia_svuotato(tmp_path, monkeypatch):
    stats, _ = _giro_arricchisci(tmp_path, monkeypatch, "06461129")
    assert stats["ukfr_gia_svuotato"] == 1
    assert "ukfr_bocciate_senza_prova" not in stats
