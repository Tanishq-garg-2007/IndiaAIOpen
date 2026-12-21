"""Core async commerce service enforcing deterministic code-level guardrails."""

from __future__ import annotations

import math
import secrets
import string
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.simulator import broadcaster, schedule_order_simulation
from app.config import get_settings
from app.db.models import CartItem, Dish, GroupOrder, Order, Restaurant, User
from app.guardrails.confirmation import (
    compute_cart_hash,
    consume_and_verify_confirmation,
    issue_confirmation,
)
from app.guardrails.safety import (
    check_allergen_conflict,
    check_budget,
    check_diet_conflict,
    normalize_allergens,
    strictest_diet,
)
from app.guardrails.sanitizer import sanitize_text
from app.schemas.contracts import (
    AddToCartInput,
    AddToCartOutput,
    CancelOrderInput,
    CancelOrderOutput,
    CartLine,
    CartState,
    DietType,
    DishItem,
    GetMenuInput,
    GetMenuOutput,
    GroupMemberJoin,
    GroupOrderView,
    GuardrailError,
    OrderRecord,
    OrderStatus,
    PlaceOrderInput,
    PlaceOrderOutput,
    PreviewOrderInput,
    PreviewOrderOutput,
    RestaurantSummary,
    SearchRestaurantsInput,
    SearchRestaurantsOutput,
    TrackOrderInput,
    TrackOrderOutput,
    ViewCartOutput,
)

DELIVERY_FEE_INR = 40.0
TAX_RATE = 0.05
CANCELLABLE_STATUSES = {OrderStatus.PLACED.value, OrderStatus.ACCEPTED.value}


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two coordinates in kilometers."""
    radius_km = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * radius_km * math.asin(math.sqrt(min(1.0, a))), 2)


def compute_eta_min(prep_time_min: int, distance_km: float) -> int:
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


# ---------------------------------------------------------------------------
# Catalog & Menu
# ---------------------------------------------------------------------------


async def search_restaurants(
    db: AsyncSession,
    user: User,
    params: SearchRestaurantsInput,
) -> SearchRestaurantsOutput:
    city = (params.city or user.city or "").strip()
    stmt = select(Restaurant)
    if city and city.lower() != "all":
        stmt = stmt.where(func.lower(Restaurant.city) == city.lower())
    if params.only_open:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if params.min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= float(params.min_rating))
    if params.cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine).contains(params.cuisine.strip().lower()))

    restaurants = list((await db.execute(stmt)).scalars().all())

    has_dish_filter = any(
        [
            params.query,
            params.diet is not None,
            params.max_price is not None,
            params.max_spice is not None,
            bool(params.exclude_allergens),
        ]
    )

    if has_dish_filter and restaurants:
        rest_ids = [r.id for r in restaurants]
        dishes_res = await db.execute(select(Dish).where(Dish.restaurant_id.in_(rest_ids)))
        dishes_by_rest: dict[str, list[Dish]] = {}
        for d in dishes_res.scalars().all():
            dishes_by_rest.setdefault(d.restaurant_id, []).append(d)

        query_lower = (params.query or "").strip().lower()
        filtered: list[Restaurant] = []
        for rest in restaurants:
            rest_dishes = dishes_by_rest.get(rest.id, [])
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
                    query=None if rest_text_match else params.query,
                    diet=params.diet,
                    max_price=params.max_price,
                    max_spice=params.max_spice,
                    exclude_allergens=params.exclude_allergens,
                )
            ]
            if matching_dishes:
                filtered.append(rest)
        restaurants = filtered

    summaries = [_restaurant_to_summary(r, user) for r in restaurants]
    summaries.sort(key=lambda r: (not r.is_open, -r.rating, r.eta_min))

    applied_filters: dict[str, Any] = {}
    if city:
        applied_filters["city"] = city
    if params.query:
        applied_filters["query"] = params.query
    if params.cuisine:
        applied_filters["cuisine"] = params.cuisine
    if params.diet:
        applied_filters["diet"] = params.diet.value
    if params.max_price is not None:
        applied_filters["max_price"] = params.max_price
    if params.min_rating is not None:
        applied_filters["min_rating"] = params.min_rating
    if params.max_spice is not None:
        applied_filters["max_spice"] = params.max_spice
    if params.exclude_allergens:
        applied_filters["exclude_allergens"] = params.exclude_allergens
    if params.only_open:
        applied_filters["only_open"] = True

    return SearchRestaurantsOutput(
        restaurants=summaries[: params.limit],
        total_found=len(summaries),
        applied_filters=applied_filters,
    )


async def get_menu(
    db: AsyncSession,
    user: User,
    params: GetMenuInput,
) -> GetMenuOutput:
    rest_res = await db.execute(select(Restaurant).where(Restaurant.id == params.restaurant_id))
    restaurant = rest_res.scalar_one_or_none()
    if restaurant is None:
        raise LookupError(f"Restaurant '{params.restaurant_id}' not found.")

    dishes_res = await db.execute(select(Dish).where(Dish.restaurant_id == restaurant.id))
    all_dishes = list(dishes_res.scalars().all())

    filtered = [
        d
        for d in all_dishes
        if _dish_matches_filters(
            d,
            query=params.query,
            diet=params.diet,
            max_price=params.max_price,
            max_spice=params.max_spice,
            exclude_allergens=params.exclude_allergens,
        )
    ]
    filtered.sort(key=lambda d: (not d.in_stock, -float(d.rating), float(d.price)))

    notes: list[str] = []
    if not restaurant.is_open:
        notes.append("Restaurant is currently closed and cannot accept orders.")

    selected = filtered[: params.limit]
    profile_conflicts = sum(
        1
        for d in selected
        if check_diet_conflict(user.diet, d.is_veg, d.jain_friendly, d.contains_egg)
        or check_allergen_conflict(
            user.allergens or [],
            _effective_dish_allergens(d),
            d.name,
            d.description or "",
        )
    )
    if profile_conflicts:
        notes.append(
            f"{profile_conflicts} shown dish(es) conflict with your diet/allergen profile and cannot be added to cart."
        )

    return GetMenuOutput(
        restaurant=_restaurant_to_summary(restaurant, user),
        dishes=[_dish_to_item(d, restaurant.name) for d in selected],
        total_dishes=len(filtered),
        blocked_note=" ".join(notes) if notes else None,
    )


# ---------------------------------------------------------------------------
# Cart
# ---------------------------------------------------------------------------


async def _build_cart_state(db: AsyncSession, user: User) -> CartState:
    res = await db.execute(
        select(CartItem, Dish, Restaurant)
        .join(Dish, CartItem.dish_id == Dish.id)
        .join(Restaurant, CartItem.restaurant_id == Restaurant.id)
        .where(CartItem.user_id == user.id)
        .order_by(CartItem.created_at.asc())
    )
    rows = res.all()
    if not rows:
        return CartState(
            user_id=user.id,
            union_allergens=sorted(normalize_allergens(user.allergens or [])),
        )

    lines: list[CartLine] = []
    subtotal = 0.0
    max_prep = 0
    restaurant = rows[0][2]
    all_allergens = normalize_allergens(user.allergens or [])

    for cart_item, dish, rest in rows:
        unit_price = round(float(dish.price), 2)
        qty = int(cart_item.quantity)
        line_total = round(unit_price * qty, 2)
        subtotal += line_total
        max_prep = max(max_prep, int(dish.prep_time_min or rest.prep_time_min))
        dish_allergens = _effective_dish_allergens(dish)
        all_allergens.update(normalize_allergens(dish_allergens))
        lines.append(
            CartLine(
                dish_id=dish.id,
                dish_name=dish.name,
                restaurant_id=rest.id,
                restaurant_name=rest.name,
                quantity=qty,
                unit_price=unit_price,
                line_total=line_total,
                is_veg=bool(dish.is_veg),
                jain_friendly=bool(dish.jain_friendly),
                spice_level=int(dish.spice_level),
                allergens=dish_allergens,
                added_by=cart_item.added_by or "host",
            )
        )

    sub, delivery_fee, taxes, total = _calc_bill(subtotal)
    distance = haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng)
    eta_min = compute_eta_min(max(max_prep, int(restaurant.prep_time_min)), distance)
    cart_hash = compute_cart_hash(lines, total)
    budget_warning, high_value_required = check_budget(
        total,
        float(user.budget),
        float(get_settings().high_value_threshold_inr),
    )

    return CartState(
        user_id=user.id,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=lines,
        subtotal=sub,
        delivery_fee=delivery_fee,
        taxes=taxes,
        total=total,
        eta_min=eta_min,
        cart_hash=cart_hash,
        budget_warning=budget_warning,
        high_value_required=high_value_required,
        union_allergens=sorted(all_allergens),
    )


async def view_cart(db: AsyncSession, user: User) -> ViewCartOutput:
    return ViewCartOutput(cart=await _build_cart_state(db, user))


async def add_to_cart(
    db: AsyncSession,
    user: User,
    params: AddToCartInput,
) -> AddToCartOutput:
    dish_res = await db.execute(select(Dish).where(Dish.id == params.dish_id))
    dish = dish_res.scalar_one_or_none()
    if dish is None:
        return AddToCartOutput(
            ok=False,
            error=GuardrailError(
                code="NOT_FOUND",
                message=f"Dish '{params.dish_id}' not found.",
                details={"dish_id": params.dish_id},
            ),
        )

    rest_res = await db.execute(select(Restaurant).where(Restaurant.id == dish.restaurant_id))
    restaurant = rest_res.scalar_one_or_none()
    if restaurant is None:
        return AddToCartOutput(
            ok=False,
            error=GuardrailError(
                code="NOT_FOUND",
                message=f"Restaurant for dish '{dish.name}' not found.",
                details={"dish_id": dish.id},
            ),
        )

    guardrail_err = _validate_dish_for_user(user, dish, restaurant)
    if guardrail_err is not None:
        return AddToCartOutput(ok=False, error=guardrail_err)

    existing_res = await db.execute(select(CartItem).where(CartItem.user_id == user.id))
    existing_items = list(existing_res.scalars().all())
    other_rest_ids = {item.restaurant_id for item in existing_items if item.restaurant_id != restaurant.id}

    if other_rest_ids:
        if not params.replace_existing:
            return AddToCartOutput(
                ok=False,
                error=GuardrailError(
                    code="CART_MISMATCH",
                    message=(
                        "Your cart already contains items from another restaurant. "
                        "Pass replace_existing=True to clear it and switch restaurants."
                    ),
                    details={
                        "existing_restaurant_id": next(iter(other_rest_ids)),
                        "new_restaurant_id": restaurant.id,
                    },
                ),
            )
        await db.execute(delete(CartItem).where(CartItem.user_id == user.id))
        existing_items = []

    matching = next((item for item in existing_items if item.dish_id == dish.id), None)
    if matching is not None:
        if params.set_exact_quantity:
            matching.quantity = params.quantity
        else:
            matching.quantity = min(20, int(matching.quantity) + params.quantity)
    else:
        db.add(
            CartItem(
                id=str(uuid.uuid4()),
                user_id=user.id,
                restaurant_id=restaurant.id,
                dish_id=dish.id,
                quantity=params.quantity,
                added_by="host",
            )
        )

    await db.commit()
    cart = await _build_cart_state(db, user)
    return AddToCartOutput(ok=True, cart=cart, warning=cart.budget_warning)


async def remove_from_cart(db: AsyncSession, user: User, dish_id: str) -> ViewCartOutput:
    await db.execute(
        delete(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish_id)
    )
    await db.commit()
    return await view_cart(db, user)


async def clear_cart(db: AsyncSession, user: User) -> ViewCartOutput:
    await db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    await db.commit()
    return await view_cart(db, user)


# ---------------------------------------------------------------------------
# Orders & Confirmation Gate
# ---------------------------------------------------------------------------


async def _revalidate_cart(db: AsyncSession, user: User, cart: CartState) -> GuardrailError | None:
    if not cart.items or not cart.restaurant_id:
        return GuardrailError(code="EMPTY_CART", message="Your cart is empty.")

    rest_res = await db.execute(select(Restaurant).where(Restaurant.id == cart.restaurant_id))
    restaurant = rest_res.scalar_one_or_none()
    if restaurant is None:
        return GuardrailError(code="NOT_FOUND", message="Restaurant no longer exists.")
    if not restaurant.is_open:
        return GuardrailError(
            code="CLOSED_RESTAURANT",
            message=f"'{restaurant.name}' is currently closed and cannot accept orders.",
            details={"restaurant_id": restaurant.id},
        )

    dish_ids = [line.dish_id for line in cart.items]
    dishes_res = await db.execute(select(Dish).where(Dish.id.in_(dish_ids)))
    dish_map = {d.id: d for d in dishes_res.scalars().all()}

    for line in cart.items:
        dish = dish_map.get(line.dish_id)
        if dish is None:
            return GuardrailError(
                code="NOT_FOUND",
                message=f"Dish '{line.dish_name}' is no longer available.",
                details={"dish_id": line.dish_id},
            )
        err = _validate_dish_for_user(user, dish, restaurant)
        if err is not None:
            return err
    return None


async def preview_order(
    db: AsyncSession,
    user: User,
    params: PreviewOrderInput | None = None,
) -> PreviewOrderOutput:
    req = params or PreviewOrderInput()
    cart = await _build_cart_state(db, user)
    if not cart.items:
        return PreviewOrderOutput(
            ok=False,
            error=GuardrailError(code="EMPTY_CART", message="Your cart is empty. Add items before previewing an order."),
        )

    err = await _revalidate_cart(db, user, cart)
    if err is not None:
        return PreviewOrderOutput(ok=False, cart=cart, error=err)

    threshold = float(get_settings().high_value_threshold_inr)
    effective_budget = float(req.budget_override) if req.budget_override is not None else float(user.budget)
    budget_warning, high_value_required = check_budget(cart.total, effective_budget, threshold)
    cart.budget_warning = budget_warning
    cart.high_value_required = high_value_required

    warnings: list[str] = []
    if budget_warning:
        warnings.append(budget_warning)
    if high_value_required:
        warnings.append(
            f"High-value order (₹{cart.total:.2f} > ₹{threshold:.2f}). Explicit re-confirmation is required."
        )

    token = await issue_confirmation(
        db=db,
        user_id=user.id,
        cart_hash=cart.cart_hash,
        total=cart.total,
        high_value_required=high_value_required,
    )
    expires_at = token.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    return PreviewOrderOutput(
        ok=True,
        confirmation_id=token.id,
        expires_at=expires_at,
        cart=cart,
        high_value_reconfirm_required=high_value_required,
        warnings=warnings,
    )


async def place_order(
    db: AsyncSession,
    user: User,
    params: PlaceOrderInput,
) -> PlaceOrderOutput:
    cart = await _build_cart_state(db, user)
    if not cart.items or not cart.restaurant_id:
        return PlaceOrderOutput(
            ok=False,
            error=GuardrailError(code="EMPTY_CART", message="Your cart is empty."),
        )

    err = await _revalidate_cart(db, user, cart)
    if err is not None:
        return PlaceOrderOutput(ok=False, error=err)

    token_err = await consume_and_verify_confirmation(
        db=db,
        user_id=user.id,
        confirmation_id=params.confirmation_id,
        cart_hash=cart.cart_hash,
        high_value_confirmed=params.high_value_confirmed,
    )
    if token_err is not None:
        return PlaceOrderOutput(ok=False, error=token_err)

    now = datetime.now(timezone.utc)
    history = [
        {
            "status": OrderStatus.PLACED.value,
            "timestamp": now.isoformat(),
            "note": "Order placed.",
        }
    ]
    order = Order(
        id=str(uuid.uuid4()),
        user_id=user.id,
        restaurant_id=cart.restaurant_id,
        restaurant_name=cart.restaurant_name or "",
        status=OrderStatus.PLACED.value,
        items=[line.model_dump(mode="json") for line in cart.items],
        subtotal=cart.subtotal,
        delivery_fee=cart.delivery_fee,
        taxes=cart.taxes,
        total=cart.total,
        eta_min=cart.eta_min,
        delivery_address=user.address or user.city,
        status_history=history,
        created_at=now,
        updated_at=now,
    )
    db.add(order)
    await db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    await db.commit()
    await db.refresh(order)

    broadcaster.publish(
        user.id,
        {
            "event": "order_status",
            "order_id": order.id,
            "restaurant_name": order.restaurant_name,
            "status": order.status,
            "eta_min": order.eta_min,
            "updated_at": now.isoformat(),
            "note": "Order placed.",
            "status_history": history,
        },
    )
    schedule_order_simulation(order.id, user.id)

    return PlaceOrderOutput(ok=True, order=_order_to_record(order))


async def track_order(
    db: AsyncSession,
    user: User,
    params: TrackOrderInput,
) -> TrackOrderOutput:
    res = await db.execute(select(Order).where(Order.id == params.order_id))
    order = res.scalar_one_or_none()
    if order is None:
        return TrackOrderOutput(
            ok=False,
            error=GuardrailError(code="NOT_FOUND", message=f"Order '{params.order_id}' not found."),
        )
    if order.user_id != user.id:
        return TrackOrderOutput(
            ok=False,
            error=GuardrailError(
                code="UNAUTHORIZED_USER",
                message="You are not authorized to access this order.",
                details={"order_id": params.order_id},
            ),
        )
    return TrackOrderOutput(ok=True, order=_order_to_record(order))


async def cancel_order(
    db: AsyncSession,
    user: User,
    params: CancelOrderInput,
) -> CancelOrderOutput:
    res = await db.execute(select(Order).where(Order.id == params.order_id))
    order = res.scalar_one_or_none()
    if order is None:
        return CancelOrderOutput(
            ok=False,
            error=GuardrailError(code="NOT_FOUND", message=f"Order '{params.order_id}' not found."),
        )
    if order.user_id != user.id:
        return CancelOrderOutput(
            ok=False,
            error=GuardrailError(
                code="UNAUTHORIZED_USER",
                message="You are not authorized to cancel this order.",
                details={"order_id": params.order_id},
            ),
        )
    if order.status not in CANCELLABLE_STATUSES:
        return CancelOrderOutput(
            ok=False,
            error=GuardrailError(
                code="CANNOT_CANCEL",
                message=f"Order cannot be cancelled while in status '{order.status}'. Only PLACED or ACCEPTED orders can be cancelled.",
                details={"order_id": order.id, "status": order.status},
            ),
        )

    now = datetime.now(timezone.utc)
    note = params.reason or "User requested cancellation"
    history = list(order.status_history or [])
    history.append(
        {
            "status": OrderStatus.CANCELLED.value,
            "timestamp": now.isoformat(),
            "note": note,
        }
    )
    order.status = OrderStatus.CANCELLED.value
    order.status_history = history
    order.updated_at = now
    await db.commit()
    await db.refresh(order)

    broadcaster.publish(
        user.id,
        {
            "event": "order_status",
            "order_id": order.id,
            "restaurant_name": order.restaurant_name,
            "status": OrderStatus.CANCELLED.value,
            "eta_min": order.eta_min,
            "updated_at": now.isoformat(),
            "note": note,
            "status_history": history,
        },
    )
    return CancelOrderOutput(ok=True, order=_order_to_record(order))


async def list_orders(
    db: AsyncSession,
    user: User,
    limit: int = 20,
) -> list[OrderRecord]:
    res = await db.execute(
        select(Order)
        .where(Order.user_id == user.id)
        .order_by(Order.created_at.desc())
        .limit(max(1, min(limit, 100)))
    )
    return [_order_to_record(o) for o in res.scalars().all()]


# ---------------------------------------------------------------------------
# Group Orders
# ---------------------------------------------------------------------------


def _generate_share_code(length: int = 6) -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


async def _group_to_view(db: AsyncSession, group: GroupOrder) -> GroupOrderView:
    members = list(group.members or [])
    items = [CartLine(**line) if isinstance(line, dict) else line for line in (group.items or [])]
    union_allergens: set[str] = set()
    diets: list[str] = []
    for m in members:
        union_allergens.update(normalize_allergens(m.get("allergens") or []))
        if m.get("diet"):
            diets.append(m["diet"])
    strictest = strictest_diet(diets) if diets else DietType.nonveg

    restaurant_name: str | None = None
    if group.restaurant_id:
        rest_res = await db.execute(
            select(Restaurant.name).where(Restaurant.id == group.restaurant_id)
        )
        restaurant_name = rest_res.scalar_one_or_none()
    elif items:
        restaurant_name = items[0].restaurant_name

    subtotal = round(sum(line.line_total for line in items), 2)
    sub, _delivery, _taxes, total = _calc_bill(subtotal)

    return GroupOrderView(
        share_code=group.share_code,
        host_user_id=group.host_user_id,
        restaurant_id=group.restaurant_id,
        restaurant_name=restaurant_name,
        members=members,
        items=items,
        union_allergens=sorted(union_allergens),
        strictest_diet=strictest,
        subtotal=sub,
        total=total,
        status=group.status,
    )


async def create_group_order(
    db: AsyncSession,
    host: User,
    restaurant_id: str | None = None,
) -> GroupOrderView:
    code = _generate_share_code()
    for _ in range(10):
        exists = await db.execute(select(GroupOrder.id).where(GroupOrder.share_code == code))
        if exists.scalar_one_or_none() is None:
            break
        code = _generate_share_code()

    if restaurant_id:
        rest_res = await db.execute(select(Restaurant).where(Restaurant.id == restaurant_id))
        if rest_res.scalar_one_or_none() is None:
            raise LookupError(f"Restaurant '{restaurant_id}' not found.")

    group = GroupOrder(
        id=str(uuid.uuid4()),
        share_code=code,
        host_user_id=host.id,
        restaurant_id=restaurant_id,
        status="OPEN",
        members=[
            {
                "name": host.name,
                "diet": DietType(host.diet).value,
                "allergens": sorted(normalize_allergens(host.allergens or [])),
            }
        ],
        items=[],
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)
    return await _group_to_view(db, group)


async def get_group_order(db: AsyncSession, code: str) -> GroupOrderView | None:
    res = await db.execute(select(GroupOrder).where(GroupOrder.share_code == code.upper()))
    group = res.scalar_one_or_none()
    if group is None:
        return None
    return await _group_to_view(db, group)


async def join_group_order(
    db: AsyncSession,
    code: str,
    member: GroupMemberJoin,
) -> GroupOrderView | None:
    res = await db.execute(select(GroupOrder).where(GroupOrder.share_code == code.upper()))
    group = res.scalar_one_or_none()
    if group is None:
        return None

    members = list(group.members or [])
    members.append(
        {
            "name": member.name.strip() or "Guest",
            "diet": member.diet.value,
            "allergens": sorted(normalize_allergens(member.allergens or [])),
        }
    )
    group.members = members
    await db.commit()
    await db.refresh(group)
    return await _group_to_view(db, group)


async def add_group_item(
    db: AsyncSession,
    code: str,
    dish_id: str,
    quantity: int = 1,
    added_by: str = "guest",
) -> tuple[GroupOrderView | None, GuardrailError | None]:
    res = await db.execute(select(GroupOrder).where(GroupOrder.share_code == code.upper()))
    group = res.scalar_one_or_none()
    if group is None:
        return None, GuardrailError(code="NOT_FOUND", message=f"Group order '{code}' not found.")

    if group.status != "OPEN":
        return await _group_to_view(db, group), GuardrailError(
            code="CART_MISMATCH",
            message="This group order is no longer open for new items.",
        )

    dish_res = await db.execute(select(Dish).where(Dish.id == dish_id))
    dish = dish_res.scalar_one_or_none()
    if dish is None:
        return await _group_to_view(db, group), GuardrailError(
            code="NOT_FOUND",
            message=f"Dish '{dish_id}' not found.",
        )

    rest_res = await db.execute(select(Restaurant).where(Restaurant.id == dish.restaurant_id))
    restaurant = rest_res.scalar_one_or_none()
    if restaurant is None:
        return await _group_to_view(db, group), GuardrailError(
            code="NOT_FOUND",
            message=f"Restaurant for dish '{dish.name}' not found.",
        )

    if not restaurant.is_open:
        return await _group_to_view(db, group), GuardrailError(
            code="CLOSED_RESTAURANT",
            message=f"'{restaurant.name}' is currently closed.",
        )
    if not dish.in_stock:
        return await _group_to_view(db, group), GuardrailError(
            code="NOT_FOUND",
            message=f"'{dish.name}' is currently out of stock.",
        )
    if group.restaurant_id and group.restaurant_id != restaurant.id:
        return await _group_to_view(db, group), GuardrailError(
            code="CART_MISMATCH",
            message="Group order items must all come from the same restaurant.",
            details={"group_restaurant_id": group.restaurant_id, "dish_restaurant_id": restaurant.id},
        )

    members = list(group.members or [])
    union_allergens: set[str] = set()
    diets: list[str] = []
    for m in members:
        union_allergens.update(normalize_allergens(m.get("allergens") or []))
        if m.get("diet"):
            diets.append(m["diet"])
    group_diet = strictest_diet(diets) if diets else DietType.nonveg

    diet_err = check_diet_conflict(group_diet, dish.is_veg, dish.jain_friendly, dish.contains_egg)
    if diet_err is not None:
        diet_err.message = f"Group {diet_err.message}"
        return await _group_to_view(db, group), diet_err

    allergen_err = check_allergen_conflict(
        union_allergens,
        _effective_dish_allergens(dish),
        dish.name,
        dish.description or "",
    )
    if allergen_err is not None:
        allergen_err.message = f"Group {allergen_err.message}"
        return await _group_to_view(db, group), allergen_err

    qty = max(1, min(int(quantity), 20))
    unit_price = round(float(dish.price), 2)
    items = [dict(line) if isinstance(line, dict) else line.model_dump(mode="json") for line in (group.items or [])]
    items.append(
        CartLine(
            dish_id=dish.id,
            dish_name=dish.name,
            restaurant_id=restaurant.id,
            restaurant_name=restaurant.name,
            quantity=qty,
            unit_price=unit_price,
            line_total=round(unit_price * qty, 2),
            is_veg=bool(dish.is_veg),
            jain_friendly=bool(dish.jain_friendly),
            spice_level=int(dish.spice_level),
            allergens=_effective_dish_allergens(dish),
            added_by=(added_by or "guest").strip() or "guest",
        ).model_dump(mode="json")
    )
    group.restaurant_id = restaurant.id
    group.items = items
    await db.commit()
    await db.refresh(group)
    return await _group_to_view(db, group), None


async def import_group_to_host_cart(
    db: AsyncSession,
    host: User,
    code: str,
    replace_existing: bool = True,
) -> AddToCartOutput:
    res = await db.execute(select(GroupOrder).where(GroupOrder.share_code == code.upper()))
    group = res.scalar_one_or_none()
    if group is None:
        return AddToCartOutput(
            ok=False,
            error=GuardrailError(code="NOT_FOUND", message=f"Group order '{code}' not found."),
        )
    if group.host_user_id != host.id:
        return AddToCartOutput(
            ok=False,
            error=GuardrailError(
                code="UNAUTHORIZED_USER",
                message="Only the group order host can import it to checkout.",
            ),
        )
    group_items = list(group.items or [])
    if not group_items or not group.restaurant_id:
        return AddToCartOutput(
            ok=False,
            error=GuardrailError(code="EMPTY_CART", message="Group order has no items yet."),
        )

    rest_res = await db.execute(select(Restaurant).where(Restaurant.id == group.restaurant_id))
    restaurant = rest_res.scalar_one_or_none()
    if restaurant is None or not restaurant.is_open:
        return AddToCartOutput(
            ok=False,
            error=GuardrailError(
                code="CLOSED_RESTAURANT",
                message="The group order's restaurant is currently closed.",
            ),
        )

    # Re-validate every group item against group union allergens & strictest diet
    members = list(group.members or [])
    union_allergens: set[str] = set(normalize_allergens(host.allergens or []))
    diets: list[str] = [DietType(host.diet).value]
    for m in members:
        union_allergens.update(normalize_allergens(m.get("allergens") or []))
        if m.get("diet"):
            diets.append(m["diet"])
    group_diet = strictest_diet(diets)

    dish_ids = [item["dish_id"] for item in group_items]
    dishes_res = await db.execute(select(Dish).where(Dish.id.in_(dish_ids)))
    dish_map = {d.id: d for d in dishes_res.scalars().all()}

    for item in group_items:
        dish = dish_map.get(item["dish_id"])
        if dish is None or not dish.in_stock:
            return AddToCartOutput(
                ok=False,
                error=GuardrailError(
                    code="NOT_FOUND",
                    message=f"Dish '{item.get('dish_name', item['dish_id'])}' is no longer available.",
                ),
            )
        diet_err = check_diet_conflict(group_diet, dish.is_veg, dish.jain_friendly, dish.contains_egg)
        if diet_err is not None:
            return AddToCartOutput(ok=False, error=diet_err)
        allergen_err = check_allergen_conflict(
            union_allergens,
            _effective_dish_allergens(dish),
            dish.name,
            dish.description or "",
        )
        if allergen_err is not None:
            return AddToCartOutput(ok=False, error=allergen_err)

    if replace_existing:
        await db.execute(delete(CartItem).where(CartItem.user_id == host.id))

    for item in group_items:
        db.add(
            CartItem(
                id=str(uuid.uuid4()),
                user_id=host.id,
                restaurant_id=group.restaurant_id,
                dish_id=item["dish_id"],
                quantity=int(item.get("quantity", 1)),
                added_by=item.get("added_by", "guest"),
            )
        )

    group.status = "CHECKED_OUT"
    await db.commit()
    cart = await _build_cart_state(db, host)
    return AddToCartOutput(ok=True, cart=cart, warning=cart.budget_warning)
