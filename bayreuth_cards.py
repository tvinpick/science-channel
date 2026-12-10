"""Compact editorial cards. All displayed data comes from an already checked draft."""
import io
import re
from pathlib import Path

from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont
from bayreuth_icons import draw_icon, icon_for

TOPICS = {
    "digest_night": "НОЧНАЯ СВОДКА", "digest_day": "ИТОГИ ДНЯ",
    "roads": "ДОРОГИ", "transport": "ТРАНСПОРТ", "events": "АФИША",
    "weather": "ПОГОДА", "police": "ПОЛИЦИЯ", "fire": "ПРОИСШЕСТВИЯ",
    "utilities": "ГОРОДСКИЕ СЛУЖБЫ", "city": "ГОРОД", "alerts": "ПРЕДУПРЕЖДЕНИЕ",
    "schools": "ОБРАЗОВАНИЕ", "health": "ЗДОРОВЬЕ", "community": "РАЙОН",
    "district": "РАЙОН", "waste": "ГОРОДСКИЕ СЛУЖБЫ",
}
COLORS = {
    "urgent": ("#a51c27", "СРОЧНО"),
    "major": ("#eab52d", "ВАЖНО"),
    "normal": ("#245582", ""),
}
NORMAL_COLORS = {"digest_night": "#244a85", "digest_day": "#a4611b",
                 "roads": "#a4611b", "events": "#297052", "transport": "#285b96",
                 "weather": "#426e9a", "alerts": "#245582", "police": "#536579",
                 "fire": "#92532c", "utilities": "#785439", "waste": "#785439",
                 "schools": "#60568b", "health": "#327572", "city": "#245582",
                 "community": "#426655", "district": "#426655"}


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


def render_card(spec):
    if not is_card(spec):
        raise ValueError("Invalid card")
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
    draw.rectangle((42, 145, 49, 340), fill=accent)
    if topic == "digest_night":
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
    for size in (58, 54, 50, 46, 42, 38, 34):
        face = font(size, True)
        lines = fit_lines(draw, title, face, title_width)
        if len(lines) <= 3 and (size + 12) * len(lines) <= 202:
            break
    if len(lines) > 3:
        lines = lines[:3]
        lines[-1] = ellipsis(draw, lines[-1] + "…", face, title_width)
    spacing = size + 12
    start = 147 + max(0, (190 - spacing * len(lines)) // 2)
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
                  font=font(24, True), fill="#9eb4c9")
    stream = io.BytesIO()
    im.save(stream, format="PNG", optimize=True)
    return stream.getvalue()
