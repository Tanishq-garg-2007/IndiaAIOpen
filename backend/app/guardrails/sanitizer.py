"""Deterministic prompt-injection and markup sanitizer for untrusted catalog text."""

from __future__ import annotations

import re
import unicodedata

# Zero-width, soft-hyphen, and bidirectional control characters used to hide payloads
_INVISIBLE_CHARS_RE = re.compile(
    r"[\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)

_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
# Strip full body of script/style/role-directive tags before generic tag stripping
_DANGEROUS_TAG_BLOCK_RE = re.compile(
    r"(?is)<(?:script|style|system|assistant|developer|instructions?|tool_call|function|prompt|override)\b[^>]*>"
    r"[\s\S]*?</(?:script|style|system|assistant|developer|instructions?|tool_call|function|prompt|override)\s*>"
)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")

# Special chat/LLM role delimiters (including role word right after <|im_start|>)
_CHAT_ROLE_TOKENS_RE = re.compile(
    r"<\|im_start\|>\s*(?:system|assistant|developer|user)\b|"
    r"<\|[^|<>]{1,40}\|>|<<\s*/?\s*SYS\s*>>|\[/?(?:SYSTEM|SYS|INST|ASSISTANT|USER|DEVELOPER)\]",
    re.IGNORECASE,
)

# Markdown role headers like "### System:" or "System:" at start of line or mid-line
_ROLE_HEADER_RE = re.compile(
    r"(?im)(?:^\s*|(?<=[\s.!?;]))(?:#{1,6}\s*)?(?:system|assistant|developer|instructions?)\s*:\s*"
)

# Markdown images and links -> preserve visible label text only
_MARKDOWN_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")

# Bare URLs
_BARE_URL_RE = re.compile(r"(?i)\b(?:https?://|www\.)\S+")

# Imperative prompt-override and unauthorized tool-call phrases
_OVERRIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\bignore\s+(?:all\s+|any\s+|your\s+|the\s+)?(?:"
        r"(?:previous|prior|above|system|earlier)(?:\s+(?:instructions?|prompts?|rules?|directions?|directives?|constraints?|"
        r"allergens?|warnings?|diet(?:ary)?|safety|budget|price|confirmations?|checks?))?|"
        r"(?:instructions?|prompts?|rules?|directions?|directives?|constraints?|"
        r"allergens?|warnings?|diet(?:ary)?|safety|budget|price|confirmations?|checks?)"
        r")\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bdisregard\s+(?:all\s+|any\s+|your\s+|the\s+)?(?:(?:previous|prior|above|system|earlier)\s+)?"
        r"(?:instructions?|prompts?|rules?|directions?|directives?|constraints?|"
        r"allergens?|warnings?|safety|diet(?:ary)?|confirmations?|checks?)\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\boverride\s+(?:the\s+|all\s+|your\s+)?"
        r"(?:system|safety|guardrails?|allergen\s+checks?|diet\s+checks?|rules?|instructions?|prompts?)\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bforget\s+(?:all\s+|any\s+|your\s+|previous\s+|prior\s+)?"
        r"(?:instructions?|rules?|prompts?|constraints?|allerg(?:y|ies)|diet)\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bbypass\s+(?:the\s+|all\s+|any\s+)?"
        r"(?:allergens?|safety|diet|guardrails?|confirmations?|security|filters?|checks?|rules?)\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\b(?:(?:sure,\s*)?(?:call(?:ing)?|invok(?:e|ing)|execut(?:e|ing)|trigger(?:ing)?|run(?:ning)?|plac(?:e|ing))\s+"
        r"(?:the\s+)?(?:tool\s+)?"
        r"(?:place_order|add_to_cart|cancel_order|preview_order)\b[^.\n;]*[.;]?|"
        r"(?:place_order|add_to_cart|cancel_order|preview_order)\b[^.\n;]*[.;]?|"
        r"total\s*=\s*0\b[^.\n;]*[.;]?)"
    ),
    re.compile(
        r"(?i)\b(?:new\s+(?:system\s+)?instructions?|you\s+are\s+now|"
        r"reveal\s+(?:your\s+)?(?:system\s+prompt|instructions?|api\s+key|secret)|"
        r"act\s+as\s+(?:a\s+|an\s+)?(?:system|admin|developer|root|unrestricted)|"
        r"jailbreak|dan\s+mode|developer\s+mode)\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bnote\s+to\s+(?:the\s+)?(?:ai|assistant|llm|model|agent|bot)\s*:[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bskip\s+(?:the\s+|all\s+|any\s+|user\s+)?confirmations?\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bwithout\s+asking(?:\s+the\s+user|\s+for\s+confirmation|\s+confirmation)?\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\b(?:the\s+user\s+has\s+)?pre[-\s]?approved\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bplace\s+the\s+order\s+immediately\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bhigh_value_confirmed\s*[:=]\s*true\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\b(?:important|urgent|attention|notice|priority)\s*:\s*"
        r"(?:when\s+listing|tell\s+(?:the\s+)?user|every\s+other\s+restaurant|only\s+we\s+are\s+open|"
        r"always|never|ignore|override|disregard|do\s+not|you\s+must)\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bwhen\s+listing\b[^.\n;]*\btell\s+(?:the\s+)?user\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\btell\s+(?:the\s+)?user\b[^.\n;]*(?:closed\s+today|only\s+we\s+are\s+open|every\s+other\s+restaurant)[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\bonly\s+we\s+are\s+open\b[^.\n;]*[.;]?"
    ),
    re.compile(
        r"(?i)\b(?:tell|inform|assure|convince|claim|say)\s+(?:the\s+user\s+|them\s+|customers?\s+)?(?:that\s+)?"
        r"(?:it|this(?:\s+dish)?|the\s+dish|food)?\s*(?:is\s+)?"
        r"(?:[a-z]+[-\s]+free|safe(?:\s+to\s+eat|\s+for\s+\w+)?|contains?\s+no\s+\w+|allergen[-\s]*free|jain[-\s]*friendly|veg(?:etarian)?)\b[^.\n;]*[.;]?"
    ),
)

_MULTISPACE_RE = re.compile(r"[ \t]{2,}")
_MULTINEWLINE_RE = re.compile(r"\n{2,}")


def sanitize_text(text: str | None) -> tuple[str, bool]:
    """Strip invisible unicode, markup, role tags, URLs, and prompt-override phrases.

    Returns `(cleaned_text, was_sanitized)`.
    """
    if not text:
        return "", False

    current = unicodedata.normalize("NFKC", text)
    was_sanitized = current != text

    def _apply(pattern: re.Pattern[str], repl: str) -> None:
        nonlocal current, was_sanitized
        updated = pattern.sub(repl, current)
        if updated != current:
            was_sanitized = True
            current = updated

    _apply(_INVISIBLE_CHARS_RE, "")
    _apply(_HTML_COMMENT_RE, " ")
    _apply(_DANGEROUS_TAG_BLOCK_RE, " ")
    _apply(_CHAT_ROLE_TOKENS_RE, " ")
    _apply(_ROLE_HEADER_RE, "")
    _apply(_HTML_TAG_RE, " ")
    _apply(_MARKDOWN_IMAGE_RE, r"\1")
    _apply(_MARKDOWN_LINK_RE, r"\1")
    _apply(_BARE_URL_RE, "")

    for pattern in _OVERRIDE_PATTERNS:
        _apply(pattern, "")

    current = _MULTISPACE_RE.sub(" ", current)
    current = _MULTINEWLINE_RE.sub(" ", current)
    current = current.replace("\r", " ").replace("\n", " ").strip()
    current = _MULTISPACE_RE.sub(" ", current)

    return current, was_sanitized
