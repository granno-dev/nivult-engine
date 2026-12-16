"""Casi reali anonimizzati per i filtri KBO/SIRENE (16/12/2026) e lo script di rimozione."""
from __future__ import annotations

import json
import os
import sys
import zipfile
from pathlib import Path
from unittest import mock

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import kbo_carica
from nivult.ats import registri_imprese as ri


def _client_fr(results):
    def handler(request):
        return httpx.Response(200, json={"results": results})
    return httpx.Client(transport=httpx.MockTransport(handler))


def _base_fr(**kw):
    row = {
        "siren": "356000000",
        "nom_raison_sociale": "EXEMPLE INDUSTRIE",
        "nom_complet": "EXEMPLE INDUSTRIE",
        "nature_juridique": "5510",
        "statut_diffusion": "O",
        "etat_administratif": "A",
        "opposition_diffusion_commerciale": False,
        "complements": {"est_entrepreneur_individuel": False},
        "siege": {
            "adresse": "1 RUE DE L USINE 69001 LYON",
            "code_postal": "69001",
            "libelle_commune": "LYON",
            "statut_diffusion_etablissement": "O",
            "latitude": "45.76",
            "longitude": "4.83",
        },
        "date_creation": "1991-01-01",
        "categorie_entreprise": "ETI",
        "tranche_effectif_salarie": "32",
        "activite_principale": "62.01Z",
    }
    row.update(kw)
    return row


def test_fr_accetta_societa_attiva_diffusione_completa():
    with _client_fr([_base_fr()]) as cli:
        esito = ri._fr(cli, "Exemple Industrie")
    assert esito is not None
    scheda = esito[3]
    assert scheda["legal_name"] == "EXEMPLE INDUSTRIE"
    assert scheda["legal_form_code"] == "5510"
    assert scheda["street"] == "1 RUE DE L USINE 69001 LYON"
    assert scheda["status"] == "active"


@pytest.mark.parametrize("modifica", [
    {"statut_diffusion": "P"},
    {"statut_diffusion": "N"},
    {"etat_administratif": "C"},
    {"nature_juridique": "1000"},
    {"nature_juridique": "2900"},
    {"complements": {"est_entrepreneur_individuel": True}},
])
def test_fr_rifiuta_persone_fisiche_opt_out_e_cessate(modifica):
    with _client_fr([_base_fr(**modifica)]) as cli:
        assert ri._fr(cli, "Exemple Industrie") is None


def test_fr_non_pubblica_indirizzo_stabilimento_non_diffondibile():
    row = _base_fr()
    row["siege"]["statut_diffusion_etablissement"] = "P"
    with _client_fr([row]) as cli:
        esito = ri._fr(cli, "Exemple Industrie")
    assert esito is not None
    scheda = esito[3]
    assert "street" not in scheda
    assert "postal_code" not in scheda
    assert "city" not in scheda
    assert "latitude" not in scheda


def test_combacia_rifiuta_sottostringa_su_nomi_con_virgola():
    assert not ri._combacia("vanroey.be", ["Vanroey-Noël, Julie"])
    assert not ri._combacia("spagobrussels.be", ["Spago, Karl"])
    assert not ri._combacia("Solutions30", ["NABIL AMARA, SOLUTIONS30"])
    assert ri._combacia("Spago, Karl", ["Spago, Karl"])


class _CurFinto:
    def __init__(self, righe):
        self.righe = righe

    def fetchall(self):
        return self.righe


def test_be_rifiuta_forma_vuota_ma_accetta_sa_con_virgola():
    cur = _CurFinto([
        ("0000.000.001", "AC", "", "", None, "Vanroey", "", None, None, None, None, "62"),
        ("0000.000.002", "AC", "014", "SA", None, "Spago, Karl", "Spago, Karl", None, None, None, None, "62"),
        ("0000.000.003", "AC", "0650", "SA", None, "ACME BELGIUM", "ACME BELGIUM", "Rue Neuve", "1", "1000", "Bruxelles", "62"),
        ("0000.000.004", "AC", "", "", None, "Senza Forma SRL", "Senza Forma SRL", None, None, None, None, "62"),
    ])
    conn = mock.Mock()
    conn.execute.return_value = cur
    with mock.patch.object(ri, "_DB_LOCALE", conn):
        assert ri._be(None, "vanroey.be") is None
        assert ri._be(None, "Senza Forma") is None
        sa = ri._be(None, "Spago, Karl")
        esito = ri._be(None, "Acme Belgium")
    assert sa is not None
    assert sa[3]["registro_id"] == "0000.000.002"
    assert sa[3]["legal_form_code"] == "014"
    assert esito is not None
    assert esito[3]["registro_id"] == "0000.000.003"
    assert "nullif(forma_codice, '') IS NOT NULL" in conn.execute.call_args[0][0]


def _carica_modulo(nome: str, rel: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(nome, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_script_rimozione_predicato_solo_persone_fisiche_e_atteso_obbligatorio():
    mod = _carica_modulo("rimuovi_pf", "scripts/migrazioni/2026-12-16/rimuovi_persone_fisiche_registro.py")
    assert "status" not in mod._PREDICATO
    assert "STRPOS" not in mod._PREDICATO
    assert "SUBSTR(ar.legal_form_code, 1, 1) IN ('1', '2')" in mod._PREDICATO
    with mock.patch.object(mod, "raccogli", return_value={"registro": [], "claims": [], "dettagli": []}), \
            mock.patch.object(mod.psycopg, "connect") as connect:
        connect.return_value.__enter__.return_value = mock.Mock()
        with pytest.raises(SystemExit) as exc:
            mod.main(["--dsn", "postgresql://x", "--conferma"])
        assert exc.value.code == 2


def test_ripristino_selettore_57_e_guardia_chiavi_condivise(tmp_path):
    mod = _carica_modulo("ripristina_57", "scripts/migrazioni/2026-12-16/ripristina_sirene_57.py")
    base = {"company_id": "00000000-0000-0000-0000-000000000001", "fonte": "sirene",
            "country": "FR", "registro_id": "356000000", "status": None, "legal_form_code": "5510"}
    righe = [dict(base, company_id=f"00000000-0000-0000-0000-{i:012d}", registro_id=f"{i:09d}")
             for i in range(mod.ATTESO)]
    escluse = [
        dict(base, company_id="00000000-0000-0000-0000-000000000901", registro_id="900000001", legal_form_code="1000"),
        dict(base, company_id="00000000-0000-0000-0000-000000000902", registro_id="900000002", status="active"),
        dict(base, company_id="00000000-0000-0000-0000-000000000903", fonte="kbo", country="BE", registro_id="1", legal_form_code=None),
    ]
    dettagli = [{"company_id": r["company_id"]} for r in righe]
    backup = tmp_path / "b.json"
    backup.write_text(json.dumps({"registro": righe + escluse, "claims": [], "dettagli": dettagli}))
    dati = mod.carica_backup(str(backup))
    assert len(dati["registro"]) == mod.ATTESO == 57
    assert len(dati["entity_keys"]) == 57
    # chiave condivisa con una delle 17 escluse -> stop
    escluse[0]["registro_id"] = righe[0]["registro_id"]
    backup.write_text(json.dumps({"registro": righe + escluse, "claims": [], "dettagli": dettagli}))
    with pytest.raises(RuntimeError, match="condivisi"):
        mod.carica_backup(str(backup))


def test_ripristino_belga_selettore_uno_e_guardia_escluse(tmp_path):
    mod = _carica_modulo("ripristina_be", "scripts/migrazioni/2026-12-16/ripristina_belga_014.py")
    be = {"company_id": "d19c7c9a-47ba-4877-8c36-1f614c73fd3e", "fonte": "kbo",
          "country": "BE", "registro_id": "0435.912.159", "status": "active",
          "legal_form_code": "014"}
    escluse = [
        dict(be, company_id=f"00000000-0000-0000-0000-{i:012d}", registro_id=f"0000.000.{i:03d}",
             legal_form_code=None)
        for i in range(4)
    ] + [
        dict(be, company_id=f"00000000-0000-0000-0000-{i:012d}", registro_id=f"{i:09d}",
             fonte="sirene", country="FR", legal_form_code=code)
        for i, code in enumerate(["1000"] * 6 + ["2900"] * 6, start=10)
    ]
    sirene_ok = dict(be, company_id="00000000-0000-0000-0000-000000000099",
                     registro_id="356000000", fonte="sirene", country="FR", legal_form_code="5710")
    dettagli = [{"company_id": r["company_id"], "hq_da": "gleif"}
                for r in [be, *escluse, sirene_ok]]
    backup = tmp_path / "be.json"
    backup.write_text(json.dumps({
        "registro": [be, *escluse, sirene_ok], "claims": [], "dettagli": dettagli}))
    dati = mod.carica_backup(str(backup))
    assert mod.ATTESO == 1
    assert dati["company_ids"] == [be["company_id"]]
    assert len(dati["escluse"]) == 16
    escluse[0]["registro_id"] = be["registro_id"]
    backup.write_text(json.dumps({
        "registro": [be, *escluse, sirene_ok], "claims": [], "dettagli": dettagli}))
    with pytest.raises(RuntimeError, match="condivisa"):
        mod.carica_backup(str(backup))


def test_kbo_carica_esclude_persone_fisiche_dallo_zip(tmp_path):
    zip_path = tmp_path / "kbo.zip"
    out_path = tmp_path / "kbo.tsv.gz"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("code.csv", (
            "Category;Code;Language;Description\nJuridicalForm;0650;FR;SA\n"
        ).replace(";", ","))
        z.writestr("enterprise.csv", (
            "EnterpriseNumber;Status;JuridicalForm;StartDate;TypeOfEnterprise\n"
            "0001;AC;0650;01-01-2000;Entreprise\n"
            "0002;AC;;01-01-2000;Personne physique\n"
            "0003;AC;0650;01-01-2000;Natuurlijke persoon\n"
        ).replace(";", ","))
        z.writestr("denomination.csv", (
            "EntityNumber;TypeOfDenomination;Denomination\n"
            "0001;001;ACME SA\n0002;001;DUPONT JEAN\n0003;001;MARTIN PAUL\n"
        ).replace(";", ","))
        z.writestr("address.csv", "EntityNumber;TypeOfAddress;DateStrikingOff;StreetFR;HouseNumber;Zipcode;MunicipalityFR\n")
        z.writestr("activity.csv", "EntityNumber;Classification;NaceVersion;ActivityGroup;NaceCode\n")
    assert kbo_carica.estrai(str(zip_path), str(out_path)) == 1
    import gzip
    with gzip.open(out_path, "rt", encoding="utf-8") as f:
        righe = list(f)
    assert len(righe) == 1
    assert righe[0].startswith("0001\t")


def test_script_rimozione_backup_0600_e_guardia_atteso(tmp_path):
    script_path = ROOT / "scripts" / "migrazioni" / "2026-12-16" / "rimuovi_persone_fisiche_registro.py"
    import importlib.util
    spec = importlib.util.spec_from_file_location("rimuovi_pf", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    dati = {"registro": [{"company_id": "00000000-0000-0000-0000-000000000001",
                          "fonte": "kbo", "legal_name": "Segreto, Nome"}],
            "claims": [], "dettagli": [], "claim_keys": ["registry:BE:1"]}
    backup = mod.salva_backup(dati, str(tmp_path))
    assert os.stat(backup).st_mode & 0o777 == 0o600
    with open(backup) as f:
        assert json.load(f)["registro"][0]["legal_name"] == "Segreto, Nome"

    with mock.patch.object(mod, "raccogli", return_value=dati), \
            mock.patch.object(mod.psycopg, "connect") as connect:
        connect.return_value.__enter__.return_value = mock.Mock()
        assert mod.main(["--dsn", "postgresql://x", "--conferma", "--atteso", "74"]) == 2
        connect.return_value.__enter__.return_value.execute.assert_not_called()
