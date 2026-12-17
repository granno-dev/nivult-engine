"""Nomi di paese -> ISO2: l'unica tabella di alias, per stringa INTERA.

Le fonti scrivono il paese nella propria lingua («Nederland», «België»,
«Schweiz», «España»): GeoNames in modalita' legacy e `_NOMI_PAESI` di
mantenimento ne conoscevano pochissimi. Qui stanno i nomi in inglese,
nella lingua o lingue ufficiali e nelle principali lingue europee
(it, fr, de, es, pt, nl, pl).

Regole, tutte misurate sugli errori passati:
  - confronto sulla stringa intera, normalizzata per maiuscole, accenti e
    punteggiatura. MAI prefissi o troncamenti: `paese[:2]` ha dato
    «Nederland» -> NE (Niger) e «Nigeria» -> NI;
  - i nomi ambigui con una citta', uno stato o un altro paese NON stanno
    in tabella e restano al comportamento che avevano: Georgia, Jersey,
    Jordan, Lebanon, Peru, Panama (City), Guinea, Congo, Dominica, Mexico
    (Missouri). «Niger» e «Nigeria» sono due voci distinte e esatte;
  - un nome di paese da solo vince sull'omonima citta' («Nederland» -> NL),
    ma chi lo usa deve verificare che non ci sia altro contesto
    («Nederland, CO» e' una cittadina americana).
"""

from __future__ import annotations

import re
import unicodedata

ALIAS_PER_ISO: dict[str, tuple[str, ...]] = {
    "NL": ("netherlands", "the netherlands", "nederland", "nederlanden", "paesi bassi", "olanda",
           "pays-bas", "niederlande", "paises bajos", "paises baixos", "holanda",
           "holandia", "kingdom of the netherlands"),
    "BE": ("belgium", "belgie", "belgique", "belgien", "belgio", "belgica", "belgia"),
    "DE": ("germany", "deutschland", "germania", "allemagne", "alemania", "alemanha",
           "duitsland", "niemcy", "bundesrepublik deutschland", "federal republic of germany"),
    "CH": ("switzerland", "schweiz", "suisse", "svizzera", "svizra", "suiza", "suica",
           "zwitserland", "szwajcaria", "swiss confederation"),
    "AT": ("osterreich", "autriche", "oostenrijk", "austria"),
    "FR": ("france", "francia", "frankreich", "frankrijk", "franca", "francja"),
    "IT": ("italy", "italia", "italien", "italie", "italie", "italia", "wlochy", "italiaanse republiek"),
    "ES": ("spain", "espana", "spagna", "espagne", "spanien", "spanje", "hiszpania", "reino de espana"),
    "PT": ("portugal", "portogallo", "portugalia"),
    "LU": ("luxembourg", "luxemburg", "lussemburgo", "luxemburgo", "letzebuerg", "luksemburg"),
    "IE": ("ireland", "eire", "irlanda", "irlande", "irland", "ierland", "irlandia"),
    "GB": ("united kingdom", "great britain", "regno unito", "royaume uni", "vereinigtes konigreich",
           "reino unido", "verenigd koninkrijk", "wielka brytania", "zjednoczone krolestwo"),
    "SE": ("sweden", "sverige", "svezia", "suede", "schweden", "suecia", "zweden", "szwecja"),
    "NO": ("norway", "norge", "noreg", "norvegia", "norvege", "norwegen", "noruega", "noorwegen", "norwegia"),
    "DK": ("denmark", "danmark", "danimarca", "danemark", "danemarca", "dinamarca", "denemarken", "dania"),
    "FI": ("finland", "suomi", "finlandia", "finlande", "finnland", "finlandia"),
    "IS": ("iceland", "islanda", "islande", "islandia", "ijsland"),
    "PL": ("poland", "polska", "polonia", "pologne", "polen", "polonia", "polonia"),
    "CZ": ("czech republic", "czechia", "cesko", "ceska republika", "repubblica ceca", "republique tcheque",
           "tschechien", "republica checa", "tsjechie", "czechy"),
    "SK": ("slovakia", "slovensko", "slovacchia", "slovaquie", "slowakei", "eslovaquia", "slowakije", "slowacja"),
    "HU": ("hungary", "magyarorszag", "ungheria", "hongrie", "ungarn", "hungria", "hongarije", "wegry"),
    "RO": ("romania", "romania", "roumanie", "rumanien", "rumania", "roemenie", "rumunia"),
    "BG": ("bulgaria", "balgariya", "bulgarie", "bulgarien", "bulgarije", "bulgarie"),
    "GR": ("greece", "hellas", "ellada", "grecia", "grece", "griechenland", "grecia", "griekenland", "grecja"),
    "HR": ("croatia", "hrvatska", "croazia", "croatie", "kroatien", "croacia", "kroatie", "chorwacja"),
    "SI": ("slovenia", "slovenija", "slovenie", "slowenien", "eslovenia", "slovenie", "slowenia"),
    "RS": ("serbia", "srbija", "serbie", "serbien", "servia", "servie", "serbia"),
    "EE": ("estonia", "eesti", "estonie", "estland", "estonia", "estonia"),
    "LV": ("latvia", "latvija", "lettonia", "lettonie", "lettland", "letonia", "letland", "lotwa"),
    "LT": ("lithuania", "lietuva", "lituania", "lituanie", "litauen", "lituania", "litouwen", "litwa"),
    "TR": ("turkey", "turkiye", "turchia", "turquie", "turkei", "turquia", "turkije", "turcja"),
    "UA": ("ukraine", "ukraina", "ucraina", "ucrania", "oekraine"),
    "RU": ("russia", "russland", "russie", "rusia", "rusland", "rosja", "russian federation"),
    "US": ("united states", "united states of america", "usa", "u s a", "stati uniti",
           "etats unis", "vereinigte staaten", "estados unidos", "verenigde staten", "stany zjednoczone"),
    "CA": ("canada", "kanada", "canada"),
    "MX": ("mexique", "mexiko", "messico", "meksyk", "estados unidos mexicanos"),
    "BR": ("brazil", "brasil", "brasile", "bresil", "brasilien", "brazilie", "brazylia"),
    "AR": ("argentina", "argentine", "argentinien", "argentynia"),
    "CL": ("chile", "cile", "chili", "chile"),
    "CO": ("colombia", "colombie", "kolumbien", "kolumbia"),
    "NG": ("nigeria",),
    "NE": ("niger",),
    "ZA": ("south africa", "sudafrica", "afrique du sud", "sudafrika", "africa do sul",
           "zuid afrika", "republika poludniowej afryki", "republic of south africa"),
    "MA": ("morocco", "maroc", "marocco", "marokko", "marruecos", "marrocos", "maroko"),
    "DZ": ("algeria", "algerie", "algerien", "argelia", "algerije", "algieria"),
    "TN": ("tunisia", "tunisie", "tunesien", "tunez", "tunesie", "tunezja"),
    "EG": ("egypt", "egitto", "egypte", "agypten", "egipto", "egypte", "egipt"),
    "KE": ("kenya", "kenia", "kenia"),
    "MY": ("malaysia", "malesia", "malaisie", "malaysien", "malasia", "maleisie", "malezja"),
    "NZ": ("new zealand", "nuova zelanda", "nouvelle zelande", "neuseeland", "nueva zelanda",
           "nova zelandia", "nieuw zeeland", "nowa zelandia"),
    "AU": ("australia", "australie", "australien", "australia", "australie", "australia"),
    "JP": ("japan", "giappone", "japon", "japao", "japon", "japonia", "nippon"),
    "CN": ("china", "cina", "chine", "volksrepublik china", "peoples republic of china", "chiny"),
    "IN": ("india", "inde", "indien", "indie", "indie"),
    "SG": ("singapore", "singapour", "singapur", "singapura", "singapur"),
    "AE": ("united arab emirates", "uae", "emirati arabi uniti", "emirats arabes unis",
           "vereinigte arabische emirate", "emiratos arabes unidos", "emirados arabes unidos"),
    "SA": ("saudi arabia", "arabia saudita", "arabie saoudite", "saudi arabien", "arabia saudi"),
    "IL": ("israel", "israele", "israel", "izrael"),
    "KR": ("south korea", "corea del sud", "coree du sud", "sudkorea", "corea del sur", "republic of korea"),
    "PH": ("philippines", "filippine", "philippinen", "filipinas", "filipijnen", "filipiny"),
    "ID": ("indonesia", "indonesie", "indonesien", "indonezja"),
    "VN": ("vietnam", "viet nam", "vietnam"),
    "TH": ("thailand", "thailandia", "thailande", "tailandia", "tajlandia"),
    "PK": ("pakistan", "pakistan"),
    "CY": ("cyprus", "cipro", "chypre", "zypern", "chipre", "cyprus", "cypr"),
    "MT": ("malta", "malte", "malta"),
    "AL": ("albania", "albanie", "albanien"),
    "BA": ("bosnia and herzegovina", "bosnia ed erzegovina", "bosnie herzegovine",
           "bosnien und herzegowina", "bosnia y herzegovina", "bosnia herzegovina"),
    "MK": ("north macedonia", "macedonia del nord", "macedoine du nord", "nordmazedonien", "macedonia"),
    "ME": ("montenegro", "montenegro"),
    "MD": ("moldova", "moldavia", "moldavie", "moldawien"),
    "BY": ("belarus", "bielorussia", "bielorussie", "weissrussland", "belarus", "bialorus"),
    "LI": ("liechtenstein",),
    "MC": ("principality of monaco",),
    "SM": ("san marino",),
    "AD": ("andorra", "andorre", "andorra"),
    "VA": ("vatican city", "citta del vaticano", "cite du vatican", "vatikanstadt"),
}

# Omonimi con citta', stati o altri paesi: restano al comportamento di oggi.
_ESCLUSI = frozenset({
    "georgia", "jersey", "jordan", "lebanon", "peru", "panama", "panama city",
    "guinea", "congo", "dominica", "mexico", "macedonia",
    # Franca (BR), San Marino (CA), Montenegro (BR/CO): citta' omonime
    "franca", "san marino", "montenegro",
})

_PUNTEGGIATURA = re.compile(r"[^\w]+")


def normalizza(nome: str | None) -> str:
    """Minuscolo, senza accenti ne' punteggiatura, spazi collassati."""
    if not nome:
        return ""
    n = unicodedata.normalize("NFKD", nome)
    n = "".join(c for c in n if not unicodedata.combining(c)).casefold()
    return re.sub(r"\s+", " ", _PUNTEGGIATURA.sub(" ", n)).strip()


def _costruisci() -> dict[str, str]:
    tabella: dict[str, str] = {}
    for iso, nomi in ALIAS_PER_ISO.items():
        for nome in nomi:
            chiave = normalizza(nome)
            if not chiave or chiave in _ESCLUSI:
                continue
            assert tabella.get(chiave, iso) == iso, f"alias ambiguo {chiave}: {tabella[chiave]} / {iso}"
            tabella[chiave] = iso
    return tabella


ALIAS: dict[str, str] = _costruisci()


def iso_da_nome_intero(nome: str | None) -> str | None:
    """ISO2 se l'INTERA stringa e' il nome di un paese noto, altrimenti None."""
    n = normalizza(nome)
    if n == "franca" and "\u00e7" in str(nome).casefold():
        return "FR"  # «França» con la cediglia e' la Francia, «Franca» la citta'
    return ALIAS.get(n)
