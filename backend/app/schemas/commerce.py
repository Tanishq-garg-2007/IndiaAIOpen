"""Catalog, cart, checkout and order tool schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.common import (
    DietType,
    GuardrailError,
    OrderStatus,
    normalize_diet_value,
)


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
