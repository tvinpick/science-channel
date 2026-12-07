#!/usr/bin/env python3
"""Entry point for the science-channel 2.0 newsroom; preserves existing Actions."""
import subprocess
import sys
import time

from science_editor import Gemini, prepare, select_candidates
from science_sources import (ROOT, collect, draft_id, env, fetch_article, known_urls,
                             load_state, log, remember, save_state, summarize_run)
from science_telegram import Telegram, approval_buttons, process_approvals, render

VERSION = "2.0"


def main():
    target = env("TARGET", "review")
    if target not in ("admin", "review", "channel"):
        raise ValueError("Invalid TARGET")
    # Any feature-branch run is strictly a private preview, even if review/channel
    # is accidentally selected in the existing workflow UI.
    if env("GITHUB_ACTIONS") == "true" and env("GITHUB_REF_NAME") != "main":
        target = "admin"
    preview = target == "admin"
    approvals_only = len(sys.argv) > 1 and sys.argv[1] == "approvals"
    if preview and approvals_only:
        log("Обработка старых кнопок отключена в тестовой ветке")
        return 0
    admin, channel = env("ADMIN_CHAT_ID"), env("TELEGRAM_CHANNEL_ID")
    if not env("TELEGRAM_BOT_TOKEN") or not channel or (target != "channel" and not admin):
        raise ValueError("Проверьте TELEGRAM_BOT_TOKEN, TELEGRAM_CHANNEL_ID, ADMIN_CHAT_ID")
    tg = Telegram()
    if preview:
        # Regression tests use mocks only; no external publishing calls.
        subprocess.run([sys.executable, "-m", "unittest", "-q", "test_science_v2"],
                       cwd=ROOT, timeout=60, check=True)
        log("Офлайн-тесты пройдены")
    state = load_state(preview=preview)
    if not preview:
        process_approvals(tg, state, admin, channel)
    if approvals_only:
        return 0
    if not env("GEMINI_API_KEY"):
        raise ValueError("Не задан GEMINI_API_KEY")

    candidates = collect(state, max_age_hours=int(env("MAX_AGE_HOURS", "72")))
    log(f"Редакция {VERSION}: режим {target}; кандидатов {len(candidates)}")
    if not candidates:
        tg.notify("Редакция 2.0: нет новых материалов. Публикация пропущена.")
        return 0
    ai = Gemini()
    choices = select_candidates(ai, candidates, state)
    for candidate in choices:
        try:
            article = fetch_article(candidate)
            if not article or article.url in known_urls(state):
                continue
            post = prepare(ai, article, state)
            if not post:
                continue
            text = render(post, article)
            # Direct article image only, never Telegram's link-preview block.
            image = article.image if env("ARTICLE_IMAGES", "source") == "source" else ""
        except Exception as exc:
            log("Материал пропущен до отправки: " + type(exc).__name__)
            continue
        try:
            if preview:
                tg.send(admin, f"🧪 ТЕСТ РЕДАКЦИИ 2.0 • {post['score']}/100\n\n" + text,
                        image=image)
                log("Тестовый черновик отправлен в личку")
                return 0
            draft = {"text": text, "link": article.url, "title": candidate.title,
                     "event": post["event"], "image": image, "source": candidate.source,
                     "topic": post["topic"], "created": time.time()}
            if target == "review":
                pid = draft_id(article.url)
                tg.send(admin, text, image=image, buttons=approval_buttons(pid))
                remember(state, draft)
                state["pending"][pid] = draft
            else:
                tg.send(channel, text, image=image)
                remember(state, draft, published=True)
            save_state(state)
            log("Материал отправлен: " + target)
            return 0
        except Exception as exc:
            # Delivery may be ambiguous after a connection loss: never send a second
            # candidate automatically after a possible Telegram delivery.
            log("Ошибка при обработке материала: " + type(exc).__name__)
            tg.notify("Редакция 2.0: запуск остановлен из-за ошибки. Проверьте журнал Actions.")
            return 1
    tg.notify("Редакция 2.0: ни один материал не прошёл контроль качества.")
    return 0


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception as exc:
        log("Ошибка запуска: " + type(exc).__name__)
        if env("TELEGRAM_BOT_TOKEN"):
            Telegram().notify("Редакция 2.0: ошибка запуска. Проверьте журнал Actions.")
        exit_code = 1
    finally:
        summarize_run()
    sys.exit(exit_code)
