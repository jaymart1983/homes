"""Weather via Open-Meteo (free, no API key, CORS-friendly). ~1h in-memory cache.
Feeds the dashboard strip and the AI weekend-planner (good-weather trip picks)."""
from __future__ import annotations

import time

import httpx

_cache: dict = {}     # (lat2,lng2) -> (ts, data)
_TTL = 3600

# WMO weather codes → (label, emoji)
_CODE = {
    0: ("Clear", "☀️"), 1: ("Mainly clear", "🌤️"), 2: ("Partly cloudy", "⛅"), 3: ("Overcast", "☁️"),
    45: ("Fog", "🌫️"), 48: ("Rime fog", "🌫️"),
    51: ("Light drizzle", "🌦️"), 53: ("Drizzle", "🌦️"), 55: ("Heavy drizzle", "🌧️"),
    56: ("Freezing drizzle", "🌧️"), 57: ("Freezing drizzle", "🌧️"),
    61: ("Light rain", "🌦️"), 63: ("Rain", "🌧️"), 65: ("Heavy rain", "🌧️"),
    66: ("Freezing rain", "🌧️"), 67: ("Freezing rain", "🌧️"),
    71: ("Light snow", "🌨️"), 73: ("Snow", "🌨️"), 75: ("Heavy snow", "❄️"), 77: ("Snow grains", "🌨️"),
    80: ("Showers", "🌦️"), 81: ("Showers", "🌧️"), 82: ("Violent showers", "⛈️"),
    85: ("Snow showers", "🌨️"), 86: ("Snow showers", "❄️"),
    95: ("Thunderstorm", "⛈️"), 96: ("Thunderstorm w/ hail", "⛈️"), 99: ("Thunderstorm w/ hail", "⛈️"),
}


def _label(code):
    try:
        return _CODE.get(int(code), ("—", "🌡️"))
    except (TypeError, ValueError):
        return ("—", "🌡️")


async def forecast(lat: float, lng: float, days: int = 5) -> dict:
    key = (round(lat, 2), round(lng, 2), days)
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    params = {
        "latitude": lat, "longitude": lng,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "current": "temperature_2m,weather_code",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph",
        "precipitation_unit": "inch", "timezone": "auto", "forecast_days": days,
    }
    async with httpx.AsyncClient(timeout=12.0) as c:
        r = await c.get("https://api.open-meteo.com/v1/forecast", params=params)
        r.raise_for_status()
        j = r.json()
    cur = j.get("current") or {}
    cl, ce = _label(cur.get("weather_code"))
    daily = j.get("daily") or {}
    dates = daily.get("time") or []
    out = []
    for i, d in enumerate(dates):
        lbl, emoji = _label((daily.get("weather_code") or [None])[i])
        g = lambda k: (daily.get(k) or [None] * len(dates))[i]
        out.append({"date": d, "label": lbl, "emoji": emoji,
                    "hi": g("temperature_2m_max"), "lo": g("temperature_2m_min"),
                    "precip": g("precipitation_probability_max")})
    data = {"current": {"temp": cur.get("temperature_2m"), "label": cl, "emoji": ce},
            "days": out, "lat": lat, "lng": lng}
    _cache[key] = (now, data)
    return data
