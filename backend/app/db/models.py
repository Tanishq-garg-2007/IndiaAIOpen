"""SQLAlchemy 2.0 async declarative models for Twiggy AI Commerce."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _uuid() -> str:
    return str(uuid.uuid4())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False, default="Twiggy User")
    city: Mapped[str] = mapped_column(String(100), nullable=False, default="Bengaluru")
    address: Mapped[str] = mapped_column(String(500), nullable=False, default="Indiranagar, Bengaluru")
    lat: Mapped[float] = mapped_column(Float, nullable=False, default=12.9716)
    lng: Mapped[float] = mapped_column(Float, nullable=False, default=77.5946)
    diet: Mapped[str] = mapped_column(String(32), nullable=False, default="veg")
    allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    budget: Mapped[float] = mapped_column(Float, nullable=False, default=500.0)
    cart_max_total: Mapped[float | None] = mapped_column(Float, nullable=True)
    cart_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    cart_restrictions: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class ChatConversation(Base):
    __tablename__ = "chat_conversations"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    turns: Mapped[int] = mapped_column(Integer, nullable=False)
    checkout_offer: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    safety_preferences: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    cart_undo: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    cart_edit_question: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class ChatMemoryTurn(Base):
    __tablename__ = "chat_memory_turns"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"], ["chat_conversations.user_id", "chat_conversations.id"],
            ondelete="CASCADE",
        ),
    )

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    turn: Mapped[int] = mapped_column(Integer, primary_key=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    reply: Mapped[str] = mapped_column(Text, nullable=False)
    cart_summary: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    embedding: Mapped[list[float] | None] = mapped_column(JSON(none_as_null=True), nullable=True)


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    city: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    cuisine: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    rating: Mapped[float] = mapped_column(Float, nullable=False, default=4.0)
    prep_time_min: Mapped[int] = mapped_column(Integer, nullable=False, default=25)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    open_hours: Mapped[str | None] = mapped_column(String(64), nullable=True)
    avg_price: Mapped[float] = mapped_column(Float, nullable=False, default=350.0)
    lat: Mapped[float] = mapped_column(Float, nullable=False, default=12.9716)
    lng: Mapped[float] = mapped_column(Float, nullable=False, default=77.5946)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")


class Dish(Base):
    __tablename__ = "dishes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    restaurant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("restaurants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(100), nullable=False, default="Main")
    price: Mapped[float] = mapped_column(Float, nullable=False)
    is_veg: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    jain_friendly: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    contains_egg: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    spice_level: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    prep_time_min: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    rating: Mapped[float] = mapped_column(Float, nullable=False, default=4.0)
    in_stock: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")


class CartItem(Base):
    __tablename__ = "cart_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    restaurant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("restaurants.id", ondelete="CASCADE"), nullable=False
    )
    dish_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("dishes.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    added_by: Mapped[str] = mapped_column(String(120), nullable=False, default="host")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class GroupOrder(Base):
    __tablename__ = "group_orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    share_code: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    host_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    restaurant_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("restaurants.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="OPEN")
    members: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    restaurant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("restaurants.id", ondelete="RESTRICT"), nullable=False
    )
    restaurant_name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PLACED", index=True)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    subtotal: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    delivery_fee: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    taxes: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    total: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    eta_min: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    delivery_address: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    status_history: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class ConfirmationToken(Base):
    __tablename__ = "confirmation_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cart_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    total: Mapped[float] = mapped_column(Float, nullable=False)
    high_value_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reconfirmation_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reconfirmation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    delivery_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    checkout_policy: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    @property
    def confirmation_id(self) -> str:
        return self.id


class TelemetryLog(Base):
    __tablename__ = "telemetry_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    fallback_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    estimated_cost_inr: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    stt_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    llm_ttft_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    mcp_tool_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    tts_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    total_turn_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    tool_calls_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    guardrail_blocks_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
