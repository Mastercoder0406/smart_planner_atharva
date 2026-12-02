"""weather.py - one cached current-conditions lookup per area (NOT segment-level or forecast weather)."""
import time
import requests

_CACHE = {}
_WET = {"Rain", "Drizzle", "Thunderstorm"}


def routing_condition(main):
    """OpenWeather 'main' -> the label the cost tables use: Rain / Snow / Clear / Unknown.
    Unknown is NOT assumed wet or dry: no weather penalty is applied."""
    if main in _WET:
        return "Rain"
    if main == "Snow":
        return "Snow"
    if main in (None, "", "Unknown"):
        return "Unknown"
    return "Clear"


def fetch_weather(api_key, lat, lng, ttl=600, timeout=8, http=requests, now=None):
    """Returns {'condition': raw OpenWeather main or 'Unknown', 'status': 'ok'|'no_api_key'|'unavailable'}.
    Cached ~10 min per 0.01 deg cell, so the 3 per-mode route requests share one API call."""
    now = time.time() if now is None else now
    if not api_key:
        return {"condition": "Unknown", "status": "no_api_key"}
    key = (round(lat, 2), round(lng, 2))
    hit = _CACHE.get(key)
    if hit and now - hit[0] < hit[1]:
        return hit[2]
    try:
        r = http.get("https://api.openweathermap.org/data/2.5/weather",
                     params={"lat": lat, "lon": lng, "appid": api_key}, timeout=timeout)
        data = r.json()
        if str(data.get("cod")) != "200":
            raise ValueError(data.get("message", "weather error"))
        res = {"condition": data["weather"][0]["main"], "status": "ok", "place": data.get("name")}
        _CACHE[key] = (now, ttl, res)
    except Exception:
        res = {"condition": "Unknown", "status": "unavailable"}
        _CACHE[key] = (now, 60, res)          # failures are retried after 60 s
    return res
