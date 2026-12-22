"""Shared group baskets, member capabilities and host imports."""

import hashlib
import hmac
import secrets
import uuid
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.cart import (
    _build_cart_state, _check_cart_limits, _invalidate_previews, _lock_cart, _revalidate_cart,
)
from app.commerce.checkout_policy import _cart_budget, _merge_cart_restrictions
from app.commerce.helpers import (
    _calc_bill, _compute_group_constraints, _effective_dish_allergens, _generate_share_code, restaurant_is_open,
)
from app.db.models import CartItem, Dish, GroupOrder, Restaurant, User
from app.guardrails.safety import check_allergen_conflict, check_diet_conflict, normalize_allergens, unknown_allergens
from app.guardrails.sanitizer import sanitize_text
from app.schemas.contracts import AddToCartOutput, CartLine, DietType, GroupMemberJoin, GroupOrderView, GuardrailError, normalize_city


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
        members=[{key: value for key, value in member.items() if key != "session_hash"} for member in members],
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
        rest = rest_res.scalar_one_or_none()
        if rest is None:
            raise LookupError(f"Restaurant '{restaurant_id}' not found.")
        if normalize_city(rest.city).casefold() != normalize_city(host.city).casefold():
            raise ValueError("Selected restaurant is outside your delivery city.")
        if not restaurant_is_open(rest):
            raise ValueError(f"'{rest.name}' is currently closed.")

    host_token = secrets.token_urlsafe(32)
    group = GroupOrder(
        id=str(uuid.uuid4()),
        share_code=code,
        host_user_id=host.id,
        restaurant_id=restaurant_id,
        status="OPEN",
        members=[
            {
                "member_id": str(uuid.uuid4()),
                "is_host": True,
                "session_hash": hashlib.sha256(host_token.encode()).hexdigest(),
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
    return (await _group_to_view(db, group)).model_copy(update={"member_session_token": host_token})


async def get_group_order(db: AsyncSession, code: str) -> GroupOrderView | None:
    res = await db.execute(select(GroupOrder).where(GroupOrder.share_code == code.upper()))
    group = res.scalar_one_or_none()
    if group is None:
        return None
    return await _group_to_view(db, group)


async def _lock_group(db: AsyncSession, code: str) -> GroupOrder | None:
    code = code.upper()
    await db.execute(
        update(GroupOrder).where(GroupOrder.share_code == code).values(id=GroupOrder.id)
    )
    return (await db.execute(
        select(GroupOrder).where(GroupOrder.share_code == code).execution_options(populate_existing=True)
    )).scalar_one_or_none()


async def join_group_order(
    db: AsyncSession,
    code: str,
    member: GroupMemberJoin,
) -> GroupOrderView | None:
    group = await _lock_group(db, code)
    if group is None:
        return None
    if group.status != "OPEN":
        raise ValueError("This group order is no longer open for new members.")

    members = list(group.members or [])
    if len(members) >= 20:
        raise ValueError("This group order has reached the maximum of 20 members.")
    if unknown_allergens(member.allergens):
        raise ValueError("Specify supported allergens before joining this group.")
    member_token = secrets.token_urlsafe(32)
    members.append(
        {
            "member_id": str(uuid.uuid4()),
            "session_hash": hashlib.sha256(member_token.encode()).hexdigest(),
            "name": member.name.strip() or "Guest",
            "diet": member.diet.value,
            "allergens": sorted(normalize_allergens(member.allergens or [])),
        }
    )
    group.members = members
    await db.commit()
    await db.refresh(group)
    return (await _group_to_view(db, group)).model_copy(update={"member_session_token": member_token})


async def add_group_item(
    db: AsyncSession,
    code: str,
    dish_id: str,
    quantity: int = 1,
    added_by: str = "guest",
    member_session_token: str | None = None,
    host_user_id: str | None = None,
    require_membership: bool = False,
) -> tuple[GroupOrderView | None, GuardrailError | None]:
    group = await _lock_group(db, code)
    if group is None:
        return None, GuardrailError(code="NOT_FOUND", message=f"Group order '{code}' not found.")
    member_id = None
    if require_membership:
        if host_user_id and host_user_id == group.host_user_id:
            host_member = next((item for item in group.members if item.get("is_host")), None)
            member_id = host_member["member_id"] if host_member else None
            added_by = host_member["name"] if host_member else added_by
        else:
            digest = hashlib.sha256((member_session_token or "").encode()).hexdigest()
            member = next((item for item in group.members if hmac.compare_digest(item.get("session_hash", ""), digest)), None)
            if member is None:
                return None, GuardrailError(code="UNAUTHORIZED_USER", message="Join this group before adding items.")
            member_id, added_by = member["member_id"], member["name"]

    if group.status != "OPEN":
        return await _group_to_view(db, group), GuardrailError(
            code="CART_MISMATCH",
            message="This group order is no longer open for new items.",
        )
    if len(list(group.items or [])) >= 50:
        return await _group_to_view(db, group), GuardrailError(
            code="CART_MISMATCH",
            message="This group order has reached the maximum of 50 items.",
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

    if not restaurant_is_open(restaurant):
        return await _group_to_view(db, group), GuardrailError(
            code="CLOSED_RESTAURANT",
            message=f"'{restaurant.name}' is currently closed.",
        )
    host_row = await db.get(User, group.host_user_id)
    if host_row is not None and normalize_city(restaurant.city).casefold() != normalize_city(host_row.city).casefold():
        return await _group_to_view(db, group), GuardrailError(
            code="OUTSIDE_DELIVERY_AREA",
            message=f"'{restaurant.name}' is outside the host's delivery city ({host_row.city}).",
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
        dish_allergens=dish.allergens,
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
        ).model_dump(mode="json") | ({"member_id": member_id} if member_id else {})
    )
    group.restaurant_id = restaurant.id
    group.items = items
    await db.commit()
    await db.refresh(group)
    return await _group_to_view(db, group), None


async def remove_group_member(db: AsyncSession, host: User, code: str, member_id: str) -> GroupOrderView:
    group = await _lock_group(db, code)
    if group is None or group.host_user_id != host.id:
        raise LookupError("Group not found.")
    members = list(group.members or [])
    if group.status != "OPEN" or not any(
        member.get("member_id") == member_id and not member.get("is_host") for member in members
    ):
        raise LookupError("Removable group member not found.")
    group.members = [member for member in members if member.get("member_id") != member_id]
    group.items = [item for item in (group.items or []) if item.get("member_id") != member_id]
    await db.commit()
    return await _group_to_view(db, group)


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
        cleaned_desc, _ = sanitize_text(dish.description)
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
