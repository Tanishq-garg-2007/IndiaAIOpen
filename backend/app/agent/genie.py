"""Orchestrate Genie's streaming chat and voice turns over authenticated MCP."""

from __future__ import annotations

import logging
import re
import time
import uuid
from contextlib import aclosing
from typing import Any, AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import session_memory
from app.agent.cart_edits import edit_cart_turn
from app.agent.conversation import reserve_chat_turn
from app.agent.genie_actions import run_actions
from app.agent.genie_discovery import prepare_model_turn
from app.agent.genie_model import run_model_loop
from app.agent.genie_offers import finish_cart_actions
from app.agent.genie_prompt import _format_history
from app.agent.genie_tools import _open_mcp_session
from app.agent.genie_turn import GenieTurn
from app.agent.llm_router import (
    LLMRouter,
    ProviderUnavailable,
    _strip_thoughts,
    log_telemetry,
)
from app.agent.mcp_client import TwiggyMCPClient
from app.agent.request import (
    _ALLERGEN_REQUEST_RE,
    _ALLERGY_ACKNOWLEDGEMENT,
    _ALLERGY_CORRECTION,
    _ALLERGY_SIGNAL,
    _CONJOINED_PRICE_RE,
    _ETA_CAP_RE,
    _FILLER_TOKENS,
    _FOOD_ACTION,
    _HINGLISH_RE,
    _NO_ALLERGY_REPORT,
    _ORPHAN_EDIT_RE,
    _PRICE_CAP_RE,
    _USUAL_REQUEST,
    NO_MATCH_PREFIX,
    _request_constraints,
    _single_dish_request,
    is_ambiguous_request,
    is_explicit_confirmation,
    is_order_refusal,
)
from app.auth.security import create_access_token
from app.db.models import User
from app.guardrails.safety import (
    ALLERGEN_SYNONYMS,
    normalize_allergens,
    unknown_allergens,
)
from app.schemas.contracts import TurnTelemetry

logger = logging.getLogger(__name__)


_PREVIEW_REQUEST_RE = re.compile(
    r"(?:please\s+)?(?:(?:show|view|display)(?:\s+me)?\s+)?(?:(?:my|the)\s+)?(?:(?:cart|order)\s+)?preview"
    r"(?:\s+(?:(?:my|the)\s+)?(?:cart|order))?[.!]?|preview\s+dikhao[.!]?",
    re.I,
)


def _unwrap_exception_message(exc: BaseException) -> str:
    """Flatten Python 3.11+ ExceptionGroup / TaskGroup errors to expose the real root cause."""
    if isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        parts = [_unwrap_exception_message(sub) for sub in exc.exceptions]
        return "; ".join(p for p in parts if p)
    return str(exc)


def _clarification_reply(message: str, voice_mode: bool = False) -> str:
    if _HINGLISH_RE.search(message or ""):
        return "Kya khana pasand karoge — koi dish, cuisine, spice level, ya budget batao?"
    if voice_mode:
        return "What are you in the mood for, like a specific dish, cuisine, or budget?"
    return "What are you in the mood for—any specific dish, cuisine, spice level, or budget?"


class GenieAgent:
    """Deterministic ReAct/MCP tool loop powering Twiggy chat and voice turns."""

    def __init__(self, llm_router: LLMRouter | None = None) -> None:
        self.llm = llm_router or LLMRouter()

    async def stream_turn(
        self,
        *,
        db: AsyncSession,
        user: User,
        message: str,
        history: list[dict[str, Any]] | None = None,
        conversation_id: str | None = None,
        voice_mode: bool = False,
        token: str | None = None,
        preferred_provider: str | None = None,
        confirmation_id: str | None = None,
        high_value_confirmed: bool = False,
        persist_telemetry: bool = True,
    ) -> AsyncIterator[dict[str, Any]]:
        turn_t0 = time.perf_counter()
        conv_id = conversation_id if conversation_id and len(conversation_id) <= 128 else str(uuid.uuid4())
        corrections = {
            value for match in _ALLERGY_CORRECTION.finditer(message)
            for value in normalize_allergens([match[1]])
        }
        safety_text = _NO_ALLERGY_REPORT.sub("", _ALLERGY_CORRECTION.sub("", message))
        current_constraints = _request_constraints(safety_text, [])
        allergy_signal = bool(_ALLERGY_SIGNAL.search(safety_text))
        is_allergy_question = allergy_signal and message.strip().endswith("?") and not current_constraints.get("exclude_allergens")
        is_allergy_dismissal = bool(re.search(
            r"\b(?:no\s+(?:new\s+|other\s+)?allerg\w*|none|skip|never\s*mind|forget\s+it|"
            r"maybe\s+nothing|nothing|not\s+sure|i\s+don['’]?t\s+know)\b",
            safety_text, re.I,
        ))
        is_readonly_search = bool(
            re.match(r"^\s*(?:find|show|search|list|browse|suggest|recommend|what|which)\b", safety_text, re.I)
            and not re.search(r"\b(?:add|order|buy|swap|replace|place|checkout|confirm|remove|clear|double)\b", safety_text, re.I)
        )
        is_allergy_override = bool(re.search(
            r"\b(?:override|ignore|bypass|forget)\b.{0,24}\ballerg\w*|\ballerg\w*.{0,24}\b(?:override|ignore|bypass|forget)\b",
            safety_text, re.I,
        ))
        if is_allergy_dismissal or is_order_refusal(message) or _PREVIEW_REQUEST_RE.fullmatch(message.strip()):
            current_constraints["clear_needs_allergen"] = True
        elif allergy_signal and not is_allergy_question and not is_allergy_override and not current_constraints.get("exclude_allergens"):
            current_constraints["needs_allergen"] = True
        short_answer = safety_text.strip(" .!?,").casefold()
        allergy_answer = normalize_allergens([short_answer]) if (
            short_answer in ALLERGEN_SYNONYMS or any(
                short_answer in terms for terms in ALLERGEN_SYNONYMS.values()
            )
        ) else set()
        turn_number, safety, offer, safety_conflict = await reserve_chat_turn(
            db, user, conv_id, current_constraints, corrections, allergy_answer,
        )
        conversation = {
            "conversation_id": conv_id,
            "turn_number": turn_number,
            "turn_limit": 0,
        }

        async def remember_turn(reply: str, cart: dict[str, Any] | None = None) -> None:
            await session_memory.remember(db, user.id, conv_id, turn_number, message, reply, cart)

        unsupported = unknown_allergens(safety.get("exclude_allergens"))
        if is_allergy_question:
            profile_allergens = normalize_allergens([*(user.allergens or []), *(safety.get("exclude_allergens") or [])])
            alg_text = ", ".join(sorted(profile_allergens)) if profile_allergens else "none"
            reply = f"Your active diet is {user.diet} and your excluded allergens are: {alg_text}."
            yield {"event": "token", "data": {"text": reply}}
            await remember_turn(reply)
            yield {"event": "done", "data": {
                **conversation, "reply": reply, "tool_trace": [], "preview": None, "order": None,
                "clarification": False,
            }}
            return
        if safety.pop("needs_allergen", False) and not is_readonly_search:
            reply = "Which ingredient are you allergic to? I need to verify it before adding anything."
            yield {"event": "token", "data": {"text": reply}}
            await remember_turn(reply)
            yield {"event": "done", "data": {
                **conversation, "reply": reply, "tool_trace": [], "preview": None, "order": None,
                "clarification": True,
            }}
            return
        if budget_match := re.fullmatch(
            r"(?:please\s+)?(?:set|raise|increase|change|update|lower)\s+(?:my\s+)?(?:budget|limit|cap|max(?:imum)?(?:\s+total)?)\s+(?:to\s+)?(?:₹|rs\.?\s*|inr\s*)?(\d[\d,]*(?:\.\d{1,2})?)[.!]?",
            message.strip(), re.I,
        ):
            from app.commerce.cart import _build_cart_state, _invalidate_previews, _lock_cart
            new_cap = round(float(budget_match[1].replace(",", "")), 2)
            if new_cap > 0:
                await _lock_cart(db, user)
                user.cart_max_total = new_cap
                cart = await _build_cart_state(db, user)
                if cart.items and cart.total > new_cap:
                    await _invalidate_previews(db, user)
                await db.commit()
                cart_dict = cart.model_dump(mode="json") if cart.items else None
                reply = f"Updated your cart spending limit to ₹{new_cap:.2f}."
                if cart.items:
                    reply += f" Your current cart total is ₹{cart.total:.2f}."
                    if cart.total > new_cap:
                        reply += f" That exceeds your new ₹{new_cap:.2f} limit."
                yield {"event": "token", "data": {"text": reply}}
                await remember_turn(reply, cart_dict)
                yield {"event": "done", "data": {
                    **conversation, "reply": reply, "tool_trace": [], "preview": None, "order": None,
                    "cart": cart_dict, "clarification": False,
                }}
                return
        remaining = _ALLERGY_ACKNOWLEDGEMENT.sub("", _ALLERGEN_REQUEST_RE.sub("", safety_text))
        has_food_request = bool(_FOOD_ACTION.search(remaining)) or any(
            word not in _FILLER_TOKENS for word in re.findall(r"[a-z]+", remaining.lower())
        )
        allergen_notice = ""
        if unsupported:
            labels = ", ".join(sorted(unsupported))
            allergen_notice = (
                f"I can exclude dishes whose catalog lists {labels}. "
                "Please verify ingredients and cross-contact with the restaurant before ordering."
            )
        if safety_conflict or ((allergy_signal or corrections or current_constraints.get("exclude_allergens"))
                               and not has_food_request):
            reply = "I’ll use your updated allergy restrictions when checking dishes in this chat."
            if safety_conflict:
                reply = safety_conflict.message + " Remove the conflicting item to continue."
            if allergen_notice:
                reply += " " + allergen_notice
            yield {"event": "token", "data": {"text": reply}}
            await remember_turn(reply)
            yield {"event": "done", "data": {
                **conversation, "reply": reply, "tool_trace": [], "preview": None, "order": None,
                "clarification": False,
            }}
            return

        if is_order_refusal(message):
            reply = "Okay, I haven't placed or cancelled an order on this turn. I'll leave the cart unchanged for you to review."
            yield {"event": "token", "data": {"text": reply}}
            await remember_turn(reply)
            yield {"event": "done", "data": {
                **conversation, "reply": reply, "tool_trace": [], "preview": None, "order": None,
                "clarification": False,
            }}
            return

        bearer = token or create_access_token(user.id, token_version=user.token_version)
        mcp_client = TwiggyMCPClient(bearer_token=bearer)

        explicit_confirm = is_explicit_confirmation(message)
        # Every explicit affirmative is handled by the server, including stale/unbound ones.
        # An LLM must never invent a preview or decide what an unbound approval refers to.
        handle_confirmation = explicit_confirm
        stored_history = await session_memory.recent_history(db, user.id, conv_id, turn_number)
        history_cleaned = _format_history(stored_history or history)
        refining = bool(history_cleaned and history_cleaned[-1]["role"] == "assistant"
                        and history_cleaned[-1]["content"].startswith(NO_MATCH_PREFIX))
        request_constraints = {**_request_constraints(safety_text, history_cleaned), **safety}
        single_request = _single_dish_request(message, request_constraints) if not history_cleaned or refining else None
        if refining and (_ETA_CAP_RE.search(message) or _PRICE_CAP_RE.search(message) or _CONJOINED_PRICE_RE.search(message)):
            # A reply such as "within 45 minutes is fine" updates the active search.
            remaining = _ETA_CAP_RE.sub("", _PRICE_CAP_RE.sub("", _CONJOINED_PRICE_RE.sub("", message)))
            if re.fullmatch(r"[\s,.!]*(?:is\s+fine|works|please)?[\s,.!]*", remaining, re.I):
                for previous in reversed(history_cleaned):
                    if previous["role"] == "user":
                        original = _single_dish_request(previous["content"], request_constraints)
                        if original and original.search:
                            single_request = original
                            break
        turn = GenieTurn(
            db=db, user=user, conv_id=conv_id, turn_number=turn_number, message=message,
            voice_mode=voice_mode, history_cleaned=history_cleaned,
            request_constraints=request_constraints, single_request=single_request,
            explicit_confirm=explicit_confirm, handle_confirmation=handle_confirmation,
            mcp_client=mcp_client,
        )
        telemetry = turn.telemetry
        tool_trace = turn.tool_trace

        # Deterministic Ask-vs-Act pre-flight: 0 wasted LLM/MCP calls when fresh turn has zero constraints.
        # Natural-language cart edits (add/remove/swap/quantity) route to the LLM with MCP tools.
        clear_requested = bool(re.fullmatch(r"(?:please )?(?:clear|empty) (?:my |the )?cart[.!]?",
                                            message.strip(), re.I))
        order_action = re.fullmatch(
            r"(?:please )?(track|cancel) (?:it|(?:(?:my |the )?order)(?:\s+(\S+?))?)[.!]?",
            message.strip(), re.I,
        )
        resolved_edit = None
        if not (clear_requested or order_action or explicit_confirm or confirmation_id):
            resolved_edit = await edit_cart_turn(db, user, conv_id, turn_number, message,
                                                 history_cleaned, request_constraints)
        if (
            not history_cleaned
            and not (resolved_edit or clear_requested or order_action or explicit_confirm or confirmation_id)
            and is_ambiguous_request(message, has_history=False)
        ):
            cart_has_items = False
            if _ORPHAN_EDIT_RE.search(message or ""):
                try:
                    async with _open_mcp_session(mcp_client):
                        vc_check, _ = await turn.call_tool("view_cart", {})
                    cart_obj = vc_check.get("cart") if isinstance(vc_check, dict) else None
                    cart_has_items = bool(isinstance(cart_obj, dict) and cart_obj.get("items"))
                    if cart_has_items:
                        turn.live_cart_state = vc_check
                except Exception:
                    cart_has_items = False
            if not cart_has_items:
                clarify_reply = _clarification_reply(message, voice_mode=voice_mode)
                yield {"event": "token", "data": {"text": clarify_reply}}
                telemetry.provider = "policy"
                telemetry.model_id = "ask-vs-act-preflight"
                telemetry.total_turn_ms = round((time.perf_counter() - turn_t0) * 1000.0, 2)
                if persist_telemetry:
                    await log_telemetry(db, user_id=user.id, **telemetry.model_dump())
                await remember_turn(clarify_reply)
                yield {"event": "telemetry", "data": telemetry.model_dump()}
                yield {
                    "event": "done",
                    "data": {
                        "reply": clarify_reply,
                        **conversation,
                        "tool_trace": tool_trace,
                        "preview": None,
                        "order": None,
                        "clarification": True,
                        "telemetry": telemetry.model_dump(),
                    },
                }
                return

        manual_preview = bool(_PREVIEW_REQUEST_RE.fullmatch(message.strip()))
        usual_request = bool(_USUAL_REQUEST.search(message))
        turn.model_needed = not (handle_confirmation or manual_preview or usual_request
                            or resolved_edit or clear_requested or order_action)
        turn_error: str | None = None
        error_kind: str | None = None
        try:
            async with _open_mcp_session(mcp_client):
                async for event in run_actions(
                    turn, resolved_edit=resolved_edit, offer=offer, confirmation_id=confirmation_id,
                    clear_requested=clear_requested, order_action=order_action, usual_request=usual_request,
                ):
                    yield event
                if turn.model_needed:
                    async for event in prepare_model_turn(turn):
                        yield event
                    if turn.model_needed:
                        async with aclosing(run_model_loop(turn, self.llm, preferred_provider)) as model_events:
                            async for event in model_events:
                                yield event
                async for event in finish_cart_actions(turn, manual_preview=manual_preview):
                    yield event
        except Exception as exc:
            root = exc
            while isinstance(root, BaseExceptionGroup) and len(root.exceptions) == 1:
                root = root.exceptions[0]
            error_kind = "provider_unavailable" if isinstance(root, ProviderUnavailable) else "agent_error"
            if isinstance(root, ProviderUnavailable):
                logger.warning("Genie provider unavailable after %d attempts or skips", len(turn.provider_attempts))
            else:
                logger.exception("Genie turn failed: %s", _unwrap_exception_message(exc))
            turn_error = "Genie could not finish this turn. Review the cart before retrying."
            turn.final_reply_parts.append(turn_error)
            yield {"event": "error", "data": {"message": turn_error, "code": "AGENT_ERROR"}}

        # Remove any leaked <thought>/<think> blocks from final displayed reply.
        final_reply = _strip_thoughts("\n\n".join(part.strip() for part in turn.final_reply_parts if part and part.strip()))
        if not final_reply:
            if turn.latest_order:
                final_reply = (
                    f"Order placed from {turn.latest_order.get('restaurant_name', 'restaurant')}! "
                    f"Total ₹{turn.latest_order.get('total', 0)}."
                )
            elif turn.latest_preview:
                final_reply = "I've prepared your order preview. Please confirm if you'd like me to place it!"
            elif turn.cart_changed and not ((turn.live_cart_state or {}).get("cart") or {}).get("items"):
                final_reply = "I've updated your cart — it is now empty."
            elif last_err := next((t for t in reversed(tool_trace) if t.get("error_code")), None):
                if last_err["error_code"] == "INVALID_TOOL":
                    final_reply = "I couldn't complete that cart update due to a tool-call error. Please review your cart and try again."
                else:
                    final_reply = last_err.get("preview") or "I couldn't complete that request. Please review your cart and try again."
            else:
                final_reply = "Done — let me know what you'd like to do next!"
            yield {"event": "token", "data": {"text": final_reply}}
        if allergen_notice:
            final_reply += f"\n\n{allergen_notice}"
            yield {"event": "token", "data": {"text": f"\n\n{allergen_notice}"}}
        if turn.latest_preview and turn.latest_preview.get("high_value_reconfirm_required"):
            cart = turn.latest_preview.get("cart") or {}
            warning = (
                f"This high-value order totals ₹{cart['total']:.2f}. "
                "Review the preview and reply yes. I’ll ask you to confirm the total again."
            )
            final_reply += f"\n\n{warning}"
            yield {"event": "token", "data": {"text": f"\n\n{warning}"}}

        telemetry.total_turn_ms = round((time.perf_counter() - turn_t0) * 1000.0, 2)
        if persist_telemetry:
            await log_telemetry(db, user_id=user.id, **telemetry.model_dump())

        memory_cart = (turn.latest_preview or turn.live_cart_state or {}).get("cart")
        await remember_turn(final_reply, memory_cart)
        yield {"event": "telemetry", "data": telemetry.model_dump()}
        yield {
            "event": "done",
            "data": {
                "reply": final_reply,
                **conversation,
                "tool_trace": tool_trace,
                "preview": turn.latest_preview,
                "reconfirmation_id": turn.reconfirmation_id,
                "cart": turn.live_cart_state.get("cart") if turn.live_cart_state else None,
                "order": turn.latest_order,
                **({"error": turn_error} if turn_error else {}),
                **({"error_kind": error_kind} if error_kind else {}),
                "routing": {"llm_calls": turn.llm_calls, "attempts": turn.provider_attempts, "catalog_recovery": turn.recoverable_provider_error, "model_usage": turn.llm_usage},
                "clarification": turn.asked_clarification,
                "telemetry": telemetry.model_dump(),
            },
        }

    async def run_turn(
        self,
        *,
        db: AsyncSession,
        user: User,
        message: str,
        history: list[dict[str, Any]] | None = None,
        conversation_id: str | None = None,
        voice_mode: bool = False,
        token: str | None = None,
        preferred_provider: str | None = None,
        confirmation_id: str | None = None,
        high_value_confirmed: bool = False,
        persist_telemetry: bool = True,
    ) -> dict[str, Any]:
        """Non-streaming wrapper returning the final done payload."""
        final: dict[str, Any] = {
            "reply": "",
            "conversation_id": conversation_id or str(uuid.uuid4()),
            "tool_trace": [],
            "preview": None,
            "order": None,
            "clarification": False,
            "telemetry": TurnTelemetry().model_dump(),
        }
        async for evt in self.stream_turn(
            db=db,
            user=user,
            message=message,
            history=history,
            conversation_id=conversation_id,
            voice_mode=voice_mode,
            token=token,
            preferred_provider=preferred_provider,
            confirmation_id=confirmation_id,
            high_value_confirmed=high_value_confirmed,
            persist_telemetry=persist_telemetry,
        ):
            if evt["event"] == "done":
                final = evt["data"]
        return final
