"""Snapshot files: SPEC 5.5 columns, deterministic bytes, a manifest that catches any change."""

import json
import shutil
from datetime import timedelta
from pathlib import Path

import duckdb
import pytest
from pydantic import ValidationError

from faultline.domain.errors import SnapshotError
from faultline.security.redaction import REDACTION_VERSION
from faultline.telemetry.metric_catalog import catalog_sha256
from faultline.telemetry.snapshot.format import DATA_FILES, META_FILE, DataMeta, SnapshotMeta
from faultline.telemetry.snapshot.store import (
    file_sha256,
    load_snapshot,
    load_snapshot_data,
    write_snapshot,
)
from tests.fixtures import synthetic_snapshot as fixture

COMMITTED = fixture.SNAPSHOTS_DIR


@pytest.fixture
def written(tmp_path: Path) -> Path:
    fixture.write(tmp_path)
    return tmp_path


def test_parquet_columns_follow_spec_5_5() -> None:
    directory = COMMITTED / fixture.SNAPSHOT_ID
    expected = {
        "metrics": ["ts", "metric", "service", "labels_json", "value"],
        "traces": ["trace_id", "span_id", "parent_span_id", "service", "operation", "start_ts",
                   "duration_ms", "status_code", "attrs_json"],
        "logs": ["ts", "service", "severity", "body", "attrs_json", "trace_id"],
    }  # fmt: skip
    db = duckdb.connect()
    for name, columns in expected.items():
        described = db.execute(
            "DESCRIBE SELECT * FROM read_parquet($path)",
            {"path": str(directory / f"{name}.parquet")},
        ).fetchall()
        assert [row[0] for row in described] == columns
        types = dict((row[0], row[1]) for row in described)
        for column in ("ts", "start_ts"):
            if column in types:
                assert types[column] == "TIMESTAMP WITH TIME ZONE"


def test_the_committed_fixture_is_what_the_generator_writes(written: Path) -> None:
    """Regenerate with `uv run python -m tests.fixtures.synthetic_snapshot` when this fails
    after an intended change (format, catalog, pyarrow version)."""
    fresh = json.loads((written / fixture.SNAPSHOT_ID / META_FILE).read_text())
    committed = json.loads((COMMITTED / fixture.SNAPSHOT_ID / META_FILE).read_text())
    assert fresh == committed


def test_writing_twice_gives_the_same_bytes(tmp_path: Path) -> None:
    fixture.write(tmp_path / "a")
    fixture.write(tmp_path / "b")
    for name in (*DATA_FILES, META_FILE):
        a = tmp_path / "a" / fixture.SNAPSHOT_ID / name
        b = tmp_path / "b" / fixture.SNAPSHOT_ID / name
        assert file_sha256(a) == file_sha256(b), name


def test_manifest_records_catalog_step_redaction_and_sampling() -> None:
    meta = load_snapshot(COMMITTED, fixture.SNAPSHOT_ID).meta
    assert meta.metric_catalog_sha256 == catalog_sha256()
    assert meta.metric_step_s == 15
    assert meta.redaction_version == REDACTION_VERSION
    assert meta.ok_trace_sample_pct == 10
    assert set(meta.tool_versions) == {"faultline", "pyarrow"}


def test_the_agent_side_sees_neither_the_recording_time_nor_the_manifest() -> None:
    """`recorded_at` follows T0 by minutes, and the manifest's hash of `case.yaml` can be
    reversed with a dictionary of plausible cases (security and evaluation reviews,
    2026-10-17)."""
    loaded = load_snapshot(COMMITTED, fixture.SNAPSHOT_ID)
    data = load_snapshot_data(COMMITTED, fixture.SNAPSHOT_ID)
    assert data == loaded.data
    assert set(DataMeta.model_fields) == {
        "snapshot_id", "metric_catalog_sha256", "metric_step_s", "span_metrics_flush_interval_s",
        "redaction_version", "ok_trace_sample_pct", "extents",
    }  # fmt: skip
    assert data.meta == loaded.meta.data_meta()
    assert loaded.meta.recorded_at.isoformat() not in repr(data)


@pytest.mark.parametrize("name", DATA_FILES)
def test_any_changed_file_fails_the_manifest(written: Path, name: str) -> None:
    path = written / fixture.SNAPSHOT_ID / name
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(SnapshotError, match="does not match its manifest"):
        load_snapshot(written, fixture.SNAPSHOT_ID)


def test_a_missing_file_fails(written: Path) -> None:
    (written / fixture.SNAPSHOT_ID / "logs.parquet").unlink()
    with pytest.raises(SnapshotError, match="missing"):
        load_snapshot(written, fixture.SNAPSHOT_ID)


def test_a_snapshot_is_immutable(written: Path) -> None:
    with pytest.raises(SnapshotError, match="immutable"):
        fixture.write(written)


@pytest.mark.parametrize("snapshot_id", ["../snapshots", "/etc", "Synthetic", ".hidden"])
def test_unsafe_ids_never_reach_the_filesystem(snapshot_id: str) -> None:
    with pytest.raises(SnapshotError, match="invalid snapshot id"):
        load_snapshot(COMMITTED, snapshot_id)


def test_a_symlinked_snapshot_is_refused(tmp_path: Path) -> None:
    (tmp_path / "linked").symlink_to(COMMITTED / fixture.SNAPSHOT_ID)
    with pytest.raises(SnapshotError, match="not found"):
        load_snapshot(tmp_path, "linked")


def test_meta_naming_another_snapshot_is_refused(tmp_path: Path) -> None:
    shutil.copytree(COMMITTED / fixture.SNAPSHOT_ID, tmp_path / "other-id")
    with pytest.raises(SnapshotError, match="another snapshot"):
        load_snapshot(tmp_path, "other-id")


def test_a_change_observed_after_the_data_ends_is_refused(tmp_path: Path) -> None:
    """An agent at the replay's "now" has not seen it yet (evaluation review, 2026-10-17)."""
    contents = fixture.contents()
    first = contents.changes[0]
    late = first.model_copy(update={"observed_at": fixture.REPLAY_NOW + timedelta(seconds=1)})
    bad = type(contents)(**{**contents.__dict__, "changes": [late, *contents.changes[1:]]})
    with pytest.raises(SnapshotError, match="observed after it"):
        write_snapshot(
            tmp_path, bad, recorded_at=fixture.RECORDED_AT, redaction_version="1",
            ok_trace_sample_pct=10,
        )  # fmt: skip


def test_rows_outside_their_window_are_refused(tmp_path: Path) -> None:
    contents = fixture.contents()
    late = contents.logs[-1].model_copy(update={"ts": fixture.INCIDENT_END.replace(hour=13)})
    bad = type(contents)(**{**contents.__dict__, "logs": [*contents.logs, late]})
    with pytest.raises(SnapshotError, match="outside the window"):
        write_snapshot(
            tmp_path, bad, recorded_at=fixture.RECORDED_AT, redaction_version="1",
            ok_trace_sample_pct=10,
        )  # fmt: skip
    assert not (tmp_path / fixture.SNAPSHOT_ID).exists()


@pytest.mark.parametrize("commit", ["ab" * 20, None])
def test_meta_names_the_recording_commit(commit: str | None) -> None:
    meta = load_snapshot(COMMITTED, fixture.SNAPSHOT_ID).meta.model_dump()
    assert (
        SnapshotMeta.model_validate({**meta, "faultline_commit": commit}).faultline_commit == commit
    )


@pytest.mark.parametrize("commit", ["AB" * 20, "ab" * 19, "ab" * 20 + "\n", "HEAD"])
def test_meta_refuses_anything_but_a_full_commit_id(commit: str) -> None:
    meta = load_snapshot(COMMITTED, fixture.SNAPSHOT_ID).meta.model_dump()
    with pytest.raises(ValidationError):
        SnapshotMeta.model_validate({**meta, "faultline_commit": commit})


def test_meta_carries_the_hosts_swap_activity_only_on_the_evaluation_side() -> None:
    """A data-quality annotation (owner, 2026-10-18): None for a generated fixture, read back
    as written, and no part of what the agent side sees."""
    meta = load_snapshot(COMMITTED, fixture.SNAPSHOT_ID).meta
    assert meta.host_swap is None
    idle = {"samples": 20, "swapped_in_kib": 0, "swapped_out_kib": 0, "peak_kib_per_min": 0,
            "active": False, "latency_degraded": False}  # fmt: skip
    busy = {"samples": 3, "swapped_in_kib": 0, "swapped_out_kib": 4096, "peak_kib_per_min": 4096,
            "active": True, "latency_degraded": False}  # fmt: skip
    host_swap = {"latency_degraded_above_kib_per_min": 16384, "latency_degraded": False,
                 "reference_window": idle, "incident": busy}  # fmt: skip
    annotated = SnapshotMeta.model_validate({**meta.model_dump(), "host_swap": host_swap})
    assert annotated.host_swap is not None
    assert (annotated.host_swap.reference_window.active, annotated.host_swap.incident.active) == (
        False,
        True,
    )
    assert "host_swap" not in DataMeta.model_fields
    assert annotated.data_meta() == meta.data_meta()
