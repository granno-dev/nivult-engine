"""Banco decisione 4 (13/12/2026): provenienza atomica nello shadow export.

Valore e fonte dei campi copiati dal Golden vengono scritti nello STESSO
passo (`shadow_export.applica_campi_golden`): prima il loop di
`build_shadow_projection` copiava 8 campi senza aggiornare le etichette
`*_source`, etichettando come 'pdl' valori Wikidata e viceversa. Nuovo
campo additivo `linkedin_url_source` (nell'API i campi si aggiungono, non
si tolgono ne' si rinominano). `third_party_attributions` viene calcolato
anche sulle righe shadow (`provenienze_da_riga` + `_provenienze_manifest`
in esporta). Senza DB: funzioni pure su dizionari.
"""
from __future__ import annotations

import json

from nivult.ats import esporta, shadow_export

GOLDEN = {
    "trade_name": "Landor", "legal_name": "Landor & Fitch Group Limited",
    "primary_domain": "landor.com", "hq_country": "US",
    "size_range": "1001-5000", "linkedin_url": "https://www.linkedin.com/company/landor",
    "lei": None, "logo_url": "https://landor.com/logo.png",
}


def _riga():
    # riga legacy-tipo con etichette preesistenti (come dal deepcopy)
    return {
        "ats": "greenhouse", "company_slug": "landor",
        "company_name_source": "raw", "size_range_source": "pdl (free dataset)",
        "industry_source": "company_site", "founded_source": None,
        "employees_source": "sito",
    }


def test_campo_golden_con_fonte():
    lineage = {"trade_name": {"source": "pdl"}, "size_range": {"source": "site"},
               "linkedin_url": {"source": "pdl"}, "lei": {"source": "gleif"}}
    assert shadow_export.campo_golden_con_fonte(GOLDEN, lineage, "trade_name") == \
        ("Landor", "pdl (free dataset)")
    assert shadow_export.campo_golden_con_fonte(GOLDEN, lineage, "size_range") == \
        ("1001-5000", "site")
    assert shadow_export.campo_golden_con_fonte(GOLDEN, lineage, "lei") == (None, "gleif")
    # fonte assente -> etichetta None (il valore resta quello Golden)
    assert shadow_export.campo_golden_con_fonte(GOLDEN, {}, "trade_name") == \
        ("Landor", None)
    assert shadow_export.campo_golden_con_fonte(GOLDEN, None, "logo_url") == \
        ("https://landor.com/logo.png", None)


def test_applica_campi_valore_e_fonte_stesso_passo():
    # cambiando la fonte vincente cambia anche l'etichetta, nello stesso
    # passo che scrive il valore
    for fonte, attesa in (("pdl", "pdl (free dataset)"), ("wikidata", "wikidata"),
                          ("gleif", "gleif"), ("site", "site"), ("ats", "ats")):
        row = _riga()
        golden = dict(GOLDEN)
        lineage = {f: {"source": fonte} for f in shadow_export._CAMPI_COPIATI}
        shadow_export.applica_campi_golden(row, golden, lineage)
        assert row["trade_name"] == "Landor"
        assert row["company_name_source"] == attesa, fonte
        assert row["size_range_source"] == attesa, fonte
        assert row["linkedin_url_source"] == attesa, fonte  # chiave NUOVA
        # i campi senza slot nel formato riga non inventano etichette
        assert "lei_source" not in row and "logo_url_source" not in row
    # lineage assente: valori copiati, nessuna etichetta toccata (restano
    # quelle legacy, stantie ma non peggiorate)
    row = _riga()
    shadow_export.applica_campi_golden(row, GOLDEN, {})
    assert row["trade_name"] == "Landor" and row["size_range"] == "1001-5000"
    assert row["company_name_source"] == "raw"
    assert "linkedin_url_source" not in row


def test_nessun_campo_pdl_senza_etichetta_pdl():
    # per ogni campo con slot: fonte 'pdl' -> etichetta che dichiara 'pdl'
    for campo, slot in shadow_export._SLOT_FONTE.items():
        row = _riga()
        shadow_export.applica_campi_golden(
            row, GOLDEN, {campo: {"source": "pdl"}})
        assert "pdl" in row[slot], (campo, slot)


def test_provenienze_da_riga_e_manifest():
    row = _riga()
    row["linkedin_url_source"] = "pdl (free dataset)"
    assert shadow_export.provenienze_da_riga(row) == {"pdl"}
    row["founded_source"] = "gleif"
    assert shadow_export.provenienze_da_riga(row) == {"pdl", "gleif"}
    # nessuna etichetta di terzi -> insieme vuoto (la voce PDL NON entra)
    assert shadow_export.provenienze_da_riga({"company": "x",
                                              "size_range_source": "sito"}) == set()
    # manifest: merge fra provenienze legacy (gia' nel manifest) e shadow
    manifest = {"third_party_attributions": esporta.attribuzioni_visibili({"pdl"})}
    esporta._provenienze_manifest(manifest, {"gleif"})
    fonti = {v["source"] for v in manifest["third_party_attributions"]}
    assert fonti == {esporta.ATTRIBUZIONI_TERZE_PARTI[0]["source"],
                     esporta.ATTRIBUZIONI_TERZE_PARTI[2]["source"]}
    # shadow senza terzi: il manifest resta com'era
    manifest = {"third_party_attributions": esporta.attribuzioni_visibili({"pdl"})}
    esporta._provenienze_manifest(manifest, set())
    assert {v["source"] for v in manifest["third_party_attributions"]} == \
        {esporta.ATTRIBUZIONI_TERZE_PARTI[0]["source"]}


def test_lineage_riga_golden_proiezione():
    # il campo lineage entra nella proiezione e si parsa come dizionario
    assert "lineage" in shadow_export._GOLDEN_FIELDS
    golden = {"lineage": json.dumps({"trade_name": {"source": "pdl"}})}
    assert shadow_export._lineage(golden) == {"trade_name": {"source": "pdl"}}
    assert shadow_export._lineage({"lineage": "rotto{"}) == {}
    assert shadow_export._lineage({}) == {}


def test_parita_matcher_provenienze_legacy():
    # la stessa regola del percorso legacy (etichette, non valori)
    assert esporta._provenienze_terze_parti is shadow_export.provenienze_terze_parti
    assert esporta._provenienze_terze_parti(
        "pdl (free dataset)", "company_site", "gleif") == {"pdl", "gleif"}
