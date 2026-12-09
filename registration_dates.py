import datetime as dt
import re
from html import unescape
from zoneinfo import ZoneInfo

MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
END = re.compile(r"(?:\bпо\s+|[–—-]\s*)(\d{1,2})\s+(" + "|".join(MONTHS) + r")\s+(20\d{2})\b", re.I)


def expired_registration(text, today=None):
    text = unescape(re.sub(r"<[^>]*>", "", text)).lower()
    if not re.search(r"регистраци|заявки принимаются|запись открыта", text):
        return False
    today = today or dt.datetime.now(ZoneInfo("Europe/Berlin")).date()
    dates = []
    for day, month, year in END.findall(text):
        try:
            dates.append(dt.date(int(year), MONTHS.index(month) + 1, int(day)))
        except ValueError:
            return True
    return bool(dates) and max(dates) < today


GERMAN = "januar februar märz april mai juni juli august september oktober november dezember".split()
RU_DATE = re.compile(r"\b(\d{1,2})\s+(" + "|".join(MONTHS) + r")\s+(20\d{2})\b", re.I)
NUM_DATE = re.compile(r"(?<!\d)(\d{1,2})[./](\d{1,2})[./](20\d{2})(?!\d)")
REL_YEAR = re.compile(r"\b(?:des neuen jahres|(?:im|des) (?:kommenden|nächsten) jahr(?:es)?)\b", re.I)


def check_event_years(text, article):
    """Match complete dates against the original. Never borrow the page's year alone."""
    claims = [(int(d), MONTHS.index(m.lower()) + 1, int(y)) for d, m, y in RU_DATE.findall(text)]
    claims.extend(tuple(map(int, match)) for match in NUM_DATE.findall(text))
    try:
        published = dt.date.fromisoformat(article["date"][:10])
    except (ValueError, KeyError, TypeError):
        return not claims
    original = article["title"] + "\n" + article["text"]
    for day, month, year in claims:
        if not 1 <= month <= 12:
            return False
        full = rf"\b0?{day}\.\s*(?:{GERMAN[month-1]}\s+|0?{month}\.\s*){year}\b"
        iso = f"{year:04}-{month:02}-{day:02}"
        if re.search(full, original, re.I) or iso in original:
            continue
        partial = rf"\b0?{day}\.\s*{GERMAN[month-1]}\b(?!\s+20\d\d)"
        # Restrict the relative year to the same sentence as the German date.
        sentences = re.split(r"(?<!\d)[.!?]\s+|\n+", original)
        if published.month == 12 and year == published.year + 1 and any(REL_YEAR.search(s) and re.search(partial, s, re.I) for s in sentences):
            continue
        return False
    return True
