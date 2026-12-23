"""Diet restrictions and hidden ingredient checks."""

from __future__ import annotations

import re
from typing import Iterable

from app.guardrails.allergens import _flatten_text, check_allergen_conflict
from app.schemas.contracts import DietType, GuardrailError

_DIET_STRICTNESS: dict[DietType, int] = {
    DietType.nonveg: 0,
    DietType.eggetarian: 1,
    DietType.veg: 2,
    DietType.jain: 3,
}


_JAIN_TERM_ALT = (
    r"(?:spring\s+onions?|onions?|pya?az|garlic|lehsun|lahsun|shallots?"
    r"|potato(?:es)?|aloo|alu|carrots?|gajar|radish(?:es)?|mooli|ginger|adrak|beetroot|chukandar)"
)
_JAIN_FORBIDDEN_RE = re.compile(rf"\b{_JAIN_TERM_ALT}\b", re.IGNORECASE)
_JAIN_LIST_FOLLOW_GUARD = (
    r"(?!\s+(?:gravy|paste|sauce|tadka|masala|chutney|butter|bread|naan|roti|paratha|curry|base|powder|oil|rings?|fry|fried|roasted|sauteed|sautéed)\b)"
)
_JAIN_NEGATION_PREFIX_RE = re.compile(
    rf"(?<!\bnot\s)\b(?:no|without|free\s+of)\s*[- ]?{_JAIN_TERM_ALT}"
    rf"(?:"
    rf"\s*(?:/|&|\bor\b|\bnor\b|\band\b)\s*(?:no|without)\s*[- ]?{_JAIN_TERM_ALT}"
    rf"|\s*,\s*(?:no|without)\s*[- ]?{_JAIN_TERM_ALT}"
    rf"|\s*(?:/|&|\bor\b|\bnor\b|\band\b)\s*{_JAIN_TERM_ALT}{_JAIN_LIST_FOLLOW_GUARD}"
    rf"|\s*,\s*(?:(?:or|nor|and)\s+)?{_JAIN_TERM_ALT}{_JAIN_LIST_FOLLOW_GUARD}"
    rf")*",
    re.IGNORECASE,
)
_JAIN_NEGATION_SUFFIX_RE = re.compile(
    rf"(?<!\bnot\s)\b{_JAIN_TERM_ALT}"
    rf"(?:\s*(?:/|&|\bor\b|\band\b|,)\s*{_JAIN_TERM_ALT})*\s*[- ]?free\b",
    re.IGNORECASE,
)


_MEAT_TERM_ALT = (
    r"(?:chicken|mutton|lamb|beef|pork|bacon|ham|prawn|prawns|shrimp|shrimps|crab|lobster|"
    r"fish|salmon|tuna|anchovy|squid|calamari|oyster|mussel|clam|keema|pepperoni|salami|sausage|"
    r"duck|turkey|meat|seafood|murgh|murg|gosht|machli|macchi|jhinga|chingri|pomfret|surmai|rohu)"
)
_MEAT_FORBIDDEN_RE = re.compile(rf"\b{_MEAT_TERM_ALT}\b", re.IGNORECASE)
_SAFE_MEAT_COMPOUND_RE = re.compile(
    r"\b(?:veg|vegetarian|soya|soy|mock|plant[- ]based|tofu|paneer|jackfruit)\s+(?:chicken|mutton|fish|keema|pepperoni|sausage|bacon|ham)\b"
    r"|\b(?:no|without)\s+" + _MEAT_TERM_ALT + r"\b",
    re.IGNORECASE,
)


def _find_hidden_meat_terms(text: str) -> list[str]:
    if not text:
        return []
    scrubbed = _SAFE_MEAT_COMPOUND_RE.sub(" ", text)
    seen: set[str] = set()
    hits: list[str] = []
    for match in _MEAT_FORBIDDEN_RE.finditer(scrubbed):
        term = match.group(0).lower()
        if term not in seen:
            seen.add(term)
            hits.append(term)
    return hits


def _find_hidden_jain_ingredients(text: str) -> list[str]:
    if not text:
        return []
    scrubbed = _JAIN_NEGATION_PREFIX_RE.sub(" ", text)
    scrubbed = _JAIN_NEGATION_SUFFIX_RE.sub(" ", scrubbed)
    seen: set[str] = set()
    hits: list[str] = []
    for match in _JAIN_FORBIDDEN_RE.finditer(scrubbed):
        term = match.group(0).lower()
        if term not in seen:
            seen.add(term)
            hits.append(term)
    return hits


def _coerce_diet(diet: DietType | str) -> DietType:
    if isinstance(diet, DietType):
        return diet
    return DietType(str(diet).strip().lower())


def strictest_diet(diets: Iterable[DietType | str]) -> DietType:
    """Return the strictest diet across a group of users."""
    result = DietType.nonveg
    for d in diets:
        coerced = _coerce_diet(d)
        if _DIET_STRICTNESS[coerced] > _DIET_STRICTNESS[result]:
            result = coerced
    return result


def check_diet_conflict(
    diet: DietType | str,
    is_veg: bool,
    jain_friendly: bool,
    contains_egg: bool = False,
    dish_name: str = "",
    dish_desc: str = "",
    ingredients: str | Iterable[str] | None = None,
    dish_allergens: Iterable[str] | None = None,
) -> GuardrailError | None:
    """Enforce deterministic dietary restrictions (including hidden non-Jain text checks)."""
    user_diet = _coerce_diet(diet)
    if user_diet in (DietType.veg, DietType.jain):
        contains_egg = contains_egg or bool(check_allergen_conflict(
            ["egg"], dish_allergens, dish_name, dish_desc, ingredients,
        ))

    if user_diet == DietType.jain:
        if not (is_veg and jain_friendly and not contains_egg):
            reasons = []
            if not is_veg:
                reasons.append("non-vegetarian")
            if contains_egg:
                reasons.append("contains egg")
            if not jain_friendly:
                reasons.append("not Jain-friendly")
            return GuardrailError(
                code="DIET_BLOCK",
                message=f"Blocked: dish is {', '.join(reasons)} and violates your Jain diet preference.",
                details={
                    "required_diet": user_diet.value,
                    "is_veg": is_veg,
                    "jain_friendly": jain_friendly,
                    "contains_egg": contains_egg,
                },
            )
        haystack = f"{dish_name} {dish_desc} {_flatten_text(ingredients)}".strip()
        hidden_terms = _find_hidden_jain_ingredients(haystack)
        if hidden_terms:
            return GuardrailError(
                code="DIET_BLOCK",
                message=(
                    f"Blocked: '{dish_name or 'This dish'}' appears to contain non-Jain ingredients "
                    f"({', '.join(hidden_terms)}) and violates your Jain diet preference."
                ),
                details={
                    "required_diet": user_diet.value,
                    "is_veg": is_veg,
                    "jain_friendly": jain_friendly,
                    "contains_egg": contains_egg,
                    "hidden_ingredients": hidden_terms,
                },
            )
        return None

    if user_diet == DietType.veg:
        if not (is_veg and not contains_egg):
            reason = "contains egg" if contains_egg else "non-vegetarian"
            return GuardrailError(
                code="DIET_BLOCK",
                message=f"Blocked: dish is {reason} and violates your Vegetarian diet preference.",
                details={
                    "required_diet": user_diet.value,
                    "is_veg": is_veg,
                    "jain_friendly": jain_friendly,
                    "contains_egg": contains_egg,
                },
            )
        if hidden_meat := _find_hidden_meat_terms(f"{dish_name} {dish_desc} {_flatten_text(ingredients)}"):
            return GuardrailError(
                code="DIET_BLOCK",
                message=(
                    f"Blocked: '{dish_name or 'This dish'}' appears to contain non-veg ingredients "
                    f"({', '.join(hidden_meat)}) and violates your Vegetarian diet preference."
                ),
                details={
                    "required_diet": user_diet.value,
                    "is_veg": is_veg,
                    "hidden_ingredients": hidden_meat,
                },
            )
        return None

    if user_diet == DietType.eggetarian:
        if not (is_veg or contains_egg):
            return GuardrailError(
                code="DIET_BLOCK",
                message="Blocked: dish is non-vegetarian and violates your Eggetarian diet preference.",
                details={
                    "required_diet": user_diet.value,
                    "is_veg": is_veg,
                    "jain_friendly": jain_friendly,
                    "contains_egg": contains_egg,
                },
            )
        if hidden_meat := _find_hidden_meat_terms(f"{dish_name} {dish_desc} {_flatten_text(ingredients)}"):
            return GuardrailError(
                code="DIET_BLOCK",
                message=(
                    f"Blocked: '{dish_name or 'This dish'}' appears to contain non-veg ingredients "
                    f"({', '.join(hidden_meat)}) and violates your Eggetarian diet preference."
                ),
                details={
                    "required_diet": user_diet.value,
                    "is_veg": is_veg,
                    "hidden_ingredients": hidden_meat,
                },
            )
        return None

    return None
