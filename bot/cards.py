"""Compact editorial cards. All displayed data comes from an already checked draft."""
import io
import re
from pathlib import Path

from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from bot.icons import draw_icon, icon_for

TOPICS = {
    "digest_night": "НОЧНАЯ СВОДКА", "digest_day": "ИТОГИ ДНЯ",
    "roads": "ДОРОГИ", "transport": "ТРАНСПОРТ", "events": "АФИША",
    "weather": "ПОГОДА", "police": "ПОЛИЦИЯ", "fire": "ПРОИСШЕСТВИЯ",
    "utilities": "ГОРОДСКИЕ СЛУЖБЫ", "city": "ГОРОД", "alerts": "ПРЕДУПРЕЖДЕНИЕ",
    "schools": "ОБРАЗОВАНИЕ", "health": "ЗДОРОВЬЕ", "community": "РАЙОН",
    "district": "РАЙОН", "waste": "ГОРОДСКИЕ СЛУЖБЫ", "fuel": "ТОПЛИВО",
    "sport": "СПОРТ", "shops": "МАГАЗИНЫ И КАФЕ",
}
COLORS = {
    "urgent": ("#a51c27", "СРОЧНО"),
    "major": ("#eab52d", "ВАЖНО"),
    "normal": ("#245582", ""),
}
NORMAL_COLORS = {"digest_night": "#244a85", "digest_day": "#a4611b",
                 "roads": "#a4611b", "events": "#297052", "transport": "#285b96",
                 "weather": "#426e9a", "alerts": "#245582", "police": "#1846b8",
                 "fire": "#92532c", "utilities": "#785439", "waste": "#785439",
                 "schools": "#60568b", "health": "#327572", "city": "#245582",
                 "community": "#426655", "district": "#426655", "fuel": "#1f6f78",
                 "sport": "#b04a2f", "shops": "#7a4a9c"}


def card_spec(topic, importance, title, place, fallback, detail=""):
    return {"card": 1, "topic": topic, "importance": importance,
            "title": title, "place": place, "fallback": fallback, "detail": detail}


def news_card(post, fallback):
    importance = post.get("importance", "normal")
    topic = post.get("topic", "city")
    if importance not in ("urgent", "major") and topic not in TOPICS:
        return fallback
    spec = card_spec(topic, importance, post["title"], post["place"], fallback)
    if post.get("previous_link"):
        spec["update"] = True
    return spec


def weather_card(text):
    # The forecast renderer has already checked source location, date and numeric ranges.
    rows = BeautifulSoup(text, "html.parser").get_text().splitlines()
    title = next((r.strip() for r in rows if "Погода в Байройте" in r), "Погода в Байройте")
    title = re.sub(r"^[^\w]+", "", title)
    summary = next((r.strip() for r in rows if "°C" in r and "…" in r), "")
    periods = []
    for r in rows:
        m = re.match(r"^(Утро|День|Вечер):\s*([+\-−]?\d+°C)", r.strip())
        if m:
            periods.append(m[1] + " " + m[2])
    return card_spec("weather", "normal", summary or title, title, "cover:weather",
                     " · ".join(periods))


def alert_card(group, fallback, hazard, severity):
    rank = min(severity[a["severity"]][1] for a in group)
    labels = []
    for a in group:
        known = hazard(a)
        name = known[0] if known else a["headline"]
        if name not in labels:
            labels.append(name)
    return card_spec("alerts", "urgent" if rank <= 1 else "major" if rank == 2 else "normal",
                     " / ".join(labels), "Байройт и район · проверяйте точную зону",
                     fallback, "Официальное предупреждение")


def is_card(value):
    return isinstance(value, dict) and value.get("card") == 1


def font(size, bold=False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    candidates = [Path("/usr/share/fonts/truetype/dejavu") / name,
                  Path("/usr/share/fonts/dejavu") / name, name]
    for path in candidates:
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            pass
    raise OSError("Cyrillic font unavailable")


def fit_lines(draw, value, face, width):
    lines, line = [], ""
    for word in str(value).split():
        for ch in [word]:
            test = (line + " " + ch).strip()
            if draw.textlength(test, font=face) <= width:
                line = test
                continue
            if line:
                lines.append(line)
            line = ""
            # Break unusually long words without letting them cross the margins.
            for c in ch:
                if line and draw.textlength(line + c, font=face) > width:
                    lines.append(line)
                    line = c
                else:
                    line += c
    if line:
        lines.append(line)
    return lines


def ellipsis(draw, value, face, width):
    value = str(value)
    if draw.textlength(value, font=face) <= width:
        return value
    while value and draw.textlength(value + "…", font=face) > width:
        value = value[:-1]
    return value.rstrip() + "…"


POLICE_LIGHT = "#3d8bff"


def police_decor(im, accent):
    """Полицейский стиль: клетчатая полоса под шапкой и синий «маячок» за значком."""
    draw = ImageDraw.Draw(im)
    for col in range(0, 1000 // 25 + 1):
        for row in range(2):
            fill = "#ffffff" if (col + row) % 2 == 0 else ("#0d2a75" if accent == "#1846b8" else "#1846b8")
            draw.rectangle((col * 25, 105 + row * 12, col * 25 + 24, 105 + row * 12 + 11), fill=fill)
    # Свечение считаем в уменьшенном размере и растягиваем — мягкий ореол без лишней работы.
    glow = Image.new("L", (250, 125), 0)
    ImageDraw.Draw(glow).ellipse((186, 28, 256, 98), fill=190)
    glow = glow.filter(ImageFilter.GaussianBlur(12)).resize((1000, 500))
    ImageDraw.Draw(glow).rectangle((0, 0, 1000, 129), fill=0)  # шапку и полосу не трогаем
    im.paste(Image.new("RGB", im.size, POLICE_LIGHT), (0, 0), glow)
    draw = ImageDraw.Draw(im)
    # Заполненный щит с белой звездой.
    import math
    x, y, s = 812, 177, 1.42
    pt = lambda a, b: (round(x + a * s), round(y + b * s))
    shield = [pt(*q) for q in ((50, 8), (86, 23), (82, 57), (69, 76), (50, 92), (31, 76), (18, 57), (14, 23))]
    draw.polygon(shield, fill="#1f5fe0", outline="#ffffff", width=5)
    star = [pt(50 + (22 if i % 2 == 0 else 9) * math.cos(-math.pi / 2 + i * math.pi / 5),
               48 + (22 if i % 2 == 0 else 9) * math.sin(-math.pi / 2 + i * math.pi / 5)) for i in range(10)]
    draw.polygon(star, fill="#ffffff")


def render_card(spec):
    if not is_card(spec):
        raise ValueError("Invalid card")
    if spec.get("topic") in ("digest_night", "digest_day"):
        return render_digest_card(spec)
    width, height = 1000, 500
    im = Image.new("RGB", (width, height), "#172637")
    draw = ImageDraw.Draw(im)
    importance = spec.get("importance", "normal")
    accent, level = COLORS.get(importance, COLORS["normal"])
    topic = spec.get("topic", "city")
    if not level:
        accent = NORMAL_COLORS.get(topic, accent)
    draw.rectangle((0, 0, width, 105), fill=accent)
    ink = "#202020" if accent == "#eab52d" else "#ffffff"
    draw.text((42, 30), "БАЙРОЙТ 24", fill=ink, font=font(34, True))
    tag = ("СРОЧНО · ОБНОВЛЕНИЕ" if importance == "urgent" else "ОБНОВЛЕНИЕ") if spec.get("update") else level or TOPICS.get(topic, "НОВОСТИ")
    tag_font = font(27, True)
    draw.text((958 - draw.textlength(tag, font=tag_font), 37), tag, fill=ink, font=tag_font)
    police = topic == "police"
    draw.rectangle((42, 145, 49, 340), fill=POLICE_LIGHT if police else accent)
    if police:
        police_decor(im, accent)
        draw = ImageDraw.Draw(im)
    elif topic == "digest_night":
        # A true crescent, using the existing background for the cutout.
        draw.ellipse((812, 177, 954, 319), fill="#a9c8f3")
        draw.ellipse((847, 156, 967, 282), fill="#172637")
    elif topic == "digest_day":
        draw.ellipse((853, 193, 913, 253), fill="#edb85e")
        draw.line((818, 268, 948, 268), fill="#edb85e", width=5)
        draw.line((835, 288, 931, 288), fill="#edb85e", width=4)
        draw.line((858, 308, 908, 308), fill="#edb85e", width=4)
    else:
        draw_icon(draw, icon_for(topic, importance), 812, 177, 142, accent)
    title_width = 710
    title = str(spec.get("title", ""))[:400]
    # Самый крупный шрифт, при котором заголовок помещается: до 3 строк обычным интервалом
    # или до 4 строк чуть плотнее (длинные немецкие названия не должны делать текст мелким).
    for size in (58, 54, 50, 46, 42, 38, 34):
        face = font(size, True)
        lines = fit_lines(draw, title, face, title_width)
        spacing = size + 12 if len(lines) <= 3 else size + 4
        if len(lines) <= 4 and spacing * len(lines) <= 202:
            break
    if len(lines) > 4:
        lines = lines[:4]
        lines[-1] = ellipsis(draw, lines[-1] + "…", face, title_width)
    start = 147 + (190 - spacing * len(lines)) // 2
    for i, line in enumerate(lines):
        draw.text((70, start + i * spacing), line, fill="#ffffff", font=face)
    small = font(28)
    draw.text((42, 375), ellipsis(draw, spec.get("place", ""), small, 916),
              font=small, fill="#d2dfeb")
    detail = str(spec.get("detail", ""))
    if detail:
        draw.text((42, 426), ellipsis(draw, detail, font(27, True), 916),
                  font=font(27, True), fill="#ffffff")
    else:
        draw.text((42, 426), TOPICS.get(topic, "МЕСТНЫЕ НОВОСТИ"),
                  font=font(24, True), fill="#8fb8ff" if police else "#9eb4c9")
    stream = io.BytesIO()
    im.save(stream, format="PNG", optimize=True)
    return stream.getvalue()

def render_digest_card(spec):
    """Same 1000x500 brand system, with a different lower editorial grid."""
    night = spec["topic"] == "digest_night"
    accent = "#244a85" if night else "#a4611b"
    bright = "#a9c8f3" if night else "#edb85e"
    im = Image.new("RGB", (1000, 500), "#172637")
    draw = ImageDraw.Draw(im)
    draw.rectangle((0, 0, 1000, 105), fill=accent)
    draw.text((42, 30), "БАЙРОЙТ 24", fill="#ffffff", font=font(34, True))
    tag = "НОЧНАЯ СВОДКА" if night else "ВЕЧЕРНЯЯ СВОДКА"
    tag_font = font(27, True)
    draw.text((958 - draw.textlength(tag, font=tag_font), 37), tag, fill="#ffffff", font=tag_font)
    draw.rectangle((42, 135, 49, 261), fill=accent)
    face = font(54, True)
    draw.text((70, 141), ellipsis(draw, spec["title"], face, 735), fill="#ffffff", font=face)
    small = font(29)
    draw.text((70, 217), ellipsis(draw, spec.get("place", ""), small, 740), fill="#d2dfeb", font=small)
    if night:
        draw.ellipse((842, 137, 948, 243), fill=bright)
        draw.ellipse((874, 122, 964, 214), fill="#172637")
    else:
        draw.ellipse((870, 142, 927, 199), fill=bright)
        draw.line((841, 212, 957, 212), fill=bright, width=5)
        draw.line((858, 229, 940, 229), fill=bright, width=4)
    if night:
        counts = spec.get("digest_counts", {})
        cells = [("ДТП", counts.get("ДТП")), ("Пожары", counts.get("Пожары")),
                 ("Полиция", counts.get("Полиция")), ("Ограничения", counts.get("Ограничения движения"))]
        for i, (label, value) in enumerate(cells):
            x = 42 + i * 232
            draw.rounded_rectangle((x, 294, x + 220, 424), radius=13, fill="#20354b", outline=accent, width=3)
            draw.text((x+15, 308), label, fill="#d2dfeb", font=font(23, True))
            draw.text((x+15, 344), str(value) if value else "—", fill=bright, font=font(43, True))
        draw.text((42, 451), "—  нет подтверждённых сообщений в материалах редакции", fill="#d2dfeb", font=font(22))
    else:
        cells = [("Происшествия", "siren"), ("Транспорт", "transport"), ("Город", "city"), ("Погода", "weather")]
        counts = spec.get("digest_counts")
        for i, (label, name) in enumerate(cells):
            x = 42 + i * 232
            value = counts.get(label, 0) if isinstance(counts, dict) else None
            dim = value == 0
            draw.rounded_rectangle((x, 294, x + 220, 424), radius=13, fill="#20354b",
                                   outline="#5a4630" if dim else accent, width=3)
            if value is None:
                draw_icon(draw, name, x+82, 306, 56, bright)
            else:
                # Иконка слева, число справа: сколько новостей этой темы вышло за день.
                draw_icon(draw, name, x+24, 310, 52, "#7d6a55" if dim else bright)
                num = str(value)
                draw.text((x+196-draw.textlength(num, font=font(46, True)), 304), num,
                          fill="#8a7a68" if dim else "#ffffff", font=font(46, True))
            draw.text((x+110-draw.textlength(label, font=font(22, True))/2, 379), label,
                      fill="#9a8c7c" if dim else "#ffffff", font=font(22, True))
        draw.text((42, 451), ellipsis(draw, spec.get("detail", ""), font(22), 916), fill="#d2dfeb", font=font(22))
    stream = io.BytesIO()
    im.save(stream, format="PNG", optimize=True)
    return stream.getvalue()
