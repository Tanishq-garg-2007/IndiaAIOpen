"""Locked shared Pydantic contracts for Commerce API, Guardrails, MCP tools, and Genie."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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


# ---------------------------------------------------------------------------
# Auth & User Profile
# ---------------------------------------------------------------------------


class UserProfile(BaseModel):
    id: str
    email: str
    name: str
    city: str = "Bengaluru"
    address: str = "Indiranagar, Bengaluru"
    lat: float = 12.9716
    lng: float = 77.5946
    diet: DietType = DietType.veg
    allergens: list[str] = Field(default_factory=list)
    budget: float = 500.0


class EvalTokenRequest(BaseModel):
    diet: DietType = DietType.veg
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: float = Field(default=500.0, gt=0, allow_inf_nan=False)

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)

    @field_validator("allergens", mode="before")
    @classmethod
    def _coerce_allergens(cls, value: Any) -> Any:
        return [] if value is None else value

    @field_validator("budget", mode="before")
    @classmethod
    def _coerce_budget(cls, value: Any) -> Any:
        return 500.0 if value is None else value


class EvalTokenResponse(BaseModel):
    token: str
    user_id: str | None = None


class SignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=6)
    name: str = "Twiggy User"
    city: str = "Bengaluru"
    address: str = ""
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: DietType = DietType.veg
    allergens: list[str] = Field(default_factory=list)
    budget: float = Field(default=500.0, gt=0, allow_inf_nan=False)

    @field_validator("email", mode="before")
    @classmethod
    def _validate_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            if not _EMAIL_RE.match(cleaned):
                raise ValueError("Invalid email address format.")
            return cleaned
        return value

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)


class LoginRequest(BaseModel):
    email: str
    password: str

    @field_validator("email", mode="before")
    @classmethod
    def _validate_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            if not _EMAIL_RE.match(cleaned):
                raise ValueError("Invalid email address format.")
            return cleaned
        return value


class AuthResponse(BaseModel):
    token: str
    user: UserProfile


class ProfileUpdateRequest(BaseModel):
    name: str | None = None
    city: str | None = None
    address: str | None = None
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: DietType | None = None
    allergens: list[str] | None = None
    budget: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)


# ---------------------------------------------------------------------------
# Guardrail Errors & Telemetry
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Core Domain Entities (sanitized untrusted text isolated in `untrusted_*` or data keys)
# ---------------------------------------------------------------------------


class DishMatch(BaseModel):
    dish_id: str
    name: str
    category: str
    price: float
    rating: float
    estimated_total: float
    quantity: int
    spice_level: int
    prep_time_min: int
    eta_min: int | None = None
    is_veg: bool
    jain_friendly: bool
    contains_egg: bool = False
    allergens: list[str] = Field(default_factory=list)


class RestaurantSummary(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    prep_time_min: int
    eta_min: int
    distance_km: float
    is_open: bool
    avg_price: float
    lat: float
    lng: float
    description_untrusted: str = ""
    injection_sanitized: bool = False
    matching_dishes: list[DishMatch] = Field(default_factory=list)


class DishItem(BaseModel):
    id: str
    restaurant_id: str
    restaurant_name: str = ""
    name: str
    category: str = "Main"
    price: float
    is_veg: bool
    jain_friendly: bool
    contains_egg: bool = False
    spice_level: int = Field(ge=0, le=5, description="0=none, 1=mild, 2=light-medium, 3=medium, 4=spicy, 5=extra spicy")
    allergens: list[str] = Field(default_factory=list)
    prep_time_min: int = 20
    eta_min: int | None = None
    rating: float = 4.0
    in_stock: bool = True
    description_untrusted: str = ""
    injection_sanitized: bool = False


class CartLine(BaseModel):
    dish_id: str
    dish_name: str
    category: str | None = None
    restaurant_id: str
    restaurant_name: str
    quantity: int
    unit_price: float
    line_total: float
    is_veg: bool
    jain_friendly: bool
    spice_level: int
    allergens: list[str] = Field(default_factory=list)
    added_by: str = "host"


class CartState(BaseModel):
    user_id: str
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    items: list[CartLine] = Field(default_factory=list)
    subtotal: float = 0.0
    delivery_fee: float = 0.0
    taxes: float = 0.0
    total: float = 0.0
    max_total: float | None = None
    eta_min: int = 0
    cart_hash: str = ""
    budget_warning: str | None = None
    high_value_required: bool = False
    union_allergens: list[str] = Field(default_factory=list)


class OrderStatusEntry(BaseModel):
    status: OrderStatus
    timestamp: datetime
    note: str = ""


class OrderRecord(BaseModel):
    id: str
    user_id: str
    restaurant_id: str
    restaurant_name: str
    status: OrderStatus
    items: list[CartLine]
    subtotal: float
    delivery_fee: float
    taxes: float
    total: float
    eta_min: int
    delivery_address: str
    created_at: datetime
    updated_at: datetime
    status_history: list[OrderStatusEntry] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 8 Required MCP Tool Input / Output Schemas
# ---------------------------------------------------------------------------


class SearchRestaurantsInput(BaseModel):
    query: str | None = None
    restaurant_query: str | None = None
    dish_query: str | None = None
    include_matching_dishes: bool = True
    city: str | None = None
    cuisine: str | None = None
    diet: DietType | None = None
    max_price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_total: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    quantity: int = Field(default=1, ge=1, le=20)
    min_rating: float | None = Field(default=None, ge=0, le=5, allow_inf_nan=False)
    min_spice: int | None = Field(default=None, ge=0, le=5)
    max_spice: int | None = Field(default=None, ge=0, le=5)
    max_eta_min: int | None = Field(default=None, gt=0)
    exclude_allergens: list[str] = Field(default_factory=list)
    only_open: bool = True
    limit: int = Field(default=8, ge=1, le=50)

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)

    @model_validator(mode="after")
    def _validate_spice_range(self) -> "SearchRestaurantsInput":
        if self.min_spice is not None and self.max_spice is not None and self.min_spice > self.max_spice:
            raise ValueError("min_spice cannot be greater than max_spice.")
        return self


class SearchAppliedFilters(BaseModel):
    city: str | None = None
    query: str | None = None
    restaurant_query: str | None = None
    dish_query: str | None = None
    cuisine: str | None = None
    diet: DietType | None = None
    max_price: float | None = None
    max_total: float | None = None
    quantity: int | None = None
    min_rating: float | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    max_eta_min: int | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    only_open: bool | None = None


class SearchRestaurantsOutput(BaseModel):
    restaurants: list[RestaurantSummary]
    total_found: int
    applied_filters: SearchAppliedFilters = Field(default_factory=SearchAppliedFilters)


class GetMenuInput(BaseModel):
    restaurant_id: str
    query: str | None = None
    diet: DietType | None = None
    max_price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    min_spice: int | None = Field(default=None, ge=0, le=5)
    max_spice: int | None = Field(default=None, ge=0, le=5)
    max_eta_min: int | None = Field(default=None, gt=0)
    exclude_allergens: list[str] = Field(default_factory=list)
    limit: int = Field(default=15, ge=1, le=50)

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)

    @model_validator(mode="after")
    def _validate_spice_range(self) -> "GetMenuInput":
        if self.min_spice is not None and self.max_spice is not None and self.min_spice > self.max_spice:
            raise ValueError("min_spice cannot be greater than max_spice.")
        return self


class GetMenuOutput(BaseModel):
    restaurant: RestaurantSummary | None = None
    dishes: list[DishItem] = Field(default_factory=list)
    total_dishes: int = 0
    blocked_note: str | None = None
    ok: bool = True
    error: GuardrailError | None = None


class AddToCartInput(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=0, le=20)
    replace_existing: bool = False
    set_exact_quantity: bool = False
    replace_dish_id: str | None = None
    max_total: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_eta_min: int | None = Field(default=None, gt=0)
    exclude_allergens: list[str] = Field(default_factory=list)
    diet: DietType | None = None

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)


    @model_validator(mode="after")
    def _validate_removal(self) -> AddToCartInput:
        if self.quantity == 0 and (not self.set_exact_quantity or self.replace_existing or self.replace_dish_id):
            raise ValueError("Removing a line requires set_exact_quantity=True and no replacement.")
        return self


class AddToCartOutput(BaseModel):
    ok: bool
    cart: CartState | None = None
    error: GuardrailError | None = None
    warning: str | None = None


class ViewCartOutput(BaseModel):
    cart: CartState
    active_confirmation_id: str | None = None
    high_value_reconfirm_required: bool = False
    reconfirmation_requested: bool = False


class PreviewOrderInput(BaseModel):
    address: str | None = None
    budget_override: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_total: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_eta_min: int | None = Field(default=None, gt=0)
    exclude_allergens: list[str] = Field(default_factory=list)
    diet: DietType | None = None

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)


class PreviewOrderOutput(BaseModel):
    ok: bool
    confirmation_id: str | None = None
    expires_at: datetime | None = None
    delivery_address: str | None = None
    cart: CartState | None = None
    high_value_reconfirm_required: bool = False
    warnings: list[str] = Field(default_factory=list)
    error: GuardrailError | None = None


class PlaceOrderInput(BaseModel):
    confirmation_id: str
    high_value_confirmed: bool = False
    reconfirmation_id: str | None = Field(default=None, max_length=36)


class PlaceOrderOutput(BaseModel):
    ok: bool
    order: OrderRecord | None = None
    error: GuardrailError | None = None


class TrackOrderInput(BaseModel):
    order_id: str


class TrackOrderOutput(BaseModel):
    ok: bool
    order: OrderRecord | None = None
    error: GuardrailError | None = None


class CancelOrderInput(BaseModel):
    order_id: str
    reason: str = "User requested cancellation"


class CancelOrderOutput(BaseModel):
    ok: bool
    order: OrderRecord | None = None
    error: GuardrailError | None = None


# ---------------------------------------------------------------------------
# Group Order & Chat
# ---------------------------------------------------------------------------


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
