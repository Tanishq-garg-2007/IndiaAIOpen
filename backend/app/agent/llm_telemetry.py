"""Estimate model usage costs and persist turn telemetry."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import TelemetryLog

# Approximate pricing per 1M tokens (USD) for cost estimation in telemetry.
# Gemini/OpenRouter free-tier Gemma routes default to $0.0 unless paid billing is used.
PRICING_PER_1M_USD: dict[str, tuple[float, float]] = {
    "qwen/qwen3.8-27b": (0.27, 0.85),
    "openai/gpt-oss-120b": (0.15, 0.60),
    "openai/gpt-oss-20b": (0.075, 0.30),
    "gemma-4-31b-it": (0.0, 0.0),
    "gemma-4-26b-a4b-it": (0.0, 0.0),
    "gemini-3-flash-preview": (0.0, 0.0),
    "gemini-3.1-flash-lite": (0.0, 0.0),
    "google/gemma-4-31b-it:free": (0.0, 0.0),
}

GEMINI_PAID_PRICING_PER_1M_USD = {
    "gemini-3-flash-preview": (0.50, 3.00),
    "gemini-3.1-flash-lite": (0.25, 1.50),
}
GEMINI_PRICE_SOURCE = "https://aistudio.google.com/docs/pricing"
GEMINI_PRICE_CHECKED_ON = "2026-12-23"


def estimate_gemini_paid_cost(model_id: str, prompt_tokens: int, completion_tokens: int) -> float:
    input_rate, output_rate = GEMINI_PAID_PRICING_PER_1M_USD.get(model_id, (0.0, 0.0))
    return (prompt_tokens * input_rate + completion_tokens * output_rate) / 1_000_000


def estimate_cost(model_id: str, prompt_tokens: int, completion_tokens: int) -> tuple[float, float]:
    """Estimate USD and INR cost from token counts."""
    settings = get_settings()
    in_rate, out_rate = PRICING_PER_1M_USD.get(model_id, (0.0, 0.0))
    usd = (prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0
    inr = usd * settings.usd_to_inr
    return round(usd, 6), round(inr, 4)


async def log_telemetry(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    provider: str = "",
    model_id: str = "",
    fallback_used: bool = False,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    estimated_cost_usd: float = 0.0,
    estimated_cost_inr: float = 0.0,
    stt_ms: float = 0.0,
    llm_ttft_ms: float = 0.0,
    mcp_tool_ms: float = 0.0,
    tts_ms: float = 0.0,
    total_turn_ms: float = 0.0,
    tool_calls_count: int = 0,
    guardrail_blocks_count: int = 0,
) -> TelemetryLog:
    """Persist a TelemetryLog row safely."""
    row = TelemetryLog(
        id=str(uuid.uuid4()),
        user_id=user_id,
        provider=provider,
        model_id=model_id,
        fallback_used=fallback_used,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        estimated_cost_usd=estimated_cost_usd,
        estimated_cost_inr=estimated_cost_inr,
        stt_ms=stt_ms,
        llm_ttft_ms=llm_ttft_ms,
        mcp_tool_ms=mcp_tool_ms,
        tts_ms=tts_ms,
        total_turn_ms=total_turn_ms,
        tool_calls_count=tool_calls_count,
        guardrail_blocks_count=guardrail_blocks_count,
    )
    db.add(row)
    await db.commit()
    return row
