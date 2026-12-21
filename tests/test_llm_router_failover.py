from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import APIStatusError, APITimeoutError, BadRequestError

from app.agent import llm_router as module
from app.agent.llm_router import LLMResult, ProviderTier, _ThoughtStreamFilter, _strip_thoughts


def _status_error(status: int, message: str = "upstream error") -> APIStatusError:
    request = httpx.Request("POST", "https://provider.invalid")
    response = httpx.Response(status, request=request)
    return APIStatusError(message, response=response, body={"error": message})


def _timeout_error() -> APITimeoutError:
    return APITimeoutError(request=httpx.Request("POST", "https://provider.invalid"))


def _bad_request() -> BadRequestError:
    request = httpx.Request("POST", "https://provider.invalid")
    return BadRequestError("tool schema validation failed", response=httpx.Response(400, request=request), body={"error": "tool schema validation failed"})


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [_status_error(413), _status_error(429), _status_error(503), _timeout_error(), _bad_request()])
async def test_complete_fails_over_to_second_provider(monkeypatch, failure):
    tiers = [ProviderTier("first", "FIRST_KEY", "one", "https://one", "m1"), ProviderTier("second", "SECOND_KEY", "two", "https://two", "m2")]
    monkeypatch.setattr(module, "_order_tiers", lambda _pref=None: (tiers, []))
    clients = []

    class Client:
        def __init__(self, **kwargs):
            clients.append(kwargs)
        async def close(self):
            pass

    monkeypatch.setattr(module, "AsyncOpenAI", Client)
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    router = module.LLMRouter()
    calls = 0
    retries = len(module._BACKOFF_DELAYS) + 1 if isinstance(failure, APIStatusError) and failure.status_code in (429, 503) else 1

    async def call(_client, _kwargs, _t0):
        nonlocal calls
        calls += 1
        if calls <= retries:
            raise failure
        return LLMResult(content="ok")

    monkeypatch.setattr(router, "_call_non_streaming", call)
    result = await router.complete([{"role": "user", "content": "hello"}])
    assert result.content == "ok"
    assert result.provider == "second"
    assert result.fallback_used is True
    assert calls == retries + 1


def test_comma_separated_provider_keys_are_rotated_if_configured(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "alpha,beta")
    monkeypatch.setenv("GEMINI_API_KEYS", "gamma,delta")
    tiers, _ = module._order_tiers()
    groq_keys = [tier.api_key for tier in tiers if tier.name == "groq"]
    gemini_keys = [tier.api_key for tier in tiers if tier.name == "gemini"]
    assert groq_keys[:2] == ["alpha", "beta"]
    assert gemini_keys[:2] == ["gamma", "delta"]


def test_strip_thought_blocks_and_split_stream_chunks():
    assert _strip_thoughts("hello <thought>hidden</thought> world") == "hello world"
    assert _strip_thoughts("hello <think>hidden</think> world") == "hello world"
    filt = _ThoughtStreamFilter()
    chunks = [filt.push("hello <tho"), filt.push("ught>secret</th"), filt.push("ought> visible <thi"), filt.push("nk>private</think> end")]
    visible = "".join(chunks) + filt.flush()
    assert "secret" not in visible and "private" not in visible
    assert "hello" in visible and "visible" in visible and "end" in visible
