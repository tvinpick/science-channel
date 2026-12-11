"""Bayreuth morning forecast, independent of Gemini.

Open-Meteo free API is for non-commercial use only.
"""
import datetime as dt
import math
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests
from bot.alerts import is_dwd, hazard

TZ = ZoneInfo("Europe/Berlin")
API = "https://api.open-meteo.com/v1/forecast"
# Fixed public city reference point, not the user's location.
LAT, LON = 49.949402, 11.599562
HOURLY = ("temperature_2m", "apparent_temperature", "precipitation_probability",
          "wind_speed_10m", "wind_gusts_10m")
DAILY = ("weather_code", "temperature_2m_min", "temperature_2m_max",
         "precipitation_probability_max", "sunrise", "sunset")
CODES = {0:"Ясно", 1:"Преимущественно ясно", 2:"Переменная облачность", 3:"Пасмурно",
         45:"Туман", 48:"Туман с изморозью", 51:"Слабая морось", 53:"Морось",
         55:"Сильная морось", 56:"Слабая ледяная морось", 57:"Сильная ледяная морось",
         61:"Небольшой дождь", 63:"Дождь", 65:"Сильный дождь",
         66:"Ледяной дождь, гололёд", 67:"Сильный ледяной дождь, гололёд",
         71:"Небольшой снег", 73:"Снег", 75:"Сильный снегопад", 77:"Снежная крупа",
         80:"Временами небольшой дождь", 81:"Временами дождь", 82:"Ливни", 85:"Временами снег",
         86:"Временами сильный снег", 95:"Гроза", 96:"Гроза с градом", 99:"Гроза с сильным градом"}
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")


def forecast_due(now, state):
    local = now.astimezone(TZ)
    return (dt.time(6, 30) <= local.time() < dt.time(10)
            and state.get("weather_last_date") != local.date().isoformat())


def forecast_params(day):
    return {"latitude": LAT, "longitude": LON, "timezone": "Europe/Berlin",
            "hourly": ",".join(HOURLY), "daily": ",".join(DAILY),
            "temperature_unit": "celsius", "wind_speed_unit": "kmh",
            "start_date": day.isoformat(), "end_date": (day + dt.timedelta(days=3)).isoformat()}


def load_forecast(day):
    r = requests.get(API, params=forecast_params(day), timeout=(5, 15),
                     headers={"User-Agent": "Bayreuth24/1.0", "Accept": "application/json"})
    r.raise_for_status()
    return r.json()


def num(value, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        return None
    return value


def fmt(value, suffix="", signed=False):
    if value is None:
        return "н/д"
    n = round(value)
    return (f"{n:+d}" if signed and n else str(n)) + suffix


def series_value(data, key, index, low, high):
    values = data.get(key)
    if not isinstance(values, list) or index < 0 or index >= len(values):
        return None
    return num(values[index], low, high)


def sun_time(data, key, index, day):
    values = data.get(key)
    if not isinstance(values, list) or index >= len(values):
        return "н/д"
    try:
        value = dt.datetime.fromisoformat(values[index])
        if value.date() == day:
            return value.strftime("%H:%M")
    except (ValueError, TypeError):
        pass
    return "н/д"


def render_forecast(data, now, warnings=None):
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError("Invalid forecast response")
    local = now.astimezone(TZ)
    day = local.date()
    lat = num(data.get("latitude"), -90, 90)
    lon = num(data.get("longitude"), -180, 180)
    if lat is None or lon is None or abs(lat-LAT) > .25 or abs(lon-LON) > .25:
        raise ValueError("Forecast location mismatch")
    if data.get("timezone") not in ("Europe/Berlin", "CET", "CEST"):
        raise ValueError("Forecast timezone mismatch")
    hourly, daily = data.get("hourly"), data.get("daily")
    if not isinstance(hourly, dict) or not isinstance(daily, dict):
        raise ValueError("Missing forecast series")
    htimes, dates = hourly.get("time"), daily.get("time")
    if not isinstance(htimes, list) or not isinstance(dates, list) or day.isoformat() not in dates:
        raise ValueError("Missing today's forecast")
    i = dates.index(day.isoformat())
    low = series_value(daily, "temperature_2m_min", i, -80, 65)
    high = series_value(daily, "temperature_2m_max", i, -80, 65)
    if low is None or high is None or low > high:
        raise ValueError("Invalid daily temperature")
    code = series_value(daily, "weather_code", i, 0, 99)
    # Суточный максимум часто приходится на ночь (тёплый воздух в 0–3 часа), а не на день.
    # В заголовке — диапазон с 7 до 22 часов, чтобы он совпадал с «утро/день/вечер».
    waking = [series_value(hourly, "temperature_2m", j, -80, 65) for j, stamp in enumerate(htimes)
              if isinstance(stamp, str) and stamp.startswith(day.isoformat() + "T") and 7 <= int(stamp[11:13]) <= 22]
    waking = [t for t in waking if t is not None]
    night_note = ""
    if len(waking) >= 8:
        if round(high) - round(max(waking)) >= 2:
            night_note = f"Ночью до {fmt(high, '°C', True)}, днём прохладнее."
        elif round(min(waking)) - round(low) >= 2:
            night_note = f"Ночью до {fmt(low, '°C', True)}."
        low, high = min(waking), max(waking)
    rows = [f"🌦 <b>Погода в Байройте — {day:%d.%m.%Y}</b>",
            f"{CODES.get(code, 'Погодные условия не уточнены')}. <b>{fmt(low, '°', True)}…{fmt(high, '°C', True)}</b>"
            + (f"\n{night_note}" if night_note else "")]
    periods = []
    gusts = []
    for label, hour in (("Утро", 8), ("День", 14), ("Вечер", 20)):
        key = f"{day.isoformat()}T{hour:02d}:00"
        if key not in htimes:
            continue
        j = htimes.index(key)
        temp = series_value(hourly, "temperature_2m", j, -80, 65)
        if temp is None:
            continue
        rain = series_value(hourly, "precipitation_probability", j, 0, 100)
        feels = series_value(hourly, "apparent_temperature", j, -100, 80)
        line = f"<b>{label}:</b> {fmt(temp, '°C', True)}"
        if feels is not None and abs(temp-feels) >= 4:
            line += f" (ощущается {fmt(feels, '°', True)})"
        if rain is not None:
            line += f" · {fmt(rain, '%')} осадки"
        periods.append(line)
    if not periods:
        raise ValueError("No valid hourly temperatures")
    rows.append("\n".join(periods))
    # Only highlight unusually strong forecast gusts, not routine wind.
    for j, stamp in enumerate(htimes):
        if isinstance(stamp, str) and stamp.startswith(day.isoformat() + "T"):
            gust = series_value(hourly, "wind_gusts_10m", j, 0, 400)
            if gust is not None:
                gusts.append(gust)
    if gusts and max(gusts) >= 50:
        rows.append("Порывы ветра до " + fmt(max(gusts), " км/ч"))
    future = []
    for offset in range(1, 4):
        date = day + dt.timedelta(days=offset)
        if date.isoformat() not in dates:
            continue
        k = dates.index(date.isoformat())
        mn = series_value(daily, "temperature_2m_min", k, -80, 65)
        mx = series_value(daily, "temperature_2m_max", k, -80, 65)
        if mn is None or mx is None or mn > mx:
            continue
        wc = series_value(daily, "weather_code", k, 0, 99)
        future.append(f"{date:%d.%m} ({WEEKDAYS[date.weekday()]}): {fmt(mn, '°', True)}…{fmt(mx, '°', True)}, "
                      f"{CODES.get(wc, 'условия не уточнены').lower()}")
    if future:
        rows.append("<b>Следующие 3 дня</b>\n" + "\n".join(future))
    nina = '<a href="https://warnung.bund.de/">NINA — зоны и сроки</a>'
    if warnings is not None:
        alerts, complete = warnings
        active = [a for a in alerts if is_dwd(a) and a.get("kind") not in ("allclear", "cancel") and a["expires"] > now]
        if active:
            names = []
            for alert in active:
                known = hazard(alert)
                label = known[0].lower() if known else "другие погодные опасности"
                if known and known[1] == "ice":
                    label = "гололёд / скользкие дороги"
                if label not in names:
                    names.append(label)
            rows.append("⚠️ <b>DWD:</b> " + "; ".join(names) + ". " + nina + ".")
        if not complete:
            rows.append("⚠️ Проверка предупреждений неполная. " + nina + ".")
    else:
        rows.append("⚠️ Статус предупреждений не проверен. " + nina + ".")
    rows.append(f'Источник прогноза: <a href="https://open-meteo.com/">Open-Meteo.com</a> · {local:%H:%M}\n#Байройт24 #Погода')
    return "\n\n".join(rows)
