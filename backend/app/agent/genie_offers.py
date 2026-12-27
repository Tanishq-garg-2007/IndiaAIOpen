"""Recover eligible cart changes and issue next-turn offers and checkout previews."""

from __future__ import annotations

import re
from typing import Any, AsyncIterator

from app.agent.conversation import save_checkout_offer
from app.agent.genie_catalog import _cart_tool_args
from app.agent.genie_turn import GenieTurn
from app.agent.request import _ADDRESS_RE
from app.commerce.chat_cart import save_legacy_undo
from app.guardrails.sanitizer import sanitize_text

_ADD_OFFER_RE = re.compile(
    r"(?:would you like|should i|shall i|want me to).*\badd\b"
    r"|(?:डाल|जोड़|रख|ऐड|\badd\b)\s*(?:कर\s*)?(?:दूँ|दूं|करूँ|करूं|दें)"
    r"|\b(?:daal|dal|add|rakh)\s+(?:kar\s+)?(?:du+n?|doo+n?|dun|karu+n?)\b",
    re.I,
)
_HINDI_SCRIPT_RE = re.compile(r"[\u0900-\u097f]")


async def finish_cart_actions(
    turn: GenieTurn, *, manual_preview: bool,
) -> AsyncIterator[dict[str, Any]]:
    if turn.candidate and not turn.pending_add and not turn.cart_changed and not any(
        row["tool"] == "add_to_cart" and row["arguments"].get("dish_id") == turn.candidate["dish_id"]
        for row in turn.tool_trace
    ):
        args = _cart_tool_args(
            {"dish_id": turn.candidate["dish_id"], "quantity": turn.single_request.quantity},
            turn.request_constraints,
        )
        yield {"event": "tool_start", "data": {"tool": "add_to_cart", "arguments": args}}
        result, entry = await turn.call_tool("add_to_cart", args)
        yield {"event": "tool_result", "data": entry}
        turn.cart_changed = result.get("ok", False)
        if turn.cart_changed:
            turn.live_cart_state = result

    if turn.before_tool_edits is not None and turn.tool_edit_count:
        await save_legacy_undo(turn.db, turn.user, turn.conv_id, turn.turn_number, turn.before_tool_edits,
                               turn.tool_edit_count, turn.tool_edit_quantities)

    if manual_preview or (turn.cart_changed and turn.latest_preview is None
                          and (turn.live_cart_state or {}).get("cart", {}).get("items")):
        args = dict(turn.request_constraints)
        if address_match := _ADDRESS_RE.search(turn.message):
            args["address"] = address_match[1].strip()
        yield {"event": "tool_start", "data": {"tool": "preview_order", "arguments": args}}
        result, entry = await turn.call_tool("preview_order", args)
        yield {"event": "tool_result", "data": entry}
        issued_id = result.get("confirmation_id")
        if result.get("ok") and issued_id and await save_checkout_offer(
            turn.db, turn.user.id, turn.conv_id, turn.turn_number, issued_id,
        ):
            turn.latest_preview = result
            yield {"event": "preview", "data": result}
            cart = result["cart"]
            notice = (
                f"Your cart total is ₹{cart['total']:.2f}, including delivery and tax. "
                f"Estimated delivery is {cart['eta_min']} minutes. Review the preview and reply yes to confirm."
            )
            if turn.recoverable_provider_error and not turn.candidate:
                notice = "I could only prepare the items shown in the preview. " + notice
            if cart.get("budget_warning"):
                notice += f" {cart['budget_warning']} Reply yes only if you approve going over your saved budget."
            if exclusions := turn.request_constraints.get("exclude_allergens"):
                notice += f" I applied your catalog exclusions for {', '.join(exclusions)}."
        else:
            notice = (result.get("error") or {}).get("message") or "Please request a fresh cart preview."
        turn.final_reply_parts.append(notice)
        yield {"event": "token", "data": {"text": notice}}
    elif turn.candidate and not turn.latest_preview and not turn.pending_add:
        notice = next(
            (entry["preview"] for entry in reversed(turn.tool_trace) if entry["error_code"]),
            "The selected item could not be added to your cart.",
        )
        turn.final_reply_parts.append(notice)
        yield {"event": "token", "data": {"text": notice}}

    suggestion = " ".join(turn.final_reply_parts)
    if not turn.pending_add and not turn.cart_changed and not turn.latest_preview and turn.suggested_dishes and _ADD_OFFER_RE.search(suggestion):
        # Bind assent to the catalog option identified in the reply.
        options = list(turn.suggested_dishes.values())
        named_restaurants = [
            option for option in options
            if option[1] and re.search(rf"(?<!\w){re.escape(option[1])}(?!\w)", suggestion, re.I)
        ]
        options = named_restaurants or options
        named_dishes = [
            option for option in options
            if option[0].get("name") and option[0]["name"].casefold() in suggestion.casefold()
        ]
        named_variants = [
            option for option in options
            if (variant := re.search(r"\(([^()]+)\)$", option[0].get("name") or ""))
            and re.search(rf"(?<!\w){re.escape(variant[1])}(?!\w)", suggestion, re.I)
        ]
        options = named_variants or named_dishes or options
        quoted_totals = {
            float(amount.replace(",", ""))
            for amount in re.findall(r"₹\s*(\d[\d,]*(?:\.\d{1,2})?)", suggestion)
        }
        priced_dishes = [option for option in options if option[0].get("estimated_total") in quoted_totals]
        suggested_dish, restaurant_name = (priced_dishes or options)[0]
        name = sanitize_text(suggested_dish.get("name", ""))[0] or "the first matching dish"
        restaurant_name = sanitize_text(restaurant_name)[0]
        quantity = suggested_dish.get("quantity", 1)
        item = f"{quantity} × {name}" if quantity > 1 else name
        total = suggested_dish.get("estimated_total")
        price = f" (₹{total:.2f})" if total is not None else ""
        if _HINDI_SCRIPT_RE.search(suggestion):
            source = f"{restaurant_name} से " if restaurant_name else ""
            notice = f"क्या मैं {source}{item}{price} कार्ट में डाल दूँ?"
        else:
            source = f" from {restaurant_name}" if restaurant_name else ""
            notice = f"Would you like me to add {item}{source}{price}?"
        turn.pending_add = (
            {"dish_id": suggested_dish["dish_id"], "quantity": quantity, **turn.request_constraints},
            notice, None,
        )
    if turn.pending_add and not turn.latest_preview:
        add_args, notice, original_cart_hash = turn.pending_add
        if await save_checkout_offer(turn.db, turn.user.id, turn.conv_id, turn.turn_number,
                                      add_args=add_args, cart_hash=original_cart_hash):
            turn.asked_clarification = False
            turn.final_reply_parts[:] = [notice]
            yield {"event": "token", "data": {"text": notice}}
