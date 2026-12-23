"""REST group-order, menu and member endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.rate_limit import ip_limit
from app.auth.security import get_current_user, get_user_from_token
from app.commerce import service
from app.db.models import User
from app.db.session import get_db
from app.schemas.contracts import (
    AddToCartOutput,
    GetMenuInput,
    GetMenuOutput,
    GroupMemberJoin,
    GroupOrderView,
    GuardrailError,
)

router = APIRouter()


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
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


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
        import hashlib
        import hmac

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
    is_host = bool(host_user_id and view is not None and host_user_id == view.host_user_id)
    public_view = _public_group(view, host=is_host) if view is not None else None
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
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
