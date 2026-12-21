"""Commerce filters, closed restaurant blocks, and simulator lifecycle tests."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import app
from app.db import session as db_session
from app.db.models import Base, Dish, Order, Restaurant
from app.seed import seed_database
from app.commerce.service import compute_eta_min, haversine_km
from app.commerce import simulator


@pytest.fixture
async def client_db(monkeypatch: pytest.MonkeyPatch):
    db_path = Path.cwd() / "tests" / "_tmp_commerce.sqlite3"
    db_path.unlink(missing_ok=True)
    engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(db_path)))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "engine", engine)
    monkeypatch.setattr(db_session, "AsyncSessionLocal", factory)
    monkeypatch.setattr(simulator, "AsyncSessionLocal", factory)
    await db_session.init_db()
    async with factory() as db:
        await seed_database(db, data_dir="data")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, factory
    await engine.dispose()
    db_path.unlink(missing_ok=True)


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def eval_user(client: AsyncClient, diet: str = "veg") -> dict:
    response = await client.post("/api/eval/token", json={"diet": diet, "city": "Bengaluru"})
    assert response.status_code == 200
    return headers(response.json()["token"])


@pytest.mark.asyncio
async def test_distance_and_eta_math():
    assert haversine_km(0, 0, 0, 0) == pytest.approx(0)
    one_degree_equator = haversine_km(0, 0, 0, 1)
    assert one_degree_equator == pytest.approx(111.19, abs=0.2)
    assert compute_eta_min(20, 0) == 25
    assert compute_eta_min(20, 8) == 52


@pytest.mark.asyncio
async def test_restaurant_filters(client_db):
    client, _ = client_db
    auth = await eval_user(client)
    base = "/api/restaurants?city=Bengaluru"
    checks = [
        ("cuisine=North%20Indian", lambda r: "north indian" in r["cuisine"].lower()),
        ("diet=jain", lambda r: True),
        ("max_price=150", lambda r: True),
        ("min_rating=4.2", lambda r: r["rating"] >= 4.2),
        ("max_spice=0", lambda r: True),
        ("exclude_allergens=peanut", lambda r: True),
        ("only_open=true", lambda r: r["is_open"]),
    ]
    for query, condition in checks:
        result = await client.get(f"{base}&{query}", headers=auth)
        assert result.status_code == 200, result.text
        payload = result.json()
        assert query.split("=")[0] in payload["applied_filters"]
        assert all(condition(restaurant) for restaurant in payload["restaurants"])


@pytest.mark.asyncio
async def test_closed_restaurant_blocks_cart_preview_and_checkout(client_db):
    client, factory = client_db
    auth = await eval_user(client)
    catalog = (await client.get("/api/restaurants?city=Bengaluru&only_open=true", headers=auth)).json()
    restaurant_id = catalog["restaurants"][0]["id"]
    menu = (await client.get(f"/api/restaurants/{restaurant_id}/menu?diet=veg", headers=auth)).json()
    dish_id = next(dish["id"] for dish in menu["dishes"] if dish["is_veg"])

    async with factory() as db:
        restaurant = await db.get(Restaurant, restaurant_id)
        assert restaurant is not None
        restaurant.is_open = False
        await db.commit()
    add = await client.post("/api/cart/items", headers=auth, json={"dish_id": dish_id})
    assert add.status_code == 200
    assert add.json()["ok"] is False
    assert add.json()["error"]["code"] == "CLOSED_RESTAURANT"

    async with factory() as db:
        restaurant = await db.get(Restaurant, restaurant_id)
        restaurant.is_open = True
        await db.commit()
    add = await client.post("/api/cart/items", headers=auth, json={"dish_id": dish_id})
    assert add.json()["ok"] is True
    preview = await client.post("/api/orders/preview", headers=auth, json={})
    assert preview.json()["ok"] is True

    async with factory() as db:
        restaurant = await db.get(Restaurant, restaurant_id)
        restaurant.is_open = False
        await db.commit()
    preview_closed = await client.post("/api/orders/preview", headers=auth, json={})
    assert preview_closed.json()["ok"] is False
    assert preview_closed.json()["error"]["code"] == "CLOSED_RESTAURANT"
    place_closed = await client.post(
        "/api/orders/place", headers=auth,
        json={"confirmation_id": preview.json()["confirmation_id"]},
    )
    assert place_closed.json()["ok"] is False
    assert place_closed.json()["error"]["code"] == "CLOSED_RESTAURANT"


@pytest.mark.asyncio
async def test_order_simulator_progression_and_cancel_stop(client_db):
    _, factory = client_db
    async with factory() as db:
        restaurant = (await db.execute(select(Restaurant).limit(1))).scalar_one()
        order = Order(
            user_id="sim-user", restaurant_id=restaurant.id, restaurant_name=restaurant.name,
            status="PLACED", items=[], total=10, delivery_address="Test",
        )
        db.add(order)
        await db.commit()
        order_id = order.id
    await simulator._simulate_order(order_id, "sim-user", 0.05)
    async with factory() as db:
        order = await db.get(Order, order_id)
        assert order.status == "DELIVERED"
        assert [item["status"] for item in order.status_history] == [
            "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"
        ]

    async with factory() as db:
        restaurant = (await db.execute(select(Restaurant).limit(1))).scalar_one()
        cancelled = Order(
            user_id="sim-user", restaurant_id=restaurant.id, restaurant_name=restaurant.name,
            status="PLACED", items=[], total=10, delivery_address="Test",
        )
        db.add(cancelled)
        await db.commit()
        cancelled_id = cancelled.id
    task = asyncio.create_task(simulator._simulate_order(cancelled_id, "sim-user", 0.05))
    await asyncio.sleep(0.01)
    async with factory() as db:
        cancelled = await db.get(Order, cancelled_id)
        cancelled.status = "CANCELLED"
        await db.commit()
    await task
    async with factory() as db:
        cancelled = await db.get(Order, cancelled_id)
        assert cancelled.status == "CANCELLED"
        assert cancelled.status_history == []
