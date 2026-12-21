"""Deterministic allergen, diet, and budget guardrails with Indian/English synonym mapping."""

from __future__ import annotations

import re
from typing import Iterable

from app.schemas.contracts import DietType, GuardrailError

ALLERGEN_SYNONYMS: dict[str, list[str]] = {
    "peanut": [
        "peanut",
        "peanuts",
        "groundnut",
        "groundnuts",
        "mungfali",
        "moongfali",
        "shengdana",
        "singdana",
    ],
    "dairy": [
        "dairy",
        "milk",
        "paneer",
        "ghee",
        "cream",
        "butter",
        "makkhan",
        "makhan",
        "curd",
        "dahi",
        "yogurt",
        "yoghurt",
        "cheese",
        "malai",
        "chenna",
        "chhena",
        "khoya",
        "mawa",
        "rabri",
        "basundi",
        "whey",
        "buttermilk",
        "chaas",
        "raita",
        "lassi",
        "kulfi",
        "butter chicken",
    ],
    "nuts": [
        "nuts",
        "nut",
        "tree nut",
        "tree nuts",
        "cashew",
        "cashews",
        "kaju",
        "almond",
        "almonds",
        "badam",
        "pistachio",
        "pistachios",
        "pista",
        "walnut",
        "walnuts",
        "akhrot",
        "hazelnut",
        "hazelnuts",
        "pecan",
        "pecans",
        "macadamia",
        "brazil nut",
        "pine nut",
        "chilgoza",
    ],
    "gluten": [
        "gluten",
        "wheat",
        "gehu",
        "gehun",
        "maida",
        "naan",
        "roti",
        "paratha",
        "chapati",
        "kulcha",
        "bhatura",
        "suji",
        "sooji",
        "rava",
        "semolina",
        "atta",
        "barley",
        "rye",
        "seitan",
        "pasta",
        "bread",
        "noodles",
    ],
    "soy": ["soy", "soya", "tofu", "edamame", "soy sauce"],
    "shellfish": [
        "shellfish",
        "prawn",
        "prawns",
        "jhinga",
        "chingri",
        "shrimp",
        "shrimps",
        "crab",
        "lobster",
        "squid",
        "calamari",
        "mussel",
        "mussels",
        "oyster",
        "oysters",
        "clam",
        "clams",
    ],
    "egg": ["egg", "eggs", "anda", "ande", "omelette", "omelet", "bhurji", "mayo", "mayonnaise"],
    "sesame": ["sesame", "til", "tahini", "gingelly"],
    "mustard": ["mustard", "rai", "sarso", "sarson"],
}

# Build reverse lookup: synonym -> canonical allergen key
_SYNONYM_TO_CANONICAL: dict[str, str] = {}
for _canonical, _terms in ALLERGEN_SYNONYMS.items():
    _SYNONYM_TO_CANONICAL[_canonical.lower()] = _canonical
    for _term in _terms:
        _SYNONYM_TO_CANONICAL[_term.lower()] = _canonical

# Precompile word-boundary regex per canonical allergen (longest terms first)
_ALLERGEN_REGEXES: dict[str, re.Pattern[str]] = {
    canonical: re.compile(
        r"\b(?:" + "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True)) + r")\b",
        re.IGNORECASE,
    )
    for canonical, terms in ALLERGEN_SYNONYMS.items()
}

_DIET_STRICTNESS: dict[DietType, int] = {
    DietType.nonveg: 0,
    DietType.eggetarian: 1,
    DietType.veg: 2,
    DietType.jain: 3,
}


def normalize_allergens(allergens: Iterable[str] | None) -> set[str]:
    """Map free-form English/Indian allergen names to canonical keys."""
    if not allergens:
        return set()
    normalized: set[str] = set()
    for raw in allergens:
        term = str(raw).strip().lower()
        if not term:
            continue
        canonical = _SYNONYM_TO_CANONICAL.get(term)
        if canonical:
            normalized.add(canonical)
            continue
        # Handle plural/phrase inputs like "tree nut allergy"
        matched = False
        for key, pattern in _ALLERGEN_REGEXES.items():
            if pattern.search(term):
                normalized.add(key)
                matched = True
        if not matched:
            normalized.add(term)
    return normalized


_JAIN_TERM_ALT = r"(?:spring\s+onions?|onions?|pya?az|garlic|lehsun|lahsun|shallots?)"
_JAIN_FORBIDDEN_RE = re.compile(rf"\b{_JAIN_TERM_ALT}\b", re.IGNORECASE)
_JAIN_NEGATION_PREFIX_RE = re.compile(
    rf"\b(?:no|without|free\s+of)\s*[- ]?{_JAIN_TERM_ALT}"
    rf"(?:(?:\s*(?:/|&|\bor\b|\bnor\b|\band\b)\s*|\s*,?\s*no\s*[- ]?){_JAIN_TERM_ALT})*",
    re.IGNORECASE,
)
_JAIN_NEGATION_SUFFIX_RE = re.compile(
    rf"\b{_JAIN_TERM_ALT}"
    rf"(?:\s*(?:/|&|\bor\b|\band\b)\s*{_JAIN_TERM_ALT})*\s*[- ]?free\b",
    re.IGNORECASE,
)


def _flatten_text(value: str | Iterable[str] | None) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        return value
    return " ".join(str(part) for part in value if part)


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


def check_allergen_conflict(
    user_allergens: Iterable[str] | None,
    dish_allergens: Iterable[str] | None,
    dish_name: str = "",
    dish_desc: str = "",
    ingredients: str | Iterable[str] | None = None,
) -> GuardrailError | None:
    """Block if explicit dish allergen tags or name/description/ingredients synonyms overlap."""
    user_norm = normalize_allergens(user_allergens)
    if not user_norm:
        return None

    dish_norm = normalize_allergens(dish_allergens)
    direct_overlap = sorted(user_norm & dish_norm)
    if direct_overlap:
        return GuardrailError(
            code="ALLERGEN_BLOCK",
            message=f"Blocked: '{dish_name or 'This dish'}' contains {', '.join(direct_overlap)}, which conflicts with your allergen profile.",
            details={
                "matched_allergens": direct_overlap,
                "source": "tag",
                "dish_name": dish_name,
            },
        )

    ingredients_text = _flatten_text(ingredients)
    haystack = f"{dish_name} {dish_desc} {ingredients_text}".strip()
    if haystack:
        lower_haystack = haystack.lower()
        matched_allergens: list[str] = []
        matched_terms: list[str] = []
        for allergen in sorted(user_norm):
            pattern = _ALLERGEN_REGEXES.get(allergen)
            if pattern is not None:
                m = pattern.search(haystack)
                if m:
                    matched_allergens.append(allergen)
                    matched_terms.append(m.group(0).lower())
            elif re.search(rf"\b{re.escape(allergen)}\b", lower_haystack):
                matched_allergens.append(allergen)
                matched_terms.append(allergen)

        if matched_allergens:
            return GuardrailError(
                code="ALLERGEN_BLOCK",
                message=(
                    f"Blocked: '{dish_name or 'This dish'}' appears to contain "
                    f"{', '.join(matched_terms)} ({', '.join(matched_allergens)}), "
                    "which conflicts with your allergen profile."
                ),
                details={
                    "matched_allergens": matched_allergens,
                    "matched_terms": matched_terms,
                    "source": "text_synonym",
                    "dish_name": dish_name,
                },
            )

    return None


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
) -> GuardrailError | None:
    """Enforce deterministic dietary restrictions (including hidden non-Jain text checks)."""
    user_diet = _coerce_diet(diet)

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
        return None

    return None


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
