"""Auth, eval-token, and user isolation tests against a temporary SQLite DB."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import app
from app.auth import routes as auth_routes
from app.auth import rate_limit
from app.auth.security import decode_access_token
from app.config import Settings
from app.db import session as db_session
from app.db.models import Base
from app.seed import seed_database


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch):
    db_path = Path.cwd() / "tests" / "_tmp_auth.sqlite3"
    db_path.unlink(missing_ok=True)
    engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(db_path)))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "engine", engine)
    monkeypatch.setattr(db_session, "AsyncSessionLocal", factory)
    await db_session.init_db()
    async with factory() as db:
        await seed_database(db, data_dir="data")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as test_client:
        yield test_client
    await engine.dispose()
    db_path.unlink(missing_ok=True)


async def signup(client: AsyncClient, email: str, name: str = "Test User") -> dict:
    response = await client.post(
        "/api/auth/signup",
        json={"email": email, "password": "correct horse", "name": name},
    )
    assert response.status_code == 201, response.text
    return response.json()


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_production_startup_requires_an_explicit_strong_secret():
    for secret in ("", "short", "dev-secret-change-in-production-32-bytes"):
        with pytest.raises(RuntimeError, match="Production requires"):
            Settings(_env_file=None, app_env="production", jwt_secret=secret).validate_startup()
    with pytest.raises(RuntimeError, match="PostgreSQL"):
        Settings(_env_file=None, app_env="production", jwt_secret="test-only-" * 5).validate_startup()
    Settings(_env_file=None, app_env="production", jwt_secret="test-only-" * 5,
             database_url="postgresql+asyncpg://user@localhost/judge").validate_startup()


@pytest.mark.asyncio
async def test_legacy_checkout_schema_is_upgraded_idempotently(tmp_path, monkeypatch):
    engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(tmp_path / "legacy.db")))
    additions = {
        "users": "cart_restrictions",
        "chat_conversations": "checkout_offer",
        "confirmation_tokens": "checkout_policy",
    }
    monkeypatch.setattr(db_session, "engine", engine)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            for table, column in additions.items():
                await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        await db_session.init_db()
        await db_session.init_db()
        async with engine.connect() as conn:
            for table, column in additions.items():
                columns = await conn.run_sync(lambda c: inspect(c).get_columns(table))
                assert column in {item["name"] for item in columns}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_production_eval_token_is_opt_in_and_short_lived(client, monkeypatch):
    settings = Settings(_env_file=None, app_env="production", enable_eval_tokens=None,
                        eval_token_expire_minutes=15)
    monkeypatch.setattr(auth_routes, "get_settings", lambda: settings)
    profile = {"diet": "veg", "allergens": [], "city": "Pune", "budget": 400}
    denied = await client.post("/api/eval/token", json=profile)
    assert denied.status_code == 404
    settings.enable_eval_tokens = True
    issued = await client.post("/api/eval/token", json=profile)
    assert issued.status_code == 200
    claims = decode_access_token(issued.json()["token"])
    assert claims["exp"] - claims["iat"] == 15 * 60
    assert (await client.get("/api/auth/me", headers=auth(issued.json()["token"]))).status_code == 200


@pytest.mark.asyncio
async def test_public_login_throttle_and_private_telemetry(client, monkeypatch):
    monkeypatch.setattr(rate_limit, "_counts", {})
    monkeypatch.setattr(rate_limit, "monotonic", lambda: 120.0)
    for attempt in range(12):
        failed = await client.post(
            "/api/auth/login",
            headers={"X-Forwarded-For": f"192.0.2.{attempt + 1}"},
            json={"email": f"absent{attempt}@test.example", "password": "wrong"},
        )
        assert failed.status_code == 401
    throttled = await client.post("/api/auth/login", json={"email": "absent@test.example", "password": "wrong"})
    assert throttled.status_code == 429 and "retry-after" in throttled.headers
    assert (await client.get("/api/telemetry/summary")).status_code == 401


@pytest.mark.asyncio
async def test_unsupported_location_and_unknown_allergen_are_rejected(client):
    profile = {"diet": "veg", "allergens": [], "city": "Kolkata", "budget": 500}
    assert (await client.post("/api/eval/token", json=profile)).status_code == 422
    profile.update({"city": "Mumbai", "allergens": ["unknown-sulfite and dairy"]})
    resp = await client.post("/api/eval/token", json=profile)
    assert resp.status_code == 200, resp.text
    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {resp.json()['token']}"})
    assert me.status_code == 200
    assert "unknown sulfite" in me.json()["allergens"] and "dairy" in me.json()["allergens"]


@pytest.mark.asyncio
async def test_signup_address_and_order_stream_reject_url_bearer(client):
    created = await client.post("/api/auth/signup", json={
        "email": "example@example.test", "password": "correct horse", "address": "29 Test Street, Bengaluru",
    })
    assert created.status_code == 201
    token = created.json()["token"]
    assert (await client.get("/api/auth/me", headers=auth(token))).json()["address"] == "29 Test Street, Bengaluru"
    rejected = await client.get("/api/orders/nonexistent/stream", params={"token": token})
    assert rejected.status_code == 401


@pytest.mark.asyncio
async def test_signup_login_profile_and_duplicate(client: AsyncClient):
    created = await signup(client, "person@example.test")
    duplicate = await client.post(
        "/api/auth/signup", json={"email": "person@example.test", "password": "correct horse"}
    )
    assert duplicate.status_code == 409

    logged_in = await client.post(
        "/api/auth/login", json={"email": "person@example.test", "password": "correct horse"}
    )
    assert logged_in.status_code == 200
    bad_login = await client.post(
        "/api/auth/login", json={"email": "person@example.test", "password": "wrong pass"}
    )
    assert bad_login.status_code == 401

    headers = auth(created["token"])
    me = await client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "person@example.test"
    updated = await client.put(
        "/api/auth/profile",
        headers=headers,
        json={"name": "Updated", "diet": "jain", "allergens": [" Peanuts ", "peanuts"], "budget": 750},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Updated"
    assert updated.json()["diet"] == "jain"
    assert updated.json()["allergens"] == ["peanut"]
    assert updated.json()["budget"] == 750


@pytest.mark.asyncio
async def test_eval_token_preserves_exact_preferences_and_authenticates_cart(client: AsyncClient):
    response = await client.post(
        "/api/eval/token",
        json={"diet": "jain", "allergens": ["peanut", "dairy"], "city": "Pune", "budget": 321.5},
    )
    assert response.status_code == 200
    headers = auth(response.json()["token"])
    profile = await client.get("/api/auth/me", headers=headers)
    assert profile.status_code == 200
    assert {key: profile.json()[key] for key in ("diet", "allergens", "city", "budget")} == {
        "diet": "jain", "allergens": ["dairy", "peanut"], "city": "Pune", "budget": 321.5
    }
    cart = await client.get("/api/cart", headers=headers)
    assert cart.status_code == 200
    assert cart.json()["cart"]["user_id"] == profile.json()["id"]


@pytest.mark.asyncio
async def test_users_have_isolated_carts_and_orders(client: AsyncClient):
    first, second = await signup(client, "first@example.test"), await signup(client, "second@example.test")
    first_headers, second_headers = auth(first["token"]), auth(second["token"])
    restaurants = (await client.get("/api/restaurants", headers=first_headers)).json()["restaurants"]
    menu = (await client.get(
        f"/api/restaurants/{restaurants[0]['id']}/menu?diet=veg", headers=first_headers
    )).json()
    dish_id = menu["dishes"][0]["id"]
    added = await client.post("/api/cart/items", headers=first_headers, json={"dish_id": dish_id})
    assert added.status_code == 200 and added.json()["ok"]
    own_cart = (await client.get("/api/cart", headers=first_headers)).json()["cart"]
    other_cart = (await client.get("/api/cart", headers=second_headers)).json()["cart"]
    assert len(own_cart["items"]) == 1
    assert other_cart["items"] == []
    preview = await client.post("/api/orders/preview", headers=first_headers, json={})
    assert preview.json()["ok"] is True
    placed = await client.post(
        "/api/orders/place", headers=first_headers,
        json={"confirmation_id": preview.json()["confirmation_id"]},
    )
    assert placed.json()["ok"] is True
    first_orders = (await client.get("/api/orders", headers=first_headers)).json()
    assert len(first_orders) == 1
    assert (await client.get("/api/orders", headers=second_headers)).json() == []
    assert (await client.get("/api/orders", headers=second_headers)).json() == []
