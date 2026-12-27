"""Deterministic chat-cart commands (undo and view); natural-language edits go to LLM + MCP."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.commerce.chat_cart import apply_cart_edit, read_snapshot
from app.db.models import User
from app.schemas.contracts import CartState

_UNDO = re.compile(
    r"(?:please )?(?:undo(?: (?:it|(?:my |the )?last (?:cart )?(?:change|edit|action)))?|"
    r"last change undo karo|undo kar\s*do|undo करो)",
    re.I,
)
_VIEW = re.compile(
    r"(?:show|view|check) (?:me )?(?:my |the )?cart|(?:mera )?cart dikhao",
    re.I,
)


@dataclass
class EditResult:
    cart: CartState | None = None
    reply: str = ""
    clarification: bool = False


def parse_cart_request(message: str, *, has_history: bool = False) -> str | None:
    """Return 'undo' or 'view' for exact deterministic commands; defer all edits to LLM + MCP."""
    _ = has_history
    text = message.strip().rstrip(".!।").strip()
    if _UNDO.fullmatch(text):
        return "undo"
    if _VIEW.fullmatch(text):
        return "view"
    return None


async def edit_cart_turn(
    db: AsyncSession, user: User, conversation_id: str, turn: int, message: str,
    history: list[dict[str, Any]], limits: dict[str, Any],
) -> EditResult | None:
    request = parse_cart_request(message, has_history=bool(history))
    if request is None:
        return None
    if request == "undo":
        cart, error = await apply_cart_edit(db, user, conversation_id, turn, limits=limits)
        return EditResult(cart=cart, reply=error or "I undid the last cart change.")

    before = await read_snapshot(db, user)
    items = ", ".join(f"{line.quantity} × {line.dish_name}" for line in before.cart.items)
    return EditResult(reply=f"Your cart has {items}. Total ₹{before.cart.total:.2f}." if items else "Your cart is empty.")
