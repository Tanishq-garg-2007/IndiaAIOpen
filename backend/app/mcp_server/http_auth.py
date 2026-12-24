"""ASGI Bearer authentication and CORS for Streamable HTTP MCP."""

from __future__ import annotations

import contextvars
import json
import logging
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth.security import get_user_from_token
from app.config import get_settings

logger = logging.getLogger(__name__)

# Holds the authenticated User.id for the duration of a single /mcp HTTP request.
_current_user_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "twiggy_mcp_user_id",
    default=None,
)


_PREFLIGHT_HEADERS: list[tuple[bytes, bytes]] = [
    (b"access-control-allow-methods", b"GET, POST, DELETE, OPTIONS"),
    (
        b"access-control-allow-headers",
        b"Authorization, Content-Type, mcp-session-id, mcp-protocol-version",
    ),
    (b"access-control-expose-headers", b"mcp-session-id"),
]


def _allowed_origin_headers(scope: Scope) -> list[tuple[bytes, bytes]]:
    """Return CORS headers only when Origin matches configured origins (or localhost outside prod)."""
    origin = ""
    for key, value in scope.get("headers", ()):
        if key.lower() == b"origin":
            origin = value.decode("latin-1").strip()
            break
    if not origin:
        return []
    settings = get_settings()
    allowed_origins = set(settings.cors_origin_list)
    if settings.app_env == "production":
        allowed_origins.update(("http://localhost:6274", "http://127.0.0.1:6274"))
    from urllib.parse import urlsplit as _urlsplit
    base = _urlsplit(settings.app_base_url)
    if base.scheme and base.netloc:
        allowed_origins.add(f"{base.scheme}://{base.netloc}")
    allowed = origin in allowed_origins
    if not allowed and settings.app_env != "production":
        import re as _re
        allowed = bool(_re.match(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$", origin))
    if not allowed:
        return []
    return [
        (b"access-control-allow-origin", origin.encode("latin-1")),
        (b"vary", b"Origin"),
        *_PREFLIGHT_HEADERS,
    ]


async def _send_json(
    send: Send,
    status: int,
    payload: dict[str, Any],
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = json.dumps(payload).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": headers,
        }
    )
    await send({"type": "http.response.body", "body": body})


def _extract_bearer_token(scope: Scope) -> str | None:
    for key, value in scope.get("headers", ()):
        if key.lower() == b"authorization":
            header = value.decode("latin-1").strip()
            parts = header.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
                return parts[1].strip()
            return None
    return None


class MCPBearerAuthMiddleware:
    """Enforces per-request Bearer JWT authentication on `/mcp`."""

    def __init__(self, app: ASGIApp, session_factory: Callable[[], AsyncSession]) -> None:
        self.app = app
        self.session_factory = session_factory

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path == "/mcp/":
            scope = dict(scope, path="/mcp", raw_path=b"/mcp")
            path = "/mcp"

        if path != "/mcp":
            await _send_json(send, 404, {"detail": "Not found"})
            return

        origin_headers = _allowed_origin_headers(scope)

        # Allow CORS / MCP Inspector preflight requests without auth; only echo allowed origins.
        if scope.get("method", "").upper() == "OPTIONS":
            await send(
                {
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [(b"allow", b"GET, POST, DELETE, OPTIONS"), *origin_headers],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        token = _extract_bearer_token(scope)
        auth_401_headers = [(b"www-authenticate", b"Bearer"), *origin_headers]
        if not token:
            await _send_json(
                send,
                401,
                {"detail": "Missing or malformed Authorization Bearer token"},
                extra_headers=auth_401_headers,
            )
            return

        try:
            async with self.session_factory() as db:
                user = await get_user_from_token(token, db)
        except HTTPException as exc:
            await _send_json(
                send,
                401,
                {"detail": str(exc.detail)},
                extra_headers=auth_401_headers,
            )
            return
        except ValueError as exc:
            await _send_json(send, 401, {"detail": str(exc)}, extra_headers=auth_401_headers)
            return
        except Exception:
            logger.exception("Unexpected error authenticating MCP request")
            await _send_json(send, 500, {"detail": "Authentication error"})
            return

        if user is None:
            await _send_json(
                send,
                401,
                {"detail": "Invalid or expired token"},
                extra_headers=auth_401_headers,
            )
            return

        reset_token = _current_user_id.set(user.id)

        async def _send_with_allowed_cors(message: dict[str, Any]) -> None:
            if origin_headers and message.get("type") == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                existing_keys = {k.lower() for k, _ in raw_headers}
                for hdr_key, hdr_val in origin_headers:
                    if hdr_key.lower() not in existing_keys:
                        raw_headers.append((hdr_key, hdr_val))
                        existing_keys.add(hdr_key.lower())
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            await self.app(scope, receive, _send_with_allowed_cors)
        finally:
            _current_user_id.reset(reset_token)
