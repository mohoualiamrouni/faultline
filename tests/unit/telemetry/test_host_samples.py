"""The recording host's swap activity in `meta.json` (owner, 2026-10-18): `snapshot.host`."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from faultline.domain.base import TimeWindow
from faultline.domain.errors import SnapshotError
from faultline.telemetry.snapshot import host
from faultline.telemetry.snapshot.format import (
    LATENCY_DEGRADED_KIB_PER_MIN,
    HostSwap,
    SwapActivity,
)
from faultline.telemetry.snapshot.host import (
    HostSample,
    describe,
    read_host_samples,
    swap_activity,
    swap_over,
)

T = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
MIN = timedelta(minutes=1)
HEADER = "utc,seconds,swap_in_kib,swap_out_kib,swap_used_mib,windows_available_mib\n"


def sample(end_minutes: int, swap_in: int = 0, swap_out: int = 0, seconds: int = 60) -> HostSample:
    return HostSample(
        end=T + end_minutes * MIN, seconds=seconds, swap_in_kib=swap_in, swap_out_kib=swap_out
    )


def test_the_samplers_csv_is_read_with_its_extra_columns_ignored(tmp_path: Path) -> None:
    path = tmp_path / "host.csv"
    path.write_text(
        HEADER
        + "2026-10-20T12:01:00Z,60,0,0,55,1914\n2026-10-20T14:02:00+02:00,61,4096,8192,56,\n",
        encoding="utf-8",
    )
    assert read_host_samples(path) == [sample(1), sample(2, 4096, 8192, seconds=61)]
    assert sample(2, seconds=61).start == T + 2 * MIN - timedelta(seconds=61)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("2026-10-20T12:01:00,60,0,0,,", "ISO 8601"),  # a naive time
        ("2026-10-20T12:01:00Z,60,,0,,", "swap_in_kib must be a whole number, not ''"),  # lost
        ("2026-10-20T12:01:00Z,60,-1,0,,", "swap_in_kib must be a whole number"),
        ("2026-10-20T12:01:00Z,60,1.5,0,,", "swap_in_kib must be a whole number"),
        ("2026-10-20T12:01:00Z,60,0,x,,", "swap_out_kib must be a whole number"),
        ("2026-10-20T12:01:00Z,0,0,0,,", "seconds must be from 1 to 86400"),
        ("2026-10-20T12:01:00Z,86401,0,0,,", "seconds must be from 1 to 86400"),
    ],
)
def test_a_bad_sample_is_refused_with_its_line(tmp_path: Path, line: str, message: str) -> None:
    """A lost reading is never read as zero: that would claim the host did not swap."""
    path = tmp_path / "host.csv"
    path.write_text(HEADER + "2026-10-20T12:00:00Z,60,0,0,,\n" + line + "\n", encoding="utf-8")
    with pytest.raises(SnapshotError, match=rf"host\.csv line 3: .*{message}"):
        read_host_samples(path)


def test_a_missing_column_file_or_an_oversized_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "host.csv"
    path.write_text("utc,seconds,swap_in_kib\n", encoding="utf-8")
    with pytest.raises(SnapshotError, match=r"host\.csv: no column swap_out_kib"):
        read_host_samples(path)
    with pytest.raises(SnapshotError, match=r"cannot read the host samples: missing\.csv"):
        read_host_samples(tmp_path / "missing.csv")
    monkeypatch.setattr(host, "MAX_BYTES", 10)
    with pytest.raises(SnapshotError, match="larger than 10 bytes"):
        read_host_samples(path)


def test_samples_count_when_they_share_more_than_an_instant_with_the_window() -> None:
    window = TimeWindow(start=T, end=T + 10 * MIN)
    inside = sample(5, swap_in=4)
    ends_at_start = sample(0, swap_in=8)  # (T - 1 min, T]: an instant only
    starts_at_end = sample(11, swap_in=16)  # (T + 10 min, T + 11 min]
    overlaps_start = sample(1, swap_in=32, seconds=90)  # (T - 30 s, T + 1 min]
    overlaps_end = sample(11, swap_out=64, seconds=90)  # (T + 9 min 30 s, T + 11 min]
    samples = [inside, ends_at_start, starts_at_end, overlaps_start, overlaps_end]
    assert swap_activity(samples, window) == SwapActivity(
        samples=3, swapped_in_kib=36, swapped_out_kib=64, peak_kib_per_min=42, active=True,
        latency_degraded=False,
    )  # fmt: skip


def test_no_sample_over_the_window_is_unknown_and_no_movement_is_inactive() -> None:
    window = TimeWindow(start=T, end=T + 10 * MIN)
    assert swap_activity([sample(30, swap_in=4)], window) == SwapActivity(
        samples=0, swapped_in_kib=0, swapped_out_kib=0, peak_kib_per_min=0, active=None,
        latency_degraded=None,
    )  # fmt: skip
    assert swap_activity([sample(1), sample(2)], window) == SwapActivity(
        samples=2, swapped_in_kib=0, swapped_out_kib=0, peak_kib_per_min=0, active=False,
        latency_degraded=False,
    )  # fmt: skip


SAMPLES = st.lists(
    st.builds(
        HostSample,
        end=st.integers(min_value=-120, max_value=120).map(lambda m: T + m * MIN),
        seconds=st.integers(min_value=1, max_value=600),
        swap_in_kib=st.integers(min_value=0, max_value=1 << 20),
        swap_out_kib=st.integers(min_value=0, max_value=1 << 20),
    ),
    max_size=40,
)
WINDOWS = st.tuples(st.integers(-60, 60), st.integers(1, 60)).map(  # never empty
    lambda p: TimeWindow(start=T + p[0] * MIN, end=T + (p[0] + p[1]) * MIN)
)
KIB = st.integers(min_value=0, max_value=1 << 20)


@given(SAMPLES, WINDOWS, KIB, KIB)
def test_a_sample_inside_adds_its_counts_and_one_outside_changes_nothing(
    samples: list[HostSample], window: TimeWindow, swap_in: int, swap_out: int
) -> None:
    base = swap_activity(samples, window)
    inside = HostSample(end=window.end, seconds=1, swap_in_kib=swap_in, swap_out_kib=swap_out)
    outside = HostSample(end=window.start, seconds=60, swap_in_kib=swap_in, swap_out_kib=swap_out)
    added = swap_activity([*samples, inside], window)
    assert added.samples == base.samples + 1
    assert added.swapped_in_kib == base.swapped_in_kib + swap_in
    assert added.swapped_out_kib == base.swapped_out_kib + swap_out
    assert added.active is (added.swapped_in_kib + added.swapped_out_kib > 0)
    assert added.peak_kib_per_min == max(base.peak_kib_per_min, (swap_in + swap_out) * 60)
    assert added.latency_degraded is (added.peak_kib_per_min > LATENCY_DEGRADED_KIB_PER_MIN)
    assert swap_activity([*samples, outside], window) == base
    assert base.active is (
        None if base.samples == 0 else base.swapped_in_kib + base.swapped_out_kib > 0
    )


REFERENCE = TimeWindow(start=T - 32 * MIN, end=T - 12 * MIN)
INCIDENT = TimeWindow(start=T - 2 * MIN, end=T + 5 * MIN)


def test_the_annotation_covers_the_two_windows_it_is_given() -> None:
    annotation = swap_over([sample(-20, swap_out=100), sample(3, swap_in=4)], REFERENCE, INCIDENT)
    assert annotation == HostSwap(
        latency_degraded_above_kib_per_min=16384,
        latency_degraded=False,
        reference_window=SwapActivity(
            samples=1,
            swapped_in_kib=0,
            swapped_out_kib=100,
            peak_kib_per_min=100,
            active=True,
            latency_degraded=False,
        ),
        incident=SwapActivity(
            samples=1,
            swapped_in_kib=4,
            swapped_out_kib=0,
            peak_kib_per_min=4,
            active=True,
            latency_degraded=False,
        ),
    )
    assert describe(annotation) == (
        "reference window: 1 sample(s), 0 KiB in, 100 KiB out (active, peak 100 KiB/min);"
        " incident: 1 sample(s), 4 KiB in, 0 KiB out (active, peak 4 KiB/min);"
        " latencies: not degraded (no sampled minute over 16384 KiB/min)"
    )
    assert describe(swap_over([sample(-7)], REFERENCE, INCIDENT)) == (
        "reference window: no sample; incident: no sample; latencies: unknown (no sample)"
    )
    assert describe(swap_over([sample(3)], REFERENCE, INCIDENT)) == (
        "reference window: no sample;"
        " incident: 1 sample(s), 0 KiB in, 0 KiB out (inactive, peak 0 KiB/min);"
        " latencies: not degraded (no sampled minute over 16384 KiB/min)"
    )


def test_the_latency_threshold_is_fixed_before_run_2() -> None:
    """16 MiB swapped in and out within a sampled minute (owner, 2026-10-18): a change is a
    decision taken before a run, never after reading its data."""
    assert LATENCY_DEGRADED_KIB_PER_MIN == 16 * 1024


@pytest.mark.parametrize(
    ("kib", "seconds", "degraded"),
    [
        (16384, 60, False),  # at the threshold: not over it
        (16385, 60, True),
        (16384, 59, True),  # a shorter sample at the same volume: a higher rate
        (8192, 30, False),  # 16384 KiB/min exactly
        (8193, 30, True),
    ],
)
def test_a_sampled_minute_over_the_threshold_marks_the_snapshot_degraded(
    kib: int, seconds: int, degraded: bool
) -> None:
    """The rate is the sample's KiB, in and out together, scaled to a minute."""
    busy = HostSample(end=T + 3 * MIN, seconds=seconds, swap_in_kib=kib - 1, swap_out_kib=1)
    annotation = swap_over([sample(-20), busy], REFERENCE, INCIDENT)
    assert annotation.incident.latency_degraded is degraded
    assert annotation.reference_window.latency_degraded is False
    assert annotation.latency_degraded is degraded
    assert annotation.incident.peak_kib_per_min == kib * 60 // seconds
    if degraded:
        assert describe(annotation).endswith(
            "latencies: degraded (a sampled minute over 16384 KiB/min)"
        )


@given(SAMPLES, WINDOWS)
def test_degraded_exactly_when_the_busiest_sample_is_over_the_threshold(
    samples: list[HostSample], window: TimeWindow
) -> None:
    activity = swap_activity(samples, window)
    kept = [s for s in samples if s.start < window.end and window.start < s.end]
    rates = [(s.swap_in_kib + s.swap_out_kib) * 60 // s.seconds for s in kept]
    assert activity.peak_kib_per_min == max(rates, default=0)
    assert activity.latency_degraded is (
        None if not kept else max(rates) > LATENCY_DEGRADED_KIB_PER_MIN
    )
    annotation = swap_over(samples, window, window)
    assert annotation.latency_degraded is activity.latency_degraded


NONE = {"samples": 0, "swapped_in_kib": 0, "swapped_out_kib": 0, "peak_kib_per_min": 0,
        "active": None, "latency_degraded": None}  # fmt: skip
IDLE = {"samples": 1, "swapped_in_kib": 0, "swapped_out_kib": 0, "peak_kib_per_min": 0,
        "active": False, "latency_degraded": False}  # fmt: skip
BUSY = {"samples": 1, "swapped_in_kib": 4, "swapped_out_kib": 0, "peak_kib_per_min": 4,
        "active": True, "latency_degraded": False}  # fmt: skip
THRASHING = {**BUSY, "swapped_in_kib": 20000, "peak_kib_per_min": 20000, "latency_degraded": True}


@pytest.mark.parametrize(
    "fields",
    [
        {**NONE, "active": False},
        {**NONE, "swapped_in_kib": 4},
        {**NONE, "peak_kib_per_min": 4},
        {**NONE, "latency_degraded": False},
        {**IDLE, "active": None},
        {**IDLE, "active": True},
        {**IDLE, "latency_degraded": None},
        {**BUSY, "active": False},
        {**BUSY, "swapped_in_kib": -4},
    ],
)
def test_an_inconsistent_activity_is_refused(fields: dict[str, object]) -> None:
    """`active` is never a free claim: a hand-edited meta.json cannot say idle over swapping."""
    with pytest.raises(ValidationError):
        SwapActivity.model_validate(fields)
    for valid in (NONE, IDLE, BUSY, THRASHING):
        SwapActivity.model_validate(valid)


@pytest.mark.parametrize(
    ("threshold", "flag", "reference", "incident"),
    [
        (16384, True, IDLE, BUSY),  # no window over the threshold
        (16384, False, IDLE, THRASHING),  # one is
        (16384, None, IDLE, NONE),  # a sampled window: never None
        (16384, False, NONE, NONE),  # no sample anywhere: None
        (30000, True, IDLE, THRASHING),  # the peak is under this threshold: the flags must say so
        (0, False, NONE, NONE),  # no threshold
    ],
)
def test_flags_that_contradict_the_recorded_threshold_are_refused(
    threshold: int, flag: bool | None, reference: dict[str, object], incident: dict[str, object]
) -> None:
    """The rule travels with the data: the flags must follow the threshold meta.json names."""
    fields = {"latency_degraded_above_kib_per_min": threshold, "latency_degraded": flag,
              "reference_window": reference, "incident": incident}  # fmt: skip
    with pytest.raises(ValidationError):
        HostSwap.model_validate(fields)
    degraded = HostSwap.model_validate({**fields, "latency_degraded": True, "incident": THRASHING,
                                        "latency_degraded_above_kib_per_min": 16384})  # fmt: skip
    assert degraded.latency_degraded is True
