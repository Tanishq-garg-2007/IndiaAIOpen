"""Commerce facade and order submission, tracking and cancellation."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.cart import (
    _build_cart_state, _check_cart_limits, _invalidate_previews, _lock_cart, _revalidate_cart,
    add_to_cart, clear_cart, remove_from_cart, view_cart,
)
from app.commerce.catalog import get_menu, search_restaurants
from app.commerce.checkout_policy import CheckoutPolicy, _cart_budget, _lowest_limit, _merge_cart_restrictions
from app.commerce.groups import (
    add_group_item, create_group_order, get_group_order, import_group_to_host_cart,
    join_group_order, remove_group_member,
)
from app.commerce.helpers import (
    DELIVERY_FEE_INR, TAX_RATE, _calc_bill, _dish_matches_filters, _dish_to_item,
    _effective_dish_allergens, _generate_share_code, _order_to_record, _restaurant_to_summary,
    _validate_dish_for_user, compute_eta_min, haversine_km,
)
from app.commerce.simulator import broadcaster, cancel_order_simulation, schedule_order_simulation
from app.config import get_settings
from app.db.models import CartItem, ConfirmationToken, Order, User
from app.guardrails.confirmation import consume_and_verify_confirmation, issue_confirmation, read_valid_confirmation
from app.guardrails.safety import check_budget, normalize_allergens
from app.schemas.contracts import (
    CancelOrderInput, CancelOrderOutput, DietType, GuardrailError, OrderRecord,
    OrderStatus, PlaceOrderInput, PlaceOrderOutput, PreviewOrderInput, PreviewOrderOutput,
    TrackOrderInput, TrackOrderOutput,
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


async def preview_order(
    db: AsyncSession,
    user: User,
    params: PreviewOrderInput | None = None,
) -> PreviewOrderOutput:
    req = params or PreviewOrderInput()
    await _lock_cart(db, user)
    cart = await _build_cart_state(db, user, lock_catalog=True)
    if not cart.items:
        return PreviewOrderOutput(
            ok=False,
            error=GuardrailError(code="EMPTY_CART", message="Your cart is empty. Add items before previewing an order."),
        )

    delivery_address = (user.address or user.city).strip()
    if req.address and req.address.strip() and req.address.strip().casefold() != delivery_address.casefold():
        return PreviewOrderOutput(ok=False, cart=cart, error=GuardrailError(
            code="DELIVERY_ADDRESS_UNVERIFIED",
            message="Update the delivery address and location in your profile before requesting a new preview.",
        ))

    requested_limit = _lowest_limit(req.max_total, req.budget_override)
    explicit_limit = _lowest_limit(user.cart_max_total, requested_limit)
    budget = _cart_budget(user, requested_limit)
    restrictions = _merge_cart_restrictions(
        user, (req.diet,) if req.diet else (), req.exclude_allergens, req.max_eta_min,
    )
    err = (
        _check_cart_limits(cart, explicit_limit, restrictions.max_eta_min)
        or await _revalidate_cart(db, user, cart, restrictions.diets, restrictions.allergens)
    )
    if err is not None:
        return PreviewOrderOutput(ok=False, cart=cart, error=err)

    threshold = float(get_settings().high_value_threshold_inr)
    budget_warning, high_value_required = check_budget(cart.total, float(user.budget), threshold)
    cart.budget_warning = budget_warning
    cart.high_value_required = high_value_required
    cart.max_total = budget

    warnings: list[str] = []
    if budget_warning:
        warnings.append(budget_warning)
    if high_value_required:
        warnings.append(
            f"High-value order (₹{cart.total:.2f} > ₹{threshold:.2f}). Explicit re-confirmation is required."
        )

    policy = CheckoutPolicy(
        diets=list(dict.fromkeys((DietType(user.diet), *restrictions.diets))),
        allergens=sorted(normalize_allergens([*(user.allergens or []), *restrictions.allergens])),
        max_total=budget,
        # A later ETA may improve, but it must not exceed the quote the user saw.
        max_eta_min=cart.eta_min,
        city=user.city,
        lat=user.lat,
        lng=user.lng,
    )
    await _invalidate_previews(db, user, bump_revision=False)
    user.cart_max_total = _lowest_limit(user.cart_max_total, requested_limit)
    user.cart_restrictions = restrictions.model_dump(mode="json")
    token = await issue_confirmation(
        db=db,
        user_id=user.id,
        cart_hash=cart.cart_hash,
        total=cart.total,
        high_value_required=high_value_required,
        delivery_address=delivery_address,
        checkout_policy=policy.model_dump(mode="json"),
    )
    expires_at = token.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    return PreviewOrderOutput(
        ok=True,
        confirmation_id=token.id,
        expires_at=expires_at,
        delivery_address=delivery_address,
        cart=cart,
        high_value_reconfirm_required=high_value_required,
        warnings=warnings,
    )


async def place_order(
    db: AsyncSession,
    user: User,
    params: PlaceOrderInput,
) -> PlaceOrderOutput:
    await _lock_cart(db, user)
    cart = await _build_cart_state(db, user, lock_catalog=True)
    if not cart.items or not cart.restaurant_id:
        return PlaceOrderOutput(
            ok=False,
            error=GuardrailError(code="EMPTY_CART", message="Your cart is empty."),
        )

    # Enforce explicit cart_max_total (if set); default profile budget warns rather than blocking >₹2,000 confirmation.
    err = _check_cart_limits(cart, user.cart_max_total, None)
    if err is not None:
        return PlaceOrderOutput(ok=False, error=err)

    preview = await read_valid_confirmation(db, user.id, params.confirmation_id, cart.cart_hash)
    if isinstance(preview, GuardrailError):
        return PlaceOrderOutput(ok=False, error=preview)
    try:
        policy = CheckoutPolicy.model_validate(preview.checkout_policy)
    except ValidationError:
        return PlaceOrderOutput(ok=False, error=GuardrailError(
            code="INVALID_CONFIRMATION", message="Please preview the cart again to approve its current delivery and safety checks.",
        ))
    delivery_address = (user.address or user.city).strip()
    if (user.city, user.lat, user.lng, delivery_address) != (
        policy.city, policy.lat, policy.lng, preview.delivery_address,
    ):
        return PlaceOrderOutput(ok=False, error=GuardrailError(
            code="CART_MISMATCH", message="The delivery location changed. Please review a new preview.",
        ))
    err = (
        _check_cart_limits(cart, user.cart_max_total, policy.max_eta_min)
        or await _revalidate_cart(db, user, cart, tuple(policy.diets), policy.allergens)
    )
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
            reconfirmation_id=params.reconfirmation_id,
        )
        if token_err is not None:
            if token_err.code == "HIGH_VALUE_RECONFIRM_REQUIRED" and token_err.details.get("reconfirmation_id"):
                await db.execute(
                    update(ConfirmationToken)
                    .where(ConfirmationToken.id == params.confirmation_id.strip())
                    .values(reconfirmation_requested=True, reconfirmation_id=token_err.details["reconfirmation_id"])
                )
                await db.commit()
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
            delivery_address=delivery_address,
            status_history=history,
            created_at=now,
            updated_at=now,
        )
        db.add(order)
        await db.execute(delete(CartItem).where(CartItem.user_id == user.id))
        user.cart_max_total = None
        user.cart_restrictions = None
        await _invalidate_previews(db, user)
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
    upd = await db.execute(
        update(Order)
        .where(
            Order.id == order.id,
            Order.user_id == user.id,
            Order.status == order.status,
        )
        .values(
            status=OrderStatus.CANCELLED.value,
            status_history=history,
            updated_at=now,
        )
    )
    if (upd.rowcount or 0) != 1:
        await db.rollback()
        fresh = (
            await db.execute(
                select(Order).where(Order.id == order.id, Order.user_id == user.id)
            )
        ).scalar_one_or_none()
        cur_status = fresh.status if fresh is not None else order.status
        return CancelOrderOutput(
            ok=False,
            error=GuardrailError(
                code="CANNOT_CANCEL",
                message=(
                    f"Order cannot be cancelled while in status '{cur_status}'. "
                    "Only PLACED or ACCEPTED orders can be cancelled."
                ),
                details={"order_id": order.id, "status": cur_status},
            ),
        )
    await db.commit()
    await db.refresh(order)
    cancel_order_simulation(order.id)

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
    *,
    offset: int = 0,
) -> list[OrderRecord]:
    res = await db.execute(
        select(Order)
        .where(Order.user_id == user.id)
        .order_by(Order.created_at.desc(), Order.id.desc())
        .offset(offset)
        .limit(max(1, min(limit, 100)))
    )
    return [_order_to_record(o) for o in res.scalars().all()]
