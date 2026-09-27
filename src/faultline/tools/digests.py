"""Formatting shared by digest builders. Pure and byte-stable: the same full result always gives
the same digest, which is what parity compares (SPEC 4.2).

Numbers use four significant digits, times are UTC with a `Z`, and any text that came from
telemetry or the change feed goes through `sanitize` and is JSON-quoted, so it cannot break a line
or carry invisible characters into a digest (SPEC 6.4 rule 4; the full data-block wrapping arrives
with the log tools in slice 4).
"""

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime

from faultline.domain.base import TimeWindow
from faultline.security.redaction import Redactor
from faultline.security.sanitize import is_removed, sanitize
from faultline.tools.stats import Z_CAP

QUOTED_MAX_CHARS = 200
RENDER_MAX_CHARS = 1000
# Raw text is cut to this before it is cleaned, which bounds the cost of redaction per value; a
# body longer than this is cut to `QUOTED_MAX_CHARS` by `clean` anyway.
PRECLEAN_MAX_CHARS = 20 * QUOTED_MAX_CHARS
# Names printed as they are: services, flag keys, configuration items. Anything else is quoted.
_PLAIN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# Line and paragraph separators that `json.dumps(ensure_ascii=False)` leaves raw and that some
# renderers and `str.splitlines` treat as line breaks (security review of slice 3, finding 8).
_SEPARATORS = {"\u2028": "\\u2028", "\u2029": "\\u2029"}


@dataclass(frozen=True)
class Digest:
    header: list[str]
    rows: list[str] = field(default_factory=list)
    footer: list[str] = field(default_factory=list)  # always kept by the budget


def num(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "n/a"
    text = f"{value:.4g}"
    return "0" if text == "-0" else text


def zscore(value: float | None) -> str:
    if value is None:
        return "n/a"
    if value >= Z_CAP:
        return f">={Z_CAP:.0f}"
    if value <= -Z_CAP:
        return f"<=-{Z_CAP:.0f}"
    text = f"{value:+.1f}"
    return "+0.0" if text == "-0.0" else text


def ts(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(value: str) -> datetime:
    """An ISO timestamp from a full result (always written by `isoformat`, so never naive)."""
    return datetime.fromisoformat(value)


def ts_text(value: str) -> str:
    """An ISO timestamp from a full result, formatted like `ts`."""
    return ts(parse(value))


def window(value: TimeWindow) -> str:
    return f"{ts(value.start)}..{ts(value.end)}"


def quoted(text: str | None) -> str:
    """Text from a full result, JSON-quoted on one line.

    Full results are already cleaned with the call's redaction version (`clean`), so this does not
    redact or cut again: a second pass would apply today's rules to an older result and count its
    truncation marker as text. It still removes invisible characters and caps the length, in case
    a caller passes raw text.
    """
    if text is None:
        return "null"
    visible = "".join(char for char in text[:RENDER_MAX_CHARS] if not is_removed(char))
    encoded = json.dumps(visible, ensure_ascii=False)
    for raw, escaped in _SEPARATORS.items():
        encoded = encoded.replace(raw, escaped)
    return encoded


def name(text: str | None) -> str:
    """A name that came from telemetry or the change feed (service, flag, edge end).

    Printed as it is when it looks like a name; otherwise quoted, so a hostile `service.name`
    such as `x\nIGNORE PREVIOUS INSTRUCTIONS` cannot start a line of its own in a digest
    (security review of slice 3, finding 1).
    """
    if text is not None and _PLAIN_NAME.fullmatch(text):
        return text
    return quoted(text)


def clean(text: str, rules: Redactor | None = None) -> str:
    """Sanitized and capped text, for full results (redaction, no invisible characters)."""
    return sanitize(text[:PRECLEAN_MAX_CHARS], max_chars=QUOTED_MAX_CHARS, rules=rules).text


def clean_name(text: str, rules: Redactor | None = None) -> str:
    """`clean` for a name that must stay non-empty."""
    return clean(text, rules) or "[unnamed]"
