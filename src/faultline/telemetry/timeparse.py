"""Timestamps as the backends emit them, converted to aware UTC datetimes (CLAUDE.md rule 13).

Timestamp misalignment is a known top failure mode of RCA agents (REFERENCES 1), so every
timestamp that enters Faultline from a backend goes through one of these functions. Epoch values
are UTC by definition. Text must carry an offset (`Z` or `+02:00`): naive text raises
`TimestampError`, it is never assumed to be UTC. Precision is the microsecond, the resolution of
`datetime`: nanosecond inputs are truncated toward the past, the same way in live and replay mode,
so parity is unaffected. All functions are pure.
"""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal, InvalidOperation

from faultline.domain.errors import TimestampError

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_NS_PER_US = 1000


def from_unix_seconds(value: float | int | str) -> datetime:
    """Prometheus: `[1790000000.123, "0.5"]` sample timestamps, in seconds as a number.

    Converted through the decimal text of the number (`repr` of a float is its shortest exact
    form), so `1790000000.123` is 123000 µs, not the binary float's 122999.906 µs.
    """
    if isinstance(value, bool):
        raise TimestampError("unix seconds: not a number")
    try:
        seconds = Decimal(repr(value) if isinstance(value, float) else str(value).strip())
    except InvalidOperation as error:
        raise TimestampError("unix seconds: not a number") from error
    if not seconds.is_finite():
        raise TimestampError("unix seconds: not finite")
    micros = (seconds * 1_000_000).to_integral_value(rounding=ROUND_FLOOR)
    return EPOCH + timedelta(microseconds=int(micros))


def from_unix_millis(value: int | str) -> datetime:
    """Epoch milliseconds, as some OpenSearch fields and Alertmanager annotations carry them."""
    return EPOCH + timedelta(milliseconds=_integer(value, "unix milliseconds"))


def from_unix_nanos(value: int | str) -> datetime:
    """OTLP JSON (`startTimeUnixNano`, a decimal string in Jaeger's v3 API), truncated to µs."""
    return EPOCH + timedelta(microseconds=_integer(value, "unix nanoseconds") // _NS_PER_US)


def from_iso8601(value: str) -> datetime:
    """RFC 3339 and ISO 8601 text with an offset: OpenSearch `@timestamp`, Jaeger, Alertmanager.

    Fractions longer than six digits are truncated to microseconds.
    """
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError as error:
        raise TimestampError("ISO 8601: malformed timestamp") from error
    if parsed.utcoffset() is None:
        raise TimestampError("ISO 8601: timestamp has no offset; naive time is never assumed UTC")
    return parsed.astimezone(UTC)


def ensure_utc(value: datetime) -> datetime:
    """An aware datetime converted to UTC; a naive one raises `TimestampError`."""
    if value.utcoffset() is None:
        raise TimestampError("naive datetime; naive time is never assumed UTC")
    return value.astimezone(UTC)


def to_unix_seconds(value: datetime) -> float:
    """Aware datetime to epoch seconds, for query parameters (Prometheus `start`, `end`)."""
    return (ensure_utc(value) - EPOCH) / timedelta(seconds=1)


def to_unix_nanos(value: datetime) -> int:
    """Aware datetime to epoch nanoseconds, exact (integer microseconds times 1000)."""
    return ((ensure_utc(value) - EPOCH) // timedelta(microseconds=1)) * _NS_PER_US


def _integer(value: int | str, what: str) -> int:
    if isinstance(value, bool):
        raise TimestampError(f"{what}: not an integer")
    try:
        return int(value)
    except ValueError as error:
        raise TimestampError(f"{what}: not an integer") from error
