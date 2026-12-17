"""Test per l'insieme sicuro stretto (classi T/S/M/F/C/L/H/M2), senza snapshot reale."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripts.insieme_sicuro_stretto import (
    GeoIndici,
    _evidenza_regione,
    chiave_testo,
    classifica_riga,
)

WORK = Path("/mnt/HC_Volume_106941692/fix-paese")


@pytest.fixture()
def gx() -> GeoIndici:
    g = GeoIndici()
    g.admin1_per_nome = {
        "minnesota": {("US", "MN")}, "louisiana": {("US", "LA")},
        "massachusetts": {("US", "MA")}, "delaware": {("US", "DE")},
        "arkansas": {("US", "AR")}, "pennsylvania": {("US", "PA")},
        "virginia": {("US", "VA")}, "california": {("US", "CA")},
        "texas": {("US", "TX")}, "tennessee": {("US", "TN")},
        "baden-wurttemberg": {("DE", "01")}, "uusimaa": {("FI", "01")},
        "fribourg": {("CH", "FR")}, "lombardy": {("IT", "09")},
    }
    g.admin1_nome = {("US", k): v for v, (k,) in
                     [(v, (k,)) for k, v in
                      {"MN": "Minnesota", "LA": "Louisiana", "MA": "Massachusetts",
                       "DE": "Delaware", "AR": "Arkansas", "PA": "Pennsylvania",
                       "VA": "Virginia", "CA": "California", "TX": "Texas",
                       "TN": "Tennessee"}.items()]}
    g.admin1_nome.update({("DE", "01"): "Baden-Wurttemberg", ("FI", "01"): "Uusimaa",
                          ("CH", "FR"): "Fribourg", ("IT", "09"): "Lombardy"})
    g.sigla_a = {sig: {(cc, nome)} for sig, cc, nome in [
        ("MN", "US", "Minnesota"), ("LA", "US", "Louisiana"),
        ("MA", "US", "Massachusetts"), ("DE", "US", "Delaware"),
        ("AR", "US", "Arkansas"), ("PA", "US", "Pennsylvania"),
        ("VA", "US", "Virginia"), ("CA", "US", "California"),
        ("TX", "US", "Texas"), ("TN", "US", "Tennessee")]}
    g.city_admin1 = {
        ("malvern", "US"): {"AR", "PA"}, ("cambridge", "US"): {"MA"},
        ("stuttgart", "US"): {"AR"}, ("freiburg", "DE"): {"01"},
        ("heidenheim an der brenz", "DE"): {"01"}, ("baker", "US"): {"LA", "MN"},
        ("alexandria", "US"): {"VA", "LA"}, ("manchester", "GB"): {"ENG"},
        ("naples", "US"): {"FL"}, ("suzzara", "IT"): {"09"},
    }
    g.city_names_per_cc = {
        "US": {"malvern", "cambridge", "stuttgart", "baker", "alexandria"},
        "DE": {"freiburg"}, "IT": {"suzzara"}, "GB": {"manchester"},
    }
    g.country_names = {"united states": "US", "germany": "DE", "finland": "FI",
                       "switzerland": "CH", "united kingdom": "GB",
                       "italy": "IT", "sweden": "SE"}
    _popola_indici_alias(g)
    return g


def _popola_indici_alias(g: GeoIndici) -> None:
    for nome, cc in g.country_names.items():
        g.country_aliases[chiave_testo(nome)].add(cc)
    for (cc, codice), nome in g.admin1_nome.items():
        g.admin1_alias_per_cc[cc][chiave_testo(nome)].add(codice)
    for (nome, cc), codici in g.city_admin1.items():
        for codice in codici:
            g.city_alias_per_cc[cc][chiave_testo(nome)].add((codice, nome))
        g.city_names_per_cc[cc].add(nome)


def riga(**kw) -> dict:
    base = {"job_id": "x", "regola": "R5_feed_raw", "location": None,
            "paese_raw": None, "stato_raw": None, "prev_country": None,
            "new_country": None, "prev_state": None, "new_state": None,
            "prev_city": None, "new_city": None}
    base.update(kw)
    return base


# ---------- T ----------

def test_t_territorio_nel_feed_esito_sovrano(gx):
    r = riga(paese_raw="US", stato_raw="Puerto Rico", new_country="US",
             new_state="Texas", new_city="San Juan")
    assert classifica_riga(r, gx) == frozenset({"T"})


def test_t_sigla_pr(gx):
    r = riga(paese_raw="US", stato_raw="PR", new_country="US",
             new_state="Texas", new_city="San Juan")
    assert "T" in classifica_riga(r, gx)


def test_t_no_se_esito_terrggitorio(gx):
    r = riga(paese_raw="PR", stato_raw="PR", new_country="PR",
             new_state="Puerto Rico", new_city="San Juan")
    assert "T" not in classifica_riga(r, gx)


def test_t_no_se_sigla_normale(gx):
    r = riga(paese_raw="US", stato_raw="TX", new_country="US",
             new_state="Texas", new_city="Houston")
    assert "T" not in classifica_riga(r, gx)


def test_t_no_solo_paese_db_finto(gx):
    # VC (Saint Vincent) come paese DB finto NON e' T: e' il motivo della riparazione
    r = riga(paese_raw="US", stato_raw="NC", prev_country="VC",
             new_country="US", new_state="North Carolina", new_city="Charlotte")
    assert "T" not in classifica_riga(r, gx)


def test_t_segmento_localita(gx):
    r = riga(paese_raw="US", location="San Juan, PR", new_country="US",
             new_state="Texas", new_city="San Juan")
    assert "T" in classifica_riga(r, gx)


# ---------- S ----------

def test_s_solo_paese_citta_ambigua(gx):
    r = riga(paese_raw="US", location="Malvern", new_country="US",
             new_state="Arkansas", new_city="Malvern")
    assert classifica_riga(r, gx) == frozenset({"S"})


def test_s_no_se_sigla_evidente(gx):
    r = riga(paese_raw="us", stato_raw="VA", location="Alexandria",
             prev_country="EG", new_country="US", new_state="Virginia",
             new_city="Alexandria")
    assert "S" not in classifica_riga(r, gx)


def test_s_no_se_sigla_nella_localita(gx):
    r = riga(paese_raw="US", location="Savage, MN 55378", new_country="US",
             new_state="Minnesota", new_city="Savage")
    assert "S" not in classifica_riga(r, gx)


def test_s_contraddittorio_stuttgart(gx):
    r = riga(paese_raw="US", stato_raw="DE", location="Stuttgart",
             prev_country="DE", new_country="US", new_state="Delaware",
             new_city="Stuttgart")
    assert "S" in classifica_riga(r, gx)


def test_s_no_conflitto_cambridge_ma(gx):
    r = riga(paese_raw="US", stato_raw="MA", location="Cambridge",
             prev_country="GB", new_country="US", new_state="Massachusetts",
             new_city="Cambridge")
    assert "S" not in classifica_riga(r, gx)


def test_s_no_de_sigla_bw_citta_in_regione(gx):
    r = riga(paese_raw="DE", stato_raw="BW", location="Freiburg im Breisgau",
             prev_country="CH", new_country="DE", new_state="Baden-Wurttemberg",
             new_city="Freiburg")
    assert "S" not in classifica_riga(r, gx)


def test_s_no_citta_univoca(gx):
    r = riga(paese_raw="DE", location="Heidenheim, DE, 89518",
             prev_country="US", new_country="DE", new_state="Baden-Wurttemberg",
             new_city="Heidenheim an der Brenz")
    assert "S" not in classifica_riga(r, gx)


def test_s_sr_ignorato_dal_resolver(gx):
    # feed dichiara Minnesota ma il resolver scrive Louisiana: rischio -> S
    r = riga(paese_raw="US", stato_raw="Minnesota", location="Baker",
             prev_country="UM", new_country="US", new_state="Louisiana",
             new_city="Baker")
    assert "S" in classifica_riga(r, gx)


def test_s_no_r1_senza_paese_feed(gx):
    r = riga(regola="R1_R2_R3_R4_localita_esplicita", location="Manchester",
             prev_country="JM", new_country="GB", new_state="England",
             new_city="Manchester")
    assert "S" not in classifica_riga(r, gx)


# ---------- M ----------

def test_m_lista_puntovirgola(gx):
    r = riga(location="San Francisco; Seattle", new_country="US")
    assert "M" in classifica_riga(r, gx)


def test_m_n_locations(gx):
    r = riga(location="3 Locations", paese_raw="US", new_country="US")
    assert "M" in classifica_riga(r, gx)


def test_m_no_entita_html(gx):
    r = riga(location="&nbsp;Suzzara (MN).", paese_raw="IT", new_country="IT",
             new_state="Lombardy", new_city="Suzzara")
    assert "M" not in classifica_riga(r, gx)


def test_m_no_pipe_coordinate(gx):
    r = riga(location="Raleigh, NC 27602 | 35.776789 | -78.639324",
             new_country="US")
    assert "M" not in classifica_riga(r, gx)


def test_m_no_singola_sede_ats(gx):
    r = riga(location="US-MN-St. Paul", new_country="US")
    assert "M" not in classifica_riga(r, gx)


# ---------- F ----------

def test_f_feed_implausibile_vs_db_coerente(gx):
    r = riga(paese_raw="TM", prev_country="FI", prev_state="Uusimaa",
             new_country="TM", new_state=None, new_city=None)
    assert classifica_riga(r, gx) == frozenset({"F"})


def test_f_no_se_citta_del_paese_feed_nel_testo(gx):
    r = riga(paese_raw="DE", prev_country="CH", prev_state="Fribourg",
             location="Freiburg", new_country="DE", new_state="Baden-Wurttemberg",
             new_city="Freiburg")
    assert "F" not in classifica_riga(r, gx)


def test_f_no_se_paese_db_finto(gx):
    # paese DB EG/Alexandria non e' una coppia coerente admin1: non e' F
    r = riga(paese_raw="US", prev_country="EG", prev_state="Alexandria",
             location="Alexandria", new_country="US", new_state="Virginia",
             new_city="Alexandria")
    assert "F" not in classifica_riga(r, gx)


def test_f_no_se_citta_multi_parola_nel_testo(gx):
    # «Santa Clara» e' a due parole: il token singolo non basta, servono n-gram
    g = gx
    g.city_names_per_cc["US"].add("santa clara")
    r = riga(paese_raw="US", prev_country="CU", prev_state="Villa Clara Province",
             location="Santa Clara", new_country="US", new_state="California",
             new_city="Santa Clara")
    assert "F" not in classifica_riga(r, g)


def test_f_no_se_uguale_paese_db(gx):
    r = riga(paese_raw="US", prev_country="US", prev_state="Delaware",
             new_country="US", new_state="Virginia", new_city="Reston")
    assert "F" not in classifica_riga(r, gx)


def test_t_la_reunion_con_articolo(gx):
    r = riga(paese_raw="FR", stato_raw="La Réunion", location="Saint Pierre",
             prev_country="MU", new_country="FR", new_state="Provence-Alpes",
             new_city="Saint-Pierre")
    assert "T" in classifica_riga(r, gx)


def test_s_ambigua_quando_ncity_nullo(gx):
    # «Malvern» rc=US senza stato: la citta' scritta e' NULL ma il token della
    # localita' e' ambiguo (AR/PA) -> la regione dedotta e' a caso -> S
    r = riga(paese_raw="US", location="Malvern", new_country="US",
             new_state="New Jersey", new_city=None)
    assert "S" in classifica_riga(r, gx)


def test_s_no_sigla_sr_con_citta_nulla(gx):
    # «Columbia» rc=US rs=SC -> South Carolina: la sigla del feed regge anche
    # senza citta' scritta (non c'e' nulla che la contraddica)
    g = gx
    g.admin1_per_nome["south carolina"] = {("US", "SC")}
    g.sigla_a["SC"] = {("US", "South Carolina")}
    r = riga(paese_raw="us", stato_raw="SC", location="Columbia",
             new_country="US", new_state="South Carolina", new_city=None)
    assert "S" not in classifica_riga(r, g)


def test_s_no_contea_gb(gx):
    # «Burton-on-Trent, Staffordshire»: la contea e' prova di England
    r = riga(paese_raw="United Kingdom", stato_raw="Staffordshire",
             location="Burton-on-trent", new_country="GB", new_state="England",
             new_city="Burton upon Trent")
    assert "S" not in classifica_riga(r, gx)


def test_s_alias_regione_nel_testo(gx):
    # «Hessen» e' alias di Hesse/DE: la regione e' evidenziata -> NON S.
    # («DE» invece resta ambiguo: alias a 2 lettere da codice paese esclusi,
    # vedi test_s_contraddittorio_stuttgart.)
    g = gx
    g.admin1_per_nome["hesse"] = {("DE", "05")}
    g._cache_alias_admin1[("DE", "05")] = {"hesse", "hessen"}
    r = riga(paese_raw="DE", stato_raw="Hessen", location="Limburg a. d. Lahn",
             prev_country="NL", new_country="DE", new_state="Hesse",
             new_city=None)
    assert "S" not in classifica_riga(r, g)


def test_f_alias_sr(gx):
    g = gx
    g.alias_cc = {"hessen": {"DE"}}
    g.admin1_per_nome["limburg"] = {("NL", "LI")}
    r = riga(paese_raw="DE", stato_raw="Hessen", location="Limburg a. d. Lahn",
             prev_country="NL", prev_state="Limburg", new_country="DE",
             new_state="Hesse", new_city=None)
    assert "F" not in classifica_riga(r, g)


def test_chiave_testo():
    assert chiave_testo("La Réunion (974)") == "la reunion 974"
    assert chiave_testo(None) == ""


# ---------- C (paese nominato in localita' != paese nuovo) ----------

@pytest.fixture()
def gx_esteso(gx: GeoIndici) -> GeoIndici:
    g = gx
    g.country_names.update({
        "australia": "AU", "cuba": "CU", "france": "FR", "canada": "CA",
        "lebanon": "LB", "india": "IN", "turkey": "TR",
    })
    for nome, cc in [("australia", "AU"), ("cuba", "CU"), ("france", "FR"),
                     ("canada", "CA"), ("lebanon", "LB"), ("india", "IN"),
                     ("turkey", "TR"), ("deutschland", "DE")]:
        g.country_aliases[nome].add(cc)
    g.admin1_nome.update({
        ("AU", "02"): "New South Wales", ("AU", "05"): "South Australia",
        ("FR", "11"): "Île-de-France", ("US", "IN"): "Indiana",
        ("US", "IL"): "Illinois", ("US", "MO"): "Missouri",
        ("US", "FL"): "Florida", ("US", "WI"): "Wisconsin",
        ("US", "KS"): "Kansas", ("US", "DE"): "Delaware",
        ("GB", "ENG"): "England",
        ("GB", "WLS"): "Wales", ("GB", "NIR"): "Northern Ireland",
        ("CH", "SZ"): "Schwyz", ("CH", "ZH"): "Zurich", ("CH", "BE"): "Bern",
        ("PE", "LMA"): "Lima Province", ("PE", "15"): "Lima region",
    })
    for (cc, cod), nome in list(g.admin1_nome.items()):
        g.admin1_alias_per_cc[cc][chiave_testo(nome)].add(cod)
    g.admin1_alias_per_cc["FR"]["ile de france"].add("11")
    g.admin1_alias_per_cc["FR"]["île de france"].add("11")
    g.admin1_alias_per_cc["DE"]["bayern"].add("02")
    g.admin1_alias_per_cc["DE"]["bavaria"].add("02")
    g.admin1_alias_per_cc["US"]["in"].add("IN")
    g.admin1_alias_per_cc["US"]["la"].add("LA")
    g.admin1_alias_per_cc["US"]["ca"].add("CA")
    g.admin1_alias_per_cc["US"]["pa"].add("PA")
    g.admin1_alias_per_cc["US"]["ny"].add("NY")
    g.admin1_alias_per_cc["CH"]["sz"].add("SZ")
    g.sigla_a.update({
        "IN": {("US", "indiana")}, "LA": {("US", "louisiana")},
        "CA": {("US", "california")}, "PA": {("US", "pennsylvania")},
        "NY": {("US", "new york")}, "IL": {("US", "illinois")},
        "MO": {("US", "missouri")}, "FL": {("US", "florida")},
        "TX": {("US", "texas")}, "WA": {("US", "washington")},
        "DE": {("US", "delaware")}, "WI": {("US", "wisconsin")},
        "KS": {("US", "kansas")},
    })
    nuove_citta = [
        ("australia", "CU", "03"), ("paris", "FR", "11"),
        ("sydney", "AU", "02"), ("darwin", "AU", "03"),
        ("adelaide", "AU", "05"), ("lebanon", "US", "IN"),
        ("lebanon", "US", "TN"), ("los angeles", "US", "CA"),
        ("bern", "CH", "BE"), ("norwich", "GB", "ENG"),
        ("newcastle upon tyne", "GB", "ENG"), ("newcastle", "GB", "NIR"),
        ("newcastle under lyme", "GB", "ENG"),
        ("burton upon trent", "GB", "ENG"),
        ("springfield", "US", "MO"), ("springfield", "US", "IL"),
        ("baton rouge", "US", "LA"), ("indianapolis", "US", "IN"),
        ("dover", "US", "DE"), ("dover", "US", "NH"),
        ("austin", "US", "TX"), ("washington", "US", "PA"),
        ("washington", "US", "DC"), ("warrington", "US", "FL"),
        ("zurich", "CH", "ZH"), ("pfaffikon", "CH", "SZ"),
        ("pfaffikon", "CH", "ZH"), ("denver", "US", "CO"),
        ("long beach", "US", "CA"), ("raleigh", "US", "NC"),
        ("durham", "US", "NC"), ("el segundo", "US", "CA"),
        ("boulder", "US", "CO"), ("boulder city", "US", "NV"),
        ("karlsruhe", "DE", "01"), ("toronto", "CA", "08"),
    ]
    for nome, cc, cod in nuove_citta:
        g.city_admin1.setdefault((nome, cc), set()).add(cod)
        g.city_alias_per_cc[cc][nome].add((cod, nome))
        g.city_names_per_cc.setdefault(cc, set()).add(nome)
    g.city_alias_per_cc["GB"]["newcastle"].add(("ENG", "newcastle upon tyne"))
    g.city_alias_per_cc["GB"]["newcastle"].add(("NIR", "newcastle"))
    g.city_alias_per_cc["GB"]["burton"].add(("ENG", "burton upon trent"))
    g.city_alias_per_cc["US"]["boulder"].add(("NV", "boulder city"))
    g.admin1_nome[("US", "CO")] = "Colorado"
    g.admin1_nome[("US", "NC")] = "North Carolina"
    g.admin1_nome[("US", "TN")] = "Tennessee"
    g.admin1_alias_per_cc["US"]["co"].add("CO")
    g.admin1_alias_per_cc["US"]["nc"].add("NC")
    g.admin1_alias_per_cc["US"]["tn"].add("TN")
    g.admin1_alias_per_cc["US"]["ks"].add("KS")
    g.admin1_alias_per_cc["US"]["wi"].add("WI")
    g.admin1_alias_per_cc["US"]["de"].add("DE")
    g.admin1_alias_per_cc["AU"]["nsw"].add("02")
    g.admin1_alias_per_cc["AU"]["sa"].add("05")
    g.admin1_alias_per_cc["AU"]["act"].add("01")
    g.admin1_alias_per_cc["AU"]["nt"].add("03")
    return g


def test_c_australia_feed_cuba_errore_campione6(gx_esteso):
    r = riga(location="Australia", paese_raw="Cuba", stato_raw="Matanzas",
             prev_country="AU", new_country="CU", new_state="Matanzas Province",
             new_city=None)
    assert "C" in classifica_riga(r, gx_esteso)


def test_c_paese_in_coda_diverso(gx_esteso):
    r = riga(location="Sydney, Australia", paese_raw="Cuba", new_country="CU",
             new_city=None)
    assert "C" in classifica_riga(r, gx_esteso)


def test_c_alias_linguistico(gx_esteso):
    r = riga(location="Berlin, Deutschland", paese_raw="US", new_country="US")
    assert "C" in classifica_riga(r, gx_esteso)


def test_c_no_paese_confermato(gx_esteso):
    r = riga(location="Sydney, Australia", paese_raw="AU", new_country="AU",
             new_state="New South Wales", new_city="Sydney")
    assert "C" not in classifica_riga(r, gx_esteso)


def test_c_no_citta_omonima_con_stato(gx_esteso):
    r = riga(location="Lebanon, IN", paese_raw="US", stato_raw="IN",
             prev_country="LB", new_country="US", new_state="Indiana",
             new_city="Lebanon")
    assert "C" not in classifica_riga(r, gx_esteso)


def test_c_no_sigla_ca_california(gx_esteso):
    r = riga(location="Los Angeles, CA", prev_country="CA", new_country="US",
             new_state="California", new_city="Los Angeles")
    assert "C" not in classifica_riga(r, gx_esteso)


def test_c_no_cantone_be_indirizzo(gx_esteso):
    r = riga(location="Stauffacherstrasse 65, 3003 Bern BE", paese_raw="CH",
             new_country="CH", new_state="Bern", new_city="Bern")
    assert "C" not in classifica_riga(r, gx_esteso)


def test_c_no_contea_norfolk(gx_esteso):
    r = riga(location="Norwich, Norfolk", paese_raw="GB", stato_raw="Norfolk",
             new_country="GB", new_state="England", new_city="Norwich")
    assert "C" not in classifica_riga(r, gx_esteso)


# ---------- L (regione in conflitto senza prova) ----------

def test_l_la_crosse_omografo_la_errore_campione6(gx_esteso):
    r = riga(location="La Crosse, United States", prev_country="LA",
             prev_state="Wisconsin", new_country="US", new_state="Louisiana",
             new_city=None)
    assert "L" in classifica_riga(r, gx_esteso)


def test_l_sovrascrive_admin1_db_senza_prova(gx_esteso):
    r = riga(location="La Crosse, United States", prev_country="US",
             prev_state="Wisconsin", new_country="US", new_state="Louisiana",
             new_city=None)
    assert "L" in classifica_riga(r, gx_esteso)


def test_l_de_omografo_delaware(gx_esteso):
    r = riga(location="Dover", paese_raw="US", prev_country="DE", new_country="US",
             new_state="Delaware", new_city="Dover")
    assert "L" in classifica_riga(r, gx_esteso)


def test_l_no_prova_sigla_maiuscola_in_loc(gx_esteso):
    r = riga(location="Baton Rouge, LA", prev_country="LA", new_country="US",
             new_state="Louisiana", new_city="Baton Rouge")
    assert "L" not in classifica_riga(r, gx_esteso)


def test_l_no_citta_univoca_in_admin1(gx_esteso):
    r = riga(location="Indianapolis", prev_country="IN", new_country="US",
             new_state="Indiana", new_city="Indianapolis")
    assert "L" not in classifica_riga(r, gx_esteso)


def test_l_no_prova_feed_cambia_regione_db(gx_esteso):
    r = riga(location="Austin, TX", paese_raw="US", stato_raw="TX",
             prev_country="US", prev_state="California", new_country="US",
             new_state="Texas", new_city="Austin")
    assert "L" not in classifica_riga(r, gx_esteso)


def test_l_evidenza_regione_la_non_e_louisiana(gx_esteso):
    assert not _evidenza_regione(
        gx_esteso, "US", None, "La Crosse, United States", "Louisiana", None)
    assert _evidenza_regione(
        gx_esteso, "US", None, "Baton Rouge, LA", "Louisiana", "Baton Rouge")


# ---------- H (citta' omonima/derivata con contea/stato) ----------

def test_h_newcastle_staffordshire_errore_campione6(gx_esteso):
    r = riga(location="Newcastle, Staffordshire", paese_raw="United Kingdom",
             stato_raw="Staffordshire", prev_country="AU", new_country="GB",
             new_state="England", new_city="Newcastle upon Tyne")
    assert "H" in classifica_riga(r, gx_esteso)


def test_h_contraddizione_admin1(gx_esteso):
    r = riga(location="Springfield, KS", paese_raw="US", stato_raw="KS",
             prev_country="US", new_country="US", new_state="Missouri",
             new_city="Springfield")
    assert "H" in classifica_riga(r, gx_esteso)


def test_h_no_parigi_ile_de_france(gx_esteso):
    r = riga(location="Paris, Île-de-France", paese_raw="FR", new_country="FR",
             new_state="Île-de-France", new_city="Paris")
    assert "H" not in classifica_riga(r, gx_esteso)


def test_h_no_burton_upon_trent_scritto_per_esteso(gx_esteso):
    r = riga(location="Burton-on-Trent, Staffordshire", paese_raw="GB",
             stato_raw="Staffordshire", new_country="GB", new_state="England",
             new_city="Burton upon Trent")
    assert "H" not in classifica_riga(r, gx_esteso)


def test_h_no_prefisso_ats_pa_washington(gx_esteso):
    r = riga(location="PA - Washington", prev_country="PA", new_country="US",
             new_state="Pennsylvania", new_city="Washington")
    assert "H" not in classifica_riga(r, gx_esteso)


def test_h_no_coppia_feed_citta_stato(gx_esteso):
    r = riga(location="Warrington", paese_raw="US", stato_raw="Pennsylvania",
             prev_country="GB", new_country="US", new_state="Pennsylvania",
             new_city="Warrington")
    assert "H" not in classifica_riga(r, gx_esteso)


# ---------- M2 (multi-sede con virgole/congiunzioni e >=2 citta') ----------

def test_m2_zurich_oder_pfaffikon(gx_esteso):
    r = riga(location="Zürich oder Pfäffikon SZ", paese_raw="CH",
             prev_country="SZ", new_country="CH", new_state="Schwyz", new_city=None)
    assert "M2" in classifica_riga(r, gx_esteso)


def test_m2_lista_virgole_au(gx_esteso):
    r = riga(location="Woden ACT, Sydney NSW, Darwin NT, Adelaide SA,",
             paese_raw="AU", new_country="AU", new_state="New South Wales",
             new_city="Sydney")
    assert "M2" in classifica_riga(r, gx_esteso)


@pytest.mark.parametrize("loc", [
    "Denver, CO or Long Beach, CA",
    "Denver und Long Beach",
    "Raleigh/Durham",
    "Raleigh and Durham",
])
def test_m2_congiunzioni_e_slash(gx_esteso, loc):
    r = riga(location=loc, paese_raw="US", new_country="US", new_city="Denver")
    assert "M2" in classifica_riga(r, gx_esteso)


def test_m2_no_parigi_ile_de_france(gx_esteso):
    r = riga(location="Paris, Île-de-France", paese_raw="FR", new_country="FR",
             new_state="Île-de-France", new_city="Paris")
    assert "M2" not in classifica_riga(r, gx_esteso)


def test_m2_no_visayas_and_mindanao(gx_esteso):
    r = riga(location="Visayas and Mindanao", paese_raw="PH", stato_raw="Philippines",
             new_country="PH", new_city=None)
    assert "M2" not in classifica_riga(r, gx_esteso)


def test_m2_no_trinidad_and_tobago(gx_esteso):
    gx_esteso.country_aliases["trinidad and tobago"].add("TT")
    r = riga(location="Trinidad and Tobago", new_country="TT")
    assert "M2" not in classifica_riga(r, gx_esteso)


@pytest.mark.parametrize("loc,ncity", [
    ("El Segundo, California, United States", "El Segundo"),
    ("Boulder, CO", "Boulder"),
    ("Baton Rouge, LA", "Baton Rouge"),
    ("Hinterm Hauptbahnhof 3-5, 76137 Karlsruhe", "Karlsruhe"),
])
def test_m2_no_singola_citta_con_regione_o_via(gx_esteso, loc, ncity):
    r = riga(location=loc, new_country="US" if "Karlsruhe" not in loc else "DE",
             new_city=ncity)
    assert "M2" not in classifica_riga(r, gx_esteso)


# ---------- integrazione leggera sui file reali ----------

@pytest.mark.skipif(not (WORK / "insieme-sicuro-20261216.txt.gz").exists(),
                    reason="file del giro 5 assenti")
def test_classifica_su_righe_reali():
    import gzip

    from scripts.insieme_sicuro_stretto import GeoIndici as GI
    with gzip.open(WORK / "insieme-sicuro-20261216.txt.gz", "rt",
                   encoding="utf-8") as f_sicuri:
        sicuri = {r.strip() for r in f_sicuri if r.strip()}
    g = GI("/opt/nivult/wave3-snapshots/geonames.sqlite3")
    viste = 0
    with gzip.open(WORK / "giro5-salva-righe-20261216.jsonl.gz", "rt",
                   encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r["job_id"] not in sicuri:
                continue
            viste += 1
            classifica_riga(r, g)  # non deve sollevare
            if viste >= 3000:
                break
    assert viste == 3000
