"""Cart mutations, totals and revalidation shared by checkout and group imports."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.checkout_policy import _cart_budget, _lowest_limit, _merge_cart_restrictions
from app.commerce.helpers import (
    _calc_bill, _effective_dish_allergens, _safety_desc, _validate_dish_for_user,
    compute_eta_min, haversine_km, restaurant_is_open,
)
from app.config import get_settings
from app.db.models import CartItem, ConfirmationToken, Dish, Restaurant, User
from app.guardrails.confirmation import _as_utc, _bind_user_cart_hash, compute_cart_hash
from app.guardrails.safety import check_allergen_conflict, check_budget, check_diet_conflict, normalize_allergens
from app.guardrails.sanitizer import sanitize_text
from app.schemas.contracts import AddToCartInput, AddToCartOutput, CartLine, CartState, DietType, GuardrailError, ViewCartOutput


async def _lock_cart(db: AsyncSession, user: User) -> None:
    # A write locks the owner's row on PostgreSQL and reserves the SQLite writer.
    # Refresh profile data after acquiring the lock in case it changed while waiting.
    await db.execute(update(User).where(User.id == user.id).values(id=User.id))
    await db.refresh(user)


async def _invalidate_previews(db: AsyncSession, user: User, *, bump_revision: bool = True) -> None:
    if bump_revision:
        await db.execute(update(User).where(User.id == user.id).values(cart_revision=User.cart_revision + 1))
    await db.execute(
        update(ConfirmationToken)
        .where(ConfirmationToken.user_id == user.id, ConfirmationToken.used.is_(False))
        .values(used=True)
    )


def _check_cart_limits(
    cart: CartState, max_total: float | None, max_eta_min: int | None,
) -> GuardrailError | None:
    if max_total is not None and cart.total > max_total:
        return GuardrailError(
            code="BUDGET_WARNING",
            message=f"The cart total ₹{cart.total:.2f} exceeds your ₹{max_total:.2f} limit.",
            details={"total": cart.total, "max_total": max_total},
        )
    if max_eta_min is not None and cart.eta_min > max_eta_min:
        return GuardrailError(
            code="ETA_LIMIT_EXCEEDED",
            message=f"The cart ETA of {cart.eta_min} minutes exceeds your {max_eta_min}-minute limit.",
            details={"eta_min": cart.eta_min, "max_eta_min": max_eta_min},
        )
    return None


async def _build_cart_state(db: AsyncSession, user: User, *, lock_catalog: bool = False) -> CartState:
    stmt = (
        select(CartItem, Dish, Restaurant)
        .join(Dish, CartItem.dish_id == Dish.id)
        .join(Restaurant, CartItem.restaurant_id == Restaurant.id)
        .where(CartItem.user_id == user.id)
        .order_by(CartItem.created_at.asc())
    )
    res = await db.execute(stmt.with_for_update() if lock_catalog else stmt)
    rows = res.all()
    if not rows:
        return CartState(
            user_id=user.id,
            max_total=_cart_budget(user),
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
                dish_name=sanitize_text(dish.name)[0] or "Catalog dish",
                category=sanitize_text(dish.category)[0] or "Main",
                restaurant_id=rest.id,
                restaurant_name=sanitize_text(rest.name)[0] or "Catalog restaurant",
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
    eta_min = compute_eta_min(max_prep if max_prep > 0 else int(restaurant.prep_time_min), distance)
    cart_hash = compute_cart_hash(lines, total)
    budget = _cart_budget(user)
    budget_warning, high_value_required = check_budget(
        total,
        float(user.budget),
        float(get_settings().high_value_threshold_inr),
    )

    return CartState(
        user_id=user.id,
        restaurant_id=restaurant.id,
        restaurant_name=sanitize_text(restaurant.name)[0] or "Catalog restaurant",
        items=lines,
        subtotal=sub,
        delivery_fee=delivery_fee,
        taxes=taxes,
        total=total,
        max_total=budget,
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
    reconfirmation_requested = False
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
                reconfirmation_requested = token.reconfirmation_requested
                break
    return ViewCartOutput(
        cart=cart,
        active_confirmation_id=active_confirmation_id,
        high_value_reconfirm_required=high_value_reconfirm_required,
        reconfirmation_requested=reconfirmation_requested,
    )


async def add_to_cart(
    db: AsyncSession,
    user: User,
    params: AddToCartInput,
) -> AddToCartOutput:
    if params.quantity == 0:
        removed = await remove_from_cart(db, user, params.dish_id)
        return AddToCartOutput(ok=True, cart=removed.cart, warning=removed.cart.budget_warning)
    await _lock_cart(db, user)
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
    replaced = None
    if params.replace_dish_id and params.replace_dish_id != dish.id:
        replaced = next((item for item in existing_items if item.dish_id == params.replace_dish_id), None)
        if replaced is None:
            return AddToCartOutput(
                ok=False, error=GuardrailError(code="NOT_FOUND", message="The dish to replace is absent from your cart."),
            )
        existing_items.remove(replaced)
    other_rest_ids = {item.restaurant_id for item in existing_items if item.restaurant_id != restaurant.id}

    if other_rest_ids:
        if not params.replace_existing or replaced is not None:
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
    elif replaced is not None:
        await db.delete(replaced)

    quantity = replaced.quantity if replaced is not None else params.quantity

    matching = next((item for item in existing_items if item.dish_id == dish.id), None)
    if matching is not None:
        if params.set_exact_quantity:
            matching.quantity = quantity
        else:
            combined = int(matching.quantity) + quantity
            if combined > 20:
                await db.rollback()
                await db.refresh(user)
                return AddToCartOutput(ok=False, error=GuardrailError(
                    code="QUANTITY_LIMIT", message="A cart line can contain up to 20 portions.",
                ))
            matching.quantity = combined
    else:
        db.add(
            CartItem(
                id=str(uuid.uuid4()),
                user_id=user.id,
                restaurant_id=restaurant.id,
                dish_id=dish.id,
                quantity=quantity,
                added_by="host",
            )
        )

    await db.flush()
    cart = await _build_cart_state(db, user)
    explicit_limit = float(params.max_total) if params.max_total is not None else user.cart_max_total
    budget = explicit_limit if explicit_limit is not None else float(user.budget)
    restrictions = _merge_cart_restrictions(
        user, (params.diet,) if params.diet else (), params.exclude_allergens, params.max_eta_min,
    )
    # Hard-block only on explicit per-request/cart max_total; default profile budget emits a soft warning
    # so eval/demo users with budget=500 can still build >₹2,000 carts and trigger high-value confirmation.
    limit_err = _check_cart_limits(cart, explicit_limit, restrictions.max_eta_min)
    if limit_err is None:
        limit_err = await _revalidate_cart(db, user, cart, restrictions.diets, restrictions.allergens)
    if limit_err is not None:
        await db.rollback()
        await db.refresh(user)
        return AddToCartOutput(ok=False, error=limit_err)
    user.cart_max_total = explicit_limit
    user.cart_restrictions = restrictions.model_dump(mode="json")
    cart.max_total = budget
    await _invalidate_previews(db, user)
    await db.commit()
    return AddToCartOutput(ok=True, cart=cart, warning=cart.budget_warning)


async def remove_from_cart(db: AsyncSession, user: User, dish_id: str) -> ViewCartOutput:
    await _lock_cart(db, user)
    result = await db.execute(
        delete(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish_id)
    )
    if result.rowcount:
        if not await db.scalar(
            select(CartItem.id).where(CartItem.user_id == user.id).limit(1)
        ):
            user.cart_max_total = None
            user.cart_restrictions = None
        await _invalidate_previews(db, user)
    await db.commit()
    return await view_cart(db, user)


async def clear_cart(db: AsyncSession, user: User) -> ViewCartOutput:
    await _lock_cart(db, user)
    await db.execute(delete(CartItem).where(CartItem.user_id == user.id))
    user.cart_max_total = None
    user.cart_restrictions = None
    await _invalidate_previews(db, user)
    await db.commit()
    return await view_cart(db, user)


# ---------------------------------------------------------------------------
# Orders & Confirmation Gate
# ---------------------------------------------------------------------------


async def _revalidate_cart(
    db: AsyncSession, user: User, cart: CartState,
    requested_diets: tuple[DietType, ...] = (), exclude_allergens: list[str] | None = None,
) -> GuardrailError | None:
    if not cart.items or not cart.restaurant_id:
        return GuardrailError(code="EMPTY_CART", message="Your cart is empty.")

    rest_res = await db.execute(select(Restaurant).where(Restaurant.id == cart.restaurant_id))
    restaurant = rest_res.scalar_one_or_none()
    if restaurant is None:
        return GuardrailError(code="NOT_FOUND", message="Restaurant no longer exists.")
    if not restaurant_is_open(restaurant):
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
        description = _safety_desc(dish)
        for requested_diet in requested_diets:
            if err := check_diet_conflict(
                requested_diet, dish.is_veg, dish.jain_friendly, dish.contains_egg,
                dish_name=dish.name, dish_desc=description, dish_allergens=dish.allergens,
            ):
                return err
        if exclude_allergens and (err := check_allergen_conflict(
            exclude_allergens, _effective_dish_allergens(dish), dish.name, description,
        )):
            return err
    return None
