"""Unified FastAPI ASGI entrypoint for Twiggy AI Commerce.

Serves REST APIs (`/api/...`), `/health`, and mounts the authenticated MCP
Streamable HTTP server at `/mcp` while managing its `session_manager` lifespan.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.agent.routes import router as agent_router
from app.auth.routes import router as auth_router
from app.commerce.routes import router as commerce_router
from app.commerce.simulator import resume_pending_orders, stop_order_simulations
from app.config import get_settings
from app.context.routes import router as context_router
from app.db.session import AsyncSessionLocal, init_db, verify_database_schema
from app.mcp_server.server import create_mcp_http_app, mcp
from app.seed import seed_database
from app.voice.routes import router as voice_router

settings = get_settings()
_mcp_app = create_mcp_http_app()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    runtime = get_settings()
    runtime.validate_startup()
    if runtime.app_env == "production":
        await verify_database_schema()
    else:
        await init_db()
    async with AsyncSessionLocal() as session:
        await seed_database(session)
    async with mcp.session_manager.run():
        await resume_pending_orders()
        try:
            yield
        finally:
            await stop_order_simulations()


app = FastAPI(
    title="Twiggy AI Commerce",
    version="0.1.0",
    lifespan=lifespan,
)

_cors_kwargs: dict[str, object] = {
    "allow_origins": settings.cors_origin_list,
    "allow_credentials": True,
    "allow_methods": ["*"],
    "allow_headers": ["*"],
    "expose_headers": ["mcp-session-id", "X-TTS-Ms"],
}
if settings.app_env != "production":
    _cors_kwargs["allow_origin_regex"] = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"

app.add_middleware(CORSMiddleware, **_cors_kwargs)


@app.get("/", tags=["health"])
async def root() -> dict[str, str]:
    return {
        "service": "twiggy-ai-commerce",
        "status": "ok",
        "health": "/health",
        "docs": "/docs",
        "mcp": "/mcp",
    }


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    response = {"status": "ok", "service": "twiggy-ai-commerce"}
    if settings.render_git_commit:
        response["revision"] = settings.render_git_commit
    return response


app.include_router(auth_router)
app.include_router(commerce_router)
app.include_router(agent_router)
app.include_router(voice_router)
app.include_router(context_router)

# Mount after all REST routes so `/` never shadows `/api/...` or `/health`.
# Handles both `/mcp` and `/mcp/` inside `_MCPBearerAuthMiddleware` without 307 redirects.
app.mount("/", _mcp_app)
