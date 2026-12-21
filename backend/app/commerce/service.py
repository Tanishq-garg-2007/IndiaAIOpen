"""Core async commerce service enforcing deterministic code-level guardrails."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.helpers import (
    DELIVERY_FEE_INR,
    TAX_RATE,
    _calc_bill,
    _compute_group_constraints,
    _dish_matches_filters,
    _dish_to_compact_match,
    _dish_to_item,
    _effective_dish_allergens,
    _generate_share_code,
    _is_dish_safe_for_user,
    _order_to_record,
    _restaurant_to_summary,
    _validate_dish_for_user,
    compute_eta_min,
    haversine_km,
)
from app.commerce.simulator import broadcaster, schedule_order_simulation
from app.config import get_settings
from app.db.models import CartItem, ConfirmationToken, Dish, GroupOrder, Order, Restaurant, User
from app.guardrails.confirmation import (
    _as_utc,
    _bind_user_cart_hash,
    compute_cart_hash,
    consume_and_verify_confirmation,
    issue_confirmation,
)
from app.guardrails.safety import (
    check_allergen_conflict,
    check_budget,
    check_diet_conflict,
    normalize_allergens,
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
    SearchRestaurantsInput,
    SearchRestaurantsOutput,
    TrackOrderInput,
    TrackOrderOutput,
    ViewCartOutput,
    normalize_city,
)

CANCELLABLE_STATUSES = {OrderStatus.PLACED.value, OrderStatus.ACCEPTED.value}

__all__ = [
    "CANCELLABLE_STATUSES",
    "DELIVERY_FEE_INR",
    "TAX_RATE",
    "haversine_km",
    "compute_eta_min",
    "_calc_bill",
    "_effective_dish_allergens",
    "_restaurant_to_summary",
    "_dish_to_item",
    "_order_to_record",
    "_dish_matches_filters",
    "_validate_dish_for_user",
    "_generate_share_code",
]


# ---------------------------------------------------------------------------
# Catalog & Menu
# ---------------------------------------------------------------------------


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

    restaurants = list((await db.execute(stmt)).scalars().all())

    min_spice = getattr(params, "min_spice", None)
    max_eta_min = getattr(params, "max_eta_min", None)
    dish_q = (params.dish_query or "").strip()
    has_dish_filter = any(
        [
            params.query,
            dish_q,
            params.diet is not None,
            params.max_price is not None,
            params.max_spice is not None,
            min_spice is not None,
            bool(params.exclude_allergens),
        ]
    )

    matched_by_rest: dict[str, list[Dish]] = {}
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
            ]
            if matching_dishes:
                filtered.append(rest)
                matched_by_rest[rest.id] = matching_dishes
        restaurants = filtered

    summaries = [_restaurant_to_summary(r, user) for r in restaurants]
    if max_eta_min is not None:
        summaries = [s for s in summaries if s.eta_min <= int(max_eta_min)]
    summaries.sort(key=lambda r: (not r.is_open, -r.rating, r.eta_min))
    top_summaries = summaries[: params.limit]

    if params.include_matching_dishes and top_summaries:
        if not has_dish_filter:
            top_ids = [r.id for r in top_summaries]
            dishes_res = await db.execute(
                select(Dish).where(Dish.restaurant_id.in_(top_ids), Dish.in_stock.is_(True))
            )
            for d in dishes_res.scalars().all():
                matched_by_rest.setdefault(d.restaurant_id, []).append(d)
        for summary in top_summaries:
            safe_dishes = [
                d
                for d in matched_by_rest.get(summary.id, [])
                if d.in_stock and _is_dish_safe_for_user(user, d)
            ]
            safe_dishes.sort(key=lambda d: (-float(d.rating), float(d.price)))
            summary.matching_dishes = [_dish_to_compact_match(d) for d in safe_dishes[:3]]

    applied_filters: dict[str, Any] = {}
    if city:
        applied_filters["city"] = city
    if params.query:
        applied_filters["query"] = params.query
    if dish_q:
        applied_filters["dish_query"] = dish_q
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
) -> GetMenuOutput:
    rest_res = await db.execute(select(Restaurant).where(Restaurant.id == params.restaurant_id))
    restaurant = rest_res.scalar_one_or_none()
    if restaurant is None:
        raise LookupError(f"Restaurant '{params.restaurant_id}' not found.")

    dishes_res = await db.execute(select(Dish).where(Dish.restaurant_id == restaurant.id))
    all_dishes = list(dishes_res.scalars().all())

    min_spice = getattr(params, "min_spice", None)
    filtered = [
        d
        for d in all_dishes
        if _dish_matches_filters(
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
    if not restaurant.is_open:
        notes.append("Restaurant is currently closed and cannot accept orders.")

    selected = filtered[: params.limit]
    profile_conflicts = sum(1 for d in selected if not _is_dish_safe_for_user(user, d))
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
            union_allergens=[],
        )

    lines: list[CartLine] = []
    subtotal = 0.0
    max_prep = 0
    restaurant = rows[0][2]
    all_allergens: set[str] = set()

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
    cart = await _build_cart_state(db, user)
    active_confirmation_id: str | None = None
    high_value_reconfirm_required = False
    if cart.items and cart.cart_hash:
        bound_hash = _bind_user_cart_hash(user.id, cart.cart_hash)
        now = datetime.now(timezone.utc)
        tok_res = await db.execute(
            select(ConfirmationToken)
            .where(
                ConfirmationToken.user_id == user.id,
                ConfirmationToken.cart_hash == bound_hash,
                ConfirmationToken.used.is_(False),
            )
            .order_by(ConfirmationToken.created_at.desc())
        )
        for token in tok_res.scalars().all():
            if _as_utc(token.expires_at) > now:
                active_confirmation_id = token.id
                threshold = float(get_settings().high_value_threshold_inr)
                high_value_reconfirm_required = (
                    bool(token.high_value_required) or round(float(token.total), 2) > threshold
                )
                break
    return ViewCartOutput(
        cart=cart,
        active_confirmation_id=active_confirmation_id,
        high_value_reconfirm_required=high_value_reconfirm_required,
    )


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

    delivery_address = req.address.strip() if req.address and req.address.strip() else None
    token = await issue_confirmation(
        db=db,
        user_id=user.id,
        cart_hash=cart.cart_hash,
        total=cart.total,
        high_value_required=high_value_required,
        delivery_address=delivery_address,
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

    try:
        token_err = await consume_and_verify_confirmation(
            db=db,
            user_id=user.id,
            confirmation_id=params.confirmation_id,
            cart_hash=cart.cart_hash,
            high_value_confirmed=params.high_value_confirmed,
            auto_commit=False,
        )
        if token_err is not None:
            return PlaceOrderOutput(ok=False, error=token_err)

        addr_res = await db.execute(
            select(ConfirmationToken.delivery_address).where(
                ConfirmationToken.id == params.confirmation_id.strip(),
                ConfirmationToken.user_id == user.id,
            )
        )
        token_address = addr_res.scalar_one_or_none()
        delivery_address = (
            token_address.strip()
            if isinstance(token_address, str) and token_address.strip()
            else (user.address or user.city)
        )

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
            delivery_address=delivery_address,
            status_history=history,
            created_at=now,
            updated_at=now,
        )
        db.add(order)
        await db.execute(delete(CartItem).where(CartItem.user_id == user.id))
        await db.commit()
    except Exception:
        await db.rollback()
        raise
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


async def _group_to_view(db: AsyncSession, group: GroupOrder) -> GroupOrderView:
    members = list(group.members or [])
    items = [CartLine(**line) if isinstance(line, dict) else line for line in (group.items or [])]
    union_allergens, strictest = _compute_group_constraints(members)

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
    if group.status != "OPEN":
        raise ValueError("This group order is no longer open for new members.")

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

    union_allergens, group_diet = _compute_group_constraints(list(group.members or []))

    cleaned_desc, _ = sanitize_text(dish.description)
    diet_err = check_diet_conflict(
        group_diet,
        dish.is_veg,
        dish.jain_friendly,
        dish.contains_egg,
        dish_name=dish.name,
        dish_desc=cleaned_desc,
    )
    if diet_err is not None:
        diet_err.message = f"Group {diet_err.message}"
        return await _group_to_view(db, group), diet_err

    allergen_err = check_allergen_conflict(
        union_allergens,
        _effective_dish_allergens(dish),
        dish.name,
        cleaned_desc,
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
    union_allergens, group_diet = _compute_group_constraints(list(group.members or []), host=host)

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
        cleaned_desc, _ = sanitize_text(dish.description)
        diet_err = check_diet_conflict(
            group_diet,
            dish.is_veg,
            dish.jain_friendly,
            dish.contains_egg,
            dish_name=dish.name,
            dish_desc=cleaned_desc,
        )
        if diet_err is not None:
            return AddToCartOutput(ok=False, error=diet_err)
        allergen_err = check_allergen_conflict(
            union_allergens,
            _effective_dish_allergens(dish),
            dish.name,
            cleaned_desc,
        )
        if allergen_err is not None:
            return AddToCartOutput(ok=False, error=allergen_err)

    existing_res = await db.execute(select(CartItem).where(CartItem.user_id == host.id))
    existing_items = list(existing_res.scalars().all())
    if replace_existing:
        await db.execute(delete(CartItem).where(CartItem.user_id == host.id))
        existing_items = []
    else:
        other_rest_ids = {
            item.restaurant_id for item in existing_items if item.restaurant_id != group.restaurant_id
        }
        if other_rest_ids:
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
                        "new_restaurant_id": group.restaurant_id,
                    },
                ),
            )

    aggregated: dict[str, dict[str, Any]] = {}
    for item in group_items:
        did = item["dish_id"]
        qty = max(1, int(item.get("quantity", 1)))
        if did in aggregated:
            aggregated[did]["quantity"] = min(20, aggregated[did]["quantity"] + qty)
        else:
            aggregated[did] = {
                "quantity": min(20, qty),
                "added_by": item.get("added_by", "guest"),
            }

    existing_by_dish = {item.dish_id: item for item in existing_items}
    for did, entry in aggregated.items():
        if did in existing_by_dish:
            existing_by_dish[did].quantity = min(
                20, int(existing_by_dish[did].quantity) + entry["quantity"]
            )
        else:
            db.add(
                CartItem(
                    id=str(uuid.uuid4()),
                    user_id=host.id,
                    restaurant_id=group.restaurant_id,
                    dish_id=did,
                    quantity=entry["quantity"],
                    added_by=entry["added_by"],
                )
            )

    group.status = "CHECKED_OUT"
    await db.commit()
    cart = await _build_cart_state(db, host)
    return AddToCartOutput(ok=True, cart=cart, warning=cart.budget_warning)
