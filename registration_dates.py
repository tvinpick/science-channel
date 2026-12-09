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
