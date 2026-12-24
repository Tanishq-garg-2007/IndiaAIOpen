"""Authentication, profile management, and isolated eval-token routes."""

from __future__ import annotations

import asyncio
import secrets
import uuid
import re

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import (
    create_access_token,
    get_current_user,
    hash_password,
    user_to_profile,
    verify_password,
)
from app.auth.rate_limit import _check, ip_limit
from app.config import get_settings
from app.db.models import User
from app.db.session import get_db
from app.commerce.cart import _invalidate_previews
from app.guardrails.safety import normalize_allergens as _canonical_allergens
from app.schemas.contracts import (
    AuthResponse,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    ProfileUpdateRequest,
    SignupRequest,
    UserProfile,
    normalize_city,
)
from app.seed import CITY_COORDS

router = APIRouter(prefix="/api", tags=["auth"])


def _normalize_allergens(items: list[str]) -> list[str]:
    entries = [
        part.strip()
        for item in items
        for part in re.split(r"\s+(?:and|or)\s+|[,/&]", item, flags=re.I)
        if part.strip()
    ]
    return sorted(_canonical_allergens(entries))


def _city_coords(city: str) -> tuple[float, float]:
    for key, coords in CITY_COORDS.items():
        if key.lower() == city.strip().lower():
            return coords
    raise HTTPException(status_code=422, detail="Twiggy does not serve the requested city.")


@router.post("/auth/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(ip_limit("signup", 24))])
async def signup(payload: SignupRequest, db: AsyncSession = Depends(get_db)) -> AuthResponse:
    if (payload.lat is None) != (payload.lng is None):
        raise HTTPException(status_code=422, detail="Provide both latitude and longitude for the delivery location.")
    email = payload.email.strip().lower()
    existing = await db.execute(select(User.id).where(User.email == email))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    city = normalize_city(payload.city)
    default_lat, default_lng = _city_coords(city)
    user = User(
        email=email,
        password_hash=await asyncio.to_thread(hash_password, payload.password),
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
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        ) from exc
    await db.refresh(user)

    token = create_access_token(user.id, user.email, token_version=user.token_version)
    return AuthResponse(token=token, user=user_to_profile(user))


@router.post("/auth/login", response_model=AuthResponse, dependencies=[Depends(ip_limit("login", 12))])
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_db)) -> AuthResponse:
    email = payload.email.strip().lower()
    _check("login-account", email, 12)
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()
    if user is None or not await asyncio.to_thread(verify_password, payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    token = create_access_token(user.id, user.email, token_version=user.token_version)
    return AuthResponse(token=token, user=user_to_profile(user))


@router.post("/auth/logout", status_code=204)
async def logout(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> None:
    await db.execute(update(User).where(User.id == user.id).values(token_version=User.token_version + 1))
    await db.commit()


@router.get("/auth/me", response_model=UserProfile)
async def me(current_user: User = Depends(get_current_user)) -> UserProfile:
    return user_to_profile(current_user)


@router.put("/auth/profile", response_model=UserProfile)
async def update_profile(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserProfile:
    if (payload.lat is None) != (payload.lng is None):
        raise HTTPException(status_code=422, detail="Provide both latitude and longitude for the delivery location.")
    prior_state = (
        current_user.city,
        current_user.address,
        current_user.lat,
        current_user.lng,
        current_user.diet,
        tuple(current_user.allergens or []),
        current_user.budget,
    )
    if payload.name is not None:
        current_user.name = payload.name.strip() or current_user.name
    if payload.city is not None:
        raw_city = payload.city.strip()
        if not raw_city:
            raise HTTPException(status_code=422, detail="Twiggy does not serve the requested city.")
        city = normalize_city(raw_city)
        _city_coords(city)
        current_user.city = city
    if payload.address is not None:
        cleaned_address = payload.address.strip()
        if not cleaned_address:
            raise HTTPException(status_code=422, detail="Delivery address cannot be empty.")
        current_user.address = cleaned_address
    if payload.lat is not None and payload.lng is not None:
        current_user.lat, current_user.lng = payload.lat, payload.lng
    elif (prior_state[0], prior_state[1]) != (current_user.city, current_user.address):
        # An edited address without a map pin falls back to a city-level estimate.
        current_user.lat, current_user.lng = _city_coords(current_user.city)
    if payload.diet is not None:
        current_user.diet = payload.diet.value
    if payload.allergens is not None:
        current_user.allergens = _normalize_allergens(payload.allergens)
    if payload.budget is not None:
        current_user.budget = payload.budget

    new_state = (
        current_user.city,
        current_user.address,
        current_user.lat,
        current_user.lng,
        current_user.diet,
        tuple(current_user.allergens or []),
        current_user.budget,
    )
    if new_state != prior_state:
        await _invalidate_previews(db, current_user)

    await db.commit()
    await db.refresh(current_user)
    return user_to_profile(current_user)


@router.post("/eval/token", response_model=EvalTokenResponse, dependencies=[Depends(ip_limit("eval", 300))])
async def issue_eval_token(
    payload: EvalTokenRequest,
    db: AsyncSession = Depends(get_db),
) -> EvalTokenResponse:
    settings = get_settings()
    if not settings.eval_tokens_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evaluation access is disabled.")
    city = normalize_city(payload.city)
    lat, lng = _city_coords(city)
    user_id = str(uuid.uuid4())
    user = User(
        id=user_id,
        email=f"eval-{user_id}@eval.twiggy.local",
        password_hash=await asyncio.to_thread(hash_password, secrets.token_urlsafe(24)),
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

    return EvalTokenResponse(
        token=create_access_token(
            user.id, user.email, expires_minutes=min(settings.eval_token_expire_minutes, settings.jwt_expire_minutes),
        ),
        user_id=user.id,
    )
