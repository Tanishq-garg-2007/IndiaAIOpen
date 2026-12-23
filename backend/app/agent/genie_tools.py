"""Project MCP tool results and summarize traces for the chat UI."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from app.guardrails.sanitizer import sanitize_text

MAX_RESTAURANTS_CONTEXT = 5
MAX_MENU_DISHES_CONTEXT = 8


@asynccontextmanager
async def _open_mcp_session(mcp_client: Any) -> AsyncIterator[Any]:
    """Use a single persistent MCP session when supported, while keeping simple mocks working."""
    open_fn = getattr(mcp_client, "open_session", None)
    if callable(open_fn):
        async with open_fn():
            yield mcp_client
    else:
        yield mcp_client


GUARDRAIL_ERROR_CODES = {
    "ALLERGEN_BLOCK",
    "DIET_BLOCK",
    "CLOSED_RESTAURANT",
    "BUDGET_WARNING",
    "ETA_LIMIT_EXCEEDED",
    "HIGH_VALUE_RECONFIRM_REQUIRED",
    "INVALID_CONFIRMATION",
    "EXPIRED_CONFIRMATION",
    "CART_MISMATCH",
    "UNAUTHORIZED_USER",
    "EMPTY_CART",
    "CANNOT_CANCEL",
    "QUANTITY_LIMIT",
}


def _truncate_tool_result(tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Compact & bound MCP tool payloads before feeding back to LLM (keeps prompt well under 7k ITPM)."""
    if tool_name == "search_restaurants" and isinstance(payload.get("restaurants"), list):
        return {
            "total": payload.get("total_found", len(payload["restaurants"])),
            "restaurants": [
                {
                    "id": r.get("id"),
                    "name": r.get("name"),
                    "cuisine": r.get("cuisine"),
                    "rating": r.get("rating"),
                    "eta": r.get("eta_min"),
                    "open": r.get("is_open"),
                    "avg": r.get("avg_price"),
                    **(
                        {
                            "matching_dishes": [
                                {
                                    "dish_id": d.get("dish_id") or d.get("id"),
                                    "name": d.get("name"),
                                    "price": d.get("price"),
                                    **({"estimated_total": d.get("estimated_total")} if d.get("estimated_total") is not None else {}),
                                    **({"eta_min": d.get("eta_min")} if d.get("eta_min") is not None else {}),
                                    "spice_level": d.get("spice_level"),
                                    "prep_time_min": d.get("prep_time_min"),
                                    "is_veg": d.get("is_veg"),
                                    "jain_friendly": d.get("jain_friendly"),
                                    "allergens": d.get("allergens") or [],
                                }
                                for d in r["matching_dishes"][:3]
                                if isinstance(d, dict)
                            ]
                        }
                        if isinstance(r.get("matching_dishes"), list) and r.get("matching_dishes")
                        else {}
                    ),
                }
                for r in payload["restaurants"][:MAX_RESTAURANTS_CONTEXT]
                if isinstance(r, dict)
            ],
        }
    if tool_name == "get_menu" and payload.get("ok") is not False and isinstance(payload.get("dishes"), list):
        rest = payload.get("restaurant") or {}
        return {
            "restaurant": {"id": rest.get("id"), "name": rest.get("name"), "open": rest.get("is_open")},
            "total": payload.get("total_dishes", len(payload["dishes"])),
            **({"blocked_note": payload["blocked_note"]} if payload.get("blocked_note") else {}),
            "dishes": [
                {
                    "id": d.get("id"),
                    "name": d.get("name"),
                    "price": d.get("price"),
                    "eta_min": d.get("eta_min"),
                    "veg": d.get("is_veg"),
                    "jain": d.get("jain_friendly"),
                    "egg": d.get("contains_egg"),
                    "spice": d.get("spice_level"),
                    "allergens": d.get("allergens") or [],
                    "stock": d.get("in_stock", True),
                }
                for d in payload["dishes"][:MAX_MENU_DISHES_CONTEXT]
                if isinstance(d, dict)
            ],
        }
    if tool_name in ("add_to_cart", "view_cart", "preview_order") and isinstance(payload.get("cart"), dict):
        cart = payload["cart"]
        out: dict[str, Any] = {
            "ok": payload.get("ok", True),
            "cart": {
                "restaurant": cart.get("restaurant_name"),
                "items": [
                    {"id": i.get("dish_id"), "name": i.get("dish_name"), "qty": i.get("quantity"), "total": i.get("line_total")}
                    for i in (cart.get("items") or [])
                    if isinstance(i, dict)
                ],
                "total": cart.get("total"),
                "eta": cart.get("eta_min"),
                **({"budget_warning": cart["budget_warning"]} if cart.get("budget_warning") else {}),
                **({"high_value_required": True} if cart.get("high_value_required") else {}),
            },
        }
        if payload.get("confirmation_id"):
            out["confirmation_id"] = payload["confirmation_id"]
        if payload.get("high_value_reconfirm_required"):
            out["high_value_reconfirm_required"] = True
        if payload.get("warnings"):
            out["warnings"] = payload["warnings"]
        if payload.get("error"):
            out["error"] = payload["error"]
        return out
    return payload


def _extract_guardrail_status(payload: dict[str, Any]) -> tuple[str, str | None]:
    err = payload.get("error")
    if isinstance(err, dict):
        code = str(err.get("code") or "")
        if code in GUARDRAIL_ERROR_CODES or payload.get("ok") is False:
            return "BLOCKED", code or "ERROR"
    if payload.get("ok") is False:
        return "BLOCKED", "ERROR"
    return "SAFE", None


def _summarize_tool_preview(tool_name: str, payload: dict[str, Any]) -> str:
    if payload.get("ok") is False and isinstance(payload.get("error"), dict):
        msg = str(payload["error"].get("message") or payload["error"].get("code") or "Blocked")
        cleaned, _ = sanitize_text(msg)
        return cleaned[:160]
    if tool_name == "search_restaurants":
        count = len(payload.get("restaurants") or [])
        names = ", ".join(r.get("name", "") for r in (payload.get("restaurants") or [])[:3])
        raw = f"{count} restaurants found" + (f": {names}" if names else "")
        cleaned, _ = sanitize_text(raw)
        return cleaned[:160]
    if tool_name == "get_menu":
        count = len(payload.get("dishes") or [])
        rname = (payload.get("restaurant") or {}).get("name", "")
        raw = f"{count} dishes from {rname}".strip()
        cleaned, _ = sanitize_text(raw)
        return cleaned[:160]
    if tool_name in ("add_to_cart", "view_cart"):
        cart = payload.get("cart") or {}
        items = cart.get("items") or []
        return f"{len(items)} item(s) in cart, total ₹{cart.get('total', 0)}"
    if tool_name == "preview_order":
        cart = payload.get("cart") or {}
        return f"Preview ready: ₹{cart.get('total', 0)}" + (
            " (high-value reconfirm required)" if payload.get("high_value_reconfirm_required") else ""
        )
    if tool_name in ("place_order", "track_order", "cancel_order"):
        order = payload.get("order") or {}
        return f"Order {str(order.get('id', ''))[:8]} status: {order.get('status', 'UNKNOWN')}"
    return "OK"
