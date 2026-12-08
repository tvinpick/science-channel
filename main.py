#!/usr/bin/env python3
"""Bayreuth 24, reusing existing Telegram credentials and workflows."""
import subprocess
import sys
import time

from bayreuth_news import list_candidates, choose, get_article, prepare_local, render_local, priority_rank
from bayreuth_covers import cover_for
from bayreuth_cards import news_card, card_spec, render_card
from bayreuth_alerts import check_alerts
from bayreuth_weather import send_forecast
from science_editor import Gemini, GeminiUnavailable
from bayreuth_shared import SharedHistory, SharedUnavailable, scan_state, decorate_update, previous_buttons
from science_sources import (ROOT, draft_id, env, known_urls, load_state, log,
                             remember, save_state, summarize_run, article_fingerprint, known_fingerprints,
                             enable_state_checkpoints, checkpoint_state)
from science_telegram import Telegram, approval_buttons, process_approvals, public_buttons


def migrate_pending(state):
    # Old science approval buttons must not publish science news into Bayreuth 24.
    archived = state.setdefault("legacy_science_pending", {})
    for pid, draft in list(state["pending"].items()):
        if draft.get("edition") != "bayreuth24":
            archived[pid] = state["pending"].pop(pid)


def design_preview():
    """Private, explicitly synthetic preview; no approvals, state changes or AI."""
    admin = env("ADMIN_CHAT_ID")
    if not admin or not env("TELEGRAM_BOT_TOKEN"):
        raise ValueError("Missing Telegram settings")
    samples = [
        ("roads", "major", "Пример оформления дорожной новости", "cover:roads"),
        ("transport", "normal", "Пример изменения автобусных маршрутов", "cover:transport"),
        ("events", "normal", "Пример городской афиши", "cover:events"),
    ]
    text = ("🧪 <b>ТЕСТ ОФОРМЛЕНИЯ · БАЙРОЙТ 24</b>\n\n"
            "Демонстрация новой тематической пиктограммы. "
            "Это не сообщение о реальном событии.")
    tg = Telegram()
    for topic, importance, title, fallback in samples:
        spec = card_spec(topic, importance, title, "Байройт · тест дизайна",
                         fallback, "НЕ РЕАЛЬНОЕ СОБЫТИЕ")
        render_card(spec)
        result = tg.photo(admin, text, spec,
                          public_buttons(text, "https://www.bayreuth.de/"))
        log("Design preview delivered: message_id=" + str(result["message_id"]))
    return 0

def main():
    review_smoke = False
    if env("GITHUB_EVENT_NAME") == "push":
        marker = (ROOT / "requests" / "preview.txt").read_text(encoding="utf-8").strip()
        review_smoke = marker in ("review-smoke:2026-12-08", "review-news-check:2026-12-08")
        if marker.startswith("shared-check:"):
            SharedHistory().check("editor")
            return 0
        if marker == "openrouter-check:2026-12-08":
            from bayreuth_reserve import check_reserve
            return check_reserve()
        if marker in ("live-audit:2026-12-08", "rss-retest:2026-12-08"):
            # Read-only source scan plus zero-price API smoke check. No approvals.
            from bayreuth_reserve import check_reserve, ReserveUnavailable
            scan = scan_state(load_state(preview=True), SharedHistory().read(), owner="editor")
            log(f"Live source audit: {len(list_candidates(scan))} candidates")
            if marker.startswith("rss-retest:"):
                return 0
            try:
                check_reserve()
            except ReserveUnavailable as exc:
                log("Live OpenRouter audit failed: " + str(exc))
                return 1
            return 0
        if marker == "audit-only":
            log("Audit only: no Telegram or Gemini calls")
            return 0
        if marker.startswith("design-preview:"):
            return design_preview()
    target = "review" if review_smoke else env("TARGET", "review")
    if target not in ("admin", "review"):
        raise ValueError("Invalid TARGET")
    if env("GITHUB_ACTIONS") == "true" and env("GITHUB_REF_NAME") != "main":
        target = "admin"
    preview = target == "admin"
    approvals_only = len(sys.argv) > 1 and sys.argv[1] == "approvals"
    if preview and approvals_only:
        return 0
    admin, channel = env("ADMIN_CHAT_ID"), env("TELEGRAM_CHANNEL_ID")
    if not env("TELEGRAM_BOT_TOKEN") or not channel or not admin:
        raise ValueError("Missing Telegram settings")
    tg = Telegram()
    if preview and env("GITHUB_ACTIONS") != "true":
        subprocess.run([sys.executable, "-m", "unittest", "-q", "test_bayreuth_news"],
                       cwd=ROOT, timeout=60, check=True)
    state = load_state(preview=preview)
    if not preview:
        enable_state_checkpoints()
    migrate_pending(state)
    shared = None
    if env("GITHUB_REF_NAME") == "main":
        try:
            shared = SharedHistory()
            shared.read()
        except SharedUnavailable as exc:
            shared = None
            log(str(exc))
    if not preview:
        save_state(state)
        if shared is not None and not review_smoke:
            process_approvals(tg, state, admin, channel, shared=shared)
        elif not review_smoke:
            log("Общая история недоступна: одобрения отложены")
    if approvals_only:
        return 0
    if review_smoke and marker.startswith("review-smoke:"):
        result = tg.call("sendMessage", chat_id=admin,
                         text="Байройт 24 — служебная проверка доставки. Это не новость; в канал не отправляется.")
        log("Private Telegram smoke: OK message_id=" + str(result["message_id"]))
        if env("WEATHER_NONCOMMERCIAL").lower() == "true":
            try:
                log("Private weather smoke: " + ("OK" if send_forecast(tg, state, admin, channel, "admin", True) else "not sent"))
            except Exception as exc:
                log("Private weather smoke failed: " + type(exc).__name__)
        else:
            log("Private weather smoke skipped: noncommercial opt-in absent")
    mode = "news" if review_smoke else env("RUN_MODE", "all")
    if mode not in ("all", "news", "weather", "alerts"):
        raise ValueError("Invalid RUN_MODE")
    if mode == "weather":
        try:
            send_forecast(tg, state, admin, channel, target, preview)
        except Exception as exc:
            log("Погода: ошибка (" + type(exc).__name__ + ")")
            if preview:
                tg.notify("Байройт 24: тест прогноза не удался, проверьте Actions.")
            return 1
        return 0
    if mode in ("all", "alerts"):
        try:
            sent_alerts = check_alerts(tg, state, admin, preview, approval_mode=not preview)
        except Exception as exc:
            log("NINA: ошибка мониторинга (" + type(exc).__name__ + ")")
            if mode == "alerts":
                return 1
            sent_alerts = 0
        if mode == "alerts":
            if preview and not sent_alerts:
                tg.notify("Проверка NINA завершена; новых предупреждений для отправки нет. Статус источника — в Actions.")
            return 0
        # A warning is sent separately to the editor. It must not block
        # the ordinary news search or starve a manual news-only test.
    if not env("GEMINI_API_KEY") and not env("OPENROUTER_API_KEY"):
        raise ValueError("Missing Gemini key")
    if shared is None:
        log("Общая история недоступна: новости отложены")
        return 0
    try:
        scan = scan_state(state, shared.read())
    except SharedUnavailable as exc:
        log(str(exc))
        return 0
    snapshot = shared.sha
    candidates = list_candidates(scan)
    log(f"Байройт 24: {len(candidates)} кандидатов, режим {target}")
    if not candidates:
        if preview:
            tg.notify("Байройт 24: новых местных материалов нет.")
        return 0
    ai = Gemini(allow_reserve=env("GITHUB_REF_NAME") == "main")
    if review_smoke:
        ai.use_reserve = True  # zero-price route only, never Gemini billing
    try:
        choices = choose(ai, candidates, scan)
    except GeminiUnavailable as exc:
        log("Поиск отложен: " + str(exc))
        if preview or env("GITHUB_EVENT_NAME") == "push":
            tg.notify("Байройт 24: Основная и резервная нейросети недоступны или достигнут лимит. Новости не отправлены; следующая проверка по расписанию.")
        return 0
    best = None
    for candidate in choices:
        try:
            article = get_article(candidate)
            if not article or article["url"] in known_urls(scan):
                continue
            fingerprint = article_fingerprint(article["text"])
            if fingerprint and fingerprint in known_fingerprints(scan):
                log("Повтор содержимого статьи — пропущено")
                continue
            post = prepare_local(ai, article, scan)
            if not post:
                continue
            rank = priority_rank(post["place"], post.get("importance", "normal"))
            log(f"Приоритет {rank}: {post['place']}, {post.get('importance', 'normal')}")
            if best is None or rank < best[0]:
                best = (rank, article, post)
            if rank == 0:
                break
        except GeminiUnavailable as exc:
            log("Проверка материалов отложена: " + str(exc))
            if best is None and (preview or env("GITHUB_EVENT_NAME") == "push"):
                tg.notify("Байройт 24: проверка новости прервана из-за недоступности нейросетей. Непроверенные материалы не отправлены.")
            break
        except Exception as exc:
            log("Материал пропущен: " + type(exc).__name__)
            continue
    if best is not None:
        rank, article, post = best
        log(f"Выбран приоритет {rank}: {post['place']}")
        try:
            text = decorate_update(render_local(post, article), post)
            importance = post.get("importance", "normal")
            if importance in ("urgent", "major"):
                text = ("🔴 <b>СРОЧНО</b>" if importance == "urgent" else "🟡 <b>ВАЖНО</b>") + "\n\n" + text
            image = news_card(post, cover_for(post))
            links = previous_buttons(public_buttons(text, article["url"]), text)
            if preview:
                tg.send(admin, "🧪 ТЕСТ БАЙРОЙТ 24\n\n" + text, image=image, buttons=links)
                return 0
            draft = {"edition": "bayreuth24", "text": text, "link": article["url"],
                     "title": article["title"], "event": post["event"], "image": image,
                     "source": article["source"], "topic": post["topic"],
                     "importance": post.get("importance", "normal"), "created": time.time(),
                     "article_fingerprint": article_fingerprint(article["text"])}
            record = shared.reserve(article, post, "editor", snapshot)
            if record is None:
                return 0
            pid = record["id"]
            draft["shared_id"] = pid
            # Durable outbox: store the exact draft before the Telegram call.
            draft["review_delivery"] = "uncertain"
            remember(state, draft)
            state["pending"][pid] = draft
            checkpoint_state(state)
            result = tg.send(admin, text, image=image, buttons=approval_buttons(pid) + links)
            draft["review_delivery"] = "sent"
            draft["review_message_id"] = result["message_id"]
            checkpoint_state(state)
            shared.mark(pid, "pending")
            log("Байройт 24: отправлено")
            return 0
        except Exception as exc:
            log("Ошибка отправки: " + type(exc).__name__)
            return 1
    log("Байройт 24: ни один материал не прошёл контроль; новость не отправлена")
    if preview:
        tg.notify("Байройт 24: ни один материал не прошёл контроль. Подробности в Actions.")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:
        log("Ошибка: " + type(exc).__name__)
        if env("TELEGRAM_BOT_TOKEN"):
            Telegram().notify("Байройт 24: ошибка запуска, проверьте Actions.")
        code = 1
    finally:
        summarize_run()
    sys.exit(code)
