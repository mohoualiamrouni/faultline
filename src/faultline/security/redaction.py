"""Secret and PII patterns shared by the log renderer and the prompt sanitizer.

Pattern matching is a net, not the control: the control is never logging request headers or
bodies, and never passing raw telemetry to a model. The net catches what slips through.
"""

import re

REDACTED = "[REDACTED]"

_SECRET_VALUES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+"), rf"\1 {REDACTED}"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), f"://{REDACTED}@"),
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{8,}|hf_[A-Za-z0-9]{8,})"), REDACTED),
)
_EMAIL = (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]")


def redact_secrets(text: str) -> str:
    """Mask secret-shaped substrings: bearer and basic credentials, URL credentials, `sk-` and
    `hf_` keys. Pure."""
    for pattern, replacement in _SECRET_VALUES:
        text = pattern.sub(replacement, text)
    return text


def redact_pii(text: str) -> str:
    """Mask e-mail addresses. Pure. More PII classes arrive with the log tools (M1)."""
    pattern, replacement = _EMAIL
    return pattern.sub(replacement, text)
