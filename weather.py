"""
Weather Agent — fetches Plano TX forecast from Open-Meteo (free, no API key).
Used by the assistant to answer weather questions relevant to outdoor volleyball.
"""

import httpx
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

# Plano, TX coordinates
LAT = 33.0198
LON = -96.6989
TIMEZONE = "America/Chicago"

# WMO weather codes → human readable
WMO_CODES = {
    0: "☀️ Clear sky",        1: "🌤️ Mainly clear",
    2: "⛅ Partly cloudy",    3: "☁️ Overcast",
    45: "🌫️ Foggy",           48: "🌫️ Foggy",
    51: "🌦️ Light drizzle",   53: "🌦️ Drizzle",      55: "🌧️ Heavy drizzle",
    61: "🌧️ Light rain",      63: "🌧️ Rain",          65: "🌧️ Heavy rain",
    71: "🌨️ Light snow",      73: "🌨️ Snow",          75: "🌨️ Heavy snow",
    80: "🌦️ Light showers",   81: "🌧️ Showers",       82: "⛈️ Heavy showers",
    95: "⛈️ Thunderstorm",    96: "⛈️ Thunderstorm",  99: "⛈️ Thunderstorm",
}

# Typical game time slots
GAME_SLOTS = {
    "morning":   (9,  11),   # 9–11 AM (Saturday outdoor)
    "afternoon": (13, 15),   # 1–3 PM
    "evening":   (18, 21),   # 6–9 PM (weeknight indoor/outdoor)
    "default":   (17, 21),   # 5–9 PM (general)
}


async def fetch_forecast() -> dict:
    """Fetch 7-day hourly forecast for Plano TX from Open-Meteo."""
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={LAT}&longitude={LON}"
        "&hourly=temperature_2m,precipitation_probability,"
        "windspeed_10m,weathercode,uv_index,apparent_temperature"
        "&temperature_unit=fahrenheit"
        "&wind_speed_unit=mph"
        f"&timezone={TIMEZONE.replace('/', '%2F')}"
        "&forecast_days=7"
    )
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()


def _get_slot_hours(query: str) -> tuple[int, int]:
    """Detect which time slot the query refers to."""
    q = query.lower()
    if any(w in q for w in ["morning", "утро", "утром", "10am", "11am", "10 am"]):
        return GAME_SLOTS["morning"]
    if any(w in q for w in ["afternoon", "день", "днём", "1pm", "2pm", "3pm"]):
        return GAME_SLOTS["afternoon"]
    if any(w in q for w in ["evening", "вечер", "вечером", "7pm", "8pm", "6pm", "7 pm", "8 pm"]):
        return GAME_SLOTS["evening"]
    return GAME_SLOTS["default"]


def _get_target_date(query: str) -> datetime | None:
    """Try to extract a day reference from the query."""
    from datetime import date
    today = datetime.now()
    q = query.lower()

    days_map = {
        "today": 0, "сегодня": 0,
        "tomorrow": 1, "завтра": 1,
        "monday": None, "tuesday": None, "wednesday": None,
        "thursday": None, "friday": None, "saturday": None, "sunday": None,
        "понедельник": None, "вторник": None, "среда": None,
        "четверг": None, "пятница": None, "суббота": None, "воскресенье": None,
    }
    weekday_map = {
        "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
        "friday": 4, "saturday": 5, "sunday": 6,
        "понедельник": 0, "вторник": 1, "среда": 2, "четверг": 3,
        "пятница": 4, "суббота": 5, "воскресенье": 6,
    }

    for word, delta in days_map.items():
        if word in q:
            if delta is not None:
                return today + timedelta(days=delta)
            else:
                target_wd = weekday_map[word]
                days_ahead = (target_wd - today.weekday()) % 7
                if days_ahead == 0:
                    days_ahead = 7
                return today + timedelta(days=days_ahead)
    return today  # default to today


def extract_slot_data(forecast: dict, target_date: datetime, hour_start: int, hour_end: int) -> list[dict]:
    """Extract hourly data for a specific date and time window."""
    times  = forecast["hourly"]["time"]
    temps  = forecast["hourly"]["temperature_2m"]
    feels  = forecast["hourly"]["apparent_temperature"]
    precip = forecast["hourly"]["precipitation_probability"]
    wind   = forecast["hourly"]["windspeed_10m"]
    codes  = forecast["hourly"]["weathercode"]
    uv     = forecast["hourly"].get("uv_index", [0]*len(times))

    target_str = target_date.strftime("%Y-%m-%d")
    slots = []

    for i, t in enumerate(times):
        if not t.startswith(target_str):
            continue
        hour = int(t[11:13])
        if hour_start <= hour < hour_end:
            slots.append({
                "time":   t,
                "hour":   hour,
                "temp":   temps[i],
                "feels":  feels[i],
                "precip": precip[i],
                "wind":   wind[i],
                "code":   codes[i],
                "uv":     uv[i] if i < len(uv) else 0,
                "desc":   WMO_CODES.get(codes[i], "Unknown"),
            })

    return slots


def format_slot_summary(slots: list[dict], target_date: datetime) -> str:
    """Format slot data into a readable weather summary."""
    if not slots:
        return "No forecast data available for that time."

    date_str = target_date.strftime("%A, %B %d")
    avg_temp   = sum(s["temp"]   for s in slots) / len(slots)
    avg_feels  = sum(s["feels"]  for s in slots) / len(slots)
    max_precip = max(s["precip"] for s in slots)
    avg_wind   = sum(s["wind"]   for s in slots) / len(slots)
    max_uv     = max(s["uv"]     for s in slots)
    conditions = list(dict.fromkeys(s["desc"] for s in slots))  # unique, ordered

    # Volleyball suitability rating
    if max_precip >= 60 or any(c in WMO_CODES.get(s["code"], "") for s in slots
                                for c in ["storm", "heavy rain", "snow"]):
        suitability = "❌ Not suitable for outdoor play"
    elif max_precip >= 30 or avg_wind >= 20:
        suitability = "⚠️ Marginal — monitor closer to game time"
    elif avg_temp > 95:
        suitability = "🌡️ Very hot — bring water, consider indoor"
    elif avg_temp < 45:
        suitability = "🥶 Cold — dress warm, consider indoor"
    else:
        suitability = "✅ Good conditions for outdoor volleyball"

    hour_start = slots[0]["hour"]
    hour_end   = slots[-1]["hour"] + 1
    time_range = f"{hour_start}:00–{hour_end}:00"

    lines = [
        f"🌤️ **{date_str}** ({time_range})",
        f"🌡️ {avg_temp:.0f}°F (feels {avg_feels:.0f}°F)",
        f"💨 Wind: {avg_wind:.0f} mph",
        f"🌧️ Rain chance: {max_precip:.0f}%",
    ]
    if max_uv > 0:
        lines.append(f"☀️ UV index: {max_uv:.0f}")
    lines.append(f"Sky: {' → '.join(conditions[:3])}")
    lines.append(f"\n{suitability}")

    return "\n".join(lines)


async def get_weather_for_query(query: str) -> str:
    """
    Main entry point — fetch and format weather for a natural language query.
    Returns a formatted weather summary string.
    """
    try:
        target_date = _get_target_date(query)
        hour_start, hour_end = _get_slot_hours(query)
        forecast = await fetch_forecast()
        slots    = extract_slot_data(forecast, target_date, hour_start, hour_end)
        return format_slot_summary(slots, target_date)
    except httpx.RequestError as e:
        logger.error(f"Weather fetch error (RequestError): {type(e).__name__}: {e}")
        return f"⚠️ Could not reach weather service: {type(e).__name__}: {e}"
    except httpx.HTTPStatusError as e:
        logger.error(f"Weather HTTP error: {e.response.status_code}: {e}")
        return f"⚠️ Weather API error: {e.response.status_code}"
    except Exception as e:
        import traceback
        logger.error(f"Weather error: {type(e).__name__}: {e}\n{traceback.format_exc()}")
        return f"⚠️ Weather error: {type(e).__name__}: {e}"


async def get_week_outlook() -> str:
    """Return a volleyball-focused 7-day outlook for the week."""
    try:
        forecast = await fetch_forecast()
        times    = forecast["hourly"]["time"]
        temps    = forecast["hourly"]["temperature_2m"]
        precip   = forecast["hourly"]["precipitation_probability"]
        wind     = forecast["hourly"]["windspeed_10m"]
        codes    = forecast["hourly"]["weathercode"]

        # Check each day 6-9pm slot
        days_seen = {}
        for i, t in enumerate(times):
            date_part = t[:10]
            hour = int(t[11:13])
            if 18 <= hour < 21:
                if date_part not in days_seen:
                    days_seen[date_part] = []
                days_seen[date_part].append({
                    "temp": temps[i], "precip": precip[i],
                    "wind": wind[i], "code": codes[i],
                })

        lines = ["📅 **7-Day Evening Outlook for Plano TX** (6–9 PM)\n"]
        for date_str, slots in list(days_seen.items())[:7]:
            dt       = datetime.strptime(date_str, "%Y-%m-%d")
            day_name = dt.strftime("%a %b %d")
            avg_temp = sum(s["temp"] for s in slots) / len(slots)
            max_prec = max(s["precip"] for s in slots)
            avg_wind = sum(s["wind"] for s in slots) / len(slots)
            desc     = WMO_CODES.get(slots[0]["code"], "")

            if max_prec >= 50:
                icon = "🌧️"
            elif max_prec >= 25 or avg_wind >= 20:
                icon = "⚠️"
            else:
                icon = "✅"

            lines.append(
                f"{icon} **{day_name}**: {avg_temp:.0f}°F, "
                f"rain {max_prec:.0f}%, wind {avg_wind:.0f}mph  {desc}"
            )

        return "\n".join(lines)
    except Exception as e:
        logger.error(f"Week outlook error: {e}")
        return "⚠️ Could not fetch weekly outlook."
