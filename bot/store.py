"""Единая база редакции: что уже видели, что предложили, что опубликовали, статистика."""
import json
import pathlib
import time

from bot.util import local_now

ROOT = pathlib.Path(__file__).resolve().parent.parent
PATH = ROOT / "state" / "bot.json"
KEEP_SEEN_DAYS = 14
KEEP_EVENTS_DAYS = 10
KEEP_STORY_DAYS = 35  # опубликованные истории помним дольше, чтобы связывать продолжения
KEEP_STATS_DAYS = 14


def empty():
    return {"version": 1, "seen": {}, "events": [], "queue": [], "flags": {}, "stats": {},
            "alerts": {"seen": {}, "signatures": {}}, "tg_offset": 0, "health": {}, "archive": []}


def load():
    if PATH.exists():
        data = json.loads(PATH.read_text(encoding="utf-8"))
        base = empty()
        base.update(data)
        return base
    state = empty()
    old = ROOT / "state" / "posted.json"
    if old.exists():
        # Переход со старой редакции: уже предложенные ссылки не предлагать снова.
        try:
            for url in json.loads(old.read_text(encoding="utf-8")).get("urls", []):
                from bot.events import url_key
                state["seen"][url_key(url)] = time.time()
        except (ValueError, AttributeError):
            pass
    return state


def save(state):
    cut = time.time()
    state["seen"] = {k: v for k, v in state["seen"].items() if v > cut - KEEP_SEEN_DAYS * 86400}
    state["events"] = [e for e in state["events"]
                       if e.get("ts", 0) > cut - (KEEP_STORY_DAYS if e.get("status") == "proposed" else KEEP_EVENTS_DAYS) * 86400][-1500:]
    state["archive"] = [a for a in state.get("archive", []) if a.get("ts", 0) > cut - KEEP_STORY_DAYS * 86400][-400:]
    days = sorted(state["stats"])
    for day in days[:-KEEP_STATS_DAYS]:
        state["stats"].pop(day, None)
    PATH.parent.mkdir(exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(PATH)


class Stats:
    """Счётчики за день по каждому источнику и по этапам — основа вечернего отчёта."""

    def __init__(self, state):
        self.day = local_now().date().isoformat()
        self.data = state["stats"].setdefault(self.day, {"sources": {}, "stages": {}, "skipped": [], "runs": 0})
        self.health = state["health"]

    def source(self, label, found=0, error=None):
        row = self.data["sources"].setdefault(label, {"found": 0, "runs": 0, "errors": 0, "new": 0, "sent": 0})
        row["runs"] += 1
        row["found"] = max(row["found"], found)
        h = self.health.setdefault(label, {"zero": 0, "err": 0})
        if error:
            row["errors"] += 1
            row["last_error"] = error
            h["err"] += 1
        else:
            h["err"] = 0
            h["zero"] = h["zero"] + 1 if found == 0 else 0
            if found:
                h["ok"] = time.time()

    def source_event(self, label, key):
        row = self.data["sources"].setdefault(label, {"found": 0, "runs": 0, "errors": 0, "new": 0, "sent": 0})
        row[key] = row.get(key, 0) + 1

    def stage(self, key, n=1):
        self.data["stages"][key] = self.data["stages"].get(key, 0) + n

    def skipped(self, title, reason):
        rows = self.data["skipped"]
        if len(rows) < 60:
            rows.append({"title": title[:120], "reason": reason[:80]})
