"""Sarvam AI Speech-to-Text (saaras:v4) and Text-to-Speech (bulbul:v4-flash) service."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import mimetypes
import re
import time
from typing import Any, Iterable

from sarvamai import SarvamAI

from app.config import get_settings

logger = logging.getLogger(__name__)

BASE_KEYTERMS = ["Jain", "paneer", "biryani", "no peanuts", "veg", "nonveg", "order", "cart"]
MAX_KEYTERMS = 50
MAX_KEYTERM_LEN = 64
MAX_SPOKEN_WORDS = 25

_CODEC_MIME: dict[str, str] = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
}
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])\s+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U00002300-\U000023FF"
    "\U00002B00-\U00002BFF"
    "\U0000FE00-\U0000FE0F"
    "\U0000200D"
    "\U000020E3"
    "]+",
    flags=re.UNICODE,
)


def clean_text_for_tts(text: str) -> str:
    """Strip markdown syntax/emojis, spell out ₹ as 'rupees ', and normalize whitespace for TTS."""
    s = text or ""
    if not s.strip():
        return ""
    s = _MD_LINK_RE.sub(r"\1", s)
    s = s.replace("**", "").replace("*", "").replace("`", "").replace("#", "")
    s = s.replace("₹", "rupees ")
    s = _EMOJI_RE.sub(" ", s)
    return " ".join(s.split())


def trim_spoken_text(text: str, max_words: int = MAX_SPOKEN_WORDS) -> str:
    """Trim TTS text to <= max_words on a sentence or word boundary without losing the key answer."""
    collapsed = " ".join((text or "").split())
    if not collapsed:
        return ""
    words = collapsed.split()
    if max_words <= 0 or len(words) <= max_words:
        return collapsed

    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(collapsed) if s.strip()]
    acc: list[str] = []
    acc_words = 0
    for sentence in sentences:
        sw = len(sentence.split())
        if acc_words + sw <= max_words:
            acc.append(sentence)
            acc_words += sw
        else:
            break

    # Use complete sentences if they carry enough substance (avoids truncating to just "Sure!" or "Blocked!").
    if acc and acc_words >= min(8, max_words):
        return " ".join(acc)

    clipped = " ".join(words[:max_words]).rstrip(",;:-–—")
    return clipped


def _is_codec_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in ("codec", "mp3", "audio_codec", "output_audio_codec", "unsupported format", "invalid audio")
    )


def _is_keyterm_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status in (400, 422):
        return True
    msg = str(exc).lower()
    if isinstance(exc, TypeError) and "keyterm" in msg:
        return True
    return any(
        tok in msg
        for tok in ("keyterm", "key_term", "400", "422", "validation", "unprocessable", "bad request")
    )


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

    _client_cache: dict[str, SarvamAI] = {}

    def __init__(self, api_key: str | None = None) -> None:
        settings = get_settings()
        self.api_key = (api_key if api_key is not None else settings.sarvam_api_key).strip()
        self.stt_model = settings.sarvam_stt_model
        self.tts_model = settings.sarvam_tts_model
        self.tts_speaker = settings.sarvam_tts_speaker

    def _require_client(self) -> SarvamAI:
        if not self.api_key:
            raise RuntimeError("SARVAM_API_KEY is not configured")
        client = self._client_cache.get(self.api_key)
        if client is None:
            client = SarvamAI(api_subscription_key=self.api_key)
            self._client_cache[self.api_key] = client
        return client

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

        def _call(use_keyterms: bool) -> str:
            kwargs: dict[str, Any] = {
                "file": (filename, io.BytesIO(audio_bytes), content_type),
                "model": self.stt_model,
                "mode": "codemix",
                "language_code": language_code,
            }
            if use_keyterms and terms:
                kwargs["keyterms"] = terms
            resp = client.speech_to_text.transcribe(**kwargs)
            return (resp.transcript or "").strip()

        t0 = time.perf_counter()
        try:
            transcript = await asyncio.to_thread(_call, bool(terms))
        except (RuntimeError, ValueError):
            raise
        except Exception as exc:
            if terms and _is_keyterm_error(exc):
                logger.warning(
                    "Sarvam STT (%s) rejected keyterms payload, retrying once without keyterms: %s",
                    self.stt_model,
                    exc,
                )
                try:
                    transcript = await asyncio.to_thread(_call, False)
                except Exception as retry_exc:
                    logger.warning("Sarvam STT (%s) retry without keyterms failed: %s", self.stt_model, retry_exc)
                    raise self._wrap_api_error("STT", retry_exc) from retry_exc
            else:
                logger.warning("Sarvam STT (%s) failed: %s", self.stt_model, exc)
                raise self._wrap_api_error("STT", exc) from exc
        stt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return transcript, stt_ms

    async def synthesize(
        self,
        text: str,
        language_code: str = "hi-IN",
        speaker: str | None = None,
        max_words: int | None = MAX_SPOKEN_WORDS,
    ) -> tuple[bytes, float, str]:
        """Synthesize concise reply via bulbul:v4-flash (mp3 -> wav fallback, then bulbul:v3/shubh)."""
        client = self._require_client()
        raw_text = (text or "").strip()
        if not raw_text:
            raise ValueError("TTS text must not be empty")
        sanitized_text = clean_text_for_tts(raw_text)
        if not sanitized_text:
            raise ValueError("TTS text must not be empty")
        clean_text = trim_spoken_text(sanitized_text, max_words) if max_words else sanitized_text
        if not clean_text:
            raise ValueError("TTS text must not be empty")

        chosen_speaker = speaker or self.tts_speaker

        def _call(model_name: str, speaker_name: str, codec: str) -> bytes:
            resp = client.text_to_speech.convert(
                text=clean_text,
                language_code=language_code,
                speaker=speaker_name,
                model=model_name,
                output_audio_codec=codec,
            )
            audios = list(resp.audios or [])
            if not audios:
                raise RuntimeError(f"Sarvam TTS ({model_name}/{codec}) returned no audio")
            return b"".join(base64.b64decode(chunk) for chunk in audios)

        codec_used = "mp3"
        t0 = time.perf_counter()
        try:
            audio_bytes = await asyncio.to_thread(_call, self.tts_model, chosen_speaker, "mp3")
        except Exception as exc:
            if _is_codec_error(exc):
                logger.warning(
                    "Sarvam TTS %s (%s) mp3 failed, falling back to wav: %s",
                    self.tts_model,
                    chosen_speaker,
                    exc,
                )
                try:
                    audio_bytes = await asyncio.to_thread(_call, self.tts_model, chosen_speaker, "wav")
                    codec_used = "wav"
                except Exception as wav_exc:
                    logger.warning(
                        "Sarvam TTS %s (%s) wav failed, falling back to bulbul:v3/shubh wav: %s",
                        self.tts_model,
                        chosen_speaker,
                        wav_exc,
                    )
                    try:
                        audio_bytes = await asyncio.to_thread(_call, "bulbul:v3", "shubh", "wav")
                        codec_used = "wav"
                    except Exception as fallback_exc:
                        logger.warning("Sarvam TTS fallback bulbul:v3/shubh failed: %s", fallback_exc)
                        raise self._wrap_api_error(
                            f"TTS ({self.tts_model} and bulbul:v3 fallback)", fallback_exc
                        ) from fallback_exc
            else:
                logger.warning(
                    "Sarvam TTS %s (%s) failed, falling back to bulbul:v3/shubh (wav): %s",
                    self.tts_model,
                    chosen_speaker,
                    exc,
                )
                try:
                    audio_bytes = await asyncio.to_thread(_call, "bulbul:v3", "shubh", "wav")
                    codec_used = "wav"
                except Exception as fallback_exc:
                    logger.warning("Sarvam TTS fallback bulbul:v3/shubh failed: %s", fallback_exc)
                    raise self._wrap_api_error(
                        f"TTS ({self.tts_model} and bulbul:v3 fallback)", fallback_exc
                    ) from fallback_exc
        tts_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return audio_bytes, tts_ms, _CODEC_MIME.get(codec_used, "audio/wav")
