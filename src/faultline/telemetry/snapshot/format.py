"""Snapshot format (SPEC 5.5, frozen by M1 plan condition 1): files, windows, manifest.

A snapshot is a directory `<cases_dir>/<case_id>/` with these files:
- `case.yaml`: the case (`SnapshotCase`): T0, the three windows, decoy times, demo version,
  scenario parameters, and the label when the chaos lab wrote one (M2);
- `meta.json`: the manifest (`SnapshotMeta`): metric catalog hash, step, redaction version, OK
  trace sampling rate, tool versions and the sha256 of every other file;
- `metrics.parquet`, `traces.parquet`, `logs.parquet`: SPEC 5.5 columns (`parquet.py`);
- `alerts.json`, `changes.json`, `status.json`, `topology.json`.

Windows (REFERENCES 15 and 21):
- `history`: the catalog series only; starts at least `MIN_HISTORY` (2 h) before T0, so a
  forecasting model has a real context window (M6).
- `control`: a fault-free window, disjoint from the incident and ending before the injection and
  every decoy change; localization compares it with the incident (Nezha).
- `incident`: contains T0.
Traces, logs, changes and alerts cover `control.start` to `incident.end` (`event_window`).
"""

from datetime import datetime, timedelta
from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from faultline.domain.base import Contract, TimeWindow
from faultline.domain.contracts import CaseLabel, SafeId
from faultline.domain.time import UtcDatetime

FORMAT_VERSION: Final = "1"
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
DATA_FILES: Final = (
    CASE_FILE,
    METRICS_FILE,
    TRACES_FILE,
    LOGS_FILE,
    ALERTS_FILE,
    CHANGES_FILE,
    STATUS_FILE,
    TOPOLOGY_FILE,
)

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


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


class SnapshotMeta(Contract):
    format_version: Literal["1"]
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
    files: dict[str, Sha256]

    @model_validator(mode="after")
    def _lists_every_data_file(self) -> Self:
        if set(self.files) != set(DATA_FILES):
            raise ValueError(f"the manifest must list exactly {sorted(DATA_FILES)}")
        return self
