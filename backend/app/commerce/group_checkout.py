"""Import a group basket into the host's checkout cart."""

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.cart import (
    _build_cart_state,
    _check_cart_limits,
    _invalidate_previews,
    _lock_cart,
    _revalidate_cart,
)
from app.commerce.checkout_policy import _merge_cart_restrictions
from app.commerce.group_state import _lock_group
from app.commerce.helpers import (
    _compute_group_constraints,
    _effective_dish_allergens,
    _safety_desc,
    restaurant_is_open,
)
from app.db.models import CartItem, Dish, Restaurant, User
from app.guardrails.safety import check_allergen_conflict, check_diet_conflict
from app.schemas.contracts import AddToCartOutput, GuardrailError


async def import_group_to_host_cart(
    db: AsyncSession,
    host: User,
    code: str,
    replace_existing: bool = True,
) -> AddToCartOutput:
    await _lock_cart(db, host)
    group = await _lock_group(db, code)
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
    if group.status != "OPEN":
        return AddToCartOutput(
            ok=False,
            error=GuardrailError(code="CART_MISMATCH", message="This group has already been checked out."),
        )
    group_items = list(group.items or [])
    if not group_items or not group.restaurant_id:
        return AddToCartOutput(
            ok=False,
            error=GuardrailError(code="EMPTY_CART", message="Group order has no items yet."),
        )

    rest_res = await db.execute(select(Restaurant).where(Restaurant.id == group.restaurant_id))
    restaurant = rest_res.scalar_one_or_none()
    if restaurant is None or not restaurant_is_open(restaurant):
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
        cleaned_desc = _safety_desc(dish)
        diet_err = check_diet_conflict(
            group_diet,
            dish.is_veg,
            dish.jain_friendly,
            dish.contains_egg,
            dish_name=dish.name,
            dish_desc=cleaned_desc,
            dish_allergens=dish.allergens,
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
        host.cart_max_total = None
        host.cart_restrictions = None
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

    await db.flush()
    cart = await _build_cart_state(db, host)
    restrictions = _merge_cart_restrictions(host, (group_diet,), union_allergens)
    if error := (
        _check_cart_limits(cart, host.cart_max_total, restrictions.max_eta_min)
        or await _revalidate_cart(db, host, cart, restrictions.diets, restrictions.allergens)
    ):
        await db.rollback()
        await db.refresh(host)
        return AddToCartOutput(ok=False, error=error)
    group.status = "CHECKED_OUT"
    host.cart_restrictions = restrictions.model_dump(mode="json")
    await _invalidate_previews(db, host)
    await db.commit()
    return AddToCartOutput(ok=True, cart=cart, warning=cart.budget_warning)
