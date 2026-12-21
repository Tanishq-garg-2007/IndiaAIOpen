"""Unified FastAPI ASGI entrypoint for Twiggy AI Commerce.

Serves REST APIs (`/api/...`), `/health`, and mounts the authenticated MCP
Streamable HTTP server at `/mcp` while managing its `session_manager` lifespan.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select

from app.agent.routes import router as agent_router
from app.auth.routes import router as auth_router
from app.commerce.routes import router as commerce_router
from app.config import get_settings
from app.context.routes import router as context_router
from app.db.models import Restaurant
from app.db.session import AsyncSessionLocal, init_db
from app.mcp_server.server import create_mcp_http_app, mcp
from app.seed import seed_database
from app.voice.routes import router as voice_router

settings = get_settings()
_mcp_app = create_mcp_http_app()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    async with AsyncSessionLocal() as session:
        count = await session.scalar(select(func.count()).select_from(Restaurant))
        if not count:
            await seed_database(session)
    async with mcp.session_manager.run():
        yield


app = FastAPI(
    title="Twiggy AI Commerce",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "twiggy-ai-commerce"}


app.include_router(auth_router)
app.include_router(commerce_router)
app.include_router(agent_router)
app.include_router(voice_router)
app.include_router(context_router)

# Mount after all REST routes so `/` never shadows `/api/...` or `/health`.
# Handles both `/mcp` and `/mcp/` inside `_MCPBearerAuthMiddleware` without 307 redirects.
app.mount("/", _mcp_app)
