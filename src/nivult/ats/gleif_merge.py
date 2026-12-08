"""Merge GLEIF -> Golden Record: export dei match accettati e applicazione.

Fase A del blocco GLEIF (08/12/2026). `--esporta-accettati` scrive lo
snapshot JSONL dei soli match T1/T2/T4 con status 'accettato' (decisione del
capocantiere: T3/T5/T6, conflitti N:1 e T0 incoerenti restano fuori).
`--applica` e' DRY-RUN di default e scrive solo con `--conferma` piu'
`--backup-file` esistente e non vuoto. `--annulla` e' il rollback chirurgico
(dry-run di default, stesse guardie di --applica).

Regole della fase B (decisioni del capocantiere, 08/12/2026):

1. GLEIF riempie, non sovrascrive, sede e fondazione: nella scheda
   `aziende_registro` paese/citta'/fondazione si scrivono solo se il Golden
   ha il campo NULL o gia' lo stesso valore (confronto normalizzato,
   case-insensitive; per la data: stesso giorno). Sul disaccordo il campo
   resta NULL e il valore GLEIF si registra in
   `evidence->'gleif_disaccordi'`: consultabile, ma non vince la
   survivorship (gleif e' primo per hq_* e legal_name). Idempotente: al
   secondo giro il valore scritto da GLEIF risulta 'confermato' e la scheda
   non cambia.
2. `region` non si scrive MAI (GLEIF usa ISO-3166-2, la colonna hq_region
   dei Golden usa nomi estesi: formati incoerenti).
3. legal_name, LEI (registro_id), forma giuridica (ELF): GLEIF vince
   sempre — e' l'autorita' di registro.
4. Stretta su T4: i match T4 con n_lei >= 5 (nome con troppi omonimi nel
   paese, es. «Innova» a Roma con 15 LEI) sono esclusi dal set export e
   guardati anche in piano_match (export vecchi).
5. Le guardie di fase A (canonical non-dominio, LEI in bilanci, LEI diverso
   sul Golden, conflitti dominio/LEI, ...) restano invariate.
6. Mai T3/T5/T6/conflitti.

Il canale durevole NON e' una scrittura diretta su companies_golden ne' su
company_claims: il build notturno (company_shadow -> company_outcore)
rigenera i claim dalle tabelle sorgente e una riga inserita a mano in
company_claims verrebbe ignorata dal build (mai revocata, ma inerte). Il
canale e' quello gia' esistente, lo stesso di nivult.ats.gleif +
nivult.ats.bilanci:

1. una riga `aziende_registro` con fonte='gleif' per il tenant scelto del
   Golden (scheda: sede HQ con fallback legale, forma ELF, indirizzo e
   fondazione secondo la regola 1, regione mai, website NULL per non
   toccare primary_domain, evidence con marcatore 'gleif:bulk');
2. il LEI sul soggetto (`ats_companies.lei` o `company_domains.lei`, solo
   se NULL, lei_source='gleif:bulk'): senza di esso il soggetto
   `registry:gleif:<cc>:<lei>` creato dalla scheda formerebbe un componente
   NUOVO (golden nuovo) invece di unirsi a quello esistente.

Il build notturno poi attacca i claim `lei:<LEI>` al Golden perche' la
chiave entra nelle entity_keys dell'entita' risolta, e la survivorship
esistente (gleif primo per legal_name/hq_*/lei) decide i valori. Il merge
non cambia golden_id/canonical_key se il Golden ha canonical_key di dominio
(o gia' `lei:<LEI>`): per questo i match con canonical_key registry:/tenant:
vengono saltati, insieme a quelli con LEI gia' presente su un altro Golden
(o su righe che oggi non sono in nessun Golden), con LEI diverso sul Golden,
con il LEI in bilanci quando la riga ESEF non e' gia' nel build (i suoi
claim, headcount in testa, si attaccherebbero al Golden) o quando il Golden
ha gia' un LEI diverso, e con il dominio del soggetto in conflitto LEI (il
dominio diventerebbe 'holding' e la canonical_key cambierebbe).

`--annulla` (rollback chirurgico): cancella le schede inserite dal merge
(fonte='gleif' AND evidence->>'merge'='gleif:bulk' — il marcatore distingue
le schede del merge da quelle del modulo API nivult.ats.gleif, che hanno
evidence NULL) e azzera lei/lei_source dove lei_source='gleif:bulk'
(marcatore usato solo da questo merge; bilanci usa 'esef:*'). NON tocca le
tabelle del build: companies_golden/company_claims/company_entity_members/
company_domain_policies si rigenerano da sole al build notturno successivo,
una volta tolte le sorgenti. Per il ripristino totale c'e' il pg_dump del
paracadute (ROLLBACK.md nella directory di backup).
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psycopg

from nivult.ats.company_resolution import normalize_lei

log = logging.getLogger("nivult.ats.gleif_merge")

EXPORT_NOME = "export-accettati.jsonl"
TIER_AMMESSI = ("T1", "T2", "T4")
LEI_SOURCE = "gleif:bulk"
# decisione 4: T4 con n_lei >= soglia = nome generico con troppi omonimi
T4_N_LEI_MAX = 5
CAMPI_SCHEDA = ("legal_name", "registro_id", "legal_form_code", "legal_form",
                "street", "postal_code", "city", "region", "country",
                "founded", "website", "categoria", "status", "evidence")

_SQL_EXPORT = """
SELECT c.golden_id, c.lei, c.tier, c.confidence, c.evidence,
       g.canonical_key, g.trade_name, g.legal_name, g.primary_domain,
       g.hq_country, g.hq_region, g.hq_city, g.lei, g.registry_country,
       g.registry_id, g.founded_date,
       e.legal_name, e.legal_addr1, e.legal_city, e.legal_region,
       e.legal_country, e.legal_postal,
       e.hq_addr1, e.hq_city, e.hq_region, e.hq_country, e.hq_postal,
       e.jurisdiction, e.entity_category, e.elf_code, e.entity_status,
       e.creation_date, e.reg_authority_id, e.reg_entity_id, e.registration_status
  FROM gleif_match_candidates c
  JOIN golden_snapshot g ON g.golden_id = c.golden_id
  JOIN gleif_entities e ON e.lei = c.lei
 WHERE c.status = 'accettato' AND c.tier IN ('T1', 'T2', 'T4')
 ORDER BY c.golden_id
"""


def _leggi_meta(workdir: Path, nome: str, default=None):
    percorso = workdir / "meta" / nome
    if not percorso.exists():
        return default
    testo = percorso.read_text().strip()
    return json.loads(testo) if nome.endswith(".json") else testo


def righe_export(con, provenienza: Mapping[str, Any] | None = None) -> list[dict]:
    """I match accettati (T1/T2/T4) con valori Golden, payload GLEIF ed
    evidenza. Solo lettura dalla connessione DuckDB del workdir."""
    provenienza = dict(provenienza or {})
    righe = []
    for r in con.execute(_SQL_EXPORT).fetchall():
        (golden_id, lei, tier, confidence, evidence,
         canonical_key, trade_name, g_legal, primary_domain,
         g_country, g_region, g_city, g_lei, g_reg_country, g_reg_id, g_founded,
         e_legal, l_addr1, l_city, l_region, l_country, l_postal,
         h_addr1, h_city, h_region, h_country, h_postal,
         jurisdiction, categoria, elf, e_status, creation,
         reg_auth, reg_id, reg_status) = r
        righe.append({
            "golden_id": golden_id, "lei": lei, "tier": tier,
            "confidence": confidence,
            "evidence": json.loads(evidence) if evidence else {},
            "golden": {
                "canonical_key": canonical_key, "trade_name": trade_name,
                "legal_name": g_legal, "primary_domain": primary_domain,
                "hq_country": g_country, "hq_region": g_region, "hq_city": g_city,
                "lei": g_lei, "registry_country": g_reg_country,
                "registry_id": g_reg_id, "founded_date": g_founded,
            },
            "gleif": {
                "legal_name": e_legal, "elf_code": elf, "entity_category": categoria,
                "entity_status": e_status, "registration_status": reg_status,
                "jurisdiction": jurisdiction, "reg_authority_id": reg_auth,
                "reg_entity_id": reg_id, "creation_date": creation,
                "hq": {"street": h_addr1, "city": h_city, "region": h_region,
                       "postal_code": h_postal, "country": h_country},
                "legal": {"street": l_addr1, "city": l_city, "region": l_region,
                          "postal_code": l_postal, "country": l_country},
            },
            "provenienza": provenienza,
        })
    return righe


def t4_n_lei_alto(match: Mapping[str, Any]) -> bool:
    """Decisione 4: un T4 con n_lei >= T4_N_LEI_MAX e' un nome generico con
    troppi omonimi nel paese (es. «Innova» a Roma con 15 LEI): fuori dal set.
    Vale sull'export (esporta_accettati) e come guardia in piano_match."""
    if match.get("tier") != "T4":
        return False
    try:
        return int((match.get("evidence") or {}).get("n_lei") or 0) >= T4_N_LEI_MAX
    except (TypeError, ValueError):
        return False


def esporta_accettati(workdir: Path) -> dict:
    """Scrive export-accettati.jsonl + meta nel workdir. Nessuna scrittura
    fuori dal workdir: il DuckDB e' aperto in sola lettura."""
    import duckdb  # import locale: il modulo resta importabile senza duckdb

    download = _leggi_meta(workdir, "download-meta.json", {}) or {}
    provenienza = {
        "publish_date": download.get("publish_date"),
        "url": download.get("url"),
        "sha256": (_leggi_meta(workdir, "sha256.txt", "") or "").split()[0] or None,
        "esportato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    con = duckdb.connect(str(workdir / "gleif.duckdb"), read_only=True)
    try:
        righe = righe_export(con, provenienza)
    finally:
        con.close()
    esclusi_t4 = sum(1 for r in righe if t4_n_lei_alto(r))
    righe = [r for r in righe if not t4_n_lei_alto(r)]
    distinte = {(r["golden_id"], r["lei"]) for r in righe}
    if len(distinte) != len(righe):
        raise RuntimeError(f"export non 1:1: {len(righe)} righe, {len(distinte)} coppie")
    per_tier = {}
    for r in righe:
        per_tier[r["tier"]] = per_tier.get(r["tier"], 0) + 1
    percorso = workdir / EXPORT_NOME
    with percorso.open("w", encoding="utf-8") as f:
        for r in righe:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    meta = {"righe": len(righe), "per_tier": per_tier,
            "esclusi_t4_n_lei": esclusi_t4, "file": EXPORT_NOME,
            "provenienza": provenienza}
    (workdir / "export-accettati.meta.json").write_text(
        json.dumps(meta, indent=1, ensure_ascii=False))
    log.info("export accettati: %s (esclusi T4 n_lei>=%d: %d)",
             per_tier, T4_N_LEI_MAX, esclusi_t4)
    return meta


def carica_export(percorso: Path) -> list[dict]:
    with percorso.open(encoding="utf-8") as f:
        return [json.loads(riga) for riga in f if riga.strip()]


def _blocco_sede(gleif: Mapping[str, Any]) -> tuple[Mapping[str, Any], str]:
    """Il blocco indirizzo della scheda: quello operativo (HQ) se presente,
    altrimenti il legale — la stessa convenzione di nivult.ats.gleif
    (`headquartersAddress or legalAddress`). Un blocco solo, mai misto:
    citta' di uno e paese dell'altro darebbero un indirizzo che non esiste."""
    hq, legal = gleif.get("hq") or {}, gleif.get("legal") or {}
    campi = ("street", "city", "region", "country", "postal_code")
    if any(hq.get(k) for k in campi):
        return hq, "hq"
    return legal, "legale"


def indirizzo_scheda(gleif: Mapping[str, Any]) -> dict:
    """Sede per la scheda: blocco HQ se presente, altrimenti legale. Il
    paese ripiega sulla giurisdizione."""
    addr, _ = _blocco_sede(gleif)
    return {"street": addr.get("street"), "city": addr.get("city"),
            "region": addr.get("region"), "postal_code": addr.get("postal_code"),
            "country": addr.get("country") or gleif.get("jurisdiction")}


def _norm_paese(valore: Any) -> str | None:
    if valore is None:
        return None
    return str(valore).strip().upper() or None


def _norm_citta(valore: Any) -> str | None:
    # stessa forma di gleif_bulk.norm_citta, ridefinita qui per non
    # trascinare duckdb/httpx in un modulo che deve restare leggero
    if valore is None:
        return None
    testo = re.sub(r"[^a-z0-9]+", " ", str(valore).casefold()).strip()
    return testo or None


def _norm_giorno(valore: Any) -> str | None:
    if valore is None:
        return None
    return str(valore)[:10] or None


def _riempi_o_ometti(golden_val: Any, gleif_val: Any, norm) -> tuple[Any, str]:
    """Decisione 1: GLEIF riempie, non sovrascrive. Ritorna (valore, esito)
    con esito in riempito / confermato / omesso_disaccordo / assente_in_gleif.
    'confermato' riscrive lo stesso valore: innocuo al primo giro, ed e' cio'
    che rende il secondo giro identico al primo (idempotenza)."""
    g, e = norm(golden_val), norm(gleif_val)
    if e is None:
        return None, "assente_in_gleif"
    if g is None:
        return gleif_val, "riempito"
    if g == e:
        return gleif_val, "confermato"
    return None, "omesso_disaccordo"


def scheda_da_gleif(gleif: Mapping[str, Any], lei: str, *,
                    golden: Mapping[str, Any], elf_nome: str | None = None,
                    ) -> tuple[dict, dict]:
    """La riga aziende_registro (fonte='gleif') per il match + la disposizione
    per campo (per il report). `golden` porta hq_country/hq_city/founded_date
    LIVE. Regole: anagrafica di registro (legal_name, registro_id=LEI, forma
    ELF) sempre da GLEIF; paese/citta'/fondazione fill-only con disaccordo in
    evidence.gleif_disaccordi; regione mai; website sempre NULL. Via municipio
    e CAP seguono il blocco sede: si scrivono solo se almeno uno fra paese e
    citta' si scrive, cosi' la scheda non mescola mai due indirizzi."""
    addr, sede = _blocco_sede(gleif)
    creation = (gleif.get("creation_date") or "")[:10] or None
    country_gleif = addr.get("country") or gleif.get("jurisdiction")
    disaccordi: dict[str, dict] = {}
    campi: dict[str, str] = {}
    valori: dict[str, Any] = {}
    for campo, g_val, e_val, norm in (
            ("hq_country", golden.get("hq_country"), country_gleif, _norm_paese),
            ("hq_city", golden.get("hq_city"), addr.get("city"), _norm_citta),
            ("founded_date", golden.get("founded_date"), creation, _norm_giorno)):
        valori[campo], campi[campo] = _riempi_o_ometti(g_val, e_val, norm)
        if campi[campo] == "omesso_disaccordo":
            disaccordi[campo] = {"golden": g_val, "gleif": e_val}
    campi["hq_region"] = ("omesso_regione" if addr.get("region")
                          else "assente_in_gleif")
    indirizzo_scritto = valori["hq_country"] is not None or valori["hq_city"] is not None
    evidence: dict[str, Any] = {"merge": LEI_SOURCE, "sede": sede}
    if disaccordi:
        evidence["gleif_disaccordi"] = disaccordi
    scheda = {
        "legal_name": gleif.get("legal_name"),
        "registro_id": lei,
        "legal_form_code": gleif.get("elf_code"),
        "legal_form": elf_nome,
        "street": addr.get("street") if indirizzo_scritto else None,
        "postal_code": addr.get("postal_code") if indirizzo_scritto else None,
        "city": valori["hq_city"],
        "region": None,
        "country": valori["hq_country"],
        "founded": valori["founded_date"],
        "website": None,
        "categoria": gleif.get("entity_category"),
        "status": (gleif.get("entity_status") or "").lower() or None,
        "evidence": evidence,
    }
    return scheda, campi


def piano_match(match: Mapping[str, Any], stato: Mapping[str, Any]) -> dict:
    """Decisione pura per un match: cosa scrivere, o perche' saltare.
    `stato` porta lo stato LIVE del Golden (canonical_key, lei, hq_country,
    hq_city, founded_date) e dei suoi membri (vedi applica). Nessuna IO:
    il banco lo prova senza DB."""
    lei = match["lei"]
    if t4_n_lei_alto(match):
        return {"esito": "salta", "motivo": "t4_n_lei_alto"}
    golden_lei = stato.get("golden_lei")
    if golden_lei and golden_lei != lei:
        return {"esito": "salta", "motivo": "lei_diverso_sul_golden"}
    canonical = stato.get("canonical_key") or ""
    if canonical != f"lei:{lei}" and not canonical.startswith("domain:"):
        # aggiungere il LEI cambierebbe canonical_key -> golden_id nuovo
        return {"esito": "salta", "motivo": "canonical_non_domain"}
    if stato.get("altri_golden_con_lei"):
        return {"esito": "salta", "motivo": "lei_su_altro_golden"}
    if stato.get("altri_senza_golden"):
        # il LEI compare su righe che oggi non sono in nessun Golden: dopo la
        # nostra scrittura entrerebbero nel build e si unirebbero a questo
        return {"esito": "salta", "motivo": "lei_altrove_non_risolta"}
    if stato.get("lei_in_bilanci") and (golden_lei != lei or stato.get("bilanci_da_fuori")):
        # la riga ESEF entrerebbe (o gia' entra) nel build e i suoi claim
        # (headcount!) si attaccherebbero al Golden: fuori policy
        return {"esito": "salta", "motivo": "lei_in_bilanci"}
    conflitti = stato.get("domini_conflitto") or set()
    schede = stato.get("schede_esistenti") or set()
    tenant = None
    visti_sporchi = False

    def _ordine(t):
        # chi ha gia' il LEI vince (idempotenza), poi chi e' libero;
        # mai un tenant con un LEI diverso
        rank = 0 if t.get("lei") == lei else 1 if t.get("lei") is None else 2
        return (rank, t["id"])

    for t in sorted(stato.get("tenants") or [], key=_ordine):
        if t.get("lei") not in (None, lei):
            visti_sporchi = True
            continue
        domini = {d for d in (t.get("site_domain"), t.get("logo_domain")) if d}
        if t.get("lei") != lei and domini & conflitti:
            visti_sporchi = True
            continue
        tenant = t
        break
    if tenant is not None:
        scheda = None
        campi = None
        if tenant["id"] not in schede:
            scheda, campi = scheda_da_gleif(match["gleif"], lei, golden=stato,
                                            elf_nome=stato.get("elf_nome"))
        set_lei = ("ats", tenant["id"]) if tenant.get("lei") != lei else None
        if scheda is None and set_lei is None:
            return {"esito": "invariato", "via": "tenant", "tenant_id": tenant["id"]}
        return {"esito": "applica", "via": "tenant", "tenant_id": tenant["id"],
                "set_lei": set_lei, "scheda": scheda, "campi": campi}
    for d in sorted(stato.get("domini_membri") or [], key=lambda d: d["domain"]):
        if d.get("lei") not in (None, lei):
            continue
        if d.get("lei") != lei and d["domain"] in conflitti:
            visti_sporchi = True
            continue
        if d.get("lei") == lei:
            return {"esito": "invariato", "via": "dominio", "dominio": d["domain"]}
        # senza tenant ATS la riga aziende_registro non si puo' scrivere
        # (FK): il Golden riceve solo il LEI, niente claims GLEIF
        return {"esito": "applica", "via": "dominio", "dominio": d["domain"],
                "set_lei": ("dominio", d["domain"]), "scheda": None}
    return {"esito": "salta",
            "motivo": "conflitto_dominio_lei" if visti_sporchi else "nessun_membro_pulito"}


def verifica_backup(backup_file: str | None) -> Path:
    """Il merge si rifiuta di scrivere senza un backup dichiarato: il file
    deve esistere ed essere non vuoto."""
    if not backup_file:
        raise SystemExit("--conferma richiede --backup-file: nessun backup dichiarato")
    percorso = Path(backup_file)
    if not percorso.is_file() or percorso.stat().st_size == 0:
        raise SystemExit(f"backup assente o vuoto: {percorso}")
    return percorso


def _preload(cur, gids: list[uuid.UUID], leis: list[str]) -> dict:
    """Tutte le letture per i piani, una volta sola. Solo SELECT."""
    stato: dict[str, Any] = {}
    cur.execute("SELECT golden_id::text, canonical_key, lei, founded_date::text, "
                "hq_country, hq_city FROM companies_golden "
                "WHERE golden_id = ANY(%s::uuid[])", (gids,))
    stato["golden"] = {g: {"canonical_key": ck, "lei": l, "founded_date": f,
                           "hq_country": c, "hq_city": ct}
                       for g, ck, l, f, c, ct in cur.fetchall()}
    cur.execute("""
        SELECT m.golden_id::text, a.id::text, a.lei, a.site_domain, a.logo_domain
          FROM company_entity_members m JOIN ats_companies a ON a.id = m.ats_company_id
         WHERE m.golden_id = ANY(%s::uuid[]) AND m.link_status = 'active'""", (gids,))
    tenants: dict[str, list] = {}
    for g, cid, lei, sd, ld in cur.fetchall():
        tenants.setdefault(g, []).append(
            {"id": cid, "lei": lei, "site_domain": sd, "logo_domain": ld})
    cur.execute("""
        SELECT m.golden_id::text, d.domain, d.lei
          FROM company_entity_members m JOIN company_domains d ON d.id = m.domain_id
         WHERE m.golden_id = ANY(%s::uuid[]) AND m.link_status = 'active'""", (gids,))
    domini: dict[str, list] = {}
    for g, dom, lei in cur.fetchall():
        domini.setdefault(g, []).append({"domain": dom, "lei": lei})
    ids_ats = sorted({t["id"] for v in tenants.values() for t in v})
    cur.execute("SELECT company_id::text FROM aziende_registro "
                "WHERE fonte = 'gleif' AND company_id = ANY(%s::uuid[])",
                (ids_ats or [uuid.UUID(int=0)],))
    schede = {r[0] for r in cur.fetchall()}
    # LEI gia' presenti: su chi, e di quale Golden e' membro
    cur.execute("SELECT id::text, lei FROM ats_companies WHERE lei = ANY(%s)", (leis,))
    lei_ats = cur.fetchall()
    cur.execute("SELECT id::text, lei FROM company_domains WHERE lei = ANY(%s)", (leis,))
    lei_dom = cur.fetchall()
    cur.execute("SELECT company_id::text, registro_id FROM aziende_registro "
                "WHERE fonte = 'gleif' AND registro_id = ANY(%s)", (leis,))
    lei_reg = cur.fetchall()
    cur.execute("SELECT DISTINCT lei FROM bilanci WHERE lei = ANY(%s)", (leis,))
    in_bilanci = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT lei, dominio FROM bilanci WHERE lei = ANY(%s)", (leis,))
    bilanci_righe = cur.fetchall()
    cur.execute("SELECT DISTINCT lei FROM ats_companies WHERE lei = ANY(%s)", (leis,))
    lei_su_ats = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT site_domain FROM ats_companies WHERE site_domain IS NOT NULL "
                "UNION SELECT logo_domain FROM ats_companies WHERE logo_domain IS NOT NULL")
    domini_ats = {r[0] for r in cur.fetchall()}
    ids_d = sorted({r[0] for r in lei_dom})
    ids_a = sorted({r[0] for r in lei_ats} | {r[0] for r in lei_reg})
    vuoto = [uuid.UUID(int=0)]
    cur.execute("SELECT ats_company_id::text, golden_id::text FROM company_entity_members "
                "WHERE ats_company_id = ANY(%s::uuid[])", (ids_a or vuoto,))
    golden_di_ats = dict(cur.fetchall())
    cur.execute("SELECT domain_id::text, golden_id::text FROM company_entity_members "
                "WHERE domain_id = ANY(%s::uuid[])", (ids_d or vuoto,))
    golden_di_dom = dict(cur.fetchall())
    altri: dict[str, set] = {}
    senza_golden: set[str] = set()
    for cid, lei in lei_ats:
        g = golden_di_ats.get(cid)
        if g:
            altri.setdefault(lei, set()).add(g)
        else:
            senza_golden.add(lei)
    for cid, lei in lei_reg:
        g = golden_di_ats.get(cid)
        if g:
            altri.setdefault(lei, set()).add(g)
        else:
            senza_golden.add(lei)
    for did, lei in lei_dom:
        g = golden_di_dom.get(did)
        if g:
            altri.setdefault(lei, set()).add(g)
        else:
            senza_golden.add(lei)
    # domini con piu' di un LEI fra le fonti lette dal build: scrivere un
    # LEI nuovo li farebbe diventare 'holding' e cambierebbe canonical_key
    domini_candidati = sorted(
        {d for v in tenants.values() for t in v
         for d in (t["site_domain"], t["logo_domain"]) if d}
        | {d["domain"] for v in domini.values() for d in v})
    conflitti: dict[str, set] = {}
    if domini_candidati:
        cur.execute("""
            SELECT raw_domain, raw_lei FROM (
              SELECT site_domain AS raw_domain, lei AS raw_lei FROM ats_companies
               WHERE site_domain = ANY(%s) AND lei IS NOT NULL
              UNION ALL SELECT logo_domain, lei FROM ats_companies
               WHERE logo_domain = ANY(%s) AND lei IS NOT NULL
              UNION ALL SELECT domain, lei FROM company_domains
               WHERE domain = ANY(%s) AND lei IS NOT NULL
              UNION ALL SELECT website, registro_id FROM aziende_registro
               WHERE website = ANY(%s) AND registro_id IS NOT NULL
              UNION ALL SELECT dominio, lei FROM bilanci
               WHERE dominio = ANY(%s) AND lei IS NOT NULL
            ) s""", (domini_candidati,) * 5)
        for dom, raw in cur.fetchall():
            ln = normalize_lei(raw)
            if ln:
                conflitti.setdefault(dom, set()).add(ln)
    cur.execute("SELECT codice, nome FROM elf_codes")
    elf = dict(cur.fetchall())
    return {"golden": stato["golden"], "tenants": tenants, "domini": domini,
            "schede": schede, "altri": altri, "senza_golden": senza_golden,
            "in_bilanci": in_bilanci, "bilanci_righe": bilanci_righe,
            "lei_su_ats": lei_su_ats, "domini_ats": domini_ats,
            "conflitti": conflitti, "elf": elf}


_SQL_INSERT_SCHEDA = """
INSERT INTO aziende_registro (company_id, fonte, legal_name, registro_id,
    legal_form_code, legal_form, street, postal_code, city, region, country,
    founded, website, categoria, status, evidence)
VALUES (%(company_id)s, 'gleif', %(legal_name)s, %(registro_id)s,
    %(legal_form_code)s, %(legal_form)s, %(street)s, %(postal_code)s,
    %(city)s, %(region)s, %(country)s, %(founded)s, NULL, %(categoria)s,
    %(status)s, %(evidence)s::jsonb)
ON CONFLICT (company_id, fonte) DO NOTHING
"""


def _colonna_evidence(cur) -> bool:
    """La colonna evidence arriva con la migrazione 0124: senza di essa il
    merge non puo' scrivere (e non esistono schede del merge da annullare)."""
    cur.execute("SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'aziende_registro' "
                "AND column_name = 'evidence'")
    return cur.fetchone()[0] == 1


def _verifica_schema_merge(cur) -> None:
    if not _colonna_evidence(cur):
        raise SystemExit(
            "manca aziende_registro.evidence: applicare prima la migrazione "
            "0124 (`python -m nivult.migrate up --scope ats`)")


def _scrivi_lotto(cur, lotti: list[dict]) -> dict:
    """Un lotto nella transazione corrente. L'UPDATE e' atomico sulla riga
    (WHERE lei IS NULL): se un altro processo ha scritto nel frattempo la
    scheda NON si inserisce e il match si conta come perso."""
    scritti = {"schede": 0, "lei_ats": 0, "lei_dominio": 0, "persi_concorrenza": 0}
    for p in lotti:
        if p.get("set_lei"):
            tipo, chiave = p["set_lei"]
            if tipo == "ats":
                n = cur.execute(
                    "UPDATE ats_companies SET lei = %s, lei_source = %s "
                    "WHERE id = %s::uuid AND lei IS NULL",
                    (p["lei"], LEI_SOURCE, chiave)).rowcount
                if n:
                    scritti["lei_ats"] += 1
                else:
                    attuale = cur.execute("SELECT lei FROM ats_companies WHERE id = %s::uuid",
                                          (chiave,)).fetchone()
                    if not attuale or attuale[0] != p["lei"]:
                        scritti["persi_concorrenza"] += 1
                        continue
            else:
                scritti["lei_dominio"] += cur.execute(
                    "UPDATE company_domains SET lei = %s, lei_source = %s "
                    "WHERE domain = %s AND lei IS NULL",
                    (p["lei"], LEI_SOURCE, chiave)).rowcount
        if p.get("scheda"):
            params = {**p["scheda"],
                      "evidence": json.dumps(p["scheda"]["evidence"], ensure_ascii=False)}
            scritti["schede"] += cur.execute(
                _SQL_INSERT_SCHEDA, {"company_id": p["tenant_id"], **params}).rowcount
    return scritti


def applica(workdir: Path, dsn: str, *, conferma: bool = False,
            backup_file: str | None = None, export_path: Path | None = None,
            batch_size: int = 500) -> dict:
    """DRY-RUN di default: calcola i piani e basta. Con `--conferma` scrive
    (e solo dopo verifica_backup + migrazione 0124). Connessione dedicata,
    lotti brevi."""
    if conferma:
        verifica_backup(backup_file)
    percorso = export_path or workdir / EXPORT_NOME
    if not percorso.is_file():
        raise SystemExit(f"export non trovato: {percorso} — prima --esporta-accettati")
    match = carica_export(percorso)
    gids = [uuid.UUID(m["golden_id"]) for m in match]
    leis = [m["lei"] for m in match]
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con:
        with con.cursor() as cur:
            if conferma:
                _verifica_schema_merge(cur)
            pre = _preload(cur, gids, leis)
        piani = []
        conteggi: dict[str, int] = {}
        campi_tot: dict[str, dict[str, int]] = {}
        for m in match:
            gid = m["golden_id"]
            g = pre["golden"].get(gid) or {}
            stato = {
                "golden_lei": g.get("lei"), "canonical_key": g.get("canonical_key"),
                "founded_date": g.get("founded_date"),
                "hq_country": g.get("hq_country"), "hq_city": g.get("hq_city"),
                "tenants": pre["tenants"].get(gid, []),
                "domini_membri": pre["domini"].get(gid, []),
                "domini_conflitto": {d for d in
                                     {x for t in pre["tenants"].get(gid, [])
                                      for x in (t["site_domain"], t["logo_domain"]) if x}
                                     | {x["domain"] for x in pre["domini"].get(gid, [])}
                                     if pre["conflitti"].get(d)
                                     and any(l != m["lei"] for l in pre["conflitti"][d])},
                "altri_golden_con_lei": (pre["altri"].get(m["lei"]) or set()) - {gid},
                "altri_senza_golden": m["lei"] in pre["senza_golden"],
                "lei_in_bilanci": m["lei"] in pre["in_bilanci"],
                "bilanci_da_fuori": (
                    m["lei"] in pre["in_bilanci"]
                    and m["lei"] not in pre["lei_su_ats"]
                    and any(not dom or dom not in pre["domini_ats"]
                            for l, dom in pre["bilanci_righe"] if l == m["lei"])
                ),
                "schede_esistenti": pre["schede"],
                "elf_nome": pre["elf"].get(m["gleif"].get("elf_code") or ""),
            }
            p = piano_match(m, stato)
            p["lei"] = m["lei"]
            p["golden_id"] = gid
            p["tier"] = m["tier"]
            chiave = p["esito"] if p["esito"] != "salta" else f"salta:{p['motivo']}"
            conteggi[chiave] = conteggi.get(chiave, 0) + 1
            for campo, disposizione in (p.get("campi") or {}).items():
                campi_tot.setdefault(campo, {}).setdefault(disposizione, 0)
                campi_tot[campo][disposizione] += 1
            piani.append(p)
        da_scrivere = [p for p in piani if p["esito"] == "applica"]
        scritti = {"schede": 0, "lei_ats": 0, "lei_dominio": 0, "persi_concorrenza": 0}
        if conferma:
            for i in range(0, len(da_scrivere), batch_size):
                lotto = da_scrivere[i:i + batch_size]
                with con.transaction():
                    esito = _scrivi_lotto(con.cursor(), lotto)
                for k, v in esito.items():
                    scritti[k] += v
                log.info("lotto %d-%d: %s", i, i + len(lotto), esito)
    nome_piani = "applica-piani.jsonl" if conferma else "applica-piani-dryrun.jsonl"
    with (workdir / nome_piani).open("w", encoding="utf-8") as f:
        for p in piani:
            f.write(json.dumps(p, ensure_ascii=False, default=str) + "\n")
    report = {
        "conferma": conferma, "backup_file": backup_file if conferma else None,
        "export": str(percorso), "match": len(match),
        "esiti": conteggi,
        "campi": campi_tot,
        "disaccordi": {campo: disp.get("omesso_disaccordo", 0)
                       for campo, disp in campi_tot.items()},
        "da_scrivere": {"match": len(da_scrivere),
                        "schede": sum(1 for p in da_scrivere if p.get("scheda")),
                        "lei_ats": sum(1 for p in da_scrivere if p.get("set_lei")
                                       and p["set_lei"][0] == "ats"),
                        "lei_dominio": sum(1 for p in da_scrivere if p.get("set_lei")
                                           and p["set_lei"][0] == "dominio")},
        "scritti": scritti if conferma else None,
        "piani": nome_piani,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    nome = "applica-report.json" if conferma else "applica-dryrun.json"
    (workdir / nome).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    log.info("applica (conferma=%s): %s", conferma, conteggi)
    return report


# ── rollback chirurgico ─────────────────────────────────────────────
_SQL_ANNULLA_SCHEDE = ("DELETE FROM aziende_registro WHERE fonte = 'gleif' "
                       "AND evidence ->> 'merge' = %s")
_SQL_ANNULLA_ATS = ("UPDATE ats_companies SET lei = NULL, lei_source = NULL "
                    "WHERE lei_source = %s")
_SQL_ANNULLA_DOMINI = ("UPDATE company_domains SET lei = NULL, lei_source = NULL "
                       "WHERE lei_source = %s")


def _conteggi_annulla(cur, colonna_evidence: bool) -> dict:
    """Le tre impronte del merge, per marcatore. Solo SELECT."""
    if colonna_evidence:
        cur.execute("SELECT count(*) FROM aziende_registro "
                    "WHERE fonte = 'gleif' AND evidence ->> 'merge' = %s",
                    (LEI_SOURCE,))
        schede = cur.fetchone()[0]
    else:
        schede = 0  # senza la colonna il merge non ha mai potuto scrivere
    cur.execute("SELECT count(*) FROM ats_companies WHERE lei_source = %s",
                (LEI_SOURCE,))
    ats = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM company_domains WHERE lei_source = %s",
                (LEI_SOURCE,))
    domini = cur.fetchone()[0]
    return {"schede_registro": schede, "lei_ats": ats, "lei_dominio": domini}


def annulla(workdir: Path, dsn: str, *, conferma: bool = False,
            backup_file: str | None = None) -> dict:
    """Rollback chirurgico del merge (decisione B2): DELETE delle schede
    inserite dal merge (marcatore evidence->>'merge'='gleif:bulk', che le
    distingue dalle schede dell'API nivult.ats.gleif) e UPDATE a NULL di
    lei/lei_source dove lei_source='gleif:bulk'. Le tabelle del build non si
    toccano: si rigenerano al build notturno senza le nostre sorgenti.
    DRY-RUN di default; con `--conferma` scrive (dopo verifica_backup e
    migrazione 0124) e verifica che le tre impronte tornino a zero."""
    if conferma:
        verifica_backup(backup_file)
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, con.cursor() as cur:
        col_ev = _colonna_evidence(cur)
        prima = _conteggi_annulla(cur, col_ev)
        eseguito = None
        if conferma:
            _verifica_schema_merge(cur)
            with con.transaction():
                eseguito = {
                    "schede_registro": cur.execute(
                        _SQL_ANNULLA_SCHEDE, (LEI_SOURCE,)).rowcount,
                    "lei_ats": cur.execute(
                        _SQL_ANNULLA_ATS, (LEI_SOURCE,)).rowcount,
                    "lei_dominio": cur.execute(
                        _SQL_ANNULLA_DOMINI, (LEI_SOURCE,)).rowcount,
                }
            dopo = _conteggi_annulla(cur, col_ev)
            if any(dopo.values()):
                raise RuntimeError(
                    f"annulla non pulito, impronte residue: {dopo} — "
                    "STOP: valutare il ripristino dal dump (ROLLBACK.md)")
        else:
            dopo = None
    report = {
        "conferma": conferma, "backup_file": backup_file if conferma else None,
        "colonna_evidence": col_ev,
        "impronte_prima": prima, "eseguito": eseguito, "impronte_dopo": dopo,
        "generato_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    nome = "annulla-report.json" if conferma else "annulla-dryrun.json"
    (workdir / nome).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    log.info("annulla (conferma=%s): prima=%s eseguito=%s", conferma, prima, eseguito)
    return report
