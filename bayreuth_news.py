"""Bayreuth 24: official local news discovery, verification and Russian editorial output."""
import datetime as dt
import hashlib
import json
import html
import re
from urllib.parse import urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests
import feedparser
import trafilatura
from bs4 import BeautifulSoup

from science_sources import UA, clean, canonical_url, history, known_urls, log, normalized, similar_title
from science_editor import GeminiUnavailable, supported_quotes, number_tokens
import editorial_stats as stats
from bayreuth_coverage import (FEDERAL_LIST, FEDERAL_LOCAL, FEDERAL_SOURCE,
                               federal_rows, federal_article, priority_signal, first_critical,
                               enrich_regional_signals)
from bayreuth_services import collect_services, render_services

TZ = ZoneInfo("Europe/Berlin")
# Explicit municipality allowlist, not a measured radius. Expand after validation.
PLACES = (
    "Bayreuth", "Bindlach", "Heinersreuth", "Eckersdorf", "Mistelbach", "Mistelgau",
    "Gesees", "Hummeltal", "Haag", "Creußen", "Weidenberg", "Goldkronach",
    "Bad Berneck", "Emtmannsberg", "Seybothenreuth", "Glashütten", "Neudrossenfeld",
    "Harsdorf", "Theta", "Benker", "Altenplos", "Unterwaiz", "Oberwaiz",
    "Donndorf", "Forst", "Wolfsbach", "Laineck", "Seulbitz", "Aichig",
    "Oberkonnersreuth", "Meyernberg", "St. Georgen", "Colmdorf", "Lankendorf",
    "Neunkirchen am Main", "Lindenhardt", "Obernsees", "Cottenbach", "Ramsenthal",
    "Allersdorf", "Pittersdorf", "Saas", "Bärenreuth", "Streitau", "Fichtelberg",
    "Speichersdorf", "Kirchenpingarten", "Warmensteinach", "Ahorntal",
)
# City districts already present in the supported locality list.
# Official city reference: https://stadtbauhof.bayreuth.de/abfall/wertstoffsammelplaetze/
CITY_PLACES = frozenset({
    "Bayreuth", "Aichig", "Colmdorf", "Laineck", "Meyernberg",
    "Oberkonnersreuth", "Saas", "Seulbitz", "St. Georgen", "Wolfsbach",
})
IMPORTANCE = ("urgent", "major", "normal")

MEDIA_FEED = "https://www.wiesentbote.de/kommune/landkreis-bayreuth/feed/"
MEDIA_NAME = "Der Neue Wiesentbote"
MEDIA_FEEDS = (MEDIA_FEED, "https://www.wiesentbote.de/feed/?s=Bayreuth", "https://www.wiesentbote.de/feed/")

SOURCES = (
    (MEDIA_NAME, MEDIA_FEED, "media_rss"),
    (FEDERAL_SOURCE, FEDERAL_LOCAL, "federal_police"),
    (FEDERAL_SOURCE, FEDERAL_LIST, "federal_police"),
    ("Stadt Bayreuth", "https://www.bayreuth.de/rathaus-buergerservice/rathaus-aktuell/", "city"),
    ("Landkreis Bayreuth", "https://www.landkreis-bayreuth.de/", "district"),
    ("Landkreis Bayreuth Presse", "https://www.landkreis-bayreuth.de/der-landkreis/pressemitteilungen", "district"),
    ("Staatliches Bauamt Bayreuth", "https://www.stbabt.bayern.de/service/medien/pressemitteilungen/index.php", "road_authority"),
    ("KFV Bayreuth", "https://www.kfv-bayreuth.de/aktuelles/einsaetze/", "fire_district"),
    ("Klinikum Bayreuth", "https://klinikum-bayreuth.de/aktuell/news", "hospital"),
    ("Gemeinde Bindlach", "https://www.bindlacher-nachrichten.de/dg/de/aktuelles/", "bindlach"),
    ("Gemeinde Eckersdorf", "https://www.eckersdorf.de/", "eckersdorf"),
    ("Gemeinde Heinersreuth", "https://www.heinersreuth.de/news/1", "heinersreuth"),
    ("Gemeinde Mistelgau", "https://www.mistelgau.de/", "mistelgau"),
    ("VG Weidenberg", "https://www.weidenberg.de/", "weidenberg"),
    ("Polizei Oberfranken RSS", "https://www.polizei.bayern.de/rss/polizeiprasidium-oberfranken.xml", "police_rss"),
    ("Polizei Bayern RSS", "https://www.polizei.bayern.de/rss_aktuelle_mitteilungen.xml", "police_rss"),
    ("Polizei Oberfranken", "https://www.polizei.bayern.de/aktuelles/pressemitteilungen/index.html?og2=0900400000000", "police"),
    ("Stadt Creußen", "https://www.stadt-creussen.de/nachrichten/seite-1", "creussen"),
    ("Stadt Bad Berneck", "https://www.badberneck.de/nachrichten", "badberneck"),
    ("Stadt Goldkronach", "https://www.goldkronach.de/news/index.php?rubrik=1&view=1", "goldkronach"),
    ("Stadtwerke Bayreuth", "https://www.stadtwerke-bayreuth.de/bus-parken/fahrplanaenderungen", "utility"),
    ("Stadtwerke Bayreuth", "https://www.stadtwerke-bayreuth.de/unternehmen/presse/pressemeldungen", "utility"),
)
STYLES = {
    "roads": ("🚧", "#Дороги"), "transport": ("🚌", "#Транспорт"),
    "police": ("🚓", "#Полиция"), "fire": ("🚒", "#Происшествия"),
    "utilities": ("🔧", "#КоммунальныеУслуги"), "events": ("🎉", "#Мероприятия"),
    "schools": ("🏫", "#Образование"), "health": ("🏥", "#Здоровье"),
    "weather": ("🌦", "#Погода"), "city": ("🏙", "#Город"),
    "waste": ("♻️", "#Отходы"), "community": ("📍", "#Окрестности"),
}
DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(20\d{2})(?!\d)")
RESEARCH = """Ты редактор местных новостей «Байройт 24» для русскоязычных жителей Германии.
Выбираешь до 8 оригиналов для чтения. Обычная местная новость подходит, если житель
сможет ею воспользоваться: записать ребёнка, узнать об изменении маршрута или часов
приёма, посетить местное мероприятие. Серьёзные последствия для многих жителей
для категории normal не требуются. Краткое описание может не содержать всех деталей:
их проверят по оригиналу. При отсутствии конкретного местного повода допустим пустой список.
Приоритет: ограничения
движения, общественный транспорт, безопасность, коммунальные услуги, важные изменения,
школы, мероприятия, городская и сельская жизнь. Не выбирай повтор события из истории, кроме явно существенного обновления опубликованного события,
истекшие объявления и общие новости вне района. Место события, а не адрес пресс-службы,
должно находиться в одном из переданных населённых пунктов или касаться всего Landkreis
Bayreuth. Не угадывай географию по одному слову Bayreuth в названии ведомства.
Географический приоритет: сначала сам Байройт и его городские районы (city_places).
Обычные сообщения окрестностей идут после полезных городских новостей. Исключения:
urgent — подтверждённая непосредственная опасность или требующее немедленных действий
официальное предупреждение, независимо от места; major — серьёзное происшествие,
значительное нарушение транспорта или жизненно важных услуг, либо иное существенное
событие с подтверждёнными последствиями для многих жителей. Важная районная новость
выше обычной городской; обычные ремонты, праздники и мелкие полицейские сообщения
не считать major автоматически. normal — всё остальное.
Не повышай приоритет только из-за слова «полиция», «пожар» или источника.
Если доступны полезные новости города и окрестностей, включи хотя бы одну городскую
новость в список, кроме случая, когда все выбранные — действительно urgent.
Не заполняй список малозначимыми материалами. Место события определяй по содержанию.
Если место пока неясно, place оставь пустым. При равном приоритете выбирай более
актуальные и практически полезные события.
Формат JSON: {"picks":[{"id":0,"place":"Bayreuth","importance":"normal"}]}.
При отсутствии подходящих верни пустой список."""
WRITE = """Ты журналист «Байройт 24». Напиши короткую самостоятельную новость по-русски
на основании немецкого официального текста. Никаких домыслов, дословного перевода всей статьи,
кликбейта, рекламы и политической агитации. В первом абзаце конкретное событие, затем важные
для жителей детали: где, когда, кого касается, что изменится, что делать (только если это
прямо указано). Не заполняй отсутствующие сведения. Названия улиц, остановок, деревень,
учреждений оставляй по-немецки, числа форматируй по-русски. Даты и время местные, абсолютные,
не путай дату публикации и дату события. Сравни даты с today. Уже начавшееся ограничение описывай как действующее по опубликованному графику, а не как новое или будущее. В последний заявленный день выдели дату окончания (включительно), не обещай точный час открытия, если он не указан. Сохраняй абсолютные даты, чтобы отложенная публикация не вводила в заблуждение. Не выдавай завершённое за предстоящее. Для дат мероприятия учитывай немецкие указания на год: «des neuen Jahres» в декабрьской статье означает следующий год. Не подставляй год публикации автоматически; если год неоднозначен, не придумывай его.
Откажись, если событие не входит в список мест или не затрагивает весь Landkreis Bayreuth.
Для места верни точное значение из списка либо «Landkreis Bayreuth» для районной новости.
Укажи короткую дословную цитату о местоположении из текста или заголовка; адрес пресс-службы
не является доказательством места происшествия. В полицейских новостях атрибутируй данные
полиции, соблюдай презумпцию невиновности, не раскрывай имена частных лиц, детей,
точные домашние адреса, номера машин. Не добавляй инструкции по совершению преступлений.
Заголовок короткий, желательно 35–75 знаков: главное событие, без повторения адреса из текста. Для одного объекта указывай подтверждённый адрес один раз в отдельном абзаце «Адрес: ...». Включай номер дома только для явно публичного объекта, если он прямо указан в оригинале. Для дорожных участков и нескольких объектов сохраняй существенные границы, объезды и доступ; не повторяй одно и то же название без необходимости.
Не дублируй заголовок пустым вводным абзацем. Не пиши «водителям следует учитывать изменения»,
если вместо этого можно сообщить полезную деталь.
Для нескольких улиц или маршрутов выдели отдельный абзац для каждого объекта.
Начинай его с краткого названия улицы/маршрута и двоеточия (например, Grünewaldstraße:).
Далее укажи даты, вид ограничения (полное или частичное), границы участка и причину,
объезд и доступ к домам, если эти сведения есть в оригинале. Для общих сроков допустим
один общий абзац. Не смешивай разные схемы объезда. Не пропускай важную практическую
информацию ради краткости. В сообщении о дороге номера домов как ориентиры допустимы;
не раскрывай личные адреса в полицейских новостях.
Пиши грамотными законченными предложениями: «улица будет полностью перекрыта», а не
«проводится полная из-за ремонта». Проверяй падежи и наличие сказуемого.
Используй простой текст без HTML, Markdown, эмодзи, хештегов и фотографий.
Отдельно верни streets: список всех явно названных улиц и площадей, включая объезды,
которые присутствуют в твоём тексте и дословно в оригинале. Для каждого укажи name
(точное немецкое название без номера дома), place (подтверждённый населённый пункт из
списка), quote (непрерывный фрагмент оригинала с названием улицы).
Если населённый пункт отличается от основного place новости, цитата должна содержать
и название этого населённого пункта. Если место неоднозначно, не добавляй ссылку.
Не придумывай адреса или координаты. Не включай частные адреса и имена людей. name всегда без номера дома; для подтверждённого публичного объекта номер можно указать в основном тексте, а quote должна содержать полный адрес.
Если улиц нет, верни пустой streets. Ссылки сформирует программа.
Из article.services выбери до трёх практически полезных ссылок, прямо относящихся
к новости: календарь, официальное приложение, запись, регистрация, расписание.
Верни service_ids: [{"id":0,"label":"Краткое название по-русски"}]. Не придумывай URL.
Если подходящих ссылок нет, верни пустой список. Если оригинал содержит публичный
служебный телефон ведомства, необходимый читателю, верни public_phone с number
(номер дословно) и quote (дословная цитата с номером и названием ведомства или отдела).
Иначе public_phone: null. Не включай личные номера. Если упоминаешь телефон,
указывай сам номер только в public_phone, а не в основном тексте.
До 3 коротких абзацев, ориентир 180–450 знаков. Сначала когда и что изменится, затем один адрес и только необходимые подробности. Не повторяй адрес из заголовка в тексте и не повторяй город без необходимости. Для нескольких дорожных объектов до 1050 знаков. Без повторов: общие сроки один раз, важнейшие объезды кратко, остальные детали доступны по ссылке на оригинал.
Каждому факту дай дословную немецкую цитату из текста. Событие event опиши уникально
с местом и обстоятельствами, чтобы обнаружить повтор на другом языке.
Формат: {"ok":true,"title":"...","paragraphs":["..."],"place":"Bayreuth",
"place_quote":"...","topic":"roads","event":"...","claims":[{"claim":"...","quote":"..."}],
"streets":[{"name":"...","place":"Bayreuth","quote":"..."}],
"service_ids":[{"id":0,"label":"..."}],"public_phone":null}
или {"ok":false,"reason":"geo|stale|duplicate|unsupported|irrelevant"}. topic только из списка."""
AUDIT = """Ты строгий независимый редактор «Байройт 24». Проверь каждое утверждение по исходному
немецкому сообщению, включая даты, часы, номера маршрутов, названия улиц, место события.
Проверь, что география реальна, а не адрес полиции или ведомства, и событие в зоне охвата.
Проверь, не истекло ли объявление на текущую дату, не является ли оно повтором истории.
Не отклоняй содержательно новое обновление старого события, если оно явно меняет ситуацию.
Проверь презумпцию невиновности, отсутствие персональных данных частных лиц, точных
домашних адресов в полицейских сообщениях и сенсационности. Номер дома как ориентир
дорожного ограничения допустим. Текст должен быть понятным и практически полезным.
Проверь краткость: один адрес для одного объекта, без повторов названий улиц в заголовке и абзацах. Для публичного объекта проверь номер дома по оригиналу; для разных участков не удаляй значимые ориентиры. Проверь русский язык: пропущенные слова, незаконченные фразы, грамматику и неестественный
перевод. При любой такой ошибке верни fix. Не пропускай повторы заголовка во вступлении.
Для дорожных и транспортных сообщений проверь, что отражены все затронутые объекты,
сроки, полные/частичные ограничения, участок, важные объезды и доступ к домам,
если они указаны источником. Разные улицы/маршруты должны иметь отдельные абзацы.
Сверь время глаголов с today: начавшееся перекрытие не должно подаваться как новое или предстоящее. В последний заявленный день укажи дату окончания включительно; не утверждай фактическое открытие без подтверждения. Не требуй сведений, отсутствующих в источнике. Сохраняй критичные сроки, участки и доступ к домам; подробные второстепенные объезды можно оставить в оригинале. Не требуй дословного перевода всех деталей.
Проверь streets: каждая однозначно локализованная улица из текста должна быть представлена,
немецкое написание и муниципалитет должны соответствовать источнику, без частных адресов.
Не требуй ссылок на улицы с неоднозначным местоположением.
Проверь service_ids и public_phone: ссылки должны относиться к событию, их подписи
соответствовать назначению, телефон быть именно опубликованным служебным контактом.
Если источник содержит полезную ссылку или публичный номер, но автор его пропустил,
верни fix. Не требуй отсутствующие ссылки или контакты. Личные номера запрещены.
Не допускай, если информация недостаточна или устарела. Формат:
{"verdict":"pass|fix|reject","local":true,"duplicate":false,"current":true,"issues":["..."],
"importance":"urgent|major|normal","importance_quote":"..."}.
Независимо оцени приоритет по полному оригиналу, а не предварительному отбору:
urgent — непосредственная опасность или официальное предупреждение с немедленными
действиями; major — серьёзные происшествия, масштабные перебои важных услуг,
значительные последствия для многих жителей; normal — обычные местные новости.
Рутинные дорожные работы, афиши и мелкие происшествия сами по себе normal.
Для urgent или major importance_quote — точная непрерывная цитата из оригинала,
доказывающая серьёзность/срочность, а не просто название события. Если доказательств
недостаточно, выбирай normal и пустую цитату. pass только при отсутствии замечаний."""


def now_local():
    return dt.datetime.now(TZ)


GERMAN_MONTHS = {
    "januar": 1, "jan": 1, "februar": 2, "feb": 2, "märz": 3, "mär": 3,
    "mrz": 3, "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6,
    "juli": 7, "jul": 7, "august": 8, "aug": 8, "september": 9,
    "sep": 9, "sept": 9, "oktober": 10, "okt": 10, "november": 11,
    "nov": 11, "dezember": 12, "dez": 12,
}
GERMAN_DATE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\.?\s+(" + "|".join(sorted(GERMAN_MONTHS, key=len, reverse=True))
    + r")\.?,?\s+(20\d{2})(?!\d)", re.IGNORECASE)


def parse_date(s):
    s = (s or "").replace("\u200b", "").replace("\ufeff", "").replace("\u00ad", "")
    s = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", s)

    m = DATE_RE.search(s or "")
    if m:
        try:
            return dt.date(int(m[3]), int(m[2]), int(m[1]))
        except ValueError:
            pass
    m = GERMAN_DATE_RE.search(s)
    if m:
        try:
            return dt.date(int(m[3]), GERMAN_MONTHS[m[2].lower()], int(m[1]))
        except ValueError:
            pass
    return None


def fresh(date, today, days=4):
    return date is not None and 0 <= (today - date).days <= days


def road_notice_interval(text):
    # A dated closure interval is evidence for review; the article keeps its dateline.
    match = re.search(r"\bvom\s+(\d{1,2})\.\s+bis\s+(?:einschließlich\s+)?(\d{1,2})\.\s+([A-Za-zÄÖÜäöü]+)\s+(20\d{2})\b", text, re.I)
    if not match or not re.search(r"voll\s*gesperrt|Vollsperrung", text, re.I):
        return None
    start, end = (parse_date(f"{match[i]}. {match[3]} {match[4]}") for i in (1, 2))
    return (start, end) if start and end and start <= end else None


def active_road_notice(text, today):
    period = road_notice_interval(text)
    return bool(period and period[0] <= today <= period[1])


def official_road_period(article):
    if article.get("kind") != "road_authority":
        return None
    return road_notice_interval(article.get("text", ""))


def road_expiry(article, post):
    period = official_road_period(article)
    if post.get("topic") != "roads" or not period:
        return None
    return dt.datetime.combine(period[1] + dt.timedelta(days=1), dt.time(), TZ).timestamp()


def road_temporal_issue(post, article, today):
    period = official_road_period(article)
    if post.get("topic") != "roads" or not period:
        return None
    start, end = period
    if today > end:
        return "Заявленный период перекрытия завершился; не публикуй без нового подтверждения."
    if start < today <= end:
        lead = post["title"] + " " + next((p for p in post["paragraphs"]
                    if not p.strip().startswith("Адрес:")), "")
        if re.search(r"\b(?:вводится|вводят|введут|перекроют|закроют|планируется\s+(?:полное\s+)?перекрытие|предстоит\s+перекрытие|будет\s+(?:полностью\s+|временно\s+)?(?:перекрыта|перекрыт|перекрыто|закрыта|закрыт|закрыто))\b", lead, re.I):
            return "Начало перекрытия уже прошло. Опиши действующее по графику ограничение, а не его введение; укажи абсолютную дату окончания."
    return None


def article_path(kind, url):
    p = urlsplit(url)
    host = p.hostname or ""
    path = p.path
    if kind == "media_rss":
        return p.scheme == "https" and p.netloc in ("www.wiesentbote.de", "wiesentbote.de") and bool(re.fullmatch(r"/20\d{2}/\d{2}/\d{2}/[^/]+/?", path))
    if kind == "federal_police":
        return federal_article(url)
    if kind == "city":
        return host in ("www.bayreuth.de", "bayreuth.de") and bool(re.fullmatch(r"/[a-z0-9][a-z0-9-]+/?", path)) and path.rstrip("/") not in ("/impressum", "/datenschutz", "/kontakt", "/barrierefreiheit", "/bayreuth-in-bildern", "/gebaerdensprache", "/rathaus-buergerservice")
    if kind == "district":
        return host in ("www.landkreis-bayreuth.de", "landkreis-bayreuth.de") and "/pressemitteilungen/detail/" in path
    if kind in ("police", "police_rss"):
        return host in ("www.polizei.bayern.de", "polizei.bayern.de") and bool(re.fullmatch(r"/aktuelles/pressemitteilungen/\d+/index\.html", path))
    if kind == "utility":
        return host == "www.stadtwerke-bayreuth.de" and path.startswith("/meldung/")
    domain = host.removeprefix("www.")
    patterns = {
        "road_authority": ("stbabt.bayern.de", r"/service/medien/pressemitteilungen/20\d{2}/\d+/index\.html"),
        "fire_district": ("kfv-bayreuth.de", r"/20\d{2}/(?:0[1-9]|1[0-2])/[^/]+/?"),
        "hospital": ("klinikum-bayreuth.de", r"/aktuell/news/artikel/[^/]+/?"),
        "bindlach": ("bindlacher-nachrichten.de", r"/dg/de/aktuelles_a/[^/]+-\d+/?"),
        "eckersdorf": ("eckersdorf.de", r"/news/\d+/\d+/nachrichten/[^/]+\.html"),
        "heinersreuth": ("heinersreuth.de", r"/news/\d+/\d+/nachrichten/[^/]+\.html"),
        "mistelgau": ("mistelgau.de", r"/nachrichten/artikel/[^/]+/?"),
        "weidenberg": ("weidenberg.de", r"/[a-z0-9][a-z0-9-]+/?"),
        "creussen": ("stadt-creussen.de", r"/nachrichten/artikel/[^/]+/?"),
        "badberneck": ("badberneck.de", r"/nachrichten/artikel/[^/]+/?"),
        "goldkronach": ("goldkronach.de", r"/news/\d+/\d+/aktuelles/[^/]+\.html"),
    }
    if kind in patterns:
        expected, pattern = patterns[kind]
        if domain != expected or not re.fullmatch(pattern, path):
            return False
        if kind == "weidenberg":
            # The homepage lists Drupal articles and static navigation together.
            # Only dated cards are accepted in list_candidates.
            return path.rstrip("/") not in ("/impressum", "/datenschutz", "/kontakt", "/karriere", "/archiv", "/rathaus", "/startseite", "/aktuelles")
        return True
    return False


def police_feed_rows(content, name, feed_url, today, seen):
    """Only take canonical police press-release links; date is Berlin local."""
    feed = feedparser.parse(content)
    if not feed.version or (feed.bozo and not feed.entries):
        raise ValueError("Invalid police RSS")
    found = {}
    rejected = dict(path=0, duplicate=0, geography=0, date=0, title=0)
    general = "rss_aktuelle_mitteilungen" in feed_url
    for entry in feed.entries[:80]:
        link = canonical_url(urljoin(feed_url, entry.get("link", "")))
        if not article_path("police", link):
            rejected["path"] += 1
            continue
        if link in seen or link in found:
            rejected["duplicate"] += 1
            continue
        title = clean(BeautifulSoup(entry.get("title", ""), "html.parser").get_text(" ", strip=True))
        summary = clean(BeautifulSoup(entry.get("summary", ""), "html.parser").get_text(" ", strip=True))
        tags = " ".join(str(tag.get("term", "")) for tag in entry.get("tags", []))
        # General state-wide feed: do not infer geography from the publisher.
        # Only pass plausible local items to the existing full-article checks.
        if general and not any(re.search(r"(?<!\w)" + re.escape(place) + r"(?!\w)",
                                        title + " " + summary + " " + tags, re.I)
                               for place in PLACES):
            rejected["geography"] += 1
            continue
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        day = None
        if stamp:
            try:
                day = dt.datetime(*stamp[:6], tzinfo=dt.timezone.utc).astimezone(TZ).date()
            except (TypeError, ValueError):
                rejected["date"] += 1
                continue
        if day is not None and not fresh(day, today):
            rejected["date"] += 1
            continue
        if len(title) < 8:
            rejected["title"] += 1
            continue
        found[link] = {"source": name, "url": link, "kind": "police",
                       "title": title[:350], "summary": summary[:700],
                       "date": day.isoformat() if day else ""}
    log(f"{name}: RSS entries={len(feed.entries)}, rejected={rejected}, accepted={len(found)}")
    for key, metric in (("path", "list_path"), ("duplicate", "list_duplicate"),
                        ("geography", "list_geo"), ("date", "list_date"), ("title", "list_title")):
        stats.count(metric, rejected[key])
    stats.count("list_cap", max(0, len(found) - 30) + max(0, len(feed.entries) - 80))
    def local_priority(row):
        location_text = row["title"] + " " + row["summary"]
        local = any(re.search(r"(?<!\w)" + re.escape(place) + r"(?!\w)", location_text, re.I)
                    for place in PLACES)
        return local, priority_signal(row, PLACES), row["date"]
    # Preserve all locally plausible fresh releases within the bounded RSS
    # input; the first-pass critical ranking is applied before the AI shortlist.
    return sorted(found.values(), key=local_priority, reverse=True)[:30]


def fetch_media_feed(timeout=(5, 15)):
    """Try only publisher-documented feed endpoints; no scraping or access bypass."""
    for url in MEDIA_FEEDS:
        try:
            response = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
            response.raise_for_status()
            feed = feedparser.parse(response.content)
            if not feed.version or not feed.entries:
                raise ValueError("Invalid or empty RSS")
            if not any(article_path("media_rss", canonical_url(e.get("link", ""))) for e in feed.entries):
                raise ValueError("No canonical media links")
            log(f"{MEDIA_NAME}: connected {url}, entries={len(feed.entries)}")
            return response.content
        except (requests.RequestException, ValueError) as exc:
            log(f"{MEDIA_NAME}: {url}: {type(exc).__name__}")
    raise RuntimeError("All documented Wiesentbote RSS endpoints unavailable")


def media_feed_rows(content, today, seen):
    """Use only the explicitly offered RSS, not automated article scraping."""
    feed = feedparser.parse(content)
    if not feed.version or (feed.bozo and not feed.entries):
        raise ValueError("Invalid Wiesentbote RSS")
    found = {}
    for entry in feed.entries[:80]:
        url = canonical_url(urljoin(MEDIA_FEED, entry.get("link", "")))
        if not article_path("media_rss", url) or url in seen or url in found:
            continue
        stamp = entry.get("published_parsed")
        if not stamp:
            continue
        try:
            day = dt.datetime(*stamp[:6], tzinfo=dt.timezone.utc).astimezone(TZ).date()
        except (ValueError, TypeError):
            continue
        if not fresh(day, today):
            continue
        title = clean(BeautifulSoup(entry.get("title", ""), "html.parser").get_text(" ", strip=True))
        summary = clean(BeautifulSoup(entry.get("summary", ""), "html.parser").get_text(" ", strip=True))
        if len(title) < 8:
            continue
        if not any(re.search(r"(?<!\w)" + re.escape(place) + r"(?!\w)", title + " " + summary, re.I) for place in PLACES):
            continue
        found[url] = {"url": url, "source": MEDIA_NAME, "kind": "media_rss",
                      "title": title[:350], "summary": summary[:700], "date": day.isoformat()}
    log(f"{MEDIA_NAME}: RSS entries={len(feed.entries)}, fresh local={len(found)}")
    return sorted(found.values(), key=lambda row: (priority_signal(row, PLACES), row["date"]), reverse=True)[:30]

def page_html(response):
    # requests defaults text/html without an HTTP charset to ISO-8859-1.
    # Respect the HTML declaration, including when the server omits the header.
    from bs4 import UnicodeDammit
    raw = response.content
    if isinstance(raw, bytes):
        return UnicodeDammit(raw, is_html=True).unicode_markup or response.text
    return response.text


def list_candidates(state):
    seen = known_urls(state)
    items = []
    today = now_local().date()
    for name, url, kind in SOURCES:
        try:
            if kind == "media_rss":
                rows = media_feed_rows(fetch_media_feed(timeout=(4, 8)), today, seen)
                items.extend(rows)
                seen.update(x["url"] for x in rows)
                continue
            res = requests.get(url, headers={"User-Agent": UA}, timeout=(5, 15))
            res.raise_for_status()
            if kind == "federal_police":
                rows = federal_rows(page_html(res), url, today, PLACES, clean, canonical_url, parse_date, seen)
                items.extend(rows)
                seen.update(x["url"] for x in rows)
                log(f"{name}: {len(rows)} локальных кандидатов — {url}")
                continue
            if kind == "police_rss":
                rows = police_feed_rows(res.content, name, url, today, seen)
                items.extend(rows)
                seen.update(x["url"] for x in rows)
                log(f"{name}: {len(rows)} кандидатов (RSS)")
                continue
            soup = BeautifulSoup(page_html(res), "html.parser")
            found = {}
            matching_links = 0
            for a in soup.select("a[href]"):
                link = canonical_url(urljoin(url, a["href"]))
                if not article_path(kind, link):
                    continue
                matching_links += 1
                if link in seen:
                    stats.count("list_duplicate")
                    continue
                title = clean(a.get_text(" ", strip=True))
                card = title
                for parent in list(a.parents)[:3]:
                    ptext = clean(parent.get_text(" ", strip=True))
                    if len(ptext) <= 1400 and parse_date(ptext):
                        card = ptext
                        break
                date = (parse_date(title) if kind == "utility" and re.match(r"^\d{2}\.\d{2}\.20\d{2}\b", title) else parse_date(card))
                if date and not fresh(date, today, 30 if kind == "road_authority" else 4) and link not in state.get("shared_revisit", []):
                    stats.count("list_date")
                    continue
                if kind == "weidenberg" and date is None:
                    stats.count("list_bad_date")
                    continue
                if len(title) < 12:
                    title = clean(a.get("title") or a.get("aria-label") or "")
                if kind == "city" and title.casefold() == "hier gelangen sie zum newsbeitrag":
                    title = urlsplit(link).path.strip("/").replace("-", " ")
                    for parent in list(a.parents)[:3]:
                        headings = parent.select("h2, h3, h4")
                        if len(headings) == 1:
                            title = clean(headings[0].get_text(" ", strip=True))
                            break
                if len(title) < 12:
                    title = link.rsplit("/", 1)[-1].replace("-", " ")
                if len(title) < 8:
                    stats.count("list_title")
                    continue
                old = found.get(link)
                entry = {"source": name, "url": link, "kind": kind, "title": title[:350],
                         "summary": card[:700], "date": date.isoformat() if date else ""}
                if old is None or len(entry["title"]) > len(old["title"]):
                    found[link] = entry
            stats.count("list_cap", max(0, len(found) - 12))
            rows = sorted(found.values(), key=lambda x: x["date"], reverse=True)[:12]
            items.extend(rows)
            seen.update(x["url"] for x in rows)
            log(f"{name}: {len(rows)} кандидатов; ссылок на статьи: {matching_links}")
            if not matching_links:
                log(f"{name}: нет ссылок на статьи; требуется проверка разметки или динамической загрузки")
        except Exception as exc:
            stats.count("source_errors")
            log(f"{name}: {type(exc).__name__}")
    # A scout signal may already have disappeared from the listing. Re-read
    # its original official article, never the scout's generated summary.
    for record in reversed(state.get("scout_handoffs", [])):
        link = canonical_url(record.get("url", ""))
        if not link or link in seen:
            continue
        for name, _, kind in SOURCES:
            kind = "police" if kind == "police_rss" else kind
            if article_path(kind, link):
                items.insert(0, {"source": name, "url": link, "kind": kind,
                                 "title": record.get("title", "")[:350],
                                 "summary": "", "date": "", "scout_handoff": True})
                seen.add(link)
                break
    # Revisit a bounded number of recent published URLs outside the first page.
    revisit = set(state.get("shared_revisit", []))
    published = [r for r in state.get("shared_records", []) if r.get("status") == "published" and r.get("url") in revisit]
    present = {c["url"] for c in items}
    for record in reversed(published[-5:]):
        link = record["url"]
        if link in present or link in seen:
            continue
        for name, _, kind in SOURCES:
            kind = "police" if kind == "police_rss" else kind
            if article_path(kind, link):
                items.append({"source": name, "url": link, "kind": kind, "title": record.get("title", "")[:350],
                              "summary": "", "date": "", "revisit": True})
                present.add(link)
                break
    handoff_urls = {canonical_url(r.get("url", "")) for r in state.get("scout_handoffs", [])}
    for item in items:
        if item["url"] in revisit:
            item["revisit"] = True
        if item["url"] in handoff_urls:
            item["scout_handoff"] = True
    # Keep every source represented; the previous global 60-item cut could
    # silently discard all newly added sources.
    items = enrich_regional_signals(items, PLACES, lambda row: get_article(row, track=False, timeout=(4, 8)), log)
    stats.count("candidates", len(items))
    return items


def dateline(soup, kind):
    if kind == "road_authority":
        line = soup.find(string=re.compile(r"^\s*Bayreuth,\s*den\s+\d", re.I))
        value = re.sub(r"^\s*Bayreuth,\s*den\s+", "", str(line or ""), flags=re.I)
    elif kind == "city" and soup.h1:
        prior = soup.h1.find_previous(string=lambda v: bool(v and v.strip()))
        value = str(prior or "")
    else:
        return None
    match = re.fullmatch(r"\s*(\d{1,2})\.(\d{1,2})\.(20\d{2}|\d{2})\s*", value)
    if match:
        year = int(match[3])
        try:
            return dt.date(year if year >= 2000 else 2000 + year, int(match[2]), int(match[1]))
        except ValueError:
            pass
    return None


def get_article(item, track=True, timeout=(5, 20)):
    count = stats.count if track else lambda *args, **kwargs: None
    if item["kind"] == "media_rss":
        # Re-read the live syndicated excerpt, including for scout handoffs.
        # Never pass off a media report as an official police confirmation.
        row = next((x for x in media_feed_rows(fetch_media_feed(timeout=(4, 8)), now_local().date(), set())
                    if x["url"] == item["url"]), None)
        if not row or len(row["summary"]) < 220:
            count("article_short")
            log("Wiesentbote: insufficient current RSS evidence, no draft")
            return None
        count("loaded")
        return {**item, **row, "text": row["summary"], "services": [], "modified": ""}
    r = requests.get(item["url"], headers={"User-Agent": UA}, timeout=timeout)
    r.raise_for_status()
    url = canonical_url(r.url)
    if not article_path(item["kind"], url):
        count("article_url")
        return None
    markup = page_html(r)
    soup = BeautifulSoup(markup, "html.parser")
    h1 = soup.find("h1")
    if item["kind"] == "road_authority" and h1 and "pressemitteilung" in h1.get_text(strip=True).lower():
        h1 = h1.find_next("h2") or h1
    title = clean(h1.get_text(" ", strip=True)) if h1 else item["title"]
    text = clean(trafilatura.extract(markup, include_comments=False, include_tables=False) or "")
    if len(text) < 220:
        main = soup.find("main") or soup.find("article")
        if main:
            text = clean(main.get_text(" ", strip=True))
    # Prefer explicit published metadata, then listing date, then dated article header.
    published = dateline(soup, item["kind"])
    if item["kind"] == "federal_police":
        # Presseportal shows a publication stamp near the headline.
        for tag in soup.select("time[datetime], meta[property='article:published_time']"):
            value = tag.get("datetime") or tag.get("content") or ""
            try:
                published = dt.date.fromisoformat(value[:10])
                break
            except ValueError:
                continue
        if published is None and h1:
            for tag in h1.find_all_previous(["time", "p", "span"], limit=20):
                value = clean(tag.get_text(" ", strip=True))
                if re.fullmatch(r"\d{1,2}\.\d{1,2}\.20\d{2}\s*[–-]\s*\d{1,2}:\d{2}(?:\s*Uhr)?", value):
                    published = parse_date(value)
                    if published:
                        break
    for tag in ([] if published else soup.select('meta[property="article:published_time"], meta[name="datePublished"], time[itemprop="datePublished"][datetime]')):
        val = tag.get("content") or tag.get("datetime") or ""
        try:
            published = dt.date.fromisoformat(val[:10])
        except ValueError:
            published = parse_date(val)
        if published:
            break
    if published is None and item["kind"] != "federal_police":
        # A visible date near the article heading is preferable to a
        # listing-card date, which can refer to an event rather than publication.
        heading = soup.find("h1")
        if heading:
            for tag in heading.find_all_next(["time", "p", "div", "span"], limit=12):
                val = clean(tag.get_text(" ", strip=True))
                if len(val) <= 150 and re.match(r"^(?:Erstellt(?: von [^|]{1,90}\|)?\s*|Vom\s*|Veröffentlicht(?: am)?\s*|Stand:\s*)?\d{1,2}[.\s]", val, re.I):
                    published = parse_date(val)
                    if published:
                        break
    if published is None and item["kind"] == "police":
        # Police pages have a publication line with date and issuing authority.
        for tag in soup.find_all(["p", "span", "div", "time"]):
            val = clean(tag.get_text(" ", strip=True))
            if len(val) <= 120 and re.fullmatch(r"\d{1,2}\.\d{1,2}\.20\d{2},\s*(?:Polizeipräsidium|Polizei|Bayerisches Landeskriminalamt).+", val, re.I):
                published = parse_date(val)
                if published:
                    break
    if published is None and item["date"]:
        published = dt.date.fromisoformat(item["date"])
    if published is None and item["kind"] != "federal_police":
        m = re.search(r"(?:Vom|Veröffentlicht am|Stand:)\s*(\d{1,2}\.\d{1,2}\.20\d{2})", text[:600], re.I)
        if m:
            published = parse_date(m[1])
    modified = None
    if item.get("revisit"):
        for tag in soup.select('meta[property="article:modified_time"], meta[name="dateModified"], time[itemprop="dateModified"]'):
            val = tag.get("content") or tag.get("datetime") or ""
            try:
                modified = dt.date.fromisoformat(val[:10])
            except ValueError:
                modified = parse_date(val)
            if modified:
                break
    recent = fresh(published, now_local().date()) or (published is not None and
        modified is not None and modified >= published and fresh(modified, now_local().date()))
    if (not recent and item["kind"] == "road_authority" and fresh(published, now_local().date(), 30)
            and active_road_notice(text, now_local().date())):
        recent = True
    if not recent or len(text) < 220:
        if published is None:
            count("article_missing_date")
        elif not recent:
            count("article_date")
        else:
            count("article_short")
        log("Отклонено: нет свежей даты или достаточно текста")
        return None
    count("loaded")
    return {**item, "url": url, "title": title, "text": text[:20000], "date": published.isoformat(),
            "modified": modified.isoformat() if modified else "",
            "services": collect_services(soup, url, title, text[:20000], item["kind"])}


def priority_rank(place, importance="normal"):
    """Lower is better; serious regional events can outrank routine city news."""
    city = place in CITY_PLACES
    if importance == "urgent":
        return 0
    if importance == "major":
        return 1 if city else 2
    return 3 if city else 4


def confirmed_importance(audit, article):
    importance = audit.get("importance")
    quote = audit.get("importance_quote")
    if importance in ("urgent", "major") and isinstance(quote, str):
        evidence = normalized(quote)
        original = normalized(article["title"] + " " + article["text"])
        if len(evidence) >= 20 and evidence in original:
            return importance
    return "normal"


RESIDENT_SERVICE = re.compile(
    r"anmeld(?:ung|en)|ferienbetreuung|ferienprogramm|sprechstunde|öffnungszeiten|"
    r"fahrplanänderung|fahrplanwechsel|umleitung|haltestelle|straßensperrung|"
    r"müllabfuhr|abfuhrtermin|wertstoffhof|bürgerversammlung|anmeldefrist",
    re.I,
)


def service_originals(candidates, state):
    municipal = {kind for _, _, kind in SOURCES} - {"police", "police_rss", "federal_police", "road_authority", "fire_district"}
    known = known_urls(state)
    seen = set()
    rows = []
    today = now_local().date()
    for item in candidates:
        url = item.get("url")
        if not url or url in known or url in seen or item.get("revisit"):
            continue
        if item.get("kind") not in municipal or not RESIDENT_SERVICE.search(item.get("title", "")):
            continue
        try:
            listed = dt.date.fromisoformat(item.get("date") or "")
        except ValueError:
            continue
        if not fresh(listed, today):
            continue
        seen.add(url)
        rows.append(item)
    rows.sort(key=lambda c: (c["kind"] in {"city", "utility"}, c["date"]), reverse=True)
    return [{**c, "selection_priority": priority_rank("", "normal")} for c in rows[:2]]


def choose(ai, candidates, state):
    critical = first_critical(candidates, PLACES)
    if critical:
        # A lead gets first access to the existing quota; no AI shortlist
        # can discard it. It still needs the full author and independent audit.
        stats.shortlist("завершён", len(critical))
        log(f"Приоритетная проверка оригиналов: {len(critical)}")
        return critical
    cards = []
    for i, candidate in enumerate(candidates):
        title = candidate.get("title", "")
        summary = candidate.get("summary", "").removeprefix(title).strip()
        card = {"id": i, "source": candidate.get("source"), "title": title,
                "date": candidate.get("date"), "summary": summary[:450]}
        for flag in ("revisit", "scout_handoff"):
            if candidate.get(flag):
                card[flag] = True
        cards.append(card)
    past = history(state)
    result = ai.ask(RESEARCH + "\nТы главный редактор: приоритет проверенным сигналам scout_handoff, городским услугам, транспорту, мероприятиям, погоде и обычным городским новостям. По происшествиям разведчик основной поисковик; прямые официальные сообщения остаются резервом, особенно при угрозе безопасности. Проверь существенные изменения для revisit и scout_handoff.", {"today": now_local().date().isoformat(),
                            "places": PLACES, "city_places": sorted(CITY_PLACES),
                            "recent_events": past.get("events", [])[-20:], "candidates": cards})
    picks = result.get("picks")
    if not isinstance(picks, list) or any(
        not isinstance(p, dict) or type(p.get("id")) is not int
        or not 0 <= p["id"] < len(cards) for p in picks
    ):
        raise GeminiUnavailable("Отбор: неверная структура списка picks")
    selected = []
    ids = set()
    if isinstance(picks, list):
        for p in picks:
            if not isinstance(p, dict):
                continue
            i = p.get("id")
            if type(i) is int and 0 <= i < len(candidates) and i not in ids:
                ids.add(i)
                place = p.get("place")
                if not isinstance(place, str) or place not in (*PLACES, "Landkreis Bayreuth"):
                    place = ""
                importance = p.get("importance")
                if importance not in IMPORTANCE:
                    importance = "normal"
                selected.append({**candidates[i], "selection_priority": priority_rank(place, importance)})
    # A handoff is an independent reason to read the original, not to
    # publish blindly. The same full article and independent audit still run.
    selected_urls = {item.get("url") for item in selected}
    handoffs = [dict(item, selection_priority=0) for item in candidates
                if item.get("scout_handoff") and item.get("url") not in selected_urls]
    selected = handoffs[:2] + selected
    selected = sorted(selected, key=lambda x: (not x.get("scout_handoff", False),
                                              x["selection_priority"]))[:8]
    # If the AI shortlist is sparse, add up to two independently selected
    # fresh municipal service candidates; all still require the full audit.
    if len(selected) < 8:
        selected_urls = {item.get("url") for item in selected}
        reserve_pool = [item for item in candidates if item.get("url") and item["url"] not in selected_urls]
        reserve = service_originals(reserve_pool, state) if reserve_pool else []
        for item in reserve[:8 - len(selected)]:
            selected.append(item)
            log(f"Резерв городской услуги: {item['title'][:140]} — {item['url']}")
    # When the shortlist misses a road closure, examine the official original.
    # An expired notice is rejected before drafting or calling the reviewer.
    selected_urls = {item.get("url") for item in selected}
    road = next((item for item in candidates if item.get("kind") == "road_authority"
                 and item.get("url") and item["url"] not in selected_urls
                 and re.search(r"vollsperrung|voll gesperrt", item.get("title", ""), re.I)), None)
    if road and len(selected) < 8:
        selected.append(dict(road, selection_priority=priority_rank("", "normal")))
    stats.shortlist("завершён", len(selected))
    return selected


from registration_dates import RU_DATE, check_event_years, expired_registration


def local_issues(post, article):
    title, paragraphs = post.get("title"), post.get("paragraphs")
    place, quote = post.get("place"), post.get("place_quote")
    event = post.get("event")
    if not isinstance(title, str) or not 8 <= len(title) <= 120 or "\n" in title:
        return ["Некорректный заголовок"]
    if not isinstance(paragraphs, list) or not 1 <= len(paragraphs) <= 4 or not all(isinstance(p, str) and p.strip() for p in paragraphs):
        return ["Некорректные абзацы"]
    if not isinstance(place, str) or place not in (*PLACES, "Landkreis Bayreuth"):
        return ["Вне территории"]
    if not isinstance(quote, str) or normalized(quote) not in normalized(article["title"] + " " + article["text"]) or not normalized(quote):
        return ["Нет доказательства места"]
    if not isinstance(event, str) or not 5 <= len(event) <= 400:
        return ["Нет описания события"]
    if post.get("topic") not in STYLES:
        return ["Неизвестная рубрика"]
    text = "\n\n".join([title, *paragraphs])
    issues = []
    temporal = road_temporal_issue(post, article, now_local().date())
    if temporal:
        issues.append(temporal)
    if not 120 <= len(text) <= (1150 if post["topic"] in ("roads", "transport") else 850):
        issues.append("Неудачный объём")
    if re.search(r"https?://|<[^>]+>|\*\*|[\U0001F300-\U0001FAFF]", text):
        issues.append("Лишнее оформление")
    if expired_registration(text):
        issues.append("Срок мероприятия уже прошёл. Проверьте год в первоисточнике.")
    # Include source date because it can legitimately be stated in the post.
    years_ok = check_event_years(text, article)
    if not years_ok:
        issues.append("Полная дата не подтверждена оригиналом. Не подставляйте год публикации.")
    missing = number_tokens(text) - number_tokens(article["title"] + " " + article["text"] + " " + article["date"])
    if years_ok:
        # Only exempt a derived year appearing in a verified event date.
        missing -= {year for _, _, year in RU_DATE.findall(text)}
    if missing:
        issues.append("Числа требуют проверки")
        log("Неподтверждённые числовые токены: " + ", ".join(sorted(missing)[:10]))
    if not supported_quotes(post.get("claims"), article["text"], minimum=1):
        issues.append("Нет дословных подтверждений")
    if similar_title(title, paragraphs[0]):
        issues.append("Первый абзац повторяет заголовок")
    for i, p in enumerate(paragraphs):
        if any(similar_title(p, x) for x in paragraphs[:i]):
            issues.append("Повтор абзацев")
    return issues


def prepare_local(ai, article, state):
    from bayreuth_shared import update_context
    data = {"article": article, "today": now_local().date().isoformat(), "places": PLACES,
            "topics": list(STYLES), "history": history(state)}
    feedback = []
    for attempt in range(2):
        instruction_write = WRITE
        period = official_road_period(article)
        today = dt.date.fromisoformat(data["today"])
        if period and period[0] < today <= period[1]:
            instruction_write += (
                "\nПроверенный заявленный период полного перекрытия: "
                + period[0].isoformat() + " — " + period[1].isoformat()
                + " включительно. Начало уже прошло. "
                + ("Сегодня последний заявленный день. " if today == period[1] else "")
                + "Первый абзац: действующее по графику перекрытие и абсолютная дата окончания. "
                  "Не пиши «вводится», «перекроют» или «будет перекрыта».")
        if attempt:
            instruction_write += "\nПерепиши материал заново, опираясь только на оригинал и замечания. Удали второстепенные неподтверждённые числа, даты, адреса и детали; не заменяй их догадками. Если отсутствует подтверждение ключевого срока, места или факта, необходимого для смысла новости, верни ok=false. Приведи точную цитату о месте и доказательства каждого оставленного факта. Не сокращай необходимые проверенные инструкции о безопасности."
        post = ai.ask(instruction_write, {**data, "feedback": feedback}, temperature=.1 if attempt else .3)
        if type(post.get("ok")) is not bool:
            raise GeminiUnavailable("Автор: отсутствует логический признак ok")
        if post.get("ok") is not True:
            reason = post.get("reason")
            labels = {"geo": "география", "stale": "утрата актуальности", "duplicate": "повтор",
                      "unsupported": "недостаточно подтверждений", "irrelevant": "вне тематики"}
            stats.count("write_reject", detail=labels.get(reason) if isinstance(reason, str) else None)
            return None
        feedback = local_issues(post, article)
        if feedback:
            log("Правка: " + "; ".join(feedback))
            continue
        if "shared_records" not in state and any(similar_title(post["event"], e) for e in data["history"]["events"]):
            stats.count("article_duplicate")
            return None
        instruction = AUDIT
        if "shared_records" in state:
            instruction += "\nВ общей истории records проверь идентичность события даже при разных языках и источниках. Верни relation: new, duplicate или update. update только для действительно существенного изменения ранее опубликованной новости, имеющей link; previous_id — ID последней подходящей опубликованной записи, material_change — что реально изменилось, change_quote — дословное подтверждение изменения из нового оригинала. Если событие уже было в предложке или у помощника, повтор без нового факта отклоняй. Не придумывай ID, URL или факты. Для существенно изменившегося ранее отклонённого или истёкшего материала с тем же URL укажи relation=reconsider, previous_id, material_change и change_quote. Для нового события relation=new. В случае сомнений reject."
        audit = ai.ask(instruction, {**data, "post": post}, temperature=0)
        if audit.get("verdict") == "reject" or audit.get("duplicate") is True or audit.get("local") is False or audit.get("current") is False:
            reason = ("audit_duplicate" if audit.get("duplicate") is True else
                      "audit_geo" if audit.get("local") is False else
                      "audit_stale" if audit.get("current") is False else "audit_reject")
            stats.count(reason)
            return None
        if audit.get("verdict") == "pass" and audit.get("local") is True and audit.get("current") is True and audit.get("duplicate") is False and audit.get("issues") == []:
            if not update_context(state, article, post, audit):
                stats.count("shared_reject")
                log("Общая история: повтор или неподтверждённое обновление")
                return None
            post["importance"] = confirmed_importance(audit, article)
            from science_telegram import visible_length
            if visible_length(publication_text(post, article)) > 1024:
                feedback = ["Сократи подпись к карточке вместе с источником до 1024 знаков. Сохрани ключевые факты и необходимые инструкции."]
                continue
            return post
        feedback = audit.get("issues") or ["Не получено однозначное одобрение"]
    stats.count("validation_reject")
    stats.reject_detail("; ".join(str(issue) for issue in feedback[:5]))
    return None


def literal_contains(text, value):
    return bool(re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.IGNORECASE))


def official_road_address(post, article):
    """Recover a single public road-work locator from an explicit address line.

    German adjective inflection (Obere / Oberen) is allowed, but not a
    guessed street, house number, municipality or an address range.
    """
    if post.get("topic") != "roads" or article.get("kind") != "road_authority":
        return None
    place = post.get("place")
    if place not in PLACES:
        return None
    paragraphs = [p.strip()[len("Адрес:"):].strip() for p in post["paragraphs"]
                  if p.strip().startswith("Адрес:")]
    if len(paragraphs) != 1:
        return None
    address = re.sub(r",\s*" + re.escape(place) + r"$", "", paragraphs[0], flags=re.I)
    match = re.fullmatch(r"([A-Za-zÄÖÜäöüßẞ][A-Za-zÄÖÜäöüßẞ .’'\-]{2,79})\s+(\d{1,4}[A-Za-z]?)", address)
    if not match:
        return None
    name, number = match.groups()
    words = name.split(" ", 1)
    variants = [name]
    if len(words) == 2 and words[0].casefold() in {
            "obere", "untere", "neue", "alte", "innere", "äußere", "lange", "kurze", "große", "kleine"}:
        variants.append(words[0] + "n " + words[1])
    pattern = r"(?<!\w)(?:" + "|".join(re.escape(v) for v in variants) + r")\s+"
    source = clean(article["title"] + " " + article["text"])
    number_pattern = pattern + r"(\d{1,4}[A-Za-z]?)(?![\w])"
    numbers = {m[1].casefold() for m in re.finditer(number_pattern, source, re.I)}
    # Reject ranges, different numbers and locations lacking a direct town match.
    if numbers != {number.casefold()}:
        return None
    if re.search(number_pattern + r"\s*(?:[-–—/]|bis\b|und\s+\d)", source, re.I):
        return None
    if not re.search(pattern + re.escape(number) + r"(?!\w)\s+in\s+" + re.escape(place) + r"(?!\w)", source, re.I):
        return None
    url = "https://www.google.com/maps/search/?" + urlencode({
        "api": 1, "query": f"{name} {number}, {place}, Bayern, Deutschland"})
    return name, address, url


def street_links(post, article):
    """Use only source-backed street names; never trust generated URLs."""
    entries = post.get("streets", [])
    if not isinstance(entries, list):
        entries = []
    source = clean(article["title"] + " " + article["text"])
    published = post["title"] + "\n" + "\n".join(post["paragraphs"])
    names = {}
    ambiguous = set()
    for entry in entries[:30]:
        if not isinstance(entry, dict):
            continue
        name, place, quote = (entry.get(k) for k in ("name", "place", "quote"))
        if not all(isinstance(v, str) for v in (name, place, quote)):
            continue
        name, quote = name.strip(), clean(quote)
        if not re.fullmatch(r"[A-Za-zÄÖÜäöüßẞ][A-Za-zÄÖÜäöüßẞ .’'\-]{2,79}", name):
            continue
        if place not in PLACES or not quote or len(quote) > 500:
            continue
        if not literal_contains(quote, name) or not literal_contains(source, quote):
            continue
        if not literal_contains(published, name):
            continue
        if place != post["place"] and not literal_contains(quote, place):
            continue
        key = name.casefold()
        if key in names and names[key][1] != place:
            ambiguous.add(key)
        names[key] = (name, place)
    links = {}
    for key, (name, place) in names.items():
        if key in ambiguous:
            continue
        address = name
        # Only direct, unambiguous house numbers independently present in
        # the source and published text. Never sharpen private incident locations
        # or mistake a road range / junction for a single point.
        if post["topic"] in ("city", "utilities", "waste", "schools", "health", "events", "transport"):
            pattern = re.compile(r"(?<!\w)" + re.escape(name) +
                                 r"\s+(\d{1,4}[a-zA-Z]?)(?![\w])"
                                 r"(?!\s*(?:[-–—/]|bis\b|und\s+\d|,?\s*\d|Uhr\b|%))", re.I)
            numbers = {m[1].casefold() for m in pattern.finditer(source)}
            published_numbers = {m[1].casefold() for m in pattern.finditer(published)}
            if len(numbers) == 1 and numbers == published_numbers:
                number = next(iter(numbers))
                address = name + " " + number
        url = "https://www.google.com/maps/search/?" + urlencode({
            "api": 1, "query": f"{address}, {place}, Bayern, Deutschland"})
        links[name] = url
        if address != name:
            links[address] = url
    recovered = official_road_address(post, article)
    if recovered:
        name, address, url = recovered
        # If a street-only link was already generated, use the same verified
        # precise road locator in both the text and the map button.
        links[name] = url
        links[address] = url
    return links


def link_text(text, links=None):
    if not links:
        return html.escape(text)
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(
        re.escape(name) for name in sorted(links, key=len, reverse=True)) + r")(?!\w)", re.IGNORECASE)
    lookup = {name.casefold(): url for name, url in links.items()}
    parts, pos = [], 0
    for match in pattern.finditer(text):
        parts.append(html.escape(text[pos:match.start()]))
        url = html.escape(lookup[match.group().casefold()], quote=True)
        parts.append(f'<a href="{url}">{html.escape(match.group())}</a>')
        pos = match.end()
    parts.append(html.escape(text[pos:]))
    return "".join(parts)


def render_paragraph(paragraph, topic, links=None):
    """Bold short labels and Russian calendar dates without trusting model HTML."""
    text = paragraph.strip()
    prefix, sep, body = text.partition(":")
    if topic in ("roads", "transport") and sep and 1 <= len(prefix) <= 65 and "\n" not in prefix:
        start = "<b>" + link_text(prefix, links) + ":</b>"
        rest = body
    else:
        start = ""
        rest = text
    # Match calendar dates including common date ranges and leave every other character escaped.
    date_pattern = re.compile(
        r"(?<!\w)(?:с\s+)?\d{1,2}(?:\s*(?:–|—|-)\s*\d{1,2})?\s+"
        r"(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
        r"(?:\s+по\s+\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря))?"
        r"(?:\s+20\d{2}\s+года)?(?!\w)", re.IGNORECASE)
    parts = [start]
    pos = 0
    for match in date_pattern.finditer(rest):
        parts.append(link_text(rest[pos:match.start()], links))
        parts.append("<b>" + html.escape(match.group()) + "</b>")
        pos = match.end()
    parts.append(link_text(rest[pos:], links))
    return "".join(parts)


def render_local(post, article):
    esc = html.escape
    emoji, tag = STYLES[post["topic"]]
    links = street_links(post, article)
    parts = [f"{emoji} <b>{link_text(post['title'], links)}</b>"]
    paragraphs = post["paragraphs"]
    if not any(p.strip().startswith("Адрес:") for p in paragraphs):
        parts.append(f"📍 {esc(post['place'])}")
    for p in paragraphs:
        if p.strip().startswith("Адрес:"):
            parts.append("📍 " + link_text(p.strip()[len("Адрес:"):].strip(), links) + ", " + esc(post["place"])
                         if not literal_contains(p, post["place"]) else "📍 " + link_text(p.strip()[len("Адрес:"):].strip(), links))
        else:
            parts.append(render_paragraph(p, post["topic"], links))
    services = render_services(post, article)
    if services:
        parts.append(services)
    date = dt.date.fromisoformat(article["date"]).strftime("%d.%m.%Y")
    parts.append(f'Источник ({date}): <a href="{esc(article["url"], quote=True)}">{esc(article["source"])}</a>')
    parts.append("#Байройт24 " + tag)
    return "\n\n".join(parts)

def publication_text(post, article):
    from bayreuth_shared import decorate_update
    text = decorate_update(render_local(post, article), post)
    prefix = {"urgent": "🔴 <b>СРОЧНО</b>", "major": "🟡 <b>ВАЖНО</b>"}.get(post.get("importance"))
    return prefix + "\n\n" + text if prefix else text
