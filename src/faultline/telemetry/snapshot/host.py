"""The recording host's swap activity, a data-quality annotation of a snapshot (owner, 2026-10-18).

Run 1 of the M1 acceptance (2026-10-18) pushed the Windows page file to 27.7 GB and the VM's
swap to 3.8 GB. The acceptance run samples the VM's swap counters once a minute into a CSV
(`deploy/otel-demo/m1_acceptance.sh`, `host_sampler`), and `faultline snapshot record
--host-samples` sums them over the case's reference window and its incident window into
`meta.json` (`format.HostSwap`), and marks the snapshot degraded for latencies when a sampled
minute of either window swapped more than `format.LATENCY_DEGRADED_KIB_PER_MIN`, so M3 and M6
can leave the case out of latency analyses. An annotation, never a reason to refuse a case.

The CSV has a header line and one sample per line, with these columns (others are ignored):
`utc`, the end of the sampled interval, ISO 8601 with an offset; `seconds`, its length;
`swap_in_kib` and `swap_out_kib`, what vmstat shows as si and so, from the kernel's pswpin and
pswpout counters, as totals over the interval.
"""

import csv
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from faultline.domain.base import TimeWindow
from faultline.domain.errors import SnapshotError, TimestampError
from faultline.telemetry.snapshot.format import (
    LATENCY_DEGRADED_KIB_PER_MIN,
    HostSwap,
    SwapActivity,
)
from faultline.telemetry.timeparse import from_iso8601

COLUMNS: Final = ("utc", "seconds", "swap_in_kib", "swap_out_kib")
MAX_BYTES: Final = 16 * 1024 * 1024  # a run of a day at one sample a minute is under 200 KiB
MAX_SECONDS: Final = 24 * 3600


@dataclass(frozen=True)
class HostSample:
    """One sample: the host swapped `swap_in_kib` in and `swap_out_kib` out over the `seconds`
    ending at `end`."""

    end: datetime
    seconds: int
    swap_in_kib: int
    swap_out_kib: int

    @property
    def start(self) -> datetime:
        return self.end - timedelta(seconds=self.seconds)

    @property
    def kib_per_min(self) -> int:
        """The sample's rate, in and out together, as a whole number of KiB a minute."""
        return (self.swap_in_kib + self.swap_out_kib) * 60 // self.seconds


def read_host_samples(path: Path) -> list[HostSample]:
    """Parse the sampler's CSV. A missing column, a naive time, a count that is not a whole
    number or an interval over a day is refused (`SnapshotError`), never read as zero."""
    try:
        if path.stat().st_size > MAX_BYTES:
            raise SnapshotError(f"{path.name}: larger than {MAX_BYTES} bytes")
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SnapshotError(f"cannot read the host samples: {path.name}") from error
    reader = csv.DictReader(text.splitlines())
    missing = [column for column in COLUMNS if column not in (reader.fieldnames or ())]
    if missing:
        raise SnapshotError(f"{path.name}: no column {', '.join(missing)}")
    samples = []
    for number, row in enumerate(reader, start=2):
        try:
            samples.append(_sample(row))
        except (ValueError, TimestampError) as error:
            raise SnapshotError(f"{path.name} line {number}: {error}") from error
    return samples


def _sample(row: dict[str, str | None]) -> HostSample:
    seconds, swap_in, swap_out = (_count(row, column) for column in COLUMNS[1:])
    if not 0 < seconds <= MAX_SECONDS:
        raise ValueError(f"seconds must be from 1 to {MAX_SECONDS}")
    return HostSample(
        end=from_iso8601(row["utc"] or ""), seconds=seconds, swap_in_kib=swap_in,
        swap_out_kib=swap_out,
    )  # fmt: skip


def _count(row: dict[str, str | None], column: str) -> int:
    text = (row.get(column) or "").strip()
    if not text.isdigit():  # no sign, no fraction, no blank: a lost reading is not a zero
        raise ValueError(f"{column} must be a whole number, not {text!r}")
    return int(text)


def swap_activity(samples: Iterable[HostSample], window: TimeWindow) -> SwapActivity:
    """Sum the samples whose interval and the window share more than an instant. Pure."""
    kept = [s for s in samples if s.start < window.end and window.start < s.end]
    swapped_in = sum(s.swap_in_kib for s in kept)
    swapped_out = sum(s.swap_out_kib for s in kept)
    peak = max((s.kib_per_min for s in kept), default=0)
    return SwapActivity(
        samples=len(kept),
        swapped_in_kib=swapped_in,
        swapped_out_kib=swapped_out,
        peak_kib_per_min=peak,
        active=None if not kept else swapped_in + swapped_out > 0,
        latency_degraded=None if not kept else peak > LATENCY_DEGRADED_KIB_PER_MIN,
    )


def swap_over(
    samples: Iterable[HostSample], reference_window: TimeWindow, incident: TimeWindow
) -> HostSwap:
    """The annotation `meta.json` carries, over the two windows the recorder derives. Pure."""
    samples = list(samples)
    reference = swap_activity(samples, reference_window)
    over_incident = swap_activity(samples, incident)
    sampled = [window for window in (reference, over_incident) if window.samples]
    return HostSwap(
        latency_degraded_above_kib_per_min=LATENCY_DEGRADED_KIB_PER_MIN,
        latency_degraded=None if not sampled else any(w.latency_degraded for w in sampled),
        reference_window=reference,
        incident=over_incident,
    )


def describe(annotation: HostSwap) -> str:
    """One line for the CLI. Pure."""
    windows = "; ".join(
        f"{name}: {_describe(activity)}"
        for name, activity in (
            ("reference window", annotation.reference_window),
            ("incident", annotation.incident),
        )
    )
    threshold = annotation.latency_degraded_above_kib_per_min
    if annotation.latency_degraded is None:
        verdict = "unknown (no sample)"
    elif annotation.latency_degraded:
        verdict = f"degraded (a sampled minute over {threshold} KiB/min)"
    else:
        verdict = f"not degraded (no sampled minute over {threshold} KiB/min)"
    return f"{windows}; latencies: {verdict}"


def _describe(activity: SwapActivity) -> str:
    if activity.active is None:
        return "no sample"
    state = "active" if activity.active else "inactive"
    return (
        f"{activity.samples} sample(s), {activity.swapped_in_kib} KiB in,"
        f" {activity.swapped_out_kib} KiB out ({state}, peak {activity.peak_kib_per_min} KiB/min)"
    )
