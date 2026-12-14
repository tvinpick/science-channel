"""Telegram: предложка в личку, кнопки одобрения, публикация копией черновика."""
import json
import pathlib
import time

import requests

from bot.util import env, log

PUBLISHED = pathlib.Path(__file__).resolve().parent.parent / "state" / "published.json"


class Telegram:
    def __init__(self):
        self.token = env("TELEGRAM_BOT_TOKEN")
        self.admin = env("ADMIN_CHAT_ID")
        self.channel = env("TELEGRAM_CHANNEL_ID", "@Bayreuth24")

    def call(self, method, files=None, http_timeout=30, **payload):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        for attempt in range(3):
            try:
                if files:
                    data = {k: (json.dumps(v) if isinstance(v, (dict, list)) else str(v)) for k, v in payload.items()}
                    r = requests.post(url, data=data, files=files, timeout=(6, http_timeout))
                else:
                    r = requests.post(url, json=payload, timeout=(6, http_timeout))
            except requests.RequestException:
                if attempt == 2:
                    raise
                time.sleep(3)
                continue
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if body.get("ok"):
                return body["result"]
            if r.status_code == 429:
                time.sleep(min(30, int(body.get("parameters", {}).get("retry_after", 5))) + 1)
                continue
            if r.status_code >= 500 and attempt < 2:
                time.sleep(3)
                continue
            raise RuntimeError(f"Telegram {method}: {r.status_code} {body.get('description', '')[:150]}")
        raise RuntimeError(f"Telegram {method}: нет ответа")

    def draft(self, draft_id, text, png, buttons, approve=True):
        # Те же кнопки собирает Cloudflare-обработчик (worker.js, draftRows) после «↩️ Назад».
        rows = [[{"text": "✅ В канал", "callback_data": "pub:" + draft_id},
                 {"text": "❌ Отклонить", "callback_data": "rej:" + draft_id}],
                [{"text": "🕒 Выбрать время", "callback_data": "when:" + draft_id}]] if approve else []
        markup = {"inline_keyboard": rows + list(buttons)}
        return self.call("sendPhoto", files={"photo": ("card.png", png, "image/png")}, chat_id=self.admin,
                         caption=text, parse_mode="HTML", reply_markup=markup)

    def note(self, text, reply_to=None, buttons=None):
        payload = {"chat_id": self.admin, "text": text[:4000], "parse_mode": "HTML",
                   "link_preview_options": {"is_disabled": True}}
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        return self.call("sendMessage", **payload)

    def webhook_active(self):
        try:
            return bool(self.call("getWebhookInfo").get("url"))
        except Exception:  # noqa: BLE001
            return False

    def process_buttons(self):
        """Резервный путь, пока не включён мгновенный обработчик кнопок (Cloudflare)."""
        if self.webhook_active():
            return 0
        offset = self._offset()
        done = 0
        updates = self.call("getUpdates", offset=offset, timeout=0, allowed_updates=["callback_query"])
        for upd in updates:
            offset = max(offset, upd["update_id"] + 1)
            q = upd.get("callback_query")
            if q:
                try:
                    done += self.handle(q)
                except Exception as exc:  # noqa: BLE001
                    log("Кнопка не обработана: " + str(exc)[:150])
        self._offset(offset)
        return done

    def handle(self, q):
        data, msg = q.get("data", ""), q.get("message") or {}
        if str(q.get("from", {}).get("id")) != str(self.admin) or ":" not in data or not msg:
            self.call("answerCallbackQuery", callback_query_id=q["id"], text="Нет доступа")
            return 0
        action, did = data.split(":", 1)
        published = load_published()
        known = next((p for p in published if p["id"] == did), None)
        if action == "pub":
            if known:
                self.call("answerCallbackQuery", callback_query_id=q["id"], text="Уже в канале")
                return 0
            public = [row for row in msg.get("reply_markup", {}).get("inline_keyboard", [])
                      if all("url" in b for b in row)]
            res = self.call("copyMessage", chat_id=self.channel, from_chat_id=msg["chat"]["id"],
                            message_id=msg["message_id"], reply_markup={"inline_keyboard": public})
            link = f"https://t.me/{self.channel.lstrip('@')}/{res['message_id']}"
            title = (msg.get("caption") or msg.get("text") or "").split("\n", 1)[0][:150]
            published.append({"id": did, "title": title, "link": link, "ts": time.time()})
            save_published(published)
            self.call("editMessageReplyMarkup", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
                      reply_markup={"inline_keyboard": [[{"text": "✅ Опубликовано — открыть", "url": link}], *public]})
            self.call("answerCallbackQuery", callback_query_id=q["id"], text="Опубликовано")
            log("Опубликовано: " + link)
            return 1
        if action == "rej":
            public = [row for row in msg.get("reply_markup", {}).get("inline_keyboard", [])
                      if all("url" in b for b in row)]
            self.call("editMessageReplyMarkup", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
                      reply_markup={"inline_keyboard": [[{"text": "❌ Отклонено · всё же в канал", "callback_data": "pub:" + did}], *public]})
            self.call("answerCallbackQuery", callback_query_id=q["id"], text="Отклонено")
            return 1
        if action in ("when", "at", "in", "unat", "own", "back"):
            # Время публикации держит Cloudflare-обработчик: у GitHub нет таймера по минутам.
            self.call("answerCallbackQuery", callback_query_id=q["id"], show_alert=True,
                      text="Выбор времени работает, когда включены мгновенные кнопки (Cloudflare).")
            return 0
        self.call("answerCallbackQuery", callback_query_id=q["id"])
        return 0

    def _offset(self, value=None):
        path = PUBLISHED.with_name("tg_offset.txt")
        if value is None:
            return int(path.read_text()) if path.exists() else 0
        path.write_text(str(value))


def load_published():
    if PUBLISHED.exists():
        try:
            return json.loads(PUBLISHED.read_text(encoding="utf-8"))
        except ValueError:
            return []
    return []


def save_published(rows):
    cut = time.time() - 10 * 86400
    rows = [r for r in rows if r.get("ts", 0) > cut][-300:]
    PUBLISHED.parent.mkdir(exist_ok=True)
    PUBLISHED.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
