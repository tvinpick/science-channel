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
  TARGET          — channel (по умолчанию) или admin (черновик вам в личку, без записи в историю)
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
