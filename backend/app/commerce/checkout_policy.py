"""Policy snapshots and the limits carried with a Twiggy cart."""

from pydantic import BaseModel

from app.db.models import User
from app.guardrails.safety import normalize_allergens
from app.schemas.contracts import DietType


class CheckoutPolicy(BaseModel):
    diets: list[DietType]
    allergens: list[str]
    max_total: float
    max_eta_min: int
    city: str
    lat: float
    lng: float


class CartRestrictions(BaseModel):
    diets: tuple[DietType, ...] = ()
    allergens: list[str] = []
    max_eta_min: int | None = None


def _merge_cart_restrictions(
    user: User, diets: tuple[DietType, ...] = (), allergens: list[str] | None = None,
    max_eta_min: int | None = None,
) -> CartRestrictions:
    saved = CartRestrictions.model_validate(user.cart_restrictions or {})
    etas = [value for value in (saved.max_eta_min, max_eta_min) if value is not None]
    return CartRestrictions(
        diets=tuple(dict.fromkeys((*saved.diets, *diets))),
        allergens=sorted(normalize_allergens([*saved.allergens, *(allergens or [])])),
        max_eta_min=min(etas, default=None),
    )


def _lowest_limit(*limits: float | None) -> float | None:
    return min((limit for limit in limits if limit is not None), default=None)


def _cart_budget(user: User, requested_limit: float | None = None) -> float:
    """Return explicit per-request/cart cap when given, otherwise the user's saved budget."""
    if requested_limit is not None:
        return float(requested_limit)
    if user.cart_max_total is not None:
        return float(user.cart_max_total)
    return float(user.budget)
