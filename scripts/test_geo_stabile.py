"""Banco senza DB: la geografia smette di rimbalzare (flip-flop A -> vuoto -> A).

Regola d'autorita' (analisi `.kimi-logs/gennaio/analisi-geo-flipflop.md`):

* il resolver con snapshot GeoNames (scrittore A: runner/esporta) e'
  l'autorita': vince, ma non azzera mai — a localita' invariata senza
  evidenza il valore gia' scritto resta; a localita' cambiata senza
  risultato del resolver i campi geo tornano vuoti (la citta' vecchia non
  descrive la nuova localita'), il paese no;
* gli scrittori senza snapshot (arricchisci da-pagina/da-localita/da-azienda,
  dettagli) riempiono i vuoti ma non sovrascrivono una riga gia' scritta dal
  resolver e non portano mai NULL sopra un campo geo valorizzato;
* la pagina di dettaglio gia' letta (`raw.dettaglio_letto`) batte la
  derivazione dell'URL nel runner, e il marcatore non si perde;
* due passaggi consecutivi dello stesso scrittore sulla stessa riga non
  cambiano nessun valore (i trigger gia' guardano con IS DISTINCT FROM:
  nessun content_updated_at, nessun `updated` in /v1/changes).

Casi reali: sezione 6 dell'analisi (gli id sono degli esempi, nessun dato
personale). Le transcrizioni Python dei passi (`passa_*`) rispecchiano 1:1 le
espressioni SQL modificate; i test legano inoltre il banco al SQL spedito
(assert sul testo) cosi' una regressione della query rompe il banco.
"""
from itertools import pairwise
from types import SimpleNamespace

import pytest

from nivult.ats import arricchisci, dettagli, runner
from nivult.ats.geonames import configura_snapshot
from nivult.ats.normalizzazione import geo_autorita_snapshot

V = "2026-12-01T00:00:00+00:00"   # geo_snapshot_version di uno scrittore A


@pytest.fixture(autouse=True)
def _geonames_globale_isolato():
    """Isolamento d'ordine (giro 4b): questi test monkeypacciano
    ``geonames.resolver_globale`` con un finto; se un test precedente ha
    lasciato configurato lo snapshot globale, ``paese_da_localita`` lo vede
    e chiama il finto con ``.resolve`` -> AttributeError (il rosso
    pre-esistente ``test_runner_con_snapshot_vince_ma_non_azzera``).
    Azzerare lo stato globale prima e dopo rende il banco verde in
    qualunque ordine di esecuzione, senza cambiarne il significato."""
    configura_snapshot(None)
    yield
    configura_snapshot(None)


# ── predicato d'autorita' ────────────────────────────────────────────────

@pytest.mark.parametrize("versione,stato,atteso", [
    (V, "resolved", True),
    ("pending", "resolved", False),        # mai scritto da A con snapshot
    (V, "unresolved", False),              # A c'e' passato ma senza evidenza
    (V, "remote", False),                  # remota: senza paese, si riempie
    (None, "resolved", False),
    ("pending", "unresolved", False),
])
def test_autorita_snapshot(versione, stato, atteso):
    assert geo_autorita_snapshot(versione, stato) is atteso


def test_predicato_sql_coerente_con_helper():
    sql = arricchisci.GEO_AUTORITA_SQL
    assert "geo_snapshot_version IS DISTINCT FROM 'pending'" in sql
    assert "geo_status = 'resolved'" in sql
    assert sql in arricchisci.SQL_SCRITTURA_DETTAGLIO
    assert "CASE WHEN" in arricchisci.SQL_SCRITTURA_DETTAGLIO


# ── finti per catturare le scritture senza DB ────────────────────────────

class _Cur:
    rowcount = 0

    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=None):
        self.conn.eseguiti.append((sql, params))
        return self

    def executemany(self, sql, seq):
        self.conn.eseguiti.append((sql, list(seq)))
        return self

    def fetchone(self):
        return (False,)

    def fetchall(self):
        return self.conn.righe

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class _Conn:
    def __init__(self, righe=()):
        self.righe = list(righe)
        self.eseguiti = []
        self.commit_count = 0

    def cursor(self):
        return _Cur(self)

    def commit(self):
        self.commit_count += 1

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _job(**kw):
    base = {"title": "Ingegnere", "city": None, "country": None,
            "location": None, "platform_id": "vincere", "slug": "acme",
            "external_id": "1", "url": "https://example/job/1",
            "posted_at": None, "department": None, "raw": {}}
    base.update(kw)
    return SimpleNamespace(**base)


def _cattura_runner(monkeypatch, con, geo, resolver):
    monkeypatch.setattr("nivult.ats.normalizzazione.geografia_pubblica",
                        lambda *a, **k: dict(geo))
    monkeypatch.setattr("nivult.ats.geonames.resolver_globale",
                        lambda: resolver)
    stats = {"nuove": 0, "aggiornate": 0, "escluse": 0, "offerte": 0}
    runner._scrivi_offerta(con, _job(location="Enfield, North London"),
                           stats)
    assert con.eseguiti, "il runner non ha scritto nulla"
    return con.eseguiti[0][0]


def test_runner_con_snapshot_vince_ma_non_azzera(monkeypatch):
    con = _Conn()
    sql = _cattura_runner(
        monkeypatch, con,
        geo={"country": "GB", "city": "Enfield Town", "geoname_id": 2649897,
             "geo_status": "resolved", "remote_scope": None,
             "latitude": 51.65, "longitude": -0.08},
        resolver=SimpleNamespace(version=V))
    LOC = "ats_jobs.location IS NOT DISTINCT FROM EXCLUDED.location"
    assert LOC in sql
    # A non azzera: NULL dal resolver non piombo' sopra il valore scritto —
    # ma solo a localita' invariata
    assert ("CASE WHEN ats_jobs.raw ? 'dettaglio_letto'"
            f" AND {LOC}" in sql)
    assert "COALESCE(ats_jobs.country, EXCLUDED.country)" in sql
    assert "COALESCE(EXCLUDED.country, ats_jobs.country)" in sql
    for col in ("city", "geoname_id", "remote_scope"):
        assert (f"CASE WHEN {LOC} THEN COALESCE(EXCLUDED.{col}, ats_jobs.{col})"
                f" ELSE EXCLUDED.{col} END" in sql)
    # la provenienza segue: a localita' invariata senza risultato del
    # resolver (geoname NULL) su riga gia' RESOLVED CON geoname lo stato
    # resta il vecchio; una riga mai risolta riceve invece versione/stato/
    # dq di EXCLUDED (altrimenti resterebbe «pending» per sempre)
    for col in ("geo_status", "geo_snapshot_version", "dq_version"):
        assert (f"CASE WHEN {LOC} AND EXCLUDED.geoname_id IS NULL"
                f" AND ats_jobs.geo_status = 'resolved'"
                f" AND ats_jobs.geoname_id IS NOT NULL"
                f" THEN ats_jobs.{col} ELSE EXCLUDED.{col} END" in sql)
    # il marcatore di dettaglio letto sopravvive al rifetch
    assert "ats_jobs.raw ? 'dettaglio_letto'" in sql
    assert "'{\"dettaglio_letto\": true}'::jsonb" in sql


def test_runner_senza_snapshot_non_degrada_la_provenienza(monkeypatch):
    con = _Conn()
    sql = _cattura_runner(
        monkeypatch, con,
        geo={"country": "US", "city": None, "geoname_id": None,
             "geo_status": "legacy", "remote_scope": None,
             "latitude": None, "longitude": None},
        resolver=None)
    LOC = "ats_jobs.location IS NOT DISTINCT FROM EXCLUDED.location"
    # senza resolver il valore gia' scritto (e la sua versione) restano
    for col in ("geo_status", "geo_snapshot_version", "geoname_id",
                "remote_scope", "dq_version"):
        assert f"COALESCE(ats_jobs.{col}, EXCLUDED.{col})" in sql
    # a localita' cambiata la citta' dichiarata vince, il resto e'
    # NULL-safe (mai azzerato senza autorita')
    for col in ("city", "geoname_id", "remote_scope"):
        assert (f"CASE WHEN {LOC} THEN COALESCE(ats_jobs.{col}, EXCLUDED.{col})"
                f" ELSE COALESCE(EXCLUDED.{col}, ats_jobs.{col}) END" in sql)


# ── scrittore B: riempie, non sovrascrive l'autorita' ────────────────────

def test_da_localita_rispetta_l_autorita(monkeypatch):
    righe = [
        # (id, testo, country, geo_snapshot_version, geo_status)
        ("j-riempi", "atlanta, georgia, united states", None,
         "pending", "unresolved"),
        ("j-correggi", "paris, france", "IT", "pending", "unresolved"),
        ("j-autorita", "paris, france", "GB", V, "resolved"),
        ("j-vuoto-autorita", "remote worldwide", None, V, "remote"),
    ]
    con = _Conn(righe)
    monkeypatch.setattr(arricchisci.psycopg, "connect", lambda dsn: con)
    out = arricchisci.arricchisci_da_localita("postgres://finto")
    assert out == {"riempiti": 1, "corretti": 1}
    update = [s for s, _ in con.eseguiti if s.startswith("UPDATE ats_jobs")]
    assert len(update) == 1
    params = next(p for s, p in con.eseguiti if s.startswith("UPDATE"))
    assert sorted(j for _, j in params) == ["j-correggi", "j-riempi"]


def test_da_azienda_rispetta_l_autorita(monkeypatch):
    # stessa azienda: tre evidenze testuali FR (il 90% che basta al
    # dominante), di cui una su riga gia' scritta dal resolver = autorita';
    # piu' una riga senza evidenza da riempire col dominante.
    righe = [
        ("a1", "teamtailor", "acme", "paris, france", None, None,
         "pending", "unresolved"),
        ("a2", "teamtailor", "acme", "lyon, france", None, None,
         "pending", "unresolved"),
        ("a3", "teamtailor", "acme", "marseille, france", None, "GB",
         V, "resolved"),
        ("a4", "teamtailor", "acme", None, None, None,
         "pending", "unresolved"),
    ]
    con = _Conn(righe)
    monkeypatch.setattr(arricchisci.psycopg, "connect", lambda dsn: con)
    arricchisci.arricchisci_da_azienda("postgres://finto")
    params = next(p for s, p in con.eseguiti if s.startswith("UPDATE ats_jobs"))
    aggiornati = {j for _, j in params}
    # il paese dominante (FR) riempie i vuoti a1, a2, a4; la riga dell'
    # autorita' (a3, gia' GB dal resolver) non viene toccata
    assert aggiornati == {"a1", "a2", "a4"}


def test_dettagli_sql_geo_fill_only():
    sql = dettagli.SQL_SCRIVI
    for col in ("state", "latitude", "longitude", "geo_da"):
        assert f"{col} = COALESCE(EXCLUDED.{col}, offerte_dettagli.{col})" in sql
    # il resto si aggiorna come prima (postal_code non e' geo-core)
    assert "postal_code = EXCLUDED.postal_code" in sql
    assert "calcolato_at = now()" in sql


# ── simulazione sui casi reali della sezione 6 dell'analisi ──────────────
#
# Transcrizioni 1:1 delle regole nuove (il testo SQL e' agganciato sopra).

def _riga(**kw):
    base = {"country": None, "city": None, "state": None,
            "latitude": None, "longitude": None, "geo_da": None,
            "geo_snapshot_version": "pending", "geo_status": "unresolved",
            "location": None, "geoname_id": None, "dq_version": None,
            "raw": {}}
    base.update(kw)
    return base


def passa_runner(r, paese=None, citta=None, stato="resolved", versione=V,
                 localita="__stessa__", geoname=None):
    """Scrittore A (runner con snapshot): vince ma non azzera — e la non-
    azzeratura vale solo a localita' invariata (revisione geo-fix2).
    `localita` e' la location dell'annuncio in questo passaggio
    ("__stessa__" = rifetch dello stesso annuncio); `geoname` e' cio' che il
    resolver restituisce (None = nessun risultato)."""
    r = dict(r)
    r["raw"] = dict(r["raw"])
    loc_nuova = r["location"] if localita == "__stessa__" else localita
    loc_invariata = (r["location"] is None and loc_nuova is None) \
        or r["location"] == loc_nuova
    r["location"] = loc_nuova
    # il paese non si azzera mai; la pagina letta batte l'URL solo a
    # localita' invariata (a localita' cambiata si riferiva all'annuncio
    # precedente)
    if r["raw"].get("dettaglio_letto") and loc_invariata:
        r["country"] = r["country"] if r["country"] is not None else paese
    else:
        r["country"] = paese if paese is not None else r["country"]
    # citta'/geoname: a localita' invariata il nuovo non nullo vince ma non
    # azzera; a localita' cambiata vince il resolver anche con NULL (la
    # citta' vecchia non descrive la nuova localita')
    if loc_invariata:
        r["city"] = citta if citta is not None else r["city"]
        r["geoname_id"] = geoname if geoname is not None else r["geoname_id"]
    else:
        r["city"] = citta
        r["geoname_id"] = geoname
    # provenienza: segue il resolver; a localita' invariata senza risultato
    # (geoname None) la riga gia' resolved CON geoname resta com'e', stato e
    # dq inclusi; una riga mai risolta (pending, o esito senza geoname come
    # remote/unresolved) riceve invece versione/stato/dq di EXCLUDED —
    # mai bloccata a «pending» per sempre (revisione geo-fix3)
    if versione is not None and not (loc_invariata and geoname is None
                                     and r["geo_status"] == "resolved"
                                     and r["geoname_id"] is not None):
        r["geo_snapshot_version"] = versione
        r["geo_status"] = stato
        r["dq_version"] = "3A.1"
    return r


def passa_pagina(r, paese=None, citta=None):
    """Scrittore B (arricchisci --dettaglio/--phenom): pagina vince
    sull'URL, ma non sostituisce l'autorita' e marca la pagina."""
    r = dict(r)
    r["raw"] = {**r["raw"], "dettaglio_letto": True}
    if (not geo_autorita_snapshot(r["geo_snapshot_version"], r["geo_status"])
            and paese is not None):
        r["country"] = paese
    if (not geo_autorita_snapshot(r["geo_snapshot_version"], r["geo_status"])
            and citta is not None and r["city"] is None):
        r["city"] = citta
    return r


def passa_da_azienda(r, paese):
    """Scrittore B (da-azienda/da-localita): evidenza legacy/testo, mai
    sopra l'autorita'."""
    r = dict(r)
    if (paese is not None
            and not geo_autorita_snapshot(r["geo_snapshot_version"],
                                          r["geo_status"])):
        r["country"] = paese
    return r


def passa_dettagli(r, stato=None, lat=None, lon=None, geo_da=None):
    """Scrittore B (dettagli -> offerte_dettagli): fill-only, mai NULL
    sopra un campo geo valorizzato."""
    r = dict(r)
    if r["state"] is None:
        r["state"] = stato
    if r["latitude"] is None:
        r["latitude"], r["longitude"], r["geo_da"] = lat, lon, geo_da
    return r


CAMPI_GEO = ("country", "city", "state", "latitude", "longitude", "geo_da")


def _nessun_crollo_in_vuoto(stati):
    for prima, dopo in pairwise(stati):
        for campo in CAMPI_GEO:
            assert not (prima[campo] is not None and dopo[campo] is None), \
                f"{campo}: {prima[campo]!r} -> None (transizione vietata)"


def _zero_diff(r, passo, **kw):
    prima = {c: r[c] for c in CAMPI_GEO}
    dopo = passo(r, **kw)
    assert {c: dopo[c] for c in CAMPI_GEO} == prima, \
        f"passaggio non idempotente: {prima} -> {dopo}"


# Esempio 4 — vincere, 'Enfield, North London': GB (snapshot) vs US (legacy)
# vs ∅ (dettagli senza snapshot che azzerava).
def test_caso_enfield_gb_non_rimbalza():
    r = _riga()
    r = passa_runner(r, paese="GB", citta="Enfield Town", stato="resolved")
    assert r["country"] == "GB"
    r = passa_da_azienda(r, "US")            # legacy: niente da fare
    assert r["country"] == "GB"
    r = passa_dettagli(r, stato=None, lat=None, lon=None, geo_da=None)
    assert r["state"] is None and r["latitude"] is None
    r = passa_runner(r, paese="GB", citta="Enfield Town")   # secondo scrape
    _zero_diff(r, passa_da_azienda, paese="US")
    _zero_diff(r, passa_runner, paese="GB", citta="Enfield Town")
    _nessun_crollo_in_vuoto([r])


# Esempio 8 — successfactors, 'Chennai, TN, IN, 603004': il legacy legge
# TN=Tennessee -> US; il resolver scrive IN; il NULL successivo resta fuori.
def test_caso_chennai_in_stabile():
    r = _riga()
    r = passa_runner(r, paese="IN", citta="Chennai", stato="resolved")
    assert r["country"] == "IN"
    r = passa_da_azienda(r, "US")
    assert r["country"] == "IN"
    stati = [r]
    for _ in range(2):                       # giri notturni successivi
        r = passa_runner(r, paese="IN", citta="Chennai")
        r = passa_da_azienda(r, "US")
        r = passa_dettagli(r, None, None, None, None)
        stati.append(r)
    _nessun_crollo_in_vuoto(stati)
    assert r["country"] == "IN" and r["city"] == "Chennai"


# Esempio 5/6 — phenom: 'exmouth' AU vs GB vs ∅, e CA -> ∅ -> GB -> CA.
# Il runner conserva raw.dettaglio_letto e il paese venuto dal dettaglio.
def test_caso_phenom_marcatore_e_paese_della_pagina():
    r = _riga()
    # 1) il runner VPS entra prima: autorita' AU dall'URL /au/
    r = passa_runner(r, paese="AU", citta="Exmouth", stato="resolved")
    # 2) la pagina dice GB: l'autorita' non si sposta, la pagina resta marcata
    r = passa_pagina(r, paese="GB", citta="Exmouth")
    assert r["country"] == "AU"
    assert r["raw"].get("dettaglio_letto") is True
    # 3) il runner rifa il fetch: il marcatore e il paese non si perdono
    r2 = passa_runner(r, paese="AU", citta="Exmouth")
    assert r2["raw"].get("dettaglio_letto") is True
    assert r2["country"] == "AU"
    _zero_diff(r2, passa_runner, paese="AU", citta="Exmouth")


def test_caso_phenom_pagina_prima_vince_sull_url():
    r = _riga()
    # 1) la pagina e' stata letta quando la riga non era ancora autorita'
    r = passa_pagina(r, paese="GB", citta="Exmouth")
    assert r["country"] == "GB"
    # 2) il runner derive CA dall'URL: il marcatore fa tenere la pagina
    r = passa_runner(r, paese="CA", citta="Vancouver")
    assert r["country"] == "GB"
    assert r["raw"].get("dettaglio_letto") is True
    # 3) stabile per sempre
    _zero_diff(r, passa_runner, paese="CA", citta="Vancouver")
    _zero_diff(r, passa_pagina, paese="GB")


# Esempio 7 — greenhouse, ondata sincronizzata US -> ∅ -> US: il passaggio
# dello scrittore A senza evidenza a localita' invariata non azzera.
def test_caso_greenhouse_valore_non_azzera_a_localita_invariata():
    r = _riga()
    r = passa_runner(r, paese="US", citta="New York", stato="resolved")
    stati = [r]
    for _ in range(3):
        r = passa_runner(r, paese=None)      # resolver senza evidenza
        stati.append(r)
        r = passa_dettagli(r, None, None, None, None)
        stati.append(r)
    _nessun_crollo_in_vuoto(stati)
    assert r["country"] == "US"


# Esempio 10 — breezy, 'Narre Warren, VIC': il geo di dettagli torna NULL
# (legacy non trova nulla dopo aver scritto Vic/ES): fill-only, mai piu' ∅.
def test_caso_narre_warren_geo_fill_only():
    r = _riga()
    r = passa_dettagli(r, stato="Victoria", lat=-38.03333, lon=145.3,
                       geo_da="geonames")
    stati = [r]
    for _ in range(2):
        r = passa_dettagli(r, stato=None, lat=None, lon=None, geo_da=None)
        stati.append(r)
    _nessun_crollo_in_vuoto(stati)
    assert r["latitude"] == pytest.approx(-38.03333)


# Esempio 2 — icims 'CA-ON-Paris': fra due valori non nulli diversi vince
# l'autorita' (FR legacy vs CA snapshot): stabile, nessun rimbalzo.
def test_caso_ca_on_paris_vince_l_autorita():
    r = _riga()
    r = passa_runner(r, paese="CA", citta="Paris", stato="resolved")
    stati = [r]
    for _ in range(2):
        r = passa_da_azienda(r, "FR")
        r = passa_pagina(r, paese="FR", citta="Paris")
        r = passa_runner(r, paese="CA", citta="Paris")
        stati.append(r)
    _nessun_crollo_in_vuoto(stati)
    assert r["country"] == "CA"


# Esempio 9 — teamtailor 'Greater Sudbury': il prefisso 'Greater' tolto dal
# legacy dava Sudbury UK; il resolver da' Greater Sudbury CA: autorita'.
def test_caso_greater_sudbury():
    r = _riga()
    r = passa_runner(r, paese="CA", citta="Greater Sudbury", stato="resolved")
    r = passa_da_azienda(r, "GB")
    assert r["country"] == "CA"
    assert r["city"] == "Greater Sudbury"
    _zero_diff(r, passa_runner, paese="CA", citta="Greater Sudbury")


# ── revisione geo-fix2 (10/12/2026): la non-azzeratura vale solo a ────────
# ── localita' invariata; dettaglio_letto vale solo a localita' invariata ──

def test_caso_localita_cambiata_resolver_senza_risultato_azzera():
    # l'annuncio sposta sede e il resolver non risolve la nuova: la vecchia
    # citta'/geoname non descrive la nuova localita' — meglio il vuoto del
    # dato sbagliato. Il paese non si azzera mai.
    r = _riga(location="Enfield, North London")
    r = passa_runner(r, paese="GB", citta="Enfield Town", geoname=2649897)
    assert r["country"] == "GB" and r["city"] == "Enfield Town"
    r = passa_runner(r, localita="Edinburgh, Scotland", paese=None,
                     citta=None, stato="unresolved", geoname=None)
    assert r["city"] is None and r["geoname_id"] is None
    assert r["country"] == "GB"
    assert r["geo_status"] == "unresolved"
    # rifetch identico: stabile (localita' ormai invariata, nessun risultato)
    _zero_diff(r, passa_runner, localita="Edinburgh, Scotland", paese=None,
               citta=None, stato="unresolved")


def test_caso_localita_invariata_senza_risultato_riga_resolved_resta():
    # passaggio senza evidenza sulla stessa localita': non cambia nulla,
    # stato e versione inclusi — altrimenti l'autorita' si auto-cancella
    # (riga incoerente: geoname/city vecchi con geo_status 'unresolved')
    r = _riga(location="New York, NY")
    r = passa_runner(r, paese="US", citta="New York", geoname=5128581)
    prima = dict(r)
    r = passa_runner(r, paese=None, citta=None, stato="unresolved",
                     geoname=None)
    assert r == prima


# ── revisione geo-fix3 (10/12/2026): la non-azzeratura vale solo su riga ──
# ── gia' resolved con geoname; una riga mai risolta non resta «pending» ────

def test_caso_localita_invariata_senza_risultato_riga_mai_risolta_si_aggiorna():
    # regressione di revisione: con il CASE senza il predicato «riga gia'
    # resolved», una riga mai risolta (pending/dq NULL, o esito senza
    # geoname come remote/unresolved) NON riceveva mai versione/stato/dq
    # nuovi e restava «pending» per sempre — su main, con resolver, vinceva
    # EXCLUDED. Ora versione/stato/dq diventano quelli di EXCLUDED.
    r = _riga(location="Narre Warren, VIC")
    # primo passaggio: il resolver non trova la citta' (unresolved, geoname None)
    r = passa_runner(r, paese="AU", citta=None, stato="unresolved",
                     geoname=None)
    assert r["geo_snapshot_version"] == V    # non resta 'pending'
    assert r["geo_status"] == "unresolved"   # stato di EXCLUDED
    assert r["dq_version"] == "3A.1"         # dq di EXCLUDED
    # esito remoto (senza geoname per costruzione): la riga si sblocca uguale
    r2 = _riga(location="Remote EMEA")
    r2 = passa_runner(r2, paese=None, citta=None, stato="remote",
                      geoname=None)
    assert r2["geo_snapshot_version"] == V and r2["geo_status"] == "remote"
    assert r2["dq_version"] == "3A.1"
    # il passaggio seguente con evidenza risolve come prima
    r = passa_runner(r, paese="AU", citta="Narre Warren", stato="resolved",
                     geoname=2157639)
    assert r["city"] == "Narre Warren" and r["geo_status"] == "resolved"


def test_caso_smartrecruiters_dettaglio_letto_e_localita_cambiata():
    # SmartRecruiters marca dettaglio_letto su tutte le righe: il marcatore
    # non puo' congelare il paese per sempre — la pagina batte l'URL solo a
    # localita' invariata; a localita' cambiata vale il resolver
    r = _riga(location="Wien, Austria")
    r = passa_pagina(r, paese="AT", citta="Wien")
    assert r["country"] == "AT"
    assert r["raw"].get("dettaglio_letto") is True
    r = passa_runner(r, localita="Berlin, Germany", paese="DE",
                     citta="Berlin", geoname=2950159)
    assert r["country"] == "DE"
    assert r["city"] == "Berlin"
    assert r["raw"].get("dettaglio_letto") is True


def test_caso_phenom_location_nulla_e_pagina_letta():
    # phenom non dichiara location: NULL = NULL e' localita' invariata, il
    # paese della pagina e il marcatore restano (non si azzera mai)
    r = _riga()                          # location None da entrambe le parti
    r = passa_pagina(r, paese="GB", citta="Exmouth")
    assert r["country"] == "GB"
    r = passa_runner(r, paese="AU", citta="Exmouth", geoname=2072473)
    assert r["country"] == "GB"
    assert r["raw"].get("dettaglio_letto") is True
    _zero_diff(r, passa_runner, paese="AU", citta="Exmouth")
