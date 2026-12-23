"""Atomic cart edits and per-conversation undo."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.cart import _build_cart_state, _check_cart_limits, _invalidate_previews, _lock_cart, _revalidate_cart
from app.commerce.checkout_policy import CartRestrictions, _lowest_limit, _merge_cart_restrictions
from app.db.models import CartItem, ChatConversation, Dish, User
from app.schemas.contracts import CartState, DietType


@dataclass
class CartSnapshot:
    cart: CartState
    revision: int
    max_total: float | None
    restrictions: dict[str, Any] | None

    @property
    def quantities(self) -> dict[str, int]:
        return {line.dish_id: line.quantity for line in self.cart.items}

    def undo_record(self, revision: int) -> dict[str, Any]:
        return {
            "revision": revision,
            "quantities": self.quantities,
            "max_total": self.max_total,
            "restrictions": self.restrictions,
            "contributors": {line.dish_id: line.added_by for line in self.cart.items},
        }


def conversation_scope(user: User, conversation_id: str):
    return (ChatConversation.user_id == user.id, ChatConversation.id == conversation_id)


async def read_snapshot(db: AsyncSession, user: User) -> CartSnapshot:
    await db.refresh(user)
    return CartSnapshot(await _build_cart_state(db, user), user.cart_revision,
                        user.cart_max_total, user.cart_restrictions)


async def save_legacy_undo(
    db: AsyncSession, user: User, conversation_id: str, turn: int, before: CartSnapshot,
    mutations: int, expected_quantities: dict[str, int],
) -> None:
    await _lock_cart(db, user)
    current = await read_snapshot(db, user)
    if (current.revision == before.revision + mutations and current.quantities == expected_quantities
            and current.quantities != before.quantities):
        await db.execute(update(ChatConversation).where(
            *conversation_scope(user, conversation_id), ChatConversation.turns == turn,
        ).values(cart_undo=before.undo_record(current.revision)))
    await db.commit()


async def apply_cart_edit(
    db: AsyncSession, user: User, conversation_id: str, turn: int, *, limits: dict[str, Any],
    quantities: dict[str, int] | None = None, expected_revision: int | None = None,
) -> tuple[CartState | None, str | None]:
    """Apply the entire edit under the cart lock. A None plan means undo."""
    await _lock_cart(db, user)

    async def reject(message: str) -> tuple[None, str]:
        await db.rollback()
        await db.refresh(user)
        return None, message

    conversation = await db.scalar(select(ChatConversation).where(
        *conversation_scope(user, conversation_id),
    ).with_for_update().execution_options(populate_existing=True))
    before = await read_snapshot(db, user)
    undoing = quantities is None
    undo = conversation.cart_undo if undoing and conversation else None
    if not conversation or conversation.turns != turn:
        return await reject("This request was superseded. Please review your cart and try again.")
    if undoing:
        if not undo:
            return await reject("There is no cart change to undo in this chat.")
        quantities = undo["quantities"]
        expected_revision = undo["revision"]
    if before.revision != expected_revision:
        return await reject("The cart changed since that edit. Please review the current cart.")
    assert quantities is not None
    if quantities == before.quantities:
        return await reject("Your cart already has those quantities.")
    if any(not 1 <= quantity <= 20 for quantity in quantities.values()):
        return await reject("Each item can have between 1 and 20 portions.")

    dishes = {dish.id: dish for dish in (await db.scalars(
        select(Dish).where(Dish.id.in_(quantities)).with_for_update(),
    )).all()}
    if len(dishes) != len(quantities) or len({dish.restaurant_id for dish in dishes.values()}) > 1:
        return await reject("The edited cart must contain available dishes from one restaurant.")

    rows = {row.dish_id: row for row in (await db.scalars(
        select(CartItem).where(CartItem.user_id == user.id).order_by(CartItem.created_at),
    )).all()}
    for dish_id, row in rows.items():
        if dish_id in quantities:
            row.quantity = quantities[dish_id]
        else:
            await db.delete(row)
    for dish_id, quantity in quantities.items():
        if dish_id not in rows:
            db.add(CartItem(
                user_id=user.id, restaurant_id=dishes[dish_id].restaurant_id, dish_id=dish_id,
                quantity=quantity, added_by=(undo or {}).get("contributors", {}).get(dish_id, "host"),
            ))

    prior = CartRestrictions.model_validate((undo or {}).get("restrictions") or {})
    requested_diets = (DietType(limits["diet"]),) if limits.get("diet") else ()
    restrictions = _merge_cart_restrictions(
        user, (*prior.diets, *requested_diets), [*prior.allergens, *limits.get("exclude_allergens", [])],
        _lowest_limit(prior.max_eta_min, limits.get("max_eta_min")),
    )
    max_total = (
        float(limits["max_total"])
        if limits.get("max_total") is not None
        else _lowest_limit(user.cart_max_total, (undo or {}).get("max_total"))
    )
    user.cart_max_total = max_total if quantities else None
    user.cart_restrictions = restrictions.model_dump(mode="json") if quantities else None
    await db.flush()
    updated = await _build_cart_state(db, user, lock_catalog=True)
    # Removals and reductions must remain possible when an existing item becomes unsafe.
    if any(quantity > before.quantities.get(dish_id, 0) for dish_id, quantity in quantities.items()):
        error = (
            _check_cart_limits(updated, max_total, restrictions.max_eta_min)
            or await _revalidate_cart(db, user, updated, restrictions.diets, restrictions.allergens)
        )
        if error:
            return await reject(error.message)
    await _invalidate_previews(db, user)
    conversation.cart_undo = None if undoing else before.undo_record(before.revision + 1)
    conversation.cart_edit_question = None
    await db.commit()
    return updated, None
