"""Отбор без ИИ: свежесть, география, повторы, важность по правилам."""
import re
import time
from urllib.parse import urlsplit

from bot import config
from bot.sources import age_hours
from bot.util import fold

STOP = set("""
aber alle allem allen aller auch auf aus bei beim bis dass dem den der des die dies diese diesem dieser
durch ein eine einem einen einer eines fur gegen hat hatte ihr ihre im in ist jetzt kann mit nach
neue neuer neues nicht noch nun oder ohne sich sie sind soll uber und unter vom von vor war wegen
wie wieder wird wurde wurden zum zur zwei drei mehr erst heute morgen gestern sowie einen
bayreuth bayreuther bayreuths oberfranken oberfrankische landkreis kreis region stadt polizei
meldung update news live aktuell fotos video bilder
""".split())
KIND_RANK = {"police": 0, "fire": 0, "roads": 1, "transport": 1, "official": 1, "media": 2, "gnews": 3}


def tokens(text):
    words = re.findall(r"[a-z0-9]{4,}", fold(text))
    return {w for w in words if w not in STOP and not w.isdigit()}


def similarity(a, b):
    if not a or not b:
        return 0.0
    common = len(a & b)
    # Немецкие сложные слова: «Zugunfall» ~ «Zugunfalls», «Großeinsatz» ~ «Großeinsatzes».
    for x in a - b:
        if len(x) >= 7 and any(len(y) >= 7 and (x.startswith(y[:7]) and y.startswith(x[:7])) for y in b - a):
            common += 0.8
    return common / max(2, min(len(a), len(b)))


def url_key(url):
    p = urlsplit(url or "")
    host = (p.hostname or "").removeprefix("www.").removeprefix("m.")
    if host == "news.google.com":
        return "gn:" + p.path.rsplit("/", 1)[-1]
    return host + p.path.rstrip("/").lower()


def rule_importance(text):
    t = fold(text)
    if config.URGENT.search(t):
        return "urgent"
    if config.MAJOR.search(t):
        return "major"
    return "normal"


RANK = {"urgent": 0, "major": 1, "normal": 2}


def triage(leads, state, stats, fresh_start_hours=None):
    """Вернуть кластеры новых местных сигналов, самые важные первыми."""
    seen = state["seen"]
    now_ts = time.time()
    kept = []
    for row in leads:
        key = url_key(row["url"])
        if key in seen:
            continue
        seen[key] = now_ts
        stats.stage("signals_new")
        title_text = row["title"] + " " + row.get("summary", "")
        if config.SKIP.search(fold(title_text)):
            stats.stage("skip_ads")
            continue
        age = age_hours(row)
        limit = config.FRESH_HOURS.get(row["kind"], 48)
        if fresh_start_hours is not None:
            limit = min(limit, fresh_start_hours)
        if age is not None and age > limit:
            stats.stage("skip_old")
            continue
        if age is None and row["kind"] in ("gnews", "media") and fresh_start_hours is not None:
            continue
        place = config.place_of(row["title"] if row["kind"] == "gnews" else title_text,
                                local_source=row["kind"] in ("police", "fire") or not row.get("geo"))
        if row.get("geo") and not place:
            if row["kind"] != "police":
                stats.stage("skip_geo")
                continue
            # В лентах полиции место часто только в тексте: проверим после загрузки статьи.
            row["needs_geo"] = True
        row["place"] = place or "Bayreuth"
        row["rule_importance"] = rule_importance(title_text)
        row["tokens"] = sorted(tokens(row["title"]))
        stats.source_event(row["channel"], "new")
        kept.append(row)

    # Один и тот же случай из разных источников — один кластер.
    clusters = []
    for row in sorted(kept, key=lambda r: (KIND_RANK.get(r["kind"], 3), -len(r.get("summary", "")))):
        t = set(row["tokens"])
        for c in clusters:
            if similarity(t, c["tokens"]) >= 0.6:
                c["leads"].append(row)
                c["tokens"] |= t
                if RANK[row["rule_importance"]] < RANK[c["importance"]]:
                    c["importance"] = row["rule_importance"]
                break
        else:
            clusters.append({"leads": [row], "tokens": set(t), "importance": row["rule_importance"]})

    # Сверка с тем, что редакция уже видела за трое суток.
    recent = [e for e in state["events"] if e.get("ts", 0) > now_ts - 72 * 3600]
    out = []
    for c in clusters:
        best, score = None, 0.0
        for e in recent:
            s = similarity(c["tokens"], set(e.get("tokens", [])))
            if s > score:
                best, score = e, s
        extra = c["tokens"] - set(best.get("tokens", [])) if best is not None else set()
        if best is not None and score >= 0.75 and len(extra) < 2:
            best.setdefault("urls", []).extend(r["url"] for r in c["leads"][:3])
            best["urls"] = best["urls"][-10:]
            stats.stage("dup_rules")
            stats.skipped(c["leads"][0]["title"], "повтор: " + best.get("title_ru", best.get("title", ""))[:60])
            continue
        c["maybe"] = [e for e in recent if similarity(c["tokens"], set(e.get("tokens", []))) >= 0.34][:4]
        out.append(c)
    out.sort(key=lambda c: (RANK[c["importance"]], min(KIND_RANK.get(r["kind"], 3) for r in c["leads"])))
    stats.stage("clusters", len(out))
    return out


def primary(cluster):
    """Лучший источник для чтения: официальный и с текстом, Google News — в последнюю очередь."""
    return sorted(cluster["leads"], key=lambda r: (KIND_RANK.get(r["kind"], 3), -len(r.get("summary", ""))))[0]
