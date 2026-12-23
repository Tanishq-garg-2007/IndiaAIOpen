"""Bounded, account- and conversation-scoped memory for Genie."""

import asyncio
import logging
import math
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import ChatMemoryTurn

logger = logging.getLogger(__name__)
RECENT_TURNS = 4
MAX_TURNS = 64
MODEL = "gemini-embedding-2"
DIMENSIONS = 768
MAX_TEXT_LENGTH = 800


async def embed(text: str, *, query: bool) -> list[float] | None:
    settings = get_settings()
    if not settings.session_embeddings_enabled:
        return None
    key = next((key.strip() for key in (settings.gemini_api_key, *settings.gemini_api_keys.split(","))
                if key.strip()), "")
    if not key:
        return None

    prefix = "task: search result | query: " if query else "title: Genie food preferences | text: "
    try:
        async with asyncio.timeout(2):
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:embedContent",
                    headers={"x-goog-api-key": key},
                    json={"content": {"parts": [{"text": prefix + text}]}, "outputDimensionality": DIMENSIONS},
                )
                response.raise_for_status()
                values = [float(value) for value in response.json()["embedding"]["values"]]
        magnitude = math.hypot(*values)
        if len(values) == DIMENSIONS and math.isfinite(magnitude) and magnitude > 0:
            return [value / magnitude for value in values]
    except (TimeoutError, httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        logger.info("Session embedding unavailable (%s)", type(exc).__name__)
    return None


def _scope(user_id: str, conversation_id: str):
    return (ChatMemoryTurn.user_id == user_id, ChatMemoryTurn.conversation_id == conversation_id)


async def recent_history(
    db: AsyncSession, user_id: str, conversation_id: str, turn: int,
) -> list[dict[str, str]]:
    rows = (await db.execute(
        select(ChatMemoryTurn.message, ChatMemoryTurn.reply)
        .where(*_scope(user_id, conversation_id), ChatMemoryTurn.turn < turn)
        .order_by(ChatMemoryTurn.turn.desc()).limit(RECENT_TURNS)
    )).all()
    history = []
    for row in reversed(rows):
        history.extend(({"role": "user", "content": row.message}, {"role": "assistant", "content": row.reply}))
    return history


async def early_turn_anchor(
    db: AsyncSession, user_id: str, conversation_id: str, turn: int,
) -> dict[str, Any] | None:
    """Return turn 1's user message when older turns have scrolled out of the recent window."""
    if turn <= RECENT_TURNS + 1:
        return None
    row = await db.scalar(
        select(ChatMemoryTurn.message).where(*_scope(user_id, conversation_id), ChatMemoryTurn.turn == 1)
    )
    if not row:
        return None
    return {"first_turn_message": row[:400], "omitted_before_turn": max(2, turn - RECENT_TURNS)}


async def recall(
    db: AsyncSession, user_id: str, conversation_id: str, turn: int, message: str,
) -> list[dict[str, Any]]:
    if not get_settings().session_embeddings_enabled:
        return []
    rows = (await db.scalars(
        select(ChatMemoryTurn).where(
            *_scope(user_id, conversation_id), ChatMemoryTurn.turn < turn - RECENT_TURNS,
            ChatMemoryTurn.embedding_model == MODEL,
        ).order_by(ChatMemoryTurn.turn.desc()).limit(MAX_TURNS)
    )).all()
    if not rows or not (vector := await embed(message[:MAX_TEXT_LENGTH], query=True)):
        return []
    scored = [
        (sum(a * b for a, b in zip(vector, row.embedding)), row)
        for row in rows if row.embedding and len(row.embedding) == len(vector)
    ]
    scored.sort(key=lambda result: (result[0], result[1].turn), reverse=True)
    return [
        {"turn": row.turn, "user_said": row.message[:400], "assistant_replied": row.reply[:250],
         "cart_at_the_time": row.cart_summary[:250]}
        for score, row in scored[:3] if score >= 0.4
    ]


async def remember(
    db: AsyncSession, user_id: str, conversation_id: str, turn: int,
    message: str, reply: str, cart: dict[str, Any] | None = None,
) -> None:
    message = message.strip()[:MAX_TEXT_LENGTH]
    if not message:
        return
    cart_summary = ", ".join(
        f"{item['quantity']} × {item['dish_name']}"
        for item in (cart or {}).get("items", [])[:6]
        if item.get("dish_name") and item.get("quantity") is not None
    )[:MAX_TEXT_LENGTH]
    embedding_text = f"{message}\nCatalog items: {cart_summary}" if cart_summary else message
    vector = await embed(embedding_text, query=False)
    db.add(ChatMemoryTurn(
        user_id=user_id, conversation_id=conversation_id, turn=turn,
        message=message, reply=reply[:MAX_TEXT_LENGTH], cart_summary=cart_summary,
        embedding=vector, embedding_model=MODEL if vector else None,
    ))
    await db.execute(delete(ChatMemoryTurn).where(
        *_scope(user_id, conversation_id), ChatMemoryTurn.turn <= turn - MAX_TURNS,
    ))
    await db.commit()
