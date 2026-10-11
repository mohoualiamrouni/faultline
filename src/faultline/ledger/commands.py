"""What the `faultline tools`, `evidence`, `changes` and `db` commands do, apart from their I/O.

Replay only in this slice: live backends arrive in slice 6. A call runs with the snapshot's
history window as the investigation's range, its control window as the topology window, and the
snapshot's recording time as "now", so a replayed call sees the world as it was recorded.
"""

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
from faultline.telemetry.live.flagd import FlagdClient
from faultline.telemetry.live.flagd_sync import FlagdSyncClient
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.telemetry.timeparse import from_iso8601
from faultline.telemetry.types import ChangeEvent
from faultline.tools.catalog import default_registry
from faultline.tools.evidence import EvidenceSink, InMemoryEvidenceSink, sha256_hex
from faultline.tools.registry import ToolContext, ToolResult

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
    settings: Settings, call: AnyToolCall, snapshot_id: str, investigation_id: str, ledger: str
) -> Called:
    backend = ReplayBackend.open(settings.cases_dir, snapshot_id)
    engine = db.create_engine(settings) if ledger == "postgres" else None
    sink: EvidenceSink = (
        PostgresEvidenceSink(
            engine, FileContentStore(settings.evidence_dir, settings.evidence_max_bytes)
        )
        if engine is not None
        else InMemoryEvidenceSink()
    )
    windows = backend.snapshot.case.windows
    context = ToolContext(
        investigation_id=investigation_id,
        agent=CLI_AGENT,
        backend=backend,
        sink=sink,
        bounds=windows.history,
        topology_window=windows.control,
        clock=lambda: backend.snapshot.meta.recorded_at,
    )
    try:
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
