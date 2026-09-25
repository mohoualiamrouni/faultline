"""Sanitized text: the only form in which a value may enter a prompt (CLAUDE.md rule 5).

`sanitize` is the one way to build `SanitizedText`. It runs three steps, in this order:

1. Remove invisible and control characters: bidirectional controls, zero-width characters, Unicode
   tag characters (U+E0000 to U+E007F, which can carry hidden instructions) and C0/C1 controls
   except tab and newline. This runs first, so a zero-width character cannot split a secret and
   hide it from step 2.
2. Mask secret-shaped substrings and e-mail addresses (`faultline.security.redaction`).
3. Cap the length, keeping the head and saying how many characters were cut.

The gateway accepts only `SanitizedText` as a prompt variable, so an unredacted model, dict or raw
string cannot be rendered into a prompt by accident. Wrapping the value as data (tags, JSON
encoding) is the prompt's job; see `prompts/gateway/probe.yaml`.
"""

import unicodedata
from typing import Final

from faultline.security.redaction import redact_pii, redact_secrets

DEFAULT_MAX_CHARS: Final = 8000

_BIDI = {
    0x061C,  # arabic letter mark
    0x200E,  # left-to-right mark
    0x200F,  # right-to-left mark
    *range(0x202A, 0x202F),  # embeddings, overrides, pop directional formatting
    *range(0x2066, 0x206A),  # isolates
}
_ZERO_WIDTH = {0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x180E}
_TAGS = range(0xE0000, 0xE0080)
_KEPT_CONTROLS = {"\t", "\n"}
_TOKEN = object()


def is_removed(char: str) -> bool:
    """True for a character that `sanitize` removes. Pure."""
    code = ord(char)
    if code in _BIDI or code in _ZERO_WIDTH or code in _TAGS:
        return True
    return unicodedata.category(char) == "Cc" and char not in _KEPT_CONTROLS


class SanitizedText:
    """Text that went through `sanitize`. Build it with `sanitize`, never directly."""

    __slots__ = ("removed_chars", "text", "truncated_chars")

    def __init__(
        self, text: str, removed_chars: int, truncated_chars: int, *, _token: object
    ) -> None:
        if _token is not _TOKEN:
            raise TypeError("SanitizedText is built by faultline.security.sanitize.sanitize only")
        self.text = text
        self.removed_chars = removed_chars
        self.truncated_chars = truncated_chars

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        return (
            f"SanitizedText(len={len(self.text)}, removed={self.removed_chars}, "
            f"truncated={self.truncated_chars})"
        )

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SanitizedText) and other.text == self.text

    def __hash__(self) -> int:
        return hash(self.text)


def sanitize(raw: str, *, max_chars: int = DEFAULT_MAX_CHARS) -> SanitizedText:
    """Remove invisible characters, mask secrets and PII, then cap the length. Pure."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    visible = "".join(char for char in raw.replace("\r\n", "\n") if not is_removed(char))
    removed = len(raw.replace("\r\n", "\n")) - len(visible)
    masked = redact_pii(redact_secrets(visible))
    truncated = max(0, len(masked) - max_chars)
    if truncated:
        masked = f"{masked[:max_chars]}\n[truncated {truncated} characters]"
    return SanitizedText(masked, removed, truncated, _token=_TOKEN)
