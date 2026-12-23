"""Server-owned conversation turns, safety preferences and pending actions."""

from typing import Any

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.cart import _build_cart_state, _invalidate_previews, _lock_cart, _revalidate_cart
from app.commerce.checkout_policy import _merge_cart_restrictions
from app.db.models import ChatConversation, User
from app.guardrails.safety import strictest_diet
from app.schemas.contracts import DietType, GuardrailError


async def reserve_chat_turn(
    db: AsyncSession, user: User, conversation_id: str, safety: dict[str, Any],
    corrections: set[str], allergy_answer: set[str],
) -> tuple[int, dict[str, Any], dict[str, Any], GuardrailError | None]:
    """Atomically reserve a turn across simultaneous requests and server workers."""
    user_id = user.id
    safety_input = bool(corrections or allergy_answer or any(
        safety.get(key) for key in ("diet", "exclude_allergens", "needs_allergen")
    ))
    if safety_input:
        await _lock_cart(db, user)
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    stmt = insert(ChatConversation).values(user_id=user_id, id=conversation_id, turns=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=[ChatConversation.user_id, ChatConversation.id],
        set_={"turns": ChatConversation.turns + 1},
    ).returning(ChatConversation.turns, ChatConversation.safety_preferences, ChatConversation.checkout_offer)
    turn_number, previous, offer = (await db.execute(stmt)).one()
    previous = previous or {}
    allergens = (set(previous.get("exclude_allergens", [])) - corrections) | set(safety.get("exclude_allergens", []))
    if previous.get("needs_allergen") and not corrections:
        allergens |= allergy_answer
    levels = [diet for diet in (previous.get("diet"), safety.get("diet")) if diet]
    merged: dict[str, Any] = {}
    if allergens:
        merged["exclude_allergens"] = sorted(allergens)
    if levels:
        merged["diet"] = strictest_diet(levels).value
    if safety.get("clear_needs_allergen"):
        merged.pop("needs_allergen", None)
    elif safety.get("needs_allergen") or (
        previous.get("needs_allergen") and not (allergy_answer or safety.get("exclude_allergens"))
    ):
        merged["needs_allergen"] = True
    safety_changed = bool(
        corrections or safety.get("diet") or safety.get("exclude_allergens")
        or safety.get("needs_allergen") or (previous.get("needs_allergen") and allergy_answer)
    )
    conflict = None
    if safety_changed:
        await _invalidate_previews(db, user)
        if corrections and isinstance(user.cart_restrictions, dict):
            existing_alg = [
                a for a in (user.cart_restrictions.get("allergens") or [])
                if a not in corrections
            ]
            user.cart_restrictions = {**user.cart_restrictions, "allergens": existing_alg}
        cart = await _build_cart_state(db, user)
        if cart.items:
            diets = (DietType(merged["diet"]),) if merged.get("diet") else ()
            restrictions = _merge_cart_restrictions(user, diets, merged.get("exclude_allergens"))
            user.cart_restrictions = restrictions.model_dump(mode="json")
            conflict = await _revalidate_cart(db, user, cart, restrictions.diets, restrictions.allergens)
    await db.execute(update(ChatConversation).where(
        ChatConversation.user_id == user_id, ChatConversation.id == conversation_id,
    ).values(safety_preferences=merged, checkout_offer=None))
    await db.commit()
    current_offer = offer if not safety_changed and isinstance(offer, dict) and offer.get("turn") == turn_number - 1 else {}
    return turn_number, merged, current_offer, conflict


async def save_checkout_offer(
    db: AsyncSession, user_id: str, conversation_id: str, turn: int,
    confirmation_id: str | None = None, *, reconfirm: bool = False,
    reconfirmation_challenge: str | None = None,
    add_args: dict[str, Any] | None = None, cart_hash: str | None = None,
) -> bool:
    result = await db.execute(
        update(ChatConversation)
        .where(ChatConversation.user_id == user_id, ChatConversation.id == conversation_id,
               ChatConversation.turns == turn)
        .values(checkout_offer={
            "turn": turn, "confirmation_id": confirmation_id, "reconfirm": reconfirm,
            "reconfirmation_challenge": reconfirmation_challenge,
            "add_args": add_args, "cart_hash": cart_hash,
        })
    )
    await db.commit()
    return result.rowcount == 1
