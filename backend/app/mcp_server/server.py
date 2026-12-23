"""Twiggy AI Commerce — Authenticated Streamable HTTP MCP Server.

Exposes the 8 strictly-typed commerce tools over `/mcp` using the official
Model Context Protocol Python SDK (`FastMCP`, stateless Streamable HTTP with
JSON responses) and enforces per-request Bearer JWT authentication.
"""

from __future__ import annotations

import contextvars
import json
import logging
from urllib.parse import urlsplit
from typing import Annotated, Any

from fastapi import HTTPException
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth.security import get_user_from_token
from app.commerce import service as commerce_service
from app.config import get_settings
from app.db.models import User
from app.db.session import AsyncSessionLocal
from app.schemas.contracts import (
    AddToCartInput,
    AddToCartOutput,
    CancelOrderInput,
    CancelOrderOutput,
    DietType,
    GetMenuInput,
    GetMenuOutput,
    GuardrailError,
    PlaceOrderInput,
    PlaceOrderOutput,
    PreviewOrderInput,
    PreviewOrderOutput,
    SearchRestaurantsInput,
    SearchRestaurantsOutput,
    TrackOrderInput,
    TrackOrderOutput,
    ViewCartOutput,
)

logger = logging.getLogger(__name__)

# Holds the authenticated User.id for the duration of a single /mcp HTTP request.
_current_user_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "twiggy_mcp_user_id",
    default=None,
)

mcp = MCPServer(
    name="Twiggy AI Commerce",
)


async def _load_authenticated_user(db) -> User:
    """Resolve the current request's authenticated User from the ContextVar."""
    user_id = _current_user_id.get()
    if not user_id:
        raise PermissionError("Missing authenticated user context for MCP tool call.")
    user = await db.get(User, user_id)
    if user is None:
        raise PermissionError("Authenticated user no longer exists.")
    return user


# ---------------------------------------------------------------------------
# 8 Required MCP Tools (delegating directly to app.commerce.service)
# ---------------------------------------------------------------------------


@mcp.tool(
    name="search_restaurants",
    description=(
        "Search by general query, exact restaurant_query, dish_query, city, cuisine, diet, max price, min rating, "
        "min/max spice, max ETA, excluded allergens, and open status. Matching dishes are "
        "in stock and compatible with the profile. Explicit billed limits apply to the requested quantity."
    ),
)
async def search_restaurants(
    query: str | None = None,
    restaurant_query: str | None = None,
    dish_query: str | None = None,
    include_matching_dishes: bool = True,
    city: str | None = None,
    cuisine: str | None = None,
    diet: DietType | None = None,
    max_price: Annotated[float | None, Field(gt=0, allow_inf_nan=False)] = None,
    max_total: Annotated[float | None, Field(gt=0, allow_inf_nan=False)] = None,
    quantity: Annotated[int, Field(ge=1, le=20)] = 1,
    min_rating: Annotated[float | None, Field(ge=0, le=5, allow_inf_nan=False)] = None,
    max_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
    min_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
    max_eta_min: Annotated[int | None, Field(gt=0)] = None,
    exclude_allergens: list[str] | None = None,
    only_open: bool = True,
    limit: Annotated[int, Field(ge=1, le=50)] = 8,
) -> SearchRestaurantsOutput:
    params = SearchRestaurantsInput(
        query=query,
        restaurant_query=restaurant_query,
        dish_query=dish_query,
        include_matching_dishes=include_matching_dishes,
        city=city,
        cuisine=cuisine,
        diet=diet,
        max_price=max_price,
        max_total=max_total,
        quantity=quantity,
        min_rating=min_rating,
        max_spice=max_spice,
        min_spice=min_spice,
        max_eta_min=max_eta_min,
        exclude_allergens=exclude_allergens or [],
        only_open=only_open,
        limit=limit,
    )
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.search_restaurants(db, user, params)
    for restaurant in output.restaurants:
        restaurant.description_untrusted = ""
    return output


@mcp.tool(
    name="get_menu",
    description=(
        "Fetch a restaurant's menu filtered by the saved diet and allergens and optional query, diet, "
        "max price, min/max spice level, max delivery ETA, and excluded allergens."
    ),
)
async def get_menu(
    restaurant_id: str,
    query: str | None = None,
    diet: DietType | None = None,
    max_price: Annotated[float | None, Field(gt=0, allow_inf_nan=False)] = None,
    max_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
    min_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
    max_eta_min: Annotated[int | None, Field(gt=0)] = None,
    exclude_allergens: list[str] | None = None,
    limit: Annotated[int, Field(ge=1, le=50)] = 50,
) -> GetMenuOutput:
    params = GetMenuInput(
        restaurant_id=restaurant_id,
        query=query,
        diet=diet,
        max_price=max_price,
        max_spice=max_spice,
        min_spice=min_spice,
        max_eta_min=max_eta_min,
        exclude_allergens=exclude_allergens or [],
        limit=limit,
    )
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        try:
            output = await commerce_service.get_menu(db, user, params, profile_safe_only=True)
        except LookupError as exc:
            return GetMenuOutput(ok=False, error=GuardrailError(code="NOT_FOUND", message=str(exc)))
    if output.restaurant:
        output.restaurant.description_untrusted = ""
    for dish in output.dishes:
        dish.description_untrusted = ""
    return output


@mcp.tool(
    name="add_to_cart",
    description=(
        "Add a dish or set its quantity. Use replace_dish_id to swap one cart line and keep "
        "its quantity. Use quantity=0 and set_exact_quantity=True to remove a line. "
        "The saved budget produces a warning. An explicit max_total caps the full bill, including tax and delivery."
    ),
)
async def add_to_cart(
    dish_id: str,
    quantity: Annotated[int, Field(ge=0, le=20)] = 1,
    replace_existing: bool = False,
    set_exact_quantity: bool = False,
    replace_dish_id: str | None = None,
    max_total: Annotated[float | None, Field(gt=0, allow_inf_nan=False)] = None,
    max_eta_min: Annotated[int | None, Field(gt=0)] = None,
    exclude_allergens: list[str] | None = None,
    diet: DietType | None = None,
) -> AddToCartOutput:
    params = AddToCartInput(
        dish_id=dish_id,
        quantity=quantity,
        replace_existing=replace_existing,
        set_exact_quantity=set_exact_quantity,
        replace_dish_id=replace_dish_id,
        max_total=max_total,
        max_eta_min=max_eta_min,
        exclude_allergens=exclude_allergens or [],
        diet=diet,
    )
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.add_to_cart(db, user, params)
    return output


@mcp.tool(
    name="view_cart",
    description="Return the authenticated user's current cart, totals, ETA, and warnings.",
)
async def view_cart() -> ViewCartOutput:
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.view_cart(db, user)
    return output


@mcp.tool(
    name="preview_order",
    description=(
        "Re-validate the user's cart against safety guardrails and issue a single-use "
        "confirmation_id bound to the exact cart hash before placing an order. "
        "The saved budget produces a warning to show before asking for approval. Explicit max_total and budget_override are hard limits."
    ),
)
async def preview_order(
    address: str | None = None,
    budget_override: Annotated[float | None, Field(gt=0, allow_inf_nan=False)] = None,
    max_total: Annotated[float | None, Field(gt=0, allow_inf_nan=False)] = None,
    max_eta_min: Annotated[int | None, Field(gt=0)] = None,
    exclude_allergens: list[str] | None = None,
    diet: DietType | None = None,
) -> PreviewOrderOutput:
    params = PreviewOrderInput(
        address=address,
        budget_override=budget_override,
        max_total=max_total,
        max_eta_min=max_eta_min,
        exclude_allergens=exclude_allergens or [],
        diet=diet,
    )
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.preview_order(db, user, params)
    return output


@mcp.tool(
    name="place_order",
    description=(
        "Show the exact preview to the user and wait for their explicit approval before calling. "
        "Place an order using the valid confirmation_id from that approved preview. "
        "For a high-value order, first call without a reconfirmation ID to get a challenge. "
        "Ask the user to confirm again, then send the same preview ID, the reconfirmation_id from the challenge, "
        "and high_value_confirmed=True."
    ),
)
async def place_order(
    confirmation_id: str,
    high_value_confirmed: bool = False,
    reconfirmation_id: Annotated[str | None, Field(max_length=36)] = None,
) -> PlaceOrderOutput:
    params = PlaceOrderInput(
        confirmation_id=confirmation_id,
        high_value_confirmed=high_value_confirmed,
        reconfirmation_id=reconfirmation_id,
    )
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.place_order(db, user, params)
    return output


@mcp.tool(
    name="track_order",
    description="Track the live status and history of an order owned by the authenticated user.",
)
async def track_order(order_id: str) -> TrackOrderOutput:
    params = TrackOrderInput(order_id=order_id)
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.track_order(db, user, params)
    return output


@mcp.tool(
    name="cancel_order",
    description="Cancel a PLACED or ACCEPTED order owned by the authenticated user.",
)
async def cancel_order(
    order_id: str,
    reason: str = "User requested cancellation",
) -> CancelOrderOutput:
    params = CancelOrderInput(order_id=order_id, reason=reason)
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.cancel_order(db, user, params)
    return output


# ---------------------------------------------------------------------------
# ASGI Bearer Auth Wrapper around MCPServer Streamable HTTP app
# ---------------------------------------------------------------------------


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
    allowed = origin in settings.cors_origin_list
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


class _MCPBearerAuthMiddleware:
    """Enforces per-request Bearer JWT authentication on `/mcp`."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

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
            async with AsyncSessionLocal() as db:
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


_cached_http_app: ASGIApp | None = None


def create_mcp_http_app() -> ASGIApp:
    """Return the authenticated Streamable HTTP ASGI app serving `/mcp`."""
    global _cached_http_app
    if _cached_http_app is None:
        settings = get_settings()
        hosts = [host.strip() for host in settings.mcp_allowed_hosts.split(",") if host.strip()]
        if settings.render_external_hostname:
            hosts.append(settings.render_external_hostname)
        origins = settings.cors_origin_list
        base = urlsplit(settings.app_base_url)
        if base.netloc:
            hosts.append(base.netloc)
            origins.append(f"{base.scheme}://{base.netloc}")
        if settings.app_env != "production":
            origins.extend(["http://localhost:*", "http://127.0.0.1:*"])
        _cached_http_app = _MCPBearerAuthMiddleware(
            mcp.streamable_http_app(
                streamable_http_path="/mcp",
                json_response=True,
                stateless_http=True,
                transport_security=TransportSecuritySettings(
                    enable_dns_rebinding_protection=True,
                    allowed_hosts=hosts,
                    allowed_origins=origins,
                ),
            )
        )
    return _cached_http_app


mcp_asgi_app: ASGIApp = create_mcp_http_app()
