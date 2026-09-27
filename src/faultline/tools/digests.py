"""Formatting shared by digest builders. Pure and byte-stable: the same full result always gives
the same digest, which is what parity compares (SPEC 4.2).

Numbers use four significant digits, times are UTC with a `Z`, and any text that came from
telemetry or the change feed goes through `sanitize` and is JSON-quoted, so it cannot break a line
or carry invisible characters into a digest (SPEC 6.4 rule 4; the full data-block wrapping arrives
with the log tools in slice 4).
"""

import json
import math
from dataclasses import dataclass, field
from datetime import datetime

from faultline.domain.base import TimeWindow
from faultline.security.sanitize import sanitize
from faultline.tools.stats import Z_CAP

QUOTED_MAX_CHARS = 200


@dataclass(frozen=True)
class Digest:
    header: list[str]
    rows: list[str] = field(default_factory=list)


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
    """Untrusted text: sanitized, capped, JSON-quoted."""
    if text is None:
        return "null"
    return json.dumps(sanitize(text, max_chars=QUOTED_MAX_CHARS).text, ensure_ascii=False)
