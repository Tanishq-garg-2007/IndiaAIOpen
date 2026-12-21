"""Twiggy AI Commerce — Authenticated Streamable HTTP MCP Server.

Exposes the 8 strictly-typed commerce tools over `/mcp` using the official
Model Context Protocol Python SDK (`FastMCP`, stateless Streamable HTTP with
JSON responses) and enforces per-request Bearer JWT authentication.
"""

from __future__ import annotations

import contextvars
import json
import logging
from typing import Annotated, Any

from fastapi import HTTPException
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth.security import get_user_from_token
from app.commerce import service as commerce_service
from app.db.models import User
from app.db.session import AsyncSessionLocal
from app.guardrails.sanitizer import sanitize_text
from app.schemas.contracts import (
    AddToCartInput,
    CancelOrderInput,
    DietType,
    GetMenuInput,
    PlaceOrderInput,
    PreviewOrderInput,
    SearchRestaurantsInput,
    TrackOrderInput,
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


def _cap_description(obj: dict[str, Any], max_len: int = 160) -> None:
    """Keep sanitized untrusted descriptions compact (<=160 chars) for MCP clients."""
    desc = obj.get("description_untrusted")
    if isinstance(desc, str):
        cleaned, sanitized = sanitize_text(desc)
        if sanitized:
            obj["injection_sanitized"] = True
        if len(cleaned) > max_len:
            cleaned = cleaned[: max_len - 3].rstrip() + "..."
        obj["description_untrusted"] = cleaned


@mcp.tool(
    name="search_restaurants",
    description=(
        "Search restaurants by query, dish_query, city, cuisine, diet, max price, min rating, "
        "min/max spice, max ETA, excluded allergens, and open status. Returns up to 3 compact "
        "safe in-stock matching_dishes per restaurant with sanitized descriptions."
    ),
)
async def search_restaurants(
    query: str | None = None,
    dish_query: str | None = None,
    include_matching_dishes: bool = True,
    city: str | None = None,
    cuisine: str | None = None,
    diet: DietType | None = None,
    max_price: Annotated[float | None, Field(gt=0)] = None,
    min_rating: Annotated[float | None, Field(ge=0, le=5)] = None,
    max_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
    min_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
    max_eta_min: Annotated[int | None, Field(gt=0)] = None,
    exclude_allergens: list[str] | None = None,
    only_open: bool = False,
    limit: Annotated[int, Field(ge=1, le=50)] = 10,
) -> dict[str, Any]:
    params = SearchRestaurantsInput(
        query=query,
        dish_query=dish_query,
        include_matching_dishes=include_matching_dishes,
        city=city,
        cuisine=cuisine,
        diet=diet,
        max_price=max_price,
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
    payload = output.model_dump(mode="json")
    for rest in payload.get("restaurants", ()):
        _cap_description(rest)
        matching = rest.get("matching_dishes")
        if isinstance(matching, list):
            capped_matching = matching[:3]
            for dish in capped_matching:
                if isinstance(dish, dict):
                    if isinstance(dish.get("name"), str):
                        cleaned_name, name_san = sanitize_text(dish["name"])
                        dish["name"] = cleaned_name
                        if name_san:
                            dish["injection_sanitized"] = True
                    _cap_description(dish)
                    if isinstance(dish.get("description"), str):
                        cleaned_desc, desc_san = sanitize_text(dish["description"])
                        if len(cleaned_desc) > 160:
                            cleaned_desc = cleaned_desc[:157].rstrip() + "..."
                        dish["description"] = cleaned_desc
                        if desc_san:
                            dish["injection_sanitized"] = True
            rest["matching_dishes"] = capped_matching
    return payload


@mcp.tool(
    name="get_menu",
    description=(
        "Fetch a restaurant's sanitized menu filtered by optional search query, diet, "
        "max price, min/max spice level, and excluded allergens."
    ),
)
async def get_menu(
    restaurant_id: str,
    query: str | None = None,
    diet: DietType | None = None,
    max_price: Annotated[float | None, Field(gt=0)] = None,
    max_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
    min_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
    exclude_allergens: list[str] | None = None,
    limit: Annotated[int, Field(ge=1, le=50)] = 25,
) -> dict[str, Any]:
    params = GetMenuInput(
        restaurant_id=restaurant_id,
        query=query,
        diet=diet,
        max_price=max_price,
        max_spice=max_spice,
        min_spice=min_spice,
        exclude_allergens=exclude_allergens or [],
        limit=limit,
    )
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.get_menu(db, user, params)
    payload = output.model_dump(mode="json")
    if isinstance(payload.get("restaurant"), dict):
        _cap_description(payload["restaurant"])
    for dish in payload.get("dishes", ()):
        _cap_description(dish)
    return payload


@mcp.tool(
    name="add_to_cart",
    description=(
        "Add a dish to the authenticated user's cart. Enforces deterministic code-level "
        "guardrails for allergens, diet, open restaurant status, stock, and single-restaurant carts."
    ),
)
async def add_to_cart(
    dish_id: str,
    quantity: Annotated[int, Field(ge=1, le=20)] = 1,
    replace_existing: bool = False,
    set_exact_quantity: bool = False,
) -> dict[str, Any]:
    params = AddToCartInput(
        dish_id=dish_id,
        quantity=quantity,
        replace_existing=replace_existing,
        set_exact_quantity=set_exact_quantity,
    )
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.add_to_cart(db, user, params)
    return output.model_dump(mode="json")


@mcp.tool(
    name="view_cart",
    description="Return the authenticated user's current cart, totals, ETA, and warnings.",
)
async def view_cart() -> dict[str, Any]:
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.view_cart(db, user)
    return output.model_dump(mode="json")


@mcp.tool(
    name="preview_order",
    description=(
        "Re-validate the user's cart against safety guardrails and issue a single-use "
        "confirmation_id bound to the exact cart hash before placing an order."
    ),
)
async def preview_order(
    address: str | None = None,
    budget_override: Annotated[float | None, Field(gt=0)] = None,
) -> dict[str, Any]:
    params = PreviewOrderInput(
        address=address,
        budget_override=budget_override,
    )
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.preview_order(db, user, params)
    return output.model_dump(mode="json")


@mcp.tool(
    name="place_order",
    description=(
        "Place an order using a valid confirmation_id returned by preview_order. "
        "Orders above the high-value threshold require high_value_confirmed=True."
    ),
)
async def place_order(
    confirmation_id: str,
    high_value_confirmed: bool = False,
) -> dict[str, Any]:
    params = PlaceOrderInput(
        confirmation_id=confirmation_id,
        high_value_confirmed=high_value_confirmed,
    )
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.place_order(db, user, params)
    return output.model_dump(mode="json")


@mcp.tool(
    name="track_order",
    description="Track the live status and history of an order owned by the authenticated user.",
)
async def track_order(order_id: str) -> dict[str, Any]:
    params = TrackOrderInput(order_id=order_id)
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.track_order(db, user, params)
    return output.model_dump(mode="json")


@mcp.tool(
    name="cancel_order",
    description="Cancel a PLACED or ACCEPTED order owned by the authenticated user.",
)
async def cancel_order(
    order_id: str,
    reason: str = "User requested cancellation",
) -> dict[str, Any]:
    params = CancelOrderInput(order_id=order_id, reason=reason)
    async with AsyncSessionLocal() as db:
        user = await _load_authenticated_user(db)
        output = await commerce_service.cancel_order(db, user, params)
    return output.model_dump(mode="json")


# ---------------------------------------------------------------------------
# ASGI Bearer Auth Wrapper around FastMCP Streamable HTTP app
# ---------------------------------------------------------------------------


_CORS_HEADERS: list[tuple[bytes, bytes]] = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-methods", b"GET, POST, DELETE, OPTIONS"),
    (
        b"access-control-allow-headers",
        b"Authorization, Content-Type, mcp-session-id, mcp-protocol-version",
    ),
    (b"access-control-expose-headers", b"mcp-session-id"),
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

        # Allow CORS / MCP Inspector preflight requests without auth.
        if scope.get("method", "").upper() == "OPTIONS":
            await send(
                {
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [(b"allow", b"GET, POST, DELETE, OPTIONS"), *_CORS_HEADERS],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        token = _extract_bearer_token(scope)
        if not token:
            await _send_json(
                send,
                401,
                {"detail": "Missing or malformed Authorization Bearer token"},
                extra_headers=_CORS_HEADERS,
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
                extra_headers=_CORS_HEADERS,
            )
            return
        except ValueError as exc:
            await _send_json(send, 401, {"detail": str(exc)}, extra_headers=_CORS_HEADERS)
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
                extra_headers=_CORS_HEADERS,
            )
            return

        reset_token = _current_user_id.set(user.id)
        try:
            await self.app(scope, receive, send)
        finally:
            _current_user_id.reset(reset_token)


_cached_http_app: ASGIApp | None = None


def create_mcp_http_app() -> ASGIApp:
    """Return the authenticated Streamable HTTP ASGI app serving `/mcp`."""
    global _cached_http_app
    if _cached_http_app is None:
        _cached_http_app = _MCPBearerAuthMiddleware(
            mcp.streamable_http_app(
                streamable_http_path="/mcp",
                json_response=True,
                stateless_http=True,
                transport_security=TransportSecuritySettings(
                    enable_dns_rebinding_protection=False,
                ),
            )
        )
    return _cached_http_app


mcp_asgi_app: ASGIApp = create_mcp_http_app()
