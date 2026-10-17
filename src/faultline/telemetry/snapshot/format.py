"""Snapshot format (SPEC 5.5, frozen by M1 plan condition 1, version 2 since 2026-10-17): files,
windows, manifest.

A snapshot is a directory `<cases_dir>/<case_id>/` with these files:
- `case.yaml`, evaluation side only (ADR 0010): the case (`SnapshotCase`): T0, the three
  windows, decoy times, demo version, scenario parameters, the alert that starts the
  investigation, and the label when the chaos lab wrote one (M2). No agent-side code reads it;
- `meta.json`: the manifest (`SnapshotMeta`): metric catalog hash, step, redaction version, OK
  trace sampling rate, tool versions, the recording commit, the sha256 of every other file, and
  the extents of the data (what the replay backend can serve);
- the data the agent side reads: `metrics.parquet`, `traces.parquet`, `logs.parquet` (SPEC 5.5
  columns, `parquet.py`), `alerts.json`, `changes.json`, `status.json`, `topology.json`.

Windows of the case (REFERENCES 15 and 21):
- `history`: the catalog series only; starts at least `MIN_HISTORY` (2 h) before T0, so a
  forecasting model has a real context window (M6).
- `control`: a fault-free window, disjoint from the incident and ending before the injection and
  every decoy change; localization compares it with the incident (Nezha).
- `incident`: contains T0.
Traces, logs, changes and alerts cover `control.start` to `incident.end` (`event_window`). The
service graph covers the reference window of the case's alert (`telemetry.reference`), which the
agent side derives from the alert alone.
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
    # The alert whose start sets the investigation's windows (ADR 0010): the first one that
    # started after T0, chosen when recording. None until then.
    trigger_alert: Fingerprint | None = None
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
        for name, window in (("control", control), ("incident", incident)):
            if window.start < history.start or window.end > history.end:
                raise ValueError(f"the {name} window must lie inside the history window")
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
    """What the snapshot's data covers: the limits of the replay backend, which needs no case."""

    metrics: TimeWindow  # catalog series and changes (the case's history window)
    events: TimeWindow  # traces, logs and alerts (the case's event window)
    topology: TimeWindow  # the service graph: the reference window of the case's alert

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
    extents: SnapshotExtents
    files: dict[str, Sha256]

    @model_validator(mode="after")
    def _lists_every_file(self) -> Self:
        if set(self.files) != set(MANIFEST_FILES):
            raise ValueError(f"the manifest must list exactly {sorted(MANIFEST_FILES)}")
        return self
