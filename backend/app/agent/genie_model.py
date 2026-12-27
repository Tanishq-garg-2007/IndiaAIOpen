"""Run the streaming model loop and enforce tool authorization."""

from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator

from app.agent.conversation import save_checkout_offer
from app.agent.genie_catalog import (
    _RELAXABLE_FILTERS,
    _apply_discovery_limits,
    _cart_tool_args,
    _choose_dish,
    offer_alternatives,
)
from app.agent.genie_prompt import _format_live_state
from app.agent.genie_tools import MAX_RESTAURANTS_CONTEXT, _truncate_tool_result
from app.agent.genie_turn import GenieTurn
from app.agent.llm_router import (
    LLMRouter,
    ProviderUnavailable,
    estimate_gemini_paid_cost,
)
from app.agent.request import (
    _ADDRESS_RE,
    _CANCEL_REQUEST_RE,
    NO_MATCH_PREFIX,
    SingleDishRequest,
)
from app.guardrails.sanitizer import sanitize_text

MAX_TOOL_ITERATIONS = 6

_MUTATION_CLAIM_RE = re.compile(
    r"(?:^\s*(?:added|replaced|removed|deleted|updated)\s+(?:\d+\s+|the\s+|your\s+)?[a-z]"
    r"|\b(?:i(?:'ve| have)\s+)?(?:added|replaced|removed|deleted|updated)\b[^.!\n]{0,80}\b(?:to|in|from)\s+(?:your|the)\s+cart\b"
    r"|\byour cart\s*:\s*[-•*]?\s*\d+)",
    re.I | re.M,
)
_PREVIEW_CLAIM_RE = re.compile(
    r"\b(?:prepared|created|generated|issued)\b[^.!\n]{0,70}\bpreview\b"
    r"|\b(?:your|the|order|checkout|cart)\s+preview\s+(?:is|has been)\s+(?:ready|prepared|created|generated)\b"
    r"|\bhere(?:['’]s| is)\s+(?:your|the)\s+(?:(?:checkout|order|cart)\s+)?preview\b"
    r"|\breview\s+(?:your|the)\s+preview\b[^.!\n]{0,80}\bconfirm\b"
    r"|\breply\s+yes\s+to\s+confirm\b|प्रीव्यू\s+(?:तैयार|बना)\s*",
    re.I,
)
_CANCEL_CLAIM_RE = re.compile(
    r"\b(?:order\s+(?:is\s+|has been\s+|was\s+)?(?:now\s+|successfully\s+)?cancel(?:l)?ed|"
    r"i(?:['’]ve| have)\s+(?:successfully\s+)?cancel(?:l)?ed\b[^.!\n]{0,40}\border\b|"
    r"cancel(?:l)?ed\s+(?:your|the)\s+order)\b|ऑर्डर\s+(?:रद्द|कैंसल)\s+(?:हो गया|कर दिया)", re.I,
)
_PLACEMENT_CLAIM_RE = re.compile(
    r"\b(?:order\s+(?:is\s+|has been\s+|was\s+)?(?:placed|confirmed)|"
    r"i(?:['’]ve| have)\s+(?:successfully\s+)?(?:placed|confirmed)\b[^.!\n]{0,40}\border\b)\b", re.I,
)
_CLARIFY_RE = re.compile(
    r"\b(?:what|which|where|how many|how much|could you (?:tell|choose|specify)|"
    r"can you (?:tell|choose|specify)|do you (?:prefer|mean|want)|would you (?:prefer|rather|like)|are you looking for|"
    r"please (?:tell|specify|choose)|kya|kaunsa|kaunsi|kitna|kitne|batao)\b|"
    r"(?:क्या|कौन|कितन|बताइए|बताओ|चुनिए)", re.I,
)


def _ground_checkout_text(text: str, turn: GenieTurn, *, known_order_status: str | None) -> str:
    """Never publish transactional claims without a successful, matching tool result."""
    if _CANCEL_CLAIM_RE.search(text) and known_order_status != "CANCELLED":
        return "I haven't cancelled an order on this turn. Your cart has not been submitted by this request."
    if _PLACEMENT_CLAIM_RE.search(text) and not turn.latest_order and known_order_status != "PLACED":
        return "I haven't placed an order on this turn. Review a fresh checkout preview before confirming."
    if _PREVIEW_CLAIM_RE.search(text) and not (turn.latest_preview and turn.latest_preview.get("confirmation_id")):
        if turn.cart_changed:
            return "Your cart was updated. I'll check the new checkout total."
        return "I haven't issued a checkout preview on this turn. Ask me to preview your cart before confirming."
    return text


def _grounded_cart_correction(live_cart_state: dict[str, Any] | None) -> str:
    cart = (live_cart_state or {}).get("cart") if isinstance(live_cart_state, dict) else None
    items = cart.get("items") if isinstance(cart, dict) and isinstance(cart.get("items"), list) else []
    if not items:
        return "I haven't made any change to your cart yet — your cart is currently empty (₹0.00). Tell me which item you'd like me to search and add."
    summary = ", ".join(
        f"{line.get('quantity', 1)} × {line.get('dish_name', 'item')}"
        for line in items[:6]
        if isinstance(line, dict)
    )
    total = float(cart.get("total", 0.0) or 0.0)
    return (
        f"I haven't changed your cart on this turn. Your actual cart currently has {summary} "
        f"(total ₹{total:.2f}). Tell me what you'd like me to update."
    )


async def run_model_loop(
    turn: GenieTurn, llm: LLMRouter, preferred_provider: str | None,
) -> AsyncIterator[dict[str, Any]]:
    last_step_tool_indices: set[int] = set()
    step_count = 1 if turn.candidate else MAX_TOOL_ITERATIONS
    no_catalog_match = False
    model_parts: list[str] = []
    known_order_status: str | None = None
    for step_idx in range(step_count):
        # Strip bulky tool JSON payloads from turns older than the previous step to stay under Groq's 7k ITPM cap.
        for old_i, msg in enumerate(turn.messages):
            if msg.get("role") == "tool" and old_i not in last_step_tool_indices:
                raw = str(msg.get("content", ""))
                if len(raw) > 120:
                    turn.messages[old_i] = {**msg, "content": '{"compacted":"used_in_previous_step"}'}

        state_line = _format_live_state(turn.user, turn.live_cart_state, turn.active_confirmation_id)
        call_messages = [*turn.messages, {"role": "system", "content": state_line}]

        async def _buffer_token(_chunk: str) -> None:
            # Provider streaming is retained for telemetry, but text is published only after grounding.
            pass

        step_tools = turn.openai_tools or None
        if step_idx == MAX_TOOL_ITERATIONS - 1 and turn.tool_trace:
            step_tools = None
        turn.llm_calls += 1
        try:
            result_llm = await llm.complete(
                call_messages,
                tools=step_tools,
                preferred_provider=preferred_provider,
                on_token=None if turn.candidate else _buffer_token,
            )
        except ProviderUnavailable as exc:
            turn.provider_attempts.extend(exc.attempts)
            if turn.explicit_confirm and not turn.handle_confirmation:
                turn.final_reply_parts.append("There’s no active offer. Tell me what you’d like to search for or preview.")
                break
            if not (turn.candidate or turn.cart_changed) and turn.suggested_dishes:
                options = []
                for dish, restaurant in list(turn.suggested_dishes.values())[:5]:
                    name = sanitize_text(dish.get("name") or "")[0]
                    source = sanitize_text(restaurant)[0]
                    if name:
                        price = dish.get("estimated_total")
                        cost = f" (estimated total ₹{price:.2f})" if isinstance(price, (int, float)) else ""
                        options.append(f"{name}{' from ' + source if source else ''}{cost}")
                if options:
                    model_parts[:] = ["I found these catalog options before the model became unavailable: "
                                      + "; ".join(options) + ". I haven't added or ordered anything."]
                    turn.recoverable_provider_error = True
                    break
            if not (turn.candidate or turn.cart_changed):
                raise
            turn.recoverable_provider_error = True
            break

        # Accumulate telemetry (preserve first call TTFT if set).
        turn.telemetry.provider = result_llm.provider
        turn.provider_attempts.extend(result_llm.attempts)
        turn.telemetry.model_id = result_llm.model_id
        turn.telemetry.fallback_used = turn.telemetry.fallback_used or result_llm.fallback_used
        turn.llm_usage.append({
            "provider": result_llm.provider,
            "model_id": result_llm.model_id,
            "paid_gemini_estimate_usd": estimate_gemini_paid_cost(
                result_llm.model_id, result_llm.prompt_tokens, result_llm.completion_tokens,
            ),
        })
        turn.telemetry.prompt_tokens += result_llm.prompt_tokens
        turn.telemetry.completion_tokens += result_llm.completion_tokens
        turn.telemetry.estimated_cost_usd = round(
            turn.telemetry.estimated_cost_usd + result_llm.estimated_cost_usd, 6
        )
        turn.telemetry.estimated_cost_inr = round(
            turn.telemetry.estimated_cost_inr + result_llm.estimated_cost_inr, 4
        )
        if turn.telemetry.llm_ttft_ms == 0.0:
            turn.telemetry.llm_ttft_ms = result_llm.llm_ttft_ms

        if result_llm.content and not turn.candidate:
            model_parts.append(result_llm.content)

        if not result_llm.tool_calls:
            break

        # Append assistant tool-call message.
        turn.messages.append({
            "role": "assistant",
            "content": result_llm.content or None,
            "_tool_origin": {"provider": result_llm.provider, "model": result_llm.model_id},
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": tc.arguments},
                    **({"extra_content": tc.extra_content} if getattr(tc, "extra_content", None) else {}),
                }
                for tc in result_llm.tool_calls
            ],
        })

        # Execute each requested tool strictly via /mcp with confirmation gate.
        valid_tool_names = {
            t["function"]["name"]
            for t in (turn.openai_tools or [])
            if isinstance(t, dict) and isinstance(t.get("function"), dict) and t["function"].get("name")
        }
        last_step_tool_indices = set()
        for tc in result_llm.tool_calls:
            try:
                parsed_args = json.loads(tc.arguments) if tc.arguments else {}
                if not isinstance(parsed_args, dict):
                    parsed_args = {}
            except json.JSONDecodeError:
                parsed_args = {}

            exec_name = tc.name
            exec_args = parsed_args
            intercepted_note: str | None = None
            if turn.candidate and (
                turn.cart_changed or exec_name != "add_to_cart" or exec_args.get("dish_id") not in turn.candidate_ids
            ):
                continue
            if turn.candidate:
                exec_args = {"dish_id": exec_args["dish_id"], "quantity": turn.single_request.quantity}

            if exec_name == "place_order" and turn.explicit_confirm:
                last_step_tool_indices.add(len(turn.messages))
                turn.messages.append({
                    "role": "tool", "tool_call_id": tc.id,
                    "content": '{"ok":false,"error":"There is no active checkout offer for this turn."}',
                })
                continue
            if exec_name == "place_order":
                exec_name = "preview_order"
                exec_args = {}
                intercepted_note = "Show the preview and wait for explicit confirmation on the next turn."

            if valid_tool_names and exec_name not in valid_tool_names and exec_name != "preview_order":
                allowed = ", ".join(sorted(valid_tool_names))
                turn.tool_trace.append({
                    "tool": exec_name, "arguments": exec_args, "latency_ms": 0.0,
                    "error_code": "INVALID_TOOL", "preview": f"Unknown tool name; valid tools: {allowed}",
                })
                last_step_tool_indices.add(len(turn.messages))
                turn.messages.append({
                    "role": "tool", "tool_call_id": tc.id,
                    "content": json.dumps({
                        "ok": False,
                        "error": f"Unknown tool '{exec_name}'. Call one valid tool at a time: {allowed}",
                    }),
                })
                continue

            if exec_name in ("add_to_cart", "preview_order"):
                exec_args = _cart_tool_args(exec_args, turn.request_constraints)
                if exec_name == "add_to_cart":
                    exec_args.pop("replace_existing", None)
            elif exec_name in ("search_restaurants", "get_menu"):
                exec_args = _apply_discovery_limits(
                    exec_args, turn.request_constraints, search=exec_name == "search_restaurants",
                )
            elif exec_name == "cancel_order" and not _CANCEL_REQUEST_RE.search(turn.message):
                turn.messages.append({
                    "role": "tool", "tool_call_id": tc.id,
                    "content": '{"ok":false,"error":"The user has not requested cancellation."}',
                })
                continue
            if exec_name == "preview_order":
                exec_args.pop("address", None)
                if address_match := _ADDRESS_RE.search(turn.message):
                    exec_args["address"] = address_match[1].strip()

            yield {"event": "tool_start", "data": {"tool": exec_name, "arguments": exec_args}}
            tool_payload, trace_entry = await turn.call_tool(exec_name, exec_args, tc.name if intercepted_note else None)
            yield {"event": "tool_result", "data": trace_entry}
            if exec_name in ("track_order", "cancel_order") and tool_payload.get("ok"):
                known_order_status = (tool_payload.get("order") or {}).get("status")
            if exec_name == "search_restaurants":
                for restaurant in tool_payload.get("restaurants", [])[:MAX_RESTAURANTS_CONTEXT]:
                    if restaurant.get("is_open"):
                        for dish in restaurant.get("matching_dishes", [])[:3]:
                            if dish.get("dish_id"):
                                turn.suggested_dishes[dish["dish_id"]] = (dish, restaurant.get("name") or "")
            if (
                exec_name == "add_to_cart"
                and not tool_payload.get("ok")
                and trace_entry.get("error_code") in {
                    "BUDGET_WARNING", "ETA_LIMIT_EXCEEDED", "QUANTITY_LIMIT",
                    "ALLERGEN_BLOCK", "DIET_BLOCK", "CLOSED_RESTAURANT",
                }
                and any(
                    prev is not trace_entry
                    and prev.get("tool") == "add_to_cart"
                    and prev.get("error_code") == trace_entry.get("error_code")
                    and prev.get("arguments") == exec_args
                    for prev in turn.tool_trace
                )
            ):
                err_msg = (tool_payload.get("error") or {}).get("message") or trace_entry["preview"]
                turn.final_reply_parts[:] = [err_msg]
                yield {"event": "token", "data": {"text": err_msg}}
                no_catalog_match = True
                break

            if exec_name == "add_to_cart" and trace_entry["error_code"] == "CART_MISMATCH":
                details = (tool_payload.get("error") or {}).get("details") or {}
                if details.get("new_restaurant_id"):
                    current, entry = await turn.call_tool("view_cart", {})
                    yield {"event": "tool_result", "data": entry}
                    if cart_hash := (current.get("cart") or {}).get("cart_hash"):
                        turn.pending_add = (
                            {**exec_args, "replace_existing": True},
                            "That item is from another restaurant. Should I replace your current cart with it?",
                            cart_hash,
                        )
                        break

            if (
                exec_name == "search_restaurants"
                and not turn.cart_changed
                and exec_args.get("include_matching_dishes", True)
                and any(key in exec_args for key, _ in _RELAXABLE_FILTERS)
                and isinstance(tool_payload.get("restaurants"), list)
                and not _choose_dish(tool_payload, SingleDishRequest({}, 1))
            ):
                turn.final_reply_parts.clear()
                async for event in offer_alternatives(turn, exec_args):
                    yield event
                no_catalog_match = True
                break

            if (
                not turn.cart_changed
                and not turn.candidate
                and (
                    (exec_name in ("get_menu", "add_to_cart") and trace_entry["error_code"] == "NOT_FOUND")
                    or (
                        exec_name == "get_menu"
                        and exec_args.get("query")
                        and isinstance(tool_payload.get("dishes"), list)
                        and not any(dish.get("in_stock") for dish in tool_payload["dishes"])
                    )
                )
            ):
                notice = (
                    f"{NO_MATCH_PREFIX} for that item. "
                    "Could you choose a different dish or restaurant?"
                )
                turn.final_reply_parts[:] = [notice]
                yield {"event": "token", "data": {"text": notice}}
                no_catalog_match = True
                break

            if exec_name in ("add_to_cart", "view_cart", "preview_order") and isinstance(tool_payload.get("cart"), dict):
                turn.live_cart_state = tool_payload

            if exec_name == "add_to_cart" and tool_payload.get("ok"):
                turn.cart_changed = True
                turn.latest_preview = None
                turn.active_confirmation_id = None
            elif exec_name == "preview_order" and tool_payload.get("ok"):
                issued_id = tool_payload.get("confirmation_id")
                if issued_id and await save_checkout_offer(turn.db, turn.user.id, turn.conv_id, turn.turn_number, issued_id):
                    turn.latest_preview = tool_payload
                    turn.active_confirmation_id = issued_id
                    yield {"event": "preview", "data": tool_payload}

            llm_payload = _truncate_tool_result(exec_name, tool_payload)
            if intercepted_note:
                llm_payload = {"_gate_note": intercepted_note, "preview": llm_payload}

            last_step_tool_indices.add(len(turn.messages))
            turn.messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": json.dumps(llm_payload, default=str, separators=(",", ":")),
            })

        if turn.pending_add or no_catalog_match or turn.latest_preview or (turn.cart_changed and not re.search(r"\b(?:and|also|aur|then)\b|और|,", turn.message, re.I)):
            break

    # Only publish model prose once it has survived the tool-state checks. Failed provider
    # streams and intermediate claims must never appear as successful actions in SSE or JSON.
    if not no_catalog_match and not turn.pending_add and model_parts:
        joined = "\n".join(model_parts)
        if not turn.cart_changed and not turn.latest_preview and not turn.latest_order and _MUTATION_CLAIM_RE.search(joined):
            joined = _grounded_cart_correction(turn.live_cart_state)
        joined = _ground_checkout_text(joined, turn, known_order_status=known_order_status)
        turn.final_reply_parts.append(joined)
        if not (turn.cart_changed or turn.latest_preview or turn.latest_order) and _CLARIFY_RE.search(joined):
            if "?" in joined or re.search(r"\bplease (?:tell|specify|choose)\b", joined, re.I):
                turn.asked_clarification = True
        yield {"event": "token", "data": {"text": joined}}
