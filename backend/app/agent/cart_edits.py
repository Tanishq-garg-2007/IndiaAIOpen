"""Resolve explicit chat edits against the live cart and catalog before writing."""

import re
from dataclasses import asdict, dataclass
from difflib import get_close_matches
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import session_memory
from app.agent.request import _ALLERGEN_REQUEST_RE, _ETA_CAP_RE, _EXACT_QUANTITY, _HINGLISH_QUANTITIES, _PRICE_CAP_RE, _QUANTITIES
from app.commerce.catalog import get_menu, search_restaurants
from app.commerce.chat_cart import apply_cart_edit, conversation_scope, read_snapshot
from app.db.models import ChatConversation, User
from app.schemas.contracts import CartState, GetMenuInput, SearchRestaurantsInput

_NUMBERS = {**_QUANTITIES, **_HINGLISH_QUANTITIES}
_NUMBER = r"\d+|" + "|".join(_NUMBERS)
_REFERENCE = re.compile(
    r"(?:it|this|that|(?:this|that) (?:dish|item|one)|"
    r"(?:the |that )?(?:same|previous|earlier) (?:one|dish|item)|the one from earlier|"
    r"wahi(?: wala)?|usko|isko|वही|उसको|इसको)", re.I,
)
_UNDO = re.compile(r"(?:please )?(?:undo(?: (?:it|(?:my |the )?last (?:cart )?(?:change|edit|action)))?|last change undo karo|undo kar\s*do|undo करो)", re.I)
_COMPLEX_REFERENCE = re.compile(r"\b(?:earlier|liked|mentioned|suggested|cheaper|previously)\b", re.I)
_UNNAMED_DISH = re.compile(r"\b(?:something|anything|whatever|kuch|koi)\b|कुछ|कोई", re.I)
_SPLIT = re.compile(r"\s*(?:[,;]|\band then\b|\bthen\b|\band\b|\baur\b|और)\s*", re.I)
MAX_CART_CLARIFICATIONS = 5
_AMBIGUOUS_CHOICES = {"both", "either", "any", "whichever", "not sure", "dono", "koi bhi", "कोई भी", "दोनों", "पता नहीं"}
_CLARIFICATION_LIMIT_REPLY = (
    "I couldn't resolve that cart edit after five clarification questions. "
    "I haven't changed your cart. Please start a new request with the exact dish and quantity."
)


@dataclass
class Edit:
    action: str
    name: str = "it"
    quantity: int = 1
    replacement: str = ""
    restaurant: str = ""


@dataclass
class EditResult:
    cart: CartState | None = None
    reply: str = ""
    clarification: bool = False


def _name(text: str) -> str:
    text = re.sub(r"^(?:the|my)\s+", "", text.strip(), flags=re.I)
    text = re.sub(r"\s+(?:ki|की)\s+(?:quantity|मात्रा)$", "", text, flags=re.I)
    text = re.sub(r"^wahi\s+(.+?)\s+wala$", r"\1", text, flags=re.I)
    return " ".join(text.casefold().split())


def _number(text: str) -> int:
    return int(text) if text.isdecimal() else _NUMBERS[text.casefold()]


def _clause(text: str) -> Edit | None:
    text = re.sub(r"^(?:please|can you|could you)\s+", "", text.strip(), flags=re.I)
    text = re.sub(r"\s+(?:please|from (?:my |the )?cart|to (?:my |the )?cart)$", "", text, flags=re.I)
    if match := re.fullmatch(r"(double|halve|half|aadha|आधा)(?:\s+(?:kar\s*do|कर\s*दो))?", text, re.I):
        return Edit("double" if match[1].casefold() == "double" else "half")
    if match := re.fullmatch(r"(?:swap|replace) (.+?) (?:with|for) (.+)", text, re.I):
        return Edit("replace", match[1], replacement=match[2])
    if match := re.fullmatch(
        r"(.+?)\s+(?:hata\s*do|हटा\s*दो)\s*"
        r"(?:(?:is|us)(?:ke|ki)\s+jagah|(?:इसके|इसकी|उसके|उसकी)\s+जगह)\s+"
        r"(.+?)\s+(?:order|add)\s+(?:kar\s*do|कर\s*दो)", text, re.I,
    ):
        return Edit("replace", match[1], replacement=match[2])
    if match := re.fullmatch(r"(?:remove|delete)\s+(.+)|(.+?)\s+(?:hata\s*(?:do|karo)|हटा\s*(?:दो|दें))", text, re.I):
        return Edit("remove", match[1] or match[2])
    if match := re.fullmatch(r"double(?:\s+(?:the\s+)?quantity\s+of)?\s+(.+)|(.+?)\s+(?:ko\s+)?double(?:\s+kar\s*(?:do|dena)|\s+कर\s*दो)", text, re.I):
        return Edit("double", match[1] or match[2])
    if match := re.fullmatch(r"(?:halve|half)\s+(.+)|(?:reduce|cut)\s+(.+?)\s+(?:to|in)\s+half|(.+?)\s+(?:ko\s+)?(?:aadha|adha|half|आधा)\s+(?:kar\s*do|कर\s*दो)", text, re.I):
        return Edit("half", next(value for value in match.groups() if value))
    if match := re.fullmatch(rf"(increase|reduce|decrease)\s+(.+?)\s+by\s+({_NUMBER})(?:\s+portions?)?", text, re.I):
        return Edit("increase" if match[1].casefold() == "increase" else "decrease", match[2], _number(match[3]))
    if match := re.fullmatch(rf"(?:make|set|change|increase|reduce|decrease)\s+(.+?)\s+(?:to\s+)?(?:total\s+)?({_NUMBER})(?:\s+(?:portions?|pieces?))?", text, re.I):
        return Edit("set", match[1], _number(match[2]))
    if match := re.fullmatch(rf"(.+?)\s+(?:ko\s+)?(?:total\s+)?({_NUMBER})\s+(?:kar\s*do|कर\s*दो)", text, re.I):
        return Edit("set", match[1], _number(match[2]))
    if match := re.fullmatch(r"add\s+(.+)|(.+?)\s+add\s*(?:kar\s*do|karo|कर\s*दो)", text, re.I):
        target = re.sub(r"\s+again$", "", match[1] or match[2], flags=re.I)
        if quantity := re.fullmatch(rf"({_NUMBER})\s+(?:(?:portions?|plates?)\s+of\s+)?(.+)", target, re.I):
            return Edit("add", quantity[2], _number(quantity[1]))
        return Edit("add", target)
    return None


_BUDGET_EDIT_RE = re.compile(
    r"^(?:please\s+)?(?:set|raise|increase|change|update|lower)\s+(?:my\s+)?(?:budget|limit|cap|max(?:imum)?(?:\s+total)?)\b",
    re.I,
)
_NON_ITEM_TARGETS = frozenset({"budget", "limit", "cap", "max total", "maximum total", "price limit", "spending limit"})


def _has_non_ascii_word(text: str) -> bool:
    return bool(re.search(r"[^\x00-\x7f₹]", text or ""))


def parse_cart_request(message: str, *, has_history: bool) -> list[Edit] | str | None:
    text = message.strip().rstrip(".!।").strip()
    if _BUDGET_EDIT_RE.search(text):
        return None
    if _UNDO.fullmatch(text):
        return "undo"
    if re.fullmatch(r"(?:show|view|check) (?:me )?(?:my |the )?cart|(?:mera )?cart dikhao", text, re.I):
        return "view"
    if text.endswith("?"):
        return None
    text = _ALLERGEN_REQUEST_RE.sub("", _ETA_CAP_RE.sub("", _PRICE_CAP_RE.sub("", text))).strip(" ,")
    text = re.sub(r",\s*(?=(?:iske|iski|uske|uski|इसके|इसकी|उसके|उसकी)\s+(?:jagah|जगह))", " ", text, flags=re.I)
    parts = _SPLIT.split(text)
    parsed = [_clause(part) for part in parts]
    if len(parts) > 1 and sum(part is not None for part in parsed) > 1:
        return [part for part in parsed if part is not None] if all(parsed) else "clarify"
    edit = _clause(text)
    if edit and _COMPLEX_REFERENCE.search(edit.name) and not _REFERENCE.fullmatch(_name(edit.name)):
        return None
    # Some quantity commands already have an exact, tested path in Genie.
    if edit and (edit.action in {"double", "half", "replace", "increase", "decrease"} or (
        has_history and edit.action in {"add", "remove", "set"}
    )):
        if _name(edit.name) in _NON_ITEM_TARGETS:
            return None
        if _has_non_ascii_word(edit.name) or _has_non_ascii_word(edit.replacement):
            return None
        return [edit]
    if re.fullmatch(r"(?:edit|change|swap) (?:it|(?:my |the )?cart)", text, re.I):
        return "clarify"
    return None


def _mentioned_names(names: list[str], text: str) -> list[str]:
    return [name for name in names if re.search(rf"(?<!\w){re.escape(_name(name))}(?!\w)", _name(text))]


async def _reference(
    db: AsyncSession, user: User, conversation_id: str, turn: int, message: str,
    history: list[dict[str, Any]], names: list[str],
) -> list[str]:
    for previous in reversed(history):
        if previous["role"] == "user" and (matches := _mentioned_names(names, previous["content"])):
            return matches
    for memory in await session_memory.recall(db, user.id, conversation_id, turn, message):
        if matches := _mentioned_names(names, memory["user_said"]):
            return matches
    return names


async def _fuzzy_correct_dish_name(
    db: AsyncSession, user: User, name: str, restaurant_id: str | None, limits: dict[str, Any],
) -> str | None:
    """Correct minor typos (e.g. panner -> paneer) against open in-stock catalog dish tokens."""
    filters = {key: limits[key] for key in ("diet", "exclude_allergens", "max_eta_min") if key in limits}
    if restaurant_id:
        try:
            menu = await get_menu(db, user, GetMenuInput(restaurant_id=restaurant_id, limit=50, **filters),
                                  profile_safe_only=True)
        except LookupError:
            return None
        dish_names = [dish.name for dish in menu.dishes if dish.in_stock and menu.restaurant and menu.restaurant.is_open]
    else:
        search = await search_restaurants(db, user, SearchRestaurantsInput(only_open=True, limit=30, **filters))
        dish_names = [dish.name for restaurant in search.restaurants for dish in restaurant.matching_dishes]
    vocab = sorted({tok for dn in dish_names for tok in re.findall(r"[a-z]+", dn.casefold()) if len(tok) >= 3})
    tokens = re.findall(r"[a-z]+", name.casefold())
    if not tokens or not vocab:
        return None
    corrected = []
    changed = False
    for tok in tokens:
        if tok in vocab or len(tok) < 3:
            corrected.append(tok)
        elif close := get_close_matches(tok, vocab, n=1, cutoff=0.78):
            corrected.append(close[0])
            changed = True
        else:
            corrected.append(tok)
    return " ".join(corrected) if changed else None


async def _catalog_matches(
    db: AsyncSession, user: User, name: str, restaurant_id: str | None, limits: dict[str, Any],
    *, _allow_fuzzy: bool = True,
) -> list[tuple[str, str, str, str, float]]:
    filters = {key: limits[key] for key in ("diet", "exclude_allergens", "max_eta_min") if key in limits}
    if restaurant_id:
        try:
            menu = await get_menu(db, user, GetMenuInput(restaurant_id=restaurant_id, query=name, limit=50, **filters),
                                  profile_safe_only=True)
        except LookupError:
            return []
        matches = [(dish.id, dish.name, restaurant_id, dish.restaurant_name, float(dish.price)) for dish in menu.dishes
                   if dish.in_stock and menu.restaurant and menu.restaurant.is_open]
    else:
        search = await search_restaurants(db, user, SearchRestaurantsInput(
            dish_query=name, only_open=True, limit=30, **filters,
        ))
        matches = [(dish.dish_id, dish.name, restaurant.id, restaurant.name, float(dish.price))
                   for restaurant in search.restaurants for dish in restaurant.matching_dishes]
    if not matches and _allow_fuzzy:
        if corrected := await _fuzzy_correct_dish_name(db, user, name, restaurant_id, limits):
            matches = await _catalog_matches(db, user, corrected, restaurant_id, limits, _allow_fuzzy=False)
    if not matches and _allow_fuzzy:
        # Language-agnostic fallback for extra trailing/leading filler words:
        # match dishes whose full name tokens are a subset of the query tokens.
        q_tokens = set(re.findall(r"[a-z]+", name.casefold()))
        if len(q_tokens) >= 2:
            if restaurant_id:
                try:
                    full_menu = await get_menu(db, user, GetMenuInput(restaurant_id=restaurant_id, limit=50, **filters),
                                               profile_safe_only=True)
                except LookupError:
                    full_menu = None
                pool = [(d.id, d.name, restaurant_id, d.restaurant_name, float(d.price))
                        for d in (full_menu.dishes if full_menu else [])
                        if d.in_stock and full_menu and full_menu.restaurant and full_menu.restaurant.is_open]
            else:
                broad = await search_restaurants(db, user, SearchRestaurantsInput(only_open=True, limit=30, **filters))
                pool = [(d.dish_id, d.name, r.id, r.name, float(d.price))
                        for r in broad.restaurants for d in r.matching_dishes]
            subset = [
                row for row in pool
                if (d_tokens := set(re.findall(r"[a-z]+", row[1].casefold())))
                and len(d_tokens) >= 2
                and d_tokens.issubset(q_tokens)
            ]
            if subset:
                matches = subset
    return matches


async def edit_cart_turn(
    db: AsyncSession, user: User, conversation_id: str, turn: int, message: str,
    history: list[dict[str, Any]], limits: dict[str, Any],
) -> EditResult | None:
    request = parse_cart_request(message, has_history=bool(history))
    scope = conversation_scope(user, conversation_id)
    pending = await db.scalar(select(ChatConversation.cart_edit_question).where(*scope)) if turn > 1 else None
    continued = False

    async def finish_unresolved() -> EditResult:
        await db.execute(update(ChatConversation).where(*scope, ChatConversation.turns == turn)
                         .values(cart_edit_question={"turn": turn, "expired": True, "options": pending.get("options", [])}))
        await db.commit()
        return EditResult(reply=_CLARIFICATION_LIMIT_REPLY)

    if request is None and pending and pending["turn"] == turn - 1:
        answer = _name(message.rstrip(".!।"))
        if pending.get("expired"):
            if answer in _AMBIGUOUS_CHOICES or any(answer == _name(option) for option in pending.get("options", [])):
                return await finish_unresolved()
            return None
        if pending["field"] == "quantity":
            answer = str(_number(answer)) if re.fullmatch(_NUMBER, answer) else answer
        choice = next((option for option in pending["options"] if answer == _name(option)), None)
        if choice is not None:
            request = [Edit(**edit) for edit in pending["edits"]]
            edit = request[pending["index"]]
            if pending["field"] == "quantity":
                edit.action, edit.quantity = "set", int(choice)
            else:
                setattr(edit, pending["field"], choice)
            limits = {**pending["limits"], **limits}
            continued = True
        elif answer in _AMBIGUOUS_CHOICES:
            count = pending.get("clarification_count", 1)
            if count >= MAX_CART_CLARIFICATIONS:
                return await finish_unresolved()
            await db.execute(update(ChatConversation).where(*scope, ChatConversation.turns == turn)
                             .values(cart_edit_question={**pending, "turn": turn, "clarification_count": count + 1}))
            await db.commit()
            return EditResult(reply=f"Which option should I use? {', '.join(pending['options'])}.", clarification=True)
    if request is None:
        return None
    if request == "clarify":
        return EditResult(reply="What should I change? Please name the dish and the change for each item.", clarification=True)
    if request == "undo":
        cart, error = await apply_cart_edit(db, user, conversation_id, turn, limits=limits)
        return EditResult(cart=cart, reply=error or "I undid the last cart change.")

    before = await read_snapshot(db, user)
    if request == "view":
        items = ", ".join(f"{line.quantity} × {line.dish_name}" for line in before.cart.items)
        return EditResult(reply=f"Your cart has {items}. Total ₹{before.cart.total:.2f}." if items else "Your cart is empty.")
    if continued and before.revision != pending["revision"]:
        return EditResult(reply="The cart changed while I was waiting. What would you like to edit?", clarification=True)
    if not continued and len(before.cart.items) <= 1 and _EXACT_QUANTITY.fullmatch(message.strip()):
        return None
    if any(_UNNAMED_DISH.search(edit.replacement or edit.name) for edit in request):
        # Let descriptive requests (e.g. "swap paneer for something less spicy") go to the LLM + MCP tool loop.
        if any(len((edit.replacement or edit.name).split()) > 1 for edit in request if _UNNAMED_DISH.search(edit.replacement or edit.name)):
            return None
        return EditResult(reply="Which dish would you like? Please tell me its name.", clarification=True)
    if len(request) == 1 and request[0].action == "add" and not before.cart.items and not continued:
        return None

    async def ask(index: int, field: str, options: list[str], question: str) -> EditResult:
        count = pending.get("clarification_count", 1) if continued else 0
        if count >= MAX_CART_CLARIFICATIONS:
            return await finish_unresolved()
        if options and len(set(map(_name, options))) == len(options):
            await db.execute(update(ChatConversation).where(
                *scope, ChatConversation.turns == turn,
            ).values(cart_edit_question={
                "turn": turn, "revision": before.revision, "edits": [asdict(edit) for edit in request],
                "index": index, "field": field, "options": options, "limits": limits,
                "clarification_count": count + 1,
            }))
            await db.commit()
        return EditResult(reply=question, clarification=True)

    lines = {line.dish_id: line.dish_name for line in before.cart.items}
    quantities = before.quantities
    restaurant_id = before.cart.restaurant_id
    changes = []
    for index, edit in enumerate(request):
        target = _name(edit.name)
        if edit.action != "add" or _REFERENCE.fullmatch(target):
            active = {dish_id: name for dish_id, name in lines.items() if dish_id in quantities}
            if _REFERENCE.fullmatch(target):
                names = await _reference(db, user, conversation_id, turn, message, history, list(active.values()))
                candidates = [dish_id for dish_id, name in active.items() if name in names]
            else:
                candidates = [dish_id for dish_id, name in active.items() if _name(name) == target]
                candidates = candidates or [dish_id for dish_id, name in active.items()
                                            if re.search(rf"(?<!\w){re.escape(target)}(?!\w)", _name(name))]
            if len(candidates) != 1:
                options = [active[dish_id] for dish_id in candidates] or list(active.values())
                choices = f" Options: {', '.join(dict.fromkeys(options))}." if options else ""
                return await ask(index, "name", options, f"Which cart item should I edit?{choices}")
            dish_id = candidates[0]
            if edit.action == "add":
                edit.name = active[dish_id]
            else:
                current = quantities[dish_id]
                if edit.action == "half" and current % 2:
                    options = [str(current // 2), str(current // 2 + 1)]
                    return await ask(index, "quantity", options, f"{active[dish_id]} has {current} portions. "
                                     f"What quantity should I set? {' or '.join(options)}?")
                if edit.action == "remove" or (edit.action == "set" and edit.quantity == 0):
                    quantities.pop(dish_id)
                    changes.append(f"Removed {active[dish_id]}.")
                    continue
                if edit.action != "replace":
                    quantity = {
                        "double": current * 2, "half": current // 2, "set": edit.quantity,
                        "increase": current + edit.quantity, "decrease": current - edit.quantity,
                    }[edit.action]
                    if not 1 <= quantity <= 20:
                        return await ask(index, "quantity", [str(n) for n in range(1, 21)],
                                         f"How many portions of {active[dish_id]} should I keep? Choose 1 to 20.")
                    quantities[dish_id] = quantity
                    changes.append(f"{active[dish_id]} is now {quantity}.")
                    continue

        name = edit.replacement if edit.action == "replace" else edit.name
        price_hint: float | None = None
        if price_match := re.search(r"\s*\(?\s*(?:₹|rs\.?\s*)(\d+(?:\.\d{1,2})?)\s*\)?\s*$", name, re.I):
            price_hint = float(price_match[1])
            name = name[:price_match.start()].strip()
        candidates = await _catalog_matches(db, user, name, restaurant_id, limits)
        if price_hint is not None:
            priced = [dish for dish in candidates if abs(dish[4] - price_hint) < 0.5]
            candidates = priced or candidates
        candidates = [dish for dish in candidates if not edit.restaurant or _name(dish[3]) == _name(edit.restaurant)]
        exact = [dish for dish in candidates if _name(dish[1]) == _name(name)]
        candidates = exact or candidates
        if len(candidates) != 1:
            if candidates and len({_name(dish[1]) for dish in candidates}) == 1 and not restaurant_id and not edit.restaurant:
                restaurants = list(dict.fromkeys(dish[3] for dish in candidates))
                if len(restaurants) > 1:
                    return await ask(index, "restaurant", restaurants, f"Which restaurant for {name}? {', '.join(restaurants)}?")
            name_counts = {}
            for dish in candidates:
                name_counts[_name(dish[1])] = name_counts.get(_name(dish[1]), 0) + 1
            choices = []
            for dish in candidates:
                label = f"{dish[1]} (₹{dish[4]:.0f})" if name_counts[_name(dish[1])] > 1 else dish[1]
                if label not in choices:
                    choices.append(label)
            field = "replacement" if edit.action == "replace" else "name"
            return await ask(index, field, choices, f"Which dish should I use for {name}? "
                             + (f"Options: {', '.join(choices)}." if choices else "Please name an available dish."))
        new_id, new_name, restaurant_id, _, _ = candidates[0]
        if edit.action == "replace":
            quantity = quantities.pop(dish_id)
            changes.append(f"Replaced {lines[dish_id]} with {quantity} × {new_name}.")
        else:
            quantity = edit.quantity
            changes.append(f"Added {quantity} × {new_name}.")
        if not 1 <= quantities.get(new_id, 0) + quantity <= 20:
            return EditResult(reply=f"{new_name} would exceed the 20-portion limit. What quantity would you like?", clarification=True)
        quantities[new_id] = quantities.get(new_id, 0) + quantity
        lines[new_id] = new_name

    cart, error = await apply_cart_edit(
        db, user, conversation_id, turn, limits=limits, quantities=quantities, expected_revision=before.revision,
    )
    return EditResult(cart=cart, reply=error or " ".join(changes))
