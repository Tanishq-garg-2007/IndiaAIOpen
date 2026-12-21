"""In-memory SSE broadcaster and async order lifecycle simulator."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update

from app.config import get_settings
from app.db.models import Order
from app.db.session import AsyncSessionLocal
from app.schemas.contracts import OrderStatus

logger = logging.getLogger(__name__)

STATUS_PROGRESSION: tuple[tuple[OrderStatus, str], ...] = (
    (OrderStatus.ACCEPTED, "Restaurant accepted your order."),
    (OrderStatus.PREPARING, "Kitchen is preparing your order."),
    (OrderStatus.OUT_FOR_DELIVERY, "Delivery partner is on the way."),
    (OrderStatus.DELIVERED, "Order delivered. Enjoy your meal!"),
)

TERMINAL_STATUSES = {OrderStatus.DELIVERED.value, OrderStatus.CANCELLED.value}


class OrderBroadcaster:
    """In-memory per-user pub/sub broadcaster for Server-Sent Events."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}

    def subscribe(self, user_id: str, maxsize: int = 100) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        self._subscribers.setdefault(user_id, set()).add(queue)
        return queue

    def unsubscribe(self, user_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        queues = self._subscribers.get(user_id)
        if not queues:
            return
        queues.discard(queue)
        if not queues:
            self._subscribers.pop(user_id, None)

    def publish(self, user_id: str, event: dict[str, Any]) -> None:
        queues = list(self._subscribers.get(user_id, ()))
        for queue in queues:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                logger.debug("Dropping SSE event for user %s due to full queue", user_id)


broadcaster = OrderBroadcaster()
_active_tasks: set[asyncio.Task[Any]] = set()


async def _simulate_order(order_id: str, user_id: str, step_seconds: float) -> None:
    try:
        for next_status, note in STATUS_PROGRESSION:
            await asyncio.sleep(max(0.05, step_seconds))
            async with AsyncSessionLocal() as db:
                result = await db.execute(
                    select(
                        Order.status,
                        Order.status_history,
                        Order.restaurant_name,
                        Order.eta_min,
                    ).where(Order.id == order_id)
                )
                row = result.one_or_none()
                if row is None or row.status in TERMINAL_STATUSES:
                    return

                now = datetime.now(timezone.utc)
                history = list(row.status_history or [])
                history.append(
                    {
                        "status": next_status.value,
                        "timestamp": now.isoformat(),
                        "note": note,
                    }
                )
                upd = await db.execute(
                    update(Order)
                    .where(
                        Order.id == order_id,
                        Order.status == row.status,
                        Order.status.notin_(TERMINAL_STATUSES),
                    )
                    .values(
                        status=next_status.value,
                        status_history=history,
                        updated_at=now,
                    )
                )
                await db.commit()
                if upd.rowcount != 1:
                    return

                broadcaster.publish(
                    user_id,
                    {
                        "event": "order_status",
                        "order_id": order_id,
                        "restaurant_name": row.restaurant_name,
                        "status": next_status.value,
                        "eta_min": row.eta_min,
                        "updated_at": now.isoformat(),
                        "note": note,
                        "status_history": history,
                    },
                )
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception("Order simulation failed for order_id=%s", order_id)


def schedule_order_simulation(
    order_id: str,
    user_id: str,
    step_seconds: float | None = None,
) -> asyncio.Task[Any]:
    """Spawn background simulation advancing an order through its lifecycle."""
    delay = (
        float(step_seconds)
        if step_seconds is not None
        else float(get_settings().simulator_step_seconds)
    )
    task = asyncio.create_task(_simulate_order(order_id, user_id, delay))
    _active_tasks.add(task)
    task.add_done_callback(_active_tasks.discard)
    return task
