"""Официальные предупреждения NINA/DWD понятным русским текстом."""
import html
import json
import re

from bot.ai import Editor, Unavailable, parse_json, translit

# Словарь на случай, если ИИ недоступен: частые слова немецких предупреждений.
WORDS = (
    (r"hochwasser", "Угроза паводка"), (r"überschwemm|ausufer", "Возможны подтопления"),
    (r"sturmflut", "Штормовой нагон воды"), (r"orkan", "Ураган"), (r"sturm|sturmböen", "Сильный ветер"),
    (r"gewitter", "Гроза"), (r"starkregen|dauerregen", "Сильный дождь"), (r"hagel", "Град"),
    (r"glätte|glatteis|eisglätte", "Гололёд"), (r"schneefall|schneeverwehung", "Снегопад"),
    (r"frost", "Мороз"), (r"hitze", "Жара"), (r"uv-", "Высокий УФ-индекс"), (r"nebel", "Туман"),
    (r"brand|feuer|rauch", "Пожар, задымление"), (r"gefahrstoff|chemie|gas", "Опасные вещества"),
    (r"trinkwasser", "Питьевая вода"), (r"stromausfall", "Отключение электричества"),
    (r"bombe|kampfmittel|blindgänger", "Найден боеприпас"), (r"evakuier", "Эвакуация"),
    (r"warnung|meldung", "Предупреждение"),
)

PROMPT = """Ты редактор русскоязычного канала «Байройт 24». Перед тобой официальное немецкое предупреждение
(NINA/DWD/служба водного хозяйства). Перескажи его по-русски для жителей Байройта и района. Только факты
из текста, ничего не добавляй и не усиливай. Если в тексте названы места за пределами района Байройт
(например, Mainleus или Ködnitz — это район Кульмбах), так и укажи: «в соседнем районе Кульмбах».
Пиши по-русски обычной кириллицей; латиницей — только названия мест, рек и ведомств (Main, Mainleus).
Никакого транслита и букв других алфавитов. Верни только JSON:
{"title":"короткий понятный заголовок до 60 знаков, например «Угроза паводка: возможны подтопления»",
 "what":"1–2 предложения: что ожидается и где (реки, места — латиницей, как в оригинале)",
 "advice":["до 3 коротких советов из раздела рекомендаций (instruction); пустой список, если их нет"]}"""

LEVEL_ICON = {"extreme": "🟣", "severe": "🔴", "moderate": "🟠", "minor": "🟡"}


def fallback_title(headline):
    low = headline.lower()
    found = []
    for pattern, ru in WORDS:
        if re.search(pattern, low) and ru not in found and ru != "Предупреждение":
            found.append(ru)
    return ": ".join(found[:2]) if found else "Официальное предупреждение"


def russian(alert, editor=None):
    """{title, what, advice} — через ИИ, при сбое по словарю."""
    data = {"headline": alert["headline"], "event": alert.get("event", ""),
            "description": (alert.get("description") or "")[:1800],
            "instruction": (alert.get("instruction") or "")[:900], "areas": alert.get("areas", [])[:6],
            "source": alert.get("source", "")}
    def check(answer):
        try:
            got = parse_json(answer)
        except ValueError:
            return "не JSON"
        if not isinstance(got, dict) or not got.get("title"):
            return "нет заголовка"
        words = " ".join([str(got.get("title")), str(got.get("what") or "")] + [str(a) for a in got.get("advice") or []])
        return "русский текст латиницей (транслит)" if translit(words) or not re.search("[а-яё]", str(got["title"]), re.I) else None

    try:
        out = parse_json((editor or Editor()).raw(PROMPT, json.dumps(data, ensure_ascii=False), check))
        if not (isinstance(out, dict) and out.get("title")):
            print("Предупреждение: ИИ вернул ответ без заголовка", flush=True)
        if isinstance(out, dict) and out.get("title"):
            advice = [str(a)[:160] for a in out.get("advice", []) if str(a).strip()][:3]
            return {"title": str(out["title"])[:70], "what": str(out.get("what") or "")[:500], "advice": advice, "ai": True}
    except (Unavailable, ValueError, AttributeError) as exc:
        print("Предупреждение без ИИ, по словарю:", type(exc).__name__, str(exc)[:200], flush=True)
    return {"title": fallback_title(alert["headline"]), "what": "", "advice": [], "ai": False}


def render(group, editor=None, severity=None, region_text=None, short_period=None):
    """Текст поста и заголовок карточки для группы одинаковых предупреждений."""
    first = group[0]
    ru = russian(first, editor)
    level = severity[first["severity"]][0] if severity else ""
    icon = LEVEL_ICON.get(first["severity"], "⚠️")
    lines = [f"⚠️ <b>{html.escape(ru['title'])}</b>", ""]
    seen = set()
    for a in group:
        where = region_text(a) if region_text else "Байройт и район"
        when = short_period(a) if short_period else ""
        key = (where, when)
        if key in seen:
            continue
        seen.add(key)
        lines.append(f'{icon} {html.escape(level)} · 📍 <a href="{html.escape(a["url"], quote=True)}">{html.escape(where)}</a>')
        if when:
            lines.append(f"🕐 {when}")
    if ru["what"]:
        lines += ["", html.escape(ru["what"])]
    if ru["advice"]:
        lines += ["", "<b>Что делать:</b>"] + [f"• {html.escape(x)}" for x in ru["advice"]]
    lines += ["", f"Оригинал: <i>{html.escape(first['headline'][:150])}</i>",
              f"Источник: {html.escape(first.get('source') or 'NINA')} / NINA", "",
              "#Байройт24 #Предупреждение"]
    return "\n".join(lines), ru["title"]
