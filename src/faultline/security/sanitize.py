"""Sanitized text: the only form in which a value may enter a prompt (CLAUDE.md rule 5).

`sanitize` is the one way to build `SanitizedText`. It runs four steps, in this order:

1. NFKC normalization, so compatibility forms such as fullwidth `sk-` (U+FF53 U+FF4B U+FF0D)
   become the ASCII the secret patterns look for. It also folds ligatures and superscripts.
2. Remove every format character (Unicode category Cf: bidirectional controls, zero-width
   characters, soft hyphens, tag characters that can carry hidden instructions), unassigned tag
   code points, and control characters except tab and newline. This runs before masking, so an
   invisible character cannot split a secret and hide it from step 3.
3. Mask secret-shaped substrings, e-mail addresses and card numbers with a redaction version
   (`faultline.security.redaction`; the current one unless the caller replays an older one).
4. Cap the length, keeping the head, and record that the value was cut and its original length.
   The gateway copies this onto the call record (CLAUDE.md rule 4: a cut is never silent).

Out of scope, on purpose: homoglyphs (Cyrillic U+0455 for `s`) and combining marks inside a key.
Telemetry carries real keys in ASCII; a homoglyph "key" is not usable against the service it
names, and folding confusables would corrupt legitimate non-Latin text.

The gateway accepts only `SanitizedText` as a prompt variable, so an unredacted model, dict or raw
string cannot be rendered into a prompt by accident. Wrapping the value as data (tags, `tojson`)
is the prompt's job.
"""

import unicodedata
from typing import Final

from faultline.security.redaction import Redactor, redactor

DEFAULT_MAX_CHARS: Final = 8000

_TAGS = range(0xE0000, 0xE0080)  # includes unassigned tag code points (category Cn)
_KEPT_CONTROLS = {"\t", "\n"}
_TOKEN = object()


def is_removed(char: str) -> bool:
    """True for a character that `sanitize` removes. Pure."""
    category = unicodedata.category(char)
    if category == "Cf" or ord(char) in _TAGS:
        return True
    return category == "Cc" and char not in _KEPT_CONTROLS


class SanitizedText:
    """Text that went through `sanitize`. Build it with `sanitize`, never directly. Immutable."""

    __slots__ = ("original_chars", "removed_chars", "text", "truncated_chars")

    text: str
    original_chars: int  # length of the raw value, before any step
    removed_chars: int  # invisible and control characters removed
    truncated_chars: int  # characters cut by the length cap

    def __init__(
        self,
        text: str,
        *,
        original_chars: int,
        removed_chars: int,
        truncated_chars: int,
        _token: object,
    ) -> None:
        if _token is not _TOKEN:
            raise TypeError("SanitizedText is built by faultline.security.sanitize.sanitize only")
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "original_chars", original_chars)
        object.__setattr__(self, "removed_chars", removed_chars)
        object.__setattr__(self, "truncated_chars", truncated_chars)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("SanitizedText is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("SanitizedText is immutable")

    @property
    def truncated(self) -> bool:
        return self.truncated_chars > 0

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        return (
            f"SanitizedText(len={len(self.text)}, original={self.original_chars}, "
            f"removed={self.removed_chars}, truncated={self.truncated_chars})"
        )

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SanitizedText) and other.text == self.text

    def __hash__(self) -> int:
        return hash(self.text)


def sanitize(
    raw: str, *, max_chars: int = DEFAULT_MAX_CHARS, rules: Redactor | None = None
) -> SanitizedText:
    """Normalize, remove invisible characters, mask secrets and PII, then cap the length. Pure.

    `rules` is the redaction version to apply: the current one by default (prompts), the recorded
    one when evidence is replayed (tools).
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    normalized = unicodedata.normalize("NFKC", raw.replace("\r\n", "\n"))
    visible = "".join(char for char in normalized if not is_removed(char))
    masked = (rules or redactor()).text(visible)
    truncated = max(0, len(masked) - max_chars)
    if truncated:
        masked = f"{masked[:max_chars]}\n[truncated {truncated} characters]"
    return SanitizedText(
        masked,
        original_chars=len(raw),
        removed_chars=len(normalized) - len(visible),
        truncated_chars=truncated,
        _token=_TOKEN,
    )
