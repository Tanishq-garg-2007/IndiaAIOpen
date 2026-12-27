"""Pure math, mapping, filtering, and validation helpers for commerce service."""

from __future__ import annotations

import math
import re
import secrets
import string
from datetime import datetime, time, timedelta, timezone
from typing import Any

from app.config import get_settings
from app.db.models import Dish, Order, Restaurant, User
from app.guardrails.safety import (
    check_allergen_conflict,
    check_diet_conflict,
    normalize_allergens,
    strictest_diet,
)
from app.guardrails.sanitizer import sanitize_text
from app.schemas.contracts import (
    CartLine,
    DietType,
    DishItem,
    DishMatch,
    GuardrailError,
    OrderRecord,
    OrderStatus,
    RestaurantSummary,
    normalize_city,
)

DELIVERY_FEE_INR = 40.0
TAX_RATE = 0.05
_IST = timezone(timedelta(hours=5, minutes=30))


def _current_time() -> datetime:
    return datetime.now(timezone.utc)


def restaurant_is_open(restaurant: Restaurant, now: datetime | None = None) -> bool:
    if not restaurant.is_open:
        return False
    if not get_settings().enforce_open_hours or not restaurant.open_hours:
        return True
    try:
        opens, closes = (time.fromisoformat(value.strip()) for value in restaurant.open_hours.split("-"))
    except ValueError:
        return False
    local = (now or _current_time()).astimezone(_IST).time()
    if opens == closes:
        return True
    return opens <= local < closes if opens < closes else local >= opens or local < closes

_QUERY_FILLER_WORDS = frozenset(
    {
        "dish",
        "dishes",
        "food",
        "item",
        "items",
        "me",
        "the",
        "a",
        "an",
        "some",
        "any",
        "with",
        "please",
        "order",
        "find",
        "get",
        "lunch",
        "dinner",
        "breakfast",
        "brunch",
        "meal",
        "light",
        "veg",
        "vegetarian",
        "jain",
        "nonveg",
        "spicy",
        "mild",
        "healthy",
        "free",
        "without",
        "no",
        "under",
        "below",
        "within",
        "want",
        "craving",
        "eat",
        "for",
        "two",
        "minutes",
        "min",
        "that",
        "which",
        "this",
        "is",
        "are",
        "be",
        "arrives",
        "arriving",
    }
)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two coordinates in kilometers."""
    radius_km = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * radius_km * math.asin(math.sqrt(min(1.0, a))), 2)


def compute_eta_min(prep_time_min: int, distance_km: float) -> int:
    """Delivery ETA strictly as prep_time_min + distance travel time."""
    return int(prep_time_min) + max(5, round(distance_km * 4))


def _calc_bill(subtotal: float) -> tuple[float, float, float, float]:
    sub = round(float(subtotal), 2)
    if sub <= 0:
        return 0.0, 0.0, 0.0, 0.0
    delivery_fee = DELIVERY_FEE_INR
    taxes = round(sub * TAX_RATE, 2)
    total = round(sub + delivery_fee + taxes, 2)
    return sub, delivery_fee, taxes, total


def _effective_dish_allergens(dish: Dish) -> list[str]:
    allergens = list(dish.allergens or [])
    if dish.contains_egg and "egg" not in {a.lower() for a in allergens}:
        allergens.append("egg")
    return allergens


def _restaurant_to_summary(
    rest: Restaurant,
    user: User,
    matching_dishes: list[DishMatch] | None = None,
    *,
    origin_coords: tuple[float, float] | None = None,
) -> RestaurantSummary:
    origin_lat, origin_lng = origin_coords if origin_coords is not None else (user.lat, user.lng)
    distance = haversine_km(origin_lat, origin_lng, rest.lat, rest.lng)
    rname, name_sanitized = sanitize_text(rest.name)
    desc, sanitized = sanitize_text(rest.description)
    return RestaurantSummary(
        id=rest.id,
        name=rname or "Catalog restaurant",
        city=rest.city,
        cuisine=sanitize_text(rest.cuisine)[0] or "Cuisine",
        rating=float(rest.rating),
        prep_time_min=int(rest.prep_time_min),
        eta_min=compute_eta_min(int(rest.prep_time_min), distance),
        distance_km=distance,
        is_open=restaurant_is_open(rest),
        avg_price=float(rest.avg_price),
        lat=float(rest.lat),
        lng=float(rest.lng),
        description_untrusted=desc,
        injection_sanitized=sanitized or name_sanitized,
        matching_dishes=list(matching_dishes or []),
    )


def _safety_desc(dish: Dish) -> str:
    """Combine sanitized and raw description so injected blocks cannot hide allergen/diet words."""
    raw = dish.description or ""
    cleaned, sanitized = sanitize_text(raw)
    if not sanitized or not raw:
        return cleaned
    return f"{cleaned} {raw}".strip()


def _is_dish_safe_for_user(user: User, dish: Dish) -> bool:
    """Return True when dish passes the user's diet and allergen checks."""
    safety_desc = _safety_desc(dish)
    if check_diet_conflict(
        user.diet,
        dish.is_veg,
        dish.jain_friendly,
        dish.contains_egg,
        dish_name=dish.name,
        dish_desc=safety_desc,
        dish_allergens=dish.allergens,
    ):
        return False
    if check_allergen_conflict(
        user.allergens or [],
        _effective_dish_allergens(dish),
        dish.name,
        safety_desc,
    ):
        return False
    return True


def _dish_to_compact_match(dish: Dish, distance_km: float | None = None, quantity: int = 1) -> DishMatch:
    """Compact sanitized dish summary embedded in RestaurantSummary.matching_dishes."""
    name, _ = sanitize_text(dish.name)
    price = round(float(dish.price), 2)
    payload: dict[str, Any] = {
        "dish_id": dish.id,
        "name": name or "Catalog dish",
        "category": sanitize_text(dish.category)[0] or "Main",
        "price": price,
        "rating": float(dish.rating),
        "estimated_total": _calc_bill(price * quantity)[-1],
        "quantity": quantity,
        "spice_level": int(dish.spice_level),
        "prep_time_min": int(dish.prep_time_min),
        "is_veg": bool(dish.is_veg),
        "jain_friendly": bool(dish.jain_friendly),
        "contains_egg": bool(dish.contains_egg),
        "allergens": _effective_dish_allergens(dish),
    }
    if distance_km is not None:
        payload["eta_min"] = compute_eta_min(int(dish.prep_time_min), distance_km)
    return DishMatch.model_validate(payload)


def _dish_to_item(dish: Dish, restaurant_name: str = "", distance_km: float | None = None) -> DishItem:
    desc, sanitized = sanitize_text(dish.description)
    return DishItem(
        id=dish.id,
        restaurant_id=dish.restaurant_id,
        restaurant_name=restaurant_name,
        name=sanitize_text(dish.name)[0] or "Catalog dish",
        category=sanitize_text(dish.category)[0] or "Main",
        price=round(float(dish.price), 2),
        is_veg=bool(dish.is_veg),
        jain_friendly=bool(dish.jain_friendly),
        contains_egg=bool(dish.contains_egg),
        spice_level=int(dish.spice_level),
        allergens=_effective_dish_allergens(dish),
        prep_time_min=int(dish.prep_time_min),
        eta_min=compute_eta_min(int(dish.prep_time_min), distance_km) if distance_km is not None else None,
        rating=float(dish.rating),
        in_stock=bool(dish.in_stock),
        description_untrusted=desc,
        injection_sanitized=sanitized,
    )


def _order_to_record(order: Order) -> OrderRecord:
    items = [CartLine(**line) if isinstance(line, dict) else line for line in (order.items or [])]
    created_at = order.created_at
    updated_at = order.updated_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return OrderRecord(
        id=order.id,
        user_id=order.user_id,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant_name,
        status=OrderStatus(order.status),
        items=items,
        subtotal=round(float(order.subtotal), 2),
        delivery_fee=round(float(order.delivery_fee), 2),
        taxes=round(float(order.taxes), 2),
        total=round(float(order.total), 2),
        eta_min=int(order.eta_min),
        delivery_address=order.delivery_address,
        created_at=created_at,
        updated_at=updated_at,
        status_history=list(order.status_history or []),
    )


def _dish_matches_filters(
    dish: Dish,
    query: str | None = None,
    diet: DietType | None = None,
    max_price: float | None = None,
    max_spice: int | None = None,
    exclude_allergens: list[str] | None = None,
    min_spice: int | None = None,
) -> bool:
    if max_price is not None and float(dish.price) > float(max_price):
        return False
    if max_spice is not None and int(dish.spice_level) > int(max_spice):
        return False
    if min_spice is not None and int(dish.spice_level) < int(min_spice):
        return False
    cleaned_desc = ""
    if diet is not None or exclude_allergens or query:
        cleaned_desc, _ = sanitize_text(dish.description)
    safety_desc = _safety_desc(dish) if (diet is not None or exclude_allergens) else ""
    if diet is not None and check_diet_conflict(
        diet,
        dish.is_veg,
        dish.jain_friendly,
        dish.contains_egg,
        dish_name=dish.name,
        dish_desc=safety_desc,
        dish_allergens=dish.allergens,
    ):
        return False
    if exclude_allergens and check_allergen_conflict(
        exclude_allergens,
        _effective_dish_allergens(dish),
        dish.name,
        safety_desc,
    ):
        return False
    if query:
        tokens = [
            tok
            for tok in re.findall(r"[a-z0-9]+", query.lower())
            if tok not in _QUERY_FILLER_WORDS
        ]
        if tokens:
            haystack = f"{dish.name} {dish.category or ''} {cleaned_desc}".lower()
            if not all(tok in haystack for tok in tokens):
                return False
    return True


def _validate_dish_for_user(user: User, dish: Dish, restaurant: Restaurant) -> GuardrailError | None:
    if normalize_city(user.city).casefold() != normalize_city(restaurant.city).casefold():
        return GuardrailError(code="OUTSIDE_DELIVERY_AREA", message="This restaurant does not deliver to your profile city.")
    if not restaurant_is_open(restaurant):
        return GuardrailError(
            code="CLOSED_RESTAURANT",
            message=f"'{restaurant.name}' is currently closed and cannot accept orders.",
            details={"restaurant_id": restaurant.id, "restaurant_name": restaurant.name},
        )
    if not dish.in_stock:
        return GuardrailError(
            code="NOT_FOUND",
            message=f"'{dish.name}' is currently out of stock.",
            details={"dish_id": dish.id, "dish_name": dish.name},
        )
    safety_desc = _safety_desc(dish)
    diet_err = check_diet_conflict(
        user.diet,
        dish.is_veg,
        dish.jain_friendly,
        dish.contains_egg,
        dish_name=dish.name,
        dish_desc=safety_desc,
        dish_allergens=dish.allergens,
    )
    if diet_err is not None:
        return diet_err
    allergen_err = check_allergen_conflict(
        user.allergens or [],
        _effective_dish_allergens(dish),
        dish.name,
        safety_desc,
    )
    if allergen_err is not None:
        return allergen_err
    return None


def _generate_share_code(length: int = 6) -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _compute_group_constraints(
    members: list[dict[str, Any]],
    host: User | None = None,
) -> tuple[set[str], DietType]:
    """Compute union allergens and strictest diet across group members (and optional host)."""
    union_allergens: set[str] = set()
    diets: list[str] = []
    if host is not None:
        union_allergens.update(normalize_allergens(host.allergens or []))
        diets.append(DietType(host.diet).value)
    for member in members:
        union_allergens.update(normalize_allergens(member.get("allergens") or []))
        if member.get("diet"):
            diets.append(member["diet"])
    strictest = strictest_diet(diets) if diets else DietType.nonveg
    return union_allergens, strictest
