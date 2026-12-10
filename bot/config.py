"""Где искать и что считать нашим районом."""
import re

from bot.util import fold

CHANNEL = "@Bayreuth24"

# Город Байройт и его районы.
CITY = (
    "Bayreuth", "Aichig", "Colmdorf", "Laineck", "Meyernberg", "Oberkonnersreuth",
    "Seulbitz", "St. Georgen", "Wolfsbach", "Hammerstatt", "Roter Hügel", "Grunau",
    "Neue Heimat", "Destuben", "Oberpreuschwitz", "Thiergarten", "Wendelhöfen",
    "Eremitage", "Wilhelminenaue", "Hohe Warte", "Unterkonnersreuth", "Rollwenzelei",
    "Altstadt Bayreuth", "Bayreuth-Süd", "Bayreuth-Nord", "Bayreuth Nord", "Bayreuth Süd",
)
# Все 33 общины района Байройт и крупные населённые пункты в них.
DISTRICT = (
    "Ahorntal", "Aufseß", "Bad Berneck", "Betzenstein", "Bindlach", "Bischofsgrün",
    "Creußen", "Eckersdorf", "Emtmannsberg", "Fichtelberg", "Gefrees", "Gesees",
    "Goldkronach", "Heinersreuth", "Hollfeld", "Hummeltal", "Kirchenpingarten",
    "Mehlmeisel", "Mistelgau", "Pegnitz", "Plankenfels", "Plech", "Pottenstein",
    "Prebitz", "Schnabelwaid", "Seybothenreuth", "Speichersdorf", "Waischenfeld",
    "Warmensteinach", "Weidenberg", "Trockau", "Lindenhardt", "Obernsees", "Donndorf",
    "Altenplos", "Benk", "Cottenbach", "Ramsenthal", "Allersdorf", "Pittersdorf",
    "Bärnreuth", "Neunkirchen am Main", "Unterwaiz", "Oberwaiz", "Lankendorf",
    "Tüchersfeld", "Gößweinstein", "Bayreuther Land", "Landkreis Bayreuth", "Kreis Bayreuth",
    # Ближайшие соседи из других районов, которые читатели считают «своими».
    "Neudrossenfeld", "Himmelkron", "Harsdorf",
)
# Названия, которые встречаются и в других частях Германии: нужен второй признак.
AMBIGUOUS = {"Haag", "Mistelbach", "Glashütten", "Benk", "Plech", "Gesees", "Donndorf",
             "Fichtelberg", "Theta", "Forst", "Saas"}
DISTRICT = DISTRICT + tuple(AMBIGUOUS - set(DISTRICT))
CONTEXT = ("bayreuth", "oberfranken", "fichtelgebirge", "frankische schweiz", "landkreis bt")

PLACES = CITY + DISTRICT


def _pattern(names):
    alts = sorted({re.escape(fold(n)) for n in names}, key=len, reverse=True)
    return re.compile(r"(?<![a-z])(" + "|".join(alts) + r")(?:er|s)?(?![a-z])")


_CITY = _pattern(CITY)
_DISTRICT = _pattern(tuple(n for n in DISTRICT if n not in AMBIGUOUS))
_AMBIG = _pattern(tuple(AMBIGUOUS))
# «Bayreuther Straße» есть почти в каждом городе Баварии — это не про нас.
_LANDKREIS = re.compile(r"(land)?kreis(es)? bayreuth|bayreuther land")
_STREET = re.compile(r"bayreuther\s*(str(asse|\.)|platz|ring|weg|tor)\b")


def place_of(text, local_source=False):
    """Вернуть найденный населённый пункт или '' если событие не наше."""
    t = _STREET.sub(" ", fold(text))
    m = _CITY.search(_LANDKREIS.sub(" ", t))
    if m:
        return "Bayreuth" if m.group(1).startswith("bayreuth") else _restore(m.group(1))
    m = _DISTRICT.search(t)
    if m:
        name = _restore(m.group(1))
        return "Landkreis Bayreuth" if name in ("Landkreis Bayreuth", "Kreis Bayreuth", "Bayreuther Land") else name
    m = _AMBIG.search(t)
    if m and (local_source or any(c in t for c in CONTEXT)):
        return _restore(m.group(1))
    return ""


def _restore(folded):
    for name in PLACES:
        if fold(name) == folded:
            return name
    return folded.title()


GNEWS_QUERIES = (
    "Bayreuth",
    '"Landkreis Bayreuth"',
    "Pegnitz OR Creußen OR Bindlach OR Weidenberg OR Hollfeld OR Pottenstein OR Gefrees",
    "Eckersdorf OR Heinersreuth OR Goldkronach OR \"Bad Berneck\" OR Speichersdorf OR Waischenfeld OR Mistelgau",
    "Bayreuth Polizei OR Feuerwehr OR Unfall OR Sperrung",
)

# (название, адрес, тип, нужен_ли_геофильтр)
RSS_SOURCES = (
    ("Polizei Oberfranken", "https://www.polizei.bayern.de/rss/polizeiprasidium-oberfranken.xml", "police", True),
    ("Stadt Bayreuth", "https://www.bayreuth.de/feed/", "official", False),
    ("Wiesentbote Bayreuth", "https://www.wiesentbote.de/kommune/bayreuth/feed/", "media", False),
    ("Wiesentbote Landkreis", "https://www.wiesentbote.de/kommune/landkreis-bayreuth/feed/", "media", False),
    ("TVO", "https://www.tvo.de/feed/", "media", True),
)

# (название, адрес списка, шаблон ссылки на статью, тип, нужен_ли_геофильтр)
HTML_SOURCES = (
    ("Nordbayerischer Kurier", "https://www.kurier.de/", r"^https://www\.kurier\.de/inhalt\.[a-z0-9-]+\.[0-9a-f-]+\.html", "media", True),
    ("Landkreis Bayreuth", "https://www.landkreis-bayreuth.de/", r"/pressemitteilungen/detail/[^/?#]+$", "official", False),
    ("Stadtwerke Bayreuth", "https://www.stadtwerke-bayreuth.de/bus-parken/fahrplanaenderungen", r"stadtwerke-bayreuth\.de/meldung/[^/?#]+$", "transport", False),
    ("Stadtwerke Bayreuth", "https://www.stadtwerke-bayreuth.de/unternehmen/presse/pressemeldungen", r"stadtwerke-bayreuth\.de/meldung/[^/?#]+$", "official", False),
    ("Staatliches Bauamt Bayreuth", "https://www.stbabt.bayern.de/service/medien/pressemitteilungen/index.php", r"stbabt\.bayern\.de/service/medien/pressemitteilungen/20\d\d/\d+/index\.html$", "roads", True),
    ("KFV Bayreuth", "https://www.kfv-bayreuth.de/aktuelles/einsaetze/", r"kfv-bayreuth\.de/20\d\d/(0[1-9]|1[0-2])/[^/]+/?$", "fire", False),
    ("inFranken Bayreuth", "https://www.infranken.de/lk/bayreuth/", r"infranken\.de/lk/bayreuth/.+-art-\d+", "media", True),
    ("BR24 Oberfranken", "https://www.br.de/nachrichten/oberfranken", r"br\.de/nachrichten/bayern/[^/]+,[A-Za-z0-9]+$", "media", True),
    ("Klinikum Bayreuth", "https://klinikum-bayreuth.de/aktuell/news", r"klinikum-bayreuth\.de/aktuell/news/artikel/[^/]+/?$", "official", False),
    ("Gemeinde Bindlach", "https://www.bindlacher-nachrichten.de/dg/de/aktuelles/", r"bindlacher-nachrichten\.de/dg/de/aktuelles_a/[^/]+-\d+/?$", "official", False),
    ("Gemeinde Eckersdorf", "https://www.eckersdorf.de/", r"eckersdorf\.de/news/\d+/\d+/nachrichten/[^/]+\.html$", "official", False),
    ("Gemeinde Heinersreuth", "https://www.heinersreuth.de/news/1", r"heinersreuth\.de/news/\d+/\d+/nachrichten/[^/]+\.html$", "official", False),
    ("Gemeinde Mistelgau", "https://www.mistelgau.de/", r"mistelgau\.de/nachrichten/artikel/[^/]+/?$", "official", False),
    ("Stadt Creußen", "https://www.stadt-creussen.de/nachrichten/seite-1", r"stadt-creussen\.de/nachrichten/artikel/[^/]+/?$", "official", False),
    ("Stadt Bad Berneck", "https://www.badberneck.de/nachrichten", r"badberneck\.de/nachrichten/artikel/[^/]+/?$", "official", False),
    ("Stadt Goldkronach", "https://www.goldkronach.de/news/index.php?rubrik=1&view=1", r"goldkronach\.de/news/\d+/\d+/aktuelles/[^/]+\.html$", "official", False),
    ("Stadt Pegnitz", "https://www.pegnitz.de/", r"pegnitz\.de/.*(aktuelles|nachrichten|news)/.+", "official", False),
)

# Сколько часов новость считается свежей (по типу источника).
FRESH_HOURS = {"police": 36, "media": 36, "gnews": 36, "fire": 72, "official": 96,
               "transport": 120, "roads": 168}

# Правила важности: срабатывают на немецком тексте до ИИ и не дают ИИ занизить оценку.
URGENT = re.compile(
    r"evakuier|fliegerbombe|bombenfund|weltkriegsbombe|kampfmittel|gasaustritt|gasleck|"
    r"abkochgebot|trinkwasser.{0,40}(abkoch|verunrein|keim)|amok|schusse|schuss abgegeben|"
    r"geiselnahme|terror|grossbrand|explosion|einsturz|eingesturzt|hochwasser|"
    r"ausbruch.{0,20}(jva|gefangnis)|warnung der bevolkerung", re.I)
MAJOR = re.compile(
    r"grosseinsatz|vollsperrung|voll gesperrt|gesperrt|stromausfall|wasserrohrbruch|"
    r"schwer verletzt|schwerverletzt|lebensgefahr|zugunfall|personenschaden|vermisst|"
    r"todlich|tot aufgefunden|leiche|uberfall|"
    r"\bbrand\b|\bfeuer\b|in flammen|vollbrand|\w+brand\b|massenkarambolage|unfall.{0,30}(a9|a70|b2|b22|b85|b303)|"
    r"glatteis|blitzeis|unwetter|orkan|streik|insolvenz|schliessung|schliesst|geschlossen|vor dem aus|"
    r"fahrplanwechsel|umleitung|zugausfall|bahnstrecke|schienenersatz", re.I)
# То, что точно не надо предлагать.
SKIP = re.compile(
    r"\b(gewinnspiel|anzeige|werbung|horoskop|kreuzwortratsel|traueranzeige|stellenangebot|"
    r"partnersuche|gutschein|rezept)\b", re.I)
