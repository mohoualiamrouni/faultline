"""`faultline snapshot record` and `verify` without a network or a database (M1 slice 7)."""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from faultline.cli import app
from faultline.domain.errors import ConfigError
from faultline.ledger import commands
from faultline.telemetry.snapshot.format import SnapshotCase
from tests.fixtures import synthetic_snapshot as synthetic


def _never(*_: object) -> None:
    raise AssertionError("no backend or database may be reached")


@pytest.mark.parametrize(
    ("t0", "end"),
    [("2026-10-11T12:00:00", "2026-10-11T12:10:00Z"), ("2026-10-11T12:00:00Z", "2026-10-11T12:10")],
)
def test_record_refuses_a_naive_time_before_reading_anything(
    monkeypatch: pytest.MonkeyPatch, t0: str, end: str
) -> None:
    monkeypatch.setattr(commands, "record_snapshot", _never)
    result = CliRunner().invoke(app, [
        "snapshot", "record", "--case-id", "m1-x", "--t0", t0, "--incident-end", end,
        "--demo-version", "3.1.0"])  # fmt: skip
    assert result.exit_code == 1
    assert "no offset" in result.output
    assert "Traceback" not in result.output


def test_record_builds_the_default_case_in_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def record(settings: object, case: SnapshotCase, options: Any) -> Any:
        seen["case"], seen["options"] = case, options
        raise ConfigError("stop here")

    monkeypatch.setattr(commands, "record_snapshot", record)
    result = CliRunner().invoke(app, [
        "snapshot", "record", "--case-id", "m1-parity-001", "--t0", "2026-10-11T14:00:00+02:00",
        "--incident-end", "2026-10-11T12:10:00Z", "--scenario", "flag=paymentFailure",
        "--scenario", "variant=50%", "--min-trace-coverage", "0.7"])  # fmt: skip
    assert result.exit_code == 1
    assert "stop here" in result.output, result.output
    case: SnapshotCase = seen["case"]
    assert case.t0 == datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
    assert case.demo_version == "3.1.0"  # from deploy/otel-demo/demo.env
    assert case.scenario == {"flag": "paymentFailure", "variant": "50%"}
    assert seen["options"].min_trace_coverage == 0.7


def test_demo_version_and_scenario_errors(tmp_path: Path) -> None:
    (tmp_path / "demo.env").write_text("# no version\nIMAGE_VERSION=3.1.0\n")
    with pytest.raises(ConfigError, match="DEMO_VERSION"):
        commands.demo_version(tmp_path / "demo.env")
    with pytest.raises(ConfigError, match="cannot read"):
        commands.demo_version(tmp_path / "missing.env")
    with pytest.raises(ConfigError, match="key=value"):
        commands.parse_scenario(["novalue"])


def test_verify_prints_windows_and_rows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    shutil.copytree(
        synthetic.SNAPSHOTS_DIR / synthetic.SNAPSHOT_ID, tmp_path / synthetic.SNAPSHOT_ID
    )
    monkeypatch.setenv("FAULTLINE_CASES_DIR", str(tmp_path))
    result = CliRunner().invoke(app, ["snapshot", "verify", synthetic.SNAPSHOT_ID])
    assert result.exit_code == 0, result.output
    assert "snapshot verify: OK" in result.output
    assert "traces.parquet: 174 rows" in result.output
    (tmp_path / synthetic.SNAPSHOT_ID / "logs.parquet").write_bytes(b"tampered")
    result = CliRunner().invoke(app, ["snapshot", "verify", synthetic.SNAPSHOT_ID])
    assert result.exit_code == 1
    assert "does not match its manifest" in result.output
