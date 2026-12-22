"""Server-owned conversation turns, safety preferences and pending actions."""

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChatConversation
from app.guardrails.safety import strictest_diet


async def reserve_chat_turn(
    db: AsyncSession, user_id: str, conversation_id: str, safety: dict[str, Any],
    corrections: set[str], allergy_answer: set[str],
) -> tuple[int, dict[str, Any]]:
    """Atomically reserve a turn across simultaneous requests and server workers."""
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    stmt = insert(ChatConversation).values(user_id=user_id, id=conversation_id, turns=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=[ChatConversation.user_id, ChatConversation.id],
        set_={"turns": ChatConversation.turns + 1},
    ).returning(ChatConversation.turns, ChatConversation.safety_preferences)
    turn_number, previous = (await db.execute(stmt)).one()
    previous = previous or {}
    allergens = (set(previous.get("exclude_allergens", [])) - corrections) | set(safety.get("exclude_allergens", []))
    if previous.get("needs_allergen"):
        allergens |= allergy_answer
    levels = [diet for diet in (previous.get("diet"), safety.get("diet")) if diet]
    merged: dict[str, Any] = {}
    if allergens:
        merged["exclude_allergens"] = sorted(allergens)
    if levels:
        merged["diet"] = strictest_diet(levels).value
    if safety.get("needs_allergen") or (
        previous.get("needs_allergen") and not (allergy_answer or safety.get("exclude_allergens"))
    ):
        merged["needs_allergen"] = True
    await db.execute(update(ChatConversation).where(
        ChatConversation.user_id == user_id, ChatConversation.id == conversation_id,
    ).values(safety_preferences=merged))
    await db.commit()
    return turn_number, merged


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


async def read_checkout_offer(
    db: AsyncSession, user_id: str, conversation_id: str, turn: int,
) -> dict[str, Any]:
    offer = await db.scalar(select(ChatConversation.checkout_offer).where(
        ChatConversation.user_id == user_id, ChatConversation.id == conversation_id,
        ChatConversation.turns == turn,
    ))
    await db.commit()
    return offer if isinstance(offer, dict) and offer else {}
