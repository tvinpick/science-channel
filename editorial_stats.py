"""Run-local editorial telemetry; no additional AI or network calls."""
from collections import Counter

COUNTS = Counter()
ACTIVE = False
MODE = ""
SHORTLIST = "не запускался"
REJECTIONS = []
CURRENT = ""
REASONS = {
    "list_duplicate": "Повторные ссылки (включая разные источники)",
    "list_date": "Дата карточки вне окна свежести",
    "list_bad_date": "Некорректная или отсутствующая дата карточки",
    "list_geo": "RSS: нет признака местной географии",
    "list_path": "RSS: неподходящий URL",
    "list_title": "Недостаточный заголовок",
    "list_cap": "За пределами лимита выдачи источника",
    "source_errors": "Ошибки получения источников",
    "article_url": "Неподходящий URL оригинала",
    "article_date": "Дата оригинала вне окна свежести",
    "article_missing_date": "Дата оригинала не подтверждена",
    "article_short": "Недостаточно текста оригинала",
    "article_duplicate": "Повтор URL или отпечатка оригинала",
    "write_reject": "Отказ автора",
    "audit_duplicate": "Редактор: повтор",
    "audit_geo": "Редактор: локальность не подтверждена",
    "audit_stale": "Редактор: событие неактуально",
    "audit_reject": "Редактор: иное отклонение",
    "shared_reject": "Повтор или неподтверждённое обновление в истории",
    "validation_reject": "Не пройден контроль текста/фактов",
    "low_priority": "Помощник: недостаточный приоритет",
    "article_error": "Ошибка обработки оригинала",
    "ai_error": "Ошибка нейросети (не отказ по актуальности)",
    "reservation_deferred": "Резервирование отложено",
    "delivery_error": "Ошибка/неизвестный результат доставки",
}

def begin(mode="новости"):
    global ACTIVE, MODE, SHORTLIST, CURRENT
    COUNTS.clear()
    REJECTIONS.clear()
    CURRENT = ""
    ACTIVE, MODE, SHORTLIST = True, mode, "не запускался"

def candidate(item):
    global CURRENT
    CURRENT = str(item.get("title", "")).replace("\n", " ")[:115]

def reject_detail(reason):
    if ACTIVE and CURRENT:
        entry = CURRENT + " — " + str(reason).replace("\n", " ")[:150]
        if entry not in REJECTIONS and len(REJECTIONS) < 8:
            REJECTIONS.append(entry)

def count(key, n=1, detail=None):
    if ACTIVE:
        COUNTS[key] += n
        if key.startswith(("article_", "audit_")) or key in ("write_reject", "shared_reject", "low_priority", "ai_error"):
            reject_detail(("Причина автора: " + detail) if detail else REASONS.get(key, key))

def shortlist(status, selected=0):
    global SHORTLIST
    if ACTIVE:
        SHORTLIST = status
        COUNTS["selected"] = selected

def report():
    if not ACTIVE:
        return ""
    rows = ["Отчёт редакции «Байройт 24» — " + MODE,
            "Кандидатов после первичного фильтра: " + str(COUNTS["candidates"]),
            "Отбор нейросетью: " + SHORTLIST,
            "Отобрано для полной проверки: " + str(COUNTS["selected"]),
            "Попыток проверки оригиналов: " + str(COUNTS["attempted"]),
            "Оригиналов получено и прошло фильтр даты/текста: " + str(COUNTS["loaded"]),
            "Прошли редакционную проверку и приоритет: " + str(COUNTS["passed"]),
            "Доставлено редактору: " + str(COUNTS["sent"])]
    if SHORTLIST == "завершён":
        rows.append("Не вошли в отбор (причина не установлена): " +
                    str(max(0, COUNTS["candidates"] - COUNTS["selected"])))
    if SHORTLIST in ("ошибка", "не запускался", "кэш"):
        rows.append("Полный вывод об актуальности всех кандидатов невозможен.")
    if COUNTS["ai_error"] and SHORTLIST == "завершён":
        rows.append("Часть проверки прервана ошибкой нейросети.")
    reasons = [label + ": " + str(COUNTS[key]) for key, label in REASONS.items() if COUNTS[key]]
    if reasons:
        rows += ["Причины пропусков по этапам (не сумма уникальных новостей):"] + reasons
    if REJECTIONS:
        rows += ["Разбор проверенных материалов:"] + ["• " + r for r in REJECTIONS]
    return "\n".join(rows)[:3900]
