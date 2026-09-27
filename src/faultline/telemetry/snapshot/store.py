"""Write and load snapshot directories (SPEC 5.5, `format.py`).

`write_snapshot` puts every row in canonical order, checks it lies in the window its file covers,
writes the files, then writes `meta.json` with the sha256 of each. A snapshot is immutable: writing
over an existing directory is refused. `load_snapshot` checks the id, the manifest and every hash
before anything reads the data, so replay never runs on a modified or partial snapshot.
"""

import hashlib
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import yaml
from pydantic import TypeAdapter, ValidationError

from faultline import __version__
from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert, SafeId
from faultline.domain.errors import SnapshotError
from faultline.telemetry.metric_catalog import STEP, catalog_sha256
from faultline.telemetry.snapshot import parquet
from faultline.telemetry.snapshot.format import (
    ALERTS_FILE,
    CASE_FILE,
    CHANGES_FILE,
    DATA_FILES,
    FORMAT_VERSION,
    LOGS_FILE,
    META_FILE,
    METRICS_FILE,
    STATUS_FILE,
    TOPOLOGY_FILE,
    TRACES_FILE,
    SnapshotCase,
    SnapshotMeta,
)
from faultline.telemetry.types import (
    ChangeEvent,
    LogRecord,
    Series,
    SpanRecord,
    TopologyEdge,
    UpstreamStatus,
)

_SNAPSHOT_ID: Final[TypeAdapter[str]] = TypeAdapter(SafeId)


@dataclass(frozen=True)
class SnapshotContents:
    """Everything a snapshot holds, already redacted. Order does not matter: writing sorts it."""

    case: SnapshotCase
    series: Sequence[Series]
    spans: Sequence[SpanRecord]
    logs: Sequence[LogRecord]
    alerts: Sequence[Alert] = ()
    changes: Sequence[ChangeEvent] = ()
    status: Sequence[UpstreamStatus] = ()
    topology: Sequence[TopologyEdge] = ()


@dataclass(frozen=True)
class LoadedSnapshot:
    directory: Path
    case: SnapshotCase
    meta: SnapshotMeta
    alerts: tuple[Alert, ...] = field(default=())
    changes: tuple[ChangeEvent, ...] = field(default=())
    status: tuple[UpstreamStatus, ...] = field(default=())
    topology: tuple[TopologyEdge, ...] = field(default=())


def snapshot_dir(cases_dir: Path, snapshot_id: str) -> Path:
    """The directory of a snapshot. The id is checked before it becomes part of a path."""
    try:
        _SNAPSHOT_ID.validate_python(snapshot_id)
    except ValidationError as error:
        raise SnapshotError("invalid snapshot id") from error
    return cases_dir / snapshot_id


def write_snapshot(
    cases_dir: Path,
    contents: SnapshotContents,
    *,
    recorded_at: datetime,
    redaction_version: str,
    ok_trace_sample_pct: int,
) -> SnapshotMeta:
    case = contents.case
    directory = snapshot_dir(cases_dir, case.case_id)
    if directory.exists():
        raise SnapshotError(f"snapshot {case.case_id} already exists; snapshots are immutable")
    series = sorted(contents.series, key=lambda entry: (entry.metric, entry.service))
    spans = sorted(contents.spans, key=lambda span: (span.start_ts, span.trace_id, span.span_id))
    logs = sorted(contents.logs, key=lambda log: (log.ts, log.service, log.body))
    _check_inside(
        "series point",
        [point.ts for entry in series for point in entry.points],
        case.windows.history,
    )
    events = case.windows.event_window
    _check_inside("span", [span.start_ts for span in spans], events)
    _check_inside("log", [log.ts for log in logs], events)
    _check_inside("alert", [alert.starts_at for alert in contents.alerts], events)
    _check_inside("change", [change.ts_latest for change in contents.changes], case.windows.history)

    directory.mkdir(parents=True)
    _write_text(directory / CASE_FILE, yaml.safe_dump(case.model_dump(mode="json"), sort_keys=True))
    parquet.write_metrics(directory / METRICS_FILE, series)
    parquet.write_traces(directory / TRACES_FILE, spans)
    parquet.write_logs(directory / LOGS_FILE, logs)
    _write_models(
        directory / ALERTS_FILE, sorted(contents.alerts, key=lambda a: (a.starts_at, a.fingerprint))
    )
    _write_models(
        directory / CHANGES_FILE, sorted(contents.changes, key=lambda c: (c.ts_latest, c.id))
    )
    _write_models(directory / STATUS_FILE, sorted(contents.status, key=lambda s: s.provider))
    _write_models(
        directory / TOPOLOGY_FILE, sorted(contents.topology, key=lambda e: (e.caller, e.callee))
    )
    meta = SnapshotMeta(
        format_version=FORMAT_VERSION,
        snapshot_id=case.case_id,
        recorded_at=recorded_at,
        metric_catalog_sha256=catalog_sha256(),
        metric_step_s=int(STEP.total_seconds()),
        redaction_version=redaction_version,
        ok_trace_sample_pct=ok_trace_sample_pct,
        tool_versions={"faultline": __version__, "pyarrow": parquet.PYARROW_VERSION},
        files={name: file_sha256(directory / name) for name in DATA_FILES},
    )
    _write_text(directory / META_FILE, _json(meta.model_dump(mode="json")))
    return meta


def load_snapshot(cases_dir: Path, snapshot_id: str) -> LoadedSnapshot:
    """Load and verify a snapshot: id, manifest, every file hash, and the case."""
    directory = snapshot_dir(cases_dir, snapshot_id)
    if directory.is_symlink() or not directory.is_dir():
        raise SnapshotError(f"snapshot {snapshot_id} not found in {cases_dir}")
    meta = _parse(SnapshotMeta, _read_json(directory / META_FILE), META_FILE)
    if meta.snapshot_id != snapshot_id:
        raise SnapshotError(f"{META_FILE} names another snapshot")
    for name in DATA_FILES:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise SnapshotError(f"snapshot {snapshot_id}: {name} is missing")
        if file_sha256(path) != meta.files[name]:
            raise SnapshotError(f"snapshot {snapshot_id}: {name} does not match its manifest")
    case = _parse(SnapshotCase, _read_yaml(directory / CASE_FILE), CASE_FILE)
    if case.case_id != snapshot_id:
        raise SnapshotError(f"{CASE_FILE} names another case")
    return LoadedSnapshot(
        directory=directory,
        case=case,
        meta=meta,
        alerts=_parse_list(Alert, directory / ALERTS_FILE),
        changes=_parse_list(ChangeEvent, directory / CHANGES_FILE),
        status=_parse_list(UpstreamStatus, directory / STATUS_FILE),
        topology=_parse_list(TopologyEdge, directory / TOPOLOGY_FILE),
    )


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_inside(what: str, times: list[datetime], window: TimeWindow) -> None:
    outside = [ts for ts in times if not window.start <= ts <= window.end]
    if outside:
        raise SnapshotError(f"{len(outside)} {what}(s) outside the window their file covers")


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, indent=1, ensure_ascii=False) + "\n"


def _write_text(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())


def _write_models(path: Path, models: Sequence[Any]) -> None:
    _write_text(path, _json([model.model_dump(mode="json") for model in models]))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SnapshotError(f"{path.name} is missing or not valid JSON") from error


def _read_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise SnapshotError(f"{path.name} is missing or not valid YAML") from error


def _parse[T](model: type[T], data: Any, name: str) -> T:
    try:
        return TypeAdapter(model).validate_python(data)
    except ValidationError as error:
        raise SnapshotError(f"{name} is invalid ({error.error_count()} errors)") from error


def _parse_list[T](model: type[T], path: Path) -> tuple[T, ...]:
    data = _read_json(path)
    if not isinstance(data, list):
        raise SnapshotError(f"{path.name} must hold a JSON list")
    return tuple(_parse(model, item, path.name) for item in data)
