"""Deterministic cart-hash and single-use confirmation token guardrails."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import ConfirmationToken
from app.schemas.contracts import CartLine, GuardrailError


def _as_utc(dt: datetime) -> datetime:
    """Normalize SQLite naive datetimes or aware datetimes to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_cart_hash(
    items: list[CartLine],
    total: float,
    user_id: str | None = None,
) -> str:
    """Compute SHA-256 hash over sorted `(dish_id, quantity, unit_price)`, total, and optional `user_id`."""
    canonical_items = sorted(
        (str(item.dish_id), int(item.quantity), round(float(item.unit_price), 2))
        for item in items
    )
    payload: dict[str, object] = {
        "items": canonical_items,
        "total": round(float(total), 2),
    }
    if user_id is not None:
        payload["user_id"] = str(user_id)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _bind_user_cart_hash(user_id: str, cart_hash: str) -> str:
    """Bind `user_id` and `cart_hash` via SHA-256 so tokens cannot be cross-bound."""
    encoded = json.dumps(
        {"cart_hash": str(cart_hash), "user_id": str(user_id)},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def issue_confirmation(
    db: AsyncSession,
    user_id: str,
    cart_hash: str,
    total: float,
    high_value_required: bool,
    ttl_seconds: int | None = None,
    delivery_address: str | None = None,
    checkout_policy: dict[str, Any] | None = None,
) -> ConfirmationToken:
    """Create and persist a short-lived single-use confirmation token bound to `user_id` + `cart_hash`."""
    ttl = int(ttl_seconds if ttl_seconds is not None else get_settings().confirmation_ttl_seconds)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl)
    token = ConfirmationToken(
        id=str(uuid.uuid4()),
        user_id=user_id,
        cart_hash=_bind_user_cart_hash(user_id, cart_hash),
        total=round(float(total), 2),
        high_value_required=bool(high_value_required),
        delivery_address=delivery_address,
        checkout_policy=checkout_policy,
        used=False,
        expires_at=expires_at,
    )
    db.add(token)
    await db.commit()
    await db.refresh(token)
    return token


async def read_valid_confirmation(
    db: AsyncSession,
    user_id: str,
    confirmation_id: str,
    cart_hash: str,
) -> ConfirmationToken | GuardrailError:
    """Check ownership, expiry and the cart before trusting a preview's policy."""
    if not confirmation_id or not str(confirmation_id).strip():
        return GuardrailError(
            code="INVALID_CONFIRMATION",
            message="A valid confirmation_id from preview_order is required before placing an order.",
        )

    result = await db.execute(
        select(ConfirmationToken).where(ConfirmationToken.id == confirmation_id.strip())
    )
    token = result.scalar_one_or_none()
    if token is None:
        return GuardrailError(
            code="INVALID_CONFIRMATION",
            message="Confirmation token was not found. Please run preview_order first.",
            details={"confirmation_id": confirmation_id},
        )

    if token.user_id != user_id:
        return GuardrailError(
            code="UNAUTHORIZED_USER",
            message="Confirmation token does not belong to the authenticated user.",
            details={"confirmation_id": confirmation_id},
        )

    now = datetime.now(timezone.utc)
    if now > _as_utc(token.expires_at):
        return GuardrailError(
            code="EXPIRED_CONFIRMATION",
            message="Confirmation token has expired. Please run preview_order again.",
            details={"confirmation_id": confirmation_id},
        )

    bound_hash = _bind_user_cart_hash(user_id, cart_hash)
    if not hmac.compare_digest(token.cart_hash, bound_hash):
        return GuardrailError(
            code="CART_MISMATCH",
            message="Your cart has changed since preview_order was called. Please preview the order again.",
            details={"confirmation_id": confirmation_id},
        )

    if token.used:
        return GuardrailError(
            code="INVALID_CONFIRMATION",
            message="Confirmation token is no longer active. Please preview the cart again.",
            details={"confirmation_id": confirmation_id},
        )

    return token


async def consume_and_verify_confirmation(
    db: AsyncSession,
    user_id: str,
    confirmation_id: str,
    cart_hash: str,
    high_value_confirmed: bool = False,
    auto_commit: bool = True,
    reconfirmation_id: str | None = None,
) -> GuardrailError | None:
    """Verify and atomically consume a token after any required reconfirmation."""
    token = await read_valid_confirmation(db, user_id, confirmation_id, cart_hash)
    if isinstance(token, GuardrailError):
        return token
    bound_hash = _bind_user_cart_hash(user_id, cart_hash)
    threshold = float(get_settings().high_value_threshold_inr)
    requires_high_value = bool(token.high_value_required) or round(float(token.total), 2) > threshold
    if reconfirmation_id is not None:
        matched_challenge = bool(
            token.reconfirmation_id
            and hmac.compare_digest(token.reconfirmation_id.encode(), reconfirmation_id.encode())
        )
    else:
        matched_challenge = True
    if requires_high_value and not (high_value_confirmed and matched_challenge):
        challenge = (token.reconfirmation_id or str(uuid.uuid4())) if not high_value_confirmed else None
        next_step = (
            "Show this total, obtain explicit user confirmation, then call place_order again with high_value_confirmed=True."
            if challenge
            else "The provided reconfirmation ID does not match the active challenge. Request a new challenge with high_value_confirmed=False."
        )
        return GuardrailError(
            code="HIGH_VALUE_RECONFIRM_REQUIRED",
            message=(
                f"Order total ₹{float(token.total):.2f} exceeds ₹{threshold:.2f}. "
                f"{next_step}"
            ),
            details={
                "confirmation_id": confirmation_id,
                "total": round(float(token.total), 2),
                "threshold": threshold,
                "reconfirmation_requested": bool(challenge),
                "reconfirmation_id": challenge,
            },
        )

    # Atomic single-use update bound to user_id and cart_hash to guard against concurrent replay
    now_cmp = datetime.now(timezone.utc)
    if db.get_bind().dialect.name == "sqlite":
        now_cmp = now_cmp.replace(tzinfo=None)
    update_res = await db.execute(
        update(ConfirmationToken)
        .where(
            ConfirmationToken.id == token.id,
            ConfirmationToken.user_id == user_id,
            ConfirmationToken.cart_hash == bound_hash,
            ConfirmationToken.used.is_(False),
            ConfirmationToken.expires_at > now_cmp,
        )
        .values(used=True)
        .execution_options(synchronize_session="fetch")
    )
    if auto_commit:
        await db.commit()
    else:
        await db.flush()
    if update_res.rowcount != 1:
        return GuardrailError(
            code="INVALID_CONFIRMATION",
            message="Confirmation token has already been used. Please run preview_order again.",
            details={"confirmation_id": confirmation_id},
        )

    return None
