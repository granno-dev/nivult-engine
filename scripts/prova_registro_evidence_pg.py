"""Prova reale su Postgres usa-e-getta: scrivi_scheda salva la prova in
aziende_registro.evidence senza perdere le chiavi esistenti.

DSN da NIVULT_PROVA_DSN; rifiuta di partire se il database non finisce in _test.
Lo schema e' la definizione VERA di aziende_registro (migrations/0117, riga 1468,
+ 0124 per evidence); ats_companies e' ridotta alla sola chiave referenziata.
Uso: NIVULT_PROVA_DSN=<dsn del database di prova, nome che finisce in _test> \
     PYTHONPATH=src python scripts/prova_registro_evidence_pg.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import uuid
from pathlib import Path

import psycopg

from nivult.ats.registri_imprese import scrivi_scheda

RADICE = Path(__file__).resolve().parent.parent
DDL_FK = "CREATE TABLE IF NOT EXISTS ats_companies (id UUID PRIMARY KEY DEFAULT gen_random_uuid());"


def ddl_vero() -> str:
    """CREATE TABLE aziende_registro estratta da 0117 + ALTER della 0124."""
    t = (RADICE / "migrations/0117_ats_runtime_consolidation.sql").read_text()
    m = re.search(r"CREATE TABLE IF NOT EXISTS aziende_registro \(.*?\n\);", t, re.DOTALL)
    assert m, "CREATE TABLE aziende_registro non trovata"
    alter = re.search(r"ALTER TABLE aziende_registro ADD COLUMN IF NOT EXISTS evidence JSONB;",
                      (RADICE / "migrations/0124_aziende_registro_evidence.sql").read_text())
    assert alter
    return m.group(0) + "\n" + alter.group(0)


SCHEDA = {"registro_id": "12345678", "legal_name": "Prova", "city": "Londra", "country": "GB"}
esiti: list[tuple[str, bool, str]] = []


def verifica(nome, ok, letto):
    esiti.append((nome, bool(ok), str(letto)[:200]))
    print(("PASSATO " if ok else "FALLITO ") + nome + " | letto=" + str(letto)[:200])


def main() -> int:
    dsn = os.environ.get("NIVULT_PROVA_DSN")
    if not dsn:
        print("manca NIVULT_PROVA_DSN"); return 2
    scrittore = psycopg.connect(dsn)
    nome_db = scrittore.execute("select current_database()").fetchone()[0]
    if not nome_db.endswith("_test"):
        print(f"rifiuto: il database non finisce in _test ({nome_db})"); return 2
    lettore = psycopg.connect(dsn, autocommit=True)  # seconda connessione
    print("versione:", lettore.execute("show server_version").fetchone()[0])
    scrittore.execute("DROP TABLE IF EXISTS aziende_registro")
    scrittore.execute(DDL_FK)
    scrittore.execute(ddl_vero())
    scrittore.commit()

    def nuova(evidence_iniziale="NULL"):
        cid = uuid.uuid4()
        scrittore.execute("INSERT INTO ats_companies (id) VALUES (%s)", (cid,))
        scrittore.commit()
        return cid

    def semina(cid, fonte, ev):
        scrittore.execute("INSERT INTO aziende_registro (company_id, fonte, registro_id, city, evidence) "
                          "VALUES (%s,%s,'12345678','Londra',%s::jsonb)",
                          (cid, fonte, json.dumps(ev) if ev is not None else None))
        scrittore.commit()

    def scrivi(cid, fonte, ev, **kw):
        scrivi_scheda(scrittore, cid, fonte, dict(SCHEDA), evidence=ev, **kw)
        scrittore.commit()

    def leggi(cid, fonte):
        return lettore.execute("select evidence from aziende_registro where company_id=%s and fonte=%s",
                               (cid, fonte)).fetchone()[0]

    # 1
    c = nuova(); p = {"prova_ukfr": {"esito": "ok", "n": 3}}
    scrivi(c, "ch", p); l = leggi(c, "ch")
    verifica("1 riga nuova salvata identica", l == p, l)
    # 2
    c = nuova(); semina(c, "gleif", {"merge": "gleif:bulk", "gleif_disaccordi": [{"campo": "city", "v": "X"}]})
    scrivi(c, "gleif", {"prova_ukfr": {"esito": "ok"}}); l = leggi(c, "gleif")
    n = lettore.execute("select count(*) from aziende_registro where company_id=%s and evidence->>'merge'='gleif:bulk'", (c,)).fetchone()[0]
    verifica("2 merge e disaccordi conservati, prova aggiunta",
             l == {"merge": "gleif:bulk", "gleif_disaccordi": [{"campo": "city", "v": "X"}], "prova_ukfr": {"esito": "ok"}}, l)
    verifica("2b query evidence->>'merge' trova ancora la riga", n == 1, n)
    # 3
    c = nuova(); piena = {"merge": "gleif:bulk", "a": [1, 2]}; semina(c, "ch", piena)
    scrivi(c, "ch", None); l = leggi(c, "ch")
    verifica("3 evidence None lascia invariata", l == piena, l)
    # 4
    c = nuova(); semina(c, "ch", None)
    scrivi(c, "ch", None)
    r = lettore.execute("select evidence is null, evidence::text from aziende_registro where company_id=%s", (c,)).fetchone()
    verifica("4a NULL + None resta NULL", r[0] is True, r)
    scrivi(c, "ch", {"prova_ukfr": {"k": 1}}); l = leggi(c, "ch")
    verifica("4b NULL + prova -> solo prova", l == {"prova_ukfr": {"k": 1}}, l)
    # 5
    c = nuova(); semina(c, "ch", {"prova_ukfr": {"v": "vecchia"}, "altro": 7})
    scrivi(c, "ch", {"prova_ukfr": {"v": "nuova"}}); l = leggi(c, "ch")
    verifica("5 sostituita la sola chiave", l == {"prova_ukfr": {"v": "nuova"}, "altro": 7}, l)
    # 6
    c = nuova(); p = {"prova_ukfr": {"nome": "Société d'Études Ünïcode 日本 \"q\" \\ ' ;--"}}
    scrivi(c, "ch", p); l = leggi(c, "ch")
    verifica("6 non ASCII e apostrofi integri", l == p, l)
    # 7
    c = nuova(); semina(c, "ch", {"merge": "gleif:bulk"})
    try:
        scrivi_scheda(scrittore, c, "ch", dict(SCHEDA)); scrittore.commit(); err = None
    except Exception as e:  # noqa: BLE001
        scrittore.rollback(); err = repr(e)
    l = leggi(c, "ch")
    verifica("7 firma vecchia: nessun errore, evidence intatta", err is None and l == {"merge": "gleif:bulk"}, (err, l))

    ko = [e for e in esiti if not e[1]]
    print(f"TOTALE {len(esiti) - len(ko)}/{len(esiti)} passati")
    scrittore.execute("DROP TABLE aziende_registro"); scrittore.execute("DROP TABLE ats_companies"); scrittore.commit()
    return 1 if ko else 0


if __name__ == "__main__":
    sys.exit(main())
