"""Multi-tier OpenAI-compatible LLM failover router with telemetry tracking."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    BadRequestError,
    RateLimitError,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import TelemetryLog

logger = logging.getLogger(__name__)

# Approximate pricing per 1M tokens (USD) for cost estimation in telemetry.
# Gemini/OpenRouter free-tier Gemma routes default to $0.0 unless paid billing is used.
PRICING_PER_1M_USD: dict[str, tuple[float, float]] = {
    "qwen/qwen3.8-27b": (0.27, 0.85),
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemma-4-31b-it": (0.0, 0.0),
    "gemma-4-26b-a4b-it": (0.0, 0.0),
    "google/gemma-4-31b-it:free": (0.0, 0.0),
}

DEFAULT_TIMEOUT_SECONDS = 8.0
FALLBACK_TIMEOUT_SECONDS = 15.0
_BACKOFF_DELAYS = (1.0,)
_DAILY_QUOTA_KEYWORDS = ("requests per day", "rpd", "daily")
_GEMINI_FLASH_MODEL = "gemini-2.5-flash"
_GEMINI_MODELS = ("gemini-2.5-flash", "gemma-4-26b-a4b-it", "gemma-4-31b-it")
_THOUGHT_COMPLETE_RE = re.compile(r"<(thought|think)>.*?</\1>\s*", re.DOTALL | re.IGNORECASE)
_THOUGHT_UNCLOSED_RE = re.compile(r"<(thought|think)>.*$", re.DOTALL | re.IGNORECASE)
_OPEN_THOUGHT_RE = re.compile(r"<(thought|think)>", re.IGNORECASE)
_OPEN_THOUGHT_TAGS = ("<thought>", "<think>")
_FAILOVER_400_KEYWORDS = (
    "tool",
    "function",
    "schema",
    "json",
    "stream_options",
    "validation",
    "parameters",
    "argument",
    "tool_use",
    "payload",
    "context_length",
    "too large",
)


def _strip_thoughts(text: str) -> str:
    """Remove complete or unclosed <thought>/<think> blocks from model text."""
    cleaned = _THOUGHT_COMPLETE_RE.sub("", text or "")
    cleaned = _THOUGHT_UNCLOSED_RE.sub("", cleaned)
    return cleaned.strip()


def _trailing_open_tag_prefix_len(text: str) -> int:
    """Return length of the longest suffix matching a prefix of <thought> or <think>."""
    lower = text.lower()
    max_len = min(len(lower), max(len(t) for t in _OPEN_THOUGHT_TAGS) - 1)
    for size in range(max_len, 0, -1):
        suffix = lower[-size:]
        if any(tag.startswith(suffix) for tag in _OPEN_THOUGHT_TAGS):
            return size
    return 0


class _ThoughtStreamFilter:
    """Stateful streaming filter preventing <thought>/<think> leaks across chunk boundaries."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_thought = False
        self._active_tag = ""
        self._after_close = False

    def push(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buf += chunk
        emitted: list[str] = []

        while self._buf:
            if self._in_thought:
                close_tag = f"</{self._active_tag}>"
                idx = self._buf.lower().find(close_tag)
                if idx != -1:
                    self._buf = self._buf[idx + len(close_tag) :]
                    self._in_thought = False
                    self._active_tag = ""
                    self._after_close = True
                    continue
                keep = len(close_tag) - 1
                if len(self._buf) > keep:
                    self._buf = self._buf[-keep:]
                break

            if self._after_close:
                stripped = self._buf.lstrip()
                if not stripped:
                    self._buf = ""
                    break
                self._buf = stripped
                self._after_close = False

            match = _OPEN_THOUGHT_RE.search(self._buf)
            if match:
                if match.start() > 0:
                    emitted.append(self._buf[: match.start()])
                self._in_thought = True
                self._active_tag = match.group(1).lower()
                self._buf = self._buf[match.end() :]
                continue

            hold = _trailing_open_tag_prefix_len(self._buf)
            if hold > 0:
                safe = self._buf[:-hold]
                if safe:
                    emitted.append(safe)
                self._buf = self._buf[-hold:]
                break

            emitted.append(self._buf)
            self._buf = ""

        return "".join(emitted)

    def flush(self) -> str:
        if self._in_thought:
            self._buf = ""
            return ""
        out = self._buf.lstrip() if self._after_close else self._buf
        self._buf = ""
        self._after_close = False
        return out


@dataclass(frozen=True)
class ProviderTier:
    name: str
    env_key: str
    api_key: str
    base_url: str
    model: str


@dataclass
class ToolCallData:
    id: str
    name: str
    arguments: str
    extra_content: dict[str, Any] | None = None


@dataclass
class LLMResult:
    content: str = ""
    tool_calls: list[ToolCallData] = field(default_factory=list)
    provider: str = ""
    model_id: str = ""
    fallback_used: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0
    estimated_cost_inr: float = 0.0
    llm_ttft_ms: float = 0.0
    attempts: list[dict[str, Any]] = field(default_factory=list)


def estimate_cost(model_id: str, prompt_tokens: int, completion_tokens: int) -> tuple[float, float]:
    """Estimate USD and INR cost from token counts."""
    settings = get_settings()
    in_rate, out_rate = PRICING_PER_1M_USD.get(model_id, (0.0, 0.0))
    usd = (prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0
    inr = usd * settings.usd_to_inr
    return round(usd, 6), round(inr, 4)


def _collect_keys(env_list_name: str, single_key: str, settings_list: str = "") -> list[str]:
    """Merge comma-separated settings/env var keys with single settings key, preserving order and deduping."""
    combined_list = ",".join(part for part in (settings_list, os.getenv(env_list_name, "")) if part)
    raw_items = [k.strip() for k in combined_list.split(",") if k.strip()]
    single = (single_key or "").strip()
    if single:
        raw_items.append(single)
    seen: set[str] = set()
    keys: list[str] = []
    for k in raw_items:
        if k not in seen:
            seen.add(k)
            keys.append(k)
    return keys


def _build_tiers() -> list[ProviderTier]:
    settings = get_settings()
    groq_keys = _collect_keys("GROQ_API_KEYS", settings.groq_api_key, settings.groq_api_keys)
    gemini_keys = _collect_keys("GEMINI_API_KEYS", settings.gemini_api_key, settings.gemini_api_keys)
    openrouter_key = settings.openrouter_api_key.strip()

    tiers: list[ProviderTier] = []
    if groq_keys:
        for key in groq_keys:
            tiers.append(
                ProviderTier(
                    name="groq",
                    env_key="GROQ_API_KEY",
                    api_key=key,
                    base_url=settings.groq_base_url,
                    model=settings.groq_model,
                )
            )
    else:
        tiers.append(
            ProviderTier(
                name="groq",
                env_key="GROQ_API_KEY",
                api_key="",
                base_url=settings.groq_base_url,
                model=settings.groq_model,
            )
        )

    if gemini_keys:
        for model_name in _GEMINI_MODELS:
            tier_name = (
                "gemini-flash"
                if model_name == _GEMINI_FLASH_MODEL
                else ("gemini" if model_name == "gemma-4-26b-a4b-it" else "gemini-fallback")
            )
            for key in gemini_keys:
                tiers.append(
                    ProviderTier(
                        name=tier_name,
                        env_key="GEMINI_API_KEY",
                        api_key=key,
                        base_url=settings.gemini_base_url,
                        model=model_name,
                    )
                )
    else:
        tiers.append(
            ProviderTier(
                name="gemini-flash",
                env_key="GEMINI_API_KEY",
                api_key="",
                base_url=settings.gemini_base_url,
                model=_GEMINI_FLASH_MODEL,
            )
        )

    tiers.append(
        ProviderTier(
            name="openrouter",
            env_key="OPENROUTER_API_KEY",
            api_key=openrouter_key,
            base_url=settings.openrouter_base_url,
            model=settings.openrouter_model,
        )
    )
    return tiers


def _order_tiers(preferred_provider: str | None = None) -> tuple[list[ProviderTier], list[str]]:
    """Return configured tiers ordered by preference and list of missing env keys."""
    all_tiers = _build_tiers()
    configured = [t for t in all_tiers if t.api_key]
    missing_keys = sorted({t.env_key for t in all_tiers if not t.api_key})
    if not preferred_provider:
        return configured, missing_keys

    pref = preferred_provider.strip().lower()
    primary = [
        t
        for t in configured
        if t.name == pref or t.name.startswith(f"{pref}-") or t.model.lower() == pref or pref in t.model.lower()
    ]
    if not primary:
        return configured, missing_keys
    rest = [t for t in configured if t not in primary]
    return primary + rest, missing_keys


def _is_daily_quota_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(tok in msg for tok in _DAILY_QUOTA_KEYWORDS)


def _is_transient_rate_or_503(exc: Exception) -> bool:
    if _is_daily_quota_error(exc):
        return False
    if isinstance(exc, RateLimitError):
        return True
    if isinstance(exc, APIStatusError):
        status = getattr(exc, "status_code", 0) or 0
        if status in (429, 503):
            return True
    return False


def _is_bad_request_400(exc: Exception) -> bool:
    if isinstance(exc, BadRequestError):
        return True
    return isinstance(exc, APIStatusError) and (getattr(exc, "status_code", 0) or 0) == 400


def _is_failover_error(exc: Exception) -> bool:
    """Return True if error warrants failover to the next LLM tier."""
    if isinstance(exc, (RateLimitError, APITimeoutError, APIConnectionError, httpx.TimeoutException)):
        return True
    if isinstance(exc, APIStatusError):
        status = getattr(exc, "status_code", 0) or 0
        if status in (404, 413, 429) or status >= 500:
            return True
        if status == 400:
            msg = str(exc).lower()
            if any(k in msg for k in _FAILOVER_400_KEYWORDS):
                return True
    if isinstance(exc, BadRequestError):
        msg = str(exc).lower()
        if any(k in msg for k in _FAILOVER_400_KEYWORDS):
            return True
    return False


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


class LLMRouter:
    """Multi-tier OpenAI-compatible router: Groq -> Gemini Gemma 4 -> MoE/OpenRouter."""

    def __init__(self, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        self.timeout_seconds = timeout_seconds

    def available_providers(self) -> list[dict[str, str]]:
        configured, _ = _order_tiers()
        return [{"provider": t.name, "model_id": t.model} for t in configured]

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 768,
        preferred_provider: str | None = None,
        on_token: Callable[[str], Awaitable[None]] | None = None,
        db: AsyncSession | None = None,
        user_id: str | None = None,
    ) -> LLMResult:
        tiers, missing_keys = _order_tiers(preferred_provider)
        if not tiers:
            keys_str = ", ".join(missing_keys) if missing_keys else "GROQ_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY"
            raise RuntimeError(
                f"No LLM API key configured. Set at least one of: {keys_str}"
            )

        attempts: list[dict[str, Any]] = []
        last_error: Exception | None = None

        for idx, tier in enumerate(tiers):
            tier_timeout = self.timeout_seconds if idx == 0 else max(self.timeout_seconds, FALLBACK_TIMEOUT_SECONDS)
            has_spare_key_same_model = any(
                t.name == tier.name and t.model == tier.model for t in tiers[idx + 1 :]
            )
            client = AsyncOpenAI(
                api_key=tier.api_key,
                base_url=tier.base_url,
                timeout=tier_timeout,
                max_retries=0,
            )
            kwargs: dict[str, Any] = {
                "model": tier.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = "auto"
            max_retries = len(_BACKOFF_DELAYS) if (idx == 0 and not has_spare_key_same_model) else 0
            try:
                for retry_idx in range(max_retries + 1):
                    t0 = time.perf_counter()
                    try:
                        try:
                            if on_token is not None:
                                result = await self._call_streaming(client, kwargs, t0, on_token)
                            else:
                                result = await self._call_non_streaming(client, kwargs, t0)
                        except Exception as call_exc:
                            if "extra_body" in kwargs and _is_bad_request_400(call_exc):
                                logger.warning(
                                    "Retrying %s without extra_body after 400: %s",
                                    tier.model,
                                    call_exc,
                                )
                                kwargs_no_extra = {k: v for k, v in kwargs.items() if k != "extra_body"}
                                try:
                                    if on_token is not None:
                                        result = await self._call_streaming(client, kwargs_no_extra, t0, on_token)
                                    else:
                                        result = await self._call_non_streaming(client, kwargs_no_extra, t0)
                                except Exception as retry_exc:
                                    if _is_failover_error(retry_exc):
                                        last_error = retry_exc
                                        attempts.append({
                                            "provider": tier.name,
                                            "model_id": tier.model,
                                            "error": f"{type(retry_exc).__name__}: {retry_exc}",
                                            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                                        })
                                        logger.warning(
                                            "LLM tier %s (%s) retry without extra_body failed: %s",
                                            tier.name,
                                            tier.model,
                                            retry_exc,
                                        )
                                        break
                                    raise
                            else:
                                raise

                        cost_usd, cost_inr = estimate_cost(
                            tier.model, result.prompt_tokens, result.completion_tokens
                        )
                        result.provider = tier.name
                        result.model_id = tier.model
                        result.fallback_used = idx > 0
                        result.estimated_cost_usd = cost_usd
                        result.estimated_cost_inr = cost_inr
                        result.attempts = attempts

                        if db is not None:
                            await log_telemetry(
                                db,
                                user_id=user_id,
                                provider=result.provider,
                                model_id=result.model_id,
                                fallback_used=result.fallback_used,
                                prompt_tokens=result.prompt_tokens,
                                completion_tokens=result.completion_tokens,
                                estimated_cost_usd=result.estimated_cost_usd,
                                estimated_cost_inr=result.estimated_cost_inr,
                                llm_ttft_ms=result.llm_ttft_ms,
                            )
                        return result
                    except Exception as exc:
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0
                        attempts.append({
                            "provider": tier.name,
                            "model_id": tier.model,
                            "error": f"{type(exc).__name__}: {exc}",
                            "elapsed_ms": round(elapsed_ms, 1),
                        })
                        last_error = exc
                        logger.warning(
                            "LLM tier %s (%s) attempt %d/%d failed in %.1fms: %s",
                            tier.name,
                            tier.model,
                            retry_idx + 1,
                            max_retries + 1,
                            elapsed_ms,
                            exc,
                        )
                        if retry_idx < max_retries and _is_transient_rate_or_503(exc):
                            delay = _BACKOFF_DELAYS[retry_idx]
                            logger.info(
                                "Backing off %.1fs before retrying %s (%s)",
                                delay,
                                tier.name,
                                tier.model,
                            )
                            await asyncio.sleep(delay)
                            continue
                        if not _is_failover_error(exc):
                            raise
                        break
            finally:
                await client.close()

        summary = "; ".join(f"{a['provider']}/{a['model_id']}: {a['error']}" for a in attempts)
        logger.error("All configured LLM tiers failed: %s", summary)
        raise RuntimeError(f"All configured LLM tiers failed: {summary}") from last_error

    async def _call_non_streaming(
        self,
        client: AsyncOpenAI,
        kwargs: dict[str, Any],
        t0: float,
    ) -> LLMResult:
        resp = await client.chat.completions.create(**kwargs)
        ttft_ms = (time.perf_counter() - t0) * 1000.0
        choice = resp.choices[0]
        msg = choice.message
        content = _strip_thoughts(msg.content or "")
        tool_calls: list[ToolCallData] = []
        for tc in msg.tool_calls or []:
            extra = getattr(tc, "extra_content", None) or getattr(tc, "model_extra", None)
            extra_content = extra.get("extra_content") if isinstance(extra, dict) and "extra_content" in extra else (extra if isinstance(extra, dict) and "google" in extra else None)
            tool_calls.append(
                ToolCallData(
                    id=tc.id or f"call_{uuid.uuid4().hex[:8]}",
                    name=tc.function.name,
                    arguments=tc.function.arguments or "{}",
                    extra_content=extra_content,
                )
            )
        usage = resp.usage
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        return LLMResult(
            content=content,
            tool_calls=tool_calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            llm_ttft_ms=round(ttft_ms, 2),
        )

    async def _call_streaming(
        self,
        client: AsyncOpenAI,
        kwargs: dict[str, Any],
        t0: float,
        on_token: Callable[[str], Awaitable[None]],
    ) -> LLMResult:
        stream_kwargs = {**kwargs, "stream": True, "stream_options": {"include_usage": True}}
        try:
            stream = await client.chat.completions.create(**stream_kwargs)
        except BadRequestError as exc:
            if "extra_body" in kwargs and "stream_options" not in str(exc).lower():
                raise
            stream = await client.chat.completions.create(**kwargs, stream=True)

        content_parts: list[str] = []
        thought_filter = _ThoughtStreamFilter()
        tc_buffers: dict[int, dict[str, Any]] = {}
        ttft_ms = 0.0
        prompt_tokens = 0
        completion_tokens = 0

        async for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage:
                prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or prompt_tokens)
                completion_tokens = int(getattr(usage, "completion_tokens", 0) or completion_tokens)
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                content_parts.append(delta.content)
                visible = thought_filter.push(delta.content)
                if visible:
                    if ttft_ms == 0.0:
                        ttft_ms = (time.perf_counter() - t0) * 1000.0
                    await on_token(visible)
            for tc_delta in delta.tool_calls or []:
                if ttft_ms == 0.0:
                    ttft_ms = (time.perf_counter() - t0) * 1000.0
                tc_index = tc_delta.index if tc_delta.index is not None else 0
                buf = tc_buffers.setdefault(tc_index, {"id": "", "name": "", "arguments": "", "extra_content": None})
                if tc_delta.id:
                    buf["id"] = tc_delta.id
                delta_extra = getattr(tc_delta, "extra_content", None) or getattr(tc_delta, "model_extra", None)
                if isinstance(delta_extra, dict):
                    ec = delta_extra.get("extra_content") if "extra_content" in delta_extra else (delta_extra if "google" in delta_extra else None)
                    if isinstance(ec, dict):
                        buf["extra_content"] = ec
                if tc_delta.function:
                    if tc_delta.function.name:
                        buf["name"] += tc_delta.function.name
                    if tc_delta.function.arguments:
                        buf["arguments"] += tc_delta.function.arguments

        trailing = thought_filter.flush()
        if trailing:
            if ttft_ms == 0.0:
                ttft_ms = (time.perf_counter() - t0) * 1000.0
            await on_token(trailing)

        if ttft_ms == 0.0:
            ttft_ms = (time.perf_counter() - t0) * 1000.0

        tool_calls = [
            ToolCallData(
                id=buf["id"] or f"call_{uuid.uuid4().hex[:8]}",
                name=buf["name"],
                arguments=buf["arguments"] or "{}",
                extra_content=buf.get("extra_content"),
            )
            for _, buf in sorted(tc_buffers.items())
            if buf["name"]
        ]
        # Rough fallback token count when streaming provider omits usage.
        full_content = _strip_thoughts("".join(content_parts))
        if prompt_tokens == 0 and completion_tokens == 0:
            prompt_tokens = max(1, len(json.dumps(kwargs.get("messages", []))) // 4)
            completion_tokens = max(0, len(full_content) // 4)

        return LLMResult(
            content=full_content,
            tool_calls=tool_calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            llm_ttft_ms=round(ttft_ms, 2),
        )
