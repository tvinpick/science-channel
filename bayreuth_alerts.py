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


# Fixed translations of recognized DWD hazard names. Unknown headlines
# remain in German, and no instructions or risk details are invented.
HAZARDS = {
    "GLATTEIS": ("Гололёд", "ice"),
    "MARKANTER GLÄTTE": ("Сильная скользкость дорог и тротуаров", "ice"),
    "MARKANTE GLÄTTE": ("Сильная скользкость дорог и тротуаров", "ice"),
    "GLÄTTE": ("Скользкие дороги и тротуары", "ice"),
    "FROST": ("Заморозки", "frost"),
    "STRENGER FROST": ("Сильный мороз", "frost"),
    "NEBEL": ("Туман", "fog"),
    "WINDBÖEN": ("Порывы ветра", "wind"),
    "STURMBÖEN": ("Штормовые порывы ветра", "wind"),
    "SCHWERE STURMBÖEN": ("Сильные штормовые порывы ветра", "wind"),
    "ORKANBÖEN": ("Ураганные порывы ветра", "wind"),
    "GEWITTER": ("Гроза", "thunder"),
    "STARKEM GEWITTER": ("Сильная гроза", "thunder"),
    "SCHWEREM GEWITTER": ("Сильная гроза", "thunder"),
    "SCHNEEFALL": ("Снегопад", "snow"),
    "STARKEM SCHNEEFALL": ("Сильный снегопад", "snow"),
    "STARKREGEN": ("Сильный дождь", "rain"),
    "DAUERREGEN": ("Продолжительный дождь", "rain"),
}


def is_dwd(alert):
    return alert.get("provider", "").upper() == "DWD" or "deutscher wetterdienst" in alert.get("source", "").casefold()


def hazard(alert):
    if not is_dwd(alert):
        return None
    headline = " ".join(alert["headline"].upper().split())
    match = re.fullmatch(r"AMTLICHE (?:UNWETTERWARNUNG|WARNUNG|WARNUNG VOR EXTREMEM UNWETTER) VOR (.+)", headline)
    return HAZARDS.get(match[1]) if match else None


def region_text(alert):
    labels = {
        REGIONS["094620000000"]: "Байройт (город)",
        REGIONS["094720000000"]: "район Байройт (Landkreis)",
    }
    return "; ".join(labels.get(r, r) for r in alert["regions"])


def local_area_text(alert):
    # A regional dashboard match is not proof of city-wide or district-wide
    # coverage. Show only explicit, unambiguous city/district names; never
    # infer the remaining municipalities from a truncated nationwide list.
    hits = []
    for area in alert["areas"]:
        for item in re.split(r"[,;\n]", area):
            value = item.strip()
            if value.casefold() in {"stadt bayreuth", "kreisfreie stadt bayreuth", "landkreis bayreuth", "kreis bayreuth"}:
                if value not in hits:
                    hits.append(value)
    return "; ".join(hits)


def alert_block(alert, number=None):
    esc = html.escape
    level, _ = SEVERITY[alert["severity"]]
    known = hazard(alert)
    name = known[0] if known else "Официальное предупреждение"
    if alert["kind"] == "update":
        name = "Обновление: " + name
    lead = f"{number}. " if number else ""
    rows = [f"<b>{lead}{esc(name)} — {level.lower()}</b>",
            "📍 " + esc(region_text(alert)),
            "<b>Срок:</b> " + format_time(alert["onset"]) + " — " + format_time(alert["expires"]),
            "<b>Опубликовано:</b> " + format_time(alert["sent"])]
    explicit = local_area_text(alert)
    if explicit:
        rows.append("В списке ведомства: " + esc(explicit))
    rows.append("Заголовок (DE): " + esc(alert["headline"]))
    rows.append('<a href="' + esc(alert["url"], quote=True) + '">Оригинал и рекомендации</a>')
    return "\n".join(rows)


def render_group(alerts):
    if not alerts:
        raise ValueError("Empty warning group")
    rank = min(SEVERITY[a["severity"]][1] for a in alerts)
    all_dwd = all(is_dwd(a) for a in alerts)
    title = "Метеопредупреждения DWD" if all_dwd else "Официальное предупреждение"
    blocks = [f"<b>{title}</b>"]
    blocks.extend(alert_block(a, i if len(alerts) > 1 else None) for i, a in enumerate(alerts, 1))
    blocks.append("Зоны указаны по региональному списку NINA. Это не означает, что вся территория района затронута. Точную зону, актуальный статус и официальные рекомендации проверяйте в оригинале.")
    blocks.append("Источник: " + html.escape("Deutscher Wetterdienst / NINA" if all_dwd else alerts[0]["source"] + " / NINA"))
    blocks.append("#Байройт24 #Предупреждение")
    image = "cover:urgent" if rank <= 1 else ("cover:weather" if all_dwd else "cover:important")
    return "\n\n".join(blocks), image


def render_alert(alert):
    return render_group([alert])


def group_alerts(alerts):
    groups = []
    for alert in alerts:
        known = hazard(alert)
        if known:
            key = known[1]
            existing = next((g for g in groups if g[0] == key and len(g[1]) < 3), None)
            if existing is not None:
                existing[1].append(alert)
                continue
            groups.append((key, [alert]))
        else:
            groups.append((None, [alert]))
    return [g[1] for g in groups]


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
    pending = [a for a in alerts if a["key"] not in seen and a["expires"] > now]
    for group in group_alerts(pending):
        group = [a for a in group if a["expires"] > dt.datetime.now(dt.timezone.utc)]
        if not group:
            continue
        text, image = render_group(group)
        prefix = "🧪 ТЕСТ БАЙРОЙТ 24\n\n" if preview else "МОНИТОРИНГ NINA/DWD (для редактора)\n\n"
        try:
            tg.send(admin, prefix + text, image=image)
        except Exception as exc:
            log("NINA: ошибка отправки (" + type(exc).__name__ + ")")
            continue
        sent += len(group)
        if not preview:
            for alert in group:
                seen[alert["key"]] = now.isoformat()
            state["alert_seen"] = seen
            save_state(state)
    if not complete:
        log("NINA: проверка неполная; отсутствие сообщений не означает отсутствие опасности")
    return sent
