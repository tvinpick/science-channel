#!/usr/bin/env python3
"""
Автоканал «🧠 Удивительные факты и наука».

Конвейер одного запуска (один запуск = один пост):
  RSS-ленты -> свежие и ещё не опубликованные материалы -> Gemini выбирает лучшие
  -> скачиваем полный текст статьи -> Gemini пишет пост ТОЛЬКО по этому тексту
  -> проверка фактов (код + отдельный запрос-«фактчекер») -> при замечаниях одна правка
  -> оформление HTML -> публикация в Telegram -> запись в state/posted.json.

Настройки берутся из переменных окружения (секреты GitHub Actions):
  GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHANNEL_ID   — обязательно
  ADMIN_CHAT_ID   — ваш личный chat id: тестовые черновики и сообщения об ошибках
  TARGET          — review (по умолчанию): пост приходит вам в личку с кнопками
                    «✅ В канал» / «❌ Отклонить»; channel — сразу в канал;
                    admin — тестовый черновик без кнопок и без записи в историю
  Запуск «python main.py approvals» только обрабатывает нажатия кнопок.
  GEMINI_MODEL    — модель или список через запятую (по умолчанию gemini-2.5-flash)
  SIGNATURE       — подпись в конце поста, например «🧠 @my_science_channel»
  MAX_AGE_HOURS   — насколько свежими должны быть материалы (по умолчанию 72)
"""
import calendar
import html
import json
import os
import re
import sys
import time
from pathlib import Path

import feedparser
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state" / "posted.json"
SOURCES_FILE = ROOT / "sources.txt"
UA = ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36")


def env(name, default=""):
    value = os.environ.get(name, "")
    return value.strip() if value and value.strip() else default


GEMINI_KEY = env("GEMINI_API_KEY")
TG_TOKEN = env("TELEGRAM_BOT_TOKEN")
CHANNEL = env("TELEGRAM_CHANNEL_ID")
ADMIN = env("ADMIN_CHAT_ID")
TARGET = env("TARGET", "review")
PER_SOURCE = 6  # не больше стольких свежих материалов с одного сайта
SIGNATURE = env("SIGNATURE")
MAX_AGE_H = int(env("MAX_AGE_HOURS", "72"))
_models = [m.strip() for m in env("GEMINI_MODEL", "gemini-3.5-flash-lite").split(",") if m.strip()]
MODELS = list(dict.fromkeys(_models + ["gemini-3.6-flash", "gemini-3.8-flash"]))

EMOJIS = "🧠 🔭 🪐 🌌 🧬 🦠 🐋 🐜 🦕 🌋 🌊 ⚛️ 🧪 🔬 🧮 🏺 🌱 🦴 ❄️ 🔥 ⚡ 🛰️ 🐦 🐙".split()
HASHTAGS = ("#космос #физика #биология #животные #человек #мозг #медицина #химия "
            "#земля #климат #океан #археология #палеонтология #технологии "
            "#математика #растения #история_науки").split()

LOG = []


def log(msg):
    print(msg, flush=True)
    LOG.append(msg)


def flush_summary():
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(f"- {line}" for line in LOG) + "\n")


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def norm_url(url):
    url = url.split("#")[0]
    url = re.sub(r"[?&](utm_[^=]+|cmpid|ref|src)=[^&]*", "", url)
    return url.rstrip("/?&").lower()


def words(text):
    return set(w for w in re.findall(r"[a-zа-яё0-9]{4,}", text.lower()))


def similar(a, b):
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) > 0.5


# ---------- состояние ----------

def load_state():
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    else:
        data = {}
    data.setdefault("urls", [])
    data.setdefault("titles", [])
    data.setdefault("topics", [])
    data.setdefault("sources", [])
    data.setdefault("pending", {})
    data.setdefault("tg_offset", 0)
    return data


def save_state(state):
    state["urls"] = state["urls"][-3000:]
    state["titles"] = state["titles"][-300:]
    state["topics"] = state["topics"][-40:]
    state["sources"] = state["sources"][-20:]
    week_ago = time.time() - 7 * 86400
    state["pending"] = {k: v for k, v in state["pending"].items() if v.get("created", 0) > week_ago}
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------- источники ----------

def load_sources():
    sources = []
    for line in SOURCES_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 2 and parts[1].startswith("http"):
            sources.append({"name": parts[0], "url": parts[1]})
    return sources


def collect(sources, state):
    now = time.time()
    seen = set(state["urls"])
    items = []
    for src in sources:
        try:
            r = requests.get(src["url"], headers={"User-Agent": UA}, timeout=20)
            r.raise_for_status()
            feed = feedparser.parse(r.content)
        except Exception as e:  # лента недоступна — просто пропускаем
            log(f"⚠️ {src['name']}: лента не ответила ({str(e)[:80]})")
            continue
        fresh = 0
        for e in feed.entries[:40]:
            if fresh >= PER_SOURCE:
                break
            link, title = e.get("link", ""), clean(e.get("title", ""))
            if not link or not title or norm_url(link) in seen:
                continue
            ts = e.get("published_parsed") or e.get("updated_parsed")
            if ts and now - calendar.timegm(ts) > MAX_AGE_H * 3600:
                continue
            summary = clean(BeautifulSoup(e.get("summary", ""), "html.parser").get_text(" "))
            # полный текст, если лента его отдаёт (content:encoded) — запасной вариант,
            # когда сайт не пускает бота к самой статье
            full = ""
            for c in e.get("content", []) or []:
                t = clean(BeautifulSoup(c.get("value", ""), "html.parser").get_text(" "))
                if len(t) > len(full):
                    full = t
            items.append({"source": src["name"], "link": link, "title": title,
                          "summary": summary[:400],
                          "feed_text": (full if len(full) > len(summary) else summary)[:15000],
                          "image": feed_image(e)})
            fresh += 1
        log(f"✓ {src['name']}: свежих {fresh}")
    recent = state["titles"][-80:]
    items = [i for i in items if not any(similar(i["title"], t) for t in recent)]
    # убираем дубли одной новости из разных лент
    unique = []
    for i in items:
        if not any(similar(i["title"], u["title"]) for u in unique):
            unique.append(i)
    # перемешиваем по очереди: 1-й с каждого сайта, потом 2-й и т.д. —
    # чтобы в списке для редактора были все источники, а не только первые ленты
    by_src = {}
    for i in unique:
        by_src.setdefault(i["source"], []).append(i)
    mixed = []
    while any(by_src.values()):
        for lst in by_src.values():
            if lst:
                mixed.append(lst.pop(0))
    return mixed


DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def download(url):
    """Скачивает страницу. При 403/429 повторяет с другим «браузером»."""
    last = None
    for ua in (DESKTOP_UA, UA):
        headers = {"User-Agent": ua,
                   "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                   "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
                   "Referer": "https://www.google.com/",
                   "Upgrade-Insecure-Requests": "1"}
        try:
            r = requests.get(url, headers=headers, timeout=25)
            r.raise_for_status()
            return r.text
        except requests.HTTPError as e:
            last = e
            if e.response is None or e.response.status_code not in (403, 429):
                raise
            time.sleep(2)
    raise last


def json_ld_body(soup):
    """Многие сайты кладут полный текст статьи в JSON-LD (articleBody)."""
    best = ""
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except Exception:
            continue
        stack = [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
            elif isinstance(d, dict):
                body = d.get("articleBody")
                if isinstance(body, str) and len(body) > len(best):
                    best = body
                stack.extend(v for v in d.values() if isinstance(v, (dict, list)))
    return clean(BeautifulSoup(best, "html.parser").get_text(" ")) if best else ""


def extract_text(page):
    candidates = []
    try:  # trafilatura лучше всех вытаскивает основной текст
        import trafilatura
        t = trafilatura.extract(page, include_comments=False, include_tables=False)
        if t:
            candidates.append(t)
    except Exception:
        pass
    soup = BeautifulSoup(page, "html.parser")
    candidates.append(json_ld_body(soup))
    for tag in soup(["script", "style", "nav", "header", "footer", "aside",
                     "form", "noscript", "figure", "button"]):
        tag.decompose()
    articles = sorted(soup.find_all("article"), key=lambda a: len(a.get_text()), reverse=True)
    roots = [soup.find(id="article-body"), soup.find(itemprop="articleBody"),
             soup.find(class_=re.compile(r"article[-_]?(body|content|text)", re.I)),
             articles[0] if articles else None, soup.find("main"), soup.body]
    for root in filter(None, roots):
        paras = [clean(p.get_text(" ")) for p in root.find_all(["p", "h2", "h3", "li"])]
        paras = [p for p in paras if len(p) > 40]
        candidates.append("\n".join(dict.fromkeys(paras)))
    # первый достаточно полный вариант по приоритету (точнее), иначе самый длинный
    for c in candidates:
        if len(c) >= 1200:
            return c[:15000]
    return max(candidates, key=len)[:15000]


def feed_image(e):
    """Картинка из RSS: media:content, media:thumbnail или вложение-картинка."""
    for key in ("media_content", "media_thumbnail"):
        for m in e.get(key, []) or []:
            if m.get("url") and m.get("medium", "image") == "image":
                return m["url"]
    for l in e.get("links", []) or []:
        if l.get("rel") == "enclosure" and str(l.get("type", "")).startswith("image"):
            return l.get("href", "")
    return ""


def page_image(page):
    soup = BeautifulSoup(page, "html.parser")
    for attrs in ({"property": "og:image"}, {"name": "og:image"},
                  {"name": "twitter:image"}, {"property": "twitter:image"}):
        tag = soup.find("meta", attrs=attrs)
        if tag and str(tag.get("content", "")).startswith("http"):
            return tag["content"]
    return ""


def fetch_article(url):
    """Возвращает (текст статьи, ссылка на главную картинку)."""
    page = download(url)
    return extract_text(page), page_image(page)


# ---------- Gemini ----------

def gemini(prompt, temperature=0.4):
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature,
                                 "responseMimeType": "application/json"}}
    last = ""
    deadline = time.time() + 360  # не больше 6 минут на всё
    for model in MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            if time.time() > deadline:
                raise RuntimeError(f"Gemini: вышло время. Последняя ошибка: {last}")
            t0 = time.time()
            try:
                r = requests.post(url, json=body, timeout=(10, 60),
                                  headers={"x-goog-api-key": GEMINI_KEY})
            except requests.RequestException as e:
                last = f"{model}: {type(e).__name__}"
                log(f"⚠️ {last} ({time.time() - t0:.0f} с)")
                continue
            if r.status_code == 200:
                try:
                    parts = r.json()["candidates"][0]["content"]["parts"]
                    text = "".join(p.get("text", "") for p in parts)
                    text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
                    log(f"✓ {model} ответил за {time.time() - t0:.0f} с")
                    return json.loads(text)
                except Exception as e:
                    last = f"{model}: непонятный ответ ({e})"
                    log(f"⚠️ {last}")
                    continue
            last = f"{model}: HTTP {r.status_code} {r.text[:200]}"
            log(f"⚠️ {last}")
            if r.status_code in (429, 500, 502, 503):
                time.sleep(10)
                continue
            break  # 400/403/404 — следующая модель
    raise RuntimeError(f"Gemini недоступен: {last}")


RANK_PROMPT = """Ты главный редактор Telegram-канала «🧠 Удивительные факты и наука».
Аудитория — любознательные неспециалисты. Из списка материалов выбери до 5 лучших для поста.

Критерии:
1. Вызывает реакцию «ого, не знал!»: неожиданное открытие, измерение, наблюдение, рекорд, загадка.
2. Это наука: исследование, наблюдение, находка. НЕ политика, бизнес, финансирование,
   кадровые новости, анонсы конференций, некрологи, реклама продуктов.
3. НЕ медицинские советы, «чудо-средства», диеты, БАДы.
4. Разнообразие: недавно в канале были темы {recent}. Не повторяй одну тему подряд.
5. Разнообразие источников: последние посты были из {recent_sources}. При сравнимом
   интересе выбирай материал с ДРУГОГО сайта. В списке лучших — разные источники.
6. НЕ бери новости, которые уже были в канале, даже если они на другом языке или с другого
   сайта. Уже были: {recent_titles}

Материалы:
{items}

Верни JSON: {{"picks": [{{"id": <номер>, "why": "<коротко>"}}]}} — лучшие первыми."""

WRITE_PROMPT = """Ты автор Telegram-канала «🧠 Удивительные факты и наука». Напиши пост на русском
по ИСТОЧНИКУ ниже.

Жёсткие правила:
- Используй ТОЛЬКО факты из ИСТОЧНИКА. Ничего не добавляй из своих знаний.
- Числа, единицы, даты, имена и названия — ровно как в источнике. Единицы не пересчитывай.
- Гипотезу не выдавай за доказанный факт: «учёные предполагают», «по данным одного исследования».
- Если исследование на животных или клетках — так и скажи.
- Без кликбейта, без «учёные в шоке», без восклицательных знаков подряд.
- Объём всего поста 300–450 знаков, не больше. Простые слова, короткие предложения, без воды.
- Названия университетов, городов и стран склоняй по-русски: «Тюбингенского университета», а не «Университета Тюбинген».
- Вывод с 💡 не должен повторять заголовок: дай новую мысль, контекст или «почему это важно».
- Не используй слова «уникальный», «невероятный», «сенсационный».
ИСТОЧНИК ({source}, заголовок: «{title}»):
\"\"\"
{text}
\"\"\"
{fix}
Верни JSON:
{{
 "emoji": "<одно из: {emojis}>",
 "title": "<заголовок до 70 знаков, интригующий, но честный>",
 "hook": "<одна фраза-крючок>",
 "body": "<1–2 коротких абзаца, разделённых пустой строкой>",
 "wow": "<один короткий вывод в одну фразу: почему это удивительно; можно пустую строку>",
 "hashtags": ["1–3 тега только из списка: {tags}"],
 "claims": [{{"claim": "<каждое фактическое утверждение поста>",
             "evidence": "<дословная короткая цитата из ИСТОЧНИКА на его языке>"}}]
}}"""

CHECK_PROMPT = """Ты строгий фактчекер научного Telegram-канала. Сверь ПОСТ с ИСТОЧНИКОМ.

Проверь каждое утверждение поста: числа, единицы, даты, имена, названия, причинно-следственные
связи, сравнения и превосходные степени («впервые», «самый»). Отметь как проблему:
- утверждение, которого нет в источнике (даже если оно верное в целом);
- искажение чисел, единиц, перевода;
- преувеличение (в источнике «может», «предполагают», а в посте «доказали»);
- умолчание о том, что исследование на животных/клетках или что это предварительные данные.
Верни "reject", если сам источник — не научный материал (реклама, политика, мнение).

ИСТОЧНИК:
\"\"\"
{text}
\"\"\"

ПОСТ:
\"\"\"
{post}
\"\"\"

Верни JSON: {{"verdict": "pass" | "fix" | "reject",
             "issues": [{{"text": "<фрагмент поста>", "problem": "<что не так>"}}]}}"""


# ---------- проверка фактов кодом ----------

def norm_numbers(text):
    text = text.replace(" ", " ").replace(" ", " ")
    text = re.sub(r"(?<=\d)[ ](?=\d{3}\b)", "", text)          # 12 500 -> 12500
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)            # 12,500 -> 12500
    found = re.findall(r"\d+(?:[.,]\d+)?", text)
    return {n.replace(",", ".") for n in found}


def code_checks(post, source_text):
    issues = []
    src_nums = norm_numbers(source_text)
    for n in norm_numbers(" ".join([post["title"], post["hook"], post["body"], post.get("wow", "")])):
        if ("." in n or float(n) >= 10) and n not in src_nums:
            issues.append({"text": n, "problem": "этого числа нет в источнике"})
    src_words = words(source_text)
    for c in post.get("claims", []):
        ev = words(c.get("evidence", ""))
        if ev and len(ev & src_words) / len(ev) < 0.7:
            issues.append({"text": c.get("claim", ""),
                           "problem": "приведённой цитаты нет в источнике"})
    return issues


# ---------- оформление и Telegram ----------

def render(post, item):
    esc = html.escape
    body = "\n\n".join(esc(p.strip()) for p in post["body"].split("\n\n") if p.strip())
    emoji = post.get("emoji") if post.get("emoji") in EMOJIS else "🧠"
    parts = [f"{emoji} <b><i>{esc(post['title'].strip())}</i></b>", esc(post["hook"].strip()), body]
    if post.get("wow", "").strip():
        parts.append(f"💡 <b><i>{esc(post['wow'].strip())}</i></b>")
    parts.append(f'🔗 Источник: <a href="{esc(item["link"], quote=True)}">{esc(item["source"])}</a>')
    tags = [t for t in post.get("hashtags", []) if t in HASHTAGS][:3]
    if tags:
        parts.append(" ".join(tags))
    if SIGNATURE:
        parts.append(esc(SIGNATURE))
    return "\n\n".join(parts)


def tg(method, **payload):
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", json=payload, timeout=30)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data.get('description')}")
    return data["result"]


def send_photo(chat_id, text, image, buttons=None):
    """Пост картинкой с подписью. Картинку качаем сами — так надёжнее, чем по ссылке."""
    r = requests.get(image, headers={"User-Agent": DESKTOP_UA, "Referer": "https://www.google.com/"},
                     timeout=25)
    r.raise_for_status()
    ctype = r.headers.get("Content-Type", "")
    if not ctype.startswith("image") or not 5_000 < len(r.content) < 9_500_000:
        raise ValueError(f"не картинка ({ctype}, {len(r.content)} байт)")
    data = {"chat_id": chat_id, "caption": text, "parse_mode": "HTML"}
    if buttons:
        data["reply_markup"] = json.dumps({"inline_keyboard": buttons})
    ext = "png" if "png" in ctype else "jpg"
    resp = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto", data=data,
                         files={"photo": (f"image.{ext}", r.content, ctype)}, timeout=60).json()
    if not resp.get("ok"):
        raise RuntimeError(f"Telegram sendPhoto: {resp.get('description')}")
    return resp["result"]


def send_post(chat_id, text, link, buttons=None, image=""):
    # подпись к фото в Telegram — максимум 1024 видимых знака
    visible = len(BeautifulSoup(text, "html.parser").get_text())
    if image and visible <= 1024:
        try:
            return send_photo(chat_id, text, image, buttons)
        except Exception as e:
            log(f"⚠️ картинка не отправилась ({str(e)[:100]}), шлю текстом со ссылкой")
    extra = {"reply_markup": {"inline_keyboard": buttons}} if buttons else {}
    return tg("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
              link_preview_options={"url": link, "prefer_large_media": True,
                                    "show_above_text": True}, **extra)


def remember_published(state, d):
    state["titles"].append(d["title"])
    state["topics"].append(d["topic"])
    state["sources"].append(d["source"])


# ---------- модерация: черновик в личку с кнопками ----------

def process_approvals(state):
    """Забирает нажатия кнопок «✅ В канал» / «❌ Отклонить» и выполняет их."""
    if not ADMIN:
        return
    try:
        updates = tg("getUpdates", offset=state["tg_offset"], timeout=0,
                     allowed_updates=["callback_query"])
    except Exception as e:
        log(f"⚠️ не смог получить нажатия кнопок: {e}")
        return
    for u in updates:
        state["tg_offset"] = u["update_id"] + 1
        q = u.get("callback_query")
        if not q or str(q.get("from", {}).get("id")) != str(ADMIN):
            continue
        action, _, pid = (q.get("data") or "").partition(":")
        d = state["pending"].get(pid)
        note, label = "", ""
        if not d:
            note = "Этот черновик уже обработан или устарел"
        elif action == "pub":
            try:
                send_post(CHANNEL, d["text"], d["link"], image=d.get("image", ""))
                remember_published(state, d)
                state["pending"].pop(pid)
                note, label = "Опубликовано", "✅ Опубликовано в канале"
                log(f"✓ ОПУБЛИКОВАНО после одобрения: {d['title'][:70]}")
            except Exception as e:
                note = f"Ошибка публикации: {str(e)[:150]}"
                log(f"✗ {note}")
        elif action == "rej":
            state["pending"].pop(pid)
            note, label = "Отклонено", "❌ Отклонено"
            log(f"✓ отклонён черновик: {d['title'][:70]}")
        try:
            tg("answerCallbackQuery", callback_query_id=q["id"], text=note)
        except Exception:
            pass  # если нажали давно, Telegram уже не принимает ответ — не страшно
        if label:
            msg = q.get("message") or {}
            try:
                tg("editMessageReplyMarkup", chat_id=msg["chat"]["id"],
                   message_id=msg["message_id"],
                   reply_markup={"inline_keyboard": [[{"text": label, "callback_data": "done"}]]})
            except Exception:
                pass


def notify_admin(text):
    if ADMIN:
        try:
            tg("sendMessage", chat_id=ADMIN, text=text[:4000])
        except Exception as e:
            log(f"⚠️ не смог написать админу: {e}")


# ---------- основной сценарий ----------

def make_post(item, text, state):
    fix = ""
    for attempt in range(2):
        post = gemini(WRITE_PROMPT.format(source=item["source"], title=item["title"], text=text,
                                          fix=fix, emojis=" ".join(EMOJIS),
                                          tags=" ".join(HASHTAGS)), temperature=0.6)
        for key in ("title", "hook", "body"):
            if not isinstance(post.get(key), str) or not post[key].strip():
                raise ValueError(f"в ответе модели нет поля {key}")
        plain = "\n".join([post["title"], post["hook"], post["body"], post.get("wow", "")])
        issues = code_checks(post, text)
        check = gemini(CHECK_PROMPT.format(text=text, post=plain), temperature=0)
        verdict = check.get("verdict", "fix")
        issues += check.get("issues", []) if verdict != "pass" else []
        if verdict == "reject":
            log(f"✗ фактчекер отклонил: {item['title'][:70]}")
            return None
        if not issues:
            log(f"✓ проверка фактов пройдена (попытка {attempt + 1})")
            return post
        log(f"… замечания фактчекера ({len(issues)}), переписываю")
        fix = ("\nПРЕДЫДУЩИЙ ВАРИАНТ ОТКЛОНЁН фактчекером. Исправь всё это, а спорное просто убери:\n"
               + "\n".join(f"- «{i.get('text', '')}»: {i.get('problem', '')}" for i in issues) + "\n")
    log(f"✗ не удалось исправить замечания: {item['title'][:70]}")
    return None


def main():
    missing = [n for n, v in [("GEMINI_API_KEY", GEMINI_KEY), ("TELEGRAM_BOT_TOKEN", TG_TOKEN),
                              ("TELEGRAM_CHANNEL_ID", CHANNEL)] if not v]
    if missing:
        log(f"Не заданы секреты: {', '.join(missing)}")
        return 2
    if TARGET in ("admin", "review") and not ADMIN:
        log("Для черновиков в личку задайте секрет ADMIN_CHAT_ID")
        return 2

    state = load_state()
    process_approvals(state)
    save_state(state)
    if len(sys.argv) > 1 and sys.argv[1] == "approvals":
        return 0
    items = collect(load_sources(), state)
    log(f"Кандидатов после фильтров: {len(items)}")
    if not items:
        notify_admin("🧠 Автоканал: нет свежих материалов, пост пропущен.")
        return 1

    items = items[:60]
    listing = "\n".join(f"{n}. [{i['source']}] {i['title']} — {i['summary'][:200]}"
                        for n, i in enumerate(items))
    recent = ", ".join(state["topics"][-8:]) or "пока нет"
    recent_src = state["sources"][-4:]
    picks = gemini(RANK_PROMPT.format(items=listing, recent=recent,
                                      recent_sources=", ".join(recent_src) or "пока нет",
                                      recent_titles="; ".join(state["titles"][-30:]) or "пока нет"),
                   temperature=0.2).get("picks", [])
    order = [p["id"] for p in picks if isinstance(p.get("id"), int) and 0 <= p["id"] < len(items)]
    # сайты двух последних постов — в конец очереди, чтобы источники чередовались
    last2 = set(recent_src[-2:])
    order = [i for i in order if items[i]["source"] not in last2] + \
            [i for i in order if items[i]["source"] in last2]
    log(f"Редактор выбрал: {order}")

    for idx in order + [i for i in range(len(items)) if i not in order][:5]:
        item = items[idx]
        log(f"→ пробую: {item['title'][:90]} ({item['source']})")
        if TARGET != "admin":
            state["urls"].append(norm_url(item["link"]))  # больше не предлагать этот материал
        try:
            text, image = fetch_article(item["link"])
        except Exception as e:
            log(f"✗ статья не скачалась: {str(e)[:100]}")
            text, image = "", ""
        image = image or item.get("image", "")
        if len(text) < 1200:
            feed_text = item.get("feed_text") or item["summary"]
            if len(feed_text) > len(text) and len(feed_text) >= 250:
                text = feed_text
                log(f"… сайт не отдал статью, беру текст из RSS-ленты ({len(text)} знаков)")
            elif len(text) < 250:
                log(f"✗ мало текста ({len(text)} знаков) — сайт не пустил бота")
                continue
        try:
            post = make_post(item, text, state)
        except Exception as e:
            log(f"✗ ошибка генерации: {str(e)[:200]}")
            continue
        if not post:
            continue
        message = render(post, item)
        if len(message) > 3800:
            log("✗ пост слишком длинный")
            continue
        if TARGET == "admin":
            send_post(ADMIN, "🧪 ЧЕРНОВИК (в канал не ушёл)\n\n" + message, item["link"], image=image)
            log("✓ черновик отправлен вам в личку")
            return 0
        d = {"text": message, "link": item["link"], "title": item["title"], "image": image,
             "source": item["source"], "created": time.time(),
             "topic": (post.get("hashtags") or [post["title"][:30]])[0]}
        if TARGET == "review":
            pid = str(int(time.time()))
            state["pending"][pid] = d
            buttons = [[{"text": "✅ В канал", "callback_data": f"pub:{pid}"},
                        {"text": "❌ Отклонить", "callback_data": f"rej:{pid}"}]]
            send_post(ADMIN, message, item["link"], buttons, image=image)
            # чтобы следующий черновик не был про то же самое
            state["titles"].append(item["title"])
            save_state(state)
            log("✓ черновик с кнопками отправлен вам в личку")
            return 0
        send_post(CHANNEL, message, item["link"], image=image)
        remember_published(state, d)
        save_state(state)
        log(f"✓ ОПУБЛИКОВАНО: {post['title']}")
        return 0

    save_state(state)
    notify_admin("🧠 Автоканал: ни один материал не прошёл проверку, пост пропущен.\n\n"
                 + "\n".join(LOG[-12:]))
    return 1


if __name__ == "__main__":
    try:
        code = main()
    except Exception as e:
        log(f"💥 сбой: {e}")
        notify_admin(f"🧠 Автоканал: сбой запуска — {e}")
        code = 1
    flush_summary()
    sys.exit(code)
  
