"""Готовый пост: текст в формате канала, карточка 1000×500 и кнопки."""
import datetime as dt
import html
import re
from urllib.parse import urlencode

from bot.cards import card_spec, render_card
from bot.util import TZ, fold

EMOJI = {"roads": "🚧", "transport": "🚌", "events": "🎭", "police": "🚓", "fire": "🚒",
         "utilities": "🔧", "city": "🏛", "schools": "🎓", "health": "🏥", "district": "🏡",
         "weather": "🌦"}
TAGS = {"roads": "#Дороги", "transport": "#Транспорт", "events": "#Афиша", "police": "#Полиция",
        "fire": "#Происшествия", "utilities": "#КоммунальныеУслуги", "city": "#Город",
        "schools": "#Образование", "health": "#Здоровье", "district": "#Район", "weather": "#Погода"}
CAPTION_LIMIT = 1024


def bold(text):
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(text, quote=False))


def visible(text):
    return len(re.sub(r"<[^>]+>", "", html.unescape(text)).encode("utf-16-le")) // 2


def compose(item, source_name, source_url, published, update_link=""):
    """Собрать подпись; укорачивать по абзацам, чтобы карточка всегда оставалась."""
    cat = item["category"]
    title = item["title"].strip().rstrip(".")
    head = f"{EMOJI.get(cat, '📰')} <b>{html.escape(title)}</b>"
    if item["importance"] == "urgent":
        head = "❗️ " + head
    if item.get("is_update"):
        head = "🔄 <b>Обновление.</b> " + head.replace("❗️ ", "")
    place = "📍 " + html.escape(item["place"] or "Байройт")
    stamp = (published or dt.datetime.now(TZ)).astimezone(TZ).strftime("%d.%m.%Y")
    src = f'Источник ({stamp}): <a href="{html.escape(source_url, quote=True)}">{html.escape(source_name)}</a>'
    if update_link:
        src += f'\n<a href="{html.escape(update_link, quote=True)}">Предыдущая новость</a>'
    tags = "#Байройт24 " + TAGS.get(cat, "#Город")
    paragraphs = [bold(p.strip()) for p in item["paragraphs"] if p and p.strip()]
    while True:
        text = "\n\n".join([head, place, *paragraphs, src, tags])
        if visible(text) <= CAPTION_LIMIT or len(paragraphs) <= 1:
            break
        paragraphs.pop()
    if visible(text) > CAPTION_LIMIT:
        # Последний абзац длинный: режем по предложениям.
        keep = CAPTION_LIMIT - visible("\n\n".join([head, place, "", src, tags])) - 2
        plain = paragraphs[0]
        sentences = re.split(r"(?<=[.!?])\s+", plain)
        out = ""
        for s in sentences:
            if visible(out + " " + s) > keep:
                break
            out = (out + " " + s).strip()
        paragraphs = [out or plain[:keep]]
        text = "\n\n".join([head, place, *paragraphs, src, tags])
    return text


def card(item):
    spec = card_spec(item["category"], item["importance"], item["title"], item["place"] or "Байройт", "")
    if item.get("is_update"):
        spec["update"] = True
    return render_card(spec)


DEATH_RU = re.compile(r"погиб|скончал|смерт|убит|умер|тело ", re.I)
DEATH_DE = re.compile(r"\btot\b|tote[nr]?\b|getotet|verstorb|ums leben|leblos|leiche|todlich|erlag", re.I)


def unsupported_death(item, source_text):
    """ИИ не должен «додумывать» гибель людей: «Personenschaden» не значит «погиб»."""
    text = item["title"] + " " + " ".join(item["paragraphs"])
    return bool(DEATH_RU.search(text)) and not DEATH_DE.search(fold(source_text))


def map_url(address, place, source_text):
    """Ссылка на карту только если адрес действительно есть в оригинале."""
    address = (address or "").strip()
    if not address or len(address) < 4:
        return ""
    words = [w for w in re.findall(r"[a-zäöüß]{4,}", address.lower()) if w not in ("strasse", "straße")]
    if not words or not any(fold(w) in fold(source_text) for w in words):
        return ""
    if re.search(r"bayreuth|\d{5}", address, re.I):
        query = address
    elif place in ("Bayreuth", "Landkreis Bayreuth"):
        query = f"{address}, {place}"
    else:
        query = f"{address}, {place}, Landkreis Bayreuth"
    return "https://www.google.com/maps/search/?" + urlencode({"api": 1, "query": query})


def public_buttons(source_url, maps=""):
    row = [{"text": "Первоисточник", "url": source_url}]
    if maps:
        row.append({"text": "📍 На карте", "url": maps})
    return [row]


def numbers(text):
    text = re.sub(r"(?<=\d)[.\s ](?=\d{3}\b)", "", text or "")
    return {n.lstrip("0") or "0" for n in re.findall(r"\d+", text)}


def unverified_numbers(item, source_text, published):
    """Числа в посте, которых нет в оригинале (кроме текущего года и дат публикации)."""
    produced = numbers(item["title"] + " " + " ".join(item["paragraphs"]))
    allowed = numbers(source_text)
    when = (published or dt.datetime.now(TZ)).astimezone(TZ)
    for d in range(-1, 8):
        day = when + dt.timedelta(days=d)
        allowed |= {str(day.day), str(day.month), str(day.year)}
    allowed |= {"0", "1", "2", "3", "24"}
    return sorted(produced - allowed, key=len)[:6]
