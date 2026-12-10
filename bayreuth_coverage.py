"""Priority signals are search leads, never confirmed facts or publication approval."""
import datetime as dt
import re
from urllib.parse import urlsplit, urljoin
from bs4 import BeautifulSoup

FEDERAL_LIST = "https://www.presseportal.de/blaulicht/nr/64017"
FEDERAL_LOCAL = "https://www.presseportal.de/blaulicht/r/Bayreuth"
FEDERAL_SOURCE = "Bundespolizeidirektion München (Presseportal)"
# Common headline variants, including reversed word order and non-passive forms.
RAIL_CONTACT = (
    r"bahnbetriebsunfall|(?:vom|von (?:einem |einer |der |dem )?)\s*(?:zug|bahn|regionalzug|personenzug)\s+(?:erfasst|überrollt|überfahren)|"
    r"\b(?:zug|regionalzug|personenzug|bahn)\s+(?:erfasst|überrollt|überfährt|überfuhr)\s+(?:eine[nr]?\s+|den\s+|die\s+|einen\s+)?(?:person|mensch|mann|frau|kind)|"
    r"(?:person|mensch|mann|frau|kind)\w*\s+(?:kam|kamen)\s+ums\s+leben|todesopfer"
)

CRITICAL = re.compile(
    RAIL_CONTACT + r"|personenschaden|bahnunfall|zugunfall|kollision\s+von\s+.*?zügen|(?:vom|von einem|durch einen)\s+zug\s+(?:erfasst|überrollt)|"
    r"zug\s+(?:erfasst|überrollt)|(?:personen?|mensch(?:en)?)\s+(?:im|auf dem)\s+gleis(?:bereich)?|"
    r"tödlich|lebensgefährlich|schwerverletz|schwer\s+verletzt|tötungsdelikt|totschlag|"
    r"großbrand|dachstuhlbrand|wohnungsbrand|vollbrand|großeinsatz|explosion|"
    r"entführ|vermisst|evakuier|abkochgebot|trinkwasserwarnung|bombenfund|"
    r"schwer(?:er|en|es)\s+(?:verkehrs)?unfall|(?:lkw|sattelzug)\w*\s+(?:umgekippt|umgestürzt|kippt|stürzt)|"
    r"winterglätte|glättebedingte[nr]?\s+unfäll", re.I)
EXERCISE = re.compile(r"\b(?:übung|großübung|einsatzübung|training|simulation|übungsszenario)\b", re.I)
# Geography is a reason to inspect the article, not proof of the event location.
def local_hint(text, places):
    return any(re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", text, re.I) for p in places)

def priority_signal(row, places):
    title = str(row.get("title", ""))
    summary = str(row.get("summary", ""))
    raw = title + " " + summary
    return bool(CRITICAL.search(raw) and local_hint(raw, places) and not EXERCISE.search(title))

IMMEDIATE = re.compile(
    RAIL_CONTACT + r"|personenschaden|bahnunfall|zugunfall|zug\s+(?:erfasst|überrollt)|"
    r"kollision\s+von\s+.*?zügen|tödlich|lebensgefährlich|tötungsdelikt|totschlag|"
    r"entführ|vermisst|großbrand|explosion|bombenfund|trinkwasserwarnung|abkochgebot", re.I)

def signal_level(row):
    return 2 if IMMEDIATE.search(str(row.get("title", "")) + " " + str(row.get("summary", ""))) else 1

def first_critical(candidates, places):
    """Bounded first pass, without asking an AI to decide which leads to read."""
    rows = [r for r in candidates if priority_signal(r, places)]
    rows.sort(key=lambda r: (signal_level(r), not r.get("coverage_attempt"), r.get("date", ""), -r.get("coverage_attempt", 0)), reverse=True)
    return [dict(r, selection_priority=0) for r in rows[:8]]

def federal_article(url):
    p = urlsplit(url)
    return (p.scheme == "https" and p.netloc in ("www.presseportal.de", "presseportal.de")
            and bool(re.fullmatch(r"/blaulicht/pm/64017/\d+/?", p.path)))

def federal_rows(markup, list_url, today, places, clean, canonical_url, parse_date, seen):
    """Read published federal press-release links only, not media/paywalls."""
    soup = BeautifulSoup(markup, "html.parser")
    result = {}
    for h in soup.select("h2, h3"):
        a = h.find("a", href=True) or h.find_parent("a", href=True)
        if a is None:
            continue
        url = canonical_url(urljoin(list_url, a["href"]))
        if url in seen or url in result or not federal_article(url):
            continue
        title = clean(h.get_text(" ", strip=True))
        if len(title) < 12:
            continue
        card = title
        day = None
        for parent in list(h.parents)[:5]:
            # Never collect the text of multiple cards or page navigation.
            if len(parent.select("h2, h3")) != 1:
                break
            value = clean(parent.get_text(" ", strip=True))
            if len(value) > 2500:
                break
            card = value
            times = parent.select("time[datetime]")
            if len(times) == 1:
                try:
                    day = dt.date.fromisoformat(times[0]["datetime"][:10])
                except ValueError:
                    pass
            if day is None:
                # A listing publication stamp must precede the headline.
                before = value.split(title, 1)[0]
                stamp = re.search(r"\b\d{1,2}\.\d{1,2}\.20\d{2}\b", before)
                if stamp:
                    day = parse_date(stamp[0])
        if day is not None and not 0 <= (today - day).days <= 4:
            continue
        if not local_hint(card, places):
            continue
        result[url] = {"url": url, "source": FEDERAL_SOURCE, "kind": "federal_police",
                       "title": title[:350], "summary": card[:700],
                       "date": day.isoformat() if day else ""}
    return sorted(result.values(), key=lambda r: (priority_signal(r, places), r["date"]), reverse=True)[:20]

def retain_signals(candidates, state, known, places, valid_path, now):
    """Persist only unverified local priority leads across failed editorial runs.

    Keep fresh candidates available even if a listing rotates. Do not retain
    news that already has an approval/publication record. No article bodies.
    """
    day = now.date()
    ts = now.timestamp()
    old = state.get("coverage_queue", {})
    if not isinstance(old, dict):
        old = {}
    queue = {}
    for key, row in old.items():
        if not isinstance(row, dict) or key in known or key != row.get("url"):
            continue
        try:
            if not valid_path(row["kind"], key) or not priority_signal(row, places):
                continue
            if not 0 <= ts - row["coverage_first"] < 48 * 3600:
                continue
            if row.get("date") and not 0 <= (day - dt.date.fromisoformat(row["date"])).days <= 4:
                continue
            queue[key] = row
        except (ValueError, KeyError, TypeError):
            continue
    for row in candidates:
        url = row.get("url")
        if not url or url in known or not priority_signal(row, places) or not valid_path(row.get("kind"), url):
            continue
        prior = queue.get(url, {})
        safe = {k: row.get(k, "") for k in ("url", "source", "kind", "title", "summary", "date")}
        safe["coverage_first"] = prior.get("coverage_first", ts)
        safe["coverage_attempt"] = prior.get("coverage_attempt", 0)
        queue[url] = safe
    queue = dict(sorted(queue.items(), key=lambda item: (item[1]["date"], item[1]["coverage_first"]), reverse=True)[:100])
    state["coverage_queue"] = queue
    # Current listings supply flags such as scout_handoff; preserve them.
    by_url = {r.get("url"): r for r in candidates}
    for key, row in queue.items():
        by_url[key] = {**row, **by_url.get(key, {})}
    # Retry a failed lead later; a persistently malformed article must not
    # consume the entire quota on every run. A new scout handoff takes precedence.
    return [r for r in by_url.values() if not r.get("coverage_attempt") or
            ts - r["coverage_attempt"] >= 90 * 60 or r.get("scout_handoff")]

def note_attempt(state, candidate, now):
    row = state.get("coverage_queue", {}).get(candidate.get("url"))
    if row:
        row["coverage_attempt"] = now.timestamp()


def enrich_regional_signals(rows, places, load, log):
    """Regional headlines can omit Bayreuth, e.g. ice accident roundups.
    Inspect a small number of official originals before asking the AI.
    The extracted local sentence is a discovery hint only.
    """
    pool = [r for r in rows if r.get("source") == "Polizei Oberfranken RSS"
            and CRITICAL.search(str(r.get("title", "")) + " " + str(r.get("summary", "")))
            and not priority_signal(r, places)
            and not EXERCISE.search(str(r.get("title", "")))]
    pool.sort(key=lambda r: (signal_level(r), r.get("date", "")), reverse=True)
    opened = matched = 0
    for row in pool[:4]:
        try:
            opened += 1
            article = load(row)
            if not article:
                continue
            body = article["text"]
            # Keep a bounded contiguous excerpt around the first local match.
            hits = [m for p in places for m in re.finditer(r"(?<!\w)" + re.escape(p) + r"(?!\w)", body, re.I)]
            if not hits:
                continue
            m = min(hits, key=lambda x:x.start())
            excerpt = body[max(0, m.start()-120):m.end()+200]
            row["summary"] = (row.get("summary", "")[:300] + " " + excerpt)[:700]
            matched += 1
        except Exception as exc:
            log("Региональный оригинал отложен: " + type(exc).__name__)
    if opened:
        log(f"Расширенная проверка региона: {opened} оригиналов, {matched} локальных сигналов")
    return rows
