#!/usr/bin/env python3
"""Banco di parita fra due export .jsonl.gz (di solito: quello della catena
e uno rifatto con gli interruttori velocita' attivi).

Cosa confronta, tutto sul CONTENUTO decompresso (mai sul compresso: pigz e
gzip producono byte diversi per lo stesso contenuto, ed e' voluto):

  1. campione --campione N (default 2000): le prime N righe devono essere
     byte-identiche; la prima differenza viene localizzata (riga, colonna di
     byte, contesto) e il banco esce 1.
  2. intero file a flusso: sha256 dei due stream decompressi, conteggio
     righe e byte. O(1) di RAM: un blocco alla volta.
  3. --per-id (per due export di due giri diversi, dove il DB e' cambiato
     nel frattempo): confronto per id — stesso insieme di id richiesto;
     le righe il cui contenuto differisce vengono risparse e confrontate a
     livello di campi: PARITÀ OK solo se tutte le differenze riguardano i
     campi volatili (--volatili, default updated_at,last_seen,
     applicants_count). Costo: ~1,5 GB di RAM per le mappe id->digest su
     6,5M righe.

Uso:
  python scripts/verifica_parita_export.py EXPORT_A.jsonl.gz EXPORT_B.jsonl.gz
  python scripts/verifica_parita_export.py A.jsonl.gz B.jsonl.gz --campione 10000

Esce 0 se pari, 1 se diversi, 2 su errore di lettura. Nessun DuckDB, nessun
database: gira su qualsiasi macchina con i due file.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from collections import Counter

_BLOCCO = 8 * 1024 * 1024


def _apri(percorso: str):
    return gzip.open(percorso, "rb")


def _sha256_stream(f) -> tuple[str, int, int]:
    digest = hashlib.sha256()
    righe = 0
    byte = 0
    while True:
        blocco = f.read(_BLOCCO)
        if not blocco:
            break
        digest.update(blocco)
        byte += len(blocco)
        righe += blocco.count(b"\n")
    return digest.hexdigest(), righe, byte


def _confronta_campione(percorso_a: str, percorso_b: str, n: int) -> str | None:
    """Prime N righe byte per byte. Torna None se identiche, altrimenti il
    messaggio di diagnostica della prima differenza."""
    with _apri(percorso_a) as fa, _apri(percorso_b) as fb:
        for riga in range(1, n + 1):
            a = fa.readline()
            b = fb.readline()
            if not a and not b:
                return None
            if a != b:
                colonna = next(
                    (i for i, (ca, cb) in enumerate(zip(a, b)) if ca != cb), min(len(a), len(b))
                )
                return (
                    f"riga {riga}: byte {colonna} diverso "
                    f"(len A={len(a)}, len B={len(b)})\n"
                    f"  A[{max(0, colonna - 50)}:{colonna + 50}]={a[max(0, colonna - 50) : colonna + 50]!r}\n"
                    f"  B[{max(0, colonna - 50)}:{colonna + 50}]={b[max(0, colonna - 50) : colonna + 50]!r}"
                )
    return None


def _mappa_id(percorso: str) -> dict:
    """id -> sha1 della riga decompressa, una passata a flusso."""
    import json as _json

    mappa = {}
    with _apri(percorso) as f:
        for linea in f:
            if not linea.strip():
                continue
            mappa[_json.loads(linea)["id"]] = hashlib.sha1(linea).digest()
    return mappa


def _diff_campi(percorso_a: str, percorso_b: str, ids: set, volatili: set) -> tuple[Counter, list]:
    """Seconda passata solo sugli id discordi: conta per campo quante righe
    differiscono e raccogli esempi di differenze NON volatili."""
    esempi = []
    conteggi = Counter()

    def righe(percorso):
        trovate = {}
        with _apri(percorso) as f:
            for linea in f:
                if not linea.strip():
                    continue
                riga = json.loads(linea)
                if riga["id"] in ids:
                    trovate[riga["id"]] = riga
        return trovate

    ra, rb = righe(percorso_a), righe(percorso_b)
    for id_ in sorted(ids):
        a, b = ra.get(id_), rb.get(id_)
        if a is None or b is None:
            esempi.append((id_, "mancante in A" if a is None else "mancante in B", "", ""))
            continue
        for campo in sorted(set(a) | set(b)):
            if a.get(campo) != b.get(campo):
                conteggi[campo] += 1
                if campo not in volatili:
                    esempi.append((id_, campo, repr(a.get(campo))[:80], repr(b.get(campo))[:80]))
    return conteggi, esempi


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("file_a", help="export di riferimento (catena attuale)")
    parser.add_argument("file_b", help="export da validare (interruttori attivi)")
    parser.add_argument(
        "--campione",
        type=int,
        default=2000,
        help="prime N righe confrontate byte per byte (default 2000)",
    )
    parser.add_argument(
        "--per-id",
        action="store_true",
        help="confronto per id con diff per campi (due giri, DB driftato): "
        "PARITÀ OK solo se le differenze sono solo in --volatili",
    )
    parser.add_argument(
        "--volatili",
        default="updated_at,last_seen,applicants_count",
        help="campi considerati volatili in --per-id (default: "
        "updated_at,last_seen,applicants_count)",
    )
    args = parser.parse_args(argv)

    if args.per_id:
        volatili = {c.strip() for c in args.volatili.split(",") if c.strip()}
        print("mappa id di A ...")
        mappa_a = _mappa_id(args.file_a)
        print("mappa id di B ...")
        mappa_b = _mappa_id(args.file_b)
        solo_a = set(mappa_a) - set(mappa_b)
        solo_b = set(mappa_b) - set(mappa_a)
        discordi = {i for i in mappa_a.keys() & mappa_b.keys() if mappa_a[i] != mappa_b[i]}
        print(
            f"A: {len(mappa_a):,} righe, B: {len(mappa_b):,} righe, "
            f"discordi: {len(discordi):,}, solo in A: {len(solo_a):,}, solo in B: {len(solo_b):,}"
        )
        if solo_a or solo_b:
            print(
                "INSIEME ID DIVERSO: drift di expirazioni tra i due giri — "
                "ispezione manuale, la parità NON e' pronunciabile"
            )
            return 2
        if not discordi:
            print("PARITÀ OK: id e contenuti identici")
            return 0
        conteggi, esempi = _diff_campi(args.file_a, args.file_b, discordi, volatili)
        print(
            f"campi diversi (su {len(discordi):,} righe): "
            + ", ".join(f"{c}={n:,}" for c, n in conteggi.most_common())
        )
        if esempi:
            print("DIFFERENZE NON VOLATILI (prime 5):")
            for id_, campo, va, vb in esempi[:5]:
                print(f"  {id_} {campo}: {va} != {vb}")
            print("PARITÀ FALLITA: differenze oltre i campi volatili")
            return 1
        print(
            f"PARITÀ OK: {len(discordi):,} righe diverse SOLO nei campi volatili {sorted(volatili)}"
        )
        return 0

    if args.campione > 0:
        diff = _confronta_campione(args.file_a, args.file_b, args.campione)
        if diff is not None:
            print(f"CAMPIONE: DIFFERENZA entro le prime {args.campione} righe:")
            print(diff)
            return 1
        print(f"campione: prime {args.campione} righe identiche byte per byte")

    with _apri(args.file_a) as fa:
        sha_a, righe_a, byte_a = _sha256_stream(fa)
    with _apri(args.file_b) as fb:
        sha_b, righe_b, byte_b = _sha256_stream(fb)

    print(f"A: {righe_a:,} righe, {byte_a:,} byte decompressi, sha256 {sha_a}")
    print(f"B: {righe_b:,} righe, {byte_b:,} byte decompressi, sha256 {sha_b}")
    if sha_a != sha_b or righe_a != righe_b:
        print("PARITÀ FALLITA: sha256 o conteggio righe diverso")
        return 1
    print("PARITÀ OK: contenuto decompresso identico (sha256 a flusso)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
