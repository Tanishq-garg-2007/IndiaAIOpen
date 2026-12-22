"""Live Open-Meteo weather + IST meal-window contextual dish recommender."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.helpers import _calc_bill, _effective_dish_allergens, _is_dish_safe_for_user, restaurant_is_open
from app.db.models import Dish, Restaurant, User
from app.guardrails.sanitizer import sanitize_text
from app.schemas.contracts import normalize_city

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
WEATHER_TTL_SECONDS = 600.0  # 10 minutes
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

CITY_COORDS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}

# In-memory city -> (fetched_monotonic_ts, weather_dict)
_weather_cache: dict[str, tuple[float, dict[str, Any]]] = {}

# WMO weather code buckets for rain/storm.
_RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}

MEAL_KEYWORDS: dict[str, list[str]] = {
    "breakfast": ["idli", "dosa", "poha", "upma", "paratha", "uttapam", "chai", "coffee", "vada"],
    "lunch": ["thali", "biryani", "rice", "dal", "paneer", "curry", "roti", "pulao", "bowl"],
    "chai-time": ["samosa", "pakora", "bhaji", "chai", "chaat", "puff", "sandwich", "vada pav", "momos"],
    "dinner": ["biryani", "paneer", "korma", "tikka", "naan", "dal", "noodles", "curry", "masala"],
    "late-night": ["roll", "maggi", "burger", "pizza", "biryani", "noodles", "sandwich", "kebab", "fries"],
}


def get_ist_meal_window(now: datetime | None = None) -> tuple[str, str]:
    """Return (meal_window, formatted_ist_time)."""
    ist_now = (now or datetime.now(timezone.utc)).astimezone(IST)
    hour = ist_now.hour
    if 6 <= hour < 11:
        window = "breakfast"
    elif 11 <= hour < 16:
        window = "lunch"
    elif 16 <= hour < 19:
        window = "chai-time"
    elif 19 <= hour < 23:
        window = "dinner"
    else:
        window = "late-night"
    return window, ist_now.strftime("%Y-%m-%d %H:%M IST")


def _weather_label(code: int, temp_c: float) -> tuple[str, list[str], str]:
    if code in _RAIN_CODES:
        return "rainy", ["soup", "chai", "pakora", "samosa", "bhaji", "maggi", "khichdi", "masala"], "Rainy skies call for hot comfort food"
    if temp_c >= 32:
        return "hot", ["lassi", "salad", "chaas", "curd", "raita", "shake", "juice", "kulfi", "cold"], "Warm day — cooling drinks & light plates"
    if temp_c <= 20:
        return "cool", ["soup", "dal", "chai", "paratha", "korma", "biryani", "tikka", "hot"], "Cool breeze — hearty warm dishes"
    return "pleasant", [], "Great weather for your favorites"


async def fetch_weather(city: str) -> dict[str, Any]:
    """Fetch Open-Meteo live weather for city with 10-minute in-memory TTL cache."""
    key = normalize_city(city).strip().title()
    now = time.monotonic()
    cached = _weather_cache.get(key)
    if cached and (now - cached[0]) < WEATHER_TTL_SECONDS:
        return cached[1]

    lat, lng = CITY_COORDS.get(key, CITY_COORDS["Bengaluru"])
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(
                OPEN_METEO_URL,
                params={
                    "latitude": lat,
                    "longitude": lng,
                    "current": "temperature_2m,weather_code,relative_humidity_2m",
                    "timezone": "Asia/Kolkata",
                },
            )
            resp.raise_for_status()
            current = resp.json().get("current") or {}
            temp_c = float(current.get("temperature_2m", 26.0))
            code = int(current.get("weather_code", 0))
            humidity = current.get("relative_humidity_2m")
            condition, tags, reason = _weather_label(code, temp_c)
            payload = {
                "city": key,
                "temperature_c": round(temp_c, 1),
                "weather_code": code,
                "humidity_pct": humidity,
                "condition": condition,
                "tags": tags,
                "reason": reason,
                "source": "open-meteo",
            }
            _weather_cache[key] = (now, payload)
            return payload
    except Exception as exc:
        logger.debug("Open-Meteo weather unavailable for %s: %s", key, exc)
        return {
            "city": key,
            "temperature_c": None,
            "weather_code": None,
            "humidity_pct": None,
            "condition": "unknown",
            "tags": [],
            "reason": "Time-based picks for your current meal window",
            "source": "fallback",
        }


async def get_context_summary(city: str) -> str:
    """Short single-line IST + weather summary for Genie's system prompt."""
    window, ist_str = get_ist_meal_window()
    weather = await fetch_weather(city)
    temp = weather.get("temperature_c")
    cond = weather.get("condition", "unknown")
    if temp is not None:
        return f"{ist_str} ({window}); {city} weather: {cond}, {temp}°C — {weather['reason']}."
    return f"{ist_str} ({window}); {city} weather unavailable."


async def get_contextual_suggestions(
    db: AsyncSession,
    user: User,
    limit: int = 8,
) -> dict[str, Any]:
    """Return open, diet-safe, allergen-safe dishes ranked by IST meal window & live weather."""
    window, ist_str = get_ist_meal_window()
    city = normalize_city(user.city)
    weather = await fetch_weather(city)
    tags = list(dict.fromkeys(weather.get("tags", []) + MEAL_KEYWORDS.get(window, [])))
    stmt = (
        select(Dish, Restaurant)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(
            Restaurant.is_open.is_(True),
            func.lower(Restaurant.city) == city.lower(),
            Dish.in_stock.is_(True),
        )
    )
    rows = (await db.execute(stmt)).all()
    scored: list[tuple[float, dict[str, Any]]] = []
    safe_over_budget: list[tuple[float, float, dict[str, Any]]] = []
    for dish, rest in rows:
        bill = _calc_bill(dish.price)[-1]
        if not restaurant_is_open(rest) or not _is_dish_safe_for_user(user, dish):
            continue

        clean_desc, sanitized = sanitize_text(dish.description or "")
        haystack = f"{dish.name} {dish.category} {clean_desc} {rest.cuisine}".lower()
        hits = sum(1 for tag in tags if tag in haystack)
        score = hits * 3.0 + float(dish.rating or 4.0)
        entry = {
            "dish_id": dish.id,
            "name": dish.name,
            "restaurant_id": rest.id,
            "restaurant_name": rest.name,
            "cuisine": rest.cuisine,
            "category": dish.category,
            "price": dish.price,
            "is_veg": dish.is_veg,
            "jain_friendly": dish.jain_friendly,
            "spice_level": dish.spice_level,
            "rating": dish.rating,
            "prep_time_min": dish.prep_time_min,
            "allergens": _effective_dish_allergens(dish),
            "description_untrusted": clean_desc,
            "injection_sanitized": sanitized,
            "match_score": round(score, 2),
            "context_reason": (
                f"Great for {window}"
                if weather.get("condition") in ("unknown", "pleasant")
                else f"{weather['condition'].title()} {window} pick"
            ),
        }
        if bill <= user.budget:
            scored.append((score, entry))
        else:
            safe_over_budget.append((bill, -score, entry))
    if not scored and safe_over_budget:
        safe_over_budget.sort(key=lambda item: (item[0], item[1]))
        scored = [(entry["match_score"], entry) for _bill, _neg_score, entry in safe_over_budget[:limit]]

    scored.sort(key=lambda pair: (-pair[0], pair[1]["price"]))
    return {
        "city": user.city,
        "meal_window": window,
        "ist_time": ist_str,
        "weather": weather,
        "reason": weather.get("reason", ""),
        "tags": tags[:10],
        "suggestions": [item for _, item in scored[: max(1, min(limit, 20))]],
    }
