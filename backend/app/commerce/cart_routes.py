"""REST cart endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user
from app.commerce import service
from app.db.models import User
from app.db.session import get_db
from app.schemas.contracts import AddToCartInput, AddToCartOutput, ViewCartOutput

router = APIRouter()


class UpdateCartItemBody(BaseModel):
    quantity: int = Field(ge=0, le=20)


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
