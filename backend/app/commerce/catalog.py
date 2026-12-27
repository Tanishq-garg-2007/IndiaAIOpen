"""Restaurant search and menu reads."""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog_import import CITY_COORDS
from app.commerce.checkout_policy import _lowest_limit
from app.commerce.helpers import (
    _calc_bill, _dish_matches_filters, _dish_to_compact_match, _dish_to_item,
    _is_dish_safe_for_user, _restaurant_to_summary, compute_eta_min, haversine_km,
    restaurant_is_open,
)
from app.db.models import Dish, Restaurant, User
from app.guardrails.diets import strictest_diet
from app.guardrails.sanitizer import sanitize_text
from app.schemas.contracts import (
    GetMenuInput, GetMenuOutput, SearchRestaurantsInput, SearchRestaurantsOutput, normalize_city,
)


async def search_restaurants(
    db: AsyncSession,
    user: User,
    params: SearchRestaurantsInput,
) -> SearchRestaurantsOutput:
    raw_city = (params.city or user.city or "").strip()
    city = normalize_city(raw_city) if raw_city and raw_city.lower() != "all" else raw_city
    stmt = select(Restaurant)
    if city and city.lower() != "all":
        stmt = stmt.where(func.lower(Restaurant.city) == city.lower())
    if params.only_open:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if params.min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= float(params.min_rating))
    if params.cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine).contains(params.cuisine.strip().lower()))
    if params.restaurant_query and (name := params.restaurant_query.strip()):
        stmt = stmt.where(func.lower(Restaurant.name).contains(name.lower()))

    restaurants = list((await db.execute(stmt)).scalars().all())
    if params.only_open:
        restaurants = [restaurant for restaurant in restaurants if restaurant_is_open(restaurant)]

    min_spice = getattr(params, "min_spice", None)
    max_eta_min = getattr(params, "max_eta_min", None)
    bill_cap = _lowest_limit(params.max_total, user.cart_max_total)
    dish_q = (params.dish_query or "").strip()
    has_dish_filter = any(
        [
            params.query,
            dish_q,
            params.diet is not None,
            params.max_price is not None,
            bill_cap is not None,
            params.quantity != 1,
            params.max_spice is not None,
            min_spice is not None,
            bool(params.exclude_allergens),
        ]
    )

    matched_by_rest: dict[str, list[Dish]] = {}
    user_city_norm = normalize_city(user.city or "")
    cross_city = bool(city and city.lower() != "all" and city.lower() != user_city_norm.lower())
    origin_coords = CITY_COORDS.get(city) if cross_city else None
    origin_lat, origin_lng = origin_coords if origin_coords is not None else (user.lat, user.lng)
    dist_by_rest: dict[str, float] = {
        r.id: haversine_km(origin_lat, origin_lng, r.lat, r.lng) for r in restaurants
    }
    need_dishes = bool(restaurants) and (
        has_dish_filter or max_eta_min is not None or params.include_matching_dishes
    )
    dishes_by_rest: dict[str, list[Dish]] = {}
    if need_dishes:
        rest_ids = [r.id for r in restaurants]
        dishes_res = await db.execute(select(Dish).where(Dish.restaurant_id.in_(rest_ids)))
        for d in dishes_res.scalars().all():
            dishes_by_rest.setdefault(d.restaurant_id, []).append(d)

    if has_dish_filter and restaurants:
        query_lower = (params.query or "").strip().lower()
        filtered: list[Restaurant] = []
        for rest in restaurants:
            rest_dishes = dishes_by_rest.get(rest.id, [])
            rest_dist = dist_by_rest[rest.id]
            rest_desc, _ = sanitize_text(rest.description)
            rest_text_match = bool(
                query_lower
                and query_lower in f"{rest.name} {rest.cuisine} {rest_desc}".lower()
            )
            matching_dishes = [
                d
                for d in rest_dishes
                if d.in_stock
                and _dish_matches_filters(
                    d,
                    query=dish_q if dish_q else (None if rest_text_match else params.query),
                    diet=params.diet,
                    max_price=params.max_price,
                    max_spice=params.max_spice,
                    min_spice=min_spice,
                    exclude_allergens=params.exclude_allergens,
                )
                and (
                    not dish_q
                    or not query_lower
                    or rest_text_match
                    or _dish_matches_filters(d, query=params.query)
                )
                and (
                    max_eta_min is None
                    or compute_eta_min(int(d.prep_time_min), rest_dist) <= int(max_eta_min)
                )
            ]
            if matching_dishes:
                filtered.append(rest)
                matched_by_rest[rest.id] = matching_dishes
        restaurants = filtered
    elif need_dishes and restaurants:
        filtered = []
        for rest in restaurants:
            rest_dishes = [d for d in dishes_by_rest.get(rest.id, []) if d.in_stock]
            rest_dist = dist_by_rest[rest.id]
            if max_eta_min is not None:
                eta_dishes = [
                    d
                    for d in rest_dishes
                    if compute_eta_min(int(d.prep_time_min), rest_dist) <= int(max_eta_min)
                ]
                if not eta_dishes:
                    continue
                matched_by_rest[rest.id] = eta_dishes
            else:
                matched_by_rest[rest.id] = rest_dishes
            filtered.append(rest)
        restaurants = filtered

    summaries = [
        _restaurant_to_summary(
            r, user,
            origin_coords=(CITY_COORDS.get(r.city) if city.lower() == "all" else origin_coords),
        )
        for r in restaurants
    ]
    if max_eta_min is not None:
        for summary in summaries:
            matches = matched_by_rest.get(summary.id, [])
            if matches:
                summary.prep_time_min = min(dish.prep_time_min for dish in matches)
                summary.eta_min = compute_eta_min(summary.prep_time_min, summary.distance_km)
    explicit_bill_filter = bill_cap is not None
    if (params.include_matching_dishes or explicit_bill_filter) and summaries:
        available_summaries = []
        for summary in summaries:
            safe_dishes = [
                d
                for d in matched_by_rest.get(summary.id, [])
                if d.in_stock and _is_dish_safe_for_user(user, d)
                and (bill_cap is None or _calc_bill(round(float(d.price), 2) * params.quantity)[-1] <= bill_cap)
            ]
            if explicit_bill_filter and not safe_dishes:
                continue
            safe_dishes.sort(key=lambda d: (
                _calc_bill(round(float(d.price), 2) * params.quantity)[-1] > user.budget,
                -float(d.rating), float(d.price),
            ))
            if params.include_matching_dishes:
                summary.matching_dishes = [
                    _dish_to_compact_match(d, distance_km=summary.distance_km, quantity=params.quantity)
                    for d in safe_dishes[:3]
                ]
            available_summaries.append(summary)
        summaries = available_summaries
        summaries.sort(key=lambda r: (
            not r.is_open,
            len(r.matching_dishes) == 0,
            bool(params.restaurant_query) and r.name.lower() != params.restaurant_query.strip().lower(),
            -r.rating,
            r.eta_min,
        ))
    else:
        if max_eta_min is not None and not need_dishes:
            summaries = [s for s in summaries if s.eta_min <= int(max_eta_min)]
        summaries.sort(key=lambda r: (not r.is_open, -r.rating, r.eta_min))
    top_summaries = summaries[: params.limit]

    applied_filters: dict[str, Any] = {}
    if city:
        applied_filters["city"] = city
    if params.query:
        applied_filters["query"] = params.query
    if params.restaurant_query:
        applied_filters["restaurant_query"] = params.restaurant_query
    if dish_q:
        applied_filters["dish_query"] = dish_q
    if params.cuisine:
        applied_filters["cuisine"] = params.cuisine
    if params.diet:
        applied_filters["diet"] = (
            strictest_diet([params.diet, user.diet]).value
            if params.include_matching_dishes and user.diet
            else params.diet.value
        )
    if params.max_price is not None:
        applied_filters["max_price"] = params.max_price
    if params.include_matching_dishes or explicit_bill_filter:
        if bill_cap is not None:
            applied_filters["max_total"] = bill_cap
        applied_filters["quantity"] = params.quantity
    if params.min_rating is not None:
        applied_filters["min_rating"] = params.min_rating
    if params.max_spice is not None:
        applied_filters["max_spice"] = params.max_spice
    if min_spice is not None:
        applied_filters["min_spice"] = min_spice
    if max_eta_min is not None:
        applied_filters["max_eta_min"] = max_eta_min
    if params.exclude_allergens:
        applied_filters["exclude_allergens"] = params.exclude_allergens
    if params.only_open:
        applied_filters["only_open"] = True

    return SearchRestaurantsOutput(
        restaurants=top_summaries,
        total_found=len(summaries),
        applied_filters=applied_filters,
    )


async def get_menu(
    db: AsyncSession,
    user: User,
    params: GetMenuInput,
    *,
    profile_safe_only: bool = False,
) -> GetMenuOutput:
    rest_res = await db.execute(select(Restaurant).where(Restaurant.id == params.restaurant_id))
    restaurant = rest_res.scalar_one_or_none()
    if restaurant is None:
        raise LookupError(f"Restaurant '{params.restaurant_id}' not found.")

    dishes_res = await db.execute(select(Dish).where(Dish.restaurant_id == restaurant.id))
    all_dishes = list(dishes_res.scalars().all())
    summary = _restaurant_to_summary(restaurant, user)

    min_spice = getattr(params, "min_spice", None)
    filtered = [
        d
        for d in all_dishes
        if (params.max_eta_min is None
            or compute_eta_min(int(d.prep_time_min), summary.distance_km) <= params.max_eta_min)
        and _dish_matches_filters(
            d,
            query=params.query,
            diet=params.diet,
            max_price=params.max_price,
            max_spice=params.max_spice,
            min_spice=min_spice,
            exclude_allergens=params.exclude_allergens,
        )
    ]
    filtered.sort(key=lambda d: (not d.in_stock, -float(d.rating), float(d.price)))

    notes: list[str] = []
    if not restaurant_is_open(restaurant):
        notes.append("Restaurant is currently closed and cannot accept orders.")

    if profile_safe_only:
        safe_dishes = [d for d in filtered if _is_dish_safe_for_user(user, d)]
        if omitted := len(filtered) - len(safe_dishes):
            notes.append(f"{omitted} dish(es) excluded by your diet or allergens.")
        filtered = safe_dishes
    selected = filtered[: params.limit]
    if not profile_safe_only:
        profile_conflicts = sum(1 for d in selected if not _is_dish_safe_for_user(user, d))
        if profile_conflicts:
            notes.append(
                f"{profile_conflicts} shown dish(es) conflict with your diet/allergen profile and cannot be added to cart."
            )

    return GetMenuOutput(
        restaurant=summary,
        dishes=[_dish_to_item(d, summary.name, summary.distance_km) for d in selected],
        total_dishes=len(filtered),
        blocked_note=" ".join(notes) if notes else None,
    )
