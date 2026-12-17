"""Test per l'insieme sicuro stretto3 (classi D/G1/G2/G3/G4/G5), senza DB."""
from __future__ import annotations

import gzip
from collections import defaultdict
from pathlib import Path

import pytest
from scripts.insieme_sicuro_stretto import GeoIndici
from scripts.insieme_sicuro_stretto3 import (
    _indice_sigle_admin1,
    cap_paesi,
    classifica_stretto3,
    tld_nazionale,
)

WORK = Path("/mnt/HC_Volume_106941692/fix-paese")
SNAPSHOT_REALE = Path("/opt/nivult/wave3-snapshots/geonames.sqlite3")


class _ResolverFinto:
    def _suddivisioni_da_codice(self, token, country=None):
        if country == "US" and (token or "").upper() in {"PA", "VA", "MA", "MN", "WA", "KY", "RI", "MO", "GA", "IL", "NC", "CO", "TN", "CA", "AZ"}:
            return [{"country": "US", "admin1": token.upper()}]
        return []

    def _stato(self, testo, country=None, *, da_codice=False):
        if country == "US" and (testo or "").strip().lower() in {"rhode island", "rivers"}:
            return {"country": "US", "nome": testo}
        if country == "NG" and (testo or "").strip().lower() == "rivers":
            return {"country": "NG", "nome": "Rivers"}
        return None


@pytest.fixture()
def gx3() -> GeoIndici:
    g = GeoIndici()
    g.country_names = {
        "united states": "US", "germany": "DE", "switzerland": "CH",
        "france": "FR", "belgium": "BE", "netherlands": "NL",
        "united kingdom": "GB", "canada": "CA", "austria": "AT",
        "sweden": "SE", "denmark": "DK", "puerto rico": "PR",
    }
    g.admin1_nome = {
        ("US", "PA"): "Pennsylvania", ("US", "TN"): "Tennessee",
        ("US", "OH"): "Ohio", ("US", "NH"): "New Hampshire",
        ("US", "MO"): "Missouri", ("US", "SC"): "South Carolina",
        ("US", "CA"): "California", ("US", "CO"): "Colorado",
        ("CH", "SH"): "Schaffhausen",
        ("CH", "ZH"): "Zurich", ("GB", "SCT"): "Scotland",
        ("DE", "01"): "Baden-Wurttemberg", ("FR", "28"): "Normandy",
    }
    g.admin1_per_nome = defaultdict(set)
    for (cc, cod), nome in g.admin1_nome.items():
        from scripts.insieme_sicuro_stretto import chiave_testo
        g.admin1_per_nome[chiave_testo(nome)].add((cc, cod))
        g.admin1_alias_per_cc[cc][chiave_testo(nome)].add(cod)
    g.sigla_a = defaultdict(set)
    for cc, cod, sig in [
        ("US", "PA", "PA"), ("US", "TN", "TN"), ("US", "OH", "OH"),
        ("US", "NH", "NH"), ("US", "MO", "MO"), ("US", "SC", "SC"),
        ("US", "CA", "CA"), ("US", "CO", "CO"),
        ("CH", "SH", "SH"), ("CH", "ZH", "ZH"),
        ("DE", "01", "BW"),
    ]:
        g.sigla_a[sig].add((cc, g.admin1_nome[(cc, cod)]))
    g.city_admin1 = defaultdict(set)
    g.city_names_per_cc = defaultdict(set)
    for nome, cc, cod in [
        ("cordova", "US", "TN"), ("toledo", "US", "OH"),
        ("manchester", "US", "NH"), ("manchester", "GB", "ENG"),
        ("hamilton", "GB", "SCT"), ("zurich", "CH", "ZH"),
        ("columbia", "US", "MO"), ("columbia", "US", "SC"),
        ("freiburg im breisgau", "DE", "01"), ("la haye du puits", "FR", "28"),
    ]:
        g.city_admin1.setdefault((nome, cc), set()).add(cod)
        g.city_alias_per_cc[cc][nome].add((cod, nome))
        g.city_names_per_cc.setdefault(cc, set()).add(nome)
    g.country_codes = set(g.country_names.values())
    return g


def riga3(**kw) -> dict:
    base = {
        "job_id": "x", "regola": "R5_feed_raw", "location": None,
        "paese_raw": None, "stato_raw": None, "prev_country": None,
        "prev_state": None, "prev_city": None, "new_country": None,
        "new_state": None, "new_city": None, "slug_dominio": None,
        "url": None, "postal_code": None,
    }
    base.update(kw)
    return base


def cls(r, gx3):
    return classifica_stretto3(r, gx3, _indice_sigle_admin1(gx3), _ResolverFinto())


# ---------- D (domini nominati e segnali deboli) ----------

@pytest.mark.parametrize("dom", [
    "korianjobs.be", "werkenbijgamma.be", "americanveterinarygroup",
    "schillingconsulting.ch", "norman", "wzzaif.com", "foxjobsgcc.com",
    "syntony.co.uk", "stage.nl", "airswift.com",
])
def test_d_domini_interi(gx3, dom):
    assert "D" in cls(riga3(slug_dominio=dom, new_country="NL"), gx3)


def test_d_jobtarget_solo_convenzione_pr(gx3):
    assert "D" in cls(riga3(slug_dominio="jobtarget.com", prev_country="US",
                            new_country="PR"), gx3)
    assert "D" in cls(riga3(slug_dominio="jobtarget.com", prev_country="PR",
                            new_country="US", postal_code="00617"), gx3)
    assert "D" not in cls(riga3(slug_dominio="jobtarget.com", prev_country="PR",
                                new_country="US", postal_code="31326"), gx3)
    assert "D" not in cls(riga3(slug_dominio="jobtarget.com", prev_country="JM",
                                new_country="US", postal_code="33101"), gx3)


def test_d_accorhotel_solo_qa_id(gx3):
    assert "D" in cls(riga3(slug_dominio="accorhotel", prev_country="QA",
                            new_country="ID"), gx3)
    assert "D" not in cls(riga3(slug_dominio="accorhotel", prev_country="CH",
                                new_country="IT"), gx3)


# ---------- G1 (feed != TLD nazionale + CAP formato TLD e non dichiarato) ----------

def test_g1_be_feed_nl_cap_belga(gx3):
    r = riga3(slug_dominio="esempio.be", paese_raw="NL", prev_country="NE",
              new_country="NL", postal_code="3730")
    assert "G1" in cls(r, gx3)


def test_g1_de_feed_ch_cap_tedesco(gx3):
    r = riga3(slug_dominio="esempio.de", paese_raw="CH", prev_country="DE",
              new_country="CH", postal_code="79100")
    assert "G1" in cls(r, gx3)


@pytest.mark.parametrize("r", [
    # aggregatore .co.uk con CAP USA: il CAP conferma il feed US
    riga3(slug_dominio="findmeagoodjob.co.uk", paese_raw="US", prev_country="GB",
          new_country="US", postal_code="00215"),
    # CAP GB per job GB su dominio .co.uk con feed US+GB
    riga3(slug_dominio="blackberryjobs.co.uk", paese_raw="GB", prev_country="GB",
          new_country="GB", postal_code="M4 6AL"),
    # Hays .at con lavoro in DE e CAP DE a 5 cifre (non formato AT)
    riga3(slug_dominio="hays.at", paese_raw="DE", prev_country="AT",
          new_country="DE", postal_code="06112"),
    # Topteam .se con lavoro DK e CAP DK a 4 cifre (SE e' 3+2)
    riga3(slug_dominio="topteam.se", paese_raw="DK", prev_country="SE",
          new_country="DK", postal_code="1357"),
    # Dominio .ch con offerta in Liechtenstein (CAP 9490 condiviso)
    riga3(slug_dominio="mt-jobs.ch", paese_raw="LI", prev_country=None,
          new_country="LI", postal_code="9490"),
    # Francia .fr con offerta in La Reunion (DOM 974xx)
    riga3(slug_dominio="empleo.fr", paese_raw="RE", prev_country="FR",
          new_country="RE", postal_code="97400"),
    # Eede ZLD (Paesi Bassi) con CAP NL troncato a 4 cifre su dominio .be
    riga3(slug_dominio="ase.be", paese_raw="NL", prev_country="PL",
          new_country="NL", location="PL Eede ZLD", postal_code="4529"),
])
def test_g1_no_falsi_positivi(gx3, r):
    assert "G1" not in cls(r, gx3)


# ---------- G2 (sigla cantone/stato letta come paese in R1-R4) ----------

def test_g2_sh_cantone_svizzero(gx3):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location="Zürich/SH",
              stato_raw="State", prev_country="CH", prev_state="State",
              new_country="SH", slug_dominio="schillingconsulting.ch")
    assert "G2" in cls(r, gx3)


def test_g2_columbia_mo_letta_colombia(gx3):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location="Columbia",
              stato_raw="MO", prev_country="US", new_country="CO")
    assert "G2" in cls(r, gx3)


@pytest.mark.parametrize("loc,ps,nc", [
    ("Frankfurt, DE, 60327", "Delaware", "DE"),
    ("Richmond, BC", "Virginia", "CA"),
    ("Victoria, British Columbia, CA, V8W 2B", "North Carolina", "CA"),
    ("CA-AB-Enoch", "Utah", "CA"),
    ("Ontario", "Ontario", "CA"),
])
def test_g2_no_paese_sovrano_confermato(gx3, loc, ps, nc):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location=loc,
              prev_country="US", prev_state=ps, new_country=nc)
    assert "G2" not in cls(r, gx3)


# ---------- G3 (omonimo in altro paese quando il CAP contraddice) ----------

def test_g3_la_haye_cap_francese(gx3):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location="La Haye",
              prev_country="LA", prev_state="FR", new_country="NL",
              new_city="The Hague", postal_code="50250")
    assert "G3" in cls(r, gx3)


def test_g3_scotland_cap_gb(gx3):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location="Scotland (On-Site) ",
              prev_country="GB", prev_state="Scotland", prev_city="Glasgow",
              new_country="US", new_state="Pennsylvania", new_city="Scotland",
              postal_code="G2 1BP")
    assert "G3" in cls(r, gx3)


def test_g3_manchester_nh_cap_usa(gx3):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location="UrgentVet - Manchester",
              prev_country="GB", prev_state="New Hampshire", new_country="JM",
              postal_code="03103")
    assert "G3" in cls(r, gx3)


# ---------- G4 (token remoto letto come toponimo in R1-R4) ----------

@pytest.mark.parametrize("loc,pc,nc,ncy", [
    ("remote (EU)", "TO", "FR", "Eu"),
    ("EU - Remote", "TO", "FR", "Eu"),
    ("Remote, UK/EU", "GB", "TO", None),
    ("Remote (UK)", "GB", "RU", "Uk"),
    ("Fully-Remote: no on-site", "NO", "CH", "Fully"),
    ("Philippines (Fully Remote)", "PH", "CH", "Fully"),
    ("Remote - No clearance required", "US", "FO", None),
    ("Remote, PA", "US", "PA", None),
    ("Remote, VA", "US", "VA", None),
    ("Remote, WA", "US", "GH", "Wa"),
])
def test_g4_token_remoti(gx3, loc, pc, nc, ncy):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location=loc,
              prev_country=pc, new_country=nc, new_city=ncy)
    assert "G4" in cls(r, gx3)


@pytest.mark.parametrize("loc,pr,pc,nc,ncy", [
    ("Eu, Normandie, FR", None, "TO", "FR", None),
    ("Eu", None, "TO", "FR", "Eu"),
    ("DE - Remote, DE", None, "US", "DE", None),
    ("Remote - New Jersey", None, "US", "US", None),
    ("Remote (EU)", "DE", "DE", "DE", None),
    ("Armstrong, ON (this position is not remote)", None, "BE", "CA", None),
])
def test_g4_no_falsi_positivi(gx3, loc, pr, pc, nc, ncy):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location=loc,
              paese_raw=pr, prev_country=pc, new_country=nc, new_city=ncy)
    assert "G4" not in cls(r, gx3)


# ---------- G5 (prev coerente confermato dalla localita') ----------

def test_g5_ri_warwick(gx3):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location="RI, Warwick",
              prev_country="US", prev_state="Rhode Island", prev_city="Warwick",
              new_country="BM", new_state="Warwick")
    assert "G5" in cls(r, gx3)


def test_g5_rivers_remote(gx3):
    r = riga3(regola="R1_R2_R3_R4_localita_esplicita", location="Rivers (Remote)",
              prev_country="NG", prev_state="Rivers State", prev_city="Rivers",
              new_country="CA", new_state="Manitoba", new_city="Rivers")
    assert "G5" in cls(r, gx3)


# ---------- helper CAP / TLD ----------

def test_cap_paesi_placeholder_e_dom():
    assert cap_paesi("00000") == set()
    assert cap_paesi("99999") == set()
    assert "RE" in cap_paesi("97400")
    assert "BL" in cap_paesi("97133")
    assert "AR" not in cap_paesi("38016")
    assert "US" in cap_paesi("38016")


def test_tld_nazionale_piattaforme_e_secondi_livelli():
    assert tld_nazionale("https://www.stage.nl/stages/1", "stage.nl") == "NL"
    assert tld_nazionale("https://careers.werecruit.io/fr/norman/offres/1", "norman") is None
    assert tld_nazionale("https://findmeagoodjob.co.uk/j/1", "findmeagoodjob.co.uk") == "GB"
    assert tld_nazionale("https://acme.personio.de/job/1", "acme") is None


@pytest.mark.skipif(not (WORK / "insieme-sicuro-stretto2-20261216.txt.gz").exists()
                    or not SNAPSHOT_REALE.exists(), reason="artefatti stretto2 assenti")
def test_stretto3_smoke_su_file_reali():
    import duckdb

    from nivult.ats.geonames import configura_snapshot, resolver_globale
    base = WORK / "diagnosi-paese-20261217"
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'")
    with gzip.open(WORK / "insieme-sicuro-stretto2-20261216.txt.gz", "rt", encoding="utf-8") as f:
        ids = [r.strip() for r in f if r.strip()][:500]
    con.execute("CREATE TABLE s2 (job_id VARCHAR)")
    con.executemany("INSERT INTO s2 VALUES (?)", [(j,) for j in ids])
    rows = con.execute(f"""
        SELECT r.job_id, r.regola, r.location, r.paese_raw, r.stato_raw,
               r.prev_country, r.prev_state, r.prev_city, r.new_country,
               r.new_state, r.new_city, d.slug_dominio, d.url, d.postal_code
          FROM read_parquet('{base}/riparazioni.parquet') r
          JOIN s2 USING (job_id)
          LEFT JOIN read_parquet('{base}/dettagli.parquet') d USING (job_id)
    """).fetchall()
    con.close()
    configura_snapshot(SNAPSHOT_REALE)
    try:
        g = GeoIndici(SNAPSHOT_REALE)
        c2c = _indice_sigle_admin1(g)
        res = resolver_globale()
        viste = 0
        for t in rows:
            r = dict(zip(
                ["job_id", "regola", "location", "paese_raw", "stato_raw",
                 "prev_country", "prev_state", "prev_city", "new_country",
                 "new_state", "new_city", "slug_dominio", "url", "postal_code"], t))
            classifica_stretto3(r, g, c2c, res)
            viste += 1
        assert viste > 0
    finally:
        configura_snapshot(None)
