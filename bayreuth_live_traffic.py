"""Archive observed A9/A70 traffic notices, never infer accident counts."""
import datetime as dt
import hashlib
import math
from urllib.parse import quote

import requests
from science_sources import UA, log, save_state

BASE = "https://verkehr.autobahn.de/o/autobahn"
# Editorial scope: 20 km around Bayreuth, not all of A9 or A70.
CENTER = (49.9456, 11.5713)
RADIUS_KM = 20
ROADS = ("A9", "A70")
TYPES = ("warning", "closure")


def nearby(coordinate):
    try:
        lat, lon = float(coordinate["lat"]), float(coordinate["long"])
        if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
            return False
    except (TypeError, KeyError, ValueError):
        return False
    a, b = map(math.radians, CENTER)
    x, y = map(math.radians, (lat, lon))
    h = math.sin((x-a)/2)**2 + math.cos(a)*math.cos(x)*math.sin((y-b)/2)**2
    return 6371 * 2 * math.asin(min(1, math.sqrt(h))) <= RADIUS_KM


def parse(payload, road, kind, now):
    if not isinstance(payload, dict) or not isinstance(payload.get(kind), list):
        raise ValueError("Unexpected Autobahn schema")
    result = {}
    for item in payload[kind]:
        if not isinstance(item, dict) or item.get("future") is True or not nearby(item.get("coordinate")):
            continue
        identifier = item.get("identifier")
        if not isinstance(identifier, str) or not identifier or len(identifier) > 400:
            continue
        key = hashlib.sha256((road + "|" + kind + "|" + identifier).encode()).hexdigest()
        result[key] = {"road": road, "kind": kind, "first": now, "last": now,
                       "url": BASE + "/details/" + kind + "/" + quote(identifier, safe=""),
                       "samples": [now]}
    return result


def observe_traffic(state, now=None, fetch=requests.get):
    now = now or dt.datetime.now(dt.timezone.utc)
    ts = now.timestamp()
    old = state.setdefault("digest_traffic", {})
    archive = {k:v for k,v in old.items() if isinstance(v, dict) and
               isinstance(v.get("last"), (float,int)) and v["last"] >= ts-3*86400}
    succeeded = 0
    for road in ROADS:
        for kind in TYPES:
            try:
                response = fetch(f"{BASE}/{road}/services/{kind}",
                                 headers={"User-Agent": UA}, timeout=(4, 8))
                response.raise_for_status()
                if response.status_code == 204:
                    rows = {}
                else:
                    rows = parse(response.json(), road, kind, ts)
                for key, row in rows.items():
                    if key in archive:
                        row["first"] = archive[key]["first"]
                        row["samples"] = [s for s in archive[key].get("samples", []) if s >= ts-3*86400][-120:] + [ts]
                    archive[key] = row
                succeeded += 1
            except Exception as exc:
                log(f"Autobahn {road}/{kind}: {type(exc).__name__}")
    state["digest_traffic"] = dict(sorted(archive.items(), key=lambda p:p[1]["last"])[-500:])
    state["digest_traffic_scan"] = {"at":ts,"ok":succeeded,"expected":len(ROADS)*len(TYPES)}
    save_state(state)
    log(f"Autobahn: {succeeded}/{len(ROADS)*len(TYPES)} источников доступны")
