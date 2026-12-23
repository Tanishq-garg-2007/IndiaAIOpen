"""Deterministic food and budget guardrails."""

from __future__ import annotations

from app.guardrails.allergens import (
    ALLERGEN_SYNONYMS as ALLERGEN_SYNONYMS,
)
from app.guardrails.allergens import (
    check_allergen_conflict as check_allergen_conflict,
)
from app.guardrails.allergens import (
    normalize_allergens as normalize_allergens,
)
from app.guardrails.allergens import (
    unknown_allergens as unknown_allergens,
)
from app.guardrails.diets import (
    check_diet_conflict as check_diet_conflict,
)
from app.guardrails.diets import (
    strictest_diet as strictest_diet,
)


def check_budget(
    total: float,
    budget: float,
    high_value_threshold: float = 2000.0,
) -> tuple[str | None, bool]:
    """Return `(budget_warning, high_value_required)` for a cart total."""
    rounded_total = round(float(total), 2)
    rounded_budget = round(float(budget), 2)
    high_value_required = rounded_total > float(high_value_threshold)

    warning: str | None = None
    if rounded_budget > 0 and rounded_total > rounded_budget:
        over = round(rounded_total - rounded_budget, 2)
        warning = (
            f"Cart total ₹{rounded_total:.2f} exceeds your budget of "
            f"₹{rounded_budget:.2f} by ₹{over:.2f}."
        )

    return warning, high_value_required
