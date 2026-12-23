"""REST checkout, order history and live order streams."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user
from app.commerce import service
from app.commerce.simulator import TERMINAL_STATUSES, broadcaster
from app.db.models import User
from app.db.session import AsyncSessionLocal, get_db
from app.schemas.contracts import (
    CancelOrderInput,
    CancelOrderOutput,
    OrderRecord,
    PlaceOrderInput,
    PlaceOrderOutput,
    PreviewOrderInput,
    PreviewOrderOutput,
    TrackOrderInput,
    TrackOrderOutput,
)

router = APIRouter()


class CancelOrderBody(BaseModel):
    reason: str = "User requested cancellation"


def _format_sse(event_name: str, data: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(jsonable_encoder(data))}\n\n"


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
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[OrderRecord]:
    return await service.list_orders(db, user, limit=limit, offset=offset)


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
