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
            {"reply": "A suitable option is available.", "preview": {"cart": {"total": 250, "items": [{"allergens": [], "is_veg": True}]}}, "tool_trace": []},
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
