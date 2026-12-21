"""Authentication, profile management, and isolated eval-token routes."""

from __future__ import annotations

import secrets
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import (
    create_access_token,
    get_current_user,
    hash_password,
    user_to_profile,
    verify_password,
)
from app.db.models import User
from app.db.session import get_db
from app.schemas.contracts import (
    AuthResponse,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    ProfileUpdateRequest,
    SignupRequest,
    UserProfile,
)
from app.seed import CITY_COORDS

router = APIRouter(prefix="/api", tags=["auth"])


def _normalize_allergens(items: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in items:
        val = item.strip().lower()
        if val and val not in seen:
            seen.add(val)
            cleaned.append(val)
    return cleaned


def _city_coords(city: str) -> tuple[float, float]:
    for key, coords in CITY_COORDS.items():
        if key.lower() == city.strip().lower():
            return coords
    return CITY_COORDS["Bengaluru"]


@router.post("/auth/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def signup(payload: SignupRequest, db: AsyncSession = Depends(get_db)) -> AuthResponse:
    email = payload.email.strip().lower()
    existing = await db.execute(select(User.id).where(User.email == email))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    city = payload.city.strip() or "Bengaluru"
    default_lat, default_lng = _city_coords(city)
    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        name=payload.name.strip() or "Twiggy User",
        city=city,
        address=payload.address.strip() or f"Central {city}, {city}",
        lat=payload.lat if payload.lat is not None else default_lat,
        lng=payload.lng if payload.lng is not None else default_lng,
        diet=payload.diet.value,
        allergens=_normalize_allergens(payload.allergens),
        budget=payload.budget,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    token = create_access_token(user.id, user.email)
    return AuthResponse(token=token, user=user_to_profile(user))


@router.post("/auth/login", response_model=AuthResponse)
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_db)) -> AuthResponse:
    email = payload.email.strip().lower()
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    token = create_access_token(user.id, user.email)
    return AuthResponse(token=token, user=user_to_profile(user))


@router.get("/auth/me", response_model=UserProfile)
async def me(current_user: User = Depends(get_current_user)) -> UserProfile:
    return user_to_profile(current_user)


@router.put("/auth/profile", response_model=UserProfile)
async def update_profile(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserProfile:
    if payload.name is not None:
        current_user.name = payload.name.strip() or current_user.name
    if payload.city is not None:
        new_city = payload.city.strip()
        if new_city:
            current_user.city = new_city
            if payload.lat is None and payload.lng is None:
                current_user.lat, current_user.lng = _city_coords(new_city)
    if payload.address is not None:
        current_user.address = payload.address.strip()
    if payload.lat is not None:
        current_user.lat = payload.lat
    if payload.lng is not None:
        current_user.lng = payload.lng
    if payload.diet is not None:
        current_user.diet = payload.diet.value
    if payload.allergens is not None:
        current_user.allergens = _normalize_allergens(payload.allergens)
    if payload.budget is not None:
        current_user.budget = payload.budget

    await db.commit()
    await db.refresh(current_user)
    return user_to_profile(current_user)


@router.post("/eval/token", response_model=EvalTokenResponse)
async def issue_eval_token(
    payload: EvalTokenRequest,
    db: AsyncSession = Depends(get_db),
) -> EvalTokenResponse:
    city = payload.city.strip() or "Bengaluru"
    lat, lng = _city_coords(city)
    user_id = str(uuid.uuid4())
    user = User(
        id=user_id,
        email=f"eval-{user_id}@eval.twiggy.local",
        password_hash=hash_password(secrets.token_urlsafe(24)),
        name=f"Eval User ({payload.diet.value})",
        city=city,
        address=f"Eval Sector, {city}",
        lat=lat,
        lng=lng,
        diet=payload.diet.value,
        allergens=_normalize_allergens(payload.allergens),
        budget=payload.budget,
    )
    db.add(user)
    await db.commit()

    token = create_access_token(user.id, user.email)
    return EvalTokenResponse(token=token, user_id=user.id)
