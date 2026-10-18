"""What the `faultline tools`, `evidence`, `changes`, `snapshot` and `db` commands do, apart from
their I/O.

`tools call` replays: a call's windows come from the alert it investigates (`--alert`, or the
snapshot's only alert that can start an investigation) by the rule both modes share
(`tools.investigation`, ADR 0010), and "now" is the end of the recorded data, so a replayed call
sees the world as it was recorded. It never reads `case.yaml`.
"""

import hashlib
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter
from ulid import ULID

from faultline.config.settings import Settings
from faultline.domain.base import TimeWindow
from faultline.domain.calls import AnyToolCall, ToolCall
from faultline.domain.contracts import Evidence
from faultline.domain.errors import ConfigError, ToolError
from faultline.ledger import db
from faultline.ledger.changes import PostgresChangeFeed
from faultline.ledger.repository import PostgresEvidenceSink
from faultline.ledger.store import FileContentStore
from faultline.telemetry.live import flag_watcher
from faultline.telemetry.live import http as live_http
from faultline.telemetry.live.alertmanager import AlertmanagerReader
from faultline.telemetry.live.backend import open_live_backend
from faultline.telemetry.live.flagd import FlagdClient
from faultline.telemetry.live.flagd_sync import FlagdSyncClient
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.telemetry.snapshot import exporter, parquet
from faultline.telemetry.snapshot.format import SnapshotCase, SnapshotMeta
from faultline.telemetry.snapshot.host import HostSample
from faultline.telemetry.snapshot.store import PARQUET_FILES, load_snapshot
from faultline.telemetry.timeparse import from_iso8601
from faultline.telemetry.types import ChangeEvent
from faultline.tools.catalog import default_registry
from faultline.tools.evidence import EvidenceSink, InMemoryEvidenceSink, sha256_hex
from faultline.tools.investigation import alert_context, choose_alert, replay_alerts, replay_now
from faultline.tools.registry import ToolResult

_CALLS: TypeAdapter[AnyToolCall] = TypeAdapter(ToolCall)
CLI_AGENT = "cli"


def parse_call(tool: str, params: dict[str, Any]) -> AnyToolCall:
    """A typed call from a tool name and its JSON parameters (`ValidationError` otherwise)."""
    return _CALLS.validate_python({**params, "tool": tool})


def new_change_id() -> str:
    return f"chg-{str(ULID()).lower()}"


def build_change(
    *,
    kind: str,
    target: str,
    service: str | None,
    description: str,
    author: str | None,
    at: str | None,
    earliest: str | None,
    latest: str | None,
    now: datetime,
    change_id: str,
) -> ChangeEvent:
    """A change entered by hand. Its time is `at`, or the interval `earliest` to `latest`; text
    must carry an offset (never assumed UTC) and is converted to UTC. Pure."""
    if (at is None) == (earliest is None and latest is None):
        raise ConfigError("give either --at or both --earliest and --latest")
    if at is None and (earliest is None or latest is None):
        raise ConfigError("--earliest and --latest go together")
    first = from_iso8601(at if at is not None else str(earliest))
    last = from_iso8601(at if at is not None else str(latest))
    if last > now:
        raise ConfigError("a change cannot end in the future")
    return ChangeEvent.model_validate(
        {
            "id": change_id,
            "kind": kind,
            "target": target,
            "service": service,
            "description": description,
            "author": author,
            "ts_earliest": first,
            "ts_latest": last,
            "observed_at": now,
        }
    )


def parse_window(start: str, end: str) -> TimeWindow:
    """A window from two offset-carrying ISO 8601 texts, in UTC. Pure."""
    return TimeWindow(start=from_iso8601(start), end=from_iso8601(end))


async def add_change(settings: Settings, change: ChangeEvent) -> None:
    engine = db.create_engine(settings)
    try:
        await PostgresChangeFeed(engine).add([change])
    finally:
        await engine.dispose()


async def list_changes(
    settings: Settings, window: TimeWindow, service: str | None
) -> list[ChangeEvent]:
    engine = db.create_engine(settings)
    try:
        return await PostgresChangeFeed(engine).list(window, service=service)
    finally:
        await engine.dispose()


async def watch_changes(settings: Settings, heartbeat: Path | None = None) -> None:
    """Run the flag watcher until cancelled: flagd's event stream (evaluation port), definitions
    from the sync service, changes into the Postgres change feed. With `heartbeat`, the file's
    modification time is set after each handled message (about every 20 s, flagd's keep-alive)."""
    engine = db.create_engine(settings)
    http = live_http.client(str(settings.flagd_url))
    sync = FlagdSyncClient(settings.flagd_sync_address)
    feed = PostgresChangeFeed(engine)
    try:
        await feed.check_writable()  # exits non-zero, so the supervisor restarts and reports it
        await flag_watcher.watch(
            FlagdClient(http).events,
            sync.fetch_all,
            feed,
            lambda: datetime.now(UTC),
            on_handled=None if heartbeat is None else heartbeat.touch,
        )
    finally:
        await sync.close()
        await http.aclose()
        await engine.dispose()


def new_investigation_id() -> str:
    return f"inv_{str(ULID()).lower()}"


@dataclass(frozen=True)
class Called:
    result: ToolResult
    investigation_id: str


async def call_tool(
    settings: Settings,
    call: AnyToolCall,
    snapshot_id: str,
    investigation_id: str,
    ledger: str,
    alert: str | None = None,
) -> Called:
    backend = ReplayBackend.open(settings.cases_dir, snapshot_id)
    engine = None
    try:
        chosen = choose_alert(replay_alerts(backend.snapshot), alert, replay_now(backend.snapshot))
        engine = db.create_engine(settings) if ledger == "postgres" else None
        sink: EvidenceSink = (
            PostgresEvidenceSink(
                engine, FileContentStore(settings.evidence_dir, settings.evidence_max_bytes)
            )
            if engine is not None
            else InMemoryEvidenceSink()
        )
        context = alert_context(
            chosen.starts_at,
            replay_now(backend.snapshot),
            investigation_id=investigation_id,
            agent=CLI_AGENT,
            backend=backend,
            sink=sink,
        )
        return Called(await default_registry().call(context, call), investigation_id)
    finally:
        backend.close()
        if engine is not None:
            await engine.dispose()


async def show_evidence(settings: Settings, evidence_id: str) -> Evidence:
    engine = db.create_engine(settings)
    try:
        sink = PostgresEvidenceSink(
            engine, FileContentStore(settings.evidence_dir, settings.evidence_max_bytes)
        )
        found = await sink.get(evidence_id)
    finally:
        await engine.dispose()
    if found is None:
        raise ToolError(f"no evidence {evidence_id}")
    return found


@dataclass(frozen=True)
class Replayed:
    evidence: Evidence
    stored_sha256: str
    replayed_sha256: str

    @property
    def matches(self) -> bool:
        return self.stored_sha256 == self.replayed_sha256 == self.evidence.full_result_sha256


async def replay_evidence(settings: Settings, evidence_id: str) -> Replayed:
    """Recompute an `ok` row's full result from its `QuerySpec` and compare the hashes."""
    engine = db.create_engine(settings)
    try:
        sink = PostgresEvidenceSink(
            engine, FileContentStore(settings.evidence_dir, settings.evidence_max_bytes)
        )
        found = await sink.get(evidence_id)
        if found is None:
            raise ToolError(f"no evidence {evidence_id}")
        stored = sha256_hex(await sink.full_result(found.full_result_ref))
    finally:
        await engine.dispose()
    snapshot_id = found.query.snapshot_id
    if found.query.backend != "replay" or snapshot_id is None:
        raise ToolError(f"{evidence_id} was recorded live; live replay arrives in slice 6")
    backend = ReplayBackend.open(settings.cases_dir, snapshot_id)
    try:
        replayed = sha256_hex(await default_registry().recompute(found, backend))
    finally:
        backend.close()
    return Replayed(found, stored, replayed)


async def upgrade_database(settings: Settings) -> None:
    engine = db.create_engine(settings, migrations=True)
    try:
        await db.upgrade(engine)
    finally:
        await engine.dispose()


def tool_names() -> list[str]:
    return sorted(default_registry().tools_for(CLI_AGENT))


def cases_dir_exists(settings: Settings) -> bool:
    return Path(settings.cases_dir).is_dir()


# In a checkout of the repository; an installed package without it needs --demo-version.
REPO_ROOT = Path(__file__).resolve().parents[3]
DEMO_ENV = REPO_ROOT / "deploy" / "otel-demo" / "demo.env"
# The rules that choose a case's alert (ADR 0010); their hash goes into meta.json.
ALERT_RULES = REPO_ROOT / "deploy" / "otel-demo" / "overlays" / "rules" / "faultline.rules.yml"
GIT_TIMEOUT_S = 10.0


def recording_commit(repo: Path = REPO_ROOT) -> str:
    """The commit of the code that records a snapshot, for its `meta.json` (owner, 2026-10-17).

    Refused when the checkout is not exactly that commit: a tracked file differs from HEAD; a file
    under `src/` is untracked or ignored, outside `__pycache__` (it could be imported: a package
    directory shadows a module, a sourceless `.pyc` loads); or git was told to stop checking a
    tracked file (`skip-worktree`, `assume-unchanged`) (security review, 2026-10-17)."""

    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 (fixed argv; only this function's own arguments)
            ["git", "-C", str(repo), *args],  # noqa: S607
            capture_output=True, text=True, check=True, timeout=GIT_TIMEOUT_S,
        ).stdout  # fmt: skip

    try:
        head = git("rev-parse", "HEAD").strip()
        changed = git("status", "--porcelain", "--untracked-files=no")
        under_src = git(
            "status", "--porcelain", "--untracked-files=all", "--ignored=matching", "--", "src"
        )
        flags = git("ls-files", "-v")
    except (OSError, subprocess.SubprocessError) as error:
        raise ConfigError("cannot read the git commit of the recording code") from error
    extra = [line for line in under_src.splitlines() if "/__pycache__/" not in line]
    unchecked = [line for line in flags.splitlines() if line[:1] == "S" or line[:1].islower()]
    if changed or extra or unchecked:
        raise ConfigError(
            "record from a clean checkout: tracked files differ from HEAD, src/ holds untracked or"
            " ignored files, or git skips checking some files; meta.json could not name the code"
            " that recorded"
        )
    return head


def demo_version(path: Path = DEMO_ENV) -> str:
    """The pinned demo release (`DEMO_VERSION` in the overlay's env file)."""
    try:
        lines = path.read_text().splitlines()
    except OSError as error:
        raise ConfigError(f"cannot read {path}; pass --demo-version") from error
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "DEMO_VERSION" and value.strip():
            return value.strip()
    raise ConfigError(f"{path} sets no DEMO_VERSION; pass --demo-version")


def parse_scenario(items: list[str]) -> dict[str, str]:
    """`key=value` pairs. Pure."""
    scenario: dict[str, str] = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ConfigError("--scenario takes key=value")
        scenario[key.strip()] = value.strip()
    return scenario


def snapshot_case(
    case_id: str, t0: str, incident_end: str, version: str, scenario: dict[str, str]
) -> SnapshotCase:
    """The case `snapshot record` writes, with the default windows. Naive times are refused."""
    return exporter.default_case(
        case_id, from_iso8601(t0), from_iso8601(incident_end), version, scenario
    )


async def record_snapshot(
    settings: Settings,
    case: SnapshotCase,
    options: exporter.ExportOptions,
    host_samples: Sequence[HostSample] | None = None,
) -> SnapshotMeta:
    commit = recording_commit()  # before any read: a dirty checkout records nothing
    try:
        rules_sha256 = hashlib.sha256(ALERT_RULES.read_bytes()).hexdigest()
    except OSError as error:
        raise ConfigError("cannot read the demo's alert rules") from error
    engine = db.create_engine(settings)
    live = open_live_backend(settings, engine)
    alerts_http = live_http.client(str(settings.alertmanager_url))
    try:
        return await exporter.record_snapshot(
            live,
            AlertmanagerReader(alerts_http),
            case,
            settings.cases_dir,
            now=datetime.now(UTC),
            options=options,
            faultline_commit=commit,
            alert_rules_sha256=rules_sha256,
            host_samples=host_samples,
        )
    finally:
        await alerts_http.aclose()
        await live.aclose()
        await engine.dispose()


@dataclass(frozen=True)
class SnapshotSummary:
    meta: SnapshotMeta
    case: SnapshotCase
    rows: dict[str, int]
    bytes: dict[str, int]


def verify_snapshot(settings: Settings, snapshot_id: str) -> SnapshotSummary:
    """Load a snapshot as replay does (manifest, hashes, catalog, schemas) and count its rows."""
    loaded = load_snapshot(settings.cases_dir, snapshot_id)
    data = loaded.data
    ReplayBackend(data).close()  # the catalog check, the schemas and the DuckDB load
    kinds = dict(zip(PARQUET_FILES, ("metrics", "traces", "logs"), strict=True))
    rows = {
        name: int(parquet.read_checked(content, kinds[name], name).num_rows)
        for name, content in data.parquet.items()
    }
    rows |= {
        "alerts.json": len(data.alerts),
        "changes.json": len(data.changes),
        "status.json": len(data.status),
        "topology.json": len(data.topology),
    }
    sizes = {name: len(content) for name, content in data.parquet.items()}
    return SnapshotSummary(meta=loaded.meta, case=loaded.case, rows=rows, bytes=sizes)
