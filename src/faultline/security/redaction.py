"""Secret and PII patterns shared by the log renderer and the prompt sanitizer.

Pattern matching is a net, not the control: the control is never logging request headers or
bodies, and never passing raw telemetry to a model. The net catches what slips through.
"""

import re

REDACTED = "[REDACTED]"
# The redaction rules as released. Evidence and snapshots record it, and replay applies the
# version they recorded (M1 plan, condition 2). Version "1" is the M0 behavior; the versioned
# registry arrives with the log tools (M1 slice 4).
REDACTION_VERSION = "1"

# A secret starts after a character that is not alphanumeric: `\b` would miss `OPENAI_KEY_sk-...`,
# since `_` counts as a word character.
_START = r"(?<![A-Za-z0-9])"
_KEY_WORDS = (
    r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)"
)
_KEY_NAME = rf"[A-Za-z0-9_.-]*{_KEY_WORDS}[A-Za-z0-9_.-]*"
_SECRET_VALUES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+"), rf"\1 {REDACTED}"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), f"://{REDACTED}@"),
    # `key=value`, `key: value` and JSON `"key": "value"` where the key names a secret. Over-masks
    # on purpose, for example `max_tokens=4096`.
    (
        re.compile(rf"(?i){_START}({_KEY_NAME}[\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s\"',;&]+)"),
        rf"\1{REDACTED}",
    ),
    (re.compile(rf"{_START}(sk-[A-Za-z0-9_-]{{8,}}|hf_[A-Za-z0-9]{{8,}})"), REDACTED),
    (
        re.compile(rf"{_START}(gh[pousr]_[A-Za-z0-9]{{20,}}|github_pat_[A-Za-z0-9_]{{20,}})"),
        REDACTED,
    ),
    (re.compile(rf"{_START}xox[abposr]-[A-Za-z0-9-]{{10,}}"), REDACTED),
    (re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])"), REDACTED),
    # JSON Web Tokens: three base64url segments, the first one a JSON header.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), REDACTED),
)
_EMAIL = (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]")


def redact_secrets(text: str) -> str:
    """Mask secret-shaped substrings: bearer and basic credentials, URL credentials, values of
    secret-named keys, `sk-`, `hf_`, GitHub, Slack and AWS access keys, and JWTs. Pure."""
    for pattern, replacement in _SECRET_VALUES:
        text = pattern.sub(replacement, text)
    return text


def redact_pii(text: str) -> str:
    """Mask e-mail addresses. Pure. More PII classes arrive with the log tools (M1)."""
    pattern, replacement = _EMAIL
    return pattern.sub(replacement, text)
