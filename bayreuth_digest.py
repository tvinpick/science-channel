"""Editorial digests. No AI, no public send, no invented incident times."""
import datetime as dt
import html
import re
from zoneinfo import ZoneInfo

from science_sources import checkpoint_state, draft_id, log, similar_title
from science_telegram import approval_buttons, visible_length
from bayreuth_cards import card_spec

TZ = ZoneInfo("Europe/Berlin")
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря")
CATEGORIES = ("ДТП", "Пожары", "Полиция", "Ограничения движения")
VALID_STATUS = {"published", "pending", "scout"}
LOCAL_LINK = re.compile(r"^https://t\.me/Bayreuth24/[1-9]\d*$", re.I)
# Deliberately conservative: require an explicit date AND clock in the same
# audited sentence as an occurrence. Publication times are never counted.
WHEN = re.compile(
    r"(?<!\d)(\d{1,2})\s+(" + "|".join(MONTHS) +
    r")\s+(20\d{2})(?:\s+года)?\s*(?:,?\s*(?:в|около))\s*"
    r"([01]?\d|2[0-3]):([0-5]\d)(?!\d)", re.I)
EVENT = re.compile(r"\b(?:произош\w+|столкну\w+|загорел\w+|опрокинул\w+|"
                   r"вспыхнул\w+|зафиксирован\w+|перекрыл\w+|"
                   r"полиция\s+задержала|полиция\s+выехала)\b", re.I)
AMBIGUOUS = re.compile(r"\b(?:сообщ\w+|публикац\w+|опубликов\w+|"
                       r"предстоит|запланирован\w+|будет|ранее|между|"
                       r"несколько|два|две|три|четыре)\b", re.I)


def day_label(day):
    return f"{day.day} {MONTHS[day.month - 1]}"


def window(kind, now):
    today = now.astimezone(TZ).date()
    def at(day, hour, minute=0):
        return dt.datetime.combine(day, dt.time(hour, minute), TZ)
    if kind == "night":
        return at(today - dt.timedelta(days=1), 22), at(today, 6)
    if kind == "day":
        return at(today, 6), at(today, 21, 30)
    raise ValueError("Invalid digest kind")


def due(now):
    local = now.astimezone(TZ)
    clock = local.time()
    if dt.time(7, 15) <= clock < dt.time(11):
        return "night"
    if dt.time(21, 30) <= clock:
        return "day"
    return None


def event_time(row):
    summary = str(row.get("summary", ""))
    hits = list(WHEN.finditer(summary))
    if len(hits) != 1:
        return None
    match = hits[0]
    # Do not let a publication date or an ambiguous range qualify.
    # Split on sentence boundaries, not on the decimal punctuation in times.
    before = re.split(r"(?<=[.!?])\s+", summary[:match.start()])[-1]
    after = re.split(r"(?<=[.!?])\s+", summary[match.end():])[0]
    context = before + match.group() + after
    if not EVENT.search(context) or AMBIGUOUS.search(context) or re.search(r"\bне\b", context, re.I):
        return None
    if re.search(r"\d{1,2}:\d{2}", before + after):
        return None
    try:
        # Reject ambiguous/nonexistent DST local times instead of guessing.
        naive = dt.datetime(int(match[3]), MONTHS.index(match[2].lower()) + 1,
                            int(match[1]), int(match[4]), int(match[5]))
        value = naive.replace(tzinfo=TZ)
        if value.utcoffset() != naive.replace(tzinfo=TZ, fold=1).utcoffset():
            return None
        return value
    except ValueError:
        return None


def category(row):
    topic = row.get("topic")
    value = str(row.get("summary", "")).casefold()
    if topic in ("roads", "police", "transport") and re.search(
            r"\bдтп\b|столкнул|авари[яию]|опрокинул", value):
        return "ДТП"
    if topic in ("fire", "police") and re.search(r"пожар|загорел|возгоран", value):
        return "Пожары"
    if topic in ("roads", "transport") and re.search(r"перекры|ограничени", value):
        return "Ограничения движения"
    if topic == "police":
        return "Полиция"
    return None


def created_at(row):
    try:
        return dt.datetime.fromtimestamp(row["created"], TZ)
    except (ValueError, KeyError, TypeError, OSError, OverflowError):
        return None


def unique_records(rows):
    # The shared store already rejects duplicate events; collapse updates
    # and identical URLs again so a digest cannot count the same chain twice.
    index = {r.get("id"): r for r in rows}
    def root(r):
        seen = set()
        while r.get("previous") in index and r.get("previous") not in seen:
            seen.add(r["previous"])
            r = index[r["previous"]]
        return r.get("id")
    selected, roots, urls = [], set(), set()
    for row in sorted(rows, key=lambda x: created_at(x) or dt.datetime.min.replace(tzinfo=TZ),
                      reverse=True):
        if row.get("status") not in VALID_STATUS or not row.get("summary") or not row.get("event"):
            continue
        key, url = root(row), row.get("url")
        if not key or not url or key in roots or url in urls or any(
                similar_title(row["event"], old["event"]) for old in selected):
            continue
        selected.append(row)
        roots.add(key)
        urls.add(url)
    return selected


def material_line(row, limit=118):
    # The summary has passed the existing independent editorial audit.
    raw = re.sub(r"\s+", " ", str(row.get("summary", ""))).strip()
    if len(raw) > limit:
        raw = raw[:limit].rsplit(" ", 1)[0].rstrip(".,;:") + "…"
    label = html.escape(raw)
    channel = str(row.get("link", ""))
    source = str(row.get("url", ""))
    url = channel if LOCAL_LINK.fullmatch(channel) else source
    # URLs are from the audited shared record, never AI-generated.
    if re.fullmatch(r"https://[^\s<>\"']+", url):
        label += ' <a href="' + html.escape(url, quote=True) + '">Источник</a>'
    return "• " + label


def build(kind, now, rows, snapshots=None):
    start, end = window(kind, now)
    # Limit digest to materials actually observed no later than cutoff.
    # Night can include late morning publication before the review run.
    cutoff = now if kind == "night" else end
    eligible = [r for r in rows if created_at(r) is not None and created_at(r) <= cutoff]
    records = unique_records(eligible)
    period = ("22:00–06:00" if kind == "night" else "06:00–21:30")
    date = (f"{day_label(start.date())} — {day_label(end.date())}"
            if kind == "night" else day_label(end.date()))
    title = "БАЙРОЙТ ЗА НОЧЬ" if kind == "night" else "ИТОГИ ДНЯ"
    head = f"<b>{'🌙' if kind == 'night' else '🌆'} {title}</b>\n{date} | {period}"
    detail = ""
    if kind == "night":
        counts = dict.fromkeys(CATEGORIES, 0)
        matches = []
        for row in records:
            stamp, cat = event_time(row), category(row)
            if stamp is not None and cat and start <= stamp < end:
                counts[cat] += 1
                matches.append(row)
        # Absence of confirmed information is not proof of no incidents.
        stats = "\n".join(f"{cat} — {n if n else 'нет подтверждённых сообщений'}"
                          for cat, n in counts.items())
        parts = [head, "<b>Подтверждённые события</b>\n" + stats]
        detail = " · ".join(f"{cat}: {n if n else '—'}" for cat, n in counts.items())
        if matches:
            parts.append("\n".join(material_line(row) for row in matches[:3]))
        else:
            parts.append("В проверенных редакцией материалах не найдено событий с подтверждённым временем в этот период.")
        # Explicitly separate publications whose event time is not confirmed.
        other = [r for r in records if start <= created_at(r) <= cutoff and
                 category(r) and r not in matches and event_time(r) is None]
        if other:
            parts.append("<b>Другие сообщения (время события не уточнено)</b>\n" +
                         "\n".join(material_line(r, 85) for r in other[:2]))
        footer = "Сводка по доступным материалам, не полная статистика служб."
    else:
        matches = [r for r in records if start <= created_at(r) < end]
        parts = [head, "<b>Главные материалы редакции</b>"]
        if matches:
            parts.append("\n".join(material_line(r) for r in matches[:5]))
        else:
            parts.append("За этот период в общей истории нет проверенных материалов.")
        detail = f"Проверенные материалы: {len(matches)}"
        footer = "По доступным материалам редакции; период отбора, не время всех событий."
    # Counts of notices observed, not unique incidents or emergency dispatches.
    snapshots = snapshots or {}
    observed = []
    for field, label, link in (
            ("digest_traffic", "A9/A70: дорожные сообщения", "https://verkehr.autobahn.de/o/autobahn"),
            ("digest_nina", "NINA: предупреждения", "https://warnung.bund.de/")):
        n = sum(any(start.timestamp() <= sample < end.timestamp()
                    for sample in record.get("samples", []))
                for record in snapshots.get(field, {}).values())
        if n:
            observed.append(f'{label} — {n} (<a href="{link}">источник</a>)')
    if observed:
        parts.append("<b>Мониторинг источников</b>\n" + "\n".join(observed))
    footer += "\n<a href=\"https://t.me/Bayreuth24\">Байройт 24</a>"
    # Keep one Telegram photo + caption, including links. Drop the last
    # optional whole section/line instead of cutting through HTML entities.
    while visible_length("\n\n".join(parts + [footer])) > 1000 and len(parts) > 2:
        parts.pop()
    text = "\n\n".join(parts + [footer])
    if visible_length(text) > 1024:
        raise ValueError("Digest caption too long")
    spec = card_spec("digest_" + kind, "normal", title, date + " · " + period,
                     "cover:city", detail)
    if kind == "night":
        spec["digest_counts"] = counts
    return text, spec


def night_records(rows, now):
    start, end = window("night", now)
    return [row for row in unique_records(rows) if category(row) and
            (stamp := event_time(row)) is not None and start <= stamp < end]


def review_late_reports(tg, state, admin, shared, now, key):
    # A late item is brought to the administrator without sending a second edition.
    reviewed = state.get("digest_night_review", {})
    if reviewed.get("edition") != key or now.astimezone(TZ).hour < 9:
        return False
    seen = set(reviewed["seen"])
    recent = [row for row in night_records(shared.read()["records"], now)
              if row["id"] not in seen]
    if not recent:
        return False
    text = "Утренняя перепроверка ночной сводки. Поступили подтверждённые сведения:"
    batch = []
    for row in recent:
        line = material_line(row)
        if visible_length(text + "\n" + line) > 4000:
            break
        text += "\n" + line
        batch.append(row["id"])
    if not batch:
        return False
    # Reserve only the displayed records. A later pass processes the remainder.
    reviewed["seen"].extend(batch)
    reviewed["late_status"] = "uncertain"
    checkpoint_state(state)
    tg.send(admin, text)
    reviewed["late_status"] = "sent"
    checkpoint_state(state)
    return True


def send_due(tg, state, admin, shared, now=None):
    now = now or dt.datetime.now(TZ)
    kind = due(now)
    if not kind:
        return False
    key = f"digest:{kind}:{now.astimezone(TZ).date().isoformat()}"
    ledger = state.setdefault("digest_deliveries", {})
    pid = draft_id(key)
    if key in ledger or pid in state["pending"]:
        if kind == "night" and ledger.get(key) == "sent":
            return review_late_reports(tg, state, admin, shared, now, key)
        return False
    doc = shared.read()
    text, image = build(kind, now, doc["records"], state)
    from bayreuth_cards import render_card
    render_card(image)  # Fail before checkpoint if the branded card is broken.
    draft = {"edition": "bayreuth24", "text": text, "image": image,
             "link": "", "title": image["title"], "event": key,
             "source": "Редакция", "topic": "digest_" + kind,
             "created": now.timestamp(), "review_delivery": "uncertain"}
    # Persist a one-per-edition intent before any external side effect.
    state["pending"][pid] = draft
    ledger[key] = "uncertain"
    if kind == "night":
        state["digest_night_review"] = {"edition": key, "seen": [row["id"] for row in night_records(doc["records"], now)]}
    for old in sorted(ledger)[:-40]:
        ledger.pop(old, None)
    checkpoint_state(state)
    result = tg.photo(admin, text, image, approval_buttons(pid))
    draft["review_delivery"] = "sent"
    draft["review_message_id"] = result["message_id"]
    ledger[key] = "sent"
    checkpoint_state(state)
    log("Сводка доставлена на одобрение: " + key)
    return True
