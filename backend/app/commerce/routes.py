"""REST and SSE routes for catalog, cart, orders, and group orders."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user, get_user_from_token
from app.commerce import service
from app.commerce.simulator import TERMINAL_STATUSES, broadcaster
from app.db.models import User
from app.db.session import AsyncSessionLocal, get_db
from app.schemas.contracts import (
    AddToCartInput,
    AddToCartOutput,
    CancelOrderInput,
    CancelOrderOutput,
    DietType,
    GetMenuInput,
    GetMenuOutput,
    GroupMemberJoin,
    GroupOrderView,
    GuardrailError,
    OrderRecord,
    PlaceOrderInput,
    PlaceOrderOutput,
    PreviewOrderInput,
    PreviewOrderOutput,
    SearchRestaurantsInput,
    SearchRestaurantsOutput,
    TrackOrderInput,
    TrackOrderOutput,
    ViewCartOutput,
)

router = APIRouter(prefix="/api", tags=["commerce"])


class UpdateCartItemBody(BaseModel):
    quantity: int = Field(ge=0, le=20)


class CancelOrderBody(BaseModel):
    reason: str = "User requested cancellation"


class CreateGroupBody(BaseModel):
    restaurant_id: str | None = None


class AddGroupItemBody(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=20)
    added_by: str = "guest"


class AddGroupItemResponse(BaseModel):
    ok: bool
    group: GroupOrderView | None = None
    error: GuardrailError | None = None


def _parse_allergens(values: list[str] | None) -> list[str]:
    if not values:
        return []
    parsed: list[str] = []
    for v in values:
        parsed.extend(part.strip() for part in v.split(",") if part.strip())
    return parsed


def _format_sse(event_name: str, data: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(data)}\n\n"


async def _get_sse_user(
    request: Request,
    token: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Authenticate SSE clients via Bearer header or `?token=` query param."""
    auth_header = request.headers.get("authorization", "")
    raw_token = ""
    if auth_header.lower().startswith("bearer "):
        raw_token = auth_header[7:].strip()
    elif token:
        raw_token = token.strip()
    if not raw_token:
        raise HTTPException(status_code=401, detail="Missing authentication token.")
    return await get_user_from_token(raw_token, db)


# ---------------------------------------------------------------------------
# Catalog & Menu
# ---------------------------------------------------------------------------


@router.get("/restaurants", response_model=SearchRestaurantsOutput)
async def list_restaurants(
    query: str | None = None,
    restaurant_query: str | None = None,
    dish_query: str | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    diet: DietType | None = None,
    max_price: float | None = Query(default=None, gt=0),
    max_total: float | None = Query(default=None, gt=0),
    quantity: int = Query(default=1, ge=1, le=20),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    max_eta_min: int | None = Query(default=None, gt=0),
    exclude_allergens: list[str] | None = Query(default=None),
    only_open: bool = False,
    limit: int = Query(default=8, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SearchRestaurantsOutput:
    params = SearchRestaurantsInput(
        query=query,
        restaurant_query=restaurant_query,
        dish_query=dish_query,
        city=city,
        cuisine=cuisine,
        diet=diet,
        max_price=max_price,
        max_total=max_total,
        quantity=quantity,
        min_rating=min_rating,
        min_spice=min_spice,
        max_spice=max_spice,
        max_eta_min=max_eta_min,
        exclude_allergens=_parse_allergens(exclude_allergens),
        only_open=only_open,
        limit=limit,
    )
    return await service.search_restaurants(db, user, params)


@router.get("/restaurants/{restaurant_id}/menu", response_model=GetMenuOutput)
async def restaurant_menu(
    restaurant_id: str,
    query: str | None = None,
    diet: DietType | None = None,
    max_price: float | None = Query(default=None, gt=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    max_eta_min: int | None = Query(default=None, gt=0),
    exclude_allergens: list[str] | None = Query(default=None),
    limit: int = Query(default=15, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> GetMenuOutput:
    params = GetMenuInput(
        restaurant_id=restaurant_id,
        query=query,
        diet=diet,
        max_price=max_price,
        min_spice=min_spice,
        max_spice=max_spice,
        max_eta_min=max_eta_min,
        exclude_allergens=_parse_allergens(exclude_allergens),
        limit=limit,
    )
    try:
        return await service.get_menu(db, user, params)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Cart
# ---------------------------------------------------------------------------


@router.get("/cart", response_model=ViewCartOutput)
async def get_cart(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ViewCartOutput:
    return await service.view_cart(db, user)


@router.post("/cart/items", response_model=AddToCartOutput)
async def add_cart_item(
    body: AddToCartInput,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AddToCartOutput:
    return await service.add_to_cart(db, user, body)


@router.patch("/cart/items/{dish_id}", response_model=AddToCartOutput)
async def update_cart_item(
    dish_id: str,
    body: UpdateCartItemBody,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AddToCartOutput:
    if body.quantity <= 0:
        view = await service.remove_from_cart(db, user, dish_id)
        return AddToCartOutput(ok=True, cart=view.cart, warning=view.cart.budget_warning)
    return await service.add_to_cart(
        db,
        user,
        AddToCartInput(dish_id=dish_id, quantity=body.quantity, set_exact_quantity=True),
    )


@router.delete("/cart/items/{dish_id}", response_model=ViewCartOutput)
async def delete_cart_item(
    dish_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ViewCartOutput:
    return await service.remove_from_cart(db, user, dish_id)


@router.delete("/cart", response_model=ViewCartOutput)
async def empty_cart(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ViewCartOutput:
    return await service.clear_cart(db, user)


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------


@router.post("/orders/preview", response_model=PreviewOrderOutput)
async def preview_order(
    body: PreviewOrderInput | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PreviewOrderOutput:
    return await service.preview_order(db, user, body or PreviewOrderInput())


@router.post("/orders/place", response_model=PlaceOrderOutput)
async def place_order(
    body: PlaceOrderInput,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PlaceOrderOutput:
    return await service.place_order(db, user, body)


@router.get("/orders", response_model=list[OrderRecord])
async def get_orders(
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[OrderRecord]:
    return await service.list_orders(db, user, limit=limit)


@router.get("/orders/{order_id}", response_model=TrackOrderOutput)
async def get_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TrackOrderOutput:
    return await service.track_order(db, user, TrackOrderInput(order_id=order_id))


@router.post("/orders/{order_id}/cancel", response_model=CancelOrderOutput)
async def cancel_order(
    order_id: str,
    body: CancelOrderBody | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CancelOrderOutput:
    reason = body.reason if body is not None else "User requested cancellation"
    return await service.cancel_order(db, user, CancelOrderInput(order_id=order_id, reason=reason))


# ---------------------------------------------------------------------------
# SSE Live Order Streams
# ---------------------------------------------------------------------------


@router.get("/orders/{order_id}/stream")
async def stream_order_status(
    order_id: str,
    request: Request,
    user: User = Depends(_get_sse_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    tracked = await service.track_order(db, user, TrackOrderInput(order_id=order_id))
    if not tracked.ok or tracked.order is None:
        code = 403 if tracked.error and tracked.error.code == "UNAUTHORIZED_USER" else 404
        detail = tracked.error.message if tracked.error else "Order not found."
        raise HTTPException(status_code=code, detail=detail)

    async def event_generator():
        queue = broadcaster.subscribe(user.id)
        try:
            async with AsyncSessionLocal() as stream_db:
                fresh = await service.track_order(stream_db, user, TrackOrderInput(order_id=order_id))
            initial = fresh.order if (fresh.ok and fresh.order is not None) else tracked.order
            yield _format_sse(
                "order_status",
                {
                    "event": "order_status",
                    "order_id": initial.id,
                    "restaurant_name": initial.restaurant_name,
                    "status": initial.status.value,
                    "eta_min": initial.eta_min,
                    "updated_at": initial.updated_at.isoformat(),
                    "status_history": initial.status_history,
                },
            )
            if initial.status.value in TERMINAL_STATUSES:
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if event.get("order_id") != order_id:
                    continue
                yield _format_sse(event.get("event", "order_status"), event)
                if event.get("status") in TERMINAL_STATUSES:
                    break
        finally:
            broadcaster.unsubscribe(user.id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/events/stream")
async def stream_user_events(
    request: Request,
    user: User = Depends(_get_sse_user),
) -> StreamingResponse:
    async def event_generator():
        queue = broadcaster.subscribe(user.id)
        try:
            yield _format_sse("connected", {"user_id": user.id})
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield _format_sse(event.get("event", "order_status"), event)
        finally:
            broadcaster.unsubscribe(user.id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Group Orders
# ---------------------------------------------------------------------------


@router.post("/group", response_model=GroupOrderView)
async def create_group(
    body: CreateGroupBody | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> GroupOrderView:
    try:
        return await service.create_group_order(
            db,
            user,
            restaurant_id=body.restaurant_id if body else None,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/group/{code}", response_model=GroupOrderView)
async def get_group(
    code: str,
    db: AsyncSession = Depends(get_db),
) -> GroupOrderView:
    view = await service.get_group_order(db, code)
    if view is None:
        raise HTTPException(status_code=404, detail=f"Group order '{code}' not found.")
    return view.model_copy(update={"host_user_id": None})


@router.post("/group/{code}/join", response_model=GroupOrderView)
async def join_group(
    code: str,
    body: GroupMemberJoin,
    db: AsyncSession = Depends(get_db),
) -> GroupOrderView:
    try:
        view = await service.join_group_order(db, code, body)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if view is None:
        raise HTTPException(status_code=404, detail=f"Group order '{code}' not found.")
    return view.model_copy(update={"host_user_id": None})


@router.post("/group/{code}/items", response_model=AddGroupItemResponse)
async def add_group_item(
    code: str,
    body: AddGroupItemBody,
    db: AsyncSession = Depends(get_db),
) -> AddGroupItemResponse:
    view, err = await service.add_group_item(
        db,
        code,
        dish_id=body.dish_id,
        quantity=body.quantity,
        added_by=body.added_by,
    )
    if view is None and err and err.code == "NOT_FOUND":
        raise HTTPException(status_code=404, detail=err.message)
    public_view = view.model_copy(update={"host_user_id": None}) if view is not None else None
    return AddGroupItemResponse(ok=err is None, group=public_view, error=err)


@router.post("/group/{code}/checkout", response_model=AddToCartOutput)
async def checkout_group(
    code: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AddToCartOutput:
    return await service.import_group_to_host_cart(db, user, code, replace_existing=True)
