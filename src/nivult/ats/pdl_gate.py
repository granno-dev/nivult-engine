"""Cancello unico in lettura per i valori PDL (Strada 2, 13/12/2026).

Ogni percorso che oggi porta dati PDL nei Golden o negli export (claim diretti
del build, specchi `ats`/`company_domains`, export legacy `aziende-segnali`,
export shadow e `/v1/companies`) consulta questo cancello: un valore PDL puo'
essere usato SOLO se la coppia `(golden_id, dominio)` e' `accettato` in
`pdl_match_candidates` (marcatore `merge='pdl:merge'`, confidence > 0) E non e'
nella lista di esclusioni puntuali versionata `pdl_esclusioni.json`.

Fail-closed: se la tabella `pdl_match_candidates` non esiste o e' vuota,
nessun valore PDL passa. Nessuna scrittura sulle tabelle sorgente.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nivult.domain_guard import normalize_company_domain

ESCLUSIONI_PATH = Path(__file__).with_name("pdl_esclusioni.json")
MERGE_MARKER = "pdl:merge"
FONTE_PDL = "People Data Labs, Free Company Dataset, CC BY 4.0"
FONTE_PDL_LEGACY = "pdl (free dataset)"

QUERY_CANDIDATI = """
    SELECT golden_id::text AS golden_id, dominio, pdl_id, nome, status, motivo,
           confidence, fascia_pdl_esclusa, linkedin_escluso,
           controprova_identita, paesi_offerte, hash_piano,
           evidence::text AS evidence, fonte, merge
      FROM pdl_match_candidates
"""

QUERY_MEMBRI_ATS = """
    SELECT ats_company_id::text AS ats_company_id, golden_id::text AS golden_id
      FROM company_entity_members
     WHERE ats_company_id IS NOT NULL AND link_status = 'active'
"""


def norm_dominio(dominio: Any) -> str | None:
    if dominio is None:
        return None
    grezzo = str(dominio).strip()
    if not grezzo:
        return None
    return normalize_company_domain(grezzo) or grezzo.casefold()


def parse_bool(value: Any) -> bool:
    """Booleano da CSV/JSON/DB: la stringa 'False' (come legge DuckDB
    `all_varchar=true`) vale False, mai `bool('False') == True`."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().casefold() in {"true", "t", "1", "si", "yes"}


def carica_esclusioni(path: Path | str | None = None) -> list[dict[str, Any]]:
    percorso = Path(path) if path is not None else ESCLUSIONI_PATH
    dati = json.loads(percorso.read_text(encoding="utf-8"))
    if not isinstance(dati, dict) or not isinstance(dati.get("esclusioni"), list):
        raise TypeError(f"lista esclusioni PDL non valida: {percorso}")
    out: list[dict[str, Any]] = []
    for voce in dati["esclusioni"]:
        if not isinstance(voce, dict):
            raise TypeError(f"voce esclusione PDL non valida: {voce!r}")
        dominio = norm_dominio(voce.get("dominio"))
        golden_id = str(voce.get("golden_id") or "").strip() or None
        if not dominio and not golden_id:
            raise ValueError(f"esclusione PDL senza dominio ne' golden_id: {voce!r}")
        if not str(voce.get("motivo") or "").strip() or not str(voce.get("fonte") or "").strip():
            raise ValueError(f"esclusione PDL senza motivo/fonte: {voce!r}")
        out.append({
            **voce,
            "dominio": dominio,
            "golden_id": golden_id,
            "pdl_id": str(voce.get("pdl_id") or "").strip() or None,
        })
    return out


def trova_esclusione(
    esclusioni: Iterable[Mapping[str, Any]], *,
    dominio: Any = None, golden_id: Any = None, pdl_id: Any = None,
) -> dict[str, Any] | None:
    dom = norm_dominio(dominio)
    gid = str(golden_id or "").strip()
    pid = str(pdl_id or "").strip()
    for voce in esclusioni:
        if voce.get("dominio") and voce["dominio"] != dom:
            continue
        if voce.get("golden_id") and voce["golden_id"] != gid:
            continue
        if voce.get("pdl_id") and voce["pdl_id"] != pid:
            continue
        return dict(voce)
    return None


def coppia_ammessa(
    *, status: Any, merge: Any = MERGE_MARKER, confidence: Any = 1.0,
    dominio: Any = None, golden_id: Any = None, pdl_id: Any = None,
    esclusioni: Iterable[Mapping[str, Any]] = (),
) -> tuple[bool, str | None]:
    esclusa = trova_esclusione(
        esclusioni, dominio=dominio, golden_id=golden_id, pdl_id=pdl_id)
    if esclusa is not None:
        return False, "esclusione_puntuale"
    if str(merge or "") != MERGE_MARKER:
        return False, "merge_non_pdl"
    if str(status or "") != "accettato":
        return False, str(status or "non_accettato")
    if confidence is not None and str(confidence).strip() != "":
        try:
            if float(confidence) <= 0:
                return False, "confidence_nulla"
        except (TypeError, ValueError):
            return False, "confidence_non_valida"
    if not str(golden_id or "").strip() or not norm_dominio(dominio):
        return False, "chiave_mancante"
    return True, None


@dataclass(frozen=True, slots=True)
class DecisioneTenant:
    ammesso: bool
    golden_id: str | None
    dominio: str | None
    motivo: str | None = None
    fascia_pdl_esclusa: bool = False
    linkedin_escluso: bool = False


@dataclass(slots=True)
class CancelloPdl:
    presente: bool
    ammessi: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    tenant_a_golden: dict[str, str] = field(default_factory=dict)
    esclusioni_applicate: int = 0
    esclusioni: list[dict[str, Any]] = field(default_factory=list)
    domini_con_paese_pdl: set[str] = field(default_factory=set)

    @property
    def domini_ammessi(self) -> set[str]:
        return {dom for (_gid, dom) in self.ammessi}

    @property
    def golden_ammessi(self) -> set[str]:
        return {gid for (gid, _dom) in self.ammessi}

    @classmethod
    def da_righe(
        cls, righe: Iterable[Mapping[str, Any]], *,
        membri: Iterable[Mapping[str, Any]] = (),
        esclusioni: Iterable[Mapping[str, Any]] | None = None,
        presente: bool = True,
        domini_con_paese_pdl: Iterable[str] | None = None,
    ) -> CancelloPdl:
        lista_escl = list(esclusioni) if esclusioni is not None else carica_esclusioni()
        ammessi: dict[tuple[str, str], dict[str, Any]] = {}
        n_escl = 0
        for riga in righe:
            gid = str(riga.get("golden_id") or "").strip()
            dom = norm_dominio(riga.get("dominio"))
            ok, motivo = coppia_ammessa(
                status=riga.get("status"), merge=riga.get("merge"),
                confidence=riga.get("confidence"), dominio=dom,
                golden_id=gid, pdl_id=riga.get("pdl_id"), esclusioni=lista_escl,
            )
            if not ok:
                if motivo == "esclusione_puntuale":
                    n_escl += 1
                continue
            chiave = (gid, dom)
            if chiave in ammessi:
                raise ValueError(f"coppia PDL accettata duplicata: {chiave}")
            ammessi[chiave] = {
                "golden_id": gid,
                "dominio": dom,
                "dominio_pdl": str(riga.get("dominio") or "").strip(),
                "pdl_id": riga.get("pdl_id"),
                "nome": riga.get("nome"),
                "fascia_pdl_esclusa": parse_bool(riga.get("fascia_pdl_esclusa")),
                "linkedin_escluso": parse_bool(riga.get("linkedin_escluso")),
                "controprova_identita": riga.get("controprova_identita"),
                "paesi_offerte": riga.get("paesi_offerte"),
                "hash_piano": riga.get("hash_piano"),
                "fonte": riga.get("fonte") or FONTE_PDL,
            }
        mappa_membri = {
            str(m["ats_company_id"]): str(m["golden_id"])
            for m in membri
            if m.get("ats_company_id") and m.get("golden_id")
        }
        return cls(
            presente=presente, ammessi=ammessi, tenant_a_golden=mappa_membri,
            esclusioni_applicate=n_escl, esclusioni=lista_escl,
            domini_con_paese_pdl=set(domini_con_paese_pdl or ()),
        )

    @classmethod
    def da_connessione(
        cls, conn, *, esclusioni: Iterable[Mapping[str, Any]] | None = None,
    ) -> CancelloPdl:
        lista_escl = list(esclusioni) if esclusioni is not None else carica_esclusioni()
        if not hasattr(conn, "cursor"):
            return cls(presente=False, esclusioni=lista_escl)
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.pdl_match_candidates')")
            reg = cur.fetchall()
            presente = bool(reg) and reg[0][0] is not None
            if not presente:
                return cls(presente=False, esclusioni=lista_escl)
            cur.execute(QUERY_CANDIDATI)
            righe = [dict(zip([d[0] for d in cur.description], r, strict=True))
                     for r in cur.fetchall()]
            cur.execute(QUERY_MEMBRI_ATS)
            membri = [dict(zip([d[0] for d in cur.description], r, strict=True))
                      for r in cur.fetchall()]
        return cls.da_righe(righe, membri=membri, esclusioni=lista_escl, presente=True)

    def per_tenant(
        self, ats_company_id: Any, *, site_domain: Any = None, logo_domain: Any = None,
    ) -> DecisioneTenant:
        if not self.presente:
            return DecisioneTenant(False, None, norm_dominio(site_domain or logo_domain),
                                   "tabella_assente")
        gid = self.tenant_a_golden.get(str(ats_company_id or ""))
        dom = norm_dominio(site_domain or logo_domain)
        if not gid:
            return DecisioneTenant(False, None, dom, "senza_golden_attivo")
        voce = self.ammessi.get((gid, dom)) if dom else None
        if voce is None:
            return DecisioneTenant(False, gid, dom, "coppia_non_guardata")
        return DecisioneTenant(
            True, gid, dom, None,
            fascia_pdl_esclusa=voce["fascia_pdl_esclusa"],
            linkedin_escluso=voce["linkedin_escluso"],
        )

    def riepilogo(self) -> dict[str, Any]:
        return {
            "tabella_presente": self.presente,
            "coppie_ammesse": len(self.ammessi),
            "golden_ammessi": len(self.golden_ammessi),
            "domini_ammessi": len(self.domini_ammessi),
            "tenant_mappati": len(self.tenant_a_golden),
            "esclusioni_lista": len(self.esclusioni),
            "esclusioni_applicate": self.esclusioni_applicate,
        }
