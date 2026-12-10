import datetime as dt
import hashlib
import os
import re
import sys
import unicodedata
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")
UTC = dt.timezone.utc


def env(name, default=""):
    return os.environ.get(name, "").strip() or default


def log(message):
    print(str(message), flush=True, file=sys.stdout)


def now():
    return dt.datetime.now(UTC)


def local_now():
    return now().astimezone(TZ)


def short_id(*parts):
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12]


def fold(text):
    """Lower-case, strip accents but keep German umlauts comparable (ä→a, ß→ss)."""
    text = (text or "").lower().replace("ß", "ss")
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c))


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()
