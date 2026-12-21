"""Zero-cost Genie turn tests using a workspace-local SQLite DB and mocked MCP/LLM."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent import genie
from app.agent.llm_router import LLMResult, ToolCallData
from app.commerce import service
from app.db.models import Base, Dish, Restaurant, User
from app.schemas.contracts import AddToCartInput, PlaceOrderInput, PreviewOrderInput

TEST_TMP = Path(__file__).parent / ".tmp_multi_turn"


@pytest_asyncio.fixture
async def workspace_db():
    TEST_TMP.mkdir(exist_ok=True)
    path = TEST_TMP / f"{uuid.uuid4().hex}.sqlite3"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        user = User(id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@test.local", password_hash="x", name="Test", diet="veg", allergens=[], budget=5000)
        restaurant = Restaurant(id=str(uuid.uuid4()), name="Test Kitchen", city="Bengaluru", cuisine="Indian", is_open=True, prep_time_min=15, avg_price=500, lat=12.97, lng=77.59)
        dish = Dish(id=str(uuid.uuid4()), restaurant_id=restaurant.id, name="Paneer meal", category="Main", price=600, is_veg=True, jain_friendly=True, contains_egg=False, allergens=[], in_stock=True, prep_time_min=15)
        db.add_all([user, restaurant, dish])
        await db.commit()
        yield factory, user.id, restaurant.id, dish.id
    await engine.dispose()
    path.unlink(missing_ok=True)
    try:
        TEST_TMP.rmdir()
    except OSError:
        pass


class FakeMCP:
    def __init__(self, user_id: str, db_factory):
        self.user_id, self.db_factory = user_id, db_factory
    async def list_tools(self):
        return [{"name": name, "inputSchema": {"type": "object", "properties": {}}} for name in ("add_to_cart", "view_cart", "preview_order", "place_order")]
    async def call_tool(self, name, arguments=None):
        async with self.db_factory() as db:
            user = await db.get(User, self.user_id)
            args = arguments or {}
            if name == "add_to_cart":
                out = await service.add_to_cart(db, user, AddToCartInput(**args))
            elif name == "view_cart":
                out = await service.view_cart(db, user)
            elif name == "preview_order":
                out = await service.preview_order(db, user, PreviewOrderInput(**args))
            elif name == "place_order":
                out = await service.place_order(db, user, PlaceOrderInput(**args))
            else:
                raise AssertionError(name)
            return out.model_dump(mode="json"), 0.1


class ScriptedRouter:
    def __init__(self):
        self.next_call = None
        self.next_text = None
    async def complete(self, *_args, **_kwargs):
        call, self.next_call = self.next_call, None
        if call:
            return LLMResult(tool_calls=[ToolCallData(id="mock-call", name=call[0], arguments=json.dumps(call[1]))])
        text, self.next_text = self.next_text, None
        return LLMResult(content=text or "Done.")


async def _turn(agent, factory, user_id, message, *, confirmation_id=None, high_value_confirmed=False):
    async with factory() as db:
        user = await db.get(User, user_id)
        return await agent.run_turn(db=db, user=user, message=message, confirmation_id=confirmation_id,
                                    high_value_confirmed=high_value_confirmed, persist_telemetry=False)


@pytest.mark.asyncio
async def test_ambiguous_prompt_asks_once_without_order(workspace_db, monkeypatch):
    factory, user_id, _rid, _did = workspace_db
    router = ScriptedRouter()
    router.next_text = "What dish or cuisine would you like?"
    agent = genie.GenieAgent(router)
    monkeypatch.setattr(genie, "TwiggyMCPClient", lambda **_kw: FakeMCP(user_id, factory))
    # A vague request gets a clarifying response; any attempted placement is gated to preview.
    result = await _turn(agent, factory, user_id, "I'm hungry")
    assert "?" in result["reply"]
    assert all(t["tool"] != "place_order" for t in result["tool_trace"])


@pytest.mark.asyncio
async def test_multi_turn_cart_edit_preview_and_confirmation(workspace_db, monkeypatch):
    factory, user_id, _rid, dish_id = workspace_db
    router = ScriptedRouter()
    agent = genie.GenieAgent(router)
    monkeypatch.setattr(genie, "TwiggyMCPClient", lambda **_kw: FakeMCP(user_id, factory))

    router.next_call = ("add_to_cart", {"dish_id": dish_id, "quantity": 1})
    first = await _turn(agent, factory, user_id, "Add one paneer meal")
    assert first["tool_trace"][0]["tool"] == "add_to_cart"
    router.next_call = ("add_to_cart", {"dish_id": dish_id, "quantity": 2, "set_exact_quantity": True})
    edited = await _turn(agent, factory, user_id, "make it two")
    assert edited["tool_trace"][0]["arguments"]["set_exact_quantity"] is True
    router.next_call = ("preview_order", {})
    preview = await _turn(agent, factory, user_id, "preview order")
    cid = preview["preview"]["confirmation_id"]
    assert cid
    assert preview["preview"]["cart"]["items"][0]["quantity"] == 2
    denied = await _turn(agent, factory, user_id, "yes, confirm", confirmation_id=cid)
    # Normal value orders are accepted on the first explicit confirmation.
    assert denied["order"] is not None


@pytest.mark.asyncio
async def test_high_value_confirmation_needs_second_explicit_flag(workspace_db, monkeypatch):
    factory, user_id, _rid, dish_id = workspace_db
    router = ScriptedRouter()
    agent = genie.GenieAgent(router)
    monkeypatch.setattr(genie, "TwiggyMCPClient", lambda **_kw: FakeMCP(user_id, factory))
    async with factory() as db:
        user = await db.get(User, user_id)
        await service.add_to_cart(db, user, AddToCartInput(dish_id=dish_id, quantity=5))
        preview = await service.preview_order(db, user, PreviewOrderInput())
        assert preview.high_value_reconfirm_required and preview.confirmation_id
        token_id = preview.confirmation_id
    first = await _turn(agent, factory, user_id, "yes", confirmation_id=token_id)
    assert first["order"] is None
    async with factory() as db:
        from app.db.models import ConfirmationToken
        token = await db.get(ConfirmationToken, token_id)
        assert token is not None and token.used is False
    second = await _turn(agent, factory, user_id, "yes, I explicitly approve the high value order",
                         confirmation_id=token_id, high_value_confirmed=True)
    assert second["order"] is not None
