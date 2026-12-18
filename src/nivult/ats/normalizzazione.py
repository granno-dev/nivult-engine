"""Proiezioni deterministiche condivise da backfill, export e API live."""
from __future__ import annotations

import re
import sqlite3
import threading
from collections import OrderedDict

from .classificatore_veloce import FAMIGLIE
from .domini import normalizza_dominio
from .enums import (
    normalizza_employment,
    normalizza_remote,
    normalizza_seniority,
    normalizza_source_type,
)
from .geonames import (
    _RESIDUO_MICRO,
    GeoResult,
    _chiave,
    resolver_globale,
    risolvi,
    risolvi_con_evidenza,
    risolvi_paese,
    snapshot_configurato,
)
from .testo import pulito
from .titoli import pulisci as pulisci_titolo

_FAMIGLIE = {nome.casefold(): nome for nome in FAMIGLIE}
_PLACEHOLDER = re.compile(
    r"^\s*(?:remote|hybrid|worldwide|multiple\s+locations?|2\s+locations?)\s*$",
    re.IGNORECASE,
)


def titolo_pubblico(titolo, url) -> str:
    return pulito(pulisci_titolo(titolo, url))


def categoria_canonica(valore) -> str | None:
    if not isinstance(valore, str):
        return None
    return _FAMIGLIE.get(valore.strip().casefold())


def organico_valido(valore, *, massimo: int = 10_000_000) -> int | None:
    if isinstance(valore, bool) or valore is None:
        return None
    try:
        numero = int(valore)
    except (TypeError, ValueError, OverflowError):
        return None
    return numero if 1 <= numero <= massimo else None


def remote_da_localita(location, attuale=None) -> str | None:
    testo = str(location or "").casefold()
    if "hybrid" in testo:
        return "hybrid"
    if any(termine in testo for termine in ("remote", "worldwide", "multiple locations")):
        return "remote"
    return normalizza_remote(attuale)


def _testo_raw(valore) -> str | None:
    if isinstance(valore, str):
        v = valore.strip()
        return v or None
    if isinstance(valore, dict):
        for k in ("id", "code", "iso3166", "iso2", "name"):
            v = valore.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return None


def _da_indirizzo(addr) -> tuple[str | None, str | None, str | None]:
    if not isinstance(addr, dict):
        return None, None, None
    return (_testo_raw(addr.get("addressCountry")),
            _testo_raw(addr.get("addressRegion")) or _testo_raw(addr.get("addressState")),
            _testo_raw(addr.get("addressLocality")) or _testo_raw(addr.get("city")))


def geo_dichiarata_raw(raw) -> tuple[str | None, str | None, str | None]:
    """(paese, stato, citta') dichiarati dal feed nel payload grezzo, se presenti.

    Copre JSON-LD/microdata (`jobLocation`, `address.postalAddress`, `_jobposting`),
    BambooHR (`atsLocation`), Workable (`countryCode`/`country`, `state`, `locations`),
    SmartRecruiters/Breezy (`location.country`/`state`/`region`), Ashby (`address`),
    Oracle (`workLocation`), Recruiterbox/Lever (`country`, `state`, `city`).
    """
    if not isinstance(raw, dict):
        return None, None, None
    jp = raw.get("_jobposting")
    if isinstance(jp, dict):
        p, s, c = geo_dichiarata_raw(jp)
        if p or s or c:
            return p, s, c
    for chiave in ("jobLocation", "workLocation"):
        nodo = raw.get(chiave)
        if isinstance(nodo, dict):
            nodo = [nodo]
        if isinstance(nodo, list):
            for p in nodo:
                if not isinstance(p, dict):
                    continue
                if chiave == "workLocation":
                    paese = _testo_raw(p.get("Country"))
                    stato = _testo_raw(p.get("Region2")) or _testo_raw(p.get("Region1"))
                    citta = _testo_raw(p.get("TownOrCity"))
                    if paese or stato or citta:
                        return paese, stato, citta
                    continue
                addr = p.get("address") if isinstance(p.get("address"), dict) else p
                paese, stato, citta = _da_indirizzo(addr)
                if paese or stato or citta:
                    return paese, stato, citta
    addr = raw.get("address")
    if isinstance(addr, dict):
        postal = addr.get("postalAddress") if isinstance(addr.get("postalAddress"), dict) else addr
        paese, stato, citta = _da_indirizzo(postal)
        if paese or stato or citta:
            return paese, stato, citta
    ats_loc = raw.get("atsLocation")
    if isinstance(ats_loc, dict):
        paese = _testo_raw(ats_loc.get("country"))
        stato = _testo_raw(ats_loc.get("state")) or _testo_raw(ats_loc.get("province"))
        citta = _testo_raw(ats_loc.get("city"))
        if paese or stato or citta:
            return paese, stato, citta
    loc = raw.get("location")
    if isinstance(loc, dict):
        paese = _testo_raw(loc.get("country")) or _testo_raw(loc.get("countryCode"))
        stato = _testo_raw(loc.get("state")) or _testo_raw(loc.get("region"))
        citta = _testo_raw(loc.get("city"))
        if paese or stato or citta:
            return paese, stato, citta
    locs = raw.get("locations")
    if isinstance(locs, list) and locs and isinstance(locs[0], dict):
        primo = locs[0]
        paese = _testo_raw(primo.get("country")) or _testo_raw(primo.get("countryCode"))
        stato = _testo_raw(primo.get("region")) or _testo_raw(primo.get("state"))
        citta = _testo_raw(primo.get("city"))
        if paese or stato or citta:
            return paese, stato, citta
    paese = (_testo_raw(raw.get("countryCode")) or _testo_raw(raw.get("country"))
             or _testo_raw(raw.get("addressCountry")))
    stato = _testo_raw(raw.get("state")) or _testo_raw(raw.get("region"))
    citta = _testo_raw(raw.get("city"))
    return paese, stato, citta


def _paese_valido(valore: str | None) -> bool:
    if not valore:
        return False
    esito = risolvi_paese(valore)
    return esito is not None and esito.status == "resolved"


def geografia_pubblica(
        location=None, country=None, state=None, city=None, *,
        raw=None, export: bool = False) -> dict[str, object]:
    if snapshot_configurato():
        feed_country, feed_state, feed_city = geo_dichiarata_raw(raw)
        resolver = resolver_globale()
        if (feed_country and resolver is not None
                and re.fullmatch(r"[A-Za-z]{2}", feed_country.strip())
                and resolver._suddivisioni_da_codice(feed_country.strip(), "US")):
            chiave_loc = f" {_chiave(location or '')} "
            if ("united states" in chiave_loc or " usa " in chiave_loc
                    or (feed_state
                        and _chiave(feed_state) == _chiave(feed_country))):
                # Il «paese» del feed coincide con la sigla di uno stato USA
                # gia' presente nel testo o nello stato del feed: e' una
                # sigla di stato, non un paese (A4: «Boston Massachusetts
                # United States of» con feed «MA» resta US, non Marocco).
                feed_country = None
        if _paese_valido(feed_country):
            feed_cc = risolvi_paese(feed_country).country
            risultato, _ = risolvi_con_evidenza(
                location or feed_city or city, country=feed_country,
                state=feed_state or state, city=feed_city or city,
                country_dichiarato=True, state_dichiarato=bool(feed_state),
                export=export)
            motivo = getattr(risultato, "motivo_salto", None) if risultato is not None else None
            if (risultato is not None and risultato.status == "unresolved"
                    and feed_state and not motivo):
                senza_stato, _ = risolvi_con_evidenza(location or feed_city or city,
                                                      export=export)
                if (senza_stato is not None and senza_stato.status == "resolved"
                        and senza_stato.country != feed_cc):
                    risultato, _ = risolvi_con_evidenza(
                        location or feed_city or city, state=feed_state,
                        city=feed_city or city, export=export)
                else:
                    risultato = risolvi(location or feed_city or city,
                                        country=feed_country, city=feed_city or city,
                                        export=export)
        else:
            # D1/D4: prima il testo libero da solo (prova esplicita), poi —
            # solo se non risolve — il vincolo del paese storico. Così
            # «Philadelphia PA» con paese storico PA va negli US (la città è
            # prova esplicita) invece di restare Panama per fallback.
            testo_loc = location or city
            stato_loc = None if location else state
            risultato, evidenza = risolvi_con_evidenza(testo_loc, state=stato_loc, city=city,
                                                       export=export)
            paese_noto = risolvi_paese(country).country if _paese_valido(country) else None
            if risultato is None or risultato.status != "resolved":
                if paese_noto is not None and not getattr(
                        risultato, "motivo_salto", None):
                    vincolato = risolvi(testo_loc, country=country, state=state, city=city,
                                        export=export)
                    if vincolato is not None and vincolato.status == "resolved":
                        risultato = vincolato
            elif (paese_noto in _RESIDUO_MICRO and risultato.country != paese_noto
                    and (evidenza or "") == "citta" and risultato.city):
                # D4.2: micro-territorio storico sfidato solo da una cittadina
                # omonima (nome con 2+ riscontri in GeoNames): resta (non si
                # azzera) e la riparazione lo conta. Un nome unico al mondo
                # («Saint-Jean-des-Mauvrets», «Castelnuovo») è prova piena.
                # Vale solo per località a segmento singolo: con piu'
                # segmenti (provincia + CAP espliciti, «Kingston, ON K7M 7G2»)
                # la prova testuale vince sul micro-territorio (D, campione 4).
                resolver = resolver_globale()
                righe = (resolver._citta_righe(risultato.city, None, None)
                         if resolver is not None else [])
                n_seg = (len(resolver._segmenti(str(testo_loc or "")))
                         if resolver is not None else 0)
                if len(righe) > 1 and n_seg <= 1:
                    vincolato = risolvi(testo_loc, country=country, state=state, city=city,
                                        export=export)
                    if vincolato is not None and vincolato.status == "resolved":
                        risultato = vincolato
        if risultato is None:
            risultato = GeoResult()
        if (risultato.status != "resolved" and feed_country and feed_state
                and _paese_valido(feed_country) and resolver is not None
                and resolver._stato(feed_state, risolvi_paese(feed_country).country) is None):
            # Regione del feed assente da GeoNames admin1 (contea inglese:
            # Oxfordshire, Nottinghamshire): se il testo non nomina un altro
            # paese, paese = feed e regione = la stringa dichiarata (C,
            # campione 4: Caversham GB/Oxfordshire, Forest Town GB).
            feed_cc = risolvi_paese(feed_country).country
            menzionati = resolver._paesi_menzionati(
                resolver._segmenti(str(location or "")), export=export)
            stati_feed = resolver._stati(feed_state)
            if (not menzionati or menzionati <= {feed_cc}) and (
                    not stati_feed
                    or all(s["country"] == feed_cc for s in stati_feed)):
                risultato = GeoResult(country=feed_cc,
                                      state=feed_state.strip() or None,
                                      status="resolved")
        return {
            "country": risultato.country,
            "state": risultato.state,
            "city": risultato.city,
            "geoname_id": risultato.geonameid,
            "geo_status": risultato.status,
            "remote_scope": risultato.remote_scope,
            "latitude": risultato.lat,
            "longitude": risultato.lon,
            "conflitto": bool(getattr(risultato, "conflitto", False)),
            "motivo_salto": getattr(risultato, "motivo_salto", None),
        }
    return {
        "country": country,
        "state": state,
        "city": None if _PLACEHOLDER.fullmatch(str(city or location or "")) else city,
        "geoname_id": None,
        "geo_status": "legacy",
        "remote_scope": None,
        "latitude": None,
        "longitude": None,
    }


_MEMO_EXPORT: OrderedDict = OrderedDict()
_MEMO_EXPORT_MAX = 200_000
_MEMO_EXPORT_LOCK = threading.Lock()
# Oltre questi segmenti niente lettura libera: solo il paese DB.
_SEGMENTI_MAX = 12


def _legacy(location, country, state, city) -> dict[str, object]:
    return {
        "country": country,
        "state": state,
        "city": None if _PLACEHOLDER.fullmatch(str(city or location or "")) else city,
        "geoname_id": None,
        "geo_status": "legacy",
        "remote_scope": None,
        "latitude": None,
        "longitude": None,
    }


def geografia_export(
        location=None, country=None, state=None, city=None) -> dict[str, object]:
    """Vedi `_geografia_export_decisa`; in piu' il veto dello state della
    scheda (`_veto_dello_state`). Memo con tetto (LRU) e ripiego senza
    snapshot se la lettura dello snapshot fallisce."""
    if not snapshot_configurato():
        return _legacy(location, country, state, city)
    resolver = resolver_globale()
    # Lo snapshot fa parte della chiave: i test (e un ricaricamento) lo cambiano.
    chiave = (getattr(resolver, "percorso", None), location, country, state, city)
    with _MEMO_EXPORT_LOCK:
        if chiave in _MEMO_EXPORT:
            _MEMO_EXPORT.move_to_end(chiave)
            return dict(_MEMO_EXPORT[chiave])
    try:
        forze: dict = {}
        esito = _geografia_export_decisa(location, country, state, city, forze)
        testo = (str(location or "").strip() or str(city or "").strip())
        if _veto_dello_state(esito, testo, country, state, forze):
            esito = _geo_dict(None, None)
    except (sqlite3.Error, OSError):
        return _legacy(location, country, state, city)
    with _MEMO_EXPORT_LOCK:
        _MEMO_EXPORT[chiave] = esito
        if len(_MEMO_EXPORT) > _MEMO_EXPORT_MAX:
            _MEMO_EXPORT.popitem(last=False)
    return dict(esito)


def _forza_memo(forze: dict | None, testo: str, cc: str) -> tuple[int, int]:
    if forze is None:
        return _forza(testo, cc)
    if cc not in forze:
        forze[cc] = _forza(testo, cc)
    return forze[cc]


def _regione_riconosciuta(state) -> list:
    """Regioni ADM1 (di qualunque paese) che lo state nomina, per esteso o
    come sigla; lista vuota se non e' riconoscibile (contee inglesi)."""
    resolver = resolver_globale()
    nome = str(state or "").strip()
    if resolver is None or not nome:
        return []
    righe = list(resolver._stati(nome) or [])
    if re.fullmatch(r"[A-Za-z]{2,3}", nome):
        righe += list(resolver._suddivisioni_da_codice(nome.upper()) or [])
    return righe


def _veto_dello_state(esito: dict, testo, country, state, forze: dict | None = None) -> bool:
    """Il paese pubblicato e' il DB, sostenuto da un solo toponimo (nessun
    paese o regione nella stringa), e lo state della scheda e' una regione
    riconoscibile ma NON del paese DB («Santa Clara» + California con DB=CU,
    «Dover» + NH con DB=GB): veto, tutto vuoto. Lo state non rovescia e non
    aggiunge prove (puo' venire dal lettore vecchio): toglie soltanto."""
    paese_db = risolvi_paese(country).country if _paese_valido(country) else None
    if (paese_db is None or esito.get("country") != paese_db
            or not str(testo or "").strip() or not str(state or "").strip()):
        return False
    resolver = resolver_globale()
    if resolver is None or len(resolver._segmenti(str(testo))) > _SEGMENTI_MAX:
        return False
    prove, livello = _forza_memo(forze, str(testo).strip(), paese_db)
    if prove > 1 or livello > 1:
        return False
    if _ripete_il_toponimo(state, testo):
        # «Portland» + «Portland Parish», «Lake Mary» + «Mary»: lo state e'
        # una rilettura dello stesso toponimo (lettore vecchio), non una
        # prova indipendente: niente veto.
        return False
    if _sigla_della_regione(state, esito.get("state")):
        # «Bernburg (Saale)» + SA -> Saxony-Anhalt, «Timișoara» + TM ->
        # Timiș County: sigla coerente con la regione della citta' nel DB.
        return False
    resolver = resolver_globale()
    nome = str(state).strip()
    paese_state = resolver._paese(nome) if resolver is not None else None
    if paese_state is not None and paese_state["country"] == paese_db:
        return False  # «Paris» + FR con DB=FR: lo state nomina il paese DB
    citta_state = (resolver._citta(nome, paese_db, None)
                   if resolver is not None else None)
    if citta_state is not None and (citta_state["popolazione"] or 0) >= 100_000:
        # «Bolton» + Manchester: lo state nomina l'area di una grande citta'
        # del paese DB. Una cittadina omonima no («Lincoln» + England con
        # DB=US: England, Arkansas non basta).
        return False
    regioni = _regione_riconosciuta(state)
    if any(r["country"] == paese_db for r in regioni):
        return False
    if not regioni and paese_state is None:
        # State non leggibile (contee inglesi: lo snapshot non ha l'ADM2):
        # se l'unica prova e' una citta' che esiste anche in altri paesi,
        # il paese DB e' incerto («Halifax» + Calderdale con DB=CA).
        return livello == 1 and _toponimo_ambiguo(str(testo).strip(), paese_db)
    # Regione di un altro paese, o territorio per esteso che GeoNames tratta
    # da paese («La Réunion» = RE): contraddice il DB.
    altro_paese = (paese_state is not None and len(nome) > 3
                   and paese_state["country"] != paese_db)
    return bool(regioni) or altro_paese


_PAROLE_REGIONE = frozenset({
    "parish", "department", "departamento", "county", "province", "provincia",
    "district", "region", "state", "of", "the"})


# Una citta' omonima in un altro paese rende ambiguo il toponimo solo se ha
# almeno questa frazione della popolazione di quella nel paese DB
# («Sheffield» GB non e' resa ambigua da Sheffield, Alabama).
_QUOTA_OMONIMI = 0.1


def _toponimo_ambiguo(testo: str, paese_db: str) -> bool:
    resolver = resolver_globale()
    if resolver is None:
        return False
    for seg in resolver._segmenti(testo):
        righe = resolver._citta_righe(seg, None, None) or []
        nel_db = [r for r in righe if r["country"] == paese_db]
        if not nel_db:
            continue
        pop_db = max((r["popolazione"] or 0) for r in nel_db)
        return any(r["country"] != paese_db
                   and (r["popolazione"] or 0) >= _QUOTA_OMONIMI * pop_db
                   for r in righe)
    return False


def _ripete_il_toponimo(state, testo) -> bool:
    chiave_state = " ".join(p for p in _chiave(str(state or "")).split()
                            if p not in _PAROLE_REGIONE)
    chiave_testo = _chiave(str(testo or ""))
    if not chiave_state or not chiave_testo:
        return False
    resolver = resolver_globale()
    if resolver is not None and any(
            _chiave(r["nome"]) == _chiave(str(state))
            for r in resolver._stati(str(testo).strip()) or []):
        # La localita' stessa e' (alias di) quella regione: «Freiburg» ->
        # Fribourg, «Odessa» -> Odesa. Stesso toponimo riletto.
        return True
    return (f" {chiave_state} " in f" {chiave_testo} "
            or f" {chiave_testo} " in f" {chiave_state} ")


def _sigla_della_regione(state, regione) -> bool:
    """Sigla di 2-3 lettere che si legge nel nome della regione trovata nel
    paese DB: stessa iniziale e le altre lettere nell'ordine."""
    sigla = str(state or "").strip().casefold()
    nome = _chiave(str(regione or "")).replace(" ", "")
    if not re.fullmatch(r"[a-z]{2,3}", sigla) or not nome or nome[0] != sigla[0]:
        return False
    resto = iter(nome[1:])
    return all(ch in resto for ch in sigla[1:])


def _geografia_export_decisa(
        location=None, country=None, state=None, city=None,
        forze: dict | None = None) -> dict[str, object]:
    """G2: export e API live leggono il paese dalla colonna del DB e usano il
    resolver solo per regione/città/coordinate coerenti con quel paese.

    Il vecchio export ricalcolava il paese con geografia_pubblica (senza raw):
    sulle righe con DB gia' corretto o piu' specifico la proiezione scavalcava
    la colonna (Münster->IE/Munster, Kingston upon Thames->JM). Qui il paese
    export e' SEMPRE la colonna DB; quando il resolver concorda col DB il
    risultato e' identico a prima (stessa chiamata), quando propone un paese
    diverso stato/città/coord sono ricalcolati solo vincolati a quel paese e,
    se niente e' coerente, restano vuoti. Colonna DB assente o non valida:
    comportamento invariato (geografia_pubblica)."""
    if not snapshot_configurato():
        return _legacy(location, country, state, city)
    paese_db = risolvi_paese(country).country if _paese_valido(country) else None
    # Location di soli spazi: vale la city.
    testo = str(location or "").strip() or str(city or "").strip()
    resolver = resolver_globale()
    if resolver is not None and len(resolver._segmenti(testo)) > _SEGMENTI_MAX:
        # Elenchi lunghissimi: nessuna lettura libera, solo il paese DB.
        return _geo_dict(paese_db, None)
    base = geografia_pubblica(location, country, state, city, export=True)
    if paese_db is None:
        return _senza_db(base, testo, state)
    if not testo:
        return _solo_stato(base, paese_db, state)
    # Lettura libera della sola stringa: state/city del DB derivano dal
    # lettore vecchio e non sono prove (Annapolis Junction + city=Maryland).
    libero = geografia_pubblica(testo, country, None, None, export=True)
    if base["country"] == paese_db and libero["country"] in (None, paese_db):
        return base
    if libero["country"] == paese_db:
        return libero
    vincolato, _ = risolvi_con_evidenza(testo, country=paese_db, export=True)
    v_ok = vincolato is not None and vincolato.status == "resolved"
    fv, lv = _forza_memo(forze, testo, paese_db) if v_ok else (0, 0)
    if libero["country"] is None:
        # P vuoto: il DB resta se la stringa lo sostiene (prove, o il paese
        # DB nominato nel testo: «Jersey, United Kingdom», «United States,
        # RW, US»), altrimenti nessuno.
        if fv or _db_nominato(testo, paese_db):
            return _geo_dict(paese_db, vincolato if v_ok else None)
        return _geo_dict(None, None)
    fp, lp = _forza_memo(forze, testo, libero["country"])
    if fp == fv:
        # Parita': a una prova ciascuno decide il livello (paese > regione
        # > citta'); a pari livello, o a 2+ prove ciascuno, nessuno.
        vince = "P" if fp == 1 and lp > lv else (
            "DB" if fp == 1 and lv > lp else None)
    elif fp > fv:
        vince = "P" if fp >= 2 else None  # P debole e V senza prove: vuoto
    else:
        vince = "DB"
    if vince == "P":
        return libero
    if vince == "DB":
        if base["country"] == paese_db:
            return base
        return _geo_dict(paese_db, vincolato)
    return _geo_dict(None, None)


def _db_nominato(testo: str, paese_db: str) -> bool:
    """Il paese DB e' scritto nella stringa (nome per esteso o codice ISO)."""
    resolver = resolver_globale()
    if resolver is None:
        return False
    for seg in resolver._segmenti(testo):
        p = resolver._paese(seg)
        if p is not None and p["country"] == paese_db and (
                not re.fullmatch(r"[A-Za-z]{2,3}", seg) or seg.upper() == paese_db):
            return True
    return False


def _stato_univoco(state):
    """Riga ADM1 se ``state`` e' un nome per esteso di una sola regione al
    mondo (stesso criterio prudente della localita' vuota), altrimenti None."""
    resolver = resolver_globale()
    nome = str(state or "").strip()
    if resolver is None or len(nome) <= 3:
        return None
    stati = resolver._stati(nome)
    if len({s["country"] for s in stati}) != 1:
        return None
    paese = resolver._paese(nome)
    if paese is not None and paese["country"] != stati[0]["country"]:
        return None  # «Georgia»: regione US ma anche paese GE
    return stati[0]


def _senza_db(base: dict, testo, state) -> dict[str, object]:
    """Paese DB assente: se la stringa da sola non da' un paese, vale lo
    state della scheda quando e' una regione univoca; la citta' si tiene
    solo se la stringa la trova dentro quella regione («Hartheim» +
    Baden-Württemberg)."""
    if base["country"] is not None:
        return base
    st = _stato_univoco(state)
    if st is None:
        return base
    cc = st["country"]
    vincolato = None
    if testo and str(testo).strip():
        v, _ = risolvi_con_evidenza(str(testo), country=cc, state=state, export=True)
        if (v is not None and v.status == "resolved" and v.state
                and _chiave(v.state) == _chiave(st["nome"])):
            vincolato = v  # citta' tenuta solo se proprio in quella regione
    if vincolato is None:
        vincolato = GeoResult(country=cc, state=st["nome"],
                              status="resolved")
    return _geo_dict(cc, vincolato)


def _solo_stato(base: dict, paese_db: str, state) -> dict[str, object]:
    """Localita' e citta' vuote: il paese di P (dallo state DB) si pubblica
    solo se lo state e' un nome per esteso, ADM1 di un solo paese, e non e'
    anche citta'/regione del paese DB; altrimenti paese DB, regione vuota."""
    if base["country"] in (None, paese_db):
        return base if base["country"] == paese_db else _geo_dict(paese_db, None)
    resolver = resolver_globale()
    nome = str(state or "").strip()
    if (resolver is not None and len(nome) > 3
            and len({s["country"] for s in resolver._stati(nome)}) == 1
            and resolver._stato(nome, paese_db) is None
            and resolver._citta(nome, paese_db, None) is None):
        return base
    return _geo_dict(paese_db, None)


def _geo_dict(paese, risultato) -> dict[str, object]:
    ok = (risultato is not None and risultato.status == "resolved"
          and paese is not None and risultato.country in (None, paese))
    return {
        "country": paese,
        "state": risultato.state if ok else None,
        "city": risultato.city if ok else None,
        "geoname_id": risultato.geonameid if ok else None,
        # Stato del risolutore quando c'e' (come la vecchia geografia_export:
        # paese DB con localita' non risolta = «unresolved»).
        "geo_status": (risultato.status if paese is not None and risultato is not None
                       else "unresolved"),
        "remote_scope": risultato.remote_scope if risultato is not None else None,
        "latitude": risultato.lat if ok else None,
        "longitude": risultato.lon if ok else None,
        "conflitto": bool(getattr(risultato, "conflitto", False)) if ok else False,
        "motivo_salto": getattr(risultato, "motivo_salto", None) if ok else None,
    }


def _forza(testo: str, cc: str) -> tuple[int, int]:
    """(numero di prove, livello massimo) con cui la stringa sostiene il
    paese ``cc``. Una prova e' una parte INTERA della stringa (segmento, o
    testa e coda di un segmento): paese nominato (livello 3; 2 se il nome e'
    anche una regione da qualche parte: «Georgia»), regione ADM1 per esteso
    (2), sigla ADM1 accanto a una citta' di quella regione (2), citta' (1).
    Una sigla isolata non e' prova; un pezzo dentro un nome piu' lungo
    nemmeno («Kingston upon Thames» non sostiene Kingston JM)."""
    resolver = resolver_globale()
    if not cc or resolver is None:
        return 0, 0
    _r, ev = risolvi_con_evidenza(testo, export=True)
    if (ev in ("prefisso_ats", "dipartimento_fr") and _r is not None
            and _r.country == cc):
        return 2, 2

    def livello(u: str, vicini: list[str]) -> int:
        if re.fullmatch(r"[A-Z]{2,3}", u):
            # Sigla: paese ISO proprio, oppure sigla ADM1 di ``cc`` accanto
            # a un nome di citta' (di quella regione o comunque noto).
            if u == cc and resolver._paese(u) is not None:
                return 3
            subs = resolver._suddivisioni_da_codice(u, cc) or []
            if subs and any(
                    v and not re.fullmatch(r"[A-Z]{2,3}", v)
                    and (any(resolver._citta(v, cc, st) is not None for st in subs)
                         or resolver._citta_righe(v, None, None))
                    for v in vicini):
                return 2
            return 0
        p = resolver._paese(u)
        if p is not None and p["country"] == cc:
            return 2 if resolver._stati(u) else 3
        if resolver._stato(u, cc) is not None:
            return 2
        if resolver._citta(u, cc, None) is not None:
            return 1
        return 0

    prove: dict[str, int] = {}
    segs = resolver._segmenti(testo)
    for i, seg in enumerate(segs):
        vicini = segs[max(0, i - 1):i] + segs[i + 1:i + 2]
        parole = [p for p in re.split(r"[\s()]+", seg) if p]
        if len(parole) > 1 and re.fullmatch(r"[A-Z]{2,3}", parole[-1]):
            # «Cham ZG», «New York NY»: citta' + sigla nello stesso segmento.
            testa = " ".join(parole[:-1])
            lt = livello(testa, [parole[-1]])
            lc = livello(parole[-1], [testa])
            if lt and lc:
                prove[_chiave(testa)] = lt
                prove[_chiave(parole[-1])] = lc
                continue
        liv = livello(seg, vicini)
        if liv:
            prove[_chiave(seg)] = max(liv, prove.get(_chiave(seg), 0))
    # Piu' citta' non sono piu' prove dello stesso luogo («Rochester, Kent»
    # negli US sono due citta' diverse): le prove-citta' contano una volta.
    n = sum(1 for v in prove.values() if v >= 2) + (1 if 1 in prove.values() else 0)
    return n, max(prove.values(), default=0)


def geo_autorita_snapshot(geo_snapshot_version, geo_status) -> bool:
    """True se country/city della riga sono state scritte dal resolver con
    snapshot GeoNames (scrittore A). Gli scrittori senza snapshot riempiono
    i vuoti ma non sovrascrivono e non azzerano (regola «riempi, non azzera»
    di CLAUDE.md): e' il predicato di provenienza condiviso fra SQL e Python,
    i campi esistenti — nessuna colonna nuova."""
    return (geo_snapshot_version is not None
            and geo_snapshot_version != "pending"
            and geo_status == "resolved")


__all__ = [
    "categoria_canonica",
    "geo_autorita_snapshot",
    "geo_dichiarata_raw",
    "geografia_export",
    "geografia_pubblica",
    "normalizza_dominio",
    "normalizza_employment",
    "normalizza_remote",
    "normalizza_seniority",
    "normalizza_source_type",
    "organico_valido",
    "remote_da_localita",
    "titolo_pubblico",
]
