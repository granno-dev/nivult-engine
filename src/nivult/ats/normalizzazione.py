"""Proiezioni deterministiche condivise da backfill, export e API live."""
from __future__ import annotations

import re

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
        raw=None) -> dict[str, object]:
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
                country_dichiarato=True, state_dichiarato=bool(feed_state))
            motivo = getattr(risultato, "motivo_salto", None) if risultato is not None else None
            if (risultato is not None and risultato.status == "unresolved"
                    and feed_state and not motivo):
                senza_stato, _ = risolvi_con_evidenza(location or feed_city or city)
                if (senza_stato is not None and senza_stato.status == "resolved"
                        and senza_stato.country != feed_cc):
                    risultato, _ = risolvi_con_evidenza(
                        location or feed_city or city, state=feed_state,
                        city=feed_city or city)
                else:
                    risultato = risolvi(location or feed_city or city,
                                        country=feed_country, city=feed_city or city)
        else:
            # D1/D4: prima il testo libero da solo (prova esplicita), poi —
            # solo se non risolve — il vincolo del paese storico. Così
            # «Philadelphia PA» con paese storico PA va negli US (la città è
            # prova esplicita) invece di restare Panama per fallback.
            testo_loc = location or city
            stato_loc = None if location else state
            risultato, evidenza = risolvi_con_evidenza(testo_loc, state=stato_loc, city=city)
            paese_noto = risolvi_paese(country).country if _paese_valido(country) else None
            if risultato is None or risultato.status != "resolved":
                if paese_noto is not None and not getattr(
                        risultato, "motivo_salto", None):
                    vincolato = risolvi(testo_loc, country=country, state=state, city=city)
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
                    vincolato = risolvi(testo_loc, country=country, state=state, city=city)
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
                resolver._segmenti(str(location or "")))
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


def geografia_export(
        location=None, country=None, state=None, city=None) -> dict[str, object]:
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
    paese_db = risolvi_paese(country).country if _paese_valido(country) else None
    base = geografia_pubblica(location, country, state, city)
    if paese_db is None:
        return base
    testo = str(location or city or "").strip()
    if not testo:
        return _solo_stato(base, paese_db, state)
    # Lettura libera della sola stringa: state/city del DB derivano dal
    # lettore vecchio e non sono prove (Annapolis Junction + city=Maryland).
    libero = geografia_pubblica(testo, country, None, None)
    if base["country"] == paese_db and libero["country"] in (None, paese_db):
        return base
    if libero["country"] == paese_db:
        return libero
    vincolato, _ = risolvi_con_evidenza(testo, country=paese_db)
    v_ok = vincolato is not None and vincolato.status == "resolved"
    fv, lv = _forza(testo, paese_db) if v_ok else (0, 0)
    if libero["country"] is None:
        # P vuoto: il DB resta se la stringa lo sostiene, altrimenti nessuno.
        return _geo_dict(paese_db, vincolato) if fv else _geo_dict(None, None)
    fp, lp = _forza(testo, libero["country"])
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
        "geo_status": "resolved" if paese is not None else "unresolved",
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
    _r, ev = risolvi_con_evidenza(testo)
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
