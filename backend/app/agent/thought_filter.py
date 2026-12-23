"""Strip model thought tags from full or streamed replies."""

from __future__ import annotations

import re

_THOUGHT_COMPLETE_RE = re.compile(r"<(thought|think)>.*?</\1>\s*", re.DOTALL | re.IGNORECASE)
_THOUGHT_UNCLOSED_RE = re.compile(r"<(thought|think)>.*$", re.DOTALL | re.IGNORECASE)
_OPEN_THOUGHT_RE = re.compile(r"<(thought|think)>", re.IGNORECASE)
_OPEN_THOUGHT_TAGS = ("<thought>", "<think>")


def _strip_thoughts(text: str) -> str:
    """Remove complete or unclosed <thought>/<think> blocks from model text."""
    cleaned = _THOUGHT_COMPLETE_RE.sub("", text or "")
    cleaned = _THOUGHT_UNCLOSED_RE.sub("", cleaned)
    return cleaned.strip()


def _trailing_open_tag_prefix_len(text: str) -> int:
    """Return length of the longest suffix matching a prefix of <thought> or <think>."""
    lower = text.lower()
    max_len = min(len(lower), max(len(t) for t in _OPEN_THOUGHT_TAGS) - 1)
    for size in range(max_len, 0, -1):
        suffix = lower[-size:]
        if any(tag.startswith(suffix) for tag in _OPEN_THOUGHT_TAGS):
            return size
    return 0


class _ThoughtStreamFilter:
    """Stateful streaming filter preventing <thought>/<think> leaks across chunk boundaries."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_thought = False
        self._active_tag = ""
        self._after_close = False

    def push(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buf += chunk
        emitted: list[str] = []

        while self._buf:
            if self._in_thought:
                close_tag = f"</{self._active_tag}>"
                idx = self._buf.lower().find(close_tag)
                if idx != -1:
                    self._buf = self._buf[idx + len(close_tag) :]
                    self._in_thought = False
                    self._active_tag = ""
                    self._after_close = True
                    continue
                keep = len(close_tag) - 1
                if len(self._buf) > keep:
                    self._buf = self._buf[-keep:]
                break

            if self._after_close:
                stripped = self._buf.lstrip()
                if not stripped:
                    self._buf = ""
                    break
                self._buf = stripped
                self._after_close = False

            match = _OPEN_THOUGHT_RE.search(self._buf)
            if match:
                if match.start() > 0:
                    emitted.append(self._buf[: match.start()])
                self._in_thought = True
                self._active_tag = match.group(1).lower()
                self._buf = self._buf[match.end() :]
                continue

            hold = _trailing_open_tag_prefix_len(self._buf)
            if hold > 0:
                safe = self._buf[:-hold]
                if safe:
                    emitted.append(safe)
                self._buf = self._buf[-hold:]
                break

            emitted.append(self._buf)
            self._buf = ""

        return "".join(emitted)

    def flush(self) -> str:
        if self._in_thought:
            self._buf = ""
            return ""
        out = self._buf.lstrip() if self._after_close else self._buf
        self._buf = ""
        self._after_close = False
        return out
