# Attribuzioni delle fonti aperte di terzi — bozza per Docs API/ToS e schede marketplace

> Bozza interna (Sprint 2, 11/12/2026) — **NON pubblicare**: i testi qui sotto
> sono pronti per essere incollati, ma l'uscita va decisa e revisionata da
> Giuseppe. Fonte unica di verità del manifest: la costante
> `ATTRIBUZIONI_TERZE_PARTI` in `src/nivult/ats/esporta.py` (inglese), che
> alimenta la chiave `third_party_attributions` del manifest degli export
> (`manifest-ultimo.json` / `manifest-campione.json`) e l'endpoint `/v1/coverage`.

## 1. Testo per la documentazione API (Docs / ToS)

**Third-party open data sources.** Some company fields may originate from
open third-party datasets, in addition to the job postings and registries we
collect directly. Where present, these fields carry a `*_source` label in
each record (for example `size_range_source`, `industry_source`,
`founded_source`, `employees_source`), and the export manifest includes a
`third_party_attributions` entry naming the source, its license, and the
modifications applied.

- **People Data Labs — Free Company Dataset**
  (https://www.peopledatalabs.com/free-company-dataset), licensed under
  **CC BY 4.0** (https://creativecommons.org/licenses/by/4.0/). Changes made
  by us: *filtered, normalized, and combined with other sources*. Provided
  without warranty of any kind, express or implied.
- **Wikidata** (https://www.wikidata.org/), licensed under **CC0 1.0**
  (https://creativecommons.org/publicdomain/zero/1.0/) — public domain, no
  attribution required (informational entry).
- **GLEIF — Global Legal Entity Identifier Foundation** (LEI data,
  https://www.gleif.org/), licensed under **CC0 1.0** — public domain, no
  attribution required (informational entry).

**Carve-out:** open data from third-party sources remains under its own
license; nothing in these terms transfers any additional rights over
third-party data beyond what its license grants. Our own database — the
job postings, enrichments, and derived signals we produce — is licensed to
customers under our subscription terms and is not covered by the open
licenses above.

## 2. Testo corto per le schede Apify / RapidAPI

**Attribution & sources.** Company firmographics may combine our own job
data with open datasets: **People Data Labs — Free Company Dataset**
(CC BY 4.0, https://creativecommons.org/licenses/by/4.0/ — filtered,
normalized, and combined with other sources), **Wikidata** (CC0 1.0) and
**GLEIF** LEI data (CC0 1.0). Open data stays under its own license; our
proprietary signals are covered by the plan terms.

## 3. Regole operative (per chi pubblica)

- L'attribuzione è a **livello di manifest/licenza**, non di riga: le righe
  tengono solo l'etichetta di provenienza (`*_source`).
- La voce PDL entra nel manifest **solo se** l'export contiene campi con
  provenienza PDL dichiarata (CC BY 4.0 richiede l'attribuzione quando il
  dato c'è; se non c'è, la voce non serve).
- Wikidata e GLEIF (CC0) sono **voci informative**: nessun obbligo, si
  dichiarano per trasparenza commerciale.
- I campi del manifest e dell'API **si aggiungono soltanto**:
  `third_party_attributions` non si rinominerà né si rimuoverà; nuove fonti
  = nuove voci nella lista.
- Versione del dataset PDL dichiarata nella voce (`dataset.file`,
  `dataset.size_bytes`, `dataset.downloaded_at`): aggiornarla a ogni
  re-download del dump (costante `aziende_pdl.DATASET`).
