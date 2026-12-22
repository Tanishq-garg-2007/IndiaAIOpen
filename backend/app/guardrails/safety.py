"""Deterministic allergen, diet, and budget guardrails with Indian/English synonym mapping."""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from app.schemas.contracts import DietType, GuardrailError

ALLERGEN_SYNONYMS: dict[str, list[str]] = {
    "peanut": [
        "peanut",
        "peanuts",
        "groundnut",
        "groundnuts",
        "arachis",
        "moongphalli",
        "mungfali",
        "moongfali",
        "moongphali",
        "shengdana",
        "singdana",
        "मूंगफली", "मूँगफली",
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
        "mozzarella",
        "cheddar",
        "malai",
        "chenna",
        "chhena",
        "khoya",
        "mawa",
        "rabri",
        "basundi",
        "whey",
        "casein",
        "caseinate",
        "buttermilk",
        "chaas",
        "raita",
        "lassi",
        "kulfi",
        "makhani",
        "butter chicken",
        "lactose", "दूध", "डेयरी",
    ],
    "tree_nut": [
        "nuts",
        "nut",
        "tree nut",
        "tree nuts",
        "tree_nut",
        "tree_nuts",
        "treenut",
        "treenuts",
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
        "मेवे", "काजू", "बादाम",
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
    "soy": ["soy", "soya", "soybean", "soybeans", "tofu", "edamame", "soy sauce", "सोया", "सोयाबीन"],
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
        "seafood", "झींगा", "केकड़ा",
    ],
    "fish": ["fish", "seafood", "salmon", "surmai", "pomfret", "rohu", "tuna", "machli", "macchi", "मछली"],
    "egg": ["egg", "eggs", "anda", "ande", "omelette", "omelet", "egg bhurji", "anda bhurji", "mayo", "mayonnaise", "अंडा", "अंडे"],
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
_BROAD_ALLERGENS = {
    "nut": {"peanut", "tree_nut"}, "nuts": {"peanut", "tree_nut"},
    "मेवे": {"peanut", "tree_nut"}, "seafood": {"fish", "shellfish"},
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
        term = unicodedata.normalize("NFKC", str(raw)).casefold().strip()
        term = re.sub(r"[_\s\-\u2010-\u2015]+", " ", term)
        if not term:
            continue
        if term in _BROAD_ALLERGENS:
            normalized.update(_BROAD_ALLERGENS[term])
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
        broad_term = re.fullmatch(r"(nut|nuts|seafood|मेवे)(?: allergy| intolerance)?", term)
        if broad_term:
            normalized.update(_BROAD_ALLERGENS[broad_term[1]])
        if not matched:
            normalized.add(term)
    return normalized


def unknown_allergens(allergens: Iterable[str] | None) -> set[str]:
    return normalize_allergens(allergens) - ALLERGEN_SYNONYMS.keys()


_ALLERGEN_NEGATION_PATTERNS: dict[str, tuple[re.Pattern[str], re.Pattern[str]]] = {}
for _canonical, _terms in ALLERGEN_SYNONYMS.items():
    _all_terms = sorted(set(_terms + [_canonical]), key=len, reverse=True)
    _term_alt = "(?:" + "|".join(re.escape(t) for t in _all_terms) + ")"
    _prefix_re = re.compile(
        rf"(?<!\bnot\s)(?<!\bnon[- ])\b(?:no|without|free\s+of)\s*[- ]?{_term_alt}"
        rf"(?:(?:\s*(?:/|&|\bor\b|\bnor\b|\band\b)\s*(?:(?:no|without)\s*[- ]?)?|\s*,\s*(?:(?:or|nor|and)\s+|(?:no|without)\s*[- ]?)?){_term_alt})*\b",
        re.IGNORECASE,
    )
    _suffix_re = re.compile(
        rf"(?<!\bnot\s)\b{_term_alt}"
        rf"(?:\s*(?:/|&|\bor\b|\band\b|,)\s*{_term_alt})*\s*[- ]+free\b",
        re.IGNORECASE,
    )
    _ALLERGEN_NEGATION_PATTERNS[_canonical] = (_prefix_re, _suffix_re)

_SAFE_COMPOUND_RE: dict[str, re.Pattern[str]] = {
    "dairy": re.compile(
        r"\b(?:almond|oat|soy|soya|coconut|rice|cashew|hemp|pea)\s+milk\b"
        r"|\bvegan\s+(?:butter|cheese|cream|yogurt|yoghurt)\b"
        r"|\bdairy[- ]free\s+(?:milk|cheese|butter|cream|yogurt|yoghurt)\b",
        re.IGNORECASE,
    ),
    "gluten": re.compile(
        r"\bgluten[- ]free\s+(?:flour|roti|paratha|chapati|naan|kulcha|bhatura|bread|pasta|noodles|semolina)\b"
        r"|\b(?:almond|rice|buckwheat|millet|oat|coconut|chickpea|gram|besan|ragi|jowar|bajra)\s+flour\b"
        r"|\b(?:rice|glass)\s+noodles?\b|\brice\s+vermicelli\b",
        re.IGNORECASE,
    ),
    "egg": re.compile(
        r"\begg[- ]?free\s+(?:mayo|mayonnaise)\b"
        r"|\beggless\s+(?:mayo|mayonnaise)\b"
        r"|\bvegan\s+(?:mayo|mayonnaise)\b",
        re.IGNORECASE,
    ),
}


def _strip_allergen_negations(text: str, allergen: str) -> str:
    pair = _ALLERGEN_NEGATION_PATTERNS.get(allergen)
    if pair is not None:
        prefix_re, suffix_re = pair
    else:
        esc = re.escape(allergen)
        prefix_re = re.compile(
            rf"(?<!\bnot\s)(?<!\bnon[- ])\b(?:no|without|free\s+of)\s*[- ]?{esc}\b",
            re.IGNORECASE,
        )
        suffix_re = re.compile(rf"(?<!\bnot\s)\b{esc}\s*[- ]+free\b", re.IGNORECASE)
    scrubbed = prefix_re.sub(" ", text)
    return suffix_re.sub(" ", scrubbed)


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


def _flatten_text(value: str | Iterable[str] | None) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        return value
    return " ".join(str(part) for part in value if part)


_MEAT_TERM_ALT = r"(?:chicken|mutton|lamb|beef|pork|bacon|ham|prawn|shrimp|crab|lobster|fish|salmon|tuna|anchovy|squid|keema|pepperoni|salami|sausage)"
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
    haystack = unicodedata.normalize("NFKC", f"{dish_name} {dish_desc} {ingredients_text}").strip()
    if haystack:
        matched_allergens: list[str] = []
        matched_terms: list[str] = []
        for allergen in sorted(user_norm):
            safe_compound_re = _SAFE_COMPOUND_RE.get(allergen)
            scrubbed = safe_compound_re.sub(" ", haystack) if safe_compound_re is not None else haystack
            scrubbed = _strip_allergen_negations(scrubbed, allergen)
            pattern = _ALLERGEN_REGEXES.get(allergen)
            if pattern is not None:
                m = pattern.search(scrubbed)
                if m is not None:
                    matched_allergens.append(allergen)
                    matched_terms.append(m.group(0).lower())
            elif re.search(rf"\b{re.escape(allergen)}\b", scrubbed.lower()):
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
