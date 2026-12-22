"""MCP Streamable HTTP client used by Genie to call commerce tools over /mcp."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any
from urllib.parse import urlparse

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.config import get_settings

_PRESERVED_SCHEMA_KEYS = (
    "description",
    "minimum",
    "maximum",
    "enum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "pattern",
    "default",
)


def _extract_tool_payload(result: Any) -> dict[str, Any]:
    """Normalize an MCP CallToolResult into a JSON dict."""
    structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        # MCPServer sometimes wraps output in {"result": {...}}.
        if "result" in structured and len(structured) == 1 and isinstance(structured["result"], dict):
            return structured["result"]
        return structured

    is_error = bool(getattr(result, "is_error", None) or getattr(result, "isError", False))
    contents = getattr(result, "content", None) or []
    texts: list[str] = []
    for item in contents:
        text = getattr(item, "text", None)
        if text is None and isinstance(item, dict):
            text = item.get("text")
        if text is not None:
            texts.append(str(text))

    joined = "\n".join(texts).strip()
    if joined:
        try:
            parsed = json.loads(joined)
            if isinstance(parsed, dict):
                return parsed
            return {"result": parsed, "ok": not is_error}
        except json.JSONDecodeError:
            return {"ok": not is_error, "text": joined}

    return {"ok": not is_error}


def _compact_schema(obj: Any, defs: dict[str, Any] | None = None) -> Any:
    """Inline `$defs`/`$ref`, flatten nullable `anyOf`, and strip `title` noise for reliable LLM tool calling."""
    if isinstance(obj, dict):
        local_defs = obj.get("$defs") if isinstance(obj.get("$defs"), dict) else defs
        if "$ref" in obj and isinstance(obj["$ref"], str) and local_defs:
            ref_name = obj["$ref"].rsplit("/", 1)[-1]
            if ref_name in local_defs:
                return _compact_schema(local_defs[ref_name], local_defs)
        if "anyOf" in obj and isinstance(obj["anyOf"], list):
            non_null = [branch for branch in obj["anyOf"] if not (isinstance(branch, dict) and branch.get("type") == "null")]
            if len(non_null) == 1:
                merged = _compact_schema(non_null[0], local_defs)
                if isinstance(merged, dict):
                    result = dict(merged)
                    for key in _PRESERVED_SCHEMA_KEYS:
                        if key in obj:
                            result[key] = _compact_schema(obj[key], local_defs)
                    return result
        return {
            k: _compact_schema(v, local_defs)
            for k, v in obj.items()
            if k not in ("title", "$defs") and not (k == "default" and v is None)
        }
    if isinstance(obj, list):
        return [_compact_schema(x, defs) for x in obj]
    return obj


def tools_to_openai_schema(mcp_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert MCP tool metadata list into compact OpenAI function-calling tools."""
    schemas: list[dict[str, Any]] = []
    for tool in mcp_tools:
        params = tool.get("inputSchema") or {"type": "object", "properties": {}}
        if not isinstance(params, dict):
            params = {"type": "object", "properties": {}}
        schemas.append({
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool.get("description") or f"Call Twiggy MCP tool {tool['name']}",
                "parameters": _compact_schema(params),
            },
        })
    return schemas


class TwiggyMCPClient:
    """Official MCP Streamable HTTP client authenticating via per-user Bearer JWT."""

    def __init__(
        self,
        bearer_token: str,
        base_url: str | None = None,
        timeout_seconds: float = 20.0,
        in_process: bool | None = None,
    ) -> None:
        settings = get_settings()
        root = (base_url or settings.app_base_url).rstrip("/")
        self.mcp_url = root if root.endswith("/mcp") else f"{root}/mcp"
        self.headers = {"Authorization": f"Bearer {bearer_token}"}
        self.timeout_seconds = timeout_seconds
        parsed = urlparse(root)
        is_testserver = parsed.hostname == "testserver"
        self.in_process = (settings.mcp_in_process if in_process is None else in_process) or is_testserver
        self._session: ClientSession | None = None

    def _build_http_client(self) -> httpx2.AsyncClient:
        if self.in_process:
            from app.mcp_server.server import mcp_asgi_app

            return httpx2.AsyncClient(
                headers=self.headers,
                timeout=self.timeout_seconds,
                transport=httpx2.ASGITransport(app=mcp_asgi_app),
            )
        return httpx2.AsyncClient(headers=self.headers, timeout=self.timeout_seconds)

    @asynccontextmanager
    async def open_session(self) -> AsyncIterator[ClientSession]:
        """Reuse a single httpx2.AsyncClient and MCP ClientSession across multiple calls."""
        if self._session is not None:
            yield self._session
            return
        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(self._build_http_client())
            read_stream, write_stream = await stack.enter_async_context(
                streamable_http_client(
                    url=self.mcp_url,
                    http_client=client,
                    terminate_on_close=False,
                )
            )
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            self._session = session
            try:
                yield session
            finally:
                self._session = None

    async def __aenter__(self) -> TwiggyMCPClient:
        self._ctx = self.open_session()
        await self._ctx.__aenter__()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        ctx = getattr(self, "_ctx", None)
        if ctx is not None:
            self._ctx = None
            await ctx.__aexit__(exc_type, exc, tb)

    async def list_tools(self) -> list[dict[str, Any]]:
        """List tools exposed by the authenticated /mcp endpoint."""
        async with self.open_session() as session:
            resp = await session.list_tools()
            return [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "inputSchema": (
                        getattr(t, "input_schema", None)
                        or getattr(t, "inputSchema", None)
                        or {"type": "object", "properties": {}}
                    ),
                }
                for t in resp.tools
            ]

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], float]:
        """Invoke a single MCP tool and return (result_dict, elapsed_ms)."""
        t0 = time.perf_counter()
        async with self.open_session() as session:
            result = await session.call_tool(name, arguments or {})
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return _extract_tool_payload(result), round(elapsed_ms, 2)
