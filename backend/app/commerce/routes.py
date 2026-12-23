"""REST and SSE routes for catalog, cart, orders, and group orders."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, BeforeValidator, Field, ValidationError
from typing import Annotated
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user, get_user_from_token
from app.auth.rate_limit import ip_limit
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
    normalize_diet_value,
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


class GroupCheckoutBody(BaseModel):
    replace_existing: bool = False


def _public_group(view: GroupOrderView, *, host: bool = False) -> GroupOrderView:
    return view.model_copy(update={
        "host_user_id": view.host_user_id if host else None,
        "members": [
            {k: v for k, v in member.items() if k in {"name", "member_id", "is_host"}}
            for member in view.members
        ],
        "union_allergens": view.union_allergens if host else [],
    })


class AddGroupItemResponse(BaseModel):
    ok: bool
    group: GroupOrderView | None = None
    error: GuardrailError | None = None


def _query_filters(model, **kwargs):
    try:
        return model(**kwargs)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_context=False, include_url=False)) from exc


def _parse_allergens(values: list[str] | None) -> list[str]:
    if not values:
        return []
    parsed: list[str] = []
    for v in values:
        parsed.extend(part.strip() for part in v.split(",") if part.strip())
    return parsed


def _format_sse(event_name: str, data: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(jsonable_encoder(data))}\n\n"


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
    diet: Annotated[DietType | None, BeforeValidator(normalize_diet_value)] = None,
    max_price: float | None = Query(default=None, gt=0),
    max_total: float | None = Query(default=None, gt=0),
    quantity: int = Query(default=1, ge=1, le=20),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    max_eta_min: int | None = Query(default=None, gt=0),
    exclude_allergens: list[str] | None = Query(default=None),
    only_open: bool = True,
    limit: int = Query(default=8, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SearchRestaurantsOutput:
    params = _query_filters(SearchRestaurantsInput,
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
    diet: Annotated[DietType | None, BeforeValidator(normalize_diet_value)] = None,
    max_price: float | None = Query(default=None, gt=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    max_eta_min: int | None = Query(default=None, gt=0),
    exclude_allergens: list[str] | None = Query(default=None),
    limit: int = Query(default=15, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> GetMenuOutput:
    params = _query_filters(GetMenuInput,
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
    user: User = Depends(get_current_user),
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
    user: User = Depends(get_current_user),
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
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> GroupOrderView:
    view = await service.get_group_order(db, code)
    if view is None:
        raise HTTPException(status_code=404, detail=f"Group order '{code}' not found.")
    is_host = False
    if bearer := request.headers.get("authorization"):
        if bearer.lower().startswith("bearer "):
            try:
                user = await get_user_from_token(bearer[7:].strip(), db)
                is_host = user.id == view.host_user_id
            except HTTPException:
                pass
    return _public_group(view, host=is_host)


@router.get("/group/{code}/menu", response_model=GetMenuOutput)
async def get_group_menu(
    code: str,
    request: Request,
    query: str | None = None,
    member_token: str | None = Header(default=None, alias="X-Twiggy-Group-Session", max_length=128),
    limit: int = Query(default=25, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
) -> GetMenuOutput:
    group_view = await service.get_group_order(db, code)
    if group_view is None:
        raise HTTPException(status_code=404, detail=f"Group order '{code}' not found.")
    if not group_view.restaurant_id:
        return GetMenuOutput(dishes=[], total_dishes=0, blocked_note="Select a restaurant for this group first.")
    host_user = await db.get(User, group_view.host_user_id)
    if host_user is None:
        raise HTTPException(status_code=404, detail="Group host not found.")
    # Require either the host's Bearer token or a valid member session token.
    authorized = False
    if bearer := request.headers.get("authorization"):
        if bearer.lower().startswith("bearer "):
            try:
                u = await get_user_from_token(bearer[7:].strip(), db)
                authorized = u.id == host_user.id
            except HTTPException:
                pass
    if not authorized and member_token:
        import hashlib, hmac
        from app.db.models import GroupOrder
        digest = hashlib.sha256(member_token.encode()).hexdigest()
        group_row = (await db.execute(select(GroupOrder).where(GroupOrder.share_code == code.upper()))).scalar_one_or_none()
        if group_row is not None:
            authorized = any(
                hmac.compare_digest(m.get("session_hash", ""), digest) for m in (group_row.members or [])
            )
    if not authorized:
        raise HTTPException(status_code=403, detail="Join this group before browsing its menu.")
    proxy = User(
        id=host_user.id,
        email=host_user.email,
        password_hash="",
        name=host_user.name,
        city=host_user.city,
        address=host_user.address,
        lat=host_user.lat,
        lng=host_user.lng,
        diet=group_view.strictest_diet.value,
        allergens=list(group_view.union_allergens),
        budget=host_user.budget,
    )
    return await service.get_menu(
        db,
        proxy,
        GetMenuInput(restaurant_id=group_view.restaurant_id, query=query, limit=limit),
        profile_safe_only=True,
    )


@router.post("/group/{code}/join", response_model=GroupOrderView, dependencies=[Depends(ip_limit("group-join", 30))])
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
    return _public_group(view)


@router.post("/group/{code}/items", response_model=AddGroupItemResponse)
async def add_group_item(
    code: str,
    body: AddGroupItemBody,
    request: Request,
    member_token: str | None = Header(default=None, alias="X-Twiggy-Group-Session", max_length=128),
    db: AsyncSession = Depends(get_db),
) -> AddGroupItemResponse:
    host_user_id: str | None = None
    if bearer := request.headers.get("authorization"):
        if bearer.lower().startswith("bearer "):
            try:
                u = await get_user_from_token(bearer[7:].strip(), db)
                host_user_id = u.id
            except HTTPException:
                pass
    view, err = await service.add_group_item(
        db,
        code,
        dish_id=body.dish_id,
        quantity=body.quantity,
        added_by=body.added_by,
        member_session_token=member_token,
        host_user_id=host_user_id,
        require_membership=True,
    )
    if view is None and err and err.code == "NOT_FOUND":
        raise HTTPException(status_code=404, detail=err.message)
    if err and err.code == "UNAUTHORIZED_USER":
        raise HTTPException(status_code=403, detail=err.message)
    if err and err.code == "ALLERGEN_BLOCK":
        err = GuardrailError(code="ALLERGEN_BLOCK", message="The dish conflicts with a group allergy restriction.")
    public_view = _public_group(view) if view is not None else None
    return AddGroupItemResponse(ok=err is None, group=public_view, error=err)


@router.post("/group/{code}/checkout", response_model=AddToCartOutput)
async def checkout_group(
    code: str,
    body: GroupCheckoutBody | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AddToCartOutput:
    return await service.import_group_to_host_cart(db, user, code, replace_existing=bool(body and body.replace_existing))


@router.delete("/group/{code}/members/{member_id}", response_model=GroupOrderView)
async def remove_group_member(
    code: str, member_id: str,
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> GroupOrderView:
    try:
        return _public_group(await service.remove_group_member(db, user, code, member_id), host=True)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
