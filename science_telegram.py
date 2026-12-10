"""Bayreuth 24: Telegram delivery and editorial approval."""
import datetime as dt
import html
import json
import re
import time
from zoneinfo import ZoneInfo

from registration_dates import expired_registration

import requests
from bs4 import BeautifulSoup

from bayreuth_covers import cover_path
from bayreuth_cards import is_card, render_card
from science_sources import UA, env, log, public_url, remember, save_state, checkpoint_state


class TelegramRejected(RuntimeError):
    """Telegram explicitly rejected a request."""


class TelegramDeliveryUnknown(RuntimeError):
    """No authoritative rejection or success: never resend automatically."""


def telegram_result(response, method):
    try:
        body = response.json()
        if isinstance(body, dict) and body.get("ok") is True and "result" in body:
            return body["result"]
        if (isinstance(body, dict) and body.get("ok") is False
                and type(body.get("error_code")) is int
                and 400 <= body["error_code"] < 500
                and type(response.status_code) is int
                and 400 <= response.status_code < 500):
            known = ("chat not found", "not enough rights", "bot is not a member", "bot was kicked", "can't parse entities", "message is too long", "chat_write_forbidden")
            detail = next((msg for msg in known if msg in str(body.get("description", "")).lower()), "причина не классифицирована")
            raise TelegramRejected(f"{method}: HTTP {body['error_code']} ({detail})")
    except (ValueError, TypeError, KeyError):
        pass
    raise TelegramDeliveryUnknown(method + ": исход доставки неизвестен")


class MediaUnavailable(RuntimeError):
    """Photo could not be obtained before attempting to send it."""


def visible_length(text):
    return len(BeautifulSoup(text, "html.parser").get_text().encode("utf-16-le")) // 2


class Telegram:
    def __init__(self):
        self.token = env("TELEGRAM_BOT_TOKEN")

    def call(self, method, **payload):
        response = requests.post(
            f"https://api.telegram.org/bot{self.token}/{method}", json=payload, timeout=(6, 25))
        return telegram_result(response, method)

    def photo(self, chat, text, image, buttons=None):
        payload = None
        if is_card(image):
            try:
                payload = render_card(image)
            except Exception:
                log("Динамическая карточка недоступна — использую фирменную обложку")
            image = image.get("fallback", "")
        path = cover_path(image)
        if payload is not None:
            chunks, content_type = [payload], "image/png"
        elif path is not None:
            try:
                if not 3000 <= path.stat().st_size <= 9_000_000:
                    raise MediaUnavailable("Некорректный размер обложки")
                payload = path.read_bytes()
                if not payload.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise MediaUnavailable("Обложка не PNG")
            except OSError:
                raise MediaUnavailable("Файл обложки недоступен") from None
            chunks, content_type = [payload], "image/png"
        else:
            try:
                response = requests.get(image, headers={"User-Agent": UA}, timeout=(5, 15), stream=True)
                with response:
                    response.raise_for_status()
                    content_type = response.headers.get("Content-Type", "").split(";")[0].lower()
                    if content_type not in ("image/jpeg", "image/png", "image/webp"):
                        raise MediaUnavailable("Неподдерживаемый тип изображения")
                    chunks, size = [], 0
                    for chunk in response.iter_content(65536):
                        size += len(chunk)
                        if size > 9_000_000:
                            raise MediaUnavailable("Изображение слишком большое")
                        chunks.append(chunk)
                    if size < 3000:
                        raise MediaUnavailable("Изображение слишком маленькое")
            except requests.RequestException:
                raise MediaUnavailable("Не удалось загрузить изображение") from None
        data = {"chat_id": chat, "caption": text, "parse_mode": "HTML"}
        if buttons:
            data["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[content_type]
        response = requests.post(f"https://api.telegram.org/bot{self.token}/sendPhoto",
                                 data=data, files={"photo": ("image." + ext, b"".join(chunks), content_type)},
                                 timeout=(7, 45))
        return telegram_result(response, "sendPhoto")

    def send(self, chat, text, image="", buttons=None):
        length = visible_length(text)
        if length > 4096:
            raise ValueError("Пост превышает допустимую длину")
        dynamic = is_card(image)
        branded = dynamic or cover_path(image) is not None
        if branded or public_url(image):
            try:
                if length <= 1024:
                    return self.photo(chat, text, image, buttons)
                if branded and not dynamic:
                    # Preserve the full audited text and map links below the cover.
                    self.photo(chat, "", image)
            except (MediaUnavailable, TelegramRejected):
                log("Иллюстрация недоступна — отправляю чистый текст")
        extra = {"reply_markup": {"inline_keyboard": buttons}} if buttons else {}
        return self.call("sendMessage", chat_id=chat, text=text, parse_mode="HTML",
                         link_preview_options={"is_disabled": True}, **extra)

    def notify(self, message):
        admin = env("ADMIN_CHAT_ID")
        if admin:
            try:
                self.call("sendMessage", chat_id=admin, text=str(message)[:3500],
                          link_preview_options={"is_disabled": True})
            except Exception:
                log("Не удалось отправить служебное сообщение")


def public_buttons(text, source):
    """Use the verified article URL and only an unambiguous existing street link."""
    buttons = []
    if isinstance(source, str) and source.startswith("https://") and public_url(source):
        buttons.append({"text": "Первоисточник", "url": source})
    maps = list(dict.fromkeys(a["href"] for a in BeautifulSoup(text, "html.parser").select("a[href]")
                             if a["href"].startswith("https://www.google.com/maps/search/?")))
    # Prefer the unique verified address line over secondary detour links.
    address_maps = set()
    for part in text.split("\n\n"):
        parsed = BeautifulSoup(part, "html.parser")
        if parsed.get_text().strip().startswith("📍 "):
            address_maps.update(a["href"] for a in parsed.select("a[href]") if a["href"] in maps)
    if len(address_maps) == 1:
        buttons.append({"text": "На карте", "url": next(iter(address_maps))})
    elif len(maps) == 1:
        buttons.append({"text": "На карте", "url": maps[0]})
    return [buttons] if buttons else []


def approval_buttons(pid):
    return [[{"text": "✅ В канал", "callback_data": "pub:" + pid},
             {"text": "❌ Отклонить", "callback_data": "rej:" + pid}]]


def draft_expired(draft, now=None):
    now = time.time() if now is None else now
    created = draft.get("created", 0)
    if not isinstance(created, (int, float)) or not 0 < created <= now:
        return True
    if draft.get("delivery_uncertain"):
        return False  # Never discard an unresolved public delivery.
    if draft.get("topic") == "roads" and isinstance(draft.get("road_expires"), (int, float)):
        if draft["road_expires"] <= now:
            return True
    if draft.get("topic") == "alert":
        expires = draft.get("alert_expires")
        return not isinstance(expires, (int, float)) or expires <= now
    if draft.get("topic") == "weather":
        tz = ZoneInfo("Europe/Berlin")
        return dt.datetime.fromtimestamp(created, tz).date() != dt.datetime.fromtimestamp(now, tz).date()
    if draft.get("topic") in ("digest_night", "digest_day"):
        return now - created >= 12 * 3600
    return now - created >= 48 * 3600


def process_approvals(tg, state, admin, channel, shared=None, poll_timeout=0):
    from bayreuth_shared import telegram_link, previous_buttons, SharedUnavailable
    def sync(rid, status, link=""):
        if shared is None or not rid:
            return
        queue = state.setdefault("shared_updates", {})
        queue[rid] = {"status": status, "link": link}
        save_state(state)
        try:
            shared.mark(rid, status, link)
            queue.pop(rid, None)
            save_state(state)
        except SharedUnavailable as exc:
            log("Синхронизация публикации отложена: " + str(exc))
    if shared is not None:
        for rid, item in list(state.get("shared_updates", {}).items()):
            sync(rid, item["status"], item.get("link", ""))
    def shared_id(pid, draft):
        if draft.get("topic") in ("weather", "alert", "digest_night", "digest_day"):
            return ""
        return draft.get("shared_id", pid) if draft.get("edition") == "bayreuth24" else ""
    if not admin:
        return
    from approval_queue import ApprovalQueue
    queue = ApprovalQueue.active(tg)
    if queue:
        updates = queue.updates()
    else:
        updates = state.get("approval_inbox", [])
        if not updates:
            # After a long gap Telegram may assign a lower update_id. A stale
            # offset (including one inherited from the old bot) can discard it.
            age = time.time() - state.get("tg_offset_at", 0)
            offset = state["tg_offset"] if 0 <= age < 86400 else 0
            updates = tg.call("getUpdates", offset=offset, timeout=poll_timeout,
                              allowed_updates=["callback_query"])
            if updates:
                state["tg_offset"] = updates[-1]["update_id"] + 1
                state["tg_offset_at"] = time.time()
                # Persist only authorized decisions, never raw Telegram profiles.
                inbox = []
                for item in updates:
                    query = item.get("callback_query", {})
                    if str(query.get("from", {}).get("id")) != str(admin):
                        continue
                    message = query.get("message", {})
                    inbox.append({"callback_query": {
                        "from": {"id": admin}, "data": query.get("data", ""),
                        "id": query.get("id", ""), "message": {
                            "chat": {"id": message.get("chat", {}).get("id")},
                            "message_id": message.get("message_id")}}})
                state["approval_inbox"] = updates = inbox
                checkpoint_state(state)
    log(f"Одобрения: получено {len(updates)} ({'webhook' if queue else 'polling'})")
    for update in updates:
        q = update.get("callback_query", {})
        if (str(q.get("from", {}).get("id")) != str(admin) or
                str(q.get("message", {}).get("chat", {}).get("id")) != str(admin)):
            continue
        action, _, pid = str(q.get("data", "")).partition(":")
        draft = state["pending"].get(pid)
        label, note = "", "Этот черновик уже обработан"
        receipt = state.get("published_messages", {}).get(pid, {})
        if receipt.get("link"):
            label, note = "✅ Опубликовано", "Опубликовано"
        elif draft and (draft_expired(draft) or (action == "pub" and not draft.get("delivery_uncertain") and expired_registration(draft.get("text", "")))):
            state["pending"].pop(pid, None)
            remember(state, draft)
            save_state(state)
            sync(shared_id(pid, draft), "expired")
            label, note = "⌛ Устарело", "Черновик устарел — не опубликован"
        elif draft and draft.get("delivery_uncertain"):
            label = "⚠ Проверить канал"
            note = "Отправка уже была начата; проверьте канал, повтор заблокирован"
        elif draft and action == "pub":
            try:
                if draft.get("topic") == "alert":
                    from bayreuth_alerts import scan_alerts
                    alerts, complete = scan_alerts()
                    closed = {ref for a in alerts for ref in a.get("references", [])}
                    live = {a["key"] for a in alerts if a["id"] not in closed}
                    if not complete or not draft.get("alert_keys") or not set(draft["alert_keys"]) <= live:
                        raise TelegramRejected("Актуальность предупреждения не подтверждена")
                # A timeout may happen after Telegram accepted the message.
                # Never blindly retry an ambiguous delivery.
                draft["delivery_uncertain"] = True
                try:
                    checkpoint_state(state)
                except Exception:
                    draft.pop("delivery_uncertain", None)
                    raise
                links = previous_buttons(public_buttons(draft["text"], draft.get("link", "")), draft["text"])
                if draft.get("topic") in ("digest_night", "digest_day"):
                    # Digests must be a single image with caption, never text-only.
                    result = tg.photo(channel, draft["text"], draft["image"], links or None)
                else:
                    result = tg.send(channel, draft["text"], image=draft.get("image", ""), buttons=links or None)
                link = telegram_link(result)
                if not link:
                    raise RuntimeError("Telegram publication link missing")
                rid = shared_id(pid, draft)
                if rid:
                    state.setdefault("shared_updates", {})[rid] = {"status": "published", "link": link}
                state.setdefault("published_messages", {})[pid] = {"link": link, "message_id": result["message_id"]}
                state["pending"].pop(pid, None)
                remember(state, draft, published=True)
                checkpoint_state(state)
                sync(rid, "published", link)
                label, note = "✅ Опубликовано", "Опубликовано"
                log("Одобрение: публикация подтверждена " + link)
            except TelegramRejected as exc:
                draft.pop("delivery_uncertain", None)
                label, note = "↻ Повторить публикацию", "Telegram отклонил публикацию"
                log(f"Одобрение {pid}: {exc}")
            except Exception as exc:
                if not draft.get("delivery_uncertain"):
                    raise
                label = "⚠ Проверить канал"
                log(f"Одобрение {pid}: исход отправки неизвестен ({type(exc).__name__})")
                note = "Публикация не подтверждена; проверьте канал перед повтором"
        elif draft and action == "rej":
            state["pending"].pop(pid, None)
            remember(state, draft)
            save_state(state)
            sync(shared_id(pid, draft), "rejected")
            label, note = "❌ Отклонено", "Отклонено"
        try:
            tg.call("answerCallbackQuery", callback_query_id=q["id"], text=note)
        except Exception:
            pass
        try:
            msg = q.get("message", {})
            if label and msg.get("message_id"):
                published = state.get("published_messages", {}).get(pid, {})
                button = {"text": label, "callback_data": "done"}
                if published.get("link"):
                    button = {"text": label, "url": published["link"]}
                elif label == "↻ Повторить публикацию":
                    button["callback_data"] = "pub:" + pid
                tg.call("editMessageReplyMarkup", chat_id=msg["chat"]["id"],
                        message_id=msg["message_id"],
                        reply_markup={"inline_keyboard": [[button]]})
        except Exception:
            pass
    for pid, draft in list(state["pending"].items()):
        if draft_expired(draft):
            state["pending"].pop(pid, None)
            remember(state, draft)
            sync(shared_id(pid, draft), "expired")
    if not queue and state.pop("approval_inbox", None):
        checkpoint_state(state)
    if queue and updates:
        # Acknowledge only after the resulting state is durable. Replays are
        # safe because published/rejected drafts are gone or delivery is locked.
        checkpoint_state(state)
        queue.ack([u["update_id"] for u in updates])
        log("Одобрения: очередь подтверждена")
    else:
        save_state(state)
