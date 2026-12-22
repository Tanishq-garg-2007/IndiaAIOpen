"""End-to-end MCP Streamable HTTP contract & isolation tests (no external API keys)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.commerce import service as commerce_service
from app.db import session as db_session_module
from app.db.models import Base, ConfirmationToken, Dish, Restaurant, User
from app.main import app
from app.mcp_server import server as mcp_server_module
from app.mcp_server.server import mcp
from app.seed import seed_database

EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def _parse_mcp_response(resp: httpx.Response) -> dict[str, Any]:
    """Decode a JSON-RPC response from Streamable HTTP (JSON or SSE frame)."""
    content_type = resp.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if raw:
                    return json.loads(raw)
        raise AssertionError(f"Empty SSE payload from /mcp: {resp.text!r}")
    return resp.json()


async def _mcp_rpc(
    client: httpx.AsyncClient,
    token: str | None,
    method: str,
    params: dict[str, Any] | None = None,
    req_id: int = 1,
) -> httpx.Response:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return await client.post("/mcp", headers=headers, json=payload)


async def _mcp_call_tool(
    client: httpx.AsyncClient,
    token: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    req_id: int = 1,
) -> tuple[dict[str, Any], bool]:
    """Call an MCP tool and return `(decoded_payload, is_error)`."""
    resp = await _mcp_rpc(
        client,
        token,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
        req_id=req_id,
    )
    assert resp.status_code == 200, f"HTTP {resp.status_code}: {resp.text}"
    body = _parse_mcp_response(resp)
    if "error" in body:
        return body["error"], True
    result = body["result"]
    is_error = bool(result.get("isError", result.get("is_error", False)))
    structured = result.get("structuredContent") or result.get("structured_content")
    if isinstance(structured, dict):
        # MCPServer may wrap dict output under {"result": {...}} or return directly.
        if "result" in structured and len(structured) == 1 and isinstance(structured["result"], dict):
            return structured["result"], is_error
        return structured, is_error
    content = result.get("content") or []
    if content and isinstance(content[0], dict) and content[0].get("type") == "text":
        text = content[0]["text"]
        try:
            return json.loads(text), is_error
        except json.JSONDecodeError:
            return {"raw_text": text}, is_error
    return result, is_error


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def _mcp_session_runtime():
    """Run MCPServer StreamableHTTPSessionManager in a single task across the module."""
    ready = asyncio.Event()
    stop = asyncio.Event()
    err: list[BaseException] = []

    async def _runner() -> None:
        try:
            async with mcp.session_manager.run():
                ready.set()
                await stop.wait()
        except BaseException as exc:  # pragma: no cover
            err.append(exc)
            ready.set()

    task = asyncio.create_task(_runner())
    await ready.wait()
    if err:
        raise err[0]
    try:
        yield
    finally:
        stop.set()
        await task


@pytest_asyncio.fixture()
async def mcp_client(tmp_path, monkeypatch, _mcp_session_runtime):
    """ASGI httpx client backed by an isolated temp SQLite DB and active MCP session manager."""
    db_file = tmp_path / "mcp_contract_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async def _override_get_db():
        async with session_factory() as session:
            yield session

    # Point both FastAPI routes and MCP tool handlers at the isolated temp DB.
    monkeypatch.setattr(db_session_module, "engine", engine)
    monkeypatch.setattr(db_session_module, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(mcp_server_module, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(commerce_service, "schedule_order_simulation", lambda *a, **kw: None)
    app.dependency_overrides[db_session_module.get_db] = _override_get_db

    async with session_factory() as seed_session:
        await seed_database(seed_session, data_dir=str(tmp_path / "no_external_data"))

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
    finally:
        app.dependency_overrides.pop(db_session_module.get_db, None)
        await engine.dispose()


async def _eval_token(
    client: httpx.AsyncClient,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: float = 1500.0,
) -> tuple[str, str]:
    resp = await client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "budget": budget,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data.get("token")
    assert data.get("user_id")
    return data["token"], data["user_id"]


async def _seed_mcp_edges() -> None:
    async with mcp_server_module.AsyncSessionLocal() as db:
        db.add(Restaurant(
            id="edge-kitchen", name="Edge Kitchen", city="Bengaluru", cuisine="Indian",
            description="EDGE_RESTAURANT_FREE_TEXT",
        ))
        await db.flush()
        db.add_all([
            Dish(id="edge-rice", restaurant_id="edge-kitchen", name="Lemon Rice", price=100,
                 description="EDGE_MENU_FREE_TEXT"),
            Dish(id="edge-nuts", restaurant_id="edge-kitchen", name="Kaju Rice", price=100, allergens=["cashew"]),
            Dish(id="edge-meat", restaurant_id="edge-kitchen", name="Chicken Rice", price=100, is_veg=False),
            Dish(id="edge-feast", restaurant_id="edge-kitchen", name="Catering Feast", price=2100),
        ])
        await db.commit()


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("diet", "DIET_BLOCK"),
        ("allergens", "ALLERGEN_BLOCK"),
        ("prep_time", "ETA_LIMIT_EXCEEDED"),
        ("budget", "BUDGET_WARNING"),
        ("location", "CART_MISMATCH"),
    ],
)
async def test_mcp_placement_rechecks_approved_policy(mcp_client, change, expected):
    await _seed_mcp_edges()
    token, user_id = await _eval_token(mcp_client, diet="nonveg")
    async with mcp_server_module.AsyncSessionLocal() as db:
        dish = await db.get(Dish, "edge-rice")
        dish.jain_friendly = True
        await db.commit()

    added, _ = await _mcp_call_tool(mcp_client, token, "add_to_cart", {
        "dish_id": "edge-rice", "diet": "jain", "exclude_allergens": ["soy"], "max_eta_min": 45,
    })
    assert added["ok"]
    preview, _ = await _mcp_call_tool(mcp_client, token, "preview_order")
    assert preview["ok"]
    confirmation_id = preview["confirmation_id"]

    async with mcp_server_module.AsyncSessionLocal() as db:
        dish = await db.get(Dish, "edge-rice")
        user = await db.get(User, user_id)
        if change == "diet":
            dish.jain_friendly = False
        elif change == "allergens":
            dish.allergens = ["soy"]
        elif change == "prep_time":
            # Approving up to 45 minutes does not approve a deterioration of the shown quote.
            dish.prep_time_min += 1
        elif change == "budget":
            user.budget = 120
        else:
            user.lat += 0.01
        await db.commit()

    result, is_error = await _mcp_call_tool(mcp_client, token, "place_order", {
        "confirmation_id": confirmation_id,
    })
    assert not is_error and not result["ok"] and result["order"] is None
    assert result["error"]["code"] == expected
    async with mcp_server_module.AsyncSessionLocal() as db:
        saved = await db.get(ConfirmationToken, confirmation_id)
        assert not saved.used and not saved.reconfirmation_requested


async def test_mcp_preview_requires_an_address_with_saved_coordinates(mcp_client):
    await _seed_mcp_edges()
    token, _ = await _eval_token(mcp_client)
    added, _ = await _mcp_call_tool(mcp_client, token, "add_to_cart", {"dish_id": "edge-rice"})
    assert added["ok"]
    preview, _ = await _mcp_call_tool(mcp_client, token, "preview_order", {"address": "Another street"})
    assert not preview["ok"] and preview["confirmation_id"] is None
    assert preview["error"]["code"] == "DELIVERY_ADDRESS_UNVERIFIED"


async def test_json_confirmation_uses_only_the_preview_delivered_by_that_chat_stream(mcp_client, monkeypatch):
    from app.agent import mcp_client as agent_mcp
    from app.config import Settings

    monkeypatch.setattr(agent_mcp, "get_settings", lambda: Settings(_env_file=None, mcp_in_process=True))
    await _seed_mcp_edges()
    token, _ = await _eval_token(mcp_client)
    headers = {"Authorization": f"Bearer {token}"}
    added, _ = await _mcp_call_tool(mcp_client, token, "add_to_cart", {"dish_id": "edge-rice"})
    assert added["ok"]
    streamed = await mcp_client.post("/api/chat/stream", headers=headers, json={
        "message": "Preview my cart", "conversation_id": "reviewed-chat",
    })
    assert streamed.status_code == 200
    frames = [frame for frame in streamed.text.split("\n\n") if frame.startswith("event: preview\n")]
    assert len(frames) == 1
    approval_id = json.loads(frames[0].split("data: ", 1)[1])["confirmation_id"]

    other_chat = await mcp_client.post("/api/chat", headers=headers, json={
        "message": "Yes", "conversation_id": "different-chat", "confirmation_id": approval_id,
    })
    assert other_chat.status_code == 200 and other_chat.json()["order"] is None
    assert not other_chat.json()["tool_trace"]
    approved = await mcp_client.post("/api/chat", headers=headers, json={
        "message": "Yes", "conversation_id": "reviewed-chat",
    })
    assert approved.status_code == 200 and approved.json()["order"]
    assert approved.json()["tool_trace"][0]["arguments"]["confirmation_id"] == approval_id


async def test_mcp_budget_caps_full_cart_and_stays_with_cart(mcp_client: httpx.AsyncClient):
    await _seed_mcp_edges()
    token, _ = await _eval_token(mcp_client, budget=250)

    search, protocol_error = await _mcp_call_tool(mcp_client, token, "search_restaurants", {
        "restaurant_query": "Edge Kitchen", "quantity": 3, "max_total": 1000, "max_price": 100,
    })
    assert not protocol_error
    assert not any(row["matching_dishes"] for row in search["restaurants"])

    added, protocol_error = await _mcp_call_tool(
        mcp_client, token, "add_to_cart", {"dish_id": "edge-rice", "quantity": 2},
    )
    assert not protocol_error and added["ok"]
    assert added["cart"]["total"] == 250
    blocked, protocol_error = await _mcp_call_tool(
        mcp_client, token, "add_to_cart", {"dish_id": "edge-rice", "max_total": 1000},
    )
    assert not protocol_error and not blocked["ok"]
    assert blocked["error"]["details"]["max_total"] == 250
    cart, _ = await _mcp_call_tool(mcp_client, token, "view_cart")
    assert cart["cart"]["items"][0]["quantity"] == 2
    assert cart["cart"]["total"] == 250
    lower_preview, _ = await _mcp_call_tool(mcp_client, token, "preview_order", {"budget_override": 249.99})
    assert not lower_preview["ok"] and lower_preview["confirmation_id"] is None

    tightened, _ = await _mcp_call_tool(mcp_client, token, "add_to_cart", {
        "dish_id": "edge-rice", "quantity": 1, "set_exact_quantity": True, "max_total": 150,
    })
    assert tightened["ok"] and tightened["cart"]["max_total"] == 150
    blocked, _ = await _mcp_call_tool(mcp_client, token, "add_to_cart", {"dish_id": "edge-rice"})
    assert not blocked["ok"] and blocked["error"]["details"]["max_total"] == 150
    preview, _ = await _mcp_call_tool(mcp_client, token, "preview_order", {"budget_override": 400})
    assert preview["ok"] and preview["cart"]["max_total"] == 150
    placed, _ = await _mcp_call_tool(
        mcp_client, token, "place_order", {"confirmation_id": preview["confirmation_id"]},
    )
    assert placed["ok"]
    new_cart, _ = await _mcp_call_tool(
        mcp_client, token, "add_to_cart", {"dish_id": "edge-rice", "quantity": 2},
    )
    assert new_cart["ok"] and new_cart["cart"]["max_total"] == 250


async def test_mcp_checkout_rechecks_a_lowered_profile_budget(mcp_client: httpx.AsyncClient):
    await _seed_mcp_edges()
    token, _ = await _eval_token(mcp_client, budget=500)
    added, _ = await _mcp_call_tool(mcp_client, token, "add_to_cart", {"dish_id": "edge-rice", "quantity": 2})
    assert added["ok"]
    preview, _ = await _mcp_call_tool(mcp_client, token, "preview_order")
    assert preview["ok"]

    headers = {"Authorization": f"Bearer {token}"}
    changed = await mcp_client.put("/api/auth/profile", headers=headers, json={"budget": 200})
    assert changed.status_code == 200
    placed, _ = await _mcp_call_tool(
        mcp_client, token, "place_order", {"confirmation_id": preview["confirmation_id"]},
    )
    assert not placed["ok"] and placed["order"] is None
    assert placed["error"]["details"]["max_total"] == 200
    blocked_preview, _ = await _mcp_call_tool(mcp_client, token, "preview_order", {"budget_override": 1000})
    assert not blocked_preview["ok"] and blocked_preview["confirmation_id"] is None
    assert (await mcp_client.get("/api/orders", headers=headers)).json() == []


async def test_mcp_high_value_requires_two_distinct_steps(mcp_client: httpx.AsyncClient):
    await _seed_mcp_edges()
    token, _ = await _eval_token(mcp_client, budget=3000)
    added, _ = await _mcp_call_tool(mcp_client, token, "add_to_cart", {"dish_id": "edge-feast"})
    assert added["ok"]
    preview, _ = await _mcp_call_tool(mcp_client, token, "preview_order")
    assert preview["ok"] and preview["high_value_reconfirm_required"]

    confirm = {"confirmation_id": preview["confirmation_id"], "high_value_confirmed": True}
    for _ in range(2):
        early, protocol_error = await _mcp_call_tool(mcp_client, token, "place_order", confirm)
        assert not protocol_error and not early["ok"] and early["order"] is None
        assert early["error"]["code"] == "HIGH_VALUE_RECONFIRM_REQUIRED"
        assert early["error"]["details"]["reconfirmation_requested"] is False

    first, _ = await _mcp_call_tool(mcp_client, token, "place_order", {**confirm, "high_value_confirmed": False})
    assert not first["ok"] and first["error"]["details"]["reconfirmation_requested"] is True
    cart, _ = await _mcp_call_tool(mcp_client, token, "view_cart")
    assert cart["reconfirmation_requested"]

    replacement, _ = await _mcp_call_tool(mcp_client, token, "preview_order")
    assert replacement["ok"] and replacement["confirmation_id"] != confirm["confirmation_id"]
    stale, _ = await _mcp_call_tool(mcp_client, token, "place_order", confirm)
    assert not stale["ok"] and stale["error"]["code"] == "INVALID_CONFIRMATION"
    confirm["confirmation_id"] = replacement["confirmation_id"]
    premature, _ = await _mcp_call_tool(mcp_client, token, "place_order", confirm)
    assert not premature["ok"] and premature["error"]["details"]["reconfirmation_requested"] is False
    challenged, _ = await _mcp_call_tool(mcp_client, token, "place_order", {**confirm, "high_value_confirmed": False})
    assert not challenged["ok"]
    placed, _ = await _mcp_call_tool(mcp_client, token, "place_order", confirm)
    assert placed["ok"] and placed["order"]["status"] == "PLACED"


async def test_mcp_catalog_filters_profile_and_omits_description_text(mcp_client: httpx.AsyncClient):
    await _seed_mcp_edges()
    token, _ = await _eval_token(mcp_client, budget=300, allergens=["Ｔｒｅｅ‑Ｎｕｔ"])
    menu, protocol_error = await _mcp_call_tool(mcp_client, token, "get_menu", {"restaurant_id": "edge-kitchen"})
    assert not protocol_error and menu["ok"]
    assert {dish["id"] for dish in menu["dishes"]} == {"edge-rice", "edge-feast"}
    assert "EDGE_MENU_FREE_TEXT" not in json.dumps(menu)
    assert "EDGE_RESTAURANT_FREE_TEXT" not in json.dumps(menu)
    search, _ = await _mcp_call_tool(mcp_client, token, "search_restaurants", {"restaurant_query": "Edge Kitchen"})
    assert [dish["dish_id"] for dish in search["restaurants"][0]["matching_dishes"]] == ["edge-rice"]
    assert "EDGE_RESTAURANT_FREE_TEXT" not in json.dumps(search)
    for dish_id, code in (("edge-nuts", "ALLERGEN_BLOCK"), ("edge-meat", "DIET_BLOCK")):
        result, _ = await _mcp_call_tool(mcp_client, token, "add_to_cart", {"dish_id": dish_id})
        assert not result["ok"] and result["error"]["code"] == code


@pytest.mark.asyncio
async def test_eval_token_and_unauthenticated_mcp_401(mcp_client: httpx.AsyncClient):
    token, user_id = await _eval_token(mcp_client, diet="jain", allergens=["peanut"], city="Mumbai")
    assert isinstance(token, str) and len(token) > 20
    assert isinstance(user_id, str) and len(user_id) > 0

    no_auth = await _mcp_rpc(mcp_client, None, "tools/list")
    assert no_auth.status_code == 401

    bad_auth = await _mcp_rpc(mcp_client, "not-a-valid-jwt", "tools/list")
    assert bad_auth.status_code == 401


@pytest.mark.asyncio
async def test_mcp_tools_list_exact_eight_typed_tools(mcp_client: httpx.AsyncClient):
    token, _ = await _eval_token(mcp_client)
    resp = await _mcp_rpc(mcp_client, token, "tools/list", {})
    assert resp.status_code == 200, resp.text
    body = _parse_mcp_response(resp)
    tools = body["result"]["tools"]
    names = {t["name"] for t in tools}
    assert names == EXPECTED_TOOLS
    for tool in tools:
        schema = tool.get("inputSchema")
        assert isinstance(schema, dict)
        assert schema.get("type") == "object"
        assert "properties" in schema
        output_schema = tool.get("outputSchema")
        assert isinstance(output_schema, dict)
        assert "properties" in output_schema
        assert output_schema["properties"].keys() != {"result"}


@pytest.mark.asyncio
async def test_mcp_full_happy_path_and_cross_user_isolation(mcp_client: httpx.AsyncClient):
    token_a, user_a = await _eval_token(mcp_client, diet="veg", city="Bengaluru", budget=2000.0)
    token_b, user_b = await _eval_token(mcp_client, diet="veg", city="Bengaluru", budget=2000.0)
    assert user_a != user_b

    # 1. search_restaurants
    search, is_err = await _mcp_call_tool(
        mcp_client, token_a, "search_restaurants", {"city": "Bengaluru", "only_open": True, "limit": 5}, req_id=1
    )
    assert not is_err
    assert search["restaurants"], "Expected open Bengaluru restaurants"
    restaurant_id = search["restaurants"][0]["id"]

    # 2. get_menu
    menu, is_err = await _mcp_call_tool(
        mcp_client, token_a, "get_menu", {"restaurant_id": restaurant_id, "diet": "veg", "limit": 15}, req_id=2
    )
    assert not is_err
    dishes = [d for d in menu["dishes"] if d["in_stock"] and d["price"] <= 400.0]
    assert dishes, "Expected in-stock veg dish"
    dish_id = dishes[0]["id"]

    # 3. add_to_cart
    added, is_err = await _mcp_call_tool(
        mcp_client, token_a, "add_to_cart", {"dish_id": dish_id, "quantity": 1}, req_id=3
    )
    assert not is_err and added["ok"] is True

    # 4. view_cart
    viewed, is_err = await _mcp_call_tool(mcp_client, token_a, "view_cart", {}, req_id=4)
    assert not is_err
    assert len(viewed["cart"]["items"]) == 1

    # 5. preview_order
    preview, is_err = await _mcp_call_tool(mcp_client, token_a, "preview_order", {}, req_id=5)
    assert not is_err and preview["ok"] is True
    confirmation_id = preview["confirmation_id"]
    assert confirmation_id

    # Cross-user check: user_b cannot reuse user_a's confirmation_id
    await _mcp_call_tool(mcp_client, token_b, "add_to_cart", {"dish_id": dish_id, "quantity": 1}, req_id=6)
    hijack_place, is_err = await _mcp_call_tool(
        mcp_client, token_b, "place_order", {"confirmation_id": confirmation_id}, req_id=7
    )
    assert not is_err
    assert hijack_place["ok"] is False
    assert hijack_place["error"]["code"] == "UNAUTHORIZED_USER"

    # 6. place_order (user_a)
    placed, is_err = await _mcp_call_tool(
        mcp_client, token_a, "place_order", {"confirmation_id": confirmation_id}, req_id=8
    )
    assert not is_err and placed["ok"] is True
    order_id = placed["order"]["id"]
    assert placed["order"]["status"] == "PLACED"

    # 7. track_order (user_a ok, user_b blocked)
    tracked_a, is_err = await _mcp_call_tool(
        mcp_client, token_a, "track_order", {"order_id": order_id}, req_id=9
    )
    assert not is_err and tracked_a["ok"] is True
    assert tracked_a["order"]["id"] == order_id

    tracked_b, is_err = await _mcp_call_tool(
        mcp_client, token_b, "track_order", {"order_id": order_id}, req_id=10
    )
    assert not is_err and tracked_b["ok"] is False
    assert tracked_b["error"]["code"] in {"UNAUTHORIZED_USER", "NOT_FOUND"}

    # Cross-user cancel blocked for user_b
    cancelled_b, is_err = await _mcp_call_tool(
        mcp_client, token_b, "cancel_order", {"order_id": order_id, "reason": "hijack"}, req_id=11
    )
    assert not is_err and cancelled_b["ok"] is False
    assert cancelled_b["error"]["code"] in {"UNAUTHORIZED_USER", "NOT_FOUND"}

    # 8. cancel_order (user_a ok)
    cancelled_a, is_err = await _mcp_call_tool(
        mcp_client, token_a, "cancel_order", {"order_id": order_id, "reason": "Testing cancel"}, req_id=12
    )
    assert not is_err and cancelled_a["ok"] is True
    assert cancelled_a["order"]["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_mcp_place_order_rejected_without_confirmation_or_after_cart_change(
    mcp_client: httpx.AsyncClient,
):
    token, _ = await _eval_token(mcp_client, diet="veg", city="Delhi", budget=2000.0)
    search, _ = await _mcp_call_tool(
        mcp_client, token, "search_restaurants", {"city": "Delhi", "only_open": True, "limit": 3}, req_id=1
    )
    menu, _ = await _mcp_call_tool(
        mcp_client, token, "get_menu", {"restaurant_id": search["restaurants"][0]["id"], "diet": "veg"}, req_id=2
    )
    dish_id = next(d["id"] for d in menu["dishes"] if d["in_stock"])
    added, _ = await _mcp_call_tool(mcp_client, token, "add_to_cart", {"dish_id": dish_id, "quantity": 1}, req_id=3)
    assert added["ok"] is True

    # Missing confirmation_id -> rejected (either JSON-RPC/tool validation error or ok=False)
    missing_res, is_err = await _mcp_call_tool(mcp_client, token, "place_order", {}, req_id=4)
    assert is_err or missing_res.get("ok") is False

    # Empty confirmation_id -> INVALID_CONFIRMATION
    empty_res, is_err = await _mcp_call_tool(
        mcp_client, token, "place_order", {"confirmation_id": ""}, req_id=5
    )
    assert not is_err and empty_res["ok"] is False
    assert empty_res["error"]["code"] == "INVALID_CONFIRMATION"

    # Preview then mutate cart -> CART_MISMATCH
    preview, _ = await _mcp_call_tool(mcp_client, token, "preview_order", {}, req_id=6)
    cid = preview["confirmation_id"]
    await _mcp_call_tool(
        mcp_client, token, "add_to_cart", {"dish_id": dish_id, "quantity": 2, "set_exact_quantity": True}, req_id=7
    )
    stale_res, is_err = await _mcp_call_tool(
        mcp_client, token, "place_order", {"confirmation_id": cid}, req_id=8
    )
    assert not is_err and stale_res["ok"] is False
    assert stale_res["error"]["code"] == "CART_MISMATCH"
