"""Authentication and user profile request and response schemas."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import DietType, normalize_diet_value

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserProfile(BaseModel):
    id: str
    email: str
    name: str
    city: str = "Bengaluru"
    address: str = "Indiranagar, Bengaluru"
    lat: float = 12.9716
    lng: float = 77.5946
    diet: DietType = DietType.veg
    allergens: list[str] = Field(default_factory=list)
    budget: float = 500.0


class EvalTokenRequest(BaseModel):
    diet: DietType = DietType.veg
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: float = Field(default=500.0, gt=0, allow_inf_nan=False)

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)

    @field_validator("allergens", mode="before")
    @classmethod
    def _coerce_allergens(cls, value: Any) -> Any:
        return [] if value is None else value

    @field_validator("budget", mode="before")
    @classmethod
    def _coerce_budget(cls, value: Any) -> Any:
        return 500.0 if value is None else value


class EvalTokenResponse(BaseModel):
    token: str
    user_id: str | None = None


class SignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=6)
    name: str = "Twiggy User"
    city: str = "Bengaluru"
    address: str = ""
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: DietType = DietType.veg
    allergens: list[str] = Field(default_factory=list)
    budget: float = Field(default=500.0, gt=0, allow_inf_nan=False)

    @field_validator("email", mode="before")
    @classmethod
    def _validate_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            if not _EMAIL_RE.match(cleaned):
                raise ValueError("Invalid email address format.")
            return cleaned
        return value

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)


class LoginRequest(BaseModel):
    email: str
    password: str

    @field_validator("email", mode="before")
    @classmethod
    def _validate_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            if not _EMAIL_RE.match(cleaned):
                raise ValueError("Invalid email address format.")
            return cleaned
        return value


class AuthResponse(BaseModel):
    token: str
    user: UserProfile


class ProfileUpdateRequest(BaseModel):
    name: str | None = None
    city: str | None = None
    address: str | None = None
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: DietType | None = None
    allergens: list[str] | None = None
    budget: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @field_validator("diet", mode="before")
    @classmethod
    def _coerce_diet(cls, value: Any) -> Any:
        return normalize_diet_value(value)
