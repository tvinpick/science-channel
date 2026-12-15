"""Точка входа: python -m bot.run [news|buttons|morning|evening|test]."""
import datetime as dt
import html
import sys
import time
import traceback

from bot import article, config, events, post, sources, store
from bot.ai import Editor, Unavailable
from bot.tg import Telegram, load_published
from bot.util import TZ, env, fold, local_now, log, short_id

BATCH = 8
MAX_CLUSTERS = 24
QUEUE_HOURS = 6


def main(mode):
    dry = mode in ("test", "preview")
    tg = PreviewTG() if mode == "preview" else Telegram()
    if not tg.token or not tg.admin:
        raise SystemExit("Нет TELEGRAM_BOT_TOKEN или ADMIN_CHAT_ID")
    state = store.load()
    sync_archive(state)
    stats = store.Stats(state)
    stats.data["runs"] += 1
    if mode == "buttons":
        tg.process_buttons()
        return
    if mode == "digest-test":
        tg.process_buttons()
        evening(tg, state, test=True)
        return
    if mode == "alerts-resend":
        safe(check_alerts, tg, state, True)
        store.save(state)
        return
    if mode == "weather-test":
        safe(morning, tg, state, True)
        return
    if mode == "rubrics-test":
        safe(afisha, tg, state, True)
        safe(fuel, tg, state, True)
        return
    if not dry:
        tg.process_buttons()
        safe(check_alerts, tg, state)
    if mode in ("news", "test", "preview"):
        run_news(tg, state, stats, dry)
    if mode == "preview":
        safe(morning, tg, state)
        report(tg, state, [])
        return
    now = local_now()
    if mode == "morning" or (mode == "news" and dt.time(6, 30) <= now.time() < dt.time(10)):
        safe(morning, tg, state)
    if mode == "evening" or (mode == "news" and now.time() >= dt.time(20, 0)):
        safe(evening, tg, state)
    if mode == "news" and dt.time(17, 0) <= now.time() < dt.time(21, 0):
        safe(fuel, tg, state)
    if not dry:
        tg.process_buttons()
        store.save(state)


class PreviewTG:
    """Проверка на реальных новостях без Telegram: всё сохраняется в папку preview/."""
    token = admin = "preview"

    def __init__(self):
        import pathlib
        self.dir = pathlib.Path("preview")
        self.dir.mkdir(exist_ok=True)
        self.n = 0

    def draft(self, did, text, png, buttons, approve=True):
        self.n += 1
        (self.dir / f"{self.n:02d}.png").write_bytes(png)
        (self.dir / f"{self.n:02d}.txt").write_text(text + "\n\nКНОПКИ: " + repr(buttons), encoding="utf-8")
        return {"message_id": self.n}

    def note(self, text, reply_to=None, buttons=None):
        with open(self.dir / "notes.txt", "a", encoding="utf-8") as f:
            f.write(f"--- к {reply_to}\n{text}\n{buttons or ''}\n")
        return {"message_id": 0}


def safe(fn, *args):
    try:
        fn(*args)
    except Exception as exc:  # noqa: BLE001
        log(f"{fn.__name__}: ошибка {type(exc).__name__}: {str(exc)[:200]}")
        traceback.print_exc()


# ---------- новости ----------

def run_news(tg, state, stats, dry):
    leads = sources.collect(stats)
    # Первый запуск новой редакции: не заваливать личку новостями за двое суток.
    fresh_start = None if state["flags"].get("started") else int(env("FRESH_START_HOURS", "10"))
    state["flags"]["started"] = state["flags"].get("started") or local_now().isoformat()
    clusters = events.triage(leads, state, stats, fresh_start_hours=fresh_start)
    queued = restore_queue(state, stats)
    clusters = queued + clusters
    clusters.sort(key=lambda c: events.RANK[c["importance"]])
    later = clusters[MAX_CLUSTERS:]
    clusters = clusters[:MAX_CLUSTERS]
    log(f"Новых событий для редакции: {len(clusters)} (+{len(later)} в очередь)")
    to_queue(state, later)
    if not clusters:
        return
    prepared = []
    for i, c in enumerate(clusters):
        p, art = best_original(c)
        # Ленты полиции: место видно только в тексте сообщения.
        if p.get("needs_geo"):
            place = config.place_of(art["text"][:1500], local_source=True)
            if not place:
                stats.stage("skip_geo")
                continue
            p["place"] = place
        # Дата из самой статьи: старое отсеиваем до ИИ, чтобы не тратить запросы.
        if art["published"] is not None:
            age = (dt.datetime.now(TZ) - art["published"]).total_seconds() / 3600
            if age > config.FRESH_HOURS.get(p["kind"], 48) * 1.5 and c["importance"] != "urgent":
                stats.stage("skip_old")
                stats.skipped(p["title"], f"устарело ({int(age // 24)} дн.)")
                state["events"].append({"id": short_id(art["url"]), "ts": time.time(), "tokens": sorted(c["tokens"]),
                                        "title_de": p["title"], "status": "old"})
                continue
        if not art["text"] and not teaser(p, art) and c["importance"] != "urgent":
            # Только заголовок: такой пост лишь повторяет его. Обычно та же новость скоро приходит
            # из источника с текстом (полиция, Tagblatt, Mainwelle) — её и предложим.
            stats.stage("skip_editorial")
            stats.skipped(p["title"], "только заголовок, без текста")
            continue
        prepared.append((f"c{i}", c, p, art))
    editor = Editor()
    log("ИИ: " + editor.describe())
    for start in range(0, len(prepared), BATCH):
        chunk = prepared[start:start + BATCH]
        items = [ai_item(cid, c, p, art) for cid, c, p, art in chunk]
        try:
            try:
                results = editor.edit(items, context(state))
            except Unavailable:
                if len(items) <= 2 or editor.calls >= editor.max_calls:
                    raise
                log("ИИ: пробую меньшими пачками")
                results = {}
                for k in range(0, len(items), 3):
                    results.update(editor.edit(items[k:k + 3], context(state)))
        except Unavailable as exc:
            log("ИИ недоступен: " + str(exc))
            stats.stage("ai_unavailable", len(chunk))
            for cid, c, p, art in prepared[start:]:
                if c["importance"] == "urgent" and not c.get("raw_sent") and not dry:
                    raw_alert(tg, p, art)
                    c["raw_sent"] = True
            to_queue(state, [c for _, c, _, _ in prepared[start:]])
            return
        proofread(editor, chunk, results)
        missing = []
        batch_ids = {}
        for cid, c, p, art in chunk:
            r = results.get(cid)
            if not r:
                missing.append(c)
                continue
            if r.get("duplicate_of") in batch_ids:
                r["duplicate_of"] = batch_ids[r["duplicate_of"]]
            try:
                batch_ids[cid] = handle(tg, state, stats, c, p, art, r, editor.used, dry)
            except Exception as exc:  # noqa: BLE001
                log(f"Черновик не отправлен: {type(exc).__name__}: {str(exc)[:200]}")
                traceback.print_exc()
                stats.stage("send_error")
                missing.append(c)
        to_queue(state, missing)


def proofread(editor, chunk, results):
    """Корректор: вторая модель сверяет каждый черновик с оригиналом и исправляет факты."""
    todo = []
    for cid, c, p, art in chunk:
        r = results.get(cid)
        if r and r.get("decision") == "publish" and r.get("title") and r.get("paragraphs"):
            published = art.get("published") or sources.parse_when(p.get("published"))
            todo.append({"id": cid, "published": published.astimezone(TZ).strftime("%Y-%m-%d, %A") if published else "",
                         "title_de": p["title"], "has_text": has_text(art),
                         "text_de": (art.get("text") or teaser(p, art))[:2500],
                         "title": r["title"], "place": r.get("place", ""), "paragraphs": r["paragraphs"]})
    if not todo:
        return
    try:
        checked = editor.verify(todo)
    except Exception as exc:  # noqa: BLE001 — корректор не должен ронять выпуск
        log("Корректор недоступен: " + str(exc)[:150])
        checked = {}
    fixed = 0
    for row in todo:
        r = results[row["id"]]
        got = checked.get(row["id"])
        if got is None:
            r["_unchecked"] = True
            continue
        if got.get("paragraphs"):
            r.update(title=got["title"], paragraphs=got["paragraphs"], place=got.get("place") or r.get("place", ""))
            fixed += 1
        r["_fixes"] = got.get("fixes", [])
    log(f"Корректор: проверено {len(checked)} из {len(todo)}, исправлено {fixed}")


def best_original(c):
    """Читаем лучший источник; если там платный доступ — пробуем другие издания из кластера."""
    best = None
    for lead_row in sorted(c["leads"], key=lambda r: events.KIND_RANK.get(r["kind"], 3))[:4]:
        art = article.original(lead_row)
        if best is None or len(art["text"]) > len(best[1]["text"]) + 200:
            best = (lead_row, art)
        if len(art["text"]) >= 800 and not art["paywall"]:
            break
    return best


def sync_archive(state):
    """Опубликованные посты (их пишет и Cloudflare-обработчик кнопок) — в архив историй на 35 дней."""
    archive = {a["id"]: a for a in state.setdefault("archive", [])}
    events = {e["id"]: e for e in state["events"]}
    for p in load_published():
        if p["id"] in archive:
            continue
        ev = events.get(p["id"], {})
        archive[p["id"]] = {"id": p["id"], "title": p.get("title", ""), "link": p["link"], "ts": p.get("ts", 0),
                            "title_de": ev.get("title_de", ""), "story_tag": ev.get("story_tag", ""),
                            "track": ev.get("track", False)}
    state["archive"] = sorted(archive.values(), key=lambda a: a.get("ts", 0))


def context(state):
    now = local_now()
    days = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
    published_ids = {a["id"] for a in state.get("archive", [])}
    recent = [{"id": e["id"], "title": e.get("title_ru") or e.get("title_de", ""), "title_de": e.get("title_de", ""),
               "status": e.get("status"), "published": False} for e in state["events"]
              if e.get("ts", 0) > time.time() - 48 * 3600 and e.get("status") in ("proposed", "duplicate")
              and e["id"] not in published_ids][-30:]
    # Опубликованное за месяц: всё за 3 дня и «отслеживаемые» истории старше.
    for a in state.get("archive", [])[::-1]:
        if a.get("ts", 0) > time.time() - 3 * 86400 or (a.get("track") and a.get("ts", 0) > time.time() - 30 * 86400):
            recent.append({"id": a["id"], "title": a["title"], "title_de": a.get("title_de", ""), "published": True,
                           "story_tag": a.get("story_tag", ""), "date": time.strftime("%Y-%m-%d", time.localtime(a["ts"]))})
        if len(recent) >= 60:
            break
    return {"today": now.date().isoformat(), "weekday": days[now.weekday()], "time": now.strftime("%H:%M"),
            "current_year": now.year, "possible_duplicates_all": recent}


# Рубрики, где новости из общин района идут в предложку, только если ИИ оценил их на 4 и выше.
ROUTINE = ("city", "district", "schools", "events", "sport")


def wide_area(r):
    """Новость о самом Байройте или обо всём районе, а не об одной общине."""
    return str(r.get("place") or "").strip().lower() in ("байройт", "bayreuth", "район байройт")


def has_text(art):
    """Есть ли у нас настоящий текст оригинала, а не только заголовок и анонс.
    Короткое объявление целиком (город, полиция) — это текст; обрезанная платная статья — нет."""
    text = art.get("text") or ""
    return len(text) >= 80 and not (art.get("paywall") and len(text) < 400)


def teaser(p, art):
    """Анонс: из ленты (RSS) или из описания самой страницы (у ссылок Google News ленточного анонса нет)."""
    return p.get("summary") or art.get("teaser") or ""


def ai_item(cid, c, p, art):
    others = []
    for r in c["leads"]:
        if r is not p:
            others.append((r.get("publisher") or r["source"]) + ": " + r["title"])
    published = art["published"] or sources.parse_when(p.get("published"))
    return {
        "id": cid, "source": p.get("publisher") or p["source"], "source_kind": p["kind"],
        "published": published.astimezone(TZ).isoformat() if published else "",
        "title_de": p["title"], "summary_de": teaser(p, art),
        "has_text": has_text(art),
        "text_de": art["text"][:2500], "also_reported_by": others[:5],
        "rule_importance": c["importance"], "place_hint": p.get("place", ""),
    }


def handle(tg, state, stats, c, p, art, r, model, dry):
    title_de = p["title"]
    published = art["published"] or sources.parse_when(p.get("published"))
    ev = {"id": short_id(art["url"] or p["url"]), "ts": time.time(), "tokens": sorted(c["tokens"]),
          "title_de": title_de, "urls": [x["url"] for x in c["leads"]][:6], "status": "skipped"}
    decision = r.get("decision")
    importance = r.get("importance") if r.get("importance") in events.RANK else "normal"
    # Гибель на путях — не «срочно» для читателей (сдержанность, как в Pressekodex).
    if importance == "urgent" and not config.URGENT.search(fold(title_de + " " + art["text"][:600])):
        importance = "major"
    # ИИ не может занизить важность, найденную правилами.
    if events.RANK[c["importance"]] < events.RANK[importance]:
        importance = c["importance"] if decision == "publish" else importance
    worth = r.get("newsworthiness") if isinstance(r.get("newsworthiness"), int) else 3
    if decision == "duplicate":
        target = next((e for e in state["events"] if e["id"] == r.get("duplicate_of")), None)
        if target is not None:
            target.setdefault("urls", []).extend(ev["urls"][:3])
        stats.stage("dup_ai")
        stats.skipped(title_de, "повтор")
        ev["status"] = "duplicate"
        state["events"].append(ev)
        return r.get("duplicate_of")
    reason = ""
    if decision != "publish":
        reason = r.get("skip_reason") or "не подходит"
    elif worth < 3 and importance == "normal":
        reason = "второстепенное"
    elif worth < 4 and importance == "normal" and r.get("category") in ROUTINE and not wide_area(r):
        # Обычные новости маленьких общин (визиты, бюджеты, концерты, любительский спорт) читатели
        # почти не берут; происшествия, дороги, транспорт и всё важное проходят как раньше.
        reason = "мелкая новость общины"
    elif published is not None:
        age = (dt.datetime.now(TZ) - published).total_seconds() / 3600
        limit = config.FRESH_HOURS.get(p["kind"], 48) * 1.5
        if age > limit:
            reason = f"устарело ({int(age // 24)} дн.)"
    valid_until = str(r.get("valid_until") or "")
    if not reason and valid_until[:10] and valid_until[:10] < local_now().date().isoformat():
        reason = "событие уже прошло"
    if not reason and (not r.get("title") or not r.get("paragraphs")):
        reason = "ИИ не дал текста"
    if reason:
        stats.stage("skip_editorial")
        stats.skipped(title_de, reason)
        ev["title_ru"] = r.get("title", "")
        state["events"].append(ev)
        return None
    item = {"title": str(r["title"])[:110], "paragraphs": [str(x) for x in r["paragraphs"]][:3],
            "category": r.get("category") if r.get("category") in post.EMOJI else "city",
            "importance": importance, "place": str(r.get("place") or "")[:60],
            "is_update": bool(r.get("is_update")), "story_tag": str(r.get("story_tag") or "")}
    source_text = " ".join([p["title"], teaser(p, art), art["text"]])
    update_link = ""
    if item["is_update"]:
        prev = next((x for x in state.get("archive", []) if x["id"] == r.get("duplicate_of")), None)
        if prev is None:
            # Прошлая новость не выходила в канал — для читателя это просто новость.
            item["is_update"] = False
        else:
            update_link = prev["link"]
            item["story_tag"] = prev.get("story_tag") or item["story_tag"]
            if not prev.get("story_tag") and item["story_tag"]:
                prev["story_tag"] = item["story_tag"]
            prev["track"] = True
    if not item["is_update"] and not r.get("track"):
        item["story_tag"] = ""
    lead_text = teaser(p, art)
    if not has_text(art) and len(lead_text) + len(art.get("text") or "") < 400:
        # Без текста оригинала второй абзац — почти всегда догадка ИИ.
        item["paragraphs"] = item["paragraphs"][:1]
    source_name = p.get("publisher") or p["source"]
    maps = post.map_url(r.get("address"), p.get("place") or "Bayreuth", source_text)
    text = post.compose(item, source_name, art["url"], published, update_link,
                        address=str(r.get("address") or ""), maps=maps)
    png = post.card(item)
    warnings = []
    if not has_text(art):
        warnings.append("Полный текст оригинала недоступен — пост написан только по заголовку"
                        + (" и анонсу" if lead_text else "") + ". Сверь с первоисточником перед публикацией.")
    odd = post.unverified_numbers(item, source_text, published)
    if odd:
        warnings.append("Цифр нет в оригинале: " + ", ".join(odd) + ".")
    if post.unsupported_death(item, source_text):
        warnings.append("В посте говорится о гибели, а в оригинале этого нет — проверь формулировку.")
    if r.get("_unchecked"):
        warnings.append("Корректор не проверил этот пост — сверь место, даты и цифры с первоисточником.")
    if r.get("_fixes"):
        warnings.append("Корректор исправил: " + "; ".join(r["_fixes"]))
    if dry:
        text = "🧪 ТЕСТ — не публиковать\n\n" + text
    msg = tg.draft(ev["id"], text, png, post.public_buttons(art["url"], maps), approve=not dry)
    if warnings or len(c["leads"]) > 1:
        lines = [("🔎 " if w.startswith("Корректор исправил") else "⚠️ ") + html.escape(w) for w in warnings]
        also = sorted({(x.get("publisher") or x["source"]) for x in c["leads"] if x is not p})
        if also:
            lines.append("Также пишут: " + html.escape(", ".join(also)))
        lines.append(f"<i>ИИ: {html.escape(model)}</i>")
        tg.note("\n".join(lines), reply_to=msg["message_id"])
    ev.update({"story_tag": item["story_tag"], "track": bool(r.get("track")) or item["is_update"],
               "update_of": r.get("duplicate_of") if item["is_update"] else ""})
    ev.update({"status": "proposed", "title_ru": item["title"], "importance": importance,
               "category": item["category"], "place": item["place"], "msg": msg["message_id"]})
    state["events"].append(ev)
    stats.stage("sent")
    stats.stage("sent_" + importance)
    for x in c["leads"]:
        stats.source_event(x["channel"], "sent")
    log(f"В предложку: [{importance}] {item['title']} — {art['host']}, текст {len(art['text'])} зн.")
    return ev["id"]


def raw_alert(tg, p, art):
    tg.note("🚨 <b>Важный сигнал</b> (ИИ сейчас недоступен, перевод будет позже)\n\n"
            f"{html.escape(p['title'])}\n<i>{html.escape(p.get('publisher') or p['source'])}</i>",
            buttons=[[{"text": "Оригинал", "url": art["url"] or p["url"]}]])


def to_queue(state, clusters):
    for c in clusters:
        row = {"leads": c["leads"], "importance": c["importance"], "tokens": sorted(c["tokens"]),
               "queued": c.get("queued", time.time()), "raw_sent": c.get("raw_sent", False)}
        state["queue"].append(row)


def restore_queue(state, stats):
    out = []
    for row in state.get("queue", []):
        if time.time() - row.get("queued", 0) > QUEUE_HOURS * 3600:
            stats.skipped(row["leads"][0]["title"], "ИИ недоступен 6 часов")
            continue
        out.append({"leads": row["leads"], "importance": row["importance"], "tokens": set(row["tokens"]),
                    "queued": row["queued"], "raw_sent": row.get("raw_sent", False), "maybe": []})
    state["queue"] = []
    return out


# ---------- предупреждения NINA/DWD ----------

def check_alerts(tg, state, resend=False):
    from bot import alerts_ru
    from bot.alerts import SEVERITY, group_alerts, region_text, scan_alerts, semantic_key, short_period
    from bot.cards import card_spec, render_card
    alerts, _complete = scan_alerts()
    memory = state["alerts"]
    now = time.time()
    memory["signatures"] = {k: v for k, v in memory.get("signatures", {}).items() if v > now - 30 * 86400}
    fresh = [a for a in alerts if a.get("kind") == "alert"
             and (resend or semantic_key(a) not in memory["signatures"]) and a["expires"].timestamp() > now]
    for group in group_alerts(fresh):
        text, title = alerts_ru.render(group, severity=SEVERITY, region_text=region_text, short_period=short_period)
        rank = min(SEVERITY[a["severity"]][1] for a in group)
        png = render_card(card_spec("alerts", "urgent" if rank <= 1 else "major" if rank == 2 else "normal",
                                    title, "Байройт и район · точная зона по ссылке", "", "Официальное предупреждение"))
        did = short_id(*sorted(semantic_key(a) for a in group))
        tg.draft(did, text, png, post.public_buttons(group[0]["url"]))
        for a in group:
            memory["signatures"][semantic_key(a)] = now
        log("Предупреждение в предложку: " + group[0]["headline"])


# ---------- утро и вечер ----------

def morning(tg, state, test=False):
    day = local_now().date().isoformat()
    if state["flags"].get("weather") == day and not test:
        return
    from bot.alerts import scan_alerts
    from bot.cards import render_card, weather_card
    from bot.weather import load_forecast, render_forecast
    now = dt.datetime.now(dt.timezone.utc)
    try:
        warnings = scan_alerts(now)
    except Exception:  # noqa: BLE001
        warnings = None
    text = render_forecast(load_forecast(local_now().date()), now, warnings)
    png = render_card(weather_card(text))
    if test:
        tg.draft("weather-test", text, png, post.public_buttons("https://open-meteo.com/"), approve=False)
        return
    tg.draft(short_id("weather", day), text, png, post.public_buttons("https://open-meteo.com/"))
    state["flags"]["weather"] = day
    log("Прогноз погоды в предложку")
    if local_now().weekday() == 4:
        safe(afisha, tg, state)


def afisha(tg, state, test=False):
    """Пятница утром: афиша на пятницу–воскресенье."""
    from bot import extras
    today = local_now().date()
    if not test and state["flags"].get("afisha") == today.isoformat():
        return
    start, end = extras.weekend(today)
    text, png = extras.afisha_post(extras.load_events(start, end), start, end)
    if text is None:
        log("Афиша: событий не найдено")
        return
    if test:
        tg.draft("afisha-test", "🧪 ТЕСТ — не публиковать\n\n" + text, png, [], approve=False)
        return
    tg.draft(short_id("afisha", today.isoformat()), text, png,
             post.public_buttons("https://www.bayreuth-tourismus.de/eventkalender/"))
    state["flags"]["afisha"] = today.isoformat()
    log("Афиша выходных в предложку")


def fuel(tg, state, test=False):
    """Вечером: самые дешёвые АЗС Байройта (нужен бесплатный ключ Tankerkönig)."""
    from bot import extras
    key = env("TANKERKOENIG_API_KEY")
    today = local_now().date().isoformat()
    if not key:
        if test:
            tg.note("🧪 Цены на топливо: нет ключа TANKERKOENIG_API_KEY в секретах GitHub.")
        return
    if not test and state["flags"].get("fuel") == today:
        return
    text, png = extras.fuel_post(extras.fuel_prices(key))
    if text is None:
        return
    if test:
        tg.draft("fuel-test", "🧪 ТЕСТ — не публиковать\n\n" + text, png, [], approve=False)
        return
    tg.draft(short_id("fuel", today), text, png, [])
    state["flags"]["fuel"] = today
    log("Цены на топливо в предложку")


GROUPS = {"police": "Происшествия", "fire": "Происшествия", "alerts": "Происшествия",
          "roads": "Транспорт", "transport": "Транспорт", "weather": "Погода"}
EMOJI_CAT = {"🚓": "police", "🚒": "fire", "🚧": "roads", "🚌": "transport", "🌦": "weather", "⚠": "alerts"}


def plural(n, one, few, many):
    n10, n100 = n % 10, n % 100
    return one if n10 == 1 and n100 != 11 else few if 2 <= n10 <= 4 and not 12 <= n100 <= 14 else many


def digest(state, day):
    """Пост «Итоги дня» из опубликованного: список ссылок и карточка с числами по темам."""
    from bot.cards import card_spec, render_card
    start = dt.datetime.combine(day, dt.time(0, 0), TZ).timestamp()
    published = [p for p in load_published() if p.get("ts", 0) >= start]
    if not published:
        return None, None, published
    cats = {e["id"]: e.get("category") for e in state["events"]}
    counts = {"Происшествия": 0, "Транспорт": 0, "Город": 0, "Погода": 0}
    lines = [f"🌇 <b>Итоги дня в Байройте — {day:%d.%m.%Y}</b>", ""]
    for p in published[:15]:
        raw = html.unescape(p["title"]).strip()
        clean_title = raw.replace("❗️", "").replace("🔄", "").replace("Обновление.", "").strip()
        emoji = clean_title[:1]
        cat = cats.get(p["id"]) or EMOJI_CAT.get(emoji) or ("weather" if "Погода" in raw else "city")
        counts[GROUPS.get(cat, "Город")] += 1
        if emoji in "🚧🚌🎭🚓🚒🔧🏛🎓🏥🏡🌦📰⚠" and " " in clean_title:
            emoji, text = clean_title.split(" ", 1)
        else:
            emoji, text = "•", clean_title
        lines.append(f'{emoji} <a href="{html.escape(p["link"], quote=True)}">{html.escape(text.strip()[:110])}</a>')
    lines += ["", "#Байройт24 #ИтогиДня"]
    n = len(published)
    spec = card_spec("digest_day", "normal", "Итоги дня", f"{day:%d.%m.%Y} · Байройт и район", "",
                     f"{n} {plural(n, 'новость', 'новости', 'новостей')} за день")
    spec["digest_counts"] = counts
    return "\n".join(lines)[:1020], render_card(spec), published


def evening(tg, state, test=False):
    day = local_now().date()
    key = day.isoformat()
    if not test and state["flags"].get("evening") == key:
        return
    text, png, published = digest(state, day)
    if test:
        if text is None:
            tg.note("🧪 Итоги дня: сегодня в канале ещё ничего не опубликовано.")
        else:
            tg.draft("digest-test", "🧪 ТЕСТ — не публиковать\n\n" + text, png, [], approve=False)
        return
    state["flags"]["evening"] = key
    if text is not None:
        tg.draft(short_id("digest", key), text, png, [])
    report(tg, state, published)


def report(tg, state, published):
    day = local_now().date().isoformat()
    s = state["stats"].get(day, {"sources": {}, "stages": {}, "skipped": [], "runs": 0})
    st = s["stages"]
    lines = [f"📊 <b>Отчёт редакции за {local_now():%d.%m}</b>",
             f"Запусков: {s['runs']} · новых сигналов: {st.get('signals_new', 0)} · событий: {st.get('clusters', 0)}",
             f"В предложку: {st.get('sent', 0)} (срочных {st.get('sent_urgent', 0)}, важных {st.get('sent_major', 0)})"
             f" · опубликовано: {len(published)}",
             f"Отсеяно: не наш район {st.get('skip_geo', 0)}, старое {st.get('skip_old', 0)}, "
             f"повторы {st.get('dup_rules', 0) + st.get('dup_ai', 0)}, редакцией {st.get('skip_editorial', 0)}"]
    if st.get("ai_unavailable"):
        lines.append(f"⚠️ ИИ был недоступен для {st['ai_unavailable']} событий (они ждали в очереди)")
    lines.append("\n<b>Источники</b> (найдено · новых · в предложку):")
    health = state.get("health", {})
    for name, row in sorted(s["sources"].items()):
        h = health.get(name, {})
        if row.get("errors") and row["errors"] >= row["runs"]:
            mark = "❌"
            extra = " — ошибка " + html.escape(row.get("last_error", ""))
        elif h.get("zero", 0) >= 3 and not name.startswith("Google"):
            mark, extra = "⚠️", " — пусто несколько запусков, проверить сайт"
        else:
            mark, extra = "✅", ""
        lines.append(f"{mark} {html.escape(name)}: {row['found']} · {row.get('new', 0)} · {row.get('sent', 0)}{extra}")
    if s["skipped"]:
        lines.append("\n<b>Не прошли отбор</b> (последние):")
        for x in s["skipped"][-12:]:
            lines.append(f"• {html.escape(x['title'][:80])} — <i>{html.escape(x['reason'])}</i>")
    tg.note("\n".join(lines))


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else env("RUN_MODE", "news")
    if mode not in ("news", "buttons", "morning", "evening", "test", "preview", "digest-test", "rubrics-test", "alerts-resend", "weather-test"):
        raise SystemExit("Неизвестный режим " + mode)
    main(mode)
