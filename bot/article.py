"""Оригинал статьи: настоящий адрес за ссылкой Google News, текст и дата публикации."""
import json
import re
from urllib.parse import quote, urljoin, urlsplit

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


# ---------- текст страницы ----------

# Строка JSON внутри <script> длиной от 300 знаков: так сайты-приложения хранят текст статьи.
JSON_STRING = re.compile(r'"((?:[^"\\\n]|\\.){300,})"')
CODE = re.compile(r"function\s*\(|=>|\{\s*\"|\bvar |\bconst |\breturn ")


def strip_html(value):
    """HTML-фрагмент → текст абзацами."""
    if not value:
        return ""
    if "<" in value:
        value = BeautifulSoup(value, "html.parser").get_text("\n")
    return "\n".join(line for line in (clean(x) for x in value.split("\n")) if line)


def prose(text):
    """Похоже на текст статьи, а не на код или список ссылок."""
    if len(text) < 300 or CODE.search(text):
        return False
    letters = sum(ch.isalpha() for ch in text)
    return letters > 0.6 * len(text) and text.count(" ") > len(text) / 12


def meta(soup, *names):
    for name in names:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if tag and clean(tag.get("content", "")):
            return clean(tag["content"])
    return ""


def ld_nodes(soup):
    """Все объекты JSON-LD страницы (включая @graph и списки)."""
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except ValueError:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                yield node
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))


def paid(soup):
    """Издатель сам пометил статью как платную — полный текст из разметки не берём."""
    return any(str(n.get("isAccessibleForFree", "")).lower() == "false" for n in ld_nodes(soup))


def ld_body(soup):
    """articleBody из JSON-LD: многие новостные сайты кладут туда весь текст статьи."""
    best = ""
    for node in ld_nodes(soup):
        body = node.get("articleBody")
        if isinstance(body, str):
            body = strip_html(body)
            if len(body) > len(best):
                best = body
    return best


def script_body(soup):
    """Сайты-приложения (Next.js, Nuxt и т. п.) показывают текст скриптом, а сам текст лежит в JSON
    внутри <script>. Берём самую длинную «прозу», где есть слово из заголовка статьи."""
    title = meta(soup, "og:title", "twitter:title") or (soup.title.get_text(" ") if soup.title else "")
    words = {w.lower() for w in re.findall(r"[^\W\d_]{5,}", title)}
    best = ""
    for tag in soup.find_all("script"):
        if tag.get("src") or tag.get("type") == "application/ld+json":
            continue
        code = tag.string or tag.get_text() or ""
        for m in JSON_STRING.finditer(code):
            try:
                value = json.loads('"' + m.group(1) + '"')
            except ValueError:
                continue
            text = strip_html(value)
            if len(text) <= len(best) or not prose(text):
                continue
            if words and not any(w in text.lower() for w in words):
                continue  # длинный, но не про эту статью: баннер, условия, другая новость
            best = text
    return best


def page_text(raw, url, soup):
    """Текст статьи из HTML: обычная разметка, затем JSON-LD, затем данные приложения."""
    text = ""
    if trafilatura is not None:
        text = trafilatura.extract(raw, url=url, include_comments=False, include_tables=True,
                                   favor_precision=True) or ""
    if len(text) < 200:
        main = soup.find("article") or soup.find("main") or soup
        text = "\n".join(clean(p.get_text(" ")) for p in main.find_all(["p", "li", "h2"]) if len(clean(p.get_text(" "))) > 30)
    if len(text) < 200 and not paid(soup):
        for found in (ld_body(soup), script_body(soup)):
            if len(found) > len(text):
                text = found
    return text.strip()


def published_at(raw, url, soup):
    published = None
    if trafilatura is not None:
        try:
            found = trafilatura.extract_metadata(raw, default_url=url)
            if found is not None and found.date:
                published = parse_when(found.date)
        except Exception:  # noqa: BLE001
            pass
    if published is None:
        for attr in ("article:published_time", "datePublished", "date", "dc.date"):
            tag = soup.find("meta", attrs={"property": attr}) or soup.find("meta", attrs={"name": attr})
            if tag and tag.get("content"):
                published = parse_when(tag["content"])
                if published:
                    break
    if published is None:
        for node in ld_nodes(soup):
            if isinstance(node.get("datePublished"), str):
                published = parse_when(node["datePublished"])
                if published:
                    break
    if published is None:
        t = soup.find("time")
        if t is not None:
            published = parse_when(t.get("datetime", "")) or german_date(t.get_text(" "))
    if published is None:
        published = german_date(clean(soup.get_text(" "))[:1500])
    return published


def fetch(url):
    """Вернуть {url, text, teaser, published, paywall, host}. Текст может быть коротким (платный доступ);
    teaser — анонс из описания страницы, он есть почти всегда."""
    r = get(url, timeout=(5, 12))
    raw = r.text
    soup = BeautifulSoup(raw, "lxml")
    text = page_text(raw, r.url, soup)
    if len(text) < 200:
        # Упрощённая AMP-версия страницы обычно отдаёт текст без скриптов.
        amp = soup.find("link", rel="amphtml")
        amp_url = urljoin(r.url, amp["href"]) if amp is not None and amp.get("href") else ""
        if amp_url.startswith("https://") and amp_url != r.url:
            try:
                a = get(amp_url, timeout=(5, 12))
                found = page_text(a.text, a.url, BeautifulSoup(a.text, "lxml"))
                if len(found) > len(text):
                    text = found
            except Exception as exc:  # noqa: BLE001
                log(f"AMP-версия недоступна: {urlsplit(amp_url).hostname} ({type(exc).__name__})")
    teaser = meta(soup, "og:description", "description", "twitter:description")[:600]
    host = (urlsplit(r.url).hostname or "").removeprefix("www.")
    if len(text) < 200:
        log(f"Текст статьи не найден: {host} — {len(raw)} байт, абзацев <p>: {len(soup.find_all('p'))}, "
            f"JSON-LD: {len(soup.find_all('script', type='application/ld+json'))}, "
            f"AMP: {'да' if soup.find('link', rel='amphtml') else 'нет'}, анонс: {len(teaser)} зн.")
    # Платный доступ — только по признакам на странице. Короткий текст сам по себе не платный:
    # у города и полиции объявление бывает в одно предложение, и это весь текст.
    paywall = paid(soup) or bool(re.search(r"(Plus|Abo|Premium)-?(Artikel|Inhalt)|jetzt (weiter)?lesen mit",
                                           raw[:200000], re.I) and len(text) < 1200)
    return {"url": r.url, "text": text[:9000], "teaser": teaser, "published": published_at(raw, r.url, soup),
            "paywall": paywall, "host": host}


def original(lead_row):
    """Настоящий адрес и текст. Не бросает исключений: при неудаче работаем по заголовку."""
    url = lead_row["url"]
    try:
        if lead_row.get("kind") == "gnews":
            url = resolve_gnews(url)
    except Exception as exc:  # noqa: BLE001
        log(f"Google News: адрес оригинала не получен ({type(exc).__name__})")
        # Страница самого Google News ничего не даст, а её описание — общий текст Google, не анонс.
        return {"url": url, "text": "", "teaser": "", "published": None, "paywall": False, "host": "news.google.com"}
    try:
        return fetch(url)
    except Exception as exc:  # noqa: BLE001
        log(f"Оригинал недоступен: {urlsplit(url).hostname} ({type(exc).__name__})")
        return {"url": url, "text": "", "teaser": "", "published": None, "paywall": True,
                "host": (urlsplit(url).hostname or "").removeprefix("www.")}
