"""Сбор сигналов о новостях из всех источников. Ничего не публикует."""
import datetime as dt
import email.utils
import html
import re
from urllib.parse import quote_plus, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from lxml import etree

from bot import config
from bot.util import TZ, UTC, clean, env, log, now

UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Mobile Safari/537.36",
      "Accept-Language": "de-DE,de;q=0.9,en;q=0.5"}
DATE_RE = re.compile(r"(\d{1,2})\.\s?(\d{1,2})\.\s?(20\d\d|\d\d)\b(?:\s*[,–-]?\s*(\d{1,2})[:.](\d{2}))?")


def get(url, timeout=(6, 20)):
    r = requests.get(url, headers=UA, timeout=timeout, allow_redirects=True)
    r.raise_for_status()
    return r


def parse_when(value):
    """RSS/ISO дата → aware datetime или None."""
    if not value:
        return None
    value = value.strip()
    try:
        d = email.utils.parsedate_to_datetime(value)
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except (TypeError, ValueError, IndexError):
        pass
    try:
        d = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=TZ)
    except ValueError:
        pass
    return german_date(value)


def german_date(text):
    m = DATE_RE.search(text or "")
    if not m:
        return None
    day, month, year = int(m[1]), int(m[2]), int(m[3])
    year += 2000 if year < 100 else 0
    hour, minute = (int(m[4]), int(m[5])) if m[4] else (12, 0)
    try:
        return dt.datetime(year, month, day, min(hour, 23), min(minute, 59), tzinfo=TZ)
    except ValueError:
        return None


def lead(source, kind, url, title, summary="", published=None, geo=True, **extra):
    title = clean(html.unescape(title or ""))
    summary = clean(BeautifulSoup(html.unescape(summary or ""), "html.parser").get_text(" "))
    summary = re.sub(r"\s*Der Beitrag .{0,300}? erschien zuerst auf .{1,80}$", "", summary)  # подпись WordPress
    return {"source": source, "kind": kind, "url": url, "title": title[:300],
            "summary": summary[:900], "published": published.isoformat() if published else "",
            "geo": geo, **extra}


def parse_rss(content):
    root = etree.fromstring(content, parser=etree.XMLParser(recover=True, resolve_entities=False, no_network=True))
    if root is None:
        return []
    items = []
    for node in root.iter():
        tag = etree.QName(node).localname if isinstance(node.tag, str) else ""
        if tag not in ("item", "entry"):
            continue
        row = {}
        for child in node:
            if not isinstance(child.tag, str):
                continue
            name = etree.QName(child).localname
            if name == "link" and child.get("href"):
                row.setdefault("link", child.get("href"))
            elif name == "source":
                row["source"] = clean(child.text)
                row["source_url"] = child.get("url", "")
            elif name in ("title", "link", "description", "summary", "pubDate", "published",
                          "updated", "guid", "date", "encoded"):
                row.setdefault(name, "".join(child.itertext()))
        items.append(row)
    return items


def rss_leads(name, url, kind, geo):
    rows = parse_rss(get(url).content)
    out = []
    for row in rows[:60]:
        link = clean(row.get("link") or row.get("guid"))
        if not link.startswith("http"):
            continue
        when = parse_when(row.get("pubDate") or row.get("published") or row.get("updated") or row.get("date"))
        out.append(lead(name, kind, link, row.get("title"), row.get("description") or row.get("summary"),
                        when, geo))
    return out


def gnews_leads(query):
    url = ("https://news.google.com/rss/search?q=" + quote_plus(query + " when:2d")
           + "&hl=de&gl=DE&ceid=DE:de")
    out = []
    for row in parse_rss(get(url).content)[:100]:
        title = clean(html.unescape(row.get("title", "")))
        publisher = row.get("source", "")
        if publisher and title.endswith(" - " + publisher):
            title = title[: -len(publisher) - 3]
        out.append(lead("Google News", "gnews", clean(row.get("link")), title, "",
                        parse_when(row.get("pubDate")), True, publisher=publisher,
                        publisher_url=row.get("source_url", "")))
    return out


def html_leads(name, url, pattern, kind, geo):
    page = get(url)
    soup = BeautifulSoup(page.content, "lxml")
    rx = re.compile(pattern)
    found = {}
    for a in soup.find_all("a", href=True):
        link = urljoin(page.url, a["href"]).split("#")[0]
        if not rx.search(link) or urlsplit(link).scheme != "https":
            continue
        title = clean(a.get_text(" "))
        # Ищем дату в карточке вокруг ссылки (до трёх уровней вверх).
        when, block = None, a
        for _ in range(3):
            block = block.parent if block is not None and block.parent is not None else block
            text = clean(block.get_text(" ")) if block is not None else ""
            when = german_date(text) if text and len(text) < 1200 else None
            if when:
                break
        if when is None:
            when = german_date(title)
        if when is None:
            m = re.search(r"/(20\d\d)/(0[1-9]|1[0-2])/", link)
            today = now().astimezone(TZ)
            if m and (int(m[1]), int(m[2])) < (today.year, today.month) and today.day > 3:
                when = dt.datetime(int(m[1]), int(m[2]), 28, tzinfo=TZ)  # прошлый месяц — точно не свежее
        title = DATE_RE.sub("", title).strip(" ·|–-")
        if len(title) < 15:
            continue
        prev = found.get(link)
        if prev is None or len(title) > len(prev["title"]):
            found[link] = lead(name, kind, link, title, "", when, geo)
    if not found and env("PREVIEW_DUMP"):
        import pathlib
        pathlib.Path("preview").mkdir(exist_ok=True)
        (pathlib.Path("preview") / ("zero_" + (urlsplit(url).hostname or "x") + ".html")).write_bytes(page.content[:400000])
    return list(found.values())[:40]


def blocked(lead_row):
    """Новость с сайта из config.BLOCKED_SITES — напрямую или через Google News."""
    hosts = [urlsplit(lead_row.get(k) or "").hostname or "" for k in ("url", "publisher_url")]
    if any(h == site or h.endswith("." + site) for h in hosts for site in config.BLOCKED_SITES):
        return True
    publisher = (lead_row.get("publisher") or "").lower()
    return any(name in publisher for name in config.BLOCKED_PUBLISHERS)


def collect(stats):
    """Все источники по очереди. Ошибка одного источника не мешает остальным."""
    jobs = []
    for q in config.GNEWS_QUERIES:
        jobs.append(("Google News: " + q[:40], lambda q=q: gnews_leads(q)))
    for name, url, kind, geo in config.RSS_SOURCES:
        jobs.append((name, lambda a=(name, url, kind, geo): rss_leads(*a)))
    for name, url, pattern, kind, geo in config.HTML_SOURCES:
        jobs.append((name + " · " + urlsplit(url).path[:30], lambda a=(name, url, pattern, kind, geo): html_leads(*a)))
    leads = []
    skipped_paid = 0
    for label, job in jobs:
        try:
            rows = job()
            kept = [r for r in rows if not blocked(r)]
            skipped_paid += len(rows) - len(kept)
            rows = kept
            stats.source(label, found=len(rows))
            leads.extend(dict(r, channel=label) for r in rows)
        except Exception as exc:  # noqa: BLE001 — один сломанный сайт не должен останавливать редакцию
            stats.source(label, error=type(exc).__name__)
            log(f"Источник {label}: ошибка {type(exc).__name__}: {str(exc)[:120]}")
    log(f"Собрано сигналов: {len(leads)} из {len(jobs)} источников"
        + (f", пропущено с закрытых сайтов: {skipped_paid}" if skipped_paid else ""))
    return leads


def age_hours(lead_row, at=None):
    when = parse_when(lead_row.get("published"))
    if when is None:
        return None
    return ((at or now()) - when).total_seconds() / 3600
