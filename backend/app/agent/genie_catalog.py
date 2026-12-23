"""Catalog filtering, safe alternatives and no-match diagnostics for Genie."""

from __future__ import annotations

import math
from typing import Any, AsyncIterator

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.genie_turn import GenieTurn
from app.agent.request import NO_MATCH_PREFIX, SingleDishRequest
from app.commerce.helpers import (
    DELIVERY_FEE_INR,
    TAX_RATE,
    _calc_bill,
    _effective_dish_allergens,
    compute_eta_min,
    haversine_km,
)
from app.db.models import Dish, Restaurant, User
from app.guardrails.safety import (
    check_allergen_conflict,
    check_diet_conflict,
    normalize_allergens,
)
from app.guardrails.sanitizer import sanitize_text
from app.schemas.contracts import CITIES


def _apply_discovery_limits(
    args: dict[str, Any], limits: dict[str, Any], *, search: bool, quantity: int = 1,
) -> dict[str, Any]:
    """Filter candidates before the model chooses which dish to add."""
    args = dict(args)
    if search and quantity > 1:
        args["quantity"] = quantity
    if "max_eta_min" in limits:
        supplied_eta = args.get("max_eta_min")
        args["max_eta_min"] = min(supplied_eta, limits["max_eta_min"]) if isinstance(supplied_eta, int) else limits["max_eta_min"]
    if "max_total" in limits and search:
        args["max_total"] = limits["max_total"]
    elif "max_total" in limits:
        price_cap = math.floor((limits["max_total"] - DELIVERY_FEE_INR) / (1 + TAX_RATE) / quantity * 100) / 100
        if price_cap > 0:
            supplied_price = args.get("max_price")
            args["max_price"] = min(supplied_price, price_cap) if isinstance(supplied_price, (int, float)) else price_cap
    if limits.get("diet"):
        args["diet"] = limits["diet"]
    if limits.get("exclude_allergens"):
        excluded = args.get("exclude_allergens")
        names = {name for name in excluded if isinstance(name, str)} if isinstance(excluded, list) else set()
        args["exclude_allergens"] = sorted(names | set(limits["exclude_allergens"]))
    return args


def _choose_dish(payload: dict[str, Any], request: SingleDishRequest) -> dict[str, Any] | None:
    candidates = [
        dish for restaurant in payload.get("restaurants", []) if restaurant.get("is_open")
        for dish in restaurant.get("matching_dishes", []) if dish.get("dish_id")
    ]
    return min(
        candidates,
        key=lambda dish: (
            request.meal and dish.get("category") == "Desserts",
            -float(dish.get("rating") or 0),
            dish.get("eta_min") or 999,
        ),
        default=None,
    )


def _cart_tool_args(args: dict[str, Any], limits: dict[str, Any]) -> dict[str, Any]:
    # The commerce service also enforces the saved budget and active cart cap.
    supplied = {key: value for key, value in args.items() if key not in ("max_total", "max_eta_min")}
    return {**supplied, **limits}


# Each search drops exactly one preference. Profile safety, stock, location, and
# quantity still apply, along with the profile budget and active cart cap.
_RELAXABLE_FILTERS = (
    ("max_eta_min", "delivery time"),
    ("min_spice", "spice level"),
    ("max_spice", "spice level"),
    ("dish_query", "dish"),
    ("restaurant_query", "restaurant"),
    ("cuisine", "cuisine"),
    ("max_total", "budget"),
    ("max_price", "price per item"),
    ("min_rating", "restaurant rating"),
    ("query", "search term"),
)


def _alternative_warning(
    key: str, requested: str | int | float, restaurant: dict, dish: dict,
) -> str | None:
    if key == "max_eta_min":
        return f"exceeds your {requested}-minute limit" if (dish.get("eta_min") or 0) > requested else None
    if key in ("min_spice", "max_spice"):
        spice = dish.get("spice_level")
        if spice is not None and (spice < requested if key == "min_spice" else spice > requested):
            direction = "milder" if key == "min_spice" else "spicier"
            return f"{direction} than requested (spice {spice}/5)"
        return None
    if key in ("max_total", "max_price"):
        value = dish["estimated_total"] if key == "max_total" else dish["price"]
        cap = "total" if key == "max_total" else "per-item"
        return f"exceeds your ₹{requested:g} {cap} limit" if value > requested else None
    if key == "min_rating":
        return f"restaurant rating is below {requested:g}" if restaurant["rating"] < requested else None
    if key == "dish_query":
        dish_text = f"{dish['name']} {dish.get('category', '')}".casefold()
        if not all(word in dish_text for word in str(requested).casefold().split()):
            return f"substitute for {requested}"
        return None
    if key in ("restaurant_query", "cuisine"):
        field = "name" if key == "restaurant_query" else "cuisine"
        if str(requested).casefold() not in restaurant[field].casefold():
            preference = "restaurant" if field == "name" else "cuisine"
            return f"different {preference} from the requested {requested}"
        return None
    return f"listed without the search term “{requested}”"


def _top_alternatives(payload: dict, key: str, requested: Any, *, limit: int = 3) -> list[tuple[str, str]]:
    """Rank safe alternatives by (ETA, total), preferring distinct restaurants first."""
    options = []
    for restaurant in payload.get("restaurants", []):
        if not restaurant.get("is_open"):
            continue
        restaurant_name, _ = sanitize_text(restaurant["name"])
        for dish in restaurant.get("matching_dishes", []):
            dish_name, _ = sanitize_text(dish["name"])
            warning = _alternative_warning(key, requested, restaurant, dish)
            if not warning or not dish_name or not restaurant_name:
                continue
            units = f"{dish['quantity']} × " if dish["quantity"] > 1 else ""
            line = (
                f"{units}{dish_name} from {restaurant_name} · "
                f"₹{dish['estimated_total']:.2f} total · {dish['eta_min']} min. {warning}."
            )
            options.append((dish["dish_id"], restaurant.get("id") or restaurant_name, line, dish["eta_min"], dish["estimated_total"]))
    if not options:
        return []
    options.sort(key=lambda option: (option[3], option[4]))
    picked: list[tuple[str, str]] = []
    seen_restaurants: set[str] = set()
    seen_dishes: set[str] = set()
    for dish_id, rest_key, line, *_ in options:
        if rest_key in seen_restaurants or dish_id in seen_dishes:
            continue
        seen_restaurants.add(rest_key)
        seen_dishes.add(dish_id)
        picked.append((dish_id, line))
        if len(picked) >= limit:
            return picked
    for dish_id, _rest_key, line, *_ in options:
        if dish_id in seen_dishes:
            continue
        seen_dishes.add(dish_id)
        picked.append((dish_id, line))
        if len(picked) >= limit:
            break
    return picked


def _best_alternative(payload: dict, key: str, requested: Any) -> tuple[str, str] | None:
    top = _top_alternatives(payload, key, requested, limit=1)
    return top[0] if top else None


async def _diagnose_excluded_dish(
    db: AsyncSession,
    user: User,
    city: str,
    dish_query: str = "",
    *,
    cuisine: str = "",
    diet: str | None = None,
    exclude_allergens: list[str] | None = None,
    max_total: float | None = None,
    quantity: int = 1,
) -> str | None:
    """Read-only check explaining when a requested dish or cuisine exists but was filtered by safety or budget."""
    tokens = [tok for tok in (dish_query or "").casefold().split() if tok]
    cuisine_q = (cuisine or "").strip().casefold()
    if (not tokens and not cuisine_q) or not city:
        return None
    effective_diet = diet or user.diet
    effective_allergens = sorted(normalize_allergens([*(user.allergens or []), *(exclude_allergens or [])]))
    effective_budget = min(float(user.budget), float(max_total)) if max_total is not None else float(user.budget)
    label = dish_query.strip() or cuisine.strip()
    stmt = (
        select(Dish, Restaurant)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(
            func.lower(Restaurant.city) == city.strip().lower(),
            Restaurant.is_open.is_(True),
            Dish.in_stock.is_(True),
        )
    )
    rows = (await db.execute(stmt)).all()
    diet_blocked: list[tuple[str, float, int]] = []
    allergen_blocked: list[tuple[str, float, int, set[str]]] = []
    budget_blocked: list[tuple[str, float, int]] = []
    for dish, rest in rows:
        if cuisine_q and cuisine_q not in (rest.cuisine or "").casefold():
            continue
        dish_name, _ = sanitize_text(dish.name)
        if tokens:
            haystack = f"{dish_name or dish.name} {dish.category or ''}".casefold()
            if not all(tok in haystack for tok in tokens):
                continue
        rest_name, _ = sanitize_text(rest.name)
        dist = haversine_km(user.lat, user.lng, rest.lat, rest.lng)
        eta = compute_eta_min(int(dish.prep_time_min), dist)
        total = _calc_bill(round(float(dish.price), 2) * max(1, int(quantity)))[-1]
        cleaned_desc, _ = sanitize_text(dish.description)
        diet_err = check_diet_conflict(
            effective_diet,
            dish.is_veg,
            dish.jain_friendly,
            dish.contains_egg,
            dish_name=dish.name,
            dish_desc=cleaned_desc,
            dish_allergens=dish.allergens,
        )
        alg_err = check_allergen_conflict(
            effective_allergens,
            _effective_dish_allergens(dish),
            dish.name,
            cleaned_desc,
        )
        if diet_err is not None:
            diet_blocked.append((rest_name or rest.name, total, eta))
        elif alg_err is not None:
            matched = set(alg_err.details.get("matched_allergens") or [])
            allergen_blocked.append((rest_name or rest.name, total, eta, matched))
        elif total > effective_budget:
            budget_blocked.append((rest_name or rest.name, total, eta))

    notes: list[str] = []
    if diet_blocked:
        rest_names = ", ".join(list(dict.fromkeys(r[0] for r in diet_blocked))[:3])
        min_total = min(r[1] for r in diet_blocked)
        min_eta = min(r[2] for r in diet_blocked)
        notes.append(
            f"{len(diet_blocked)} “{label}” option(s) exist at {rest_names} "
            f"(from ₹{min_total:.2f} total, {min_eta} min), but were filtered out because "
            f"your diet requirement is set to {effective_diet}."
        )
    if allergen_blocked:
        rest_names = ", ".join(list(dict.fromkeys(r[0] for r in allergen_blocked))[:3])
        matched_all = sorted({a for r in allergen_blocked for a in r[3]})
        alg_text = ", ".join(matched_all) or "your allergens"
        notes.append(
            f"{len(allergen_blocked)} “{label}” option(s) exist at {rest_names}, "
            f"but were blocked due to allergen exclusion ({alg_text})."
        )
    if budget_blocked and not diet_blocked and not allergen_blocked:
        rest_names = ", ".join(list(dict.fromkeys(r[0] for r in budget_blocked))[:3])
        min_total = min(r[1] for r in budget_blocked)
        notes.append(
            f"{len(budget_blocked)} “{label}” option(s) exist at {rest_names} "
            f"(starting at ₹{min_total:.2f} total), above your ₹{effective_budget:.0f} limit."
        )
    return " ".join(notes) if notes else None


async def offer_alternatives(turn: GenieTurn, args: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    # Only preview what changes. A reply with a revised request triggers a fresh search.
    city = (args.get("city") or turn.user.city or "").strip()
    seeded_lower = {c.lower() for c in CITIES}
    if city and city.lower() != "all" and city.lower() not in seeded_lower:
        reply = (
            f"{NO_MATCH_PREFIX} in {city}. The demo catalog currently covers "
            f"{', '.join(CITIES)}. Switch your city from the header menu to browse available restaurants."
        )
        turn.final_reply_parts.append(reply)
        yield {"event": "token", "data": {"text": reply}}
        return

    reply = f"{NO_MATCH_PREFIX} in {city} that meets all your requirements."
    options: dict[str, str] = {}
    found_exact_dish_relaxed = False
    relax_attempts = 0
    for key, _ in _RELAXABLE_FILTERS:
        if args.get(key) in (None, ""):
            continue
        if relax_attempts >= 5:
            break
        relax_attempts += 1
        comparison = {**args, "only_open": True, "limit": 20, "include_matching_dishes": True}
        requested = comparison.pop(key)
        yield {"event": "tool_start", "data": {"tool": "search_restaurants", "arguments": comparison}}
        nearby, entry = await turn.call_tool("search_restaurants", comparison)
        yield {"event": "tool_result", "data": entry}
        top_picks = _top_alternatives(nearby, key, requested, limit=3)
        if top_picks and key != "dish_query":
            found_exact_dish_relaxed = True
        for dish_id, line in top_picks:
            options.setdefault(dish_id, line)
            if len(options) == 3:
                break
        if len(options) == 3:
            break

    dish_label = str(args.get("dish_query") or args.get("query") or "").strip()
    cuisine_label = str(args.get("cuisine") or "").strip()
    diagnostic: str | None = None
    if (dish_label or cuisine_label) and not found_exact_dish_relaxed:
        diagnostic = await _diagnose_excluded_dish(
            turn.db,
            turn.user,
            city,
            dish_label,
            cuisine=cuisine_label,
            diet=str(args["diet"]) if args.get("diet") else None,
            exclude_allergens=list(args["exclude_allergens"]) if isinstance(args.get("exclude_allergens"), list) else None,
            max_total=float(args["max_total"]) if isinstance(args.get("max_total"), (int, float)) else None,
            quantity=int(args.get("quantity") or 1),
        )

    if diagnostic:
        reply += f"\n\n{diagnostic}"
    else:
        excluded = normalize_allergens([*(turn.user.allergens or []), *(args.get("exclude_allergens") or [])])
        if excluded:
            labels = ", ".join(allergen.replace("_", " ") for allergen in sorted(excluded))
            reply += f" Your allergy exclusions ({labels}) still apply to every alternative."
    if options:
        marker = "" if turn.voice_mode else "⚠ "
        lines = "\n".join(f"{marker}{description}" for description in options.values())
        heading = "Safe alternatives nearby:\n" if diagnostic else ""
        reply += f"\n\n{heading}{lines}\n\nWhich preference can you change? Tell me the dish or your new limit."
    else:
        prefs = list(dict.fromkeys(label for key, label in _RELAXABLE_FILTERS if args.get(key) is not None))
        choices = ", ".join(prefs) if prefs else "dish, cuisine, or delivery time"
        reply += f" Which preference can you change ({choices})?"
    turn.final_reply_parts.append(reply)
    yield {"event": "token", "data": {"text": reply}}
