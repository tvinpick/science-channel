"""Conservative NINA/CAP alert monitor; no Gemini or inferred emergency instructions."""
import datetime as dt
import hashlib
import json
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


def dashboard_ids(rows, now, closure_only=None):
    if not isinstance(rows, list):
        raise ValueError("Unexpected NINA dashboard schema")
    result = []
    for row in rows:
        if not isinstance(row, dict) or not valid_id(row.get("id")):
            continue
        payload = row.get("payload")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            continue
        kind = str(data.get("msgType", "")).lower()
        if kind not in ("alert", "update", "cancel"):
            continue
        expiry, sent = as_time(row.get("expires")), as_time(row.get("sent"))
        if sent is None or sent > now + dt.timedelta(minutes=5):
            continue
        current = expiry and expiry > now and data.get("valid") is not False
        # A CAP AllClear or withdrawal may expire immediately. Fetch the
        # detail, where an explicit reference and the message type are checked.
        recent_change = kind in ("cancel", "update") and now - dt.timedelta(hours=4) <= sent
        if not current and not recent_change:
            continue
        if not current and closure_only is not None:
            closure_only.add(row["id"])
        result.append((row["id"], plain(data.get("provider"))))
    return result


def parse_detail(identifier, detail, regions, provider, now):
    if not valid_id(identifier) or not isinstance(detail, dict):
        return None
    if str(detail.get("status", "")).lower() != "actual" or str(detail.get("scope", "")).lower() != "public":
        return None
    kind = str(detail.get("msgType", "")).lower()
    if kind not in ("alert", "update", "cancel"):
        return None
    sent = as_time(detail.get("sent"))
    if sent is None or sent > now + dt.timedelta(minutes=5):
        return None
    refs = detail.get("references") or ""
    refs = refs.split() if isinstance(refs, str) else []
    previous = []
    for ref in refs:
        fields = ref.split(",")
        if len(fields) == 3 and fields[0] == detail.get("sender") and valid_id(fields[1]):
            issued = as_time(fields[2])
            if issued and issued <= sent:
                previous.append(fields[1])
    infos = detail.get("info")
    if not isinstance(infos, list):
        return None
    for info in infos:
        if not isinstance(info, dict) or not str(info.get("language", "de")).lower().startswith("de"):
            continue
        responses = info.get("responseType", [])
        if isinstance(responses, str):
            responses = [responses]
        clear = kind == "update" and "AllClear" in (responses or [])
        if kind == "cancel" or clear:
            headline = plain(info.get("headline"))
            areas = [plain(a.get("areaDesc")) for a in info.get("area", []) if isinstance(a, dict)]
            if not previous or not headline or TEST_TITLE.search(headline) or not any(areas):
                continue
            review_until = sent + dt.timedelta(hours=4)
            if not sent <= now < review_until:
                continue
            return {"id": identifier, "key": hashlib.sha256((identifier + "|" + sent.isoformat()).encode()).hexdigest(),
                    "kind": "allclear" if clear else "cancel", "references": previous,
                    "headline": headline, "severity": "minor", "regions": regions, "areas": areas,
                    "source": plain(detail.get("sender")), "provider": provider,
                    "onset": sent, "sent": sent, "expires": review_until,
                    "url": BASE + "/meldungen/" + quote(identifier, safe="")}
        expiry = as_time(info.get("expires"))
        explicit_onset = as_time(info.get("onset"))
        effective = as_time(info.get("effective"))
        onset = explicit_onset or effective or sent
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
                "kind": kind, "url": BASE + "/meldungen/" + quote(identifier, safe=""),
                "stable_onset": explicit_onset or (effective if effective != sent else None),
                "event": plain(info.get("event")),
                "instruction": plain(info.get("instruction")),
                "description": plain(info.get("description")),
                "area_codes": sorted(json.dumps({k: x.get(k) for k in ("areaDesc", "polygon", "circle", "geocode", "altitude", "ceiling")}, ensure_ascii=False, sort_keys=True) for x in area if isinstance(x, dict)) if isinstance(area, list) else []}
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
            closure_only = set()
            candidates = dashboard_ids(rows, now, closure_only)
            ok_regions += 1
            log(f"NINA {label}: {len(candidates)} активных кандидатов")
            for identifier, provider in candidates:
                item = found.setdefault(identifier, {"regions": [], "active_regions": [], "provider": provider})
                if identifier not in closure_only and label not in item["active_regions"]:
                    item["active_regions"].append(label)
                if label not in item["regions"]:
                    item["regions"].append(label)
        except Exception as exc:
            errors += 1
            log(f"NINA {label}: ошибка получения данных ({type(exc).__name__})")
    for identifier, item in found.items():
        try:
            detail = fetch("/api31/warnings/" + quote(identifier, safe="") + ".json")
            alert = parse_detail(identifier, detail, item["regions"], item["provider"], now)
            if alert and alert.get("kind") not in ("allclear", "cancel"):
                alert["regions"] = item["active_regions"]
            if alert and alert["regions"]:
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
    if alert.get("kind") in ("cancel", "allclear") or not is_dwd(alert):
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


def short_period(alert):
    start, end = (alert[k].astimezone(TZ) for k in ("onset", "expires"))
    if start.date() == end.date():
        return start.strftime("%d.%m, %H:%M") + "–" + end.strftime("%H:%M")
    return start.strftime("%d.%m, %H:%M") + " — " + end.strftime("%d.%m, %H:%M")


def semantic_key(alert):
    """Deduplicate actual warning content, independent of CAP id and issue time."""
    def norm(s):
        return " ".join(str(s or "").casefold().split())
    def stamp(v):
        return v.astimezone(dt.timezone.utc).isoformat() if v else ""
    payload = [
        norm(alert.get("source")), norm(alert.get("provider")),
        norm(alert.get("headline")), norm(alert.get("event")), alert["severity"],
        stamp(alert.get("stable_onset", alert["onset"])), stamp(alert["expires"]),
        sorted(set(alert["regions"])), sorted(set(norm(x) for x in alert["areas"])),
        sorted(set(alert.get("area_codes", []))),
        norm(alert.get("instruction")), norm(alert.get("description")),
    ]
    if alert.get("kind") in ("cancel", "allclear"):
        payload.extend([alert["kind"], sorted(alert["references"])])
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def alert_block(alert, number=None, show_name=True):
    esc = html.escape
    level, rank = SEVERITY[alert["severity"]]
    known = hazard(alert)
    name = known[0] if known else alert["headline"]
    marker = {0: "🔴", 1: "🔴", 2: "🟡", 3: "⚠️"}[rank]
    heading = f"{esc(name)} — {level.lower()}" if show_name else level.lower().capitalize()
    rows = [f"{marker} <b>{heading}</b>",
            esc(region_text(alert)) + " · <b>" + short_period(alert) + "</b>"]
    explicit = local_area_text(alert)
    if explicit:
        rows.append("Указано: " + esc(explicit))
    rows.append('<a href="' + esc(alert["url"], quote=True) + '">Зона и рекомендации</a>')
    return "\n".join(rows)


def render_group(alerts):
    if not alerts:
        raise ValueError("Empty warning group")
    first = alerts[0]
    if first.get("kind") in ("cancel", "allclear"):
        label = "Отзыв предупреждения" if first["kind"] == "cancel" else "Официальный отбой предупреждения"
        area = "; ".join(first["areas"])[:350]
        return (f"<b>{label}</b>\n{html.escape(first['headline'])}\n"
                f"{html.escape(area)} · сообщение от <b>{format_time(first['sent'])}</b>\n"
                f'<a href="{html.escape(first["url"], quote=True)}">Официальное сообщение</a>', "cover:weather")
    rank = min(SEVERITY[a["severity"]][1] for a in alerts)
    all_dwd = all(is_dwd(a) for a in alerts)
    title = "⚠️ Предупреждение DWD" if all_dwd else "⚠️ Официальное предупреждение"
    names = [hazard(a)[0] if hazard(a) else a["headline"] for a in alerts]
    same_name = len(alerts) > 1 and len(set(names)) == 1
    if same_name:
        title += ": " + html.escape(names[0])
    blocks = [f"<b>{title}</b>"]
    if same_name and len({a["severity"] for a in alerts}) == 1:
        level, _ = SEVERITY[first["severity"]]
        blocks[0] += " · " + html.escape(level.lower())
        periods = {}
        for alert in alerts:
            period = short_period(alert)
            label = region_text(alert)
            explicit = local_area_text(alert)
            if explicit:
                label += " (" + explicit + ")"
            periods.setdefault(period, []).append((label, alert["url"]))
        for period, zones in periods.items():
            links = []
            for index, (label, url) in enumerate(zones, 1):
                if sum(name == label for name, _ in zones) > 1:
                    label += f" · зона {index}"
                links.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>')
            blocks.append(f"<b>{period}</b>\n" + " • ".join(links))
    else:
        blocks.extend(alert_block(a, show_name=not same_name) for a in alerts)
    blocks.append("Источник: " + html.escape("DWD / NINA" if all_dwd else alerts[0]["source"] + " / NINA") + ". Точные границы — по ссылкам.")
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


def check_alerts(tg, state, admin, preview, approval_mode=False):
    """First-stage monitor: alerts go to the administrator, never to the public channel."""
    alerts, complete = scan_alerts()
    if not preview:
        # Store only validated public notices, not incident or dispatch counts.
        stamp = dt.datetime.now(dt.timezone.utc).timestamp()
        archive = {k:v for k,v in state.get("digest_nina", {}).items()
                   if isinstance(v, dict) and v.get("last", 0) >= stamp-3*86400}
        for alert in alerts:
            if alert.get("kind") != "alert":
                continue
            key = alert["id"]
            prior = archive.get(key, {})
            archive[key] = {"url": alert["url"], "last": stamp,
                            "sent": alert["sent"].timestamp(),
                            "samples": [x for x in prior.get("samples", [])
                                        if x >= stamp-3*86400][-120:] + [stamp]}
        state["digest_nina"] = dict(sorted(archive.items(), key=lambda p:p[1]["last"])[-300:])
        state["digest_nina_scan"] = {"at": stamp, "complete": bool(complete)}
        save_state(state)
    seen = state.get("alert_seen", {})
    if not isinstance(seen, dict):
        raise ValueError("Invalid alert history")
    now = dt.datetime.now(dt.timezone.utc)
    # Retain version history for 30 days. Never infer all-clear from absence.
    seen = {key: value for key, value in seen.items()
            if as_time(value) and as_time(value) > now - dt.timedelta(days=30)}
    raw_signatures = state.get("alert_signatures", {})
    if not isinstance(raw_signatures, dict):
        raise ValueError("Invalid alert content history")
    signatures = {k: v for k, v in raw_signatures.items()
                  if as_time(v) and as_time(v) > now - dt.timedelta(days=30)}
    # Seed content history from already delivered versions still present in NINA.
    for alert in alerts:
        if alert["key"] in seen:
            signatures.setdefault(semantic_key(alert), seen[alert["key"]])
    sent = 0
    pending, queued = [], set()
    for alert in alerts:
        signature = semantic_key(alert)
        if alert["key"] in seen or signature in signatures or signature in queued or alert["expires"] <= now:
            continue
        pending.append(alert)
        queued.add(signature)
    for group in group_alerts(pending):
        group = [a for a in group if a["expires"] > dt.datetime.now(dt.timezone.utc)]
        if not group:
            continue
        text, image = render_group(group)
        from bayreuth_cards import alert_card
        image = alert_card(group, image, hazard, SEVERITY)
        prefix = "🧪 ТЕСТ\n\n" if preview else ""
        try:
            if approval_mode and not preview:
                from science_telegram import approval_buttons, public_buttons
                from science_sources import checkpoint_state
                pid = hashlib.sha256("|".join(sorted(semantic_key(a) for a in group)).encode()).hexdigest()[:24]
                if pid in state.setdefault("pending", {}):
                    continue
                source = group[0]["url"]
                draft = {"edition": "bayreuth24", "text": text, "image": image,
                         "link": source, "title": group[0]["headline"],
                         "event": "alert:" + pid, "source": group[0]["source"],
                         "topic": "alert", "created": now.timestamp(),
                         "alert_keys": [a["key"] for a in group],
                         "alert_expires": min(a["expires"].timestamp() for a in group),
                         "review_delivery": "uncertain"}
                state["pending"][pid] = draft
                for alert in group:
                    seen[alert["key"]] = now.isoformat()
                    signatures[semantic_key(alert)] = now.isoformat()
                state["alert_seen"], state["alert_signatures"] = seen, signatures
                checkpoint_state(state)
                result = tg.send(admin, text, image=image,
                                 buttons=approval_buttons(pid) + public_buttons(text, source))
                draft["review_delivery"] = "sent"
                draft["review_message_id"] = result["message_id"]
                checkpoint_state(state)
            else:
                tg.send(admin, prefix + text, image=image)
        except Exception as exc:
            log("NINA: ошибка отправки (" + type(exc).__name__ + ")")
            continue
        sent += len(group)
        if not preview:
            for alert in group:
                seen[alert["key"]] = now.isoformat()
                signatures[semantic_key(alert)] = now.isoformat()
            state["alert_seen"] = seen
            state["alert_signatures"] = signatures
            save_state(state)
    if not preview and signatures != raw_signatures:
        state["alert_seen"] = seen
        state["alert_signatures"] = signatures
        save_state(state)
    if not complete:
        log("NINA: проверка неполная; отсутствие сообщений не означает отсутствие опасности")
    return sent
