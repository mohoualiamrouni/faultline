"""`make demo-check` verdicts (owner's decision 3, M1 slice 6): each one fails on silence."""

import subprocess
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import JsonValue
from typer.testing import CliRunner

from faultline import cli
from faultline.cli import app
from faultline.domain.errors import BackendUnavailable
from faultline.telemetry.live import health
from faultline.telemetry.live.health import (
    FRESH,
    MAX_GAP,
    Check,
    flagd_verdict,
    log_growth_verdict,
    parse_count,
    parse_vector_sum,
    refused_logs_verdict,
    span_metrics_verdict,
    traces_verdict,
    watcher_verdict,
)

NOW = datetime(2026, 10, 11, 9, 0, tzinfo=UTC)


def series(*ages_s: float) -> tuple[dict[str, str], list[tuple[datetime, float]]]:
    return {"service_name": "cart"}, [
        (NOW - timedelta(seconds=a), 1.0) for a in sorted(ages_s, reverse=True)
    ]


def test_span_metrics_pass_when_fresh_and_dense() -> None:
    check = span_metrics_verdict([series(45, 30, 15, 0), series(40, 25, 10)], NOW)
    assert check.ok, check.detail
    assert "15.0 s over 2 series" in check.detail


def test_span_metrics_fail_on_one_wide_gap() -> None:
    """60 s apart is the connector's default flush: the overlay's setting did not apply."""
    wide = MAX_GAP.total_seconds() + 0.1
    assert not span_metrics_verdict([series(30 + wide, 30, 15, 0)], NOW).ok


def test_span_metrics_fail_when_stale_or_absent() -> None:
    stale = FRESH.total_seconds() + 1
    assert not span_metrics_verdict([series(stale + 30, stale + 15, stale)], NOW).ok
    assert not span_metrics_verdict([], NOW).ok
    assert not span_metrics_verdict([series(5)], NOW).ok  # one sample: no gap yet


def test_traces_fail_when_jaeger_is_silent() -> None:
    """Jaeger stored no trace from M0 to 2026-10-10 and nothing said so."""
    assert traces_verdict(NOW - timedelta(seconds=3), NOW).ok
    assert not traces_verdict(None, NOW).ok
    assert not traces_verdict(NOW - FRESH - timedelta(seconds=1), NOW).ok


def test_logs_must_grow_and_none_be_refused() -> None:
    assert log_growth_verdict(100, 101).ok
    assert not log_growth_verdict(100, 100).ok
    assert refused_logs_verdict(0.0).ok
    refused = refused_logs_verdict(6.0)
    assert not refused.ok
    assert not refused.transient  # a refused record stays counted: waiting cannot fix it


def test_flagd_needs_definitions_and_an_open_stream() -> None:
    assert flagd_verdict(18, True).ok
    assert not flagd_verdict(0, True).ok
    assert not flagd_verdict(18, False).ok


def test_watcher_must_run_and_be_healthy() -> None:
    assert watcher_verdict("Up 16 minutes (healthy)").ok
    assert not watcher_verdict("Up 2 minutes (unhealthy)").ok
    assert not watcher_verdict("Up 5 seconds (health: starting)").ok
    assert not watcher_verdict(None).ok


def test_an_absent_counter_reads_as_zero() -> None:
    """The collector exports its failure counter only after the first failure."""
    assert parse_vector_sum({"status": "success", "data": {"result": []}}) == 0.0
    answer: JsonValue = {"data": {"result": [{"metric": {}, "value": [1791709266.8, "6"]}]}}
    assert parse_vector_sum(answer) == 6.0


@pytest.mark.parametrize(
    "body",
    [
        None,
        {"data": {}},
        {"data": {"result": [{"value": [1, 6]}]}},
        {"data": {"result": [{"value": [1, "x"]}]}},
    ],
)
def test_malformed_answers_are_backend_errors(body: object) -> None:
    with pytest.raises(BackendUnavailable):
        parse_vector_sum(body)  # type: ignore[arg-type]


def test_count_must_be_an_integer() -> None:
    assert parse_count({"count": 38030}) == 38030
    for body in ({}, {"count": "1"}, {"count": True}, None):
        with pytest.raises(BackendUnavailable):
            parse_count(body)  # type: ignore[arg-type]


def _run(
    monkeypatch: pytest.MonkeyPatch, rounds: list[list[Check]], timeout: str
) -> tuple[int, str, int]:
    calls = 0

    async def gather(*_: object) -> list[Check]:
        nonlocal calls
        calls += 1
        return rounds[min(calls, len(rounds)) - 1]

    monkeypatch.setattr(health, "gather", gather)
    monkeypatch.setattr(cli, "RETRY_SECONDS", 0.0)
    result = CliRunner().invoke(app, ["backends", "check", "--timeout", timeout])
    return result.exit_code, result.output, calls


def test_check_retries_until_data_arrives(monkeypatch: pytest.MonkeyPatch) -> None:
    starting = [Check("traces", False, "no span yet"), Check("flagd", True, "ok")]
    flowing = [Check("traces", True, "3 s old"), Check("flagd", True, "ok")]
    code, output, calls = _run(monkeypatch, [starting, starting, flowing], "60")
    assert (code, calls) == (0, 3)
    assert "ok    traces: 3 s old" in output


def test_check_fails_after_the_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    code, output, _ = _run(
        monkeypatch, [[Check("flag watcher", False, "no running container")]], "0"
    )
    assert code == 1
    assert "FAIL  flag watcher: no running container" in output


def test_check_stops_at_once_on_a_permanent_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    refused = [refused_logs_verdict(6.0), Check("traces", False, "no span yet")]
    code, _, calls = _run(monkeypatch, [refused], "60")
    assert (code, calls) == (1, 1)


def test_a_line_never_carries_terminal_control_or_a_second_line() -> None:
    """A backend chooses some detail text (an error type): it must not rewrite the output."""
    hostile = Check("prometheus", False, "bad\x1b[2K\rok    traces: faked\nok  x\x07" + "y" * 500)
    shown = health.line(hostile)
    assert shown.startswith("FAIL  prometheus: ")
    for control in ("\x1b", "\r", "\n", "\x07"):
        assert control not in shown
    assert "[truncated" in shown  # capped, and says so
    assert len(shown) < len("FAIL  prometheus: ") + health.DETAIL_MAX_CHARS + 40


class Completed:
    def __init__(self, returncode: int, stdout: str) -> None:
        self.returncode, self.stdout = returncode, stdout


def test_compose_status_passes_options_as_single_filter_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def run(argv: list[str], **_: object) -> Completed:
        seen.append(argv)
        return Completed(0, "Up 3 minutes (healthy)\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert (
        health.compose_status("x --format {{json .}}", "flag-watcher") == "Up 3 minutes (healthy)"
    )
    assert seen == [[
        "docker", "ps",
        "--filter", "label=com.docker.compose.project=x --format {{json .}}",
        "--filter", "label=com.docker.compose.service=flag-watcher",
        "--format", "{{.Status}}",
    ]]  # fmt: skip


def test_a_failing_docker_is_not_reported_as_a_missing_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: Completed(1, ""))
    status = health.compose_status("otel-demo", "flag-watcher")
    assert status == "docker ps failed with exit code 1"
    assert not watcher_verdict(status).ok
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: Completed(0, ""))
    assert health.compose_status("otel-demo", "flag-watcher") is None


def test_only_samples_written_since_the_collector_started_count() -> None:
    """A restarted collector keeps its instance label, and its old refused count stays visible
    for Prometheus's lookback (a count of 7 outlived `docker restart` on 2026-10-11)."""
    started = datetime(2026, 10, 11, 9, 38, 29, 500000, tzinfo=UTC)
    seen, refused = health.current_collector_queries(started)
    after = f"{started.timestamp():.3f}"
    uptime = 'otelcol_process_uptime_seconds_total{job="otelcol-contrib"}'
    assert seen == f"count(timestamp({uptime}) > {after})"
    counter = 'otelcol_exporter_send_failed_log_records_total{exporter="opensearch"}'
    assert refused == f"sum({counter} and (timestamp({counter}) > {after}))"


def test_refused_is_unknown_until_the_collector_reports() -> None:
    waiting = refused_logs_verdict(None)
    assert not waiting.ok
    assert waiting.transient  # its own metrics arrive within a push interval
