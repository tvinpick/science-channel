"""Science Channel 2.0: configuration, state and article collection."""
import calendar
import hashlib
import html
import json
import os
import re
import subprocess
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import requests
import trafilatura
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "state" / "posted.json"
SOURCES_PATH = ROOT / "sources.txt"
UA = "ScienceChannel/2.0 (RSS news reader)"
LOG = []


def env(key, default=""):
    return os.environ.get(key, "").strip() or default


def log(message):
    print(message, flush=True)
    LOG.append(str(message))


def summarize_run():
    path = env("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n".join("- " + s.replace("\n", " ") for s in LOG[-100:]) + "\n")


def clean(value):
    return re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip()


def html_text(value):
    return clean(BeautifulSoup(value or "", "html.parser").get_text(" "))


def public_url(url):
    try:
        p = urlsplit(url)
        return bool(p.scheme in ("https", "http") and p.hostname and not p.username and not p.password)
    except (ValueError, TypeError):
        return False


def canonical_url(url):
    if not public_url(url):
        return ""
    p = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in ("ref", "src", "cmpid", "fbclid")]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/") or "/",
                       urlencode(sorted(query)), ""))


def normalized(value):
    return " ".join(re.findall(r"\w+", clean(value).casefold().replace("ё", "е")))


def similar_title(a, b):
    a, b = normalized(a), normalized(b)
    if not a or not b:
        return False
    if a == b:
        return True
    sa, sb = set(a.split()), set(b.split())
    return (len(sa & sb) >= 4 and len(sa & sb) / len(sa | sb) >= .7
            or min(len(a), len(b)) >= 35 and SequenceMatcher(None, a, b).ratio() >= .88)


@dataclass
class Candidate:
    source: str
    url: str
    title: str
    summary: str
    feed_body: str = ""
    image: str = ""


@dataclass
class Article:
    candidate: Candidate
    text: str
    url: str
    image: str = ""
    extraction: str = "article"


def load_state(preview=False):
    if preview and env("GITHUB_ACTIONS") == "true":
        # Read current production history, not the snapshot in a feature branch.
        subprocess.run(["git", "fetch", "--no-tags", "origin", "main"], cwd=ROOT,
                       check=True, timeout=60, capture_output=True)
        raw = subprocess.run(["git", "show", "FETCH_HEAD:state/posted.json"], cwd=ROOT,
                             check=True, timeout=20, capture_output=True, text=True,
                             encoding="utf-8").stdout
        state = json.loads(raw)
    elif STATE_PATH.exists():
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    else:
        state = {}
    if not isinstance(state, dict):
        raise ValueError("Invalid history file; refusing to publish")
    defaults = {"urls": [], "titles": [], "topics": [], "sources": [],
                "pending": {}, "tg_offset": 0, "events": [], "article_fingerprints": []}
    for key, default in defaults.items():
        state.setdefault(key, default)
        if not isinstance(state[key], type(default)):
            raise ValueError("Invalid history field: " + key)
    return state


def save_state(state):
    for key, limit in (("urls", 3000), ("titles", 500), ("topics", 50),
                       ("sources", 50), ("events", 300), ("article_fingerprints", 1000)):
        state[key] = state.get(key, [])[-limit:]
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE_PATH)


def history(state):
    titles = state["titles"] + [p.get("title", "") for p in state["pending"].values()]
    events = state["events"] + [p.get("event", "") for p in state["pending"].values()]
    return {"titles": list(dict.fromkeys(t for t in titles if t))[-200:],
            "events": list(dict.fromkeys(e for e in events if e))[-150:],
            "topics": state["topics"][-10:], "sources": state["sources"][-8:]}


def known_urls(state):
    return {canonical_url(u) for u in state["urls"]} | {
        canonical_url(p.get("link", "")) for p in state["pending"].values()
    }


def article_fingerprint(text):
    """Match syndicated copies even when source URLs or punctuation differ."""
    value = normalized(text)
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if len(value) >= 100 else ""


def known_fingerprints(state):
    return set(state.get("article_fingerprints", [])) | {
        p.get("article_fingerprint", "") for p in state.get("pending", {}).values()
        if p.get("article_fingerprint")
    }


def remember(state, draft, published=False):
    fingerprint = draft.get("article_fingerprint")
    if fingerprint and fingerprint not in state.setdefault("article_fingerprints", []):
        state["article_fingerprints"].append(fingerprint)
    url = canonical_url(draft["link"])
    if url and url not in known_urls(state):
        state["urls"].append(url)
    for key, field in (("titles", "title"), ("events", "event")):
        v = draft.get(field)
        if v and v not in state[key]:
            state[key].append(v)
    if published:
        state["topics"].append(draft.get("topic", ""))
        state["sources"].append(draft.get("source", ""))


def draft_id(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:20]


def collect(state, max_age_hours=72):
    sources = []
    for line in SOURCES_PATH.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "|" in line:
            name, url = (x.strip() for x in line.split("|", 1))
            if public_url(url):
                sources.append((name, url))
    seen = known_urls(state)
    titles = history(state)["titles"]
    by_source = defaultdict(deque)
    now = time.time()
    for name, url in sources:
        try:
            res = requests.get(url, headers={"User-Agent": UA}, timeout=(5, 15))
            res.raise_for_status()
            entries = feedparser.parse(res.content).entries
        except Exception as exc:
            log(f"RSS {name}: {type(exc).__name__}")
            continue
        for e in entries[:40]:
            link = canonical_url(e.get("link", ""))
            title = html_text(e.get("title", ""))
            ts = e.get("published_parsed") or e.get("updated_parsed")
            if not link or link in seen or not title or not ts:
                continue
            age = now - calendar.timegm(ts)
            if age > max_age_hours * 3600 or age < -3600:
                continue
            if any(similar_title(title, t) for t in titles):
                continue
            summary = html_text(e.get("summary", ""))
            body = max((html_text(x.get("value", "")) for x in e.get("content", [])),
                       key=len, default="")
            image = ""
            for m in e.get("media_content", []) + e.get("media_thumbnail", []):
                if public_url(m.get("url", "")) and m.get("medium", "image") == "image":
                    image = m["url"]
                    break
            by_source[name].append(Candidate(name, link, title, summary[:600], body[:24000], image))
            seen.add(link)
            titles.append(title)
            if len(by_source[name]) >= 5:
                break
        log(f"RSS {name}: {len(by_source[name])} новых кандидатов")
    result = []
    while any(by_source.values()) and len(result) < 60:
        for q in by_source.values():
            if q and len(result) < 60:
                result.append(q.popleft())
    return result


def enough_text(text):
    return len(text) >= 1200 and len(text.split()) >= 150


def fetch_article(candidate):
    text, image, url = "", candidate.image, candidate.url
    try:
        response = requests.get(candidate.url, headers={"User-Agent": UA}, timeout=(7, 22))
        response.raise_for_status()
        if not public_url(response.url):
            raise ValueError("Invalid redirect")
        url = canonical_url(response.url)
        page = response.text
        soup = BeautifulSoup(page, "html.parser")
        text = clean(trafilatura.extract(page, include_comments=False, include_tables=False) or "")
        if not enough_text(text):
            alternatives = [text]
            for script in soup.find_all("script", type="application/ld+json"):
                try:
                    data = json.loads(script.string or script.get_text())
                    stack = [data]
                    while stack:
                        obj = stack.pop()
                        if isinstance(obj, dict):
                            if isinstance(obj.get("articleBody"), str):
                                alternatives.append(html_text(obj["articleBody"]))
                            stack.extend(v for v in obj.values() if isinstance(v, (dict, list)))
                        elif isinstance(obj, list):
                            stack.extend(obj)
                except (ValueError, TypeError):
                    continue
            text = max(alternatives, key=len)
        for key in ("og:image", "twitter:image"):
            tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
            if tag and public_url(tag.get("content", "")):
                image = tag["content"]
                break
    except Exception as exc:
        log(f"Статья {candidate.source}: {type(exc).__name__}")
    extraction = "article"
    if not enough_text(text) and enough_text(candidate.feed_body):
        text = candidate.feed_body
        extraction = "full_rss"
    if not enough_text(text):
        log("Отклонено: недостаточно полного исходного текста")
        return None
    return Article(candidate, text[:24000], url, image, extraction)
