"""Sarvam AI Speech-to-Text (saaras:v4) and Text-to-Speech (bulbul:v4-flash) service."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import mimetypes
import time
from typing import Iterable

from sarvamai import SarvamAI

from app.config import get_settings

logger = logging.getLogger(__name__)

BASE_KEYTERMS = ["Jain", "paneer", "biryani", "no peanuts", "veg", "nonveg", "order", "cart"]
MAX_KEYTERMS = 50
MAX_KEYTERM_LEN = 64


def build_keyterms(city_terms: Iterable[str] | None = None) -> list[str]:
    """Build deduped <=50 keyterm list (<=64 chars each) for Sarvam saaras:v4."""
    seen: set[str] = set()
    terms: list[str] = []
    for raw in list(BASE_KEYTERMS) + list(city_terms or []):
        term = (raw or "").strip()
        if not term:
            continue
        term = term[:MAX_KEYTERM_LEN]
        key = term.lower()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) >= MAX_KEYTERMS:
            break
    return terms


def _guess_content_type(filename: str) -> str:
    guessed, _ = mimetypes.guess_type(filename)
    if guessed:
        return guessed
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    mapping = {
        "webm": "audio/webm",
        "wav": "audio/wav",
        "mp3": "audio/mpeg",
        "m4a": "audio/mp4",
        "ogg": "audio/ogg",
        "opus": "audio/opus",
        "flac": "audio/flac",
    }
    return mapping.get(ext, "audio/webm")


class SarvamSTSService:
    """Thin wrapper over official SarvamAI SDK for Hinglish STT & TTS."""

    def __init__(self, api_key: str | None = None) -> None:
        settings = get_settings()
        self.api_key = (api_key if api_key is not None else settings.sarvam_api_key).strip()
        self.stt_model = settings.sarvam_stt_model
        self.tts_model = settings.sarvam_tts_model
        self.tts_speaker = settings.sarvam_tts_speaker

    def _require_client(self) -> SarvamAI:
        if not self.api_key:
            raise RuntimeError("SARVAM_API_KEY is not configured")
        return SarvamAI(api_subscription_key=self.api_key)

    def _wrap_api_error(self, stage: str, exc: Exception) -> RuntimeError:
        msg = str(exc).strip() or type(exc).__name__
        lower = msg.lower()
        if "429" in lower or "quota" in lower or "rate limit" in lower or "insufficient" in lower:
            return RuntimeError(f"Sarvam {stage} quota or rate limit exceeded: {msg}")
        return RuntimeError(f"Sarvam {stage} failed: {msg}")

    async def transcribe(
        self,
        audio_bytes: bytes,
        filename: str = "audio.webm",
        keyterms: list[str] | None = None,
        language_code: str = "hi-IN",
    ) -> tuple[str, float]:
        """Transcribe Hinglish audio with saaras:v4 codemix. Returns (transcript, stt_ms)."""
        if not audio_bytes:
            raise ValueError("Audio upload must not be empty")
        client = self._require_client()
        terms = build_keyterms(keyterms)
        content_type = _guess_content_type(filename)

        def _call() -> str:
            resp = client.speech_to_text.transcribe(
                file=(filename, io.BytesIO(audio_bytes), content_type),
                model=self.stt_model,
                mode="codemix",
                language_code=language_code,
                keyterms=terms,
            )
            return (resp.transcript or "").strip()

        t0 = time.perf_counter()
        try:
            transcript = await asyncio.to_thread(_call)
        except (RuntimeError, ValueError):
            raise
        except Exception as exc:
            logger.warning("Sarvam STT (%s) failed: %s", self.stt_model, exc)
            raise self._wrap_api_error("STT", exc) from exc
        stt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return transcript, stt_ms

    async def synthesize(
        self,
        text: str,
        language_code: str = "hi-IN",
        speaker: str | None = None,
    ) -> tuple[bytes, float, str]:
        """Synthesize reply via bulbul:v4-flash (fallback bulbul:v3/shubh). Returns (audio_bytes, tts_ms, mime_type)."""
        client = self._require_client()
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError("TTS text must not be empty")

        chosen_speaker = speaker or self.tts_speaker

        def _call(model_name: str, speaker_name: str) -> bytes:
            resp = client.text_to_speech.convert(
                text=clean_text,
                language_code=language_code,
                speaker=speaker_name,
                model=model_name,
                output_audio_codec="wav",
            )
            audios = list(resp.audios or [])
            if not audios:
                raise RuntimeError(f"Sarvam TTS ({model_name}) returned no audio")
            return b"".join(base64.b64decode(chunk) for chunk in audios)

        t0 = time.perf_counter()
        try:
            audio_bytes = await asyncio.to_thread(_call, self.tts_model, chosen_speaker)
        except Exception as exc:
            logger.warning(
                "Sarvam TTS %s (%s) failed, falling back to bulbul:v3/shubh: %s",
                self.tts_model,
                chosen_speaker,
                exc,
            )
            try:
                audio_bytes = await asyncio.to_thread(_call, "bulbul:v3", "shubh")
            except Exception as fallback_exc:
                logger.warning("Sarvam TTS fallback bulbul:v3/shubh failed: %s", fallback_exc)
                raise self._wrap_api_error(
                    f"TTS ({self.tts_model} and bulbul:v3 fallback)", fallback_exc
                ) from fallback_exc
        tts_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return audio_bytes, tts_ms, "audio/wav"
