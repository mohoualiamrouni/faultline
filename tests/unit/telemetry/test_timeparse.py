"""Timestamps at the backend edges (CLAUDE.md rule 13): normalized to UTC or rejected."""

from datetime import UTC, datetime, timedelta, timezone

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
