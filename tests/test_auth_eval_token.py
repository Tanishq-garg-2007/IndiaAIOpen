"""Auth, eval-token, and user isolation tests against a temporary SQLite DB."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import app
from app.db.models import Base
from app.db import session as db_session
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
