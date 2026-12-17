"""Perdite di regione/citta' della riparazione paesi, offline su righe estratte
(estrai_righe_paesi4.py). Confronta conserva_coerenti False/True.
Uso: analisi_paesi4_perdite.py RIGHE.jsonl.gz OUT_CSV200 [OUT_JSON]"""
import csv
import gzip
import importlib.util
import json
import os
import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
spec = importlib.util.spec_from_file_location(
    "rps", os.path.join(os.path.dirname(__file__), "migrazioni", "2026-12-14", "ripara_paese_stati.py"))
rps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rps)
from nivult.ats.geonames import _PAROLE_NO_STATO, _chiave, resolver_globale

CAMPIONE7_PERDITE = {
    "0b9c296c-1ba7-44d6-9c61-724a5b5c4ec9", "244c3140-5ec0-40ae-bd26-eba27ebcbe66",
    "375a0e51-24e2-40d4-b327-55c8f8ca1bcd", "6937d62c-1e89-4dd3-8ab5-b3f5e2f7b660",
    "7175413d-cb8b-4bf0-8ac4-cb4cce56911b", "957564a0-0a98-4cde-a4b0-865845a94f47",
    "bfbc6a15-be98-4056-a0ad-228e7d06abb7", "ebc2cd79-d517-4978-86cd-b51533cd2b12",
    "ee812026-9ab4-4327-9396-3660a4a2da79", "f00794d8-0af5-43f5-adad-d7a973d477db",
}


def motivo(resolver, paese, valore, campo):
    g = valore.strip()
    k = _chiave(g)
    if not k or k in rps._VALORI_GEO_NON_VALIDI or k in _PAROLE_NO_STATO:
        return "spazzatura: segnaposto"
    if rps._sembra_indirizzo(g):
        return "spazzatura: indirizzo/edificio"
    if len(g) > 60:
        return "spazzatura: troppo lungo"
    return f"incoerente col paese nuovo {paese}"


def main(righe, out_csv, out_json=None):
    resolver = resolver_globale()
    ver = resolver.version
    c = Counter()
    persi = []
    cinque = []
    for line in gzip.open(righe, "rt", encoding="utf-8"):  # noqa: SIM115
        r = rps._riga_da_tuple(tuple(json.loads(line).get(k) for k in (
            "id", "platform_id", "slug", "location", "city", "country", "geoname_id",
            "geo_status", "geo_snapshot_version", "remote_scope", "dq_version",
            "dq_normalized_at", "content_updated_at", "raw", "profiled_at", "tec_v1_at",
            "detail_job_id", "state", "postal_code", "latitude", "longitude", "geo_da")))
        r["id"] = str(r["id"])
        e0 = rps.valuta_fascia_a(dict(r), ver, conserva_coerenti=False)
        e1 = rps.valuta_fascia_a(dict(r), ver, conserva_coerenti=True)
        if e0 is None or e1 is None:
            c["non_fascia_a"] += 1
            continue
        c["righe"] += 1
        for nome, e in (("prima", e0), ("dopo", e1)):
            if e["prev_state"] is not None and e["new_state"] is None:
                c[f"regioni_svuotate_{nome}"] += 1
            if e["prev_city"] is not None and e["new_city"] is None:
                c[f"citta_svuotate_{nome}"] += 1
            if e["prev_state"] is not None and e["new_state"] != e["prev_state"] and e["new_state"] is not None:
                c[f"regioni_cambiate_{nome}"] += 1
        if e1["prev_state"] is not None and e1["new_state"] is None:
            persi.append((r["id"], "regione", e1["prev_state"], e1["new_country"], e1["prev_country"],
                          motivo(resolver, e1["new_country"], e1["prev_state"], "state"), r.get("location")))
        if e1["prev_city"] is not None and e1["new_city"] is None:
            persi.append((r["id"], "citta", e1["prev_city"], e1["new_country"], e1["prev_country"],
                          motivo(resolver, e1["new_country"], e1["prev_city"], "city"), r.get("location")))
        if r["id"] in CAMPIONE7_PERDITE:
            cinque.append({"id": r["id"], "location": r.get("location"), "prev": [e1["prev_country"], e1["prev_state"], e1["prev_city"]],
                           "new_prima": [e0["new_country"], e0["new_state"], e0["new_city"]],
                           "new_dopo": [e1["new_country"], e1["new_state"], e1["new_city"]]})
    mot = Counter(p[1] + " | " + p[5].split(" ")[0] for p in persi)
    top = {}
    for gruppo in ("spazzatura", "incoerente"):
        cc = Counter((p[1], p[2], p[3]) for p in persi if p[5].startswith(gruppo))
        top[gruppo] = [[list(k), v] for k, v in cc.most_common(40)]
    random.Random(20261217).shuffle(persi)
    with open(out_csv, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["job_id", "campo", "valore_perso", "paese_nuovo", "paese_prima", "motivo", "location"])
        w.writerows(persi[:200])
    out = {"conteggi": dict(c), "residuo_per_motivo": dict(mot), "campione7": cinque, "top_residui": top}
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    if out_json:
        Path(out_json).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main(*sys.argv[1:])
