"""Write and load snapshot directories (SPEC 5.5, `format.py`).

`write_snapshot` puts every row in canonical order, checks it lies in the window its file covers,
encodes every file and `meta.json` (the sha256 of each encoded file) in memory, checks the size
caps, writes them into a new hidden directory through its descriptor and renames it to the
snapshot id. A snapshot is immutable: writing over an existing one is refused, every file is
created with `O_EXCL`, and a failed write leaves nothing behind.

Two loaders (ADR 0010): `load_snapshot_data` reads what the agent side may see, `meta.json` and
the data files, and never opens `case.yaml`; `load_snapshot`, for the evaluation side, adds the
case and checks it against the manifest and the extents. Both read each file exactly once and
keep its bytes: the hash is computed on those bytes and the parsers read the same bytes, so a file
swapped on disk after the check is never used (security review of slice 2, finding 1). Every file
is opened relative to the snapshot directory with `O_NOFOLLOW`, must be a regular file, and must
fit a size cap. The snapshot id is checked before it becomes part of a path. The replay backend
loads the Parquet bytes it is given and never opens a path.

Error messages name the snapshot id and a fixed file name, never file content or a local path:
they can reach a model through the MCP server (slice 8).
"""

import hashlib
import json
import os
import secrets
import shutil
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import yaml
from pydantic import TypeAdapter, ValidationError

from faultline import __version__
from faultline.domain.base import TimeWindow
from faultline.domain.contracts import Alert, SafeId
from faultline.domain.errors import SnapshotError
from faultline.observability.logging import get_logger
from faultline.security.redaction import redactor
from faultline.telemetry.metric_catalog import SPAN_METRICS_FLUSH_INTERVAL, STEP, catalog_sha256
from faultline.telemetry.reference import investigable, reference_window
from faultline.telemetry.snapshot import parquet
from faultline.telemetry.snapshot.format import (
    ALERTS_FILE,
    CASE_FILE,
    CHANGES_FILE,
    DATA_FILES,
    FORMAT_VERSION,
    LOGS_FILE,
    MANIFEST_FILES,
    META_FILE,
    METRICS_FILE,
    STATUS_FILE,
    TOPOLOGY_FILE,
    TRACES_FILE,
    SnapshotCase,
    SnapshotExtents,
    SnapshotMeta,
)
from faultline.telemetry.timeparse import EPOCH
from faultline.telemetry.types import (
    ChangeEvent,
    LogRecord,
    Series,
    SpanRecord,
    TopologyEdge,
    UpstreamStatus,
)

log = get_logger(__name__)

_SNAPSHOT_ID: Final[TypeAdapter[str]] = TypeAdapter(SafeId)
PARQUET_FILES: Final = (METRICS_FILE, TRACES_FILE, LOGS_FILE)
# Size caps, checked with fstat before reading and again while reading. The first real recording
# (slice 7) measures actual sizes; these leave a wide margin over the 2 h 30 min estimate.
MAX_TEXT_BYTES: Final = 16 * 1024 * 1024
MAX_PARQUET_BYTES: Final = 256 * 1024 * 1024
_READ_CHUNK: Final = 1 << 20
_OPEN_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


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


@dataclass(frozen=True, kw_only=True)
class SnapshotData:
    """What the agent side may see of a verified snapshot: the manifest, the parsed small data
    files and the verified bytes of the Parquet files. No case (ADR 0010)."""

    meta: SnapshotMeta
    parquet: Mapping[str, bytes] = field(repr=False)
    alerts: tuple[Alert, ...] = ()
    changes: tuple[ChangeEvent, ...] = ()
    status: tuple[UpstreamStatus, ...] = ()
    topology: tuple[TopologyEdge, ...] = ()


@dataclass(frozen=True, kw_only=True)
class LoadedSnapshot(SnapshotData):
    """A verified snapshot with its case, for the evaluation side."""

    case: SnapshotCase


def case_extents(case: SnapshotCase, alerts: Sequence[Alert]) -> SnapshotExtents:
    """The extents of a snapshot of `case`. The service graph's window is the reference window
    of the case's alert, by the agent side's own rule (ADR 0010). Refused: no alert named, an
    alert that cannot start an investigation, or a reference window that reaches the injection
    or a decoy, or lies outside the recorded events."""
    if case.trigger_alert is None:
        raise SnapshotError(f"snapshot {case.case_id}: the case names no alert to investigate")
    found = [alert for alert in investigable(alerts) if alert.fingerprint == case.trigger_alert]
    if not found:
        raise SnapshotError(f"snapshot {case.case_id}: the case's alert is not among its alerts")
    reference = reference_window(found[0].starts_at)
    if reference.end > min((case.t0, *case.decoy_times)):
        raise SnapshotError(
            f"snapshot {case.case_id}: the alert's reference window reaches the injection or a"
            " decoy, so it is not a fault-free baseline"
        )
    try:
        return SnapshotExtents(
            metrics=case.windows.history, events=case.windows.event_window, topology=reference
        )
    except ValidationError as error:
        raise SnapshotError(
            f"snapshot {case.case_id}: the alert's reference window lies outside the events"
        ) from error


def snapshot_dir(cases_dir: Path, snapshot_id: str) -> Path:
    """The directory of a snapshot. The id is checked before it becomes part of a path."""
    return cases_dir / _checked_id(snapshot_id)


def write_snapshot(
    cases_dir: Path,
    contents: SnapshotContents,
    *,
    recorded_at: datetime,
    redaction_version: str,
    ok_trace_sample_pct: int,
    max_bytes: int | None = None,
    faultline_commit: str | None = None,
) -> SnapshotMeta:
    """Write a new snapshot. Spans are whole traces: a span may start outside the event window
    when another span of its trace starts inside it (M1 slice 7, ADR 0006). With `max_bytes`, a
    snapshot whose files would exceed it in total is refused before anything is written.
    `faultline_commit` names the code that recorded it (`meta.json`)."""
    case = contents.case
    redactor(redaction_version)  # UnknownRedactionVersion: a snapshot names a released version
    directory = snapshot_dir(cases_dir, case.case_id)
    if directory.exists() or directory.is_symlink():
        raise SnapshotError(f"snapshot {case.case_id} already exists; snapshots are immutable")
    series = sorted(contents.series, key=lambda entry: (entry.metric, entry.service))
    spans = sorted(contents.spans, key=lambda span: (span.start_ts, span.trace_id, span.span_id))
    logs = sorted(contents.logs, key=lambda record: (record.ts, record.service, record.body))
    _check_inside(
        "series point",
        [point.ts for entry in series for point in entry.points],
        case.windows.history,
    )
    step = STEP.total_seconds()
    if any((point.ts - EPOCH).total_seconds() % step for entry in series for point in entry.points):
        raise SnapshotError("series points must lie on the catalog grid")
    events = case.windows.event_window
    _check_traces_inside(spans, events)
    _check_inside("log", [record.ts for record in logs], events)
    _check_inside("alert", [alert.starts_at for alert in contents.alerts], events)
    history = case.windows.history
    outside = [
        c for c in contents.changes if c.ts_earliest >= history.end or c.ts_latest < history.start
    ]
    if outside:
        raise SnapshotError(f"{len(outside)} change(s) do not overlap the history window")
    extents = case_extents(case, contents.alerts)

    files = {
        CASE_FILE: _yaml(case.model_dump(mode="json")),
        METRICS_FILE: parquet.metrics_bytes(series),
        TRACES_FILE: parquet.traces_bytes(spans),
        LOGS_FILE: parquet.logs_bytes(logs),
        ALERTS_FILE: _models(
            sorted(contents.alerts, key=lambda alert: (alert.starts_at, alert.fingerprint))
        ),
        CHANGES_FILE: _models(
            sorted(contents.changes, key=lambda change: (change.ts_latest, change.id))
        ),
        STATUS_FILE: _models(sorted(contents.status, key=lambda s: s.provider)),
        TOPOLOGY_FILE: _models(
            sorted(contents.topology, key=lambda edge: (edge.caller, edge.callee))
        ),
    }
    for name, data in files.items():  # the caps `load_snapshot` applies (review of slice 7, 8)
        cap = MAX_PARQUET_BYTES if name in PARQUET_FILES else MAX_TEXT_BYTES
        if len(data) > cap:
            raise SnapshotError(f"snapshot {case.case_id}: {name} would be larger than {cap} bytes")
    total = sum(len(data) for data in files.values())
    if max_bytes is not None and total > max_bytes:
        raise SnapshotError(
            f"snapshot {case.case_id} would hold {total} bytes, more than the cap of {max_bytes}"
        )
    meta = SnapshotMeta(
        format_version=FORMAT_VERSION,
        snapshot_id=case.case_id,
        recorded_at=recorded_at,
        metric_catalog_sha256=catalog_sha256(),
        metric_step_s=int(STEP.total_seconds()),
        span_metrics_flush_interval_s=int(SPAN_METRICS_FLUSH_INTERVAL.total_seconds()),
        redaction_version=redaction_version,
        ok_trace_sample_pct=ok_trace_sample_pct,
        tool_versions={"faultline": __version__, "pyarrow": parquet.PYARROW_VERSION},
        faultline_commit=faultline_commit,
        extents=extents,
        # Hashes of the bytes in memory, not of files read back (review of slice 7, finding 7).
        files={name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    )
    files[META_FILE] = _json(meta.model_dump(mode="json"))
    cases_dir.mkdir(parents=True, exist_ok=True)
    _write_directory(cases_dir, case.case_id, files)
    return meta


def load_snapshot_data(cases_dir: Path, snapshot_id: str) -> SnapshotData:
    """Read, verify and parse what the agent side may see: `meta.json` and the data files. Never
    opens `case.yaml` (ADR 0010). Each file is read once; the checks and the parsers see the same
    bytes."""
    checked = _checked_id(snapshot_id)
    return _parse_data(checked, _read_snapshot_files(cases_dir, checked, DATA_FILES))


def load_snapshot(cases_dir: Path, snapshot_id: str) -> LoadedSnapshot:
    """The evaluation side's view: the data and the case, which must match the manifest, name
    this snapshot and give the extents `meta.json` records."""
    checked = _checked_id(snapshot_id)
    files = _read_snapshot_files(cases_dir, checked, MANIFEST_FILES)
    data = _parse_data(checked, files)
    if hashlib.sha256(files[CASE_FILE]).hexdigest() != data.meta.files[CASE_FILE]:
        raise SnapshotError(f"snapshot {checked}: {CASE_FILE} does not match its manifest")
    case = _parse(SnapshotCase, _load_yaml(files[CASE_FILE], CASE_FILE), checked, CASE_FILE)
    if case.case_id != checked:
        raise SnapshotError(f"snapshot {checked}: {CASE_FILE} names another case")
    if case_extents(case, data.alerts) != data.meta.extents:
        raise SnapshotError(f"snapshot {checked}: the extents in {META_FILE} differ from the case")
    return LoadedSnapshot(case=case, **{f.name: getattr(data, f.name) for f in fields(data)})


def _parse_data(checked: str, files: Mapping[str, bytes]) -> SnapshotData:
    meta = _parse(SnapshotMeta, _load_json(files[META_FILE], META_FILE), checked, META_FILE)
    if meta.snapshot_id != checked:
        raise SnapshotError(f"snapshot {checked}: {META_FILE} names another snapshot")
    for name in DATA_FILES:
        if hashlib.sha256(files[name]).hexdigest() != meta.files[name]:
            raise SnapshotError(f"snapshot {checked}: {name} does not match its manifest")
    return SnapshotData(
        meta=meta,
        parquet={name: files[name] for name in PARQUET_FILES},
        alerts=_parse_list(Alert, files, checked, ALERTS_FILE),
        changes=_parse_list(ChangeEvent, files, checked, CHANGES_FILE),
        status=_parse_list(UpstreamStatus, files, checked, STATUS_FILE),
        topology=_parse_list(TopologyEdge, files, checked, TOPOLOGY_FILE),
    )


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_READ_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _checked_id(snapshot_id: str) -> str:
    try:
        return _SNAPSHOT_ID.validate_python(snapshot_id)
    except ValidationError as error:
        raise SnapshotError("invalid snapshot id") from error


def _read_snapshot_files(
    cases_dir: Path, snapshot_id: str, names: Sequence[str]
) -> dict[str, bytes]:
    """The bytes of `meta.json` and of `names`, read through descriptors that follow no symbolic
    link.

    `cases_dir` comes from configuration and may itself be a link; the snapshot directory and its
    files may not.
    """
    try:
        root = os.open(cases_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as error:
        log.warning("snapshot.cases_dir_unreadable", cases_dir=str(cases_dir))
        raise SnapshotError(f"snapshot {snapshot_id} not found") from error
    try:
        try:
            directory = os.open(snapshot_id, _OPEN_FLAGS | os.O_DIRECTORY, dir_fd=root)
        except OSError as error:
            log.info("snapshot.not_found", snapshot_id=snapshot_id, cases_dir=str(cases_dir))
            raise SnapshotError(f"snapshot {snapshot_id} not found") from error
        try:
            files = {META_FILE: _read_file(directory, META_FILE, MAX_TEXT_BYTES, snapshot_id)}
            for name in names:
                cap = MAX_PARQUET_BYTES if name in PARQUET_FILES else MAX_TEXT_BYTES
                files[name] = _read_file(directory, name, cap, snapshot_id)
            return files
        finally:
            os.close(directory)
    finally:
        os.close(root)


def _read_file(directory: int, name: str, cap: int, snapshot_id: str) -> bytes:
    try:
        descriptor = os.open(name, _OPEN_FLAGS | os.O_NONBLOCK, dir_fd=directory)
    except OSError as error:
        raise SnapshotError(f"snapshot {snapshot_id}: {name} is missing or not a file") from error
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise SnapshotError(f"snapshot {snapshot_id}: {name} is not a regular file")
        if info.st_size > cap:
            raise SnapshotError(f"snapshot {snapshot_id}: {name} is larger than {cap} bytes")
        chunks: list[bytes] = []
        size = 0
        while chunk := os.read(descriptor, _READ_CHUNK):
            size += len(chunk)
            if size > cap:  # the file grew after fstat
                raise SnapshotError(f"snapshot {snapshot_id}: {name} is larger than {cap} bytes")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _check_traces_inside(spans: Sequence[SpanRecord], window: TimeWindow) -> None:
    inside = {span.trace_id for span in spans if window.start <= span.start_ts <= window.end}
    outside = {span.trace_id for span in spans} - inside
    if outside:
        raise SnapshotError(f"{len(outside)} trace(s) with no span inside the event window")


def _check_inside(what: str, times: list[datetime], window: TimeWindow) -> None:
    outside = [ts for ts in times if not window.start <= ts <= window.end]
    if outside:
        raise SnapshotError(f"{len(outside)} {what}(s) outside the window their file covers")


def _json(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=1, ensure_ascii=False) + "\n").encode()


def _yaml(value: Any) -> bytes:
    return yaml.safe_dump(value, sort_keys=True).encode()


def _models(models: Sequence[Any]) -> bytes:
    return _json([model.model_dump(mode="json") for model in models])


def _write_directory(cases_dir: Path, snapshot_id: str, files: Mapping[str, bytes]) -> None:
    """Write every file into a new hidden directory through its descriptor, then rename it to
    the snapshot id: a failure leaves no partial snapshot, and no path is followed after
    `mkdir` (review of slice 7, findings 6 and 7). The rename refuses an existing snapshot."""
    staging = cases_dir / f".{snapshot_id}.tmp-{secrets.token_hex(8)}"
    staging.mkdir(mode=0o700)
    try:
        directory = os.open(staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            for name, data in files.items():
                _write_at(directory, name, data)
            os.fsync(directory)
        finally:
            os.close(directory)
        target = snapshot_dir(cases_dir, snapshot_id)
        if target.exists() or target.is_symlink():
            raise SnapshotError(f"snapshot {snapshot_id} already exists; snapshots are immutable")
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _write_at(directory: int, name: str, data: bytes) -> None:
    descriptor = os.open(
        name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _load_json(data: bytes, name: str) -> Any:
    try:
        return json.loads(data)
    except (ValueError, RecursionError) as error:
        raise SnapshotError(f"{name} is not valid JSON") from error


def _load_yaml(data: bytes, name: str) -> Any:
    try:
        return yaml.safe_load(data)
    except (yaml.YAMLError, RecursionError) as error:
        raise SnapshotError(f"{name} is not valid YAML") from error


def _parse[T](model: type[T], data: Any, snapshot_id: str, name: str) -> T:
    try:
        return TypeAdapter(model).validate_python(data)
    except (ValidationError, RecursionError) as error:
        raise SnapshotError(f"snapshot {snapshot_id}: {name} is invalid") from error


def _parse_list[T](
    model: type[T], files: Mapping[str, bytes], snapshot_id: str, name: str
) -> tuple[T, ...]:
    data = _load_json(files[name], name)
    if not isinstance(data, list):
        raise SnapshotError(f"snapshot {snapshot_id}: {name} must hold a JSON list")
    return tuple(_parse(model, item, snapshot_id, name) for item in data)
