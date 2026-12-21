"""Contextual meal & weather suggestion routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user
from app.context.recommender import get_contextual_suggestions
from app.db.models import User
from app.db.session import get_db

router = APIRouter(prefix="/api/context", tags=["context"])


@router.get("/suggestions")
async def suggestions(
    limit: int = Query(default=8, ge=1, le=20),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return open, diet-safe, allergen-safe dishes matching IST meal window & live weather."""
    return await get_contextual_suggestions(db, user, limit=limit)
