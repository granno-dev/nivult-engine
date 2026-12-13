"""Banco delle attribuzioni delle fonti aperte di terzi (Sprint 2, 11/12).

L'attribuzione CC BY 4.0 di PDL si dichiara a LIVELLO DI MANIFEST, non di
riga: una costante unica in `esporta.ATTRIBUZIONI_TERZE_PARTI` (inglese:
nome della fonte, link alla fonte, link alla licenza, disclaimer di
assenza di garanzie, modifiche «filtered, normalized, and combined with
other sources»), scritta nel manifest degli export come chiave NUOVA
`third_party_attributions` ed esposta dall'endpoint /v1/coverage
(aggiorna.py la copia nella tabella meta, dati.copertura() la risponde).
Wikidata e GLEIF sono CC0: voci informative, nessun obbligo.

Regola del manifest: la voce PDL entra SOLO se l'export contiene campi di
provenienza PDL — si guardano le etichette dei campi `*_source` delle righe
(`size_range_source: 'pdl (free dataset)'`, `industry_source`,
`founded_source`, `employees_source`), non i valori dei campi.
"""
from __future__ import annotations

from nivult.ats import esporta
from nivult.ats.aziende_pdl import DATASET as PDL_DATASET

VOCI = {v["_key"]: v for v in esporta.ATTRIBUZIONI_TERZE_PARTI}
CAMPI_OBBLIGATORI = {"source", "url", "license", "license_url",
                     "changes", "disclaimer"}


def test_costante_forma_inglese_completa():
    # ogni voce ha i 6 campi richiesti; i link CC BY 4.0 puntano a
    # creativecommons.org/licenses/by/4.0/
    pdl = VOCI["pdl"]
    assert CAMPI_OBBLIGATORI <= set(pdl)
    assert pdl["source"] == "People Data Labs — Free Company Dataset"
    assert pdl["license"] == "CC BY 4.0"
    assert pdl["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "warranty" in pdl["disclaimer"].lower()
    assert pdl["changes"] == "filtered, normalized, and combined with other sources"
    # la versione del dataset (dump N5 del 13/09/2026) viaggia nella voce PDL
    assert pdl["dataset"] == PDL_DATASET
    assert pdl["dataset"]["downloaded_at"] == "2026-09-13"
    # Wikidata e GLEIF: CC0, voci informative (nessun obbligo d'attribuzione)
    for chiave in ("wikidata", "gleif"):
        assert VOCI[chiave]["license"] == "CC0 1.0"
        assert VOCI[chiave]["license_url"] == \
            "https://creativecommons.org/publicdomain/zero/1.0/"


def test_chiave_interna_non_esce_nel_json():
    visibili = esporta.attribuzioni_visibili({"pdl", "wikidata", "gleif"})
    assert len(visibili) == 3
    for voce in visibili:
        assert "_key" not in voce


def test_manifest_pdl_solo_se_provenienza_pdl():
    # la regola: la voce PDL entra nel manifest SOLO se l'export contiene
    # campi di provenienza PDL (etichette *_source delle righe)
    assert esporta.attribuzioni_visibili(set()) == []
    assert [v["source"] for v in esporta.attribuzioni_visibili({"pdl"})] == \
        [VOCI["pdl"]["source"]]
    # nessuna provenienza PDL dichiarata -> niente voce PDL (anche se i
    # valori parlano di aziende del dataset: conta la fonte dichiarata)
    assert esporta.attribuzioni_visibili({"wikidata"})[0]["source"] == "Wikidata"
    assert all(v["source"] != VOCI["pdl"]["source"]
               for v in esporta.attribuzioni_visibili({"wikidata", "gleif"}))


def test_provenienze_dalle_etichette_source():
    # come `aziende()` accumola le fonti: dalle etichette, non dai valori
    assert esporta._provenienze_terze_parti(
        "pdl (free dataset)", "company_site", "pdl (free dataset, solo anno)",
        "sito") == {"pdl"}
    assert esporta._provenienze_terze_parti(
        "wikidata", "wikidata", "gleif", "wikidata") == {"wikidata", "gleif"}
    assert esporta._provenienze_terze_parti(
        "registro (fascia)", "job_mix", "sirene", "sito") == set()
    assert esporta._provenienze_terze_parti(None, "", None, None) == set()
    # le fonti migliori mascherano PDL: la riga dichiara 'sito', non pdl
    assert esporta._provenienze_terze_parti(
        "sito", "company_site", "gleif", "sito") == {"gleif"}
