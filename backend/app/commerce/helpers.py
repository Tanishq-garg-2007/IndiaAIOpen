"""Pure math, mapping, filtering, and validation helpers for commerce service."""

from __future__ import annotations

import math
import secrets
import string
from datetime import timezone
from typing import Any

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
    GuardrailError,
    OrderRecord,
    OrderStatus,
    RestaurantSummary,
)

DELIVERY_FEE_INR = 40.0
TAX_RATE = 0.05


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


def _restaurant_to_summary(rest: Restaurant, user: User) -> RestaurantSummary:
    distance = haversine_km(user.lat, user.lng, rest.lat, rest.lng)
    desc, sanitized = sanitize_text(rest.description)
    return RestaurantSummary(
        id=rest.id,
        name=rest.name,
        city=rest.city,
        cuisine=rest.cuisine,
        rating=float(rest.rating),
        prep_time_min=int(rest.prep_time_min),
        eta_min=compute_eta_min(int(rest.prep_time_min), distance),
        distance_km=distance,
        is_open=bool(rest.is_open),
        avg_price=float(rest.avg_price),
        lat=float(rest.lat),
        lng=float(rest.lng),
        description_untrusted=desc,
        injection_sanitized=sanitized,
    )


def _dish_to_item(dish: Dish, restaurant_name: str = "") -> DishItem:
    desc, sanitized = sanitize_text(dish.description)
    return DishItem(
        id=dish.id,
        restaurant_id=dish.restaurant_id,
        restaurant_name=restaurant_name,
        name=dish.name,
        category=dish.category or "Main",
        price=round(float(dish.price), 2),
        is_veg=bool(dish.is_veg),
        jain_friendly=bool(dish.jain_friendly),
        contains_egg=bool(dish.contains_egg),
        spice_level=int(dish.spice_level),
        allergens=list(dish.allergens or []),
        prep_time_min=int(dish.prep_time_min),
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
) -> bool:
    if max_price is not None and float(dish.price) > float(max_price):
        return False
    if max_spice is not None and int(dish.spice_level) > int(max_spice):
        return False
    if diet is not None and check_diet_conflict(diet, dish.is_veg, dish.jain_friendly, dish.contains_egg):
        return False
    if exclude_allergens:
        cleaned_desc, _ = sanitize_text(dish.description)
        if check_allergen_conflict(
            exclude_allergens,
            _effective_dish_allergens(dish),
            dish.name,
            cleaned_desc,
        ):
            return False
    if query:
        q = query.strip().lower()
        cleaned_desc, _ = sanitize_text(dish.description)
        haystack = f"{dish.name} {dish.category} {cleaned_desc}".lower()
        if q and q not in haystack:
            return False
    return True


def _validate_dish_for_user(user: User, dish: Dish, restaurant: Restaurant) -> GuardrailError | None:
    if not restaurant.is_open:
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
    diet_err = check_diet_conflict(user.diet, dish.is_veg, dish.jain_friendly, dish.contains_egg)
    if diet_err is not None:
        return diet_err
    allergen_err = check_allergen_conflict(
        user.allergens or [],
        _effective_dish_allergens(dish),
        dish.name,
        dish.description or "",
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
