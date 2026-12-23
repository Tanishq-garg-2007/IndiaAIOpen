"""Per-request state and MCP mutation tracking for Genie."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.genie_tools import _extract_guardrail_status, _summarize_tool_preview
from app.agent.mcp_client import TwiggyMCPClient
from app.agent.request import SingleDishRequest
from app.commerce.chat_cart import CartSnapshot, read_snapshot
from app.db.models import User
from app.schemas.contracts import TurnTelemetry


@dataclass
class GenieTurn:
    """Request context and mutable results shared by the phases of one chat turn."""

    db: AsyncSession
    user: User
    conv_id: str
    turn_number: int
    message: str
    voice_mode: bool
    history_cleaned: list[dict[str, Any]]
    request_constraints: dict[str, Any]
    single_request: SingleDishRequest | None
    explicit_confirm: bool
    handle_confirmation: bool
    mcp_client: TwiggyMCPClient
    telemetry: TurnTelemetry = field(default_factory=TurnTelemetry)
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    final_reply_parts: list[str] = field(default_factory=list)
    latest_preview: dict[str, Any] | None = None
    latest_order: dict[str, Any] | None = None
    reconfirmation_id: str | None = None
    live_cart_state: dict[str, Any] | None = None
    suggested_dishes: dict[str, tuple[dict[str, Any], str]] = field(default_factory=dict)
    pending_add: tuple[dict[str, Any], str, str | None] | None = None
    provider_attempts: list[dict[str, Any]] = field(default_factory=list)
    llm_usage: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: int = 0
    recoverable_provider_error: bool = False
    asked_clarification: bool = False
    before_tool_edits: CartSnapshot | None = None
    tool_edit_quantities: dict[str, int] = field(default_factory=dict)
    tool_edit_count: int = 0
    active_confirmation_id: str | None = None
    cart_changed: bool = False
    model_needed: bool = False
    candidate: dict[str, Any] | None = None
    candidate_ids: set[str] = field(default_factory=set)
    messages: list[dict[str, Any]] = field(default_factory=list)
    openai_tools: list[dict[str, Any]] = field(default_factory=list)

    async def call_tool(
        self, name: str, args: dict[str, Any], intercepted_from: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if name == "add_to_cart" and self.before_tool_edits is None:
            self.before_tool_edits = await read_snapshot(self.db, self.user)
            self.tool_edit_quantities = self.before_tool_edits.quantities
            await self.db.commit()
        payload, elapsed_ms = await self.mcp_client.call_tool(name, args)
        if name == "add_to_cart" and payload.get("ok") and isinstance(payload.get("cart"), dict):
            quantities = {line["dish_id"]: line["quantity"] for line in payload["cart"]["items"]}
            if args.get("quantity") != 0 or quantities != self.tool_edit_quantities:
                self.tool_edit_count += 1
            self.tool_edit_quantities = quantities
        self.telemetry.mcp_tool_ms = round(self.telemetry.mcp_tool_ms + elapsed_ms, 2)
        self.telemetry.tool_calls_count += 1
        status, error_code = _extract_guardrail_status(payload)
        if status == "BLOCKED":
            self.telemetry.guardrail_blocks_count += 1
        entry = {
            "tool": name,
            "arguments": args,
            "latency_ms": elapsed_ms,
            "guardrail_status": status,
            "error_code": error_code,
            "preview": _summarize_tool_preview(name, payload),
            "intercepted_from": intercepted_from,
        }
        self.tool_trace.append(entry)
        return payload, entry
