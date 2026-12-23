"""Read the supplied restaurant and dish dataset and backfill catalog metadata."""

from __future__ import annotations

import csv
import json
import re
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Dish, Restaurant

_SEED_NAMESPACE = uuid.UUID("a3d1f0a6-6e7b-4f88-9b77-7f1a4d2c9e10")

_COURSE_PATTERNS = (
    ("Desserts", re.compile(r"\b(?:gulab jamun|jalebi|rasgulla|rasmalai|kheer|halwa|kulfi|ice cream|brownie|cake|payasam|rabri|sandesh|shrikhand|peda|modak|laddoo|laddu|barfi)\b", re.I)),
    ("Breads", re.compile(r"\b(?:naan|roti|chapati|paratha|kulcha|bhatura|puri)\b", re.I)),
    ("Beverages", re.compile(r"\b(?:lassi|chai|coffee|juice|lemonade|chaas)\b", re.I)),
)


def _catalog_course(name: str, cuisine: str) -> str:
    if cuisine.casefold() == "desserts":
        return "Desserts"
    for course, pattern in _COURSE_PATTERNS:
        if pattern.search(name):
            return course
    return "Mains"

CITY_COORDS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}


def _parse_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in {"1", "true", "yes", "y"}
    return default


def _first_value(row: dict[str, Any], *keys: str) -> Any:
    """Return the first present, non-None, non-empty value for alias keys (preserving 0/False)."""
    for key in keys:
        if key in row and row[key] is not None and row[key] != "":
            return row[key]
    return None


def _extract_coords(
    row: dict[str, Any],
    lat_default: float,
    lng_default: float,
) -> tuple[float, float]:
    """Read lat/lng from top-level fields or nested location dict/JSON object."""
    loc = row.get("location")
    if isinstance(loc, str) and loc.strip().startswith("{"):
        try:
            loc = json.loads(loc)
        except json.JSONDecodeError:
            loc = None
    loc_dict = loc if isinstance(loc, dict) else {}

    lat_raw = _first_value(row, "lat", "latitude")
    if lat_raw is None:
        lat_raw = _first_value(loc_dict, "lat", "latitude")
    lng_raw = _first_value(row, "lng", "lon", "longitude")
    if lng_raw is None:
        lng_raw = _first_value(loc_dict, "lng", "lon", "longitude")

    return (
        float(lat_raw) if lat_raw is not None else lat_default,
        float(lng_raw) if lng_raw is not None else lng_default,
    )


def _parse_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip().lower() for x in val if str(x).strip()]
    if isinstance(val, str) and val.strip():
        text = val.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return [str(x).strip().lower() for x in parsed if str(x).strip()]
            except json.JSONDecodeError:
                pass
        return [p.strip().lower() for p in re.split(r"[,;]", text) if p.strip()]
    return []


def _read_records(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [r for r in raw if isinstance(r, dict)]
        if isinstance(raw, dict):
            for key in ("restaurants", "dishes", "items", "data"):
                if isinstance(raw.get(key), list):
                    return [r for r in raw[key] if isinstance(r, dict)]
        return []
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8", newline="") as fh:
            return [dict(row) for row in csv.DictReader(fh)]
    return []


async def _load_from_data_dir(session: AsyncSession, data_dir: Path) -> dict[str, int] | None:
    if not data_dir.exists() or not data_dir.is_dir():
        return None

    r_file = next((data_dir / n for n in ("restaurants.json", "restaurants.csv") if (data_dir / n).exists()), None)
    d_file = next((data_dir / n for n in ("dishes.json", "dishes.csv") if (data_dir / n).exists()), None)
    if not r_file or not d_file:
        return None

    r_rows = _read_records(r_file)
    d_rows = _read_records(d_file)
    if not r_rows or not d_rows:
        return None

    existing_r_ids = set((await session.execute(select(Restaurant.id))).scalars().all())
    existing_d_ids = set((await session.execute(select(Dish.id))).scalars().all())
    cuisine_by_rest: dict[str, str] = {
        rid: cuisine
        for rid, cuisine in (await session.execute(select(Restaurant.id, Restaurant.cuisine))).all()
        if cuisine
    }
    restaurants_added = 0
    dishes_added = 0
    valid_r_ids = set(existing_r_ids)

    _PRICE_BAND_AVG = {1: 200.0, 2: 350.0, 3: 550.0, 4: 800.0}
    dish_prep_by_rest: dict[str, list[int]] = {}
    for d in d_rows:
        rid = str(d.get("restaurant_id") or "")
        pv = _first_value(d, "prep_time_min", "prep_minutes", "prep_time")
        if rid and pv is not None:
            dish_prep_by_rest.setdefault(rid, []).append(int(float(pv)))

    for idx, row in enumerate(r_rows):
        city = str(row.get("city") or "Bengaluru")
        lat_default, lng_default = CITY_COORDS.get(city, CITY_COORDS["Bengaluru"])
        r_id = str(row.get("id") or uuid.uuid5(_SEED_NAMESPACE, f"ext-r-{idx}-{row.get('name', '')}"))
        cuisine_val = str(row.get("cuisine") or "North Indian")
        cuisine_by_rest[r_id] = cuisine_val
        valid_r_ids.add(r_id)
        if r_id in existing_r_ids:
            continue
        prep_raw = _first_value(row, "prep_time_min", "prep_minutes", "prep_time")
        if prep_raw is None and r_id in dish_prep_by_rest:
            prep_val = round(sum(dish_prep_by_rest[r_id]) / len(dish_prep_by_rest[r_id]))
        else:
            prep_val = int(float(prep_raw if prep_raw is not None else 25))
        open_raw = _first_value(row, "is_open", "open")
        price_band_raw = row.get("price_band")
        avg_price_raw = row.get("avg_price")
        if avg_price_raw is not None:
            avg_price = float(avg_price_raw)
        elif price_band_raw is not None:
            avg_price = _PRICE_BAND_AVG.get(int(float(price_band_raw)), 350.0)
        else:
            avg_price = 350.0
        lat, lng = _extract_coords(row, lat_default, lng_default)
        session.add(
            Restaurant(
                id=r_id,
                name=str(row.get("name") or f"Restaurant {idx + 1}"),
                city=city,
                cuisine=str(row.get("cuisine") or "North Indian"),
                rating=float(row.get("rating") or 4.1),
                prep_time_min=prep_val,
                is_open=_parse_bool(open_raw, True),
                open_hours=str(row.get("open_hours") or "").strip() or None,
                avg_price=avg_price,
                lat=lat,
                lng=lng,
                description=str(row.get("description") or ""),
            )
        )
        restaurants_added += 1

    await session.flush()

    for idx, row in enumerate(d_rows):
        restaurant_id = str(row.get("restaurant_id") or "")
        if restaurant_id not in valid_r_ids:
            continue
        d_id = str(row.get("id") or uuid.uuid5(_SEED_NAMESPACE, f"ext-d-{idx}-{row.get('name', '')}"))
        if d_id in existing_d_ids:
            continue
        veg_type = str(row.get("veg_type") or "").strip().lower()
        if veg_type == "veg":
            is_veg, contains_egg = True, False
        elif veg_type == "egg":
            is_veg, contains_egg = False, True
        elif veg_type == "nonveg":
            is_veg, contains_egg = False, False
        else:
            is_veg = _parse_bool(_first_value(row, "is_veg", "veg"), True)
            contains_egg = _parse_bool(_first_value(row, "contains_egg", "egg"), False)
        jain_raw = _first_value(row, "jain_friendly", "jain")
        spice_raw = _first_value(row, "spice_level", "spice")
        spice_num = int(float(spice_raw if spice_raw is not None else 1))
        spice_level = max(0, min(5, spice_num))
        prep_raw = _first_value(row, "prep_time_min", "prep_minutes", "prep_time")
        stock_raw = _first_value(row, "in_stock", "stock")
        session.add(
            Dish(
                id=d_id,
                restaurant_id=restaurant_id,
                name=str(row.get("name") or f"Dish {idx + 1}"),
                category=str(row.get("category") or "").strip() or _catalog_course(
                    str(row.get("name") or ""), cuisine_by_rest.get(restaurant_id, ""),
                ),
                price=float(row.get("price") or 200.0),
                is_veg=is_veg,
                jain_friendly=_parse_bool(jain_raw, False),
                contains_egg=contains_egg,
                spice_level=spice_level,
                allergens=_parse_list(row.get("allergens")),
                prep_time_min=int(float(prep_raw if prep_raw is not None else 20)),
                rating=float(row.get("rating") or 4.0),
                in_stock=_parse_bool(stock_raw, True),
                description=str(row.get("description") or ""),
            )
        )
        dishes_added += 1

    await session.commit()
    return {
        "restaurants": restaurants_added,
        "dishes": dishes_added,
        "source_data_dir": 1,
    }


def _official_data_has_r001(data_dir: Path) -> bool:
    r_file = data_dir / "restaurants.json"
    if not r_file.exists():
        return False
    has_dishes = any((data_dir / n).exists() for n in ("dishes.json", "dishes.csv"))
    if not has_dishes:
        return False
    r_rows = _read_records(r_file)
    return any(str(row.get("id") or "") == "R001" for row in r_rows)


async def _backfill_official_courses_and_hours(session: AsyncSession, data_dir: Path) -> None:
    missing_hours = await session.scalar(
        select(Restaurant.id).where(Restaurant.open_hours.is_(None)).limit(1)
    )
    if missing_hours is None:
        return
    official_hours = {
        str(row["id"]): str(row.get("open_hours") or "").strip()
        for row in _read_records(data_dir / "restaurants.json") if row.get("id")
    }
    restaurants = (await session.scalars(select(Restaurant).where(Restaurant.id.in_(official_hours)))).all()
    cuisines = {restaurant.id: restaurant.cuisine for restaurant in restaurants}
    for restaurant in restaurants:
        if restaurant.open_hours is None and official_hours[restaurant.id]:
            restaurant.open_hours = official_hours[restaurant.id]
    dishes = (await session.scalars(select(Dish).where(Dish.restaurant_id.in_(cuisines)))).all()
    for dish in dishes:
        cuisine = cuisines[dish.restaurant_id]
        if dish.category == cuisine:
            dish.category = _catalog_course(dish.name, cuisine)
    await session.commit()
