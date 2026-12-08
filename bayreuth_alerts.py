"""Conservative NINA/CAP alert monitor; no Gemini or inferred emergency instructions."""
import datetime as dt
import hashlib
import html
import re
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from science_sources import log, save_state

BASE = "https://warnung.bund.de"
REGIONS = {"094620000000": "Bayreuth (город)", "094720000000": "Landkreis Bayreuth (район)"}
TZ = ZoneInfo("Europe/Berlin")
SEVERITY = {"extreme": ("Экстремальная опасность", 0), "severe": ("Серьёзная опасность", 1),
            "moderate": ("Предупреждение", 2), "minor": ("Информация об опасности", 3)}
TEST_TITLE = re.compile(r"\b(?:probealarm|probewarnung|sirenenprobe(?:alarm)?|warntag|testwarnung|testalarm)\b", re.I)


def as_time(value):
    if not isinstance(value, str):
        return None
    try:
        result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo is not None else None
    except ValueError:
        return None


def plain(value):
    if not isinstance(value, str):
        return ""
    return BeautifulSoup(value, "html.parser").get_text(" ", strip=True)


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9._-]{1,250}", value))


def dashboard_ids(rows, now):
    if not isinstance(rows, list):
        raise ValueError("Unexpected NINA dashboard schema")
    result = []
    for row in rows:
        if not isinstance(row, dict) or not valid_id(row.get("id")):
            continue
        payload = row.get("payload")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or data.get("valid") is False:
            continue
        if str(data.get("msgType", "")).lower() not in ("alert", "update"):
            continue
        expiry, sent = as_time(row.get("expires")), as_time(row.get("sent"))
        if expiry is None or expiry <= now or sent is None or sent > now + dt.timedelta(minutes=5):
            continue
        result.append((row["id"], plain(data.get("provider"))))
    return result


def parse_detail(identifier, detail, regions, provider, now):
    if not valid_id(identifier) or not isinstance(detail, dict):
        return None
    if str(detail.get("status", "")).lower() != "actual" or str(detail.get("scope", "")).lower() != "public":
        return None
    kind = str(detail.get("msgType", "")).lower()
    if kind not in ("alert", "update"):
        return None
    sent = as_time(detail.get("sent"))
    if sent is None or sent > now + dt.timedelta(minutes=5):
        return None
    infos = detail.get("info")
    if not isinstance(infos, list):
        return None
    for info in infos:
        if not isinstance(info, dict) or not str(info.get("language", "de")).lower().startswith("de"):
            continue
        expiry = as_time(info.get("expires"))
        onset = as_time(info.get("onset")) or as_time(info.get("effective")) or sent
        severity = str(info.get("severity", "")).lower()
        headline = plain(info.get("headline"))
        if expiry is None or expiry <= now or onset >= expiry or severity not in SEVERITY:
            continue
        if not headline or len(headline) > 400 or TEST_TITLE.search(headline) or re.search(r"\bentwarnung\b", headline, re.I):
            continue
        if str(info.get("urgency", "")).lower() == "past":
            continue
        area = info.get("area", [])
        areas = [plain(x.get("areaDesc")) for x in area if isinstance(x, dict)] if isinstance(area, list) else []
        areas = list(dict.fromkeys(x for x in areas if x))
        source = plain(info.get("senderName")) or plain(detail.get("sender"))
        if not source or not areas:
            continue
        # The dashboard is district scoped; do not imply that all of a district
        # is affected. Preserve the actual official area description separately.
        key = hashlib.sha256((identifier + "|" + sent.isoformat()).encode()).hexdigest()
        return {"id": identifier, "key": key, "sent": sent, "onset": onset,
                "expires": expiry, "severity": severity, "headline": headline,
                "regions": regions, "areas": areas, "source": source, "provider": provider,
                "kind": kind, "url": BASE + "/meldungen/" + quote(identifier, safe="")}
    return None


def fetch_json(path):
    response = requests.get(BASE + path, headers={"User-Agent": "Bayreuth24/1.0", "Accept": "application/json"},
                            timeout=(5, 12), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError("HTTP " + str(response.status_code))
    return response.json()


def scan_alerts(now=None, fetch=fetch_json):
    now = now or dt.datetime.now(dt.timezone.utc)
    found, output = {}, []
    ok_regions = 0
    errors = 0
    for ars, label in REGIONS.items():
        try:
            rows = fetch("/api31/dashboard/" + ars + ".json")
            candidates = dashboard_ids(rows, now)
            ok_regions += 1
            log(f"NINA {label}: {len(candidates)} активных кандидатов")
            for identifier, provider in candidates:
                item = found.setdefault(identifier, {"regions": [], "provider": provider})
                if label not in item["regions"]:
                    item["regions"].append(label)
        except Exception as exc:
            errors += 1
            log(f"NINA {label}: ошибка получения данных ({type(exc).__name__})")
    for identifier, item in found.items():
        try:
            detail = fetch("/api31/warnings/" + quote(identifier, safe="") + ".json")
            alert = parse_detail(identifier, detail, item["regions"], item["provider"], now)
            if alert:
                output.append(alert)
        except Exception as exc:
            errors += 1
            log("NINA: не удалось проверить отдельное предупреждение (" + type(exc).__name__ + ")")
    output.sort(key=lambda x: (SEVERITY[x["severity"]][1], 0 if REGIONS["094620000000"] in x["regions"] else 1, x["sent"]))
    log(f"NINA/DWD: {len(output)} проверенных предупреждений; регионов доступно {ok_regions}/2; ошибок {errors}")
    return output, ok_regions == len(REGIONS) and errors == 0


def format_time(value):
    return value.astimezone(TZ).strftime("%d.%m.%Y, %H:%M")


def render_alert(alert):
    esc = html.escape
    level, rank = SEVERITY[alert["severity"]]
    title = "Обновление официального предупреждения" if alert["kind"] == "update" else "Официальное предупреждение"
    areas = "; ".join(alert["areas"])
    # Do not silently truncate official area names; link to full area when long.
    if len(areas) > 1200:
        areas = "Полный список затронутых территорий — в оригинале предупреждения."
    rows = [f"<b>{title}: {level}</b>",
            "📍 " + esc("; ".join(alert["regions"])),
            "<b>Заголовок оригинала (DE):</b> " + esc(alert["headline"]),
            "<b>Зона по данным ведомства:</b> " + esc(areas),
            "<b>Начало:</b> " + format_time(alert["onset"]),
            "<b>Действует до:</b> " + format_time(alert["expires"]),
            "<b>Опубликовано:</b> " + format_time(alert["sent"]),
            "Официальные инструкции и актуальный статус смотрите в оригинале.",
            "Источник: " + esc(alert["source"]) + ' / <a href="' + esc(alert["url"], quote=True) + '">NINA — оригинал</a>',
            "#Байройт24 #Предупреждение"]
    image = "cover:urgent" if rank <= 1 else ("cover:weather" if alert["provider"].upper() == "DWD" else "cover:important")
    return "\n\n".join(rows), image


def check_alerts(tg, state, admin, preview):
    """First-stage monitor: alerts go to the administrator, never to the public channel."""
    alerts, complete = scan_alerts()
    seen = state.get("alert_seen", {})
    if not isinstance(seen, dict):
        raise ValueError("Invalid alert history")
    now = dt.datetime.now(dt.timezone.utc)
    # Retain version history for 30 days. Never infer all-clear from absence.
    seen = {key: value for key, value in seen.items()
            if as_time(value) and as_time(value) > now - dt.timedelta(days=30)}
    sent = 0
    for alert in alerts:
        if alert["key"] in seen or alert["expires"] <= dt.datetime.now(dt.timezone.utc):
            continue
        text, image = render_alert(alert)
        prefix = "🧪 ТЕСТ БАЙРОЙТ 24\n\n" if preview else "МОНИТОРИНГ NINA/DWD (для редактора)\n\n"
        try:
            tg.send(admin, prefix + text, image=image)
        except Exception as exc:
            log("NINA: ошибка отправки (" + type(exc).__name__ + ")")
            continue
        sent += 1
        if not preview:
            seen[alert["key"]] = now.isoformat()
            state["alert_seen"] = seen
            save_state(state)
    if not complete:
        log("NINA: проверка неполная; отсутствие сообщений не означает отсутствие опасности")
    return sent
