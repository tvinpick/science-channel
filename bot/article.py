"""Оригинал статьи: настоящий адрес за ссылкой Google News, текст и дата публикации."""
import json
import re
from urllib.parse import quote, urlsplit

import requests
from bs4 import BeautifulSoup

from bot.sources import UA, get, german_date, parse_when
from bot.util import clean, log

try:
    import trafilatura
except ImportError:  # локальные тесты без зависимостей
    trafilatura = None


def gnews_id(url):
    m = re.search(r"news\.google\.com/(?:rss/)?articles/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else ""


def resolve_gnews(url):
    """Google News прячет адрес оригинала; получаем его тем же запросом, что делает браузер."""
    art = gnews_id(url)
    if not art:
        return url
    page = requests.get("https://news.google.com/rss/articles/" + art, headers=UA, timeout=(6, 15))
    page.raise_for_status()
    div = BeautifulSoup(page.text, "lxml").select_one("[data-n-a-sg][data-n-a-ts]")
    if div is None:
        raise ValueError("Google News: нет параметров перехода")
    req = ('["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
           '"X","X",1,[1,1,1],1,1,null,0,0,null,0],"%s",%s,"%s"]') % (art, div["data-n-a-ts"], div["data-n-a-sg"])
    body = "f.req=" + quote(json.dumps([[["Fbv4je", req, None, "generic"]]]))
    r = requests.post("https://news.google.com/_/DotsSplashUi/data/batchexecute", data=body,
                      headers={**UA, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
                      timeout=(6, 15))
    r.raise_for_status()
    payload = json.loads(r.text.split("\n\n", 1)[1])
    real = json.loads(payload[0][2])[1]
    if not isinstance(real, str) or not real.startswith("http"):
        raise ValueError("Google News: пустой адрес")
    return real


def fetch(url):
    """Вернуть {url, text, published, paywall}. Текст может быть коротким (платный доступ)."""
    r = get(url, timeout=(5, 12))
    raw = r.text
    text, published = "", None
    if trafilatura is not None:
        text = trafilatura.extract(raw, url=r.url, include_comments=False, include_tables=True,
                                   favor_precision=True) or ""
        try:
            meta = trafilatura.extract_metadata(raw, default_url=r.url)
            if meta is not None and meta.date:
                published = parse_when(meta.date)
        except Exception:  # noqa: BLE001
            pass
    soup = BeautifulSoup(raw, "lxml")
    if len(text) < 200:
        main = soup.find("article") or soup.find("main") or soup
        text = "\n".join(clean(p.get_text(" ")) for p in main.find_all(["p", "li", "h2"]) if len(clean(p.get_text(" "))) > 30)
    if published is None:
        for attr in ("article:published_time", "datePublished", "date", "dc.date"):
            tag = soup.find("meta", attrs={"property": attr}) or soup.find("meta", attrs={"name": attr})
            if tag and tag.get("content"):
                published = parse_when(tag["content"])
                if published:
                    break
    if published is None:
        t = soup.find("time")
        if t is not None:
            published = parse_when(t.get("datetime", "")) or german_date(t.get_text(" "))
    if published is None:
        published = german_date(clean(soup.get_text(" "))[:1500])
    text = text.strip()
    paywall = len(text) < 400 or bool(re.search(r"(Plus|Abo|Premium)-?(Artikel|Inhalt)|jetzt (weiter)?lesen mit", raw[:200000], re.I) and len(text) < 1200)
    return {"url": r.url, "text": text[:9000], "published": published, "paywall": paywall,
            "host": (urlsplit(r.url).hostname or "").removeprefix("www.")}


def original(lead_row):
    """Настоящий адрес и текст. Не бросает исключений: при неудаче работаем по заголовку."""
    url = lead_row["url"]
    try:
        if lead_row.get("kind") == "gnews":
            url = resolve_gnews(url)
    except Exception as exc:  # noqa: BLE001
        log(f"Google News: адрес оригинала не получен ({type(exc).__name__})")
        url = lead_row["url"]
    try:
        return fetch(url)
    except Exception as exc:  # noqa: BLE001
        log(f"Оригинал недоступен: {urlsplit(url).hostname} ({type(exc).__name__})")
        return {"url": url, "text": "", "published": None, "paywall": True,
                "host": (urlsplit(url).hostname or "").removeprefix("www.")}
