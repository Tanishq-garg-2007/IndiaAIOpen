"""Construct provider tiers and classify retry and failover errors."""

from __future__ import annotations

import os
from dataclasses import dataclass

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    BadRequestError,
    RateLimitError,
)

from app.config import Settings

_DAILY_QUOTA_KEYWORDS = ("requests per day", "rpd", "daily")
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


@dataclass(frozen=True)
class ProviderTier:
    name: str
    env_key: str
    api_key: str
    base_url: str
    model: str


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


def build_tiers(settings: Settings) -> list[ProviderTier]:
    groq_keys = _collect_keys("GROQ_API_KEYS", settings.groq_api_key, settings.groq_api_keys)
    gemini_keys = _collect_keys("GEMINI_API_KEYS", settings.gemini_api_key, settings.gemini_api_keys)
    openrouter_key = settings.openrouter_api_key.strip()

    tiers: list[ProviderTier] = []
    groq_models = [settings.groq_model]
    if groq_keys:
        for model_name in groq_models:
            for key in groq_keys:
                tiers.append(
                    ProviderTier(
                        name="groq",
                        env_key="GROQ_API_KEY",
                        api_key=key,
                        base_url=settings.groq_base_url,
                        model=model_name,
                    )
                )
    else:
        for model_name in groq_models:
            tiers.append(
                ProviderTier(
                    name="groq",
                    env_key="GROQ_API_KEY",
                    api_key="",
                    base_url=settings.groq_base_url,
                    model=model_name,
                )
            )

    gemini_models = list(
        dict.fromkeys(
            m.strip()
            for m in (settings.gemini_model, settings.gemini_fallback_model, "gemma-4-31b-it")
            if m and m.strip()
        )
    )
    if gemini_keys:
        for index, model_name in enumerate(gemini_models):
            tier_name = "gemini" if index == 0 else "gemini-fallback"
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
                name="gemini",
                env_key="GEMINI_API_KEY",
                api_key="",
                base_url=settings.gemini_base_url,
                model=settings.gemini_model,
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


def _retry_after_seconds(exc: Exception) -> float:
    if not isinstance(exc, APIStatusError):
        return 0.0
    try:
        return max(0.0, float(exc.response.headers.get("retry-after", "")))
    except ValueError:
        return 0.0


def _cooldown_seconds(exc: Exception) -> float:
    status = getattr(exc, "status_code", None)
    if status == 429:
        base = 300.0 if _is_daily_quota_error(exc) else 20.0
        return min(900.0, max(base, _retry_after_seconds(exc)))
    if status in (401, 403, 404):
        return 300.0
    if status == 503 or isinstance(exc, (APITimeoutError, APIConnectionError)):
        return 15.0
    return 0.0


def _is_failover_error(exc: Exception) -> bool:
    """Return True if error warrants failover to the next LLM tier."""
    if isinstance(exc, (RateLimitError, APITimeoutError, APIConnectionError, httpx.TimeoutException)):
        return True
    if isinstance(exc, APIStatusError):
        status = getattr(exc, "status_code", 0) or 0
        if status in (401, 403, 404, 413, 429) or status >= 500:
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
