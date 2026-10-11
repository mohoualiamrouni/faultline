"""`faultline changes add` and `list` without a database, and the pure change selection."""

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import structlog
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError
from typer.testing import CliRunner

from faultline import cli
from faultline.cli import app
from faultline.config.settings import Settings
from faultline.domain.base import TimeWindow
from faultline.domain.errors import ConfigError, TimestampError
from faultline.ledger import commands
from faultline.observability.logging import configure_logging, get_logger
from faultline.telemetry.types import ChangeEvent, select_changes

NOW = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
T = datetime(2026, 9, 29, 11, 0, tzinfo=UTC)


def build(**overrides: Any) -> ChangeEvent:
    fields: dict[str, Any] = {
        "kind": "deploy", "target": "cart", "service": "cart", "description": "v2.1",
        "author": "ops", "at": None, "earliest": None, "latest": None, "now": NOW,
        "change_id": "chg-1",
    }  # fmt: skip
    return commands.build_change(**{**fields, **overrides})


def test_an_exact_time_in_any_offset_becomes_a_zero_width_utc_interval() -> None:
    change = build(at="2026-09-29T13:00:00+02:00")
    assert change.ts_earliest == change.ts_latest == T
    assert change.ts_latest.utcoffset() == timedelta(0)
    assert change.observed_at == NOW


def test_an_interval_is_kept() -> None:
    change = build(earliest="2026-09-29T10:59:40Z", latest="2026-09-29T11:00:00Z")
    assert (change.ts_earliest, change.ts_latest) == (T - timedelta(seconds=20), T)


def test_naive_time_is_refused_never_assumed_utc() -> None:
    with pytest.raises(TimestampError, match="no offset"):
        build(at="2026-09-29T11:00:00")


@pytest.mark.parametrize(
    "times",
    [
        {},
        {"at": "2026-09-29T11:00:00Z", "earliest": "2026-09-29T10:00:00Z"},
        {"earliest": "2026-09-29T10:00:00Z"},
        {"latest": "2026-09-29T10:00:00Z"},
    ],
)
def test_either_at_or_both_bounds(times: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        build(**times)


def test_a_reversed_interval_is_refused() -> None:
    with pytest.raises(ValidationError, match="ts_earliest <= ts_latest"):
        build(earliest="2026-09-29T11:00:00Z", latest="2026-09-29T10:00:00Z")


def test_a_change_in_the_future_is_refused() -> None:
    with pytest.raises(ConfigError, match="future"):
        build(at="2026-09-29T12:00:01Z")


def test_an_unknown_kind_is_refused() -> None:
    with pytest.raises(ValidationError):
        build(kind="restart", at="2026-09-29T11:00:00Z")


def test_cli_refuses_a_naive_time_before_touching_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def never(*_: object) -> None:
        raise AssertionError("the database must not be reached")

    monkeypatch.setattr(commands, "add_change", never)
    result = CliRunner().invoke(app, [
        "changes", "add", "--kind", "deploy", "--target", "cart", "--description", "v2",
        "--at", "2026-09-29T11:00:00"])  # fmt: skip
    assert result.exit_code == 1
    assert "no offset" in result.output
    assert "Traceback" not in result.output


def test_cli_add_writes_one_change(monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[ChangeEvent] = []

    async def record(_: object, change: ChangeEvent) -> None:
        written.append(change)

    monkeypatch.setattr(commands, "add_change", record)
    result = CliRunner().invoke(app, [
        "changes", "add", "--kind", "config", "--target", "otelcol", "--description", "sampling",
        "--earliest", "2026-09-29T08:00:00+02:00",
        "--latest", "2026-09-29T08:05:00+02:00"])  # fmt: skip
    assert result.exit_code == 0, result.output
    [change] = written
    assert change.id.startswith("chg-")
    assert change.ts_earliest == datetime(2026, 9, 29, 6, 0, tzinfo=UTC)
    assert "2026-09-29T06:00:00+00:00 to 2026-09-29T06:05:00+00:00" in result.output


def change(id_: str, earliest: datetime, latest: datetime, service: str | None) -> ChangeEvent:
    return ChangeEvent(
        id=id_, kind="flag", target="f", service=service, description="", author=None,
        ts_earliest=earliest, ts_latest=latest, observed_at=latest,
    )  # fmt: skip


def test_select_changes_bounds_service_filter_and_order() -> None:
    window = TimeWindow(start=T, end=T + timedelta(minutes=10))
    before = change("before", T - timedelta(minutes=5), T - timedelta(seconds=1), None)
    touches_start = change("start", T - timedelta(minutes=5), T, None)
    at_end = change("end", T + timedelta(minutes=10), T + timedelta(minutes=10), None)
    other = change("other", T, T + timedelta(minutes=1), "cart")
    mine = change("mine", T, T + timedelta(minutes=1), "checkout")
    upper, lower = change("B", T, T, None), change("a", T, T, None)
    everything = [before, touches_start, at_end, other, mine, lower, upper]
    # Same latest time: ids by code point, so "B" before "a" before "start".
    assert select_changes(everything, window) == [upper, lower, touches_start, mine, other]
    assert select_changes(everything, window, "checkout") == [upper, lower, touches_start, mine]


_times = st.integers(min_value=0, max_value=600).map(lambda s: T + timedelta(seconds=s))


@given(
    st.lists(
        st.tuples(_times, st.integers(0, 120), st.sampled_from([None, "a", "b"])), max_size=20
    ),
    _times,
    st.integers(0, 300),
)
def test_select_changes_is_the_overlap_in_canonical_order(
    rows: list[tuple[datetime, int, str | None]], start: datetime, width: int
) -> None:
    changes = [
        change(f"c{index}", first, first + timedelta(seconds=extra), service)
        for index, (first, extra, service) in enumerate(rows)
    ]
    window = TimeWindow(start=start, end=start + timedelta(seconds=width))
    chosen = select_changes(changes, window)
    assert chosen == sorted(chosen, key=lambda c: (c.ts_latest, c.id))
    assert set(chosen) == {
        c for c in changes if c.ts_earliest < window.end and c.ts_latest >= window.start
    }


def test_cli_watch_runs_the_watcher_until_interrupted(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[Settings] = []

    async def interrupted(settings: Settings, heartbeat: Path | None) -> None:
        started.append(settings)
        raise KeyboardInterrupt

    monkeypatch.setattr(commands, "watch_changes", interrupted)
    monkeypatch.setenv("FLAGD_SYNC_ADDRESS", "flagd:8015")
    result = CliRunner().invoke(app, ["changes", "watch"])
    assert result.exit_code == 0, result.output
    assert "flagd:8015" in result.output
    assert result.output.rstrip().endswith("changes watch: stopped")
    assert [str(s.flagd_sync_address) for s in started] == ["flagd:8015"]


def test_sync_address_must_be_host_and_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLAGD_SYNC_ADDRESS", "http://flagd:8015/x")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.fixture
def real_cli_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The CLI's own logging setup, with the process-wide state restored afterwards."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    monkeypatch.setattr(cli, "configure_logging", configure_logging)
    yield
    structlog.reset_defaults()
    root.handlers, root.level = handlers, level


@pytest.mark.usefixtures("real_cli_logging")
def test_cli_logs_are_utc_json_on_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    """The demo session found `changes watch` logging local time through structlog's console
    renderer: the CLI now configures JSON logging, UTC, on stderr."""

    async def logs_then_stops(settings: Settings, heartbeat: Path | None) -> None:
        get_logger("faultline.test").info("flag_changes_recorded", count=1)
        raise KeyboardInterrupt

    monkeypatch.setattr(commands, "watch_changes", logs_then_stops)
    result = CliRunner().invoke(app, ["changes", "watch"])
    assert result.exit_code == 0, result.output
    (line,) = [json.loads(text) for text in result.stderr.splitlines() if text.startswith("{")]
    assert line["event"] == "flag_changes_recorded"
    assert line["timestamp"].endswith("Z")
    assert "flag_changes_recorded" not in result.stdout
