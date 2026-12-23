"""REST catalog and menu endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BeforeValidator, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user
from app.commerce import service
from app.db.models import User
from app.db.session import get_db
from app.schemas.contracts import (
    DietType,
    GetMenuInput,
    GetMenuOutput,
    SearchRestaurantsInput,
    SearchRestaurantsOutput,
    normalize_diet_value,
)

router = APIRouter()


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
