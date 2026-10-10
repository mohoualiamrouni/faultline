"""Timestamps as the backends emit them, converted to aware UTC datetimes (CLAUDE.md rule 13).

Timestamp misalignment is a known top failure mode of RCA agents (REFERENCES 1), so every
timestamp that enters Faultline from a backend goes through one of these functions. Epoch values
are UTC by definition. Text must carry an offset (`Z` or `+02:00`): naive text raises
`TimestampError`, it is never assumed to be UTC. Precision is the microsecond, the resolution of
`datetime`: nanosecond inputs are truncated toward the past, the same way in live and replay mode,
so parity is unaffected.

Every input, whatever its type or size, either parses to a time in [`EARLIEST`, `LATEST`] or raises
`TimestampError`: text is capped at `MAX_TEXT` characters and a number's magnitude is checked
before any arithmetic, so a hostile value cannot raise another exception type or spend seconds of
CPU (security review of slice 2, finding 5). All functions are pure.
"""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from typing import Final

from faultline.domain.errors import TimestampError

EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
EARLIEST: Final = EPOCH
LATEST: Final = datetime(2200, 1, 1, tzinfo=UTC)
MAX_TEXT: Final = 40
_NS_PER_US: Final = 1000
_MAX_SECONDS: Final = int((LATEST - EPOCH).total_seconds())


def from_unix_seconds(value: float | int | str) -> datetime:
    """Prometheus: `[1790000000.123, "0.5"]` sample timestamps, in seconds as a number.

    Converted through the decimal text of the number (`repr` of a float is its shortest exact
    form), so `1790000000.123` is 123000 µs, not the binary float's 122999.906 µs.
    """
    if isinstance(value, bool) or not isinstance(value, float | int | str):
        raise TimestampError("unix seconds: not a number")
    text = repr(value) if isinstance(value, float) else str(value).strip()
    if len(text) > MAX_TEXT:
        raise TimestampError("unix seconds: too long")
    try:
        seconds = Decimal(text)
    except InvalidOperation as error:
        raise TimestampError("unix seconds: not a number") from error
    if not seconds.is_finite() or not 0 <= seconds <= _MAX_SECONDS:
        raise TimestampError("unix seconds: out of range")
    micros = (seconds * 1_000_000).to_integral_value(rounding=ROUND_FLOOR)
    return _checked(EPOCH + timedelta(microseconds=int(micros)))


def from_unix_millis(value: int | str) -> datetime:
    """Epoch milliseconds, as some OpenSearch fields and Alertmanager annotations carry them."""
    millis = _integer(value, "unix milliseconds", _MAX_SECONDS * 1000)
    return _checked(EPOCH + timedelta(milliseconds=millis))


def from_unix_nanos(value: int | str) -> datetime:
    """OTLP JSON (`startTimeUnixNano`, a decimal string in Jaeger's v3 API), truncated to µs."""
    nanos = _integer(value, "unix nanoseconds", _MAX_SECONDS * 1_000_000_000)
    return _checked(EPOCH + timedelta(microseconds=nanos // _NS_PER_US))


def from_iso8601(value: str) -> datetime:
    """RFC 3339 and ISO 8601 text with an offset: OpenSearch `@timestamp`, Jaeger, Alertmanager.

    Fractions longer than six digits are truncated to microseconds.
    """
    if not isinstance(value, str):
        raise TimestampError("ISO 8601: not text")
    if len(value) > MAX_TEXT:
        raise TimestampError("ISO 8601: too long")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError as error:
        raise TimestampError("ISO 8601: malformed timestamp") from error
    if parsed.utcoffset() is None:
        raise TimestampError("ISO 8601: timestamp has no offset; naive time is never assumed UTC")
    try:
        return _checked(parsed.astimezone(UTC))
    except OverflowError as error:
        raise TimestampError("ISO 8601: out of range") from error


def ensure_utc(value: datetime) -> datetime:
    """An aware datetime converted to UTC; a naive one raises `TimestampError`."""
    if value.utcoffset() is None:
        raise TimestampError("naive datetime; naive time is never assumed UTC")
    return value.astimezone(UTC)


def to_unix_seconds(value: datetime) -> float:
    """Aware datetime to epoch seconds, for query parameters (Prometheus `start`, `end`)."""
    return (ensure_utc(value) - EPOCH) / timedelta(seconds=1)


def to_rfc3339(value: datetime) -> str:
    """Aware datetime to RFC 3339 text in UTC with a `Z` suffix, for query parameters (Jaeger,
    OpenSearch, Prometheus); microseconds only when non-zero."""
    return ensure_utc(value).isoformat().replace("+00:00", "Z")


def to_unix_nanos(value: datetime) -> int:
    """Aware datetime to epoch nanoseconds, exact (integer microseconds times 1000)."""
    return ((ensure_utc(value) - EPOCH) // timedelta(microseconds=1)) * _NS_PER_US


def _integer(value: int | str, what: str, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise TimestampError(f"{what}: not an integer")
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            raise TimestampError(f"{what}: too long")
        try:
            value = int(value)
        except ValueError as error:
            raise TimestampError(f"{what}: not an integer") from error
    if not 0 <= value <= maximum:
        raise TimestampError(f"{what}: out of range")
    return value


def _checked(value: datetime) -> datetime:
    if not EARLIEST <= value <= LATEST:
        raise TimestampError("timestamp outside 1970 to 2200")
    return value
