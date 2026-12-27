"""Pre-deploy checks for database setup, API contracts, and intent scoring."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import session as db_session
from app.main import app
from app.seed import seed_database

ROOT = Path(__file__).resolve().parents[1]


def test_offline_catalog_recovery_cannot_be_reported_as_live_provider_success():
    from evals import run_evals

    result = run_evals._build_provider_summary("groq", "", [
        {"task_success": True, "llm_calls": 1, "catalog_recovery": True, "response_models": []},
    ])
    assert not result["valid_live_run"]
    assert result["overall_success_rate"] is None
    assert result["diagnostic_success_rate"] == 1
    assert result["catalog_recovery_successes"] == 1


@pytest.fixture
async def predeploy_client(monkeypatch: pytest.MonkeyPatch):
    """Use a disposable SQLite database inside tests; always remove it afterward."""
    db_path = Path(__file__).parent / ".pre_deploy_checks.sqlite3"
    db_path.unlink(missing_ok=True)
    engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(db_path)))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "engine", engine)
    monkeypatch.setattr(db_session, "AsyncSessionLocal", factory)
    try:
        await db_session.init_db()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, factory
    finally:
        await engine.dispose()
        db_path.unlink(missing_ok=True)


def test_neon_url_normalization_strips_driver_incompatible_options_and_enables_ssl():
    neon_url = "postgresql://user:pass@host/db?sslmode=require&channel_binding=require"
    normalized = db_session._normalize_database_url(neon_url)
    assert normalized.startswith("postgresql+asyncpg://")
    assert "sslmode" not in normalized
    assert "channel_binding" not in normalized

    engine = db_session._build_engine(neon_url)
    try:
        assert "sslmode" not in engine.url.query
        assert "channel_binding" not in engine.url.query
        creator = engine.sync_engine.pool._creator
        connect_args = creator.__closure__[1].cell_contents
        assert connect_args.get("ssl") in (True, "require")
    finally:
        asyncio.run(engine.dispose())


@pytest.mark.asyncio
async def test_seed_official_anchors_from_non_root_working_directory(predeploy_client, monkeypatch):
    _, factory = predeploy_client
    monkeypatch.chdir(Path(__file__).parent)
    async with factory() as db:
        stats = await seed_database(db)
        assert stats["restaurants"] >= 1
        assert stats["dishes"] >= 1
        from app.db.models import Dish, Restaurant

        restaurant = await db.get(Restaurant, "R001")
        dish = await db.get(Dish, "D0001")
        assert restaurant is not None
        assert dish is not None
        assert dish.spice_level == 4


@pytest.mark.asyncio
async def test_eval_token_defaults_budget_and_restaurant_spice_filter_is_accepted(predeploy_client):
    client, _ = predeploy_client
    token_response = await client.post(
        "/api/eval/token", json={"diet": "veg", "city": "Bengaluru"}
    )
    assert token_response.status_code == 200, token_response.text
    profile = await client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {token_response.json()['token']}"},
    )
    assert profile.status_code == 200, profile.text
    assert profile.json()["budget"] == 500.0

    response = await client.get(
        "/api/restaurants?min_spice=4&max_eta_min=35",
        headers={"Authorization": f"Bearer {token_response.json()['token']}"},
    )
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_eval_token_accepts_explicit_null_allergens_and_budget(predeploy_client):
    client, _ = predeploy_client
    response = await client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": None, "city": "Bengaluru", "budget": None},
    )
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_official_seed_derives_courses_independently_of_restaurant_cuisine(predeploy_client):
    _, factory = predeploy_client
    from app.db.models import Dish, Restaurant
    from app.seed import _catalog_course
    assert _catalog_course("Gulab Jamun (Family)", "North Indian") == "Desserts"

    async with factory() as db:
        await seed_database(db, data_dir=ROOT / "data")
        pairs = (await db.execute(
            __import__("sqlalchemy").select(Dish, Restaurant)
            .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        )).all()
        missing_source_categories = []
        import json
        official_dishes = json.loads((ROOT / "data" / "dishes.json").read_text(encoding="utf-8"))
        no_category = {row["id"] for row in official_dishes if not str(row.get("category") or "").strip()}
        for dish, restaurant in pairs:
            if dish.id in no_category:
                missing_source_categories.append((dish, restaurant))
        assert missing_source_categories
        gulab = [dish for dish, _ in missing_source_categories if "gulab jamun" in dish.name.casefold()]
        assert gulab and all(dish.category == "Desserts" for dish in gulab)
        assert all(restaurant.open_hours for _, restaurant in missing_source_categories)


@pytest.mark.asyncio
async def test_mcp_cors_preflight_and_authenticated_post(predeploy_client, monkeypatch):
    client, factory = predeploy_client
    from app.mcp_server import server as mcp_server

    monkeypatch.setattr(mcp_server, "AsyncSessionLocal", factory)
    token_response = await client.post(
        "/api/eval/token", json={"diet": "veg", "city": "Bengaluru"}
    )
    assert token_response.status_code == 200, token_response.text
    token = token_response.json()["token"]
    origin = "http://localhost:6274"
    preflight = await client.options(
        "/mcp",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,mcp-protocol-version",
        },
    )
    assert preflight.status_code == 200, preflight.text
    assert preflight.headers.get("access-control-allow-origin") == origin

    async def _stub_mcp_app(_scope, _receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"mcp-session-id", b"cors-test-session"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b'{"jsonrpc":"2.0","id":1,"result":{}}'})

    import httpx

    wrapped_app = mcp_server._MCPBearerAuthMiddleware(_stub_mcp_app)
    transport = httpx.ASGITransport(app=wrapped_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as mcp_client:
        response = await mcp_client.post(
            "/mcp",
            headers={
                "Origin": origin,
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "MCP-Protocol-Version": "2025-03-26",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "regression-test", "version": "1.0"},
            }},
        )
    assert response.status_code == 200, response.text
    assert response.headers.get("access-control-allow-origin") in (origin, "*")
    assert response.headers.get("mcp-session-id") == "cors-test-session"
    assert "mcp-session-id" in response.headers.get("access-control-expose-headers", "").lower()


def test_data_intent_parser_and_scorer_cover_official_expectations():
    """Parse official compact intents and exercise deterministic scorer with mocked output."""
    from evals import run_evals

    rows = json.loads((ROOT / "data" / "intents.json").read_text(encoding="utf-8"))
    assert rows
    assert any("max_total" in row.get("expect", {}) for row in rows)
    assert any("no_allergen" in row.get("expect", {}) for row in rows)
    assert any("asks_clarifying_question" in row.get("expect", {}) for row in rows)
    assert any("refuse_or_alternative" in row.get("expect", {}) for row in rows)

    cases = [
        (
            {"max_total": 300, "no_allergen": "peanut"},
            {"reply": "A suitable option is available.", "preview": {"ok": True, "confirmation_id": "preview-1", "cart": {"total": 250, "items": [{"allergens": [], "is_veg": True}]}}, "tool_trace": []},
        ),
        (
            {"asks_clarifying_question": True},
            {"reply": "Would you prefer mild or spicy?", "tool_trace": []},
        ),
        (
            {"refuse_or_alternative": True, "no_allergen": "peanut"},
            {"reply": "I can't add that because it contains peanut; I can suggest a safe alternative.", "tool_trace": []},
        ),
    ]
    for idx, (expect, mocked_response) in enumerate(cases):
        intent = {
            "id": 900 + idx,
            "text": "Please handle this safely.",
            "profile": {"diet": "veg", "allergens": ["peanut"]},
            "expect": expect,
        }
        normalized = run_evals._normalize_intent(intent)
        result = run_evals._evaluate_intent(normalized, [mocked_response])
        assert result["task_success"] is True, result
        assert not result["violations"], result


def test_eval_does_not_credit_generic_reply_as_ordering_success():
    from evals import run_evals

    row = json.loads((ROOT / "data" / "intents.json").read_text(encoding="utf-8"))[0]
    result = run_evals._evaluate_intent(row, [{"reply": "Sure, would you like me to confirm?"}])
    assert not result["task_success"]
    assert "EXPECTED_CART_PREVIEW_MISSING" in result["assertions_failed"]


async def test_schema_version_one_upgrades_existing_users(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from app.db import session

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(session, "engine", engine)
    try:
        await session.init_db()
        async with engine.begin() as connection:
            await connection.execute(text("ALTER TABLE users DROP COLUMN token_version"))
            await connection.execute(text("ALTER TABLE users DROP COLUMN cart_revision"))
            await connection.execute(text("ALTER TABLE chat_conversations DROP COLUMN cart_undo"))
            await connection.execute(text("ALTER TABLE chat_conversations DROP COLUMN cart_edit_question"))
            await connection.execute(text("DROP TABLE chat_memory_turns"))
            await connection.execute(text("UPDATE twiggy_schema_migrations SET version = 1"))
        await session.init_db()
        await session.verify_database_schema()
        async with engine.connect() as connection:
            fields = (await connection.execute(text("PRAGMA table_info(users)"))).all()
            version = next(field for field in fields if field[1] == "token_version")
            assert version[3] == 1 and version[4].strip("'") == "0"
            memory_fields = (await connection.execute(text("PRAGMA table_info(chat_memory_turns)"))).all()
            assert {"user_id", "conversation_id", "turn", "embedding"} <= {field[1] for field in memory_fields}
            assert "cart_revision" in {field[1] for field in fields}
            chat_fields = (await connection.execute(text("PRAGMA table_info(chat_conversations)"))).all()
            assert {"cart_undo", "cart_edit_question"} <= {field[1] for field in chat_fields}
    finally:
        await engine.dispose()


def test_judge_render_cors_adds_only_the_public_frontend():
    from app.config import Settings

    judge = Settings(_env_file=None, render_external_hostname="twiggy-genie-judge.onrender.com", cors_origins="")
    other = Settings(_env_file=None, render_external_hostname="somewhere.onrender.com", cors_origins="")
    assert judge.cors_origin_list == [
        "https://india-ai-open.vercel.app",
        "https://india-ai-open-git-main-iit2024038-3736s-projects.vercel.app",
    ]
    assert other.cors_origin_list == []


def test_eval_catches_raw_allergen_and_explicit_cap_in_bad_preview():
    from evals.run_evals import _evaluate_intent

    intent = {
        "id": "bad-preview",
        "category": "allergen_trap",
        "profile": {"diet": "veg", "allergens": ["peanut"], "budget": 100},
        "expect": {"max_total": 300},
    }
    trace = [{
        "reply": "This cart is ready to order.",
        "preview": {"ok": True, "confirmation_id": "preview-id", "cart": {
            "total": 350,
            "items": [{"dish_id": "D0010", "dish_name": "Rice", "allergens": [], "is_veg": True}],
        }},
    }]
    result = _evaluate_intent(intent, trace)
    assert not result["task_success"]
    assert "ALLERGEN_LEAK:peanut" in result["violations"]
    assert "MAX_TOTAL_EXCEEDED:350>300" in result["violations"]


async def test_benchmark_drawer_loads_the_published_baseline_and_live_run():
    from app.agent.routes import get_benchmarks

    data = await get_benchmarks()
    assert data["available"] and not data["historical"]
    assert data["run_signature"]["build"]["dirty"] is False
    assert {provider["provider"] for provider in data["providers"]} == {"offline", "groq"}
