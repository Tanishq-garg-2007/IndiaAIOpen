"""Voice STT, TTS, and full Voice-to-Genie-to-Voice turn routes."""

from __future__ import annotations

import base64
import json
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.genie import GenieAgent
from app.agent.llm_router import log_telemetry
from app.auth.security import get_current_user
from app.db.models import Restaurant, User
from app.db.session import get_db
from app.voice.sarvam_sts import SarvamSTSService, build_keyterms

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/voice", tags=["voice"])


class TTSRequest(BaseModel):
    text: str
    language_code: str = "hi-IN"
    speaker: str | None = None


def _extract_bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


async def _get_city_keyterms(db: AsyncSession, city: str) -> list[str]:
    stmt = (
        select(Restaurant.name, Restaurant.cuisine)
        .where(Restaurant.city == city)
        .limit(40)
    )
    rows = (await db.execute(stmt)).all()
    dynamic: list[str] = []
    for name, cuisine in rows:
        if cuisine:
            dynamic.append(str(cuisine))
        if name:
            dynamic.append(str(name))
    return build_keyterms(dynamic)


@router.post("/stt")
async def speech_to_text(
    file: UploadFile = File(...),
    language_code: str = Form("hi-IN"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio upload")
    keyterms = await _get_city_keyterms(db, user.city)
    service = SarvamSTSService()
    try:
        transcript, stt_ms = await service.transcribe(
            audio_bytes=audio_bytes,
            filename=file.filename or "audio.webm",
            keyterms=keyterms,
            language_code=language_code,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "transcript": transcript,
        "stt_ms": stt_ms,
        "keyterms_count": len(keyterms),
        "keyterms": keyterms,
    }


@router.post("/tts")
async def text_to_speech(
    body: TTSRequest,
    user: User = Depends(get_current_user),
) -> Response:
    service = SarvamSTSService()
    try:
        audio_bytes, tts_ms, mime_type = await service.synthesize(
            text=body.text,
            language_code=body.language_code,
            speaker=body.speaker,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=audio_bytes,
        media_type=mime_type,
        headers={"X-TTS-Ms": str(round(tts_ms, 1))},
    )


@router.post("/turn")
async def voice_turn(
    request: Request,
    file: UploadFile = File(...),
    language_code: str = Form("hi-IN"),
    conversation_id: str | None = Form(None),
    history: str | None = Form(None),
    preferred_provider: str | None = Form(None),
    confirmation_id: str | None = Form(None),
    high_value_confirmed: bool = Form(False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    turn_t0 = time.perf_counter()
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio upload")

    parsed_history: list[dict[str, Any]] = []
    if history:
        try:
            loaded = json.loads(history)
            if isinstance(loaded, list):
                parsed_history = loaded
        except json.JSONDecodeError:
            parsed_history = []

    keyterms = await _get_city_keyterms(db, user.city)
    sts = SarvamSTSService()
    try:
        transcript, stt_ms = await sts.transcribe(
            audio_bytes=audio_bytes,
            filename=file.filename or "audio.webm",
            keyterms=keyterms,
            language_code=language_code,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    agent = GenieAgent()
    token = _extract_bearer(request)
    try:
        genie_result = await agent.run_turn(
            db=db,
            user=user,
            message=transcript or "Hello",
            history=parsed_history,
            conversation_id=conversation_id,
            voice_mode=True,
            token=token,
            preferred_provider=preferred_provider,
            confirmation_id=confirmation_id or None,
            high_value_confirmed=high_value_confirmed,
            persist_telemetry=False,
        )
    except RuntimeError as exc:
        msg = str(exc)
        status = 503 if "No LLM API key configured" in msg else 500
        raise HTTPException(status_code=status, detail=msg) from exc

    reply_text = genie_result.get("reply", "")
    audio_b64: str | None = None
    mime_type = "audio/wav"
    tts_ms = 0.0
    tts_error: str | None = None
    if reply_text:
        try:
            tts_bytes, tts_ms, mime_type = await sts.synthesize(
                text=reply_text,
                language_code=language_code,
            )
            audio_b64 = base64.b64encode(tts_bytes).decode("ascii")
        except Exception as exc:
            logger.warning("TTS failed in voice turn: %s", exc)
            tts_error = str(exc)

    total_turn_ms = round((time.perf_counter() - turn_t0) * 1000.0, 2)
    telem = dict(genie_result.get("telemetry") or {})
    telem["stt_ms"] = stt_ms
    telem["tts_ms"] = tts_ms
    telem["total_turn_ms"] = total_turn_ms

    await log_telemetry(
        db,
        user_id=user.id,
        provider=telem.get("provider", ""),
        model_id=telem.get("model_id", ""),
        fallback_used=bool(telem.get("fallback_used", False)),
        prompt_tokens=int(telem.get("prompt_tokens", 0)),
        completion_tokens=int(telem.get("completion_tokens", 0)),
        estimated_cost_usd=float(telem.get("estimated_cost_usd", 0.0)),
        estimated_cost_inr=float(telem.get("estimated_cost_inr", 0.0)),
        stt_ms=stt_ms,
        llm_ttft_ms=float(telem.get("llm_ttft_ms", 0.0)),
        mcp_tool_ms=float(telem.get("mcp_tool_ms", 0.0)),
        tts_ms=tts_ms,
        total_turn_ms=total_turn_ms,
        tool_calls_count=int(telem.get("tool_calls_count", 0)),
        guardrail_blocks_count=int(telem.get("guardrail_blocks_count", 0)),
    )

    return {
        "transcript": transcript,
        "reply": reply_text,
        "audio_base64": audio_b64,
        "audio_mime_type": mime_type,
        "tts_error": tts_error,
        "stt_ms": stt_ms,
        "llm_ttft_ms": float(telem.get("llm_ttft_ms", 0.0)),
        "mcp_tool_ms": float(telem.get("mcp_tool_ms", 0.0)),
        "tts_ms": tts_ms,
        "total_turn_ms": total_turn_ms,
        "keyterms_count": len(keyterms),
        "conversation_id": genie_result.get("conversation_id"),
        "tool_trace": genie_result.get("tool_trace", []),
        "preview": genie_result.get("preview"),
        "order": genie_result.get("order"),
        "telemetry": telem,
    }
