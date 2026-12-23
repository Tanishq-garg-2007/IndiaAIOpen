"""Voice STT, TTS, and full Voice-to-Genie-to-Voice turn routes."""

from __future__ import annotations

import base64
import json
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.genie import GenieAgent
from app.agent.llm_router import log_telemetry
from app.auth.security import get_current_user
from app.db.models import Dish, Restaurant, User
from app.db.session import get_db
from app.voice.sarvam_sts import MAX_SPOKEN_WORDS, SarvamSTSService, build_keyterms
from app.auth.rate_limit import account_limit, ip_limit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/voice", tags=["voice"])


_MAX_AUDIO_BYTES = 10 * 1024 * 1024
_ALLOWED_AUDIO_EXTS = frozenset({".webm", ".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".mp4"})


def _validate_audio_filename(filename: str) -> str:
    name = (filename or "audio.webm").strip()
    lower = name.lower()
    if "." in lower:
        ext = lower[lower.rfind("."):]
        if ext not in _ALLOWED_AUDIO_EXTS:
            raise HTTPException(status_code=415, detail=f"Unsupported audio format '{ext}'.")
    return name


async def _read_validated_audio(file: UploadFile) -> bytes:
    content_type = (file.content_type or "").lower()
    if content_type and not content_type.startswith(("audio/", "video/webm", "application/octet-stream")):
        raise HTTPException(status_code=415, detail=f"Unsupported audio MIME type '{content_type}'.")
    _validate_audio_filename(file.filename or "audio.webm")
    audio_bytes = await file.read(_MAX_AUDIO_BYTES + 1)
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio upload")
    if len(audio_bytes) > _MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio upload exceeds 10 MB limit.")
    return audio_bytes


class TTSRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    language_code: str = "hi-IN"
    speaker: str | None = None


def _extract_bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


async def _get_city_keyterms(db: AsyncSession, city: str) -> list[str]:
    city_norm = (city or "").strip().lower()
    if not city_norm:
        return build_keyterms([])

    rest_stmt = (
        select(Restaurant.name, Restaurant.cuisine)
        .where(func.lower(Restaurant.city) == city_norm)
        .order_by(Restaurant.is_open.desc(), Restaurant.rating.desc())
        .limit(40)
    )
    rest_rows = (await db.execute(rest_stmt)).all()

    dish_stmt = (
        select(Dish.name)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(func.lower(Restaurant.city) == city_norm, Dish.in_stock.is_(True))
        .order_by(Dish.rating.desc(), Dish.name.asc())
        .limit(60)
    )
    dish_rows = (await db.execute(dish_stmt)).scalars().all()

    cuisines: list[str] = []
    restaurants: list[str] = []
    for name, cuisine in rest_rows:
        if cuisine:
            cuisines.append(str(cuisine))
        if name:
            restaurants.append(str(name))
    dishes = [str(d) for d in dish_rows if d]

    # Balance cuisines, popular dishes, and restaurant names inside the 50-keyterm cap.
    def _dedupe_cap(items: list[str], cap: int) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in items:
            t = raw.strip()
            k = t.lower()
            if t and k not in seen:
                seen.add(k)
                out.append(t)
                if len(out) >= cap:
                    break
        return out

    dynamic = _dedupe_cap(cuisines, 10) + _dedupe_cap(dishes, 18) + _dedupe_cap(restaurants, 22)
    return build_keyterms(dynamic)


_VOICE_LIMITS = [Depends(ip_limit("voice-ip", 90)), Depends(account_limit("voice-account", 30))]


@router.post("/stt", dependencies=_VOICE_LIMITS)
async def speech_to_text(
    file: UploadFile = File(...),
    language_code: str = Form("hi-IN"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    audio_bytes = await _read_validated_audio(file)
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


@router.post("/tts", dependencies=_VOICE_LIMITS)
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


@router.post("/turn", dependencies=_VOICE_LIMITS)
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
    audio_bytes = await _read_validated_audio(file)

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

    if not (transcript or "").strip():
        total_turn_ms = round((time.perf_counter() - turn_t0) * 1000.0, 2)
        retry_reply = "I didn't catch that. Please try speaking again."
        telem = {
            "provider": "",
            "model_id": "",
            "fallback_used": False,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "estimated_cost_usd": 0.0,
            "estimated_cost_inr": 0.0,
            "stt_ms": stt_ms,
            "llm_ttft_ms": 0.0,
            "mcp_tool_ms": 0.0,
            "tts_ms": 0.0,
            "total_turn_ms": total_turn_ms,
            "tool_calls_count": 0,
            "guardrail_blocks_count": 0,
            "empty_transcript": True,
        }
        return {
            "transcript": "",
            "reply": retry_reply,
            "audio_base64": None,
            "audio_mime": "audio/mpeg",
            "audio_mime_type": "audio/mpeg",
            "tts_error": None,
            "stt_ms": stt_ms,
            "llm_ttft_ms": 0.0,
            "mcp_tool_ms": 0.0,
            "tts_ms": 0.0,
            "total_turn_ms": total_turn_ms,
            "keyterms_count": len(keyterms),
            "conversation_id": conversation_id,
            "tool_trace": [],
            "preview": None,
            "order": None,
            "telemetry": telem,
        }

    agent = GenieAgent()
    token = _extract_bearer(request)
    try:
        genie_result = await agent.run_turn(
            db=db,
            user=user,
            message=transcript.strip(),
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
        if "No LLM API key configured" in msg:
            raise HTTPException(status_code=503, detail=msg) from exc
        logger.exception("Runtime error during voice turn")
        raise HTTPException(status_code=500, detail="Internal voice processing error. Please try again.") from exc

    reply_text = genie_result.get("reply", "")
    audio_b64: str | None = None
    mime_type = "audio/mpeg"
    tts_ms = 0.0
    tts_error: str | None = None
    if reply_text:
        try:
            tts_bytes, tts_ms, mime_type = await sts.synthesize(
                text=reply_text,
                language_code=language_code,
                max_words=MAX_SPOKEN_WORDS,
            )
            audio_b64 = base64.b64encode(tts_bytes).decode("ascii")
        except Exception as exc:
            logger.warning("TTS failed in voice turn: %s", exc)
            tts_error = "Voice synthesis is temporarily unavailable."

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
        "audio_mime": mime_type,
        "audio_mime_type": mime_type,
        "tts_error": tts_error,
        "stt_ms": stt_ms,
        "llm_ttft_ms": float(telem.get("llm_ttft_ms", 0.0)),
        "mcp_tool_ms": float(telem.get("mcp_tool_ms", 0.0)),
        "tts_ms": tts_ms,
        "total_turn_ms": total_turn_ms,
        "keyterms_count": len(keyterms),
        "conversation_id": genie_result.get("conversation_id"),
        "turn_number": genie_result.get("turn_number"),
        "turn_limit": genie_result.get("turn_limit"),
        "tool_trace": genie_result.get("tool_trace", []),
        "preview": genie_result.get("preview"),
        "cart": genie_result.get("cart"),
        "reconfirmation_id": genie_result.get("reconfirmation_id"),
        "order": genie_result.get("order"),
        "telemetry": telem,
    }
