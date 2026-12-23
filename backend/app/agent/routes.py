"""FastAPI routes for Genie chat (SSE + JSON), telemetry summary, and benchmarks."""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any, AsyncIterator

logger = logging.getLogger(__name__)

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.genie import GenieAgent
from app.auth.security import get_current_user
from app.auth.rate_limit import account_limit, ip_limit
from app.db.models import TelemetryLog, User
from app.db.session import get_db
from app.schemas.contracts import ChatRequest

router = APIRouter(prefix="/api", tags=["agent"])


class AgentChatRequest(ChatRequest):
    preferred_provider: str | None = None
    confirmation_id: str | None = None
    high_value_confirmed: bool = False


def _extract_bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(ordered[int(k)], 2)
    return round(ordered[f] + (ordered[c] - ordered[f]) * (k - f), 2)


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


_CHAT_LIMITS = [Depends(ip_limit("chat-ip", 180)), Depends(account_limit("chat-account", 45))]


@router.post("/chat/stream", dependencies=_CHAT_LIMITS)
async def chat_stream(
    body: AgentChatRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    agent = GenieAgent()
    token = _extract_bearer(request)

    async def event_gen() -> AsyncIterator[str]:
        try:
            async for evt in agent.stream_turn(
                db=db,
                user=user,
                message=body.message,
                history=body.history,
                conversation_id=body.conversation_id,
                voice_mode=body.voice_mode,
                token=token,
                preferred_provider=body.preferred_provider,
                confirmation_id=body.confirmation_id,
                high_value_confirmed=body.high_value_confirmed,
            ):
                yield _format_sse(evt["event"], evt["data"])
        except Exception:
            logger.exception("Error during chat stream turn")
            yield _format_sse("error", {"message": "Internal chat stream error. Please try again.", "code": "STREAM_ERROR"})

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat", dependencies=_CHAT_LIMITS)
async def chat(
    body: AgentChatRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    agent = GenieAgent()
    token = _extract_bearer(request)
    try:
        return await agent.run_turn(
            db=db,
            user=user,
            message=body.message,
            history=body.history,
            conversation_id=body.conversation_id,
            voice_mode=body.voice_mode,
            token=token,
            preferred_provider=body.preferred_provider,
            confirmation_id=body.confirmation_id,
            high_value_confirmed=body.high_value_confirmed,
        )
    except RuntimeError as exc:
        msg = str(exc)
        if "No LLM API key configured" in msg:
            raise HTTPException(status_code=503, detail=msg) from exc
        logger.exception("Runtime error during chat turn")
        raise HTTPException(status_code=500, detail="Internal chat error. Please try again.") from exc


@router.get("/telemetry/summary")
async def telemetry_summary(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    rows = (await db.execute(select(TelemetryLog).where(TelemetryLog.user_id == user.id)
                            .order_by(TelemetryLog.created_at.desc()).limit(1000))).scalars().all()
    if not rows:
        return {
            "total_turns": 0,
            "p50_total_ms": 0.0,
            "p95_total_ms": 0.0,
            "p50_ttft_ms": 0.0,
            "p95_ttft_ms": 0.0,
            "p50_mcp_ms": 0.0,
            "p95_mcp_ms": 0.0,
            "avg_prompt_tokens": 0.0,
            "avg_completion_tokens": 0.0,
            "total_cost_usd": 0.0,
            "total_cost_inr": 0.0,
            "avg_cost_inr": 0.0,
            "fallback_rate": 0.0,
            "total_guardrail_blocks": 0,
            "providers": {},
        }

    total_ms = [float(r.total_turn_ms or 0.0) for r in rows]
    ttft_ms = [float(r.llm_ttft_ms or 0.0) for r in rows if (r.llm_ttft_ms or 0.0) > 0]
    mcp_ms = [float(r.mcp_tool_ms or 0.0) for r in rows if (r.mcp_tool_ms or 0.0) > 0]
    n = len(rows)
    total_usd = sum(float(r.estimated_cost_usd or 0.0) for r in rows)
    total_inr = sum(float(r.estimated_cost_inr or 0.0) for r in rows)
    fallbacks = sum(1 for r in rows if r.fallback_used)
    blocks = sum(int(r.guardrail_blocks_count or 0) for r in rows)

    by_provider: dict[str, int] = {}
    for r in rows:
        key = f"{r.provider or 'unknown'}:{r.model_id or 'unknown'}"
        by_provider[key] = by_provider.get(key, 0) + 1

    return {
        "total_turns": n,
        "p50_total_ms": _percentile(total_ms, 50),
        "p95_total_ms": _percentile(total_ms, 95),
        "p50_ttft_ms": _percentile(ttft_ms, 50),
        "p95_ttft_ms": _percentile(ttft_ms, 95),
        "p50_mcp_ms": _percentile(mcp_ms, 50),
        "p95_mcp_ms": _percentile(mcp_ms, 95),
        "avg_prompt_tokens": round(sum(int(r.prompt_tokens or 0) for r in rows) / n, 1),
        "avg_completion_tokens": round(sum(int(r.completion_tokens or 0) for r in rows) / n, 1),
        "total_cost_usd": round(total_usd, 6),
        "total_cost_inr": round(total_inr, 4),
        "avg_cost_inr": round(total_inr / n, 4),
        "fallback_rate": round(fallbacks / n, 4),
        "total_guardrail_blocks": blocks,
        "providers": by_provider,
    }


@router.get("/benchmarks")
async def get_benchmarks() -> dict[str, Any]:
    evals_dir = Path(__file__).resolve().parents[3] / "evals"
    published = evals_dir / "official-release-results.json"
    candidates = [
        published,
        evals_dir / "current-results.json",
        evals_dir / "default-groq-40-results.json",
        evals_dir / "no-match-official-40-results.json",
        evals_dir / "checkout-guardrails-40-results.json",
        evals_dir / "verified-live-results.json",
        evals_dir / "results.json",
    ]
    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    if path == published:
                        reports = data.get("providers") or []
                        if ((data.get("run_signature") or {}).get("build", {}).get("dirty") is False
                                and any(report.get("valid_live_run") for report in reports)):
                            return {"available": True, **data, "historical": False}
                        continue
                    if path.name == "current-results.json" and (
                        not data.get("providers") or not all(
                            provider.get("valid_live_run") for provider in data["providers"]
                        )
                    ):
                        continue
                    return {"available": True, **data, "historical": True}
                return {"available": True, "results": data}
            except Exception:
                logger.exception("Failed to read benchmark file %s", path.name)
                return {"available": False, "error": "Unable to read benchmark results."}
    return {"available": False}
