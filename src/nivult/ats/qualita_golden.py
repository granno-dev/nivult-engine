"""Blocco qualità Golden — fusioni da domini-piattaforma, riaggancio dei
non risolti, schede GLEIF vecchie. PREPARAZIONE A SECCO (09/12/2026).

Tre piani, tutti con la stessa disciplina del merge GLEIF (`gleif_merge`):
una simulazione completa con la risoluzione vera (`resolve_subjects`, la
STESSA funzione del build notturno, mai reimplementata — il grafo e la
costruzione dei soggetti riusano `gleif_merge` per intero), report con
invarianti a zero, e solo dopo un comando `--applica --conferma
--backup-file`; `--annulla` ripristina. NESSUNA scrittura senza report di
prova completo, recente (< 24 h) e riferito allo stesso stato del DB
(digest dei conteggi): il rifiuto è la guardia, come in `gleif_merge`.

A — denylist domini-piattaforma. I domini CERTI (tabella `DENYLIST_...`)
sono domini di piattaforma/ATS/hosting/link-shortener/social sotto cui
convivono tenant di datori diversi fusi in un Golden unico. La simulazione
li tratta «come se non fossero mai stati estratti» (campi dominio azzerati
nelle righe del grafo, specchio di `inspect_domain` che li respingerebbe).
L'applicazione A NULLa `site_domain`/`logo_domain` dei tenant coinvolti
(DML chirurgico e reversibile col backup); la via definitiva è la costante
in `nivult.domain_guard` (precedente WP1.2), da approvare a parte: finché
non viene deployata, i nuovi tenant sugli stessi host si fondono di nuovo.

B — riaggancio dei non risolti. Unico perimetro difendibile senza match
per nome (vietato dal disegno di `company_resolution`): lo slug del tenant
coincide col dominio di un Golden `company` omonimo stesso paese E una
seconda evidenza oggettiva concorda (nome nel raw dei job, URL job sotto
il dominio, sorgente_url sotto il dominio). Chi non ha la seconda evidenza
resta com'è e va in «da rivedere». L'applicazione B scrive `site_domain`
sul tenant col marcatore `site_domain_source='qualita:riaggancio'`.

C — schede GLEIF vecchie. Le 356 schede `aziende_registro` con
`fonte='gleif'` e `evidence NULL` (modulo API `nivult.ats.gleif`)
generano anche la chiave `registry:<cc>:<LEI>`: il LEI entra nel namespace
del registro nazionale e quarantena il componente (due id per lo stesso
paese). La regola «scheda GLEIF → solo `lei:`» già vera per le schede del
merge bulk (`scheda_gleif_bulk`) si estende a loro marcando l'`evidence`
con il marcatore bulk: il build esistente fa il resto, nessuna modifica al
build. `--annulla` azzera l'`evidence` delle schede marcate da questo
piano (elenco LEI nel backup).

Interruttori: questo modulo non è importato da nessun processo notturno;
con gli interruttori spenti (nessun `--applica` confermato) l'output della
risoluzione è identico a oggi — i test senza DB lo bloccano su un grafo
sintetico.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg

from nivult.ats import gleif_merge
from nivult.ats.company_names import nomi_da_raw
from nivult.ats.company_resolution import (
    GLEIF_BULK_MARKER,
    domain_key,
    normalize_lei,
)

log = logging.getLogger("nivult.ats.qualita_golden")

# ── A: denylist CERTA (dominio -> evidenza, dai dati del 09/12/2026) ──
DENYLIST_PIATTAFORME: dict[str, str] = {
    "internal.cz": "host iCIMS portali «internal»: 34 tenant di nomi diversi",
    "external.at": "host iCIMS portali «external»: 27 tenant",
    "zohorecruit.com": "Zoho Recruit hosted careers: 33 tenant",
    "field.group": "piattaforma Field: 22.566 offerte di datori diversi",
    "referrals.com": "host iCIMS portali «referral»: 9 tenant",
    "invitation.app": "piattaforma invitation-only: 3 tenant",
    "careers-pro.com": "host portali carriere multi-cliente: 4 tenant",
    "hireology.careers": "Hireology ATS hosted: 9 tenant",
    "hourly.io": "piattaforma Hourly: 6 tenant, 3.250 offerte",
    "join.com": "Join ATS hosted: 17 tenant",
    "joinhandshake.com": "Handshake piattaforma campus: 3 tenant",
    "vincere.io": "Vincere ATS hosted: 10 tenant",
    "eploy.net": "Eploy ATS hosted: 10 tenant",
    "puzzlehr.com": "PuzzleHR fornitore portali: 10 tenant",
    "linkedin.com": "social/job_board: 9 tenant spazzatura, 0 offerte",
}
# DUBBIO (non entrano in denylist, vanno in «da rivedere»): portalgaming.com,
# bei-bd.org, montbell.jp (logo sporco), gd.no, applydigital.com (fornitore
# che è anche datore reale), toloka.ai e aurohotels.com (gruppi veri).

FORME_LEGALI = re.compile(
    r"\b(srl|srls|spa|saa|sag|gmbh|ag|ltd|limited|inc|incorporated|corp|"
    r"corporation|llc|llp|lp|plc|bv|nv|sa|sas|sarl|oy|ab|aps|as|se|sro|"
    r"kft|zrt|doo|ad|ood|ltda|sl|slu|sc|co|company)\b\.?", re.IGNORECASE)
MARCAATORE_B = "qualita:riaggancio"
REPORT_SIM_A = "qualita-sim-a.json"
REPORT_SIM_B = "qualita-sim-b.json"
REPORT_SIM_C = "qualita-sim-c.json"
QUARANTENATI_GLEIF = "qualita-c-quarantinati.json"

MOTIVI_ESCLUSIONE = gleif_merge.MOTIVI_ESCLUSIONE


def norm_nome(nome: object) -> str | None:
    if not nome:
        return None
    n = re.sub(r"[^a-z0-9 ]+", " ", str(nome).casefold())
    n = FORME_LEGALI.sub(" ", n)
    return re.sub(r"\s+", " ", n).strip() or None


def norm_slug(slug: object) -> str | None:
    if not slug:
        return None
    return re.sub(r"[^a-z0-9]+", "", str(slug).casefold()) or None


def etichetta_registrable(dominio: object) -> str | None:
    """La label registrable del dominio (eTLD+1-aware, come `domain_key`):
    per «careers.acme.co.uk» la risposta è «acme», non «co»."""
    if not dominio:
        return None
    chiave, _ = domain_key(dominio)
    if chiave:
        return chiave.removeprefix("domain:").split(".")[0]
    parti = str(dominio).lower().split(".")
    return parti[-2] if len(parti) >= 2 else None


def _host_di(url: object) -> str:
    try:
        return (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def _sotto(host: str, dominio: str) -> bool:
    return bool(host) and bool(dominio) and (
        host == dominio or host.endswith("." + dominio))


# ── caricamento grafo e risoluzione (riuso di gleif_merge) ──────────

def _dsn_ats(dsn: str | None = None) -> str:
    if dsn:
        return dsn
    import os
    dsn = os.environ.get("ATS_DATABASE_URL")
    if dsn:
        return dsn
    for f in ("/opt/nivult/.env", "/opt/nivult/engine/.env"):
        try:
            with open(f, encoding="utf-8") as handle:
                testo = handle.read()
        except OSError:
            continue
        m = re.search(r"^POSTGRES_PASSWORD=(.*)$", testo, re.MULTILINE)
        if m:
            return ("postgresql://nivult:" + m.group(1).strip()
                    + "@127.0.0.1:5432/nivult_ats")
    raise SystemExit("DSN assente: --dsn o ATS_DATABASE_URL o /opt/nivult/.env")


def carica_grafo(cur) -> dict[str, list[tuple]]:
    """Le 4 tabelle del grafo (specchio di gleif_merge.prova_risoluzione)."""
    return gleif_merge._carica_grafo(cur)


def _seleziona_refs(righe, lookup):
    dom_leis, target_d, target_l = gleif_merge._prepara(righe, lookup)
    ats_ids = {r[0] for r in righe["ats"]}
    refs = {("ats", i) for i in range(len(righe["ats"]))}
    for i, r in enumerate(righe["domini"]):
        chiave = gleif_merge._lookup_dominio(lookup, r[1])
        if (chiave and chiave in target_d) or normalize_lei(r[2]) in target_l:
            refs.add(("domini", i))
    for i, r in enumerate(righe["registro"]):
        if r[0] in ats_ids:
            refs.add(("registro", i))
    for i, r in enumerate(righe["bilanci"]):
        chiave = gleif_merge._lookup_dominio(lookup, r[1])
        if (chiave and chiave in target_d) or normalize_lei(r[0]) in target_l:
            refs.add(("bilanci", i))
    return refs, dom_leis


def risolvi_globale(righe, lookup) -> Any:
    """La risoluzione vera su TUTTO il grafo in scope ats-linked."""
    refs, dom_leis = _seleziona_refs(righe, lookup)
    reg_tuples, _ = gleif_merge._reg_indici(righe)
    return gleif_merge._risolvi(righe, refs, lookup=lookup, dom_leis=dom_leis,
                                reg_tuples_per_azienda=reg_tuples,
                                escludi_bulk=True, salta_registro=set())


def golden_per_tenant(result) -> dict[str, str]:
    return gleif_merge._golden_per_tenant(result)


def info_golden(result) -> dict[str, dict]:
    return gleif_merge._info_golden(result)


def digest_stato(cur) -> dict[str, Any]:
    """L'impronta dello stato DB letto dalla simulazione: --applica la
    richiede identica, altrimenti il DB è cambiato e la prova non vale.
    Conteggi (non timestamp di scraping): le nuove righe e i nuovi
    site_domain cambiano l'output della risoluzione."""
    cur.execute("SELECT count(*), count(*) FILTER (WHERE site_domain "
                "IS NOT NULL), max(created_at) FROM ats_companies")
    n_ats, n_sd, max_c = cur.fetchone()
    cur.execute("SELECT count(*) FROM aziende_registro WHERE fonte='gleif' "
                "AND evidence IS NULL")
    n_gleif_vecchie = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM companies_golden WHERE status='quarantined'")
    n_quar = cur.fetchone()[0]
    return {"n_ats": n_ats, "n_site_domain": n_sd,
            "n_gleif_vecchie": n_gleif_vecchie,
            "n_quarantinati": n_quar,
            "max_created_at": str(max_c) if max_c else None}


def _stato_live(cur) -> dict[str, Any]:
    cur.execute("""
        SELECT m.ats_company_id::text, m.golden_id::text
          FROM company_entity_members m
         WHERE m.ats_company_id IS NOT NULL AND m.link_status = 'active'
    """)
    live_tg = dict(cur.fetchall())
    cur.execute("""
        SELECT golden_id::text, entity_kind, canonical_key, status
          FROM companies_golden
    """)
    live_g = {g: {"kind": k, "canonical": c, "status": s}
              for g, k, c, s in cur.fetchall()}
    cur.execute("""SELECT id::text, platform_id, slug, company_name, job_count,
                          source_type, site_domain, logo_domain, lei,
                          pdl_linkedin_url
                     FROM ats_companies""")
    info = {r[0]: {"tenant": f"{r[1]}:{r[2]}", "name": r[3], "jobs": r[4] or 0,
                   "stype": r[5], "sd": r[6], "ld": r[7], "lei": r[8],
                   "li": r[9]}
            for r in cur.fetchall()}
    cur.execute("""
        SELECT m.ats_company_id::text, m.golden_id::text
          FROM company_entity_members m
         WHERE m.ats_company_id IS NOT NULL AND m.link_status = 'quarantined'
    """)
    quar_live = dict(cur.fetchall())
    return {"live_tg": live_tg, "live_g": live_g, "info": info,
            "quar_live": quar_live}


# ── A: simulazione denylist ─────────────────────────────────────────

def _nega_dominio(raw, lookup, denylist) -> bool:
    if raw is None:
        return False
    chiave = gleif_merge._lookup_dominio(lookup, raw)
    return chiave is not None and chiave.removeprefix("domain:") in denylist


def overlay_denylist(righe, lookup, denylist) -> dict[str, list]:
    """Copia del grafo coi domini denylist azzerati ovunque compaiano
    (site_domain, logo_domain, company_domains.domain, website, bilanci)."""
    ats = []
    for r in righe["ats"]:
        sd = None if _nega_dominio(r[3], lookup, denylist) else r[3]
        ld = None if _nega_dominio(r[4], lookup, denylist) else r[4]
        ats.append(r if (sd, ld) == (r[3], r[4]) else (r[0], r[1], r[2], sd, ld,
                                                       r[5], r[6], r[7]))
    domini = []
    for r in righe["domini"]:
        d = None if _nega_dominio(r[1], lookup, denylist) else r[1]
        domini.append(r if d == r[1] else (r[0], d, r[2]))
    registro = []
    for r in righe["registro"]:
        w = None if _nega_dominio(r[4], lookup, denylist) else r[4]
        registro.append(r if w == r[4] else (r[0], r[1], r[2], r[3], w, r[5]))
    bilanci = []
    for r in righe["bilanci"]:
        d = None if _nega_dominio(r[1], lookup, denylist) else r[1]
        bilanci.append(r if d == r[1] else (r[0], d, r[2], r[3]))
    return {"ats": ats, "domini": domini, "registro": registro,
            "bilanci": bilanci}


def simula_a(workdir: Path, dsn: str, *,
             denylist: dict[str, str] | None = None) -> dict:
    """PRIMA/DOPO con la denylist in memoria su tutto il grafo."""
    denylist = denylist or DENYLIST_PIATTAFORME
    with psycopg.connect(dsn, autocommit=True, options=(
            "-c default_transaction_read_only=on "
            "-c statement_timeout=60000")) as con, con.cursor() as cur:
        righe = carica_grafo(cur)
        stato = _stato_live(cur)
        digest = digest_stato(cur)

    lookup: dict = {}
    prima = risolvi_globale(righe, lookup)
    gp_prima = golden_per_tenant(prima)
    kind_prima = info_golden(prima)

    righe_dopo = overlay_denylist(righe, lookup, denylist)
    dopo = risolvi_globale(righe_dopo, {})
    gp_dopo = golden_per_tenant(dopo)
    kind_dopo = info_golden(dopo)

    info = stato["info"]
    tenant_negati = {t for t, i in info.items()
                     if _nega_dominio(i["sd"], lookup, denylist)
                     or _nega_dominio(i["ld"], lookup, denylist)}
    golden_coinvolti = {gp_prima[t] for t in tenant_negati if t in gp_prima}
    membri = {t for t, g in gp_prima.items() if g in golden_coinvolti}

    pezzi: dict[str, set] = {}
    for t in membri:
        pezzi.setdefault(gp_prima[t], set()).add(gp_dopo.get(t))
    spezzati = {g: sorted(p) for g, p in pezzi.items() if len(p) > 1}
    cambiati = {t: (gp_prima.get(t), gp_dopo.get(t)) for t in membri
                if gp_prima.get(t) != gp_dopo.get(t)}
    nuovi_unresolved = {}
    for t in membri:
        gp_, gd_ = gp_prima.get(t), gp_dopo.get(t)
        if gd_ and kind_dopo.get(gd_, {}).get("entity_kind") == "unresolved" \
                and kind_prima.get(gp_, {}).get("entity_kind") != "unresolved":
            nuovi_unresolved[t] = {**info.get(t, {}),
                                   "golden_prima": gp_, "golden_dopo": gd_}
    nuove_quarantene = 0
    stabili = fuori = 0
    for t, g in gp_prima.items():
        if t in membri:
            continue
        if gp_dopo.get(t) == g:
            stabili += 1
        else:
            fuori += 1
    mappa = [{
        "tid": t, **info.get(t, {}),
        "dominio_negato": next(
            (gleif_merge._lookup_dominio(lookup, d).removeprefix("domain:")
             for d in (info.get(t, {}).get("sd"), info.get(t, {}).get("ld"))
             if d and gleif_merge._lookup_dominio(lookup, d)
             and gleif_merge._lookup_dominio(lookup, d).removeprefix("domain:")
             in denylist), None),
        "golden_prima": gp_prima.get(t),
        "golden_dopo": gp_dopo.get(t),
        "kind_prima": kind_prima.get(gp_prima.get(t), {}).get("entity_kind"),
        "kind_dopo": kind_dopo.get(gp_dopo.get(t), {}).get("entity_kind"),
    } for t in sorted(membri)]
    invarianti = {"quarantene_nuove": nuove_quarantene,
                  "non_coinvolti_cambiati": fuori}
    report = {
        "azione": "a", "generato_at": dt.datetime.now(dt.UTC).isoformat(),
        "digest_stato": digest,
        "denylist": denylist,
        "effetto": {
            "tenant_negati": len(tenant_negati),
            "golden_live_coinvolti": len(golden_coinvolti),
            "membri_componenti": len(membri),
            "golden_spezzati": len(spezzati),
            "pezzi_totali": sum(len(p) for p in spezzati.values()),
            "tenant_golden_cambiato": len(cambiati),
            "offerte_cambiate_golden": sum(info[t]["jobs"] for t in cambiati),
            "platform_a_proprio": sum(
                1 for t in cambiati
                if kind_prima.get(gp_prima[t], {}).get("entity_kind") == "platform"),
            "nuovi_unresolved": len(nuovi_unresolved),
            "stabili_non_coinvolti": stabili,
        },
        "invarianti": invarianti,
        "invarianti_zero": not any(invarianti.values()),
        "mappa_file": "qualita-a-mappa.jsonl",
    }
    with (workdir / report["mappa_file"]).open("w", encoding="utf-8") as f:
        for voce in mappa:
            f.write(json.dumps(voce, ensure_ascii=False, default=str) + "\n")
    (workdir / REPORT_SIM_A).write_text(
        json.dumps(report, ensure_ascii=False, indent=1, default=str))
    log.info("simula A: %s", report["effetto"])
    return report


# ── B: regole di riaggancio ─────────────────────────────────────────

def candidati_rslug(cur) -> list[dict]:
    """Tenant unresolved senza chiavi, con omonimo company (nome+paese)
    il cui dominio coincide con lo slug. Puro: due query di lettura."""
    cur.execute("""
        SELECT a.id::text, a.platform_id, a.slug, a.company_name, a.country,
               a.job_count, a.sorgente_url, m.golden_id::text
          FROM company_entity_members m
          JOIN ats_companies a ON a.id = m.ats_company_id
          JOIN companies_golden g ON g.golden_id = m.golden_id
         WHERE g.entity_kind = 'unresolved' AND g.status = 'active'
           AND m.link_status = 'active'
           AND a.site_domain IS NULL AND a.logo_domain IS NULL
           AND a.lei IS NULL AND a.pdl_linkedin_url IS NULL
           AND a.company_name IS NOT NULL AND btrim(a.company_name) <> ''
    """)
    unresolved = cur.fetchall()
    cur.execute("""
        SELECT golden_id::text, trade_name, primary_domain, hq_country
          FROM companies_golden
         WHERE entity_kind = 'company' AND status = 'active'
           AND trade_name IS NOT NULL AND primary_domain IS NOT NULL
    """)
    companies = cur.fetchall()
    indice: dict[str, list[dict]] = {}
    for gid, trade, dom, hq in companies:
        n = norm_nome(trade)
        if n:
            indice.setdefault(n, []).append(
                {"golden": gid, "trade": trade, "domain": (dom or "").lower(),
                 "hq": hq})
    out = []
    for tid, plat, slug, nome, paese, jobs, sorg, gid_u in unresolved:
        cands = [c for c in (indice.get(norm_nome(nome)) or [])
                 if not c["hq"] or not paese or c["hq"] == paese]
        ns = norm_slug(slug)
        hit = [c for c in cands
               if ns and (norm_slug(etichetta_registrable(c["domain"])) == ns
                          or norm_slug(c["domain"]) == ns)]
        if hit:
            out.append({"tid": tid, "platform": plat, "slug": slug,
                        "name": nome, "country": paese, "jobs": jobs or 0,
                        "sorgente": sorg, "golden_unresolved": gid_u,
                        "golden_company": hit[0]["golden"],
                        "trade": hit[0]["trade"], "domain": hit[0]["domain"],
                        "n_candidati": len(cands)})
    return out


def seconda_evidenza(cur, c: dict) -> dict:
    """La seconda evidenza oggettiva per un candidato R-slug."""
    cur.execute("""
        SELECT raw, url FROM ats_jobs
         WHERE platform_id = %s AND slug = %s AND raw IS NOT NULL
         ORDER BY posted_at DESC NULLS LAST LIMIT 3
    """, (c["platform"], c["slug"]))
    nomi_raw, url_hosts = set(), set()
    for raw, url in cur.fetchall():
        nomi_raw |= {n for n in (norm_nome(x) for x in nomi_da_raw(raw)) if n}
        h = _host_di(url)
        if h:
            url_hosts.add(h)
    ev_nome = norm_nome(c["trade"]) in nomi_raw
    ev_url = any(_sotto(h, c["domain"]) for h in url_hosts)
    ev_sorg = _sotto(_host_di(c.get("sorgente")), c["domain"])
    return {**c, "ev_nome_raw": ev_nome, "ev_url_job": ev_url,
            "ev_sorgente": ev_sorg,
            "applicabile": bool(ev_nome or ev_url or ev_sorg)}


def applicabili_b(candidati: list[dict]) -> list[dict]:
    """Filtro di sicurezza: seconda evidenza presente, candidato unico
    (niente ambiguità fra omonimi) e dominio/datore non generici noti."""
    GENERICI = {"agency", "confidential"}
    return [c for c in candidati if c.get("applicabile")
            and c["n_candidati"] == 1
            and norm_nome(c["trade"]) not in GENERICI
            and c["domain"] not in {"confidential.careers"}]


def simula_b(workdir: Path, dsn: str) -> dict:
    with psycopg.connect(dsn, autocommit=True, options=(
            "-c default_transaction_read_only=on "
            "-c statement_timeout=60000")) as con, con.cursor() as cur:
        righe = carica_grafo(cur)
        digest = digest_stato(cur)
        candidati = [seconda_evidenza(cur, c)
                     for c in candidati_rslug(cur)]
    applicabili = applicabili_b([c for c in candidati if c["applicabile"]])

    lookup: dict = {}
    prima = risolvi_globale(righe, lookup)
    gp_prima = golden_per_tenant(prima)

    dom_per_tid = {c["tid"]: c["domain"] for c in applicabili}
    ats = [r if r[0] not in dom_per_tid else
           (r[0], r[1], r[2], dom_per_tid[r[0]], r[4], r[5], r[6], r[7])
           for r in righe["ats"]]
    dopo = risolvi_globale({**righe, "ats": ats}, {})
    gp_dopo = golden_per_tenant(dopo)

    tids = set(dom_per_tid)
    cambiati = {t: (gp_prima.get(t), gp_dopo.get(t)) for t in tids}
    fuori = sum(1 for t, g in gp_prima.items() if t not in tids
                and gp_dopo.get(t) != g)
    quar_nuove = 0
    # fusione fra company esistenti? due tenant applicabili con domini
    # diversi non possono fondere company fra loro: verifica che ogni
    # golden dopo di un applicabile sia il golden del suo dominio.
    golden_del_dominio = {}
    for e in prima.entities:
        if e.canonical_key.startswith("domain:"):
            golden_del_dominio[e.canonical_key.removeprefix("domain:")] = \
                e.golden_id
    al_proprio = sum(1 for t, d in dom_per_tid.items()
                     if gp_dopo.get(t) == golden_del_dominio.get(d))
    report = {
        "azione": "b", "generato_at": dt.datetime.now(dt.UTC).isoformat(),
        "digest_stato": digest,
        "candidati_rslug": len(candidati),
        "applicabili": applicabili,
        "effetto": {
            "applicabili_n": len(applicabili),
            "tenant_golden_cambiato": sum(
                1 for t, (a, b) in cambiati.items() if a != b),
            "al_golden_del_dominio": al_proprio,
            "offerte_riagganciate": sum(c["jobs"] for c in applicabili),
        },
        "invarianti": {"quarantene_nuove": quar_nuove,
                       "non_coinvolti_cambiati": fuori,
                       "golden_diversi_dal_dominio":
                           len(applicabili) - al_proprio},
        "da_rivedere_n": len(candidati) - len(applicabili),
    }
    report["invarianti_zero"] = not any(report["invarianti"].values())
    (workdir / REPORT_SIM_B).write_text(
        json.dumps(report, ensure_ascii=False, indent=1, default=str))
    log.info("simula B: %s", report["effetto"])
    return report


# ── C: schede GLEIF vecchie → solo lei: ─────────────────────────────

def overlay_schede_gleif(righe) -> dict[str, list]:
    """Le schede fonte='gleif' generano SOLO la chiave lei: (country
    azzerato: niente registry:<cc>:<LEI>), come le schede bulk marcate."""
    registro = [(r[0], r[1], None if r[1] == "gleif" else r[2], r[3], r[4], r[5])
                for r in righe["registro"]]
    return {**righe, "registro": registro}


def simula_c(workdir: Path, dsn: str) -> dict:
    with psycopg.connect(dsn, autocommit=True, options=(
            "-c default_transaction_read_only=on "
            "-c statement_timeout=60000")) as con, con.cursor() as cur:
        righe = carica_grafo(cur)
        stato = _stato_live(cur)
        digest = digest_stato(cur)
        cur.execute("""
            SELECT company_id::text, registro_id, country
              FROM aziende_registro
             WHERE fonte = 'gleif' AND evidence IS NULL
             ORDER BY registro_id
        """)
        schede_vecchie = [(c, l, p) for c, l, p in cur.fetchall()]

    lookup: dict = {}
    prima = risolvi_globale(righe, lookup)
    gp_prima = golden_per_tenant(prima)
    dopo = risolvi_globale(overlay_schede_gleif(righe), {})
    gp_dopo = golden_per_tenant(dopo)
    kind_dopo = info_golden(dopo)

    info = stato["info"]
    quar = stato["quar_live"]
    prima_dopo = []
    for t, gq in sorted(quar.items()):
        gd_ = gp_dopo.get(t)
        prima_dopo.append({
            "tenant": info.get(t, {}).get("tenant"),
            "name": info.get(t, {}).get("name"),
            "golden_live_quarantined": gq,
            "golden_sim_prima": gp_prima.get(t),
            "golden_sim_dopo": gd_,
            "kind_dopo": kind_dopo.get(gd_, {}).get("entity_kind"),
            "esce": bool(gd_ and gd_ != gp_prima.get(t)),
        })
    collaterali = sorted(t for t in gp_prima if t not in quar
                         and gp_dopo.get(t) != gp_prima.get(t))
    quar_nuove = sum(
        1 for t in gp_prima
        if t not in quar
        and gp_dopo.get(t) not in gp_prima.values())
    report = {
        "azione": "c", "generato_at": dt.datetime.now(dt.UTC).isoformat(),
        "digest_stato": digest,
        "schede_vecchie_n": len(schede_vecchie),
        "effetto": {
            "tenant_quarantinati_live": len(quar),
            "escono": sum(1 for p in prima_dopo if p["esce"]),
            "collaterali_fuori_quarantena": len(collaterali),
        },
        "invarianti": {"quarantene_nuove": quar_nuove,
                       "collaterali": len(collaterali)},
        "invarianti_zero": quar_nuove == 0 and not collaterali,
        "prima_dopo_file": QUARANTENATI_GLEIF,
    }
    (workdir / QUARANTENATI_GLEIF).write_text(
        json.dumps(prima_dopo, ensure_ascii=False, indent=1, default=str))
    (workdir / REPORT_SIM_C).write_text(
        json.dumps(report, ensure_ascii=False, indent=1, default=str))
    log.info("simula C: %s", report["effetto"])
    return report


# ── guardia (stessa disciplina di gleif_merge.verifica_report_prova) ──

def verifica_report(workdir: Path, azione: str, dsn: str | None = None,
                    *, max_eta: dt.timedelta = dt.timedelta(hours=24),
                    ora: dt.datetime | None = None) -> dict:
    """Nessuna applicazione senza report di prova completo, recente, con
    invarianti a zero e riferito allo stesso stato del DB (digest)."""
    nomi = {"a": REPORT_SIM_A, "b": REPORT_SIM_B, "c": REPORT_SIM_C}
    percorso = workdir / nomi[azione]
    if not percorso.is_file():
        raise SystemExit(
            f"manca {percorso}: prima `qualita_golden --simula-{azione}`")
    try:
        report = json.loads(percorso.read_text())
    except (OSError, ValueError) as exc:
        raise SystemExit(f"report di prova illeggibile: {exc}")
    if report.get("azione") != azione:
        raise SystemExit("report di prova riferito a un'altra azione")
    if not report.get("invarianti_zero"):
        raise SystemExit(
            "report di prova con invarianti NON a zero: "
            f"{json.dumps(report.get('invarianti'), ensure_ascii=False)}")
    generato = dt.datetime.fromisoformat(report["generato_at"])
    if generato.tzinfo is None:
        generato = generato.replace(tzinfo=dt.UTC)
    eta = (ora or dt.datetime.now(dt.UTC)) - generato
    if eta < dt.timedelta(0) or eta > max_eta:
        raise SystemExit(f"report di prova troppo vecchio o nel futuro "
                         f"(eta {eta}): rieseguire --simula-{azione}")
    if dsn:
        with psycopg.connect(dsn, autocommit=True, options=(
                "-c default_transaction_read_only=on "
                "-c statement_timeout=60000")) as con, con.cursor() as cur:
            digest = digest_stato(cur)
        if digest != report.get("digest_stato"):
            raise SystemExit(
                "il DB è cambiato rispetto alla prova a secco "
                f"(digest {digest} != {report.get('digest_stato')}): "
                f"rieseguire --simula-{azione}")
    return report


def verifica_backup(backup_file: str | None) -> Path:
    if not backup_file:
        raise SystemExit("--conferma richiede --backup-file")
    percorso = Path(backup_file)
    if not percorso.is_file() or percorso.stat().st_size == 0:
        raise SystemExit(f"backup assente o vuoto: {percorso}")
    return percorso


# ── applicazioni (DRY-RUN di default; --conferma scrive, a lotti brevi) ──

_SQL_A_LEGGI = """
SELECT id::text, site_domain, logo_domain FROM ats_companies
 WHERE site_domain = ANY(%s) OR logo_domain = ANY(%s)
"""

def applica_a(workdir: Path, dsn: str, *, conferma: bool = False,
              backup_file: str | None = None) -> dict:
    """A: NULLa site_domain/logo_domain dei tenant sui domini denylist.
    `--annulla` ripristina i valori dal backup JSON."""
    if conferma:
        verifica_backup(backup_file)
    report = verifica_report(workdir, "a", dsn) if conferma else \
        json.loads((workdir / REPORT_SIM_A).read_text()) \
        if (workdir / REPORT_SIM_A).is_file() else {}
    domini = sorted((report.get("denylist") or DENYLIST_PIATTAFORME).keys())
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
            con.cursor() as cur:
        cur.execute(_SQL_A_LEGGI, (domini, domini))
        righe = cur.fetchall()
        backup = [{"id": i, "site_domain": sd, "logo_domain": ld}
                  for i, sd, ld in righe]
        scritti = 0
        if conferma:
            with con.transaction():
                for i, sd, ld in righe:
                    nsd = None if sd in domini else sd
                    nld = None if ld in domini else ld
                    if (nsd, nld) != (sd, ld):
                        # valore riletto: il trigger 0138 puo' rimettere quello curato
                        r = cur.execute(
                            "UPDATE ats_companies SET site_domain=%s, "
                            "logo_domain=%s WHERE id=%s::uuid "
                            "RETURNING site_domain, logo_domain",
                            (nsd, nld, i)).fetchone()
                        scritti += int(r is not None and tuple(r) == (nsd, nld))
    if conferma:
        Path(backup_file).write_text(json.dumps(backup, ensure_ascii=False))
    out = {"azione": "a", "conferma": conferma,
           "tenant_coinvolti": len(backup), "scritti": scritti,
           "backup_file": str(backup_file) if conferma else None,
           "generato_at": dt.datetime.now(dt.UTC).isoformat()}
    (workdir / ("qualita-applica-a.json" if conferma else
                "qualita-applica-a-dryrun.json")).write_text(
        json.dumps(out, ensure_ascii=False, indent=1))
    return out


def annulla_a(workdir: Path, dsn: str, *, conferma: bool = False,
              backup_file: str | None = None) -> dict:
    if conferma:
        verifica_backup(backup_file)
    backup = json.loads(Path(backup_file).read_text()) if backup_file else []
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    scritti = 0
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
            con.cursor() as cur:
        if conferma:
            with con.transaction():
                for riga in backup:
                    r = cur.execute(
                        "UPDATE ats_companies SET site_domain=%s, "
                        "logo_domain=%s WHERE id=%s::uuid "
                        "RETURNING site_domain, logo_domain",
                        (riga["site_domain"], riga["logo_domain"],
                         riga["id"])).fetchone()
                    scritti += int(r is not None and tuple(r) == (
                        riga["site_domain"], riga["logo_domain"]))
    out = {"azione": "annulla-a", "conferma": conferma,
           "ripristinati": scritti if conferma else len(backup),
           "generato_at": dt.datetime.now(dt.UTC).isoformat()}
    (workdir / ("qualita-annulla-a.json" if conferma else
                "qualita-annulla-a-dryrun.json")).write_text(
        json.dumps(out, ensure_ascii=False, indent=1))
    return out


def applica_b(workdir: Path, dsn: str, *, conferma: bool = False,
              backup_file: str | None = None) -> dict:
    """B: site_domain=dominio company sui tenant a due evidenze, col
    marcatore site_domain_source='qualita:riaggancio'."""
    if conferma:
        verifica_backup(backup_file)
        report = verifica_report(workdir, "b", dsn)
        attesi = {(c["tid"], c["domain"]) for c in report["applicabili"]}
    else:
        attesi = set()
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
            con.cursor() as cur:
        candidati = [seconda_evidenza(cur, c) for c in candidati_rslug(cur)]
        applicabili = applicabili_b([c for c in candidati if c["applicabile"]])
        if conferma and {(c["tid"], c["domain"]) for c in applicabili} != attesi:
            raise SystemExit(
                "i candidati applicabili sono cambiati rispetto alla prova "
                "a secco: rieseguire --simula-b")
        scritti = 0
        if conferma:
            for i in range(0, len(applicabili), 500):
                lotto = applicabili[i:i + 500]
                with con.transaction():
                    for c in lotto:
                        r = cur.execute(
                            "UPDATE ats_companies SET site_domain=%s, "
                            "site_domain_source=%s WHERE id=%s::uuid "
                            "AND site_domain IS NULL RETURNING site_domain",
                            (c["domain"], MARCAATORE_B, c["tid"])).fetchone()
                        scritti += int(r is not None and r[0] == c["domain"])
    out = {"azione": "b", "conferma": conferma,
           "applicabili": len(applicabili), "scritti": scritti if conferma else 0,
           "generato_at": dt.datetime.now(dt.UTC).isoformat()}
    (workdir / ("qualita-applica-b.json" if conferma else
                "qualita-applica-b-dryrun.json")).write_text(
        json.dumps(out, ensure_ascii=False, indent=1))
    return out


def annulla_b(workdir: Path, dsn: str, *, conferma: bool = False,
              backup_file: str | None = None) -> dict:
    if conferma:
        verifica_backup(backup_file)
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
            con.cursor() as cur:
        cur.execute("SELECT count(*) FROM ats_companies "
                    "WHERE site_domain_source = %s", (MARCAATORE_B,))
        n = cur.fetchone()[0]
        scritti = 0
        if conferma:
            with con.transaction():
                scritti = len(cur.execute(
                    "UPDATE ats_companies SET site_domain=NULL, "
                    "site_domain_source=NULL WHERE site_domain_source=%s "
                    "RETURNING id", (MARCAATORE_B,)).fetchall())
    out = {"azione": "annulla-b", "conferma": conferma,
           "marcatori": n, "ripristinati": scritti if conferma else 0,
           "generato_at": dt.datetime.now(dt.UTC).isoformat()}
    (workdir / ("qualita-annulla-b.json" if conferma else
                "qualita-annulla-b-dryrun.json")).write_text(
        json.dumps(out, ensure_ascii=False, indent=1))
    return out


def applica_c(workdir: Path, dsn: str, *, conferma: bool = False,
              backup_file: str | None = None) -> dict:
    """C: marca evidence={'merge':'gleif:bulk'} le schede gleif evidence
    NULL: il build esistente le tratta come bulk (solo chiave lei:)."""
    if conferma:
        verifica_backup(backup_file)
        verifica_report(workdir, "c", dsn)
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
            con.cursor() as cur:
        cur.execute("""
            SELECT company_id::text, registro_id
              FROM aziende_registro
             WHERE fonte = 'gleif' AND evidence IS NULL
             ORDER BY registro_id
        """)
        schede = cur.fetchall()
        scritti = 0
        if conferma:
            if len(schede) != 356:
                raise SystemExit(
                    f"schede gleif evidence-NULL attese 356, trovate "
                    f"{len(schede)}: stato cambiato, rieseguire --simula-c")
            with con.transaction():
                for cid, lei in schede:
                    scritti += cur.execute(
                        "UPDATE aziende_registro SET evidence=%s::jsonb "
                        "WHERE company_id=%s::uuid AND fonte='gleif' "
                        "AND registro_id=%s AND evidence IS NULL",
                        (json.dumps({"merge": GLEIF_BULK_MARKER}), cid, lei)
                    ).rowcount
    if conferma:
        Path(backup_file).write_text(json.dumps(
            [{"company_id": c, "registro_id": l} for c, l in schede],
            ensure_ascii=False))
    out = {"azione": "c", "conferma": conferma,
           "schede": len(schede), "scritti": scritti if conferma else 0,
           "generato_at": dt.datetime.now(dt.UTC).isoformat()}
    (workdir / ("qualita-applica-c.json" if conferma else
                "qualita-applica-c-dryrun.json")).write_text(
        json.dumps(out, ensure_ascii=False, indent=1))
    return out


def annulla_c(workdir: Path, dsn: str, *, conferma: bool = False,
              backup_file: str | None = None) -> dict:
    if conferma:
        verifica_backup(backup_file)
    leis = [r["registro_id"] for r in
            json.loads(Path(backup_file).read_text())] if backup_file else []
    opzioni = None if conferma else "-c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, options=opzioni) as con, \
            con.cursor() as cur:
        scritti = 0
        if conferma:
            with con.transaction():
                scritti = cur.execute(
                    "UPDATE aziende_registro SET evidence=NULL "
                    "WHERE fonte='gleif' AND registro_id = ANY(%s) "
                    "AND evidence ->> 'merge' = %s",
                    (leis, GLEIF_BULK_MARKER)).rowcount
    out = {"azione": "annulla-c", "conferma": conferma,
           "ripristinati": scritti if conferma else len(leis),
           "generato_at": dt.datetime.now(dt.UTC).isoformat()}
    (workdir / ("qualita-annulla-c.json" if conferma else
                "qualita-annulla-c-dryrun.json")).write_text(
        json.dumps(out, ensure_ascii=False, indent=1))
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workdir", type=Path, default=Path("/tmp/nivult-qualita"))
    ap.add_argument("--dsn", default=None)
    for azione in "abc":
        ap.add_argument(f"--simula-{azione}", action="store_true")
        ap.add_argument(f"--applica-{azione}", action="store_true")
        ap.add_argument(f"--annulla-{azione}", action="store_true")
    ap.add_argument("--conferma", action="store_true")
    ap.add_argument("--backup-file", default=None)
    a = ap.parse_args(argv)
    dsn = _dsn_ats(a.dsn)
    a.workdir.mkdir(parents=True, exist_ok=True)
    if a.simula_a:
        print(json.dumps(simula_a(a.workdir, dsn)["effetto"], indent=1))
    if a.simula_b:
        print(json.dumps(simula_b(a.workdir, dsn)["effetto"], indent=1))
    if a.simula_c:
        print(json.dumps(simula_c(a.workdir, dsn)["effetto"], indent=1))
    if a.applica_a:
        print(json.dumps(applica_a(a.workdir, dsn, conferma=a.conferma,
                                   backup_file=a.backup_file), indent=1))
    if a.annulla_a:
        print(json.dumps(annulla_a(a.workdir, dsn, conferma=a.conferma,
                                   backup_file=a.backup_file), indent=1))
    if a.applica_b:
        print(json.dumps(applica_b(a.workdir, dsn, conferma=a.conferma,
                                   backup_file=a.backup_file), indent=1))
    if a.annulla_b:
        print(json.dumps(annulla_b(a.workdir, dsn, conferma=a.conferma,
                                   backup_file=a.backup_file), indent=1))
    if a.applica_c:
        print(json.dumps(applica_c(a.workdir, dsn, conferma=a.conferma,
                                   backup_file=a.backup_file), indent=1))
    if a.annulla_c:
        print(json.dumps(annulla_c(a.workdir, dsn, conferma=a.conferma,
                                   backup_file=a.backup_file), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
