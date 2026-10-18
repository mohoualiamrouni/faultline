"""Command-line entry point: `uv run faultline --help`."""

import asyncio
import json
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from faultline import __version__
from faultline.config.models import load_config
from faultline.config.settings import Settings
from faultline.domain.errors import ConfigError, FaultlineError, FrozenManifestMismatch
from faultline.evals.manifest import FROZEN_DIR, verify_frozen
from faultline.ledger import commands
from faultline.mcp_servers import telemetry as telemetry_server
from faultline.observability.logging import configure_logging
from faultline.telemetry.live import health
from faultline.telemetry.snapshot import exporter, host
from faultline.telemetry.snapshot.format import SnapshotMeta

app = typer.Typer(
    name="faultline",
    help="Evidence-grounded incident investigator for microservices.",
    no_args_is_help=True,
    add_completion=False,
)
config_app = typer.Typer(help="Inspect the resolved configuration.", no_args_is_help=True)
app.add_typer(config_app, name="config")
tools_app = typer.Typer(help="List and call telemetry tools (replay mode).", no_args_is_help=True)
app.add_typer(tools_app, name="tools")
evidence_app = typer.Typer(help="Show and replay evidence rows.", no_args_is_help=True)
app.add_typer(evidence_app, name="evidence")
changes_app = typer.Typer(help="Record and list changes in the change feed.", no_args_is_help=True)
app.add_typer(changes_app, name="changes")
db_app = typer.Typer(help="Manage the evidence ledger database.", no_args_is_help=True)
app.add_typer(db_app, name="db")
backends_app = typer.Typer(help="Check the live telemetry backends.", no_args_is_help=True)
app.add_typer(backends_app, name="backends")
snapshot_app = typer.Typer(help="Record and verify incident snapshots.", no_args_is_help=True)
app.add_typer(snapshot_app, name="snapshot")
mcp_app = typer.Typer(help="Serve Faultline's tools to MCP clients.", no_args_is_help=True)
app.add_typer(mcp_app, name="mcp")


@app.callback()
def main() -> None:
    """Faultline command-line interface."""
    # JSON lines with UTC timestamps and secret keys redacted (CLAUDE.md rule 13), on stderr so
    # they never mix with a command's output on stdout.
    configure_logging(stream=sys.stderr)


@app.command()
def version() -> None:
    """Print the installed Faultline version."""
    typer.echo(__version__)


@app.command("verify-frozen")
def verify_frozen_command(
    root: Annotated[
        Path | None, typer.Option(help=f"Frozen data directory. Default: {FROZEN_DIR}")
    ] = None,
) -> None:
    """Check the frozen evaluation data against its SHA-256 manifest."""
    try:
        checked = verify_frozen(root)
    except FrozenManifestMismatch as error:
        typer.echo(f"verify-frozen: FAILED: {error}", err=True)
        raise typer.Exit(code=1) from error
    if checked is None:
        typer.echo(f"verify-frozen: no frozen split yet (M2), {root or FROZEN_DIR} does not exist")
    else:
        typer.echo(f"verify-frozen: OK, {checked} files match {root or FROZEN_DIR}/MANIFEST.sha256")


@config_app.command("show")
def config_show() -> None:
    """Print the resolved settings and YAML configuration as JSON. Secrets are masked."""
    try:
        settings = Settings()
        config = load_config(settings)
    except ValidationError as error:
        # Field paths and messages only: str(error) would echo the offending input values.
        details = error.errors(include_url=False, include_input=False, include_context=False)
        for detail in details:
            location = ".".join(str(part) for part in detail["loc"])
            typer.echo(f"config: FAILED: {location}: {detail['msg']}", err=True)
        raise typer.Exit(code=1) from error
    except ConfigError as error:
        typer.echo(f"config: FAILED: {error}", err=True)
        raise typer.Exit(code=1) from error
    resolved = {
        "settings": settings.model_dump(mode="json"),
        "config": config.model_dump(mode="json"),
    }
    typer.echo(json.dumps(resolved, indent=2, sort_keys=True))


# Every failure a command can meet on bad input or an unreachable database: reported in one line,
# never as a traceback (a traceback can show input values).
_CALL_ERRORS = (
    ValidationError, FaultlineError, ValueError, RecursionError, OSError, SQLAlchemyError,
)  # fmt: skip
MAX_PARAMS_BYTES = 64 * 1024
RETRY_SECONDS = 10.0  # between rounds of `backends check`


def _host_swap(meta: SnapshotMeta) -> str:
    if meta.host_swap is None:
        return "not sampled (no --host-samples when recording)"
    return host.describe(meta.host_swap)


def _fail(prefix: str, error: Exception) -> typer.Exit:
    """Print a failure without echoing input values, and return the exit to raise."""
    if isinstance(error, SQLAlchemyError):
        # The message can hold SQL; the class says enough, with the usual cause.
        typer.echo(f"{prefix}: FAILED: database error ({type(error).__name__});"
                   " is Postgres running (`make up`) and migrated (`faultline db upgrade`)?",
                   err=True)  # fmt: skip
    elif isinstance(error, ValidationError):
        for detail in error.errors(include_url=False, include_input=False, include_context=False):
            location = ".".join(str(part) for part in detail["loc"])
            typer.echo(f"{prefix}: FAILED: {location}: {detail['msg']}", err=True)
    else:
        typer.echo(f"{prefix}: FAILED: {type(error).__name__}: {error}", err=True)
    return typer.Exit(code=1)


@tools_app.command("list")
def tools_list() -> None:
    """List the telemetry tools."""
    for name in commands.tool_names():
        typer.echo(name)


@tools_app.command("call")
def tools_call(
    tool: Annotated[str, typer.Argument(help="Tool name, for example metrics.service_kpis.")],
    snapshot: Annotated[str, typer.Option(help="Snapshot id under FAULTLINE_CASES_DIR.")],
    params: Annotated[str, typer.Option(help="The tool's parameters as a JSON object.")] = "{}",
    investigation: Annotated[
        str | None, typer.Option(help="Investigation id. Default: a new one.")
    ] = None,
    ledger: Annotated[
        str, typer.Option(help="Where evidence goes: postgres (needs `make up`) or memory.")
    ] = "postgres",
    alert: Annotated[
        str | None,
        typer.Option(
            help="Fingerprint of the alert investigated; its start sets the windows (ADR 0010)."
            " Default: the snapshot's only alert that can start an investigation."
        ),
    ] = None,
) -> None:
    """Call a tool on a recorded snapshot and print its digest and evidence id."""
    try:
        if ledger not in ("postgres", "memory"):
            raise ConfigError("--ledger is postgres or memory")
        if len(params.encode()) > MAX_PARAMS_BYTES:
            raise ConfigError(f"--params is larger than {MAX_PARAMS_BYTES} bytes")
        decoded: Any = json.loads(params)
        if not isinstance(decoded, dict):
            raise ConfigError("--params must be a JSON object")
        call = commands.parse_call(tool, decoded)
        called = asyncio.run(
            commands.call_tool(
                Settings(),
                call,
                snapshot,
                investigation or commands.new_investigation_id(),
                ledger,
                alert,
            )
        )
    except (
        ValidationError,
        FaultlineError,
        json.JSONDecodeError,
        OSError,
        SQLAlchemyError,
    ) as error:
        raise _fail("tools call", error) from error
    result = called.result
    typer.echo(result.digest)
    typer.echo(
        f"-- evidence {result.evidence_id} ({result.stats.outcome}), investigation"
        f" {called.investigation_id}, ledger {ledger}"
    )


@evidence_app.command("show")
def evidence_show(evidence_id: str) -> None:
    """Print one evidence row as JSON."""
    try:
        found = asyncio.run(commands.show_evidence(Settings(), evidence_id))
    except _CALL_ERRORS as error:
        raise _fail("evidence show", error) from error
    typer.echo(found.model_dump_json(indent=2))


@evidence_app.command("replay")
def evidence_replay(evidence_id: str) -> None:
    """Recompute an evidence row's full result from its query and compare the hashes."""
    try:
        replayed = asyncio.run(commands.replay_evidence(Settings(), evidence_id))
    except _CALL_ERRORS as error:
        raise _fail("evidence replay", error) from error
    verdict = "OK" if replayed.matches else "MISMATCH"
    typer.echo(
        f"evidence replay: {verdict}: recorded {replayed.evidence.full_result_sha256},"
        f" stored {replayed.stored_sha256}, replayed {replayed.replayed_sha256}"
    )
    if not replayed.matches:
        raise typer.Exit(code=1)


@changes_app.command("add")
def changes_add(
    kind: Annotated[str, typer.Option(help="flag, deploy or config.")],
    target: Annotated[str, typer.Option(help="Flag key, service or configuration item.")],
    description: Annotated[str, typer.Option(help="What changed.")],
    service: Annotated[str | None, typer.Option(help="Service the change applies to.")] = None,
    author: Annotated[str | None, typer.Option(help="Who made the change.")] = None,
    at: Annotated[
        str | None, typer.Option(help="Exact time, ISO 8601 with an offset (Z or +02:00).")
    ] = None,
    earliest: Annotated[
        str | None, typer.Option(help="Earliest possible time, when the exact one is unknown.")
    ] = None,
    latest: Annotated[str | None, typer.Option(help="Latest possible time.")] = None,
) -> None:
    """Record a change the flag watcher cannot see (a deploy, a configuration change)."""
    try:
        change = commands.build_change(
            kind=kind,
            target=target,
            service=service,
            description=description,
            author=author,
            at=at,
            earliest=earliest,
            latest=latest,
            now=datetime.now(UTC),
            change_id=commands.new_change_id(),
        )
        asyncio.run(commands.add_change(Settings(), change))
    except _CALL_ERRORS as error:
        raise _fail("changes add", error) from error
    typer.echo(
        f"changes add: OK: {change.id} [{change.kind}] {change.target}"
        f" {change.ts_earliest.isoformat()} to {change.ts_latest.isoformat()}"
    )


@changes_app.command("list")
def changes_list(
    start: Annotated[str, typer.Option(help="Window start, ISO 8601 with an offset.")],
    end: Annotated[str, typer.Option(help="Window end, ISO 8601 with an offset.")],
    service: Annotated[str | None, typer.Option(help="Only this service's changes.")] = None,
) -> None:
    """Print the changes whose time interval overlaps the window, one JSON object per line."""
    try:
        window = commands.parse_window(start, end)
        found = asyncio.run(commands.list_changes(Settings(), window, service))
    except _CALL_ERRORS as error:
        raise _fail("changes list", error) from error
    for change in found:
        typer.echo(change.model_dump_json())


@changes_app.command("watch")
def changes_watch(
    heartbeat: Annotated[
        Path | None,
        typer.Option(help="File touched after each handled stream message, for a healthcheck."),
    ] = None,
) -> None:
    """Record flag changes as they happen: follow flagd's event stream (FLAGD_URL), read the flag
    definitions from its sync service (FLAGD_SYNC_ADDRESS) and write each change with its time
    interval. Runs until interrupted (Ctrl-C)."""
    settings = Settings()
    typer.echo(
        f"changes watch: following {settings.flagd_url} and {settings.flagd_sync_address};"
        " Ctrl-C to stop"
    )
    try:
        asyncio.run(commands.watch_changes(settings, heartbeat))
    except KeyboardInterrupt:
        typer.echo("changes watch: stopped")
    except _CALL_ERRORS as error:
        raise _fail("changes watch", error) from error


@backends_app.command("check")
def backends_check(
    timeout: Annotated[
        float, typer.Option(help="Seconds to keep retrying until every check passes.")
    ] = 180.0,
    project: Annotated[str, typer.Option(help="Compose project of the demo.")] = "otel-demo",
    watcher_service: Annotated[
        str, typer.Option(help="Compose service that runs `changes watch`.")
    ] = "flag-watcher",
    collector_service: Annotated[
        str, typer.Option(help="Compose service of the demo's OpenTelemetry collector.")
    ] = "otel-collector",
) -> None:
    """Fail unless every backend ingests fresh data: span metrics, traces, logs (none refused),
    flagd, and the flag watcher (`make demo-check`). Retries until `--timeout`, since a stack
    that just started has no data yet."""
    deadline = time.monotonic() + timeout
    try:
        settings = Settings()
        while True:
            checks = asyncio.run(
                health.gather(
                    settings,
                    lambda: datetime.now(UTC),
                    lambda: health.compose_status(project, watcher_service),
                    lambda: health.compose_started_at(project, collector_service),
                )
            )
            failed = [check for check in checks if not check.ok]
            if not failed or time.monotonic() > deadline or not all(c.transient for c in failed):
                break
            time.sleep(RETRY_SECONDS)
    except _CALL_ERRORS as error:
        raise _fail("backends check", error) from error
    for check in checks:
        typer.echo(health.line(check))
    if not all(check.ok for check in checks):
        raise typer.Exit(code=1)


@backends_app.command("continuity")
def backends_continuity(
    start: Annotated[str, typer.Option(help="Window start, ISO 8601 with an offset.")],
    end: Annotated[str, typer.Option(help="Window end, ISO 8601 with an offset.")],
) -> None:
    """Fail if a series the metric catalog reads has a hole of more than three 15 s steps in the
    window (the M1 acceptance run checks its history before T0, then the whole recording)."""
    try:
        window = commands.parse_window(start, end)
        checks = asyncio.run(health.continuity(Settings(), window))
    except _CALL_ERRORS as error:
        raise _fail("backends continuity", error) from error
    for check in checks:
        typer.echo(health.line(check))
    if not all(check.ok for check in checks):
        raise typer.Exit(code=1)


@snapshot_app.command("record")
def snapshot_record(
    case_id: Annotated[str, typer.Option(help="Snapshot id: lowercase letters, digits, - and _.")],
    t0: Annotated[str, typer.Option(help="Injection time, ISO 8601 with an offset (Z or +02:00).")],
    incident_end: Annotated[str, typer.Option(help="End of the incident window, with an offset.")],
    scenario: Annotated[
        list[str] | None, typer.Option(help="Scenario parameter key=value; repeat for more.")
    ] = None,
    demo_version: Annotated[
        str | None, typer.Option(help="Demo release. Default: DEMO_VERSION in demo.env.")
    ] = None,
    min_trace_coverage: Annotated[
        float,
        typer.Option(
            help="Refuse when the first trace minute is below this share of the"
            " control window's median (Jaeger forgot it); 0 turns it off."
        ),
    ] = exporter.DEFAULT_OPTIONS.min_trace_coverage,
    host_samples: Annotated[
        Path | None,
        typer.Option(
            help="The acceptance run's host samples (CSV columns utc, seconds, swap_in_kib,"
            " swap_out_kib): meta.json then says whether the host swapped during the reference"
            " window and the incident."
        ),
    ] = None,
) -> None:
    """Record a snapshot of the live demo under FAULTLINE_CASES_DIR: catalog series from 2 h
    before T0, traces, logs and changes from the control window (T0-32m to T0-12m) to the
    incident end, with the default windows (SPEC 5.5)."""
    try:
        case = commands.snapshot_case(
            case_id,
            t0,
            incident_end,
            demo_version or commands.demo_version(),
            commands.parse_scenario(scenario or []),
        )
        options = replace(exporter.DEFAULT_OPTIONS, min_trace_coverage=min_trace_coverage)
        samples = None if host_samples is None else host.read_host_samples(host_samples)
        meta = asyncio.run(commands.record_snapshot(Settings(), case, options, samples))
    except _CALL_ERRORS as error:
        raise _fail("snapshot record", error) from error
    typer.echo(
        f"snapshot record: OK: {meta.snapshot_id}, recorded at {meta.recorded_at.isoformat()}"
        f" by commit {meta.faultline_commit}"
    )
    for name, digest in sorted(meta.files.items()):
        typer.echo(f"  {name} sha256 {digest}")
    typer.echo(f"  host swap: {_host_swap(meta)}")


@snapshot_app.command("verify")
def snapshot_verify(snapshot_id: str) -> None:
    """Check a snapshot as replay loads it (manifest, file hashes, metric catalog, Parquet
    schemas) and print its windows and row counts."""
    try:
        summary = commands.verify_snapshot(Settings(), snapshot_id)
    except _CALL_ERRORS as error:
        raise _fail("snapshot verify", error) from error
    windows = summary.case.windows
    typer.echo(f"snapshot verify: OK: {snapshot_id}, T0 {summary.case.t0.isoformat()}")
    typer.echo(f"  recorded at {summary.meta.recorded_at.isoformat()} by commit"
               f" {summary.meta.faultline_commit or 'unknown (no commit recorded)'}")  # fmt: skip
    typer.echo(f"  host swap: {_host_swap(summary.meta)}")
    for name in ("history", "control", "incident"):
        window = getattr(windows, name)
        typer.echo(f"  {name}: {window.start.isoformat()} to {window.end.isoformat()}")
    named, extents = summary.case.trigger_alert, summary.meta.extents
    if named is not None:
        series, events, graph = extents.metrics, extents.events, extents.topology
        typer.echo(f"  alert {named.fingerprint} from {named.starts_at.isoformat()}: series"
                   f" {series.start.isoformat()} to {series.end.isoformat()}, events from"
                   f" {events.start.isoformat()}, reference window {graph.start.isoformat()} to"
                   f" {graph.end.isoformat()}")  # fmt: skip
    for name, count in sorted(summary.rows.items()):
        size = summary.bytes.get(name)
        typer.echo(f"  {name}: {count} rows" + (f", {size} bytes" if size is not None else ""))


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Apply the ledger migrations to FAULTLINE_DATABASE_URL."""
    try:
        asyncio.run(commands.upgrade_database(Settings()))
    except _CALL_ERRORS as error:
        raise _fail("db upgrade", error) from error
    typer.echo("db upgrade: OK")


@mcp_app.command("telemetry")
def mcp_telemetry(
    mode: Annotated[str, typer.Option(help="replay (a snapshot) or live (the demo).")] = "replay",
    snapshot: Annotated[
        str | None, typer.Option(help="Snapshot id under FAULTLINE_CASES_DIR, in replay mode.")
    ] = None,
    alert: Annotated[
        str | None,
        typer.Option(
            help="Fingerprint of the alert investigated; its start sets the windows (ADR 0010)."
            " Replay: the alert the snapshot's data follows (the default). Live default: none,"
            " the windows anchor at the time the server starts."
        ),
    ] = None,
    ledger: Annotated[
        str, typer.Option(help="Where evidence goes: postgres (needs `make up`) or memory.")
    ] = "postgres",
    port: Annotated[
        int | None,
        typer.Option(min=1024, max=65535, help="Port on 127.0.0.1. Default: FAULTLINE_MCP_PORT."),
    ] = None,
) -> None:
    """Serve the telemetry tools over MCP: streamable HTTP on 127.0.0.1, every request with the
    bearer token FAULTLINE_MCP_TOKEN. Runs until interrupted (Ctrl-C)."""
    try:
        settings = Settings()
        asyncio.run(
            telemetry_server.serve(
                settings,
                mode=_mode(mode),
                snapshot=snapshot,
                alert=alert,
                ledger=_ledger(ledger),
                port=port if port is not None else settings.mcp_port,
                announce=lambda text: typer.echo(text, err=True),
            )
        )
    except KeyboardInterrupt:
        typer.echo("faultline-telemetry: stopped", err=True)
    except _CALL_ERRORS as error:
        raise _fail("mcp telemetry", error) from error


def _mode(value: str) -> Literal["live", "replay"]:
    if value == "live":
        return "live"
    if value == "replay":
        return "replay"
    raise ConfigError("--mode is live or replay")


def _ledger(value: str) -> Literal["postgres", "memory"]:
    if value == "postgres":
        return "postgres"
    if value == "memory":
        return "memory"
    raise ConfigError("--ledger is postgres or memory")
