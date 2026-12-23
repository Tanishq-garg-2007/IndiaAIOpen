"""Execute explicit, deterministic cart and order actions in Genie."""

from __future__ import annotations

import re
from typing import Any, AsyncIterator

from sqlalchemy import select

from app.agent.cart_edits import EditResult
from app.agent.conversation import save_checkout_offer
from app.agent.genie_catalog import _apply_discovery_limits, _cart_tool_args
from app.agent.genie_turn import GenieTurn
from app.agent.request import _HINGLISH_QUANTITIES, _QUANTITIES
from app.db.models import Order
from app.guardrails.sanitizer import sanitize_text
from app.schemas.contracts import OrderStatus


async def run_actions(
    turn: GenieTurn,
    *,
    resolved_edit: EditResult | None,
    offer: dict[str, Any],
    confirmation_id: str | None,
    named_swap: re.Match[str] | None,
    remove_match: re.Match[str] | None,
    clear_requested: bool,
    order_action: re.Match[str] | None,
    exact_edit: re.Match[str] | None,
    usual_request: bool,
) -> AsyncIterator[dict[str, Any]]:
    if resolved_edit:
        turn.asked_clarification = resolved_edit.clarification
        turn.final_reply_parts.append(resolved_edit.reply)
        if resolved_edit.cart is not None:
            turn.live_cart_state = {"cart": resolved_edit.cart.model_dump(mode="json")}
            turn.cart_changed = True
            if not resolved_edit.cart.items:
                turn.final_reply_parts.append("Your cart is empty. Total ₹0.00.")
        yield {"event": "token", "data": {"text": " ".join(turn.final_reply_parts)}}

    if turn.handle_confirmation:
        turn.active_confirmation_id = offer.get("confirmation_id")
        if offer.get("add_args") and not confirmation_id:
            valid_cart = True
            if expected_hash := offer.get("cart_hash"):
                turn.live_cart_state, entry = await turn.call_tool("view_cart", {})
                yield {"event": "tool_result", "data": entry}
                valid_cart = (turn.live_cart_state.get("cart") or {}).get("cart_hash") == expected_hash
            if valid_cart:
                args = {**offer["add_args"], **turn.request_constraints}
                yield {"event": "tool_start", "data": {"tool": "add_to_cart", "arguments": args}}
                result, entry = await turn.call_tool("add_to_cart", args)
                yield {"event": "tool_result", "data": entry}
                turn.cart_changed = bool(result.get("ok"))
                if turn.cart_changed:
                    turn.live_cart_state = result
                reply = "I added the offered item." if turn.cart_changed else entry["preview"]
            else:
                reply = "The cart changed. Please review it before switching restaurants."
        elif not turn.active_confirmation_id or (confirmation_id and confirmation_id != turn.active_confirmation_id):
            reply = "There’s no pending offer in this chat. Tell me what to add or ask for a fresh preview."
        else:
            place_args = {
                "confirmation_id": turn.active_confirmation_id,
                "high_value_confirmed": bool(offer.get("reconfirm")),
            }
            if challenge_id := offer.get("reconfirmation_challenge"):
                place_args["reconfirmation_id"] = challenge_id
            yield {"event": "tool_start", "data": {"tool": "place_order", "arguments": place_args}}
            result, entry = await turn.call_tool("place_order", place_args)
            yield {"event": "tool_result", "data": entry}
            if result.get("ok") and result.get("order"):
                turn.latest_order = result["order"]
                turn.live_cart_state = None
                yield {"event": "order", "data": turn.latest_order}
                reply = (
                    f"Order confirmed from {turn.latest_order['restaurant_name']}. "
                    f"Total ₹{turn.latest_order['total']:.2f}, ETA {turn.latest_order['eta_min']} min."
                )
            elif entry["error_code"] == "HIGH_VALUE_RECONFIRM_REQUIRED":
                challenge = (result.get("error") or {}).get("details") or {}
                if challenge.get("reconfirmation_requested") and await save_checkout_offer(
                    turn.db, turn.user.id, turn.conv_id, turn.turn_number, turn.active_confirmation_id, reconfirm=True,
                    reconfirmation_challenge=challenge.get("reconfirmation_id"),
                ):
                    turn.reconfirmation_id = turn.active_confirmation_id
                    reply = "This order exceeds the high-value threshold. Reply yes again to confirm the total."
                    yield {"event": "reconfirmation", "data": {"confirmation_id": turn.reconfirmation_id}}
                else:
                    reply = "Please review a new cart preview in this chat before confirming your order."
            else:
                reply = (result.get("error") or {}).get("message") or "The order could not be placed."
        turn.final_reply_parts.append(reply)
        yield {"event": "token", "data": {"text": reply}}

    if named_swap:
        old_name, new_name = (name.strip() for name in named_swap.groups())
        yield {"event": "tool_start", "data": {"tool": "view_cart", "arguments": {}}}
        turn.live_cart_state, entry = await turn.call_tool("view_cart", {})
        yield {"event": "tool_result", "data": entry}
        items = (turn.live_cart_state.get("cart") or {}).get("items", [])
        matches = [item for item in items if item["dish_name"].casefold() == old_name.casefold()]
        if len(matches) != 1:
            turn.final_reply_parts.append(f"I couldn’t identify one cart item called {old_name}. Which item should I replace?")
            turn.asked_clarification = True
        else:
            old_item = matches[0]
            args = _apply_discovery_limits({
                "restaurant_id": old_item["restaurant_id"], "query": new_name, "limit": 50,
            }, turn.request_constraints, search=False, quantity=old_item["quantity"])
            yield {"event": "tool_start", "data": {"tool": "get_menu", "arguments": args}}
            menu, entry = await turn.call_tool("get_menu", args)
            yield {"event": "tool_result", "data": entry}
            replacements = [
                dish for dish in menu.get("dishes", [])
                if dish.get("in_stock") and dish["name"].casefold() == new_name.casefold()
            ]
            if len(replacements) != 1:
                turn.final_reply_parts.append(f"I couldn’t find one available match for {new_name} at {old_item['restaurant_name']}.")
            elif replacements[0]["id"] == old_item["dish_id"]:
                turn.final_reply_parts.append(f"{old_item['dish_name']} is already in your cart.")
            else:
                args = _cart_tool_args({
                    "dish_id": replacements[0]["id"], "replace_dish_id": old_item["dish_id"],
                }, turn.request_constraints)
                yield {"event": "tool_start", "data": {"tool": "add_to_cart", "arguments": args}}
                result, entry = await turn.call_tool("add_to_cart", args)
                yield {"event": "tool_result", "data": entry}
                turn.cart_changed = bool(result.get("ok"))
                if turn.cart_changed:
                    turn.live_cart_state = result
                else:
                    turn.final_reply_parts.append(entry["preview"])

    if not resolved_edit and (remove_match or clear_requested):
        yield {"event": "tool_start", "data": {"tool": "view_cart", "arguments": {}}}
        turn.live_cart_state, entry = await turn.call_tool("view_cart", {})
        yield {"event": "tool_result", "data": entry}
        items = (turn.live_cart_state.get("cart") or {}).get("items", [])
        selected = items
        if remove_match and not clear_requested:
            name = remove_match[1].casefold().strip()
            selected = [item for item in items if name in item["dish_name"].casefold()]
            if len(selected) > 1:
                selected = [item for item in selected if item["dish_name"].casefold() == name]
            if len(selected) != 1:
                selected = []
                turn.final_reply_parts.append("Which cart item should I remove? Please use its full name.")
        for line in selected:
            args = {"dish_id": line["dish_id"], "quantity": 0, "set_exact_quantity": True}
            yield {"event": "tool_start", "data": {"tool": "add_to_cart", "arguments": args}}
            result, entry = await turn.call_tool("add_to_cart", args)
            yield {"event": "tool_result", "data": entry}
            if result.get("ok"):
                turn.cart_changed = True
                turn.live_cart_state = result
            else:
                turn.final_reply_parts.append(entry["preview"])
        if not (turn.live_cart_state.get("cart") or {}).get("items"):
            turn.final_reply_parts.append("Your cart is empty.")

    if order_action:
        action, order_id = order_action.groups()
        if not order_id:
            active = list((await turn.db.scalars(select(Order.id).where(
                Order.user_id == turn.user.id,
                Order.status.not_in([OrderStatus.DELIVERED.value, OrderStatus.CANCELLED.value]),
            ).order_by(Order.created_at.desc()).limit(5))).all())
            if len(active) > 1:
                turn.final_reply_parts.append("Which order? Choose an ID: " + ", ".join(active))
            elif active:
                order_id = active[0]
            elif action.lower() == "track":
                order_id = await turn.db.scalar(select(Order.id).where(
                    Order.user_id == turn.user.id,
                ).order_by(Order.created_at.desc()).limit(1))
        if order_id:
            tool = f"{action.lower()}_order"
            args = {"order_id": order_id}
            yield {"event": "tool_start", "data": {"tool": tool, "arguments": args}}
            result, entry = await turn.call_tool(tool, args)
            yield {"event": "tool_result", "data": entry}
            if result.get("ok") and result.get("order"):
                record = result["order"]
                turn.final_reply_parts.append(f"Order {record['id']} is {record['status'].lower().replace('_', ' ')}.")
            else:
                turn.final_reply_parts.append((result.get("error") or {}).get("message") or entry["preview"])
        elif not turn.final_reply_parts:
            turn.final_reply_parts.append("I couldn’t find an order for that request.")

    if exact_edit and not resolved_edit:
        yield {"event": "tool_start", "data": {"tool": "view_cart", "arguments": {}}}
        turn.live_cart_state, entry = await turn.call_tool("view_cart", {})
        yield {"event": "tool_result", "data": entry}
        items = (turn.live_cart_state.get("cart") or {}).get("items", [])
        quantity_text = next(value for value in exact_edit.groups() if value is not None).lower()
        quantity = int(quantity_text) if quantity_text.isdecimal() else (
            _QUANTITIES.get(quantity_text) or _HINGLISH_QUANTITIES[quantity_text]
        )
        if len(items) != 1 or not 1 <= quantity <= 20:
            notice = "Which dish should I change, and what quantity from 1 to 20 would you like?"
            turn.asked_clarification = True
            turn.final_reply_parts.append(notice)
        else:
            args = _cart_tool_args({
                "dish_id": items[0]["dish_id"], "quantity": quantity, "set_exact_quantity": True,
            }, turn.request_constraints)
            yield {"event": "tool_start", "data": {"tool": "add_to_cart", "arguments": args}}
            result, entry = await turn.call_tool("add_to_cart", args)
            yield {"event": "tool_result", "data": entry}
            turn.cart_changed = bool(result.get("ok"))
            if turn.cart_changed:
                turn.live_cart_state = result
            else:
                turn.final_reply_parts.append(entry["preview"])

    if usual_request:
        recent = await turn.db.scalar(select(Order).where(
            Order.user_id == turn.user.id, Order.status == OrderStatus.DELIVERED.value,
        ).order_by(Order.created_at.desc()).limit(1))
        if recent and recent.items:
            line = recent.items[0]
            name = sanitize_text(line.get("dish_name", ""))[0] or "this item"
            turn.pending_add = ({"dish_id": line["dish_id"], "quantity": line["quantity"], **turn.request_constraints},
                           f"Would you like me to add {line['quantity']} × {name} from your last delivered order?", None)
        else:
            turn.final_reply_parts.append("I don’t have a delivered order to repeat yet. What would you like to try?")
