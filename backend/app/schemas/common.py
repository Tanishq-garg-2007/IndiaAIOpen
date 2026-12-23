"""Shared schema enums, normalizers, guardrail errors and telemetry."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class DietType(str, Enum):
    veg = "veg"
    jain = "jain"
    eggetarian = "eggetarian"
    nonveg = "nonveg"


class OrderStatus(str, Enum):
    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    PREPARING = "PREPARING"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune")

CITY_ALIASES: dict[str, str] = {
    "bangalore": "Bengaluru",
    "blr": "Bengaluru",
    "bombay": "Mumbai",
    "new delhi": "Delhi",
    "ncr": "Delhi",
    "madras": "Chennai",
    "poona": "Pune",
    "hyd": "Hyderabad",
    "delhi ncr": "Delhi",
}

_DIET_ALIASES: dict[str, str] = {
    "veg": "veg",
    "vegetarian": "veg",
    "pure veg": "veg",
    "pure-veg": "veg",
    "jain": "jain",
    "jain-friendly": "jain",
    "jain_friendly": "jain",
    "jain friendly": "jain",
    "egg": "eggetarian",
    "eggetarian": "eggetarian",
    "eggitarian": "eggetarian",
    "egg-friendly": "eggetarian",
    "egg_friendly": "eggetarian",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
    "non veg": "nonveg",
    "non-vegetarian": "nonveg",
    "non vegetarian": "nonveg",
}


def normalize_city(city: str) -> str:
    """Normalize common Indian city aliases to canonical seeded city names."""
    cleaned = (city or "").strip()
    if cleaned.lower().endswith(", india"):
        cleaned = cleaned[:-7].strip()
    if not cleaned:
        return "Bengaluru"
    low = cleaned.lower()
    if low in CITY_ALIASES:
        return CITY_ALIASES[low]
    for canonical in CITIES:
        if canonical.lower() == low:
            return canonical
    return cleaned


def normalize_diet_value(value: Any) -> Any:
    """Normalize common diet string aliases before Pydantic enum validation."""
    if value is None or isinstance(value, DietType):
        return value
    if isinstance(value, str):
        key = value.strip().lower()
        return _DIET_ALIASES.get(key, key)
    return value


class GuardrailError(BaseModel):
    code: Literal[
        "ALLERGEN_BLOCK",
        "DIET_BLOCK",
        "CLOSED_RESTAURANT",
        "BUDGET_WARNING",
        "ETA_LIMIT_EXCEEDED",
        "HIGH_VALUE_RECONFIRM_REQUIRED",
        "INVALID_CONFIRMATION",
        "EXPIRED_CONFIRMATION",
        "CART_MISMATCH",
        "DELIVERY_ADDRESS_UNVERIFIED",
        "OUTSIDE_DELIVERY_AREA",
        "UNAUTHORIZED_USER",
        "EMPTY_CART",
        "NOT_FOUND",
        "CANNOT_CANCEL",
        "QUANTITY_LIMIT",
    ]
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class TurnTelemetry(BaseModel):
    provider: str = ""
    model_id: str = ""
    fallback_used: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0
    estimated_cost_inr: float = 0.0
    stt_ms: float = 0.0
    llm_ttft_ms: float = 0.0
    mcp_tool_ms: float = 0.0
    tts_ms: float = 0.0
    total_turn_ms: float = 0.0
    tool_calls_count: int = 0
    guardrail_blocks_count: int = 0
