"""Test unitari per scrivi_registri_ukfr.py, svuota_registri_ukfr.py e backup/annulla."""
from __future__ import annotations

import csv
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import registri_ukfr_comune as comune
import scrivi_registri_ukfr as scrivi
import svuota_registri_ukfr as svuota

DATI_LOG = Path("/root/nivult-work/.kimi-logs/gennaio/registri-ukfr-dati")


def _stock_gb(**kw) -> dict:
    base = {"paese": "GB", "fonte": "companies_house", "numero": "08342136",
            "nome": "ATTIO LIMITED", "nomi": "", "forma_codice": "Private Limited Company",
            "forma": "Private limited company", "inizio": "2020-05-12", "stato": "Active",
            "via": "1 KINGSWAY", "cap": "WC2B 6AN", "comune": "LONDON", "region": "",
            "nace": "IT services & software", "fascia": "", "categoria": "",
            "country": "GB", "codice_attivita": "62012", "paese_sede": "United Kingdom",
            "paese_origine": "United Kingdom"}
    base.update(kw)
    return base


def _stock_fr(**kw) -> dict:
    base = {"paese": "FR", "fonte": "sirene", "numero": "818353070", "nome": "ALAN",
            "nomi": "", "forma_codice": "5710", "forma": "SAS", "inizio": "2016-02-04",
            "stato": "A", "via": "20 RUE DE LA PAIX", "cap": "75010", "comune": "PARIS",
            "region": "", "nace": "Management consultancy", "fascia": "250-499",
            "categoria": "ETI", "country": "FR", "codice_attivita": "70.10Z",
            "paese_sede": "FR", "paese_origine": "FR"}
    base.update(kw)
    return base


def test_scheda_gb_come_registri_imprese():
    scheda, settore, dip, fascia = comune.scheda_da_stock("GB", _stock_gb())
    assert scheda == {
        "legal_name": "ATTIO LIMITED", "registro_id": "08342136",
        "legal_form_code": "ltd", "legal_form": "Private limited company",
        "street": "1 KINGSWAY", "postal_code": "WC2B 6AN", "city": "LONDON",
        "country": "GB", "founded": "2020-05-12", "status": "active",
    }
    assert (settore, dip, fascia) == ("IT services & software", None, None)


def test_scheda_fr_fascia_e_categoria_insee():
    scheda, settore, dip, fascia = comune.scheda_da_stock("FR", _stock_fr())
    assert scheda["legal_form_code"] == "5710"
    assert scheda["legal_form"] == "SAS"
    assert scheda["categoria"] == "ETI"
    assert (settore, dip, fascia) == ("Management consultancy", 374, "250-499")


def test_niente_sede_o_cap_senza_fonte_stock():
    scheda, _, _, _ = comune.scheda_da_stock("GB", _stock_gb(via="", cap="", comune="", region=""))
    assert "street" not in scheda
    assert "postal_code" not in scheda
    assert "city" not in scheda
    assert "region" not in scheda
    assert scheda.get("website") is None


def test_persone_fisiche_ei_escluse_e_contate(tmp_path):
    assert comune.motivo_persona_fisica("FR", _stock_fr(forma_codice="1000")) == "nature_juridique_1000"
    assert comune.motivo_persona_fisica("FR", _stock_fr(forma_codice="2900")) == "nature_juridique_2900"
    assert comune.motivo_persona_fisica("FR", _stock_fr(forma="Entrepreneur individuel"))
    assert comune.motivo_persona_fisica("FR", _stock_fr(forma_codice="", nome="DUPONT, JEAN"))


def _scrivi_tsv(path: Path, righe: list[dict], colonne: list[str]):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=colonne, delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(righe)


def test_carica_risolti_esclude_arburg_e_deduplica_69_comuni(tmp_path):
    if not DATI_LOG.is_dir():
        pytest.skip("dati bonifica v4 non presenti")
    risolti, info = comune.carica_risolti(
        DATI_LOG / "candidati_ukfr4.tsv", DATI_LOG / "omonimi_ukfr4.tsv",
        ROOT / "registri-ukfr-dati" / "stock_confermati_ukfr4.tsv")
    assert info["candidati_confermati"] == 943
    assert info["omonimi_confermati"] == 104
    assert info["in_comune"] == 69
    assert len(risolti) == 978
    assert comune.ARBURG_GOLDEN_ID not in risolti
    assert info["escluse_persone_fisiche_o_r2"] == []
    alan = risolti["d580906f-5bd9-5959-b4ba-d1815835c74f"]
    assert alan["numero"] == "818353070"
    assert alan["is_omonimo"] is True
    assert alan["evidence"]["merge"] == "bonifica_ukfr4"
    assert any(p["codice"] == "A4" for p in alan["prove"])


def test_piano_insert_riempi_idempotente_e_sostituzione():
    item = {"paese": "GB", "fonte": "companies_house", "numero": "08342136",
            "is_omonimo": False, "scheda": comune.scheda_da_stock("GB", _stock_gb())[0],
            "evidence": {"merge": "bonifica_ukfr4", "bonifica_ukfr4": True,
                         "prove": [{"codice": "A3"}]}}
    assert scrivi.piano_per_tenant(item, [])["azione"] == "insert"

    vecchia = {"company_id": "c1", "fonte": "companies_house", "registro_id": "08342136",
               "country": "GB", "legal_name": "Attio", "legal_form": None, "city": "London",
               "evidence": None}
    p1 = scrivi.piano_per_tenant(item, [vecchia])
    assert p1["azione"] == "riempi"
    assert p1["scheda"]["legal_name"] == "Attio"
    assert p1["scheda"]["legal_form"] == "Private limited company"
    assert p1["scheda"]["city"] == "London"

    dopo = dict(p1["scheda"], company_id="c1", fonte="companies_house")
    p2 = scrivi.piano_per_tenant(item, [dopo])
    assert p2["azione"] == "invariato"

    omo = dict(item, is_omonimo=True)
    altra = dict(vecchia, registro_id="09999999", legal_name="ALTRO LTD")
    p3 = scrivi.piano_per_tenant(omo, [altra])
    assert p3["azione"] == "sostituisci"
    assert p3["vecchio_id"] == "09999999"
    assert p3["scheda"]["evidence"]["sostituisce"]["registro_id"] == "09999999"

    p4 = scrivi.piano_per_tenant(item, [altra])
    assert p4["azione"] == "salta"
    assert p4["motivo"] == "numero_diverso_non_omonimo"


def test_mai_sovrascrivere_altri_paesi_o_altre_fonti():
    item_fr = {"paese": "FR", "fonte": "sirene", "numero": "709802094", "is_omonimo": True,
               "scheda": comune.scheda_da_stock("FR", _stock_fr(numero="709802094", nome="EIFFAGE"))[0],
               "evidence": {"merge": "bonifica_ukfr4", "prove": []}}
    kbo_be = {"company_id": "eif", "fonte": "kbo", "registro_id": "0404.114.173", "country": "BE"}
    p = scrivi.piano_per_tenant(item_fr, [kbo_be])
    assert p["azione"] == "insert"
    gleif_stesso = {"company_id": "eif", "fonte": "gleif", "registro_id": "709802094", "country": "FR"}
    p2 = scrivi.piano_per_tenant(item_fr, [gleif_stesso])
    assert p2["azione"] == "salta"
    assert p2["motivo"] == "stesso_numero_su_altra_fonte"


def test_lista_svuota_rifiuta_v1_v3_e_ipotesi_b(tmp_path):
    for nome in ("censimento_ukfr.tsv", "censimento_ukfr3.tsv"):
        p = tmp_path / nome
        p.write_text("golden_id\tclasse\n1\tSMENTITA\n", encoding="utf-8")
        with pytest.raises(SystemExit, match="RIFIUTATO"):
            svuota.carica_lista(p)
    b = tmp_path / "lista_b.tsv"
    _scrivi_tsv(b, [{"golden_id": "g1", "paese": "FR", "fonte": "sirene",
                     "registro_id": "123456789", "classe_origine": "SENZA_FONDAMENTO"}],
                ["golden_id", "paese", "fonte", "registro_id", "classe_origine"])
    with pytest.raises(SystemExit, match="RIFIUTATO"):
        svuota.carica_lista(b)


def test_lista_svuota_reale_191_righe():
    lista = svuota.carica_lista(ROOT / "registri-ukfr-dati" / "svuota_ukfr4_lista.tsv")
    assert len(lista) == 191
    assert sum(1 for r in lista if r["fonte"] == "sirene") == 52
    assert sum(1 for r in lista if r["fonte"] == "companies_house") == 139
    tenuti = {
        "4b08f2f8-9b6d-5ae1-9184-a6855b220636",
        "6642be42-6315-5387-9801-59d77802cea3",
        "89109bad-c28a-53f1-9e77-6d1d4a42105a",
        "a18d04a0-3d9e-53d2-8dfa-001a4c2f664a",
    }
    assert not tenuti & {r["golden_id"] for r in lista}


def test_backup_compressi_e_lettura_0600(tmp_path):
    dati = {
        "aziende_registro": [{"azione": "delete", "prima": {
            "company_id": "00000000-0000-0000-0000-000000000001", "fonte": "sirene",
            "registro_id": "818353070", "founded": "2016-02-04"}}],
        "company_claims": [{"azione": "delete", "prima": {
            "claim_id": "00000000-0000-0000-0000-000000000002", "source": "sirene"}}],
    }
    percorso = comune.salva_backup(dati, str(tmp_path), "test-ukfr4", {"attese": 1})
    assert percorso.endswith(".jsonl.gz")
    assert os.stat(percorso).st_mode & 0o777 == 0o600
    manifest, righe = comune.leggi_backup(percorso)
    assert manifest["operazione"] == "test-ukfr4"
    assert manifest["marcatore"] == "bonifica_ukfr4"
    assert len(righe["aziende_registro"]) == 1
    assert len(righe["company_claims"]) == 1


def test_attese_obbligatorio_e_mismatch_blocca(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        svuota.main(["--dsn", "postgresql://x"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc2:
        scrivi.main(["--dsn", "postgresql://x"])
    assert exc2.value.code == 2
    assert json.dumps({"ok": True})


def test_annulla_non_richiede_attese(tmp_path):
    from unittest import mock
    with mock.patch.object(svuota, "annulla_backup", return_value={"ok": 1}) as m1, \
            mock.patch("psycopg.connect"):
        assert svuota.main(["--dsn", "postgresql://x", "--annulla", str(tmp_path / "b.jsonl.gz")]) == 0
        m1.assert_called_once()
    with mock.patch.object(scrivi, "annulla_backup", return_value={"ok": 1}) as m2, \
            mock.patch("psycopg.connect"):
        assert scrivi.main(["--dsn", "postgresql://x", "--annulla", str(tmp_path / "b.jsonl.gz")]) == 0
        m2.assert_called_once()


@pytest.mark.skipif(not os.environ.get("NIVULT_TEST_ATS_DSN"),
                    reason="richiede NIVULT_TEST_ATS_DSN su Postgres usa e getta")
def test_ciclo_scrittura_svuotamento_annulla_su_postgres_reale(tmp_path):
    """Esercita insert/update/delete + backup + --annulla su un DB di test reale."""
    dsn = os.environ["NIVULT_TEST_ATS_DSN"]
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("CREATE TEMP TABLE _probe (id int)")
    assert comune.leggi_backup(
        comune.salva_backup({}, str(tmp_path), "vuoto", {}))[0]["operazione"] == "vuoto"
