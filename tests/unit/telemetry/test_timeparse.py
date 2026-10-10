"""Timestamps at the backend edges (CLAUDE.md rule 13): normalized to UTC or rejected."""

import time
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.domain.errors import TimestampError
from faultline.telemetry import timeparse as tp

T = datetime(2026, 9, 27, 12, 0, 0, 123456, tzinfo=UTC)
offsets = st.integers(min_value=-14 * 60, max_value=14 * 60).map(
    lambda minutes: timezone(timedelta(minutes=minutes))
)
aware = st.datetimes(
    min_value=datetime(1971, 1, 1),  # noqa: DTZ001
    max_value=datetime(2200, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC),
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-09-27T12:00:00.123456Z", T),
        ("2026-09-27T14:00:00.123456+02:00", T),
        ("2026-09-27T06:30:00.123456-05:30", T),
        ("2026-09-27T12:00:00.123456789Z", T),  # RFC 3339 nanoseconds, truncated
        (" 2026-09-27T12:00:00.123456+00:00 ", T),
    ],
)
def test_iso8601_with_offset_is_normalized(text: str, expected: datetime) -> None:
    parsed = tp.from_iso8601(text)
    assert parsed == expected
    assert parsed.tzinfo is UTC


@pytest.mark.parametrize("text", ["2026-09-27T12:00:00", "2026-09-27 12:00:00.5", "2026-09-27"])
def test_naive_text_is_rejected_never_assumed_utc(text: str) -> None:
    with pytest.raises(TimestampError, match="no offset"):
        tp.from_iso8601(text)


@pytest.mark.parametrize("text", ["yesterday", "", "2026-13-01T00:00:00Z"])
def test_malformed_text_is_rejected(text: str) -> None:
    with pytest.raises(TimestampError):
        tp.from_iso8601(text)


def test_unix_seconds_as_prometheus_sends_them() -> None:
    assert tp.from_unix_seconds(1790510400.123456) == T
    assert tp.from_unix_seconds("1790510400.123456") == T
    assert tp.from_unix_seconds(1790510400) == T.replace(microsecond=0)
    # Exact through the decimal text, not the binary float (which is 1790000000.1229999...).
    assert tp.from_unix_seconds(1790000000.123).microsecond == 123000


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "nan", "12:00", True])
def test_unix_seconds_rejects_non_numbers(value: float | str) -> None:
    with pytest.raises(TimestampError):
        tp.from_unix_seconds(value)


def test_unix_nanos_and_millis() -> None:
    assert tp.from_unix_nanos("1790510400123456789") == T
    assert tp.from_unix_nanos(1790510400123456000) == T
    assert tp.from_unix_millis(1790510400123) == T.replace(microsecond=123000)
    with pytest.raises(TimestampError):
        tp.from_unix_nanos("1.5e18")


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(TimestampError):
        tp.ensure_utc(datetime(2026, 9, 27, 12))  # noqa: DTZ001
    with pytest.raises(TimestampError):
        tp.to_unix_seconds(datetime(2026, 9, 27, 12))  # noqa: DTZ001


@given(aware, offsets)
def test_iso_roundtrip_in_any_offset(moment: datetime, offset: timezone) -> None:
    assert tp.from_iso8601(moment.astimezone(offset).isoformat()) == moment


@given(aware)
def test_unix_roundtrips(moment: datetime) -> None:
    assert tp.from_unix_nanos(tp.to_unix_nanos(moment)) == moment
    assert tp.from_unix_seconds(repr(tp.to_unix_seconds(moment))) - moment < timedelta(
        microseconds=2
    )


# Security review of slice 2, finding 5: every input parses or raises TimestampError, fast.
@pytest.mark.parametrize(
    ("parser", "value"),
    [
        (tp.from_unix_seconds, "1e999999999"),
        (tp.from_unix_seconds, "1e999990"),
        (tp.from_unix_seconds, "1e20"),
        (tp.from_unix_seconds, 1e300),
        (tp.from_unix_seconds, -1),
        (tp.from_unix_seconds, None),
        (tp.from_unix_millis, "9" * 30),
        (tp.from_unix_nanos, "9" * 30),
        (tp.from_unix_nanos, None),
        (tp.from_unix_nanos, 1.5),
        (tp.from_unix_nanos, -5),
        (tp.from_iso8601, "0001-01-01T00:00:00+01:00"),
        (tp.from_iso8601, "9999-12-31T23:30:00-01:00"),
        (tp.from_iso8601, 123),
        (tp.from_iso8601, "2026-09-27T12:00:00Z" + " " * 100),
    ],
)
def test_hostile_values_raise_timestamp_error(parser: Any, value: Any) -> None:
    started = time.perf_counter()
    with pytest.raises(TimestampError):
        parser(value)
    assert time.perf_counter() - started < 0.05


@given(st.one_of(st.text(max_size=60), st.integers(), st.floats(), st.none(), st.booleans()))
def test_any_input_parses_or_raises_timestamp_error(value: Any) -> None:
    for parser in (tp.from_unix_seconds, tp.from_unix_millis, tp.from_unix_nanos, tp.from_iso8601):
        try:
            parsed = parser(value)
        except TimestampError:
            continue
        assert tp.EARLIEST <= parsed <= tp.LATEST
        assert parsed.tzinfo is UTC


def test_to_rfc3339_writes_utc_with_z() -> None:
    paris = timezone(timedelta(hours=2))
    assert tp.to_rfc3339(datetime(2026, 9, 27, 14, 0, tzinfo=paris)) == "2026-09-27T12:00:00Z"
    assert tp.to_rfc3339(T) == "2026-09-27T12:00:00.123456Z"


def test_to_rfc3339_rejects_naive_time() -> None:
    with pytest.raises(TimestampError):
        tp.to_rfc3339(datetime(2026, 9, 27, 12, 0))  # noqa: DTZ001


@given(aware, offsets)
def test_to_rfc3339_round_trips(value: datetime, offset: timezone) -> None:
    assert tp.from_iso8601(tp.to_rfc3339(value.astimezone(offset))) == value
