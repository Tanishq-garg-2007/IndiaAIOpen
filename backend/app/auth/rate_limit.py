"""Small per-process fixed-window limits for public API entry points."""

from collections.abc import Callable
from time import monotonic

from fastapi import Depends, HTTPException, Request

from app.auth.security import get_current_user
from app.db.models import User

_counts: dict[tuple[str, str], int] = {}
_window = -1


def _check(scope: str, identity: str, limit: int) -> None:
    global _window
    now = monotonic()
    epoch = int(now // 60)
    if epoch != _window:
        _counts.clear()
        _window = epoch
    key = (scope, identity)
    count = _counts.get(key, 0)
    if count >= limit or (key not in _counts and len(_counts) >= 20_000):
        raise HTTPException(429, "Too many requests. Try again shortly.",
                            headers={"Retry-After": str(max(1, 60 - int(now % 60)))})
    _counts[key] = count + 1


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for") or ""
    if forwarded:
        first = forwarded.split(",", 1)[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


def ip_limit(scope: str, limit: int) -> Callable:
    async def check(request: Request) -> None:
        _check(scope, _client_ip(request), limit)
    return check


def account_limit(scope: str, limit: int) -> Callable:
    async def check(user: User = Depends(get_current_user)) -> None:
        _check(scope, user.id, limit)
    return check
