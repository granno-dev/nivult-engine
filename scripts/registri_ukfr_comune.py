"""Funzioni condivise fra scrivi_registri_ukfr.py e svuota_registri_ukfr.py."""
from __future__ import annotations

import csv
import datetime as dt
import gzip
import json
import os
import re
import sys
from pathlib import Path

RADICE_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RADICE_REPO / "src"))

from nivult.ats import aziende_dettagli as ad
from nivult.ats import registri_imprese as ri
from nivult.ats.company_resolution import normalize_registry_id

DATI_REPO = RADICE_REPO / "registri-ukfr-dati"
DATI_LOG = Path("/root/nivult-work/.kimi-logs/gennaio/registri-ukfr-dati")
BACKUP_DIR_DEFAULT = "/mnt/HC_Volume_106941692/backups/registri-ukfr"
VOLUME_BACKUP = Path("/mnt/HC_Volume_106941692")
MARCATORE = "bonifica_ukfr4"
ARBURG_GOLDEN_ID = "98927eda-c46d-5fe5-9fcf-4b73a8012d40"
LOTTO = 200
FONTI_UKFR = {"GB": "companies_house", "FR": "sirene"}
CAMPI_COMPANY = ("reg_source", "industry_reg", "employees_reg",
                 "employees_reg_band", "reg_checked_at", "dettagli_at")
COLONNE_REG = ("company_id", "fonte", "legal_name", "registro_id",
               "legal_form_code", "legal_form", "street", "postal_code", "city",
               "region", "country", "latitude", "longitude", "founded", "website",
               "categoria", "status", "fetched_at", "evidence")

_CODICE_GB_DA_STOCK = {
    "Private Limited Company": "ltd",
    "Public Limited Company": "plc",
    "Limited Liability Partnership": "llp",
    "PRI/LTD BY GUAR/NSC (Private, limited by guarantee, no share capital)":
        "private-limited-guarant-nsc",
    "PRI/LBG/NSC (Private, Limited by guarantee, no share capital, use of 'Limited' exemption)":
        "private-limited-guarant-nsc-limited-exemption",
    "Community Interest Company": "community-interest-company",
    "Registered Society": "registered-society-non-jurisdictional",
}
_FASCIA_A_TRANCHE = {v[0]: k for k, v in ri._TRANCHE.items()}
_PERSONA_FISICA_FR_RX = re.compile(r"^[A-ZÀ-Ü' -]+,\s*[A-ZÀ-Ü' -]+$")


def risolvi_file(nome: str, override: str | None = None,
                 dati_dir: str | None = None) -> Path:
    if override:
        p = Path(override)
        if not p.is_file():
            raise SystemExit(f"file non trovato: {p}")
        return p
    candidati = []
    if dati_dir:
        candidati.append(Path(dati_dir) / nome)
    candidati.extend([DATI_REPO / nome, DATI_LOG / nome])
    for p in candidati:
        if p.is_file():
            return p
    raise SystemExit(f"manca {nome}: cercato in {', '.join(str(p) for p in candidati)}")


def leggi_tsv(percorso: Path) -> list[dict]:
    with open(percorso, encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def _data_registro(v: str | None) -> str | None:
    s = (v or "").strip()[:10]
    if re.fullmatch(r"\d{4}", s):
        return f"{s}-01-01"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            dt.date.fromisoformat(s)
            return s
        except ValueError:
            return None
    return None


def motivo_persona_fisica(paese: str, stock: dict) -> str | None:
    nat = (stock.get("forma_codice") or "").strip()
    forma = (stock.get("forma") or "").strip().lower()
    nome = (stock.get("nome") or "").strip()
    if paese == "FR":
        if nat.startswith(("1", "2")):
            return f"nature_juridique_{nat}"
        if "entrepreneur individuel" in forma or "indivision" in forma:
            return f"forma_{forma}"
        if _PERSONA_FISICA_FR_RX.match(nome) and not nat:
            return "nome_cognome_senza_forma"
    return None


def scheda_da_stock(paese: str, stock: dict) -> tuple[dict, str | None, int | None, str | None]:
    """Stessa forma delle schede di registri_imprese._gb / _fr.

    Sede, CAP, via e regione vengono SOLO dallo stock di registro: mai da
    PDL, offerte o sito. Ritorna (scheda, settore, dipendenti, fascia).
    """
    if paese == "GB":
        cod = _CODICE_GB_DA_STOCK.get(stock.get("forma_codice") or "",
                                      stock.get("forma_codice") or None)
        forma = ri._TIPI_GB.get(cod or "", stock.get("forma") or cod)
        categoria = None
        dip = fascia = None
    else:
        cod = stock.get("forma_codice") or None
        forma = ri._NATURE_FR.get(cod or "", stock.get("forma") or None)
        categoria = stock.get("categoria") or None
        fascia = stock.get("fascia") or None
        tr = _FASCIA_A_TRANCHE.get(fascia or "")
        dip = ri._TRANCHE[tr][1] if tr else None
    scheda = ri._scheda(
        legal_name=stock.get("nome") or None,
        registro_id=stock.get("numero") or None,
        legal_form_code=cod,
        legal_form=forma,
        street=stock.get("via") or None,
        postal_code=stock.get("cap") or None,
        city=stock.get("comune") or None,
        region=stock.get("region") or None,
        country=paese,
        founded=_data_registro(stock.get("inizio")),
        website=None,
        categoria=categoria,
        status="active",
    )
    settore = ri._nace(stock.get("codice_attivita") or stock.get("nace"))
    return scheda, settore, dip, fascia


def carica_stock(percorso: Path) -> dict[tuple[str, str], dict]:
    out = {}
    for r in leggi_tsv(percorso):
        norm = normalize_registry_id(r["paese"], r["numero"])
        if not norm:
            raise SystemExit(f"numero stock non normalizzabile: {r['numero']!r}")
        out[(r["paese"], norm[1])] = r
    return out


def carica_risolti(candidati_path: Path, omonimi_path: Path,
                   stock_path: Path) -> tuple[dict[str, dict], dict]:
    """944 CONFERMATA + 105 omonimi CONFERMATA meno ARBURG -> 978 golden distinti."""
    stock_map = carica_stock(stock_path)
    cand = {r["golden_id"]: r for r in leggi_tsv(candidati_path)
            if r["classe"] == "CONFERMATA"}
    omo = {r["golden_id"]: r for r in leggi_tsv(omonimi_path)
           if r["risolto"] == "True" and r["classe"] == "CONFERMATA"}
    cand.pop(ARBURG_GOLDEN_ID, None)
    omo.pop(ARBURG_GOLDEN_ID, None)

    risolti: dict[str, dict] = {}
    escluse_pf: list[dict] = []
    senza_stock: list[str] = []
    for gid in sorted(set(cand) | set(omo)):
        rc, ro = cand.get(gid), omo.get(gid)
        paese = (rc or ro)["paese"]
        num_c = normalize_registry_id(paese, rc["numero"])[1] if rc else None
        num_o = normalize_registry_id(paese, ro["numero_scelto"])[1] if ro else None
        if num_c and num_o and num_c != num_o:
            raise SystemExit(f"disaccordo candidati/omonimi per {gid}: {num_c} vs {num_o}")
        numero = num_c or num_o
        stock = stock_map.get((paese, numero))
        if stock is None:
            senza_stock.append(gid)
            continue
        motivo_pf = motivo_persona_fisica(paese, stock)
        if motivo_pf:
            escluse_pf.append({"golden_id": gid, "company": (rc or ro)["company"],
                               "numero": numero, "motivo": motivo_pf})
            continue
        scheda, settore, dip, fascia = scheda_da_stock(paese, stock)
        prove: list[dict] = []
        viste = set()
        for fonte_r in (rc, ro):
            if not fonte_r:
                continue
            for p in json.loads(fonte_r.get("prove") or "[]"):
                chiave = (p.get("codice"), p.get("fonte_prova"))
                if chiave not in viste:
                    viste.add(chiave)
                    prove.append(p)
        if ri._forma_estera_indice(paese, (rc or ro)["company"]) or ri._forma_estera_indice(
                paese, stock.get("nome") or ""):
            escluse_pf.append({"golden_id": gid, "company": (rc or ro)["company"],
                               "numero": numero, "motivo": "forma_giuridica_estera_R2"})
            continue
        gruppo = ("candidati+omonimi" if rc and ro else
                  "candidati" if rc else "omonimi")
        evidence = {
            "merge": MARCATORE,
            MARCATORE: True,
            "gruppo": gruppo,
            "golden_id": gid,
            "prove": prove,
            "controprove": json.loads((rc or ro).get("controprove") or "[]"),
            "stock": {"fonte": FONTI_UKFR[paese], "snapshot": "2026-12-16",
                      "nome": stock.get("nome")},
        }
        risolti[gid] = {
            "golden_id": gid,
            "paese": paese,
            "fonte": FONTI_UKFR[paese],
            "company": (rc or ro)["company"],
            "numero": numero,
            "gruppo": gruppo,
            "is_omonimo": ro is not None,
            "scheda": scheda,
            "settore": settore,
            "dipendenti": dip,
            "fascia": fascia,
            "evidence": evidence,
            "prove": prove,
        }
    info = {
        "candidati_confermati": len(cand),
        "omonimi_confermati": len(omo),
        "in_comune": len(set(cand) & set(omo)),
        "escluse_persone_fisiche_o_r2": escluse_pf,
        "senza_stock": senza_stock,
    }
    return risolti, info


def mappa_tenant(c, golden_ids: list[str]) -> tuple[dict[str, list[tuple[str, str]]], dict[str, dict]]:
    if not golden_ids:
        return {}, {}
    righe = c.execute(
        "SELECT golden_id::text, ats_company_id::text, link_status "
        "FROM company_entity_members WHERE golden_id::text = ANY(%s) "
        "AND ats_company_id IS NOT NULL ORDER BY golden_id, ats_company_id",
        (sorted(golden_ids),)).fetchall()
    g2c: dict[str, list[tuple[str, str]]] = {}
    for gid, cid, stato in righe:
        g2c.setdefault(gid, []).append((cid, stato))
    cids = sorted({cid for v in g2c.values() for cid, _ in v})
    comp = {}
    colonne = ("id", "platform_id", "slug", "company_name", "country",
               "reg_source", "industry_reg", "employees_reg",
               "employees_reg_band", "reg_checked_at", "dettagli_at")
    if cids:
        for r in c.execute(
                "SELECT id::text, platform_id, slug, company_name, country, "
                "reg_source, industry_reg, employees_reg, employees_reg_band, "
                "reg_checked_at, dettagli_at FROM ats_companies "
                "WHERE id::text = ANY(%s)", (cids,)).fetchall():
            comp[r[0]] = dict(zip(colonne, r))
    return g2c, comp


def rinfresca_dettagli_registro(c, company_ids: list[str]) -> int:
    """Ricalcola i campi di registro in aziende_dettagli con SQL_REGISTRO e dipendenti().

    Marca anche dettagli_at = NULL su ats_companies cosi' il passo delle 07:40
    ricostruisce per intero la scheda (sedi, descrizione, keywords).
    """
    if not company_ids:
        return 0
    aggiornati = 0
    for cid in sorted(set(company_ids)):
        ac = c.execute(
            "SELECT employees_reg, employees_site, employees_self, employees_wd, "
            "employees_reg_band, country, pdl_size, pdl_founded "
            "FROM ats_companies WHERE id = %s::uuid", (cid,)).fetchone()
        if not ac:
            continue
        e_reg, e_site, e_self, e_wd, band, paese, pdl_size, pdl_founded = ac
        det = c.execute(
            "SELECT locations, hq_da FROM aziende_dettagli WHERE company_id = %s::uuid",
            (cid,)).fetchone()
        if det is None:
            c.execute("UPDATE ats_companies SET dettagli_at = NULL WHERE id = %s::uuid", (cid,))
            continue
        locations, hq_da_prec = det
        registri = c.execute(ad.SQL_REGISTRO, (cid,)).fetchall()
        reg = dict(zip(("fonte", "legal_name", "legal_form", "legal_form_code", "registro_id",
                        "street", "postal_code", "city", "region", "country",
                        "latitude", "longitude", "founded", "website", "categoria"),
                       registri[0])) if registri else {}
        categoria = next((r[14] for r in registri if r[14]), None)
        best, _dip_da, portata, size, size_da = ad.dipendenti(
            e_reg, e_site, e_self, e_wd, band, categoria, pdl_size)
        if reg.get("founded"):
            fondata, fondata_da = reg["founded"], reg["fonte"]
        elif pdl_founded and str(pdl_founded).strip()[:4].isdigit():
            fondata, fondata_da = f"{str(pdl_founded).strip()[:4]}-01-01", "pdl (free dataset, solo anno)"
        else:
            fondata, fondata_da = None, None

        nuovo_hq = None
        if reg.get("city") or reg.get("street"):
            nuovo_hq = {
                "country": reg.get("country") or paese, "state": reg.get("region"),
                "city": reg.get("city"), "street": reg.get("street"),
                "zipcode": reg.get("postal_code"), "full_address": ad._indirizzo_intero(reg),
                "lat": reg.get("latitude"), "lon": reg.get("longitude"), "da": reg["fonte"],
            }
        elif (hq_da_prec or "").split("+")[0] in ri._FONTI_REGISTRO_NAZIONALI:
            locs = locations if isinstance(locations, list) else json.loads(locations or "[]")
            if locs:
                nuovo_hq = {"country": locs[0].get("country") or paese, "state": locs[0].get("state"),
                            "city": locs[0].get("city"), "street": None, "zipcode": None,
                            "full_address": None, "lat": None, "lon": None, "da": "offerte"}
            else:
                nuovo_hq = {"country": None, "state": None, "city": None, "street": None,
                            "zipcode": None, "full_address": None, "lat": None, "lon": None, "da": None}
        if nuovo_hq is not None:
            c.execute(
                "UPDATE aziende_dettagli SET size_range=%s, size_da=%s, employees_best=%s, "
                "employees_scope=%s, hq_country=%s, hq_state=%s, hq_city=%s, hq_street=%s, "
                "hq_zipcode=%s, hq_full_address=%s, hq_da=%s, hq_latitude=%s, hq_longitude=%s, "
                "legal_name=%s, legal_form=%s, legal_form_code=%s, registration_id=%s, "
                "founded=%s, founded_da=%s, calcolato_at=now() WHERE company_id=%s::uuid",
                (size, size_da, best, portata, nuovo_hq["country"], nuovo_hq["state"],
                 nuovo_hq["city"], nuovo_hq["street"], nuovo_hq["zipcode"],
                 nuovo_hq["full_address"], nuovo_hq["da"], nuovo_hq["lat"], nuovo_hq["lon"],
                 reg.get("legal_name"), reg.get("legal_form"), reg.get("legal_form_code"),
                 reg.get("registro_id"), fondata, fondata_da, cid))
        else:
            c.execute(
                "UPDATE aziende_dettagli SET size_range=%s, size_da=%s, employees_best=%s, "
                "employees_scope=%s, legal_name=%s, legal_form=%s, legal_form_code=%s, "
                "registration_id=%s, founded=%s, founded_da=%s, calcolato_at=now() "
                "WHERE company_id=%s::uuid",
                (size, size_da, best, portata, reg.get("legal_name"), reg.get("legal_form"),
                 reg.get("legal_form_code"), reg.get("registro_id"), fondata, fondata_da, cid))
        c.execute("UPDATE ats_companies SET dettagli_at = NULL WHERE id = %s::uuid", (cid,))
        aggiornati += 1
    return aggiornati


def salva_backup(dati: dict, backup_dir: str, operazione: str, extra: dict) -> str:
    base = Path(backup_dir)
    if str(base).startswith(str(VOLUME_BACKUP)) and not VOLUME_BACKUP.is_mount():
        raise SystemExit(f"volume di backup non montato: {VOLUME_BACKUP}")
    base.mkdir(parents=True, exist_ok=True)
    marca = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    percorso = base / f"{operazione}-{marca}-{os.getpid()}.jsonl.gz"
    manifest = {"tipo": "manifest", "operazione": operazione,
                "creato_at": dt.datetime.now(dt.UTC).isoformat(),
                "marcatore": MARCATORE, **extra}
    fd = os.open(percorso, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
            def scrivi(obj):
                gz.write((json.dumps(obj, ensure_ascii=False, default=str) + "\n").encode())

            scrivi(manifest)
            for tabella, voci in dati.items():
                for voce in voci:
                    scrivi({"tabella": tabella, **voce})
            gz.flush()
            os.fsync(raw.fileno())
        os.chmod(percorso, 0o600)
    except Exception:
        percorso.unlink(missing_ok=True)
        raise
    return str(percorso)


def leggi_backup(percorso: str) -> tuple[dict, dict[str, list[dict]]]:
    manifest = {}
    righe: dict[str, list[dict]] = {}
    with gzip.open(percorso, "rt", encoding="utf-8") as f:
        for linea in f:
            o = json.loads(linea)
            if o.get("tipo") == "manifest":
                manifest = o
            else:
                righe.setdefault(o["tabella"], []).append(o)
    return manifest, righe


_JSONB_COLS = frozenset({"evidence", "value_json", "locations", "external_urls", "keywords"})


def _adatta(k: str, v):
    from psycopg.types.json import Jsonb
    if k in _JSONB_COLS and v is not None:
        return Jsonb(v)
    return v


def _valori_ripristino(tabella: str, row: dict, pk: tuple[str, ...]) -> tuple[str, list]:
    colonne = [k for k in row if k not in ("tableoid", "xmin", "cmin", "ctid")]
    if tabella == "aziende_registro":
        colonne = [k for k in COLONNE_REG if k in row]
    sets = ", ".join(f"{k} = EXCLUDED.{k}" for k in colonne if k not in pk)
    segnaposto = ", ".join(f"%s{'::jsonb' if k in _JSONB_COLS else ''}" for k in colonne)
    conflitto = ", ".join(pk)
    azione = f"DO UPDATE SET {sets}" if sets else "DO NOTHING"
    return (f"INSERT INTO {tabella} ({', '.join(colonne)}) VALUES ({segnaposto}) "
            f"ON CONFLICT ({conflitto}) {azione}"), [_adatta(k, row.get(k)) for k in colonne]


def annulla_backup(dsn: str, percorso: str, lock_timeout: str = "3s") -> dict:
    import psycopg

    manifest, righe = leggi_backup(percorso)
    pk_per_tabella = {
        "aziende_registro": ("company_id", "fonte"),
        "ats_companies": ("id",),
        "aziende_dettagli": ("company_id",),
        "company_claims": ("claim_id",),
    }
    ripristinate = {}
    with psycopg.connect(dsn, autocommit=False,
                         options=f"-c lock_timeout={lock_timeout} -c statement_timeout=120s") as c:
        for tabella in ("company_claims", "aziende_dettagli", "ats_companies", "aziende_registro"):
            voci = righe.get(tabella, [])
            pk = pk_per_tabella[tabella]
            n_tab = 0
            for i in range(0, len(voci), LOTTO):
                for voce in voci[i:i + LOTTO]:
                    azione = voce["azione"]
                    if azione == "insert":
                        dopo = voce["dopo"]
                        cond = " AND ".join(f"{k} IS NOT DISTINCT FROM %s" for k in pk)
                        cur = c.execute(f"DELETE FROM {tabella} WHERE {cond}",
                                        [dopo.get(k) for k in pk])
                        n_tab += cur.rowcount
                    elif azione == "delete":
                        sql, params = _valori_ripristino(tabella, voce["prima"], pk)
                        c.execute(sql, params)
                        n_tab += 1
                    elif azione == "update":
                        prima = voce["prima"]
                        colonne = [k for k in prima if k not in pk]
                        sets = ", ".join(f"{k} = %s{'::jsonb' if k in _JSONB_COLS else ''}"
                                         for k in colonne)
                        cond = " AND ".join(f"{k} = %s" for k in pk)
                        cur = c.execute(
                            f"UPDATE {tabella} SET {sets} WHERE {cond}",
                            [_adatta(k, prima[k]) for k in colonne] + [prima[k] for k in pk])
                        n_tab += cur.rowcount
            ripristinate[tabella] = n_tab
        c.commit()
    with psycopg.connect(dsn, autocommit=True) as verifica:
        verifica.execute("SELECT 1")
    return {"backup": percorso, "operazione": manifest.get("operazione"),
            "ripristinate": ripristinate}
