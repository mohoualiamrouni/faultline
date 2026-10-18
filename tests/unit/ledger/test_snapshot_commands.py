"""`faultline snapshot record` and `verify` without a network or a database (M1 slice 7)."""

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from faultline.cli import app
from faultline.config.settings import Settings
from faultline.domain.errors import ConfigError
from faultline.ledger import commands, db
from faultline.telemetry.snapshot import exporter
from faultline.telemetry.snapshot.format import SnapshotCase
from faultline.telemetry.snapshot.host import HostSample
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

    async def record(
        settings: object, case: SnapshotCase, options: Any, host_samples: Any = None
    ) -> Any:
        seen["case"], seen["options"], seen["samples"] = case, options, host_samples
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
    assert seen["samples"] is None


RECORD = ["snapshot", "record", "--case-id", "m1-x", "--t0", "2026-10-11T12:00:00Z",
          "--incident-end", "2026-10-11T12:10:00Z"]  # fmt: skip


def test_record_reads_the_host_samples_before_reaching_a_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The acceptance run's CSV (owner, 2026-10-18); a bad one stops the command at once."""
    seen: dict[str, Any] = {}

    async def record(settings: object, case: SnapshotCase, options: Any, host_samples: Any) -> Any:
        seen["samples"] = host_samples
        raise ConfigError("stop here")

    monkeypatch.setattr(commands, "record_snapshot", record)
    csv = tmp_path / "host.csv"
    csv.write_text(
        "utc,seconds,swap_in_kib,swap_out_kib,swap_used_mib\n2026-10-11T12:01:00Z,60,0,4096,55\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, [*RECORD, "--host-samples", str(csv)])
    assert result.exit_code == 1
    assert "stop here" in result.output, result.output
    assert seen["samples"] == [
        HostSample(
            end=datetime(2026, 10, 11, 12, 1, tzinfo=UTC),
            seconds=60,
            swap_in_kib=0,
            swap_out_kib=4096,
        )
    ]
    monkeypatch.setattr(commands, "record_snapshot", _never)
    csv.write_text("utc,seconds\n", encoding="utf-8")
    result = CliRunner().invoke(app, [*RECORD, "--host-samples", str(csv)])
    assert result.exit_code == 1
    assert "host.csv: no column swap_in_kib, swap_out_kib" in result.output, result.output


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
    assert "by commit unknown (no commit recorded)" in result.output  # a generated fixture
    assert "host swap: not sampled (no --host-samples when recording)" in result.output
    assert "traces.parquet: 159 rows" in result.output
    assert "alert a1b2c3d4e5f60718 from 2026-09-27T12:02:00+00:00" in result.output
    (tmp_path / synthetic.SNAPSHOT_ID / "logs.parquet").write_bytes(b"tampered")
    result = CliRunner().invoke(app, ["snapshot", "verify", synthetic.SNAPSHOT_ID])
    assert result.exit_code == 1
    assert "does not match its manifest" in result.output


# The commit in meta.json (owner, 2026-10-17)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "module.py").write_text("x = 1\n")
    (tmp_path / ".gitignore").write_text("__pycache__/\n*.py[cod]\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "first")
    return tmp_path


def test_a_snapshot_names_the_commit_of_a_clean_checkout(checkout: Path) -> None:
    head = git(checkout, "rev-parse", "HEAD")
    assert commands.recording_commit(checkout) == head
    (checkout / "data").mkdir()
    (checkout / "data" / "out.parquet").write_text("x")  # untracked outside src/: allowed
    (checkout / "src" / "__pycache__").mkdir()
    (checkout / "src" / "__pycache__" / "module.cpython-312.pyc").write_bytes(b"\0")  # allowed
    assert commands.recording_commit(checkout) == head


@pytest.mark.parametrize(
    "change",
    ["tracked", "staged", "untracked under src", "ignored under src", "skip-worktree",
     "assume-unchanged"],
)  # fmt: skip
def test_recording_refuses_a_checkout_that_differs_from_its_commit(
    checkout: Path, change: str
) -> None:
    if change == "tracked":
        (checkout / "src" / "module.py").write_text("x = 2\n")
    elif change == "staged":
        (checkout / "new.txt").write_text("y")
        git(checkout, "add", "new.txt")
    elif change == "untracked under src":
        (checkout / "src" / "new.py").write_text("y = 1\n")
    elif change == "ignored under src":
        (checkout / "src" / "module.pyc").write_bytes(b"\0")  # a sourceless .pyc imports
    else:
        git(checkout, "update-index", f"--{change}", "src/module.py")
        (checkout / "src" / "module.py").write_text("x = 3\n")  # now invisible to `status`
    with pytest.raises(ConfigError, match="clean checkout"):
        commands.recording_commit(checkout)


def test_recording_refuses_a_directory_outside_git(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read the git commit"):
        commands.recording_commit(tmp_path)


async def test_a_dirty_checkout_records_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def dirty() -> str:
        raise ConfigError("record from a clean checkout")

    monkeypatch.setattr(commands, "recording_commit", dirty)
    monkeypatch.setattr(db, "create_engine", _never)
    case = commands.snapshot_case(
        "m1-x", "2026-10-11T12:00:00Z", "2026-10-11T12:10:00Z", "3.1.0", {}
    )
    with pytest.raises(ConfigError, match="clean checkout"):
        await commands.record_snapshot(Settings(), case, exporter.DEFAULT_OPTIONS)
