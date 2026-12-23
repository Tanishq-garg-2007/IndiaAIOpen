"""Group ordering and chat request and response schemas."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.schemas.commerce import CartLine
from app.schemas.common import DietType, normalize_diet_value


class GroupMemberJoin(BaseModel):
    name: str
    diet: DietType = DietType.veg
    allergens: list[str] = Field(default_factory=list)

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)


class GroupOrderView(BaseModel):
    share_code: str
    host_user_id: str | None = None
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    members: list[dict[str, Any]] = Field(default_factory=list)
    items: list[CartLine] = Field(default_factory=list)
    union_allergens: list[str] = Field(default_factory=list)
    strictest_diet: DietType = DietType.nonveg
    subtotal: float = 0.0
    total: float = 0.0
    status: str = "OPEN"
    member_session_token: str | None = Field(default=None, repr=False)


class ChatRequest(BaseModel):
    message: str
    conversation_id: str | None = None
    history: list[dict[str, Any]] = Field(default_factory=list)
    voice_mode: bool = False
