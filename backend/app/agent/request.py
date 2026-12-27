"""Deterministic parsing of Genie requests and explicit user consent."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.guardrails.safety import ALLERGEN_SYNONYMS, normalize_allergens

NO_MATCH_PREFIX = "I couldn't find an available match"

_CONFIRM_RE = re.compile(
    r"\b("
    r"yes|yep|yeah|confirm|confirmed|place it|place (?:the |this |my )?order|"
    r"go ahead|proceed(?: with the order)?|book it|pack it|order it|confirm (?:the|this|my) order|(?:ab )?order kar\s?do|order place kar\s?do|kar\s?do|haan|haa|"
    r"theek hai|thik hai|ok order|okay order|ok place|yes confirm|sure order|sure"
    r")\b",
    re.IGNORECASE,
)
_CART_MUTATION_RE = re.compile(
    r"\b(add|swap|also|extra|more|instead|make\s+it|change|remove)\b",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(
    r"\b(no|nope|nah|nahi|nahin|mat|don'?t|do not|cancel|stop|wait|hold on|never mind|change|remove)\b|नहीं|मत",
    re.IGNORECASE,
)
_HINGLISH_RE = re.compile(
    r"\b(kuch|khana|bhook|bhookh|khila|mangwa|manga|karo|bhai|yaar|chahiye|pasand)\b",
    re.IGNORECASE,
)
_CART_ORDER_WORDS_RE = re.compile(
    r"\b("
    r"cart|confirm|confirmed|preview|checkout|edit|swap|change|remove|clear|delete|drop|"
    r"double|halve|half|aadha|"
    r"cancel|track|repeat|reorder|make\s+it|qty|quantity|replace|increase|decrease|"
    r"yes|yep|yeah|haan|haa|proceed|go\s+ahead|place|approve|reconfirm|high[\s-]?value"
    r")\b",
    re.IGNORECASE,
)
_ORDER_STATUS_COMMAND_RE = re.compile(
    r"\b(?:show|track|check|cancel|where(?:'s|\s+is))\s+(?:my\s+)?orders?\b|\bmy\s+orders?\b|\border\s+status\b",
    re.IGNORECASE,
)
_CANCEL_REQUEST_RE = re.compile(r"\bcancel\b", re.IGNORECASE)
_ORPHAN_EDIT_RE = re.compile(
    r"^\s*(?:make\s+it\s+(?:two|2|double|three|3)|double\s+it|swap\s+it|change\s+it|repeat\s+it|remove\s+it)\s*[.!?]*\s*$",
    re.IGNORECASE,
)
_ADDRESS_RE = re.compile(
    r"\b(?:deliver\s+(?:it\s+)?to|delivery\s+address\s*[:=]|change\s+(?:my\s+)?address\s+to)\s*(.+)$",
    re.IGNORECASE,
)
_PRICE_CAP_RE = re.compile(
    r"\b(under|below|less than|up to|within|at most|no more than|max(?:imum)?(?: total)?|budget(?: of| is| to|:)?)[ \t]*"
    r"(?:₹|rs\.?\s*|inr\s*)?(\d[\d,]*(?:\.\d{1,2})?)\b(?!\s*(?:minutes?|mins?|hours?|hrs?)\b)",
    re.IGNORECASE,
)
_ETA_CAP_RE = re.compile(
    r"\b(?:within|under|in|by|at most)\s+(\d{1,3})\s*(?:minutes?|mins?)\b", re.IGNORECASE,
)
_CONJOINED_PRICE_RE = re.compile(
    r"\b(under|below|less than|up to|within|at most|no more than)\s+\d{1,3}\s*(?:minutes?|mins?)\s+(?:and|,)\s*"
    r"(?:₹|rs\.?\s*|inr\s*)?(\d[\d,]*(?:\.\d{1,2})?)\b(?!\s*(?:minutes?|mins?|hours?|hrs?)\b)",
    re.IGNORECASE,
)
_ALLERGEN_NAMES = "|".join(re.escape(name) for name in sorted(
    {name for key, names in ALLERGEN_SYNONYMS.items() for name in (key, *names)}, key=len, reverse=True,
))
_ALLERGEN_REQUEST_RE = re.compile(
    rf"(?<!not )\b(?:allergic to|allergy to|can['’]?t eat|cannot eat|intolerant to)\s+([^,.!?]+)"
    rf"|\b(?:no|without)\s+((?:{_ALLERGEN_NAMES}|nuts|seafood)(?!\w)"
    rf"(?:(?:\s+(?:and|or)\s+|\s*[/&]\s*)(?:{_ALLERGEN_NAMES}|nuts|seafood)(?!\w))*)"
    rf"|(?<!\w)({_ALLERGEN_NAMES})(?:[-\s]+(?:free|allergy|intolerant|se allergy|ki allergy|nahi|mat dena))"
    rf"|(?<!\w)({_ALLERGEN_NAMES})\s*(?:से एलर्जी|नहीं चाहिए)"
    rf"|(?<!\w)(?:mujhe\s+)?([\w-]+)\s+(?:se allergy|से एलर्जी)",
    re.IGNORECASE,
)
_ALLERGY_SIGNAL = re.compile(r"allerg|intoleran|can['’]?t eat|cannot eat|एलर्जी", re.I)
_ALLERGY_CORRECTION = re.compile(r"\b(?:i am|i'm) (?:not|no longer) allergic to\s+([^.!?,]+)", re.I)
_NO_ALLERGY_REPORT = re.compile(r"\b(?:no|without) (?:known )?allergies\b", re.I)
_ORDER_PREFIX_RE = re.compile(r"^(?:please\s+)?(?:order(?: me)?|get me|add|i want|i'd like)\s+", re.I)
_NAMED_RESTAURANT_RE = re.compile(r"^from\s+([^,!?]+)(?:,\s*(?:whatever|anything).*)?$", re.I)
_QUANTITIES = dict(zip(("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), range(1, 11)))
_QUANTITY_TERM = r"\d{1,2}|" + "|".join(_QUANTITIES)
_HINGLISH_QUANTITIES = {"ek": 1, "do": 2, "teen": 3, "chaar": 4, "paanch": 5}
_EXACT_QUANTITY = re.compile(
    rf"^(?:please\s+)?(?:make\s+it\s+({_QUANTITY_TERM})|({_QUANTITY_TERM}|ek|do|teen|chaar|paanch)\s+kar\s*do)[.!]?$",
    re.I,
)
_USUAL_REQUEST = re.compile(r"\b(?:my usual|my regular|repeat my last order)\b", re.I)
_FOOD_ACTION = re.compile(r"\b(?:order|add|get me|show|find|have|suggest|recommend|want)\b", re.I)
_ALLERGY_ACKNOWLEDGEMENT = re.compile(r"\b(?:i(?:'m| am| have)|remember(?: this| that| it)?|please)\b", re.I)
_QUANTITY_PREFIX_RE = re.compile(rf"^({_QUANTITY_TERM})\s+(?:plates?(?:\s+of)?\s+|portions?(?:\s+of)?\s+)?", re.I)
_QUANTITY_SUFFIX_RE = re.compile(rf"\s+for\s+({_QUANTITY_TERM})\b", re.I)
_MEAL_TERMS = {"breakfast", "brunch", "lunch", "dinner", "meal"}
_FILLER_TOKENS = frozenset({
    # English pronouns, auxiliaries, prepositions, greetings
    "i", "im", "m", "me", "my", "we", "you", "your", "us", "am", "is", "are", "was",
    "a", "an", "the", "and", "or", "for", "of", "to", "in", "on", "at", "with", "from",
    "hi", "hello", "hey", "yo", "please", "pls", "plz", "can", "could", "would", "should",
    "will", "what", "when", "which", "that", "this", "it", "just", "very", "really", "too", "so", "bit", "little",
    "arrives", "arriving", "comes", "coming", "takes", "taking", "deliver", "delivers", "delivered", "delivery",
    # Generic ordering / meal / filler words
    "hungry", "starving", "feeling", "get", "give", "grab", "want", "need", "like",
    "order", "ordering", "eat", "eating", "have", "having", "suggest", "suggestion",
    "recommend", "recommendation", "show", "find", "pick", "choose", "decide", "surprise",
    "food", "foods", "meal", "meals", "dish", "dishes", "item", "items", "option", "options",
    "something", "anything", "nothing", "everything", "some", "any", "stuff", "thing", "things",
    "dinner", "lunch", "breakfast", "brunch", "snack", "snacks", "tonight", "today", "now",
    # Vague descriptors without dish/cuisine/diet/price
    "spicy", "mild", "light", "quick", "fast", "good", "nice", "tasty", "yummy", "delicious",
    "hot", "cold", "warm", "heavy", "filling", "fresh", "best", "popular", "random", "comfort",
    "different", "great", "amazing",
    # Hinglish filler
    "kuch", "khuch", "khana", "khila", "khilao", "bhook", "bhookh", "lagi", "lag", "hai",
    "do", "de", "kar", "karo", "karde", "kardo", "bhai", "yaar", "acha", "accha", "badiya",
    "mast", "koi", "bhi", "mangwa", "manga", "chahiye", "dekh", "bata", "batao", "mujhe",
    "mujhko", "aaj", "ya", "aur", "sa", "si", "se",
})


def is_ambiguous_request(message: str, has_history: bool = False) -> bool:
    """Return True if a fresh turn contains only generic/filler tokens or an orphan cart edit."""
    text = (message or "").strip()
    if not text:
        return True
    if _ORDER_STATUS_COMMAND_RE.search(text):
        return False
    if _ORPHAN_EDIT_RE.search(text) or _EXACT_QUANTITY.fullmatch(text):
        return not has_history
    if re.search(r"\b(?:jain|vegetarian|vegan|nonveg)\b", text, re.I) and _MEAL_TERMS.intersection(text.lower().split()):
        return False
    if _ALLERGEN_REQUEST_RE.search(text) and _MEAL_TERMS.intersection(text.lower().split()):
        return False
    if re.search(r"\b(?:spicy|mild|light|lunch|dinner|breakfast|brunch)\b", text, re.I) and (_PRICE_CAP_RE.search(text) or _ETA_CAP_RE.search(text)):
        return False
    stripped = _ETA_CAP_RE.sub("", _PRICE_CAP_RE.sub("", text))
    if re.search(r"[\u0900-\u097f]", stripped):
        return False
    tokens = re.findall(r"[a-z]+", stripped.lower())
    if not tokens:
        return True
    return all(tok in _FILLER_TOKENS for tok in tokens)


_REFUSAL_RE = re.compile(
    r"\s*(?:(?:no|nope|nah|nahi|nahin|नहीं)[,.!\s]*)?(?:thanks?|not yet|hold on|wait|"
    r"(?:don['’]?t|do not)\s+(?:order|place)(?:\s+(?:that|it|(?:the|this|my|an) order))?(?:\s+(?:yet|now))?|"
    r"(?:abhi\s+)?(?:order\s+)?mat\s+(?:karo|karna)|(?:abhi\s+)?order\s+nahi(?:n)?\s+(?:karna|kar\s*do)|"
    r"(?:अभी\s+)?(?:ऑर्डर\s+)?मत\s+(?:करो|करना))[.!।]?\s*"
    r"|\s*(?:no|nope|nah|nahi|nahin|नहीं)[.!।]?\s*",
    re.I,
)


def is_order_refusal(message: str) -> bool:
    return bool(_REFUSAL_RE.fullmatch(message))


def is_explicit_confirmation(message: str) -> bool:
    """Accept stand-alone affirmative replies and the explicit checkout button label."""
    text = (message or "").strip().rstrip(".!।॥！").strip().lower()
    if not text or _NEGATION_RE.search(text) or _CART_MUTATION_RE.search(text):
        return False
    if text in (
        "confirm my order", "confirm and place my order", "yes, i explicitly approve the high value order",
        "हाँ", "हां", "जी हाँ", "ऑर्डर कर दो",
        "हाँ, ऑर्डर कर दो", "हां, ऑर्डर कर दो", "हाँ ऑर्डर कर दो", "हां ऑर्डर कर दो",
    ):
        return True
    text = re.sub(r"\s+please$", "", text)
    if match := re.fullmatch(r"(?:yes|yep|yeah|haan|haa|sure)[,\s]+(.+)", text):
        return bool(_CONFIRM_RE.fullmatch(match[1]))
    parts = [part.strip() for part in text.split(",")]
    return all(_CONFIRM_RE.fullmatch(part) for part in parts)


def _request_constraints(message: str, history: list[dict[str, Any]]) -> dict[str, Any]:
    """Carry forward explicit limits when editing a cart or refining an unsuccessful search."""
    relevant = [message]
    refining = bool(history and history[-1]["role"] == "assistant"
                    and history[-1]["content"].startswith(NO_MATCH_PREFIX))
    if refining or _CART_MUTATION_RE.search(message) or _ORPHAN_EDIT_RE.search(message):
        for turn in reversed(history):
            if turn["role"] != "user":
                if refining and not turn["content"].startswith(NO_MATCH_PREFIX):
                    break
                continue
            previous = turn["content"]
            if is_explicit_confirmation(previous):
                break
            relevant.insert(0, previous)
            if not refining and not _CART_MUTATION_RE.search(previous):
                break
    limits: dict[str, Any] = {}
    allergens: set[str] = set()
    for text in relevant:
        for match in _PRICE_CAP_RE.finditer(text):
            cap = float(match[2].replace(",", ""))
            if match[1].lower() in ("under", "below", "less than"):
                cap = round(cap - 0.01, 2)
            if cap > 0:
                limits["max_total"] = cap
                break
        if conjoined := _CONJOINED_PRICE_RE.search(text):
            cap = float(conjoined[2].replace(",", ""))
            if conjoined[1].lower() in ("under", "below", "less than"):
                cap = round(cap - 0.01, 2)
            if cap > 0:
                limits["max_total"] = cap
        eta = _ETA_CAP_RE.search(text)
        if eta and int(eta[1]) > 0:
            limits["max_eta_min"] = int(eta[1])
        if re.search(r"\bjain\b", text, re.I):
            limits["diet"] = "jain"
        elif re.search(r"(?<!non[- ])\b(?:vegetarian|veg)\b", text, re.I):
            limits["diet"] = "veg"
        if text == message:
            for match in _ALLERGEN_REQUEST_RE.finditer(text):
                phrase = next(value for value in match.groups() if value is not None).strip()
                phrase = re.split(r"\b(?:and|then)\s+(?:i|please|order|add|get)\b", phrase, maxsplit=1, flags=re.I)[0]
                terms = re.split(r"\s+(?:and|or)\s+|[/&]", phrase, flags=re.I)
                allergens.update(normalize_allergens(terms))
    if allergens:
        limits["exclude_allergens"] = sorted(allergens)
    return limits


@dataclass
class SingleDishRequest:
    search: dict[str, Any]
    quantity: int
    meal: bool = False

    @property
    def named_dish(self) -> str:
        return self.search.get("dish_query", "")


def _single_dish_request(message: str, limits: dict[str, Any]) -> SingleDishRequest | None:
    """Recognize a single catalog choice without guessing at multi-item or browse requests."""
    raw = message.lower().strip(" .!।")
    if re.search(r"[^\x00-\x7f₹]", raw):
        return None
    if _USUAL_REQUEST.search(raw) or "remember" in raw or raw.endswith("?"):
        return None
    query = _ORDER_PREFIX_RE.sub("", raw, count=1)
    if query != raw and (match := _NAMED_RESTAURANT_RE.fullmatch(query)):
        return SingleDishRequest({"restaurant_query": match[1].strip()}, 1)
    if _ORDER_STATUS_COMMAND_RE.search(raw) or re.search(
        r"\b(?:show|list|suggest|recommend|find|compare|options|swap|remove|instead|change|cancel|preview|track)\b",
        raw,
    ):
        return None
    query = _CONJOINED_PRICE_RE.sub("", query)
    query = _PRICE_CAP_RE.sub("", query)
    query = _ETA_CAP_RE.sub("", query)
    query = _ALLERGEN_REQUEST_RE.sub("", query)
    query = re.sub(r"\b(?:that arrives|i am|i'm|non[- ]?veg(?:etarian)?|eggetarian|vegetarian|jain)\b", "", query).strip(" ,")
    query = re.sub(r"\s+for\s+(?:the|my|our)\s+(?:office|team|family|group)$", "", query)
    quantity = 1
    quantity_match = _QUANTITY_PREFIX_RE.search(query) or _QUANTITY_SUFFIX_RE.search(query)
    if quantity_match:
        amount = quantity_match[1]
        quantity = int(amount) if amount.isdecimal() else _QUANTITIES[amount]
        query = (query[:quantity_match.start()] + query[quantity_match.end():]).strip()
    if not 1 <= quantity <= 20 or re.search(r"[,?]|\b(?:and|or|but|also|with|except)\b", query):
        return None
    if query == raw and not limits and not quantity_match and not query.endswith(" please"):
        return None
    if _CART_ORDER_WORDS_RE.search(query):
        return None
    words = re.findall(r"[a-z][a-z'-]*", query)
    dish_words = [word for word in words if word not in _FILLER_TOKENS]
    if not dish_words and not limits:
        return None
    if len(dish_words) > 4 or re.search(r"\d", query):
        return None
    search: dict[str, Any] = {}
    if dish_words:
        description = " ".join("biryani" if word == "biryanis" else word for word in dish_words)
        if description in {"chinese", "south indian", "north indian", "street food", "continental", "italian"}:
            search["cuisine"] = description
        else:
            search["dish_query"] = description
    if "spicy" in words:
        search["min_spice"] = 4
    return SingleDishRequest(search, quantity, meal=bool(_MEAL_TERMS.intersection(words)))
