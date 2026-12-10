#!/usr/bin/env python3
"""Bayreuth 24, reusing existing Telegram credentials and workflows."""
import subprocess
import sys
import time

from bayreuth_news import list_candidates, choose, get_article, prepare_local, priority_rank, publication_text, road_expiry
from bayreuth_covers import cover_for
from bayreuth_cards import news_card, card_spec, render_card
from bayreuth_alerts import check_alerts
from bayreuth_weather import send_forecast
from science_editor import Gemini, GeminiUnavailable
import editorial_stats as stats
from bayreuth_coverage import retain_signals, note_attempt, priority_signal, CRITICAL
from bayreuth_news import PLACES, article_path, now_local
from bayreuth_shared import SharedHistory, SharedUnavailable, scan_state, previous_buttons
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
    approval_push = False
    if env("GITHUB_EVENT_NAME") == "push":
        marker = (ROOT / "requests" / "preview.txt").read_text(encoding="utf-8").strip()
        approval_push = marker == "approvals-only:2026-12-08"
        review_smoke = marker in ("review-smoke:2026-12-08", "review-news-check:2026-12-08")
        if marker == "check-publication-channel":
            tg = Telegram()
            target = env("TELEGRAM_CHANNEL_ID")
            chat = tg.call("getChat", chat_id=target)
            if chat.get("type") != "channel" or ("@" + chat.get("username", "")).lower() != target.lower():
                raise ValueError("Unexpected publication channel")
            role = tg.call("getChatMember", chat_id=chat["id"], user_id=tg.call("getMe")["id"])
            can_post = role.get("status") == "creator" or (
                role.get("status") == "administrator" and role.get("can_post_messages") is True)
            log(f"Publication channel {target}: role={role.get('status')}, can_post={can_post}")
            return 0 if can_post else 1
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
        if marker == "audit-live-selection":
            stats.begin("проверка отбора без рассылки")
            scan = scan_state(load_state(preview=True), SharedHistory().read(), owner="editor")
            candidates = list_candidates(scan)
            ai = Gemini.for_news()
            ai.use_reserve = True
            try:
                selected = choose(ai, candidates, scan) if candidates else []
            except GeminiUnavailable as exc:
                stats.shortlist("ошибка")
                stats.count("ai_error")
                log(str(exc))
                return 1
            log(f"Реальный отбор: {len(selected)} из {len(candidates)}")
            return 0
        if marker.partition(":")[0] == "audit-originals":
            import json
            import requests
            from bayreuth_alerts import scan_alerts
            stats.begin("проверка оригиналов без рассылки")
            scan = scan_state(load_state(preview=True), SharedHistory().read(), owner="editor")
            for candidate in list_candidates(scan):
                stats.count("attempted")
                try:
                    article = get_article(candidate)
                    log("Оригинал " + json.dumps({
                        "url": candidate["url"], "title": candidate["title"][:180],
                        "listing_date": candidate["date"], "accepted": bool(article),
                        "article_date": article["date"] if article else None,
                    }, ensure_ascii=False))
                except requests.RequestException as exc:
                    stats.count("article_error")
                    log("Ошибка оригинала: " + type(exc).__name__)
            alerts, complete = scan_alerts()
            log(f"NINA: проверено {len(alerts)}, полные данные: {complete}")
            return 0
        if marker == "check-service-originals":
            from bayreuth_news import service_originals
            scan = scan_state(load_state(preview=True), SharedHistory().read(), owner="editor")
            rows = service_originals(list_candidates(scan), scan)
            log(f"Дополнительный отбор по реальным источникам: {len(rows)}")
            for row in rows:
                article = get_article(row)
                log(f"Первоисточник: {row['title'][:140]} — {row['url']}; прошёл фильтр оригинала: {bool(article)}")
            return 0
        if marker == "editorial-stats-check":
            stats.begin("диагностика источников без ИИ")
            scan = scan_state(load_state(preview=True), SharedHistory().read(), owner="editor")
            list_candidates(scan)
            return 0
        if marker == "gemini-free-check:2026-12-08":
            # Exactly one direct Gemini request; no fallback, Telegram or approvals.
            ai = Gemini.for_news()
            if ai.use_reserve or not ai.key:
                log("Gemini diagnostic: skipped; free-tier confirmation, model or key missing")
                return 1
            ai.remaining_requests = 1
            log("Gemini diagnostic: free-tier confirmation present; model=" + ai.models[0])
            try:
                result = ai.ask_gemini('Return exactly the JSON object {"ok": true}.', {}, temperature=0)
            except GeminiUnavailable as exc:
                log("Gemini diagnostic: " + str(exc))
                return 1
            if result.get("ok") is not True:
                log("Gemini diagnostic: unexpected JSON")
                return 1
            log("Gemini diagnostic: live JSON OK")
            return 0
        if marker == "check-free-reviewer":
            # Reproduce the verified year error on a real city article, without Telegram.
            from bayreuth_news import AUDIT
            from bayreuth_reserve import FreeRouter, ReserveUnavailable
            from bs4 import BeautifulSoup
            import requests
            url = "https://www.bayreuth.de/kinderbetreuung-in-den-osterferien-jetzt-anmelden"
            try:
                response = requests.get(url, timeout=(5, 15))
                response.raise_for_status()
                page = BeautifulSoup(response.content, "html.parser")
                original = " ".join(p.get_text(" ", strip=True) for p in (page.find("main") or page).select("p"))
                if "25. März" not in original:
                    log("Live reviewer check: source fixture changed")
                    return 1
                router = FreeRouter()
                router.writer_model = "meta/muse-ember-1.1"
                result = router.ask(AUDIT, {"article": {"url": url, "text": original[:20000], "date": "2026-12-09"},
                    "today": "2026-12-09", "post": {"title": "Пасхальный лагерь",
                    "paragraphs": ["Регистрация открыта на 22–25 марта 2026 года."]}}, temperature=0)
                verdict = result["verdict"]
                log(f"Live reviewer check: verdict={verdict}")
                return 0 if verdict in ("fix", "reject") else 1
            except (ReserveUnavailable, requests.RequestException) as exc:
                log("Live reviewer check: " + (str(exc) if isinstance(exc, ReserveUnavailable) else type(exc).__name__))
                return 1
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
    approvals_only = approval_push or (len(sys.argv) > 1 and sys.argv[1] == "approvals")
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
        return 0 if shared is not None else 1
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
    # Use the existing editor cadence; only the main editor can send a digest.
    # The scout contributes its audited records through SharedHistory.
    if not preview and not review_smoke and shared is not None:
        try:
            from bayreuth_live_traffic import observe_traffic
            observe_traffic(state)
        except Exception as exc:
            log("Autobahn: мониторинг отложен: " + type(exc).__name__)
        try:
            from bayreuth_digest import send_due
            send_due(tg, state, admin, shared)
        except Exception as exc:
            log("Сводка отложена: " + type(exc).__name__)
    if not env("GEMINI_API_KEY") and not env("OPENROUTER_API_KEY"):
        raise ValueError("Missing Gemini key")
    if shared is None:
        log("Общая история недоступна: новости отложены")
        return 1
    try:
        if not preview:
            shared.recover_editor(state)
        scan = scan_state(state, shared.read())
    except SharedUnavailable as exc:
        log(str(exc))
        return 1
    snapshot = shared.sha
    stats.begin()
    candidates = list_candidates(scan)
    candidates = retain_signals(candidates, scan, known_urls(scan), PLACES, article_path, now_local())
    if not preview:
        state["coverage_queue"] = scan["coverage_queue"]
        save_state(state)
    log(f"Байройт 24: {len(candidates)} кандидатов, режим {target}")
    if not candidates:
        if preview or env("GITHUB_EVENT_NAME") == "push":
            tg.notify(stats.report())
        return 0
    ai = Gemini.for_news()
    if review_smoke:
        ai.use_reserve = True  # zero-price route only, never Gemini billing
    try:
        choices = choose(ai, candidates, scan)
    except GeminiUnavailable as exc:
        stats.shortlist("ошибка")
        stats.count("ai_error")
        log("Поиск отложен: " + str(exc))
        if preview or env("GITHUB_EVENT_NAME") == "push":
            tg.notify(stats.report())
        return 1
    best = None
    for candidate in choices:
        stats.candidate(candidate)
        note_attempt(scan, candidate, now_local())
        if not preview and candidate.get("url") in scan.get("coverage_queue", {}):
            save_state(state)
        try:
            stats.count("attempted")
            article = get_article(candidate)
            if not article:
                continue
            if article["url"] in known_urls(scan):
                stats.count("article_duplicate")
                continue
            fingerprint = article_fingerprint(article["text"])
            if fingerprint and fingerprint in known_fingerprints(scan):
                stats.count("article_duplicate")
                log("Повтор содержимого статьи — пропущено")
                continue
            post = prepare_local(ai, article, scan)
            if not post:
                continue
            stats.count("passed")
            rank = priority_rank(post["place"], post.get("importance", "normal"))
            # Keep severity truthful; prioritize the handoff only for scheduling.
            if priority_signal(candidate, PLACES):
                rank = min(rank, 2)
            elif candidate.get("scout_handoff") and rank > 2:
                rank = 2
            elif post.get("topic") in ("police", "fire") and rank >= 3:
                rank = 5  # direct routine incidents are the editor's fallback
            log(f"Приоритет {rank}: {post['place']}, {post.get('importance', 'normal')}")
            if best is None or rank < best[0]:
                best = (rank, article, post)
            if rank == 0:
                break
        except GeminiUnavailable as exc:
            stats.count("ai_error")
            log("Проверка материалов отложена: " + str(exc))
            break
        except Exception as exc:
            stats.count("article_error")
            log("Материал пропущен: " + type(exc).__name__)
            continue
    if best is not None:
        rank, article, post = best
        log(f"Выбран приоритет {rank}: {post['place']}")
        try:
            text = publication_text(post, article)
            image = news_card(post, cover_for(post))
            links = previous_buttons(public_buttons(text, article["url"]), text)
            if preview:
                tg.send(admin, "🧪 ТЕСТ БАЙРОЙТ 24\n\n" + text, image=image, buttons=links)
                stats.count("sent")
                return 0
            draft = {"edition": "bayreuth24", "text": text, "link": article["url"],
                     "title": article["title"], "event": post["event"], "image": image,
                     "source": article["source"], "topic": post["topic"],
                     "importance": post.get("importance", "normal"), "created": time.time(),
                     "article_fingerprint": article_fingerprint(article["text"])}
            expires = road_expiry(article, post)
            if expires is not None:
                if expires <= time.time():
                    log("Заявленный период дорожного ограничения закончился")
                    return 0
                draft["road_expires"] = expires
            record = shared.reserve(article, post, "editor", snapshot)
            if record is None:
                stats.count("reservation_deferred")
                return 0
            pid = record["id"]
            draft["shared_id"] = pid
            # Durable outbox: store the exact draft before the Telegram call.
            draft["review_delivery"] = "uncertain"
            remember(state, draft)
            state["pending"][pid] = draft
            checkpoint_state(state)
            result = tg.send(admin, text, image=image, buttons=approval_buttons(pid) + links)
            stats.count("sent")
            draft["review_delivery"] = "sent"
            draft["review_message_id"] = result["message_id"]
            checkpoint_state(state)
            shared.mark(pid, "pending")
            log("Байройт 24: отправлено")
            try:
                process_approvals(tg, state, admin, channel, shared=shared, poll_timeout=18)
            except Exception as exc:
                log("Проверка кнопок после доставки отложена: " + type(exc).__name__)
            return 0
        except Exception as exc:
            stats.count("delivery_error")
            log("Ошибка отправки: " + type(exc).__name__)
            return 1
    if stats.COUNTS["ai_error"]:
        if preview or env("GITHUB_EVENT_NAME") == "push":
            tg.notify(stats.report())
        return 1
    log("Байройт 24: ни один материал не прошёл контроль; новость не отправлена")
    if preview or env("GITHUB_EVENT_NAME") == "push":
        tg.notify(stats.report())
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:
        log("Ошибка: " + type(exc).__name__)
        if env("TELEGRAM_BOT_TOKEN") and env("GITHUB_EVENT_NAME") != "schedule":
            Telegram().notify("Байройт 24: ошибка запуска, проверьте Actions.")
        code = 1
    finally:
        if stats.report():
            log(stats.report())
        summarize_run()
    sys.exit(code)
