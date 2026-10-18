"""Snapshot format (SPEC 5.5, frozen by M1 plan condition 1, version 2 since 2026-10-17): files,
windows, manifest.

A snapshot is a directory `<cases_dir>/<case_id>/` with these files:
- `case.yaml`, evaluation side only (ADR 0010): the case (`SnapshotCase`): T0, the three
  windows, decoy times, demo version, scenario parameters, the alert that starts the
  investigation, and the label when the chaos lab wrote one (M2). No agent-side code reads it;
- `meta.json`: the manifest (`SnapshotMeta`): metric catalog hash, step, redaction version, OK
  trace sampling rate, tool versions, the recording commit, the sha256 of every other file, the
  extents of the data (what the replay backend can serve) and, when the recorder was given the
  host's samples, whether the host swapped during the reference window and the incident
  (`HostSwap`, a data-quality annotation);
- the data the agent side reads: `metrics.parquet`, `traces.parquet`, `logs.parquet` (SPEC 5.5
  columns, `parquet.py`), `alerts.json`, `changes.json`, `status.json`, `topology.json`.

Windows of the case (REFERENCES 15 and 21), all on the evaluation side:
- `history`: the catalog series' extent, from 2 h 15 min before the case's alert; it starts at
  least `MIN_HISTORY` (2 h) before T0, so a forecasting model has a real context window (M6).
- `control`: a fault-free window, disjoint from the incident and ending before the injection and
  every decoy change; localization compares it with the incident (Nezha).
- `incident`: contains T0, and may end after the recorded data, which stops 5 minutes after the
  case's alert while the fault is still on: evaluation code cuts it at `extents.events.end`.
The data's extents come from the case's alert, never from these windows (ADR 0010,
`telemetry.reference`): traces, logs and alerts from 47 minutes before it, everything up to
5 minutes after it, and the service graph over its reference window. The agent side reads
`DataMeta`, the part of `meta.json` that says nothing of the case or of when it was recorded.
"""

from datetime import datetime, timedelta
from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from faultline.domain.base import Contract, TimeWindow
from faultline.domain.contracts import CaseLabel, SafeId
from faultline.domain.time import UtcDatetime

FORMAT_VERSION: Final = "2"
MIN_HISTORY: Final = timedelta(hours=2)
DEFAULT_CONTROL = (timedelta(minutes=-32), timedelta(minutes=-12))  # relative to T0
DEFAULT_INCIDENT_LEAD: Final = timedelta(minutes=2)

# A sampled minute that swapped more than this, in and out together, marks the snapshot
# degraded for latencies (owner, 2026-10-18, fixed before run 2 of the M1 acceptance): about 70
# page reads a second on this machine's virtual disk, each a stall of the faulting thread, where
# run 1 averaged over 700 MiB a minute. M3 and M6 leave such a case out of latency analyses. The
# threshold is written into `meta.json` next to the flags, so a snapshot carries its own rule.
LATENCY_DEGRADED_KIB_PER_MIN: Final = 16 * 1024

CASE_FILE: Final = "case.yaml"
META_FILE: Final = "meta.json"
METRICS_FILE: Final = "metrics.parquet"
TRACES_FILE: Final = "traces.parquet"
LOGS_FILE: Final = "logs.parquet"
ALERTS_FILE: Final = "alerts.json"
CHANGES_FILE: Final = "changes.json"
STATUS_FILE: Final = "status.json"
TOPOLOGY_FILE: Final = "topology.json"
# What the agent side reads. `case.yaml` is not among them (ADR 0010).
DATA_FILES: Final = (
    METRICS_FILE,
    TRACES_FILE,
    LOGS_FILE,
    ALERTS_FILE,
    CHANGES_FILE,
    STATUS_FILE,
    TOPOLOGY_FILE,
)
MANIFEST_FILES: Final = (CASE_FILE, *DATA_FILES)  # every file `meta.json` hashes

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]  # as Alertmanager writes it


class TriggerAlert(Contract):
    """The alert a case's investigation starts from. One label set can fire twice, so the start
    is part of its identity (evaluation review, 2026-10-17)."""

    fingerprint: Fingerprint
    starts_at: UtcDatetime


class SnapshotWindows(Contract):
    history: TimeWindow
    control: TimeWindow
    incident: TimeWindow

    @property
    def event_window(self) -> TimeWindow:
        """The range traces, logs, changes and alerts cover."""
        return TimeWindow(start=self.control.start, end=self.incident.end)

    @classmethod
    def around(cls, t0: datetime, incident_end: datetime) -> "SnapshotWindows":
        """The default windows for an injection at `t0` observed until `incident_end`."""
        control_start, control_end = DEFAULT_CONTROL
        return cls(
            history=TimeWindow(start=t0 - MIN_HISTORY, end=incident_end),
            control=TimeWindow(start=t0 + control_start, end=t0 + control_end),
            incident=TimeWindow(start=t0 - DEFAULT_INCIDENT_LEAD, end=incident_end),
        )


class SnapshotCase(Contract):
    case_id: SafeId
    demo_version: Annotated[str, Field(min_length=1)]
    t0: UtcDatetime
    windows: SnapshotWindows
    decoy_times: tuple[UtcDatetime, ...] = ()
    scenario: dict[str, str] = Field(default_factory=dict)
    # The alert whose start sets the investigation's windows and the data's extents (ADR 0010):
    # the first incident alert that started from T0, chosen when recording. None until then.
    trigger_alert: TriggerAlert | None = None
    label: CaseLabel | None = None

    @model_validator(mode="after")
    def _windows_fit_the_case(self) -> Self:
        history, control, incident = (
            self.windows.history,
            self.windows.control,
            self.windows.incident,
        )
        if history.start > self.t0 - MIN_HISTORY:
            raise ValueError("history must start at least 2 h before T0")
        if control.start < history.start or control.end > history.end:
            raise ValueError("the control window must lie inside the history window")
        # The recorded data may end while the fault is still on (ADR 0010: 5 minutes after the
        # case's alert), so only the incident's start and T0 must lie inside the history.
        if incident.start < history.start or self.t0 > history.end:
            raise ValueError("the incident's start and T0 must lie inside the history window")
        if control.end > incident.start:
            raise ValueError("the control window must end before the incident window starts")
        if control.end > min((self.t0, *self.decoy_times)):
            raise ValueError("the control window must end before the injection and every decoy")
        if not incident.start <= self.t0 <= incident.end:
            raise ValueError("the incident window must contain T0")
        if self.label is not None and (
            self.label.case_id != self.case_id or self.label.injected_at != self.t0
        ):
            raise ValueError("the label must name this case and its T0")
        return self


class SnapshotExtents(Contract):
    """What the snapshot's data covers, from the case's alert alone (ADR 0010): the limits of the
    replay backend, which needs no case."""

    metrics: TimeWindow  # catalog series and changes: A - 2 h 15 min to A + 5 min
    events: TimeWindow  # traces, logs and alerts: A - 47 min to A + 5 min
    topology: TimeWindow  # the service graph: the alert's reference window

    @model_validator(mode="after")
    def _nested(self) -> Self:
        if not (
            self.metrics.start <= self.events.start
            and self.events.end <= self.metrics.end
            and self.events.start <= self.topology.start
            and self.topology.end <= self.events.end
        ):
            raise ValueError("the topology window must lie in the events, and they in the metrics")
        return self


class SwapActivity(Contract):
    """The recording host's swap activity over one window of the case, summed from the samples
    the acceptance run takes once a minute (`host.py`). Swapping slows every demo service and
    the collector, so latencies, gaps in the series and dropped spans over the window may be the
    host's, not the fault's: a data-quality annotation, never a reason to refuse a case (owner,
    2026-10-18)."""

    samples: Annotated[int, Field(ge=0)]  # samples whose interval overlaps the window
    swapped_in_kib: Annotated[int, Field(ge=0)]
    swapped_out_kib: Annotated[int, Field(ge=0)]
    peak_kib_per_min: Annotated[int, Field(ge=0)]  # the busiest sample's rate, in and out together
    active: bool | None  # None without a sample over the window
    latency_degraded: bool | None  # None without a sample; else the peak is over the threshold

    @model_validator(mode="after")
    def _active_follows_the_counts(self) -> Self:
        moved = self.swapped_in_kib + self.swapped_out_kib
        if self.samples == 0 and (moved or self.peak_kib_per_min):
            raise ValueError("without a sample, nothing can have been swapped")
        expected = None if self.samples == 0 else moved > 0
        if self.active is not expected:
            raise ValueError("active must be None without a sample, else whether any KiB moved")
        if (self.latency_degraded is None) != (self.samples == 0):
            raise ValueError("latency_degraded is None exactly without a sample")
        return self


class HostSwap(Contract):
    """`SwapActivity` over the case's reference window and over its incident window, cut at the
    data's end when the incident outlasts the data, and whether the snapshot is degraded for
    latencies: a sampled minute of either window swapped more than the threshold written here
    (`LATENCY_DEGRADED_KIB_PER_MIN` when recorded). Evaluation side only: the incident window
    is the case's."""

    latency_degraded_above_kib_per_min: Annotated[int, Field(gt=0)]
    latency_degraded: bool | None  # None without a sample over either window
    reference_window: SwapActivity
    incident: SwapActivity

    @model_validator(mode="after")
    def _flags_follow_the_rule(self) -> Self:
        threshold = self.latency_degraded_above_kib_per_min
        windows = (self.reference_window, self.incident)
        for window in windows:
            expected = None if window.samples == 0 else window.peak_kib_per_min > threshold
            if window.latency_degraded is not expected:
                raise ValueError("a window is degraded exactly when its peak is over the threshold")
        sampled = [window for window in windows if window.samples]
        expected = None if not sampled else any(window.latency_degraded for window in sampled)
        if self.latency_degraded is not expected:
            raise ValueError("the snapshot is degraded exactly when a sampled window is")
        return self


class SnapshotMeta(Contract):
    format_version: Literal["2"]
    snapshot_id: SafeId
    recorded_at: UtcDatetime
    metric_catalog_sha256: Sha256
    metric_step_s: Annotated[int, Field(gt=0)]
    # The resolution the collector gave span metrics when recorded (M1 slice 6, owner's decision).
    span_metrics_flush_interval_s: Annotated[int, Field(gt=0)]
    redaction_version: Annotated[str, Field(pattern=r"^[1-9][0-9]*$")]
    ok_trace_sample_pct: Annotated[int, Field(ge=0, le=100)]
    tool_versions: dict[str, str]
    # The Faultline commit that recorded the snapshot (owner, 2026-10-17): `snapshot record`
    # refuses a checkout whose tracked files differ from it. None for generated fixtures.
    faultline_commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")] | None = None
    # The sha256 of the Prometheus alert rules that chose the case's alert (evaluation review,
    # 2026-10-17); None for generated fixtures.
    alert_rules_sha256: Sha256 | None = None
    extents: SnapshotExtents
    files: dict[str, Sha256]
    # The host's swap activity over the case's windows (owner, 2026-10-18); None when the recorder
    # was given no host samples, as for generated fixtures.
    host_swap: HostSwap | None = None

    @model_validator(mode="after")
    def _lists_every_file(self) -> Self:
        if set(self.files) != set(MANIFEST_FILES):
            raise ValueError(f"the manifest must list exactly {sorted(MANIFEST_FILES)}")
        return self

    def data_meta(self) -> "DataMeta":
        return DataMeta.model_validate(self.model_dump(include=set(DataMeta.model_fields)))


class DataMeta(Contract):
    """The part of `meta.json` the agent side reads (security and evaluation reviews,
    2026-10-17). Not the recording time, which follows T0 by minutes, nor the manifest, whose
    `case.yaml` hash a dictionary of plausible cases would reverse."""

    snapshot_id: SafeId
    metric_catalog_sha256: Sha256
    metric_step_s: Annotated[int, Field(gt=0)]
    span_metrics_flush_interval_s: Annotated[int, Field(gt=0)]
    redaction_version: Annotated[str, Field(pattern=r"^[1-9][0-9]*$")]
    ok_trace_sample_pct: Annotated[int, Field(ge=0, le=100)]
    extents: SnapshotExtents
