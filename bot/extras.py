"""Регулярные рубрики: «Афиша выходных» (пятница) и «Цены на топливо» (вечером)."""
import datetime as dt
import html
import json
import re
from urllib.parse import urlencode

import requests

from bot.ai import Editor, Unavailable, parse_json
from bot.cards import card_spec, render_card
from bot.util import TZ, env, local_now, log

EVENTS_API = "https://api.region-bayreuth.de/event-management/events/search"
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
          "октября", "ноября", "декабря")
DAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
# Курсы, консультации и отменённое — не афиша выходных.
NOT_EVENT = re.compile(r"entf[aä]llt|abgesagt|verschoben|kurs|workshop|beratung|fitness|yoga|massage|"
                       r"säuglingspflege|sprechstunde|seminar|schulung|training|selbsthilfe|sitzung", re.I)


def plural(n, one, few, many):
    n10, n100 = n % 10, n % 100
    return one if n10 == 1 and n100 != 11 else few if 2 <= n10 <= 4 and not 12 <= n100 <= 14 else many


def weekend(today):
    """Пятница–воскресенье текущей недели."""
    friday = today + dt.timedelta(days=(4 - today.weekday()) % 7)
    return friday, friday + dt.timedelta(days=2)


def load_events(start, end):
    rows, page = [], 0
    while page < 6:
        r = requests.get(EVENTS_API, params={"page": page, "size": 50, "sort": "eventDateTimes.date:asc",
                                             "from": start.isoformat(), "to": end.isoformat()},
                         headers={"User-Agent": "Bayreuth24/2.0", "Accept": "application/json"}, timeout=(6, 20))
        r.raise_for_status()
        data = r.json()
        rows.extend(data.get("values", []))
        page += 1
        if page >= int(data.get("totalPages", 1)):
            break
    return rows


def candidates(rows):
    """Уникальные события без курсов и отменённого; повторяющиеся выставки — один раз."""
    seen, out = set(), []
    for e in rows:
        title = (e.get("title") or "").strip()
        if not title or NOT_EVENT.search(title) or e.get("isInternEvent"):
            continue
        key = re.sub(r"\W+", "", title.lower())[:50]
        if key in seen:
            continue
        seen.add(key)
        info = e.get("dateInfo") or {}
        venue = e.get("venue") or {}
        city = (e.get("districtCity") or {}).get("city") or (venue.get("address") or {}).get("city") or ""
        out.append({"id": str(len(out)), "title": title[:120], "date": (info.get("date") or {}).get("start", ""),
                    "time": (info.get("start") or "")[:5], "venue": (venue.get("name") or "")[:60], "city": city,
                    "free": (e.get("price") or {}).get("type") == "FREE",
                    "repeat": info.get("interval") not in (None, "NONE", "NO_REPETITION"),
                    "about": re.sub(r"\s+", " ", e.get("description") or "")[:220],
                    "link": e.get("detailLink") or ""})
    return out[:120]


AFISHA_PROMPT = """Ты редактор русскоязычного канала «Байройт 24». Из списка событий выходных в Байройте
и районе выбери 6–9 самых интересных для широкой аудитории: концерты, рынки и ярмарки, праздники,
спектакли, семейные и детские события, необычные экскурсии. Разнообразь: не больше двух выставок
и не больше двух экскурсий, хотя бы одно событие для детей, если есть. Не выбирай курсы и лекции.
Для каждого верни: id, "title_ru" — короткое понятное название по-русски (имена, названия мест и
коллективов оставляй латиницей), "note" — 3–8 слов, что это (без выдумок, только из данных).
Верни только JSON: {"items":[{"id":"","title_ru":"","note":""}]}"""


def afisha_post(rows, start, end, editor=None):
    """Вернуть (текст, png) или (None, None), если событий нет."""
    events = candidates(rows)
    if len(events) < 3:
        return None, None
    picked = None
    editor = editor or Editor()
    try:
        raw = editor.raw(AFISHA_PROMPT, json.dumps({"events": events}, ensure_ascii=False))
        picked = [p for p in parse_json(raw).get("items", []) if isinstance(p, dict)]
    except (Unavailable, ValueError, AttributeError) as exc:
        log(f"Афиша: ИИ недоступен ({exc}), беру события по правилам")
    by_id = {e["id"]: e for e in events}
    chosen = []
    for p in picked or []:
        e = by_id.get(str(p.get("id")))
        if e and e not in [c[0] for c in chosen]:
            chosen.append((e, str(p.get("title_ru") or e["title"])[:80], str(p.get("note") or "")[:70]))
    if len(chosen) < 3:
        # Запасной вариант без ИИ: до трёх разовых событий на каждый день, без утренних выставок.
        by_day = {}
        for e in events:
            if e["repeat"] or (e["time"] and e["time"] < "10:00"):
                continue
            by_day.setdefault(e["date"], []).append(e)
        chosen = []
        for day in sorted(by_day):
            pool = sorted(by_day[day], key=lambda e: (e["venue"] == "", e["time"] < "14:00"))
            chosen += [(e, e["title"][:80], "") for e in pool[:3]]
    chosen.sort(key=lambda c: (c[0]["date"], c[0]["time"]))
    lines = [f"🎭 <b>Афиша выходных: {start.day}–{end.day} {MONTHS[end.month - 1]}</b>", "",
             "📍 Байройт и район"]
    current = ""
    for e, title, note in chosen[:9]:
        if e["date"] != current:
            current = e["date"]
            d = dt.date.fromisoformat(current)
            lines += ["", f"<b>{DAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}</b>"]
        where = e["venue"] or e["city"]
        if e["city"] and e["city"] != "Bayreuth" and e["city"] not in where:
            where = f"{where}, {e['city']}" if where else e["city"]
        bits = [f"🕐 {e['time']}" if e["time"] and e["time"] != "00:00" else "🕐 весь день",
                f'<a href="{html.escape(e["link"], quote=True)}">{html.escape(title)}</a>' if e["link"] else html.escape(title)]
        line = " — ".join(bits)
        extra = ", ".join(x for x in (note, where) if x)
        if extra:
            line += f" ({html.escape(extra)})"
        if e["free"]:
            line += " · бесплатно"
        lines.append(line)
    lines += ["", 'Источник: <a href="https://www.bayreuth-tourismus.de/eventkalender/">Eventkalender Region Bayreuth</a>',
              "", "#Байройт24 #Афиша"]
    text = "\n".join(lines)
    from bot.post import CAPTION_LIMIT, visible
    while visible(text) > CAPTION_LIMIT and len(chosen) > 3:
        chosen = chosen[:-1]
        return afisha_text_retry(rows, start, end, chosen)
    n = len(chosen[:9])
    spec = card_spec("events", "normal", "Афиша выходных", f"{start.day}–{end.day} {MONTHS[end.month - 1]} · Байройт и район",
                     "", f"{n} {plural(n, 'событие', 'события', 'событий')} на выходные")
    return text, render_card(spec)


def afisha_text_retry(rows, start, end, chosen):
    """Подпись не влезла под карточку: та же афиша с меньшим числом событий."""
    class Fixed:
        def raw(self, *_):
            return json.dumps({"items": [{"id": e["id"], "title_ru": t, "note": n} for e, t, n in chosen]})
    return afisha_post(rows, start, end, editor=Fixed())


# ---------- топливо ----------

FUELS = (("diesel", "Дизель"), ("e5", "Super E5"), ("e10", "Super E10"))
CENTER = (49.9456, 11.5713)  # Байройт, центр


def fuel_prices(key, radius=6):
    r = requests.get("https://creativecommons.tankerkoenig.de/json/list.php",
                     params={"lat": CENTER[0], "lng": CENTER[1], "rad": radius, "sort": "dist", "type": "all",
                             "apikey": key}, timeout=(6, 20))
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError("Tankerkönig: " + str(data.get("message", ""))[:100])
    return [s for s in data.get("stations", []) if s.get("isOpen")]


def price(v):
    return f"{v:.3f}".replace(".", ",") + " €"


def fuel_post(stations, now=None):
    now = now or local_now()
    if len(stations) < 3:
        return None, None
    lines = [f"⛽ <b>Где дешевле заправиться в Байройте</b>", "", f"📍 Байройт · цены на {now:%H:%M}"]
    for key, label in FUELS:
        priced = sorted((s for s in stations if isinstance(s.get(key), (int, float)) and s[key] > 0),
                        key=lambda s: (s[key], s.get("dist", 99)))
        if not priced:
            continue
        lines += ["", f"<b>{label}</b>"]
        for s in priced[:3]:
            addr = f"{(s.get('street') or '').title()} {s.get('houseNumber') or ''}".strip()
            maps = "https://www.google.com/maps/search/?" + urlencode(
                {"api": 1, "query": f"{s.get('brand') or s.get('name')} {addr}, {s.get('postCode') or ''} {s.get('place') or 'Bayreuth'}"})
            name = (s.get("brand") or s.get("name") or "АЗС").strip()
            lines.append(f'{price(s[key])} — {html.escape(name)}, <a href="{html.escape(maps, quote=True)}">{html.escape(addr)}</a>')
    lines += ["", "Цены меняются в течение дня.",
              'Данные: <a href="https://www.tankerkoenig.de">Tankerkönig</a> / MTS-K', "", "#Байройт24 #Топливо"]
    cheapest = min((s["diesel"] for s in stations if isinstance(s.get("diesel"), (int, float)) and s["diesel"] > 0), default=None)
    spec = card_spec("fuel", "normal", "Цены на топливо", f"Байройт · {now:%d.%m.%Y}, {now:%H:%M}", "",
                     f"Дизель от {price(cheapest)}" if cheapest else "")
    return "\n".join(lines), render_card(spec)
