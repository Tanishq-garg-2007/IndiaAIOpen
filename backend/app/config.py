"""Environment configuration for Twiggy AI Commerce."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
_JUDGE_RENDER_HOST = "twiggy-genie-judge.onrender.com"
_JUDGE_FRONTEND_ORIGINS = (
    "https://india-ai-open.vercel.app",
    "https://india-ai-open-git-main-iit2024038-3736s-projects.vercel.app",
)
_DEVELOPMENT_JWT_SECRET = "dev-secret-change-in-production-32-bytes"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./twiggy.db"

    app_env: Literal["development", "test", "production"] = "development"
    jwt_secret: str = _DEVELOPMENT_JWT_SECRET
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440
    enable_eval_tokens: bool | None = None
    eval_token_expire_minutes: int = Field(default=60, ge=1, le=1440)

    groq_api_key: str = ""
    groq_api_keys: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "qwen/qwen3.8-27b"

    gemini_api_key: str = ""
    gemini_api_keys: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    gemini_model: str = "gemini-3-flash-preview"
    gemini_fallback_model: str = "gemini-3.1-flash-lite"
    session_embeddings_enabled: bool = False

    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = "google/gemma-4-31b-it:free"

    sarvam_api_key: str = ""
    sarvam_stt_model: str = "saaras:v4"
    sarvam_tts_model: str = "bulbul:v4-flash"
    sarvam_tts_speaker: str = "ishita_enhi_customer"

    app_base_url: str = "http://localhost:8000"
    mcp_in_process: bool = True
    render_external_hostname: str = ""
    render_git_commit: str = ""
    cors_origins: str = "http://localhost:5173,http://localhost:3000"
    mcp_allowed_hosts: str = "localhost,localhost:*,127.0.0.1,127.0.0.1:*,[::1],[::1]:*"
    simulator_step_seconds: float = 4.0
    enforce_open_hours: bool = False
    high_value_threshold_inr: float = 2000.0
    confirmation_ttl_seconds: int = 300
    usd_to_inr: float = 84.0

    @property
    def cors_origin_list(self) -> list[str]:
        origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        if self.render_external_hostname == _JUDGE_RENDER_HOST:
            for judge_origin in _JUDGE_FRONTEND_ORIGINS:
                if judge_origin not in origins:
                    origins.append(judge_origin)
        return origins

    @property
    def eval_tokens_enabled(self) -> bool:
        return self.enable_eval_tokens if self.enable_eval_tokens is not None else self.app_env != "production"

    def validate_startup(self) -> None:
        secret = self.jwt_secret.strip()
        if self.app_env == "production" and (
            len(secret.encode("utf-8")) < 32 or secret == _DEVELOPMENT_JWT_SECRET
        ):
            raise RuntimeError("Production requires a unique JWT_SECRET of at least 32 bytes.")
        if self.app_env == "production" and not self.database_url.startswith(
            ("postgresql://", "postgresql+asyncpg://", "postgres://")
        ):
            raise RuntimeError("Production requires a PostgreSQL DATABASE_URL.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
