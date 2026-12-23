"""Commerce filters, closed restaurant blocks, and simulator lifecycle tests."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import app
from app.db import session as db_session
from app.db.models import Order, Restaurant
from app.seed import seed_database
from app.commerce.service import compute_eta_min, haversine_km
from app.commerce import simulator
from app.commerce import helpers
from app.config import Settings


@pytest.mark.parametrize(("hours", "now", "expected"), [
    ("10:00-23:00", "2026-05-01T09:59:00+05:30", False),
    ("10:00-23:00", "2026-05-01T10:00:00+05:30", True),
    ("10:00-23:00", "2026-05-01T23:00:00+05:30", False),
    ("18:00-02:00", "2026-05-01T17:59:00+05:30", False),
    ("18:00-02:00", "2026-05-01T18:00:00+05:30", True),
    ("18:00-02:00", "2026-05-02T01:59:00+05:30", True),
    ("18:00-02:00", "2026-05-02T02:00:00+05:30", False),
])
def test_india_open_hours_clock_and_midnight(monkeypatch, hours, now, expected):
    monkeypatch.setattr(helpers, "get_settings", lambda: Settings(_env_file=None, enforce_open_hours=True))
    restaurant = Restaurant(is_open=True, open_hours=hours)
    assert helpers.restaurant_is_open(restaurant, datetime.fromisoformat(now)) is expected
    restaurant.is_open = False
    assert not helpers.restaurant_is_open(restaurant, datetime.fromisoformat(now))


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
async def test_order_simulator_progression_and_cancel_stop(client_db, monkeypatch):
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
        order = await db.get(Order, order_id)
        order.status = "PREPARING"
        order.status_history = list(order.status_history[:2])
        await db.commit()
    schedule = simulator.schedule_order_simulation
    monkeypatch.setattr(simulator, "schedule_order_simulation", lambda oid, uid: schedule(oid, uid, 0.05))
    await simulator.resume_pending_orders()
    resumed = list(simulator._active_tasks.values())
    assert resumed
    await asyncio.wait_for(asyncio.gather(*resumed), timeout=15)
    async with factory() as db:
        order = await db.get(Order, order_id)
        assert [event["status"] for event in order.status_history] == [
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


@pytest.mark.parametrize("suffix", ["", "/R001/menu"])
async def test_restaurant_queries_validate_diet_and_spice_ranges(client_db, suffix):
    client, _ = client_db
    auth = await eval_user(client)
    url = f"/api/restaurants{suffix}"
    assert (await client.get(url, params={"diet": "vegetarian"}, headers=auth)).status_code == 200
    assert (await client.get(url, params={"diet": "paleo"}, headers=auth)).status_code == 422
    assert (await client.get(url, params={"min_spice": 4, "max_spice": 1}, headers=auth)).status_code == 422


async def test_evening_hours_apply_to_add_preview_and_place(client_db, monkeypatch):
    client, factory = client_db
    issued = await client.post("/api/eval/token", json={"diet": "veg", "city": "Hyderabad"})
    auth = headers(issued.json()["token"])
    from app.db.models import Dish
    async with factory() as db:
        dish_id = await db.scalar(select(Dish.id).where(
            Dish.restaurant_id == "R010", Dish.is_veg.is_(True), Dish.in_stock.is_(True),
        ))
    assert dish_id
    from app.config import Settings
    monkeypatch.setattr(helpers, "get_settings", lambda: Settings(_env_file=None, enforce_open_hours=True))
    def set_time(iso):
        monkeypatch.setattr(helpers, "_current_time", lambda: datetime.fromisoformat(iso))

    async def add():
        return (await client.post("/api/cart/items", json={"dish_id": dish_id}, headers=auth)).json()

    async def preview():
        return (await client.post("/api/orders/preview", json={}, headers=auth)).json()

    set_time("2026-01-01T11:00:00+05:30")
    assert (await add())["error"]["code"] == "CLOSED_RESTAURANT"
    set_time("2026-01-01T19:00:00+05:30")
    assert (await add())["ok"]
    reviewed = await preview()
    assert reviewed["ok"]
    set_time("2026-01-01T11:00:00+05:30")
    assert (await preview())["error"]["code"] == "CLOSED_RESTAURANT"
    payload = {"confirmation_id": reviewed["confirmation_id"]}
    assert (await client.post("/api/orders/place", json=payload, headers=auth)).json()["error"]["code"] == "CLOSED_RESTAURANT"
    set_time("2026-01-01T19:00:00+05:30")
    assert (await client.post("/api/orders/place", json=payload, headers=auth)).json()["ok"]
