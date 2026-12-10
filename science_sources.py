"""Bayreuth 24: shared configuration and event history."""
import hashlib
import html
import json
import os
import re
import subprocess
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "state" / "posted.json"
UA = "Bayreuth24/1.0 (local news reader)"
LOG = []
_DURABLE_STATE = False


def enable_state_checkpoints():
    global _DURABLE_STATE
    _DURABLE_STATE = env('GITHUB_ACTIONS') == 'true' and env('GITHUB_REF_NAME') == 'main'


def checkpoint_state(state):
    """Persist the outbox before an irreversible Telegram side effect.

    Never force-push or overwrite a newer main. A failed checkpoint stops
    delivery; a subsequent run can inspect the last committed intent.
    """
    save_state(state)
    if not _DURABLE_STATE:
        return
    def git(*args, check=True):
        return subprocess.run(['git', *args], cwd=ROOT, timeout=45,
                              capture_output=True, check=check)
    try:
        git('add', '--', 'state/posted.json')
        diff = git('diff', '--cached', '--quiet', '--', 'state/posted.json', check=False)
        if diff.returncode == 1:
            git('-c', 'user.name=channel-bot', '-c', 'user.email=channel-bot@users.noreply.github.com',
                'commit', '-m', 'state: Telegram delivery checkpoint', '--', 'state/posted.json')
        elif diff.returncode != 0:
            raise RuntimeError('Cannot inspect checkpoint')
        # Push even when the file is unchanged: a prior push may have failed.
        git('push', 'origin', 'HEAD:main')
    except (OSError, subprocess.SubprocessError, RuntimeError):
        raise RuntimeError('Telegram state checkpoint failed; delivery stopped') from None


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
    host = p.netloc.lower()
    if host == "polizei.bayern.de":
        host = "www.polizei.bayern.de"
    return urlunsplit((p.scheme.lower(), host, p.path.rstrip("/") or "/",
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
    result = {"titles": list(dict.fromkeys(t for t in titles if t))[-200:],
              "events": list(dict.fromkeys(e for e in events if e))[-150:],
              "topics": state["topics"][-10:], "sources": state["sources"][-8:]}
    if "shared_records" in state:
        result["records"] = state["shared_records"][-30:]
    return result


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
    if draft.get("topic") in ("digest_night", "digest_day"):
        return  # Do not poison ordinary-news duplicate detection with a roundup.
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


