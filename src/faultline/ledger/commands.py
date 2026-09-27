"""What the `faultline tools`, `evidence` and `db` commands do, apart from their I/O.

Replay only in this slice: live backends arrive in slice 6. A call runs with the snapshot's
history window as the investigation's range, its control window as the topology window, and the
snapshot's recording time as "now", so a replayed call sees the world as it was recorded.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter
from ulid import ULID

from faultline.config.settings import Settings
from faultline.domain.calls import AnyToolCall, ToolCall
from faultline.domain.contracts import Evidence
from faultline.domain.errors import ToolError
from faultline.ledger import db
from faultline.ledger.repository import PostgresEvidenceSink
from faultline.ledger.store import FileContentStore
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.tools.catalog import default_registry
from faultline.tools.evidence import EvidenceSink, InMemoryEvidenceSink, sha256_hex
from faultline.tools.registry import ToolContext, ToolResult

_CALLS: TypeAdapter[AnyToolCall] = TypeAdapter(ToolCall)
CLI_AGENT = "cli"


def parse_call(tool: str, params: dict[str, Any]) -> AnyToolCall:
    """A typed call from a tool name and its JSON parameters (`ValidationError` otherwise)."""
    return _CALLS.validate_python({**params, "tool": tool})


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
        PostgresEvidenceSink(engine, FileContentStore(settings.evidence_dir))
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
        sink = PostgresEvidenceSink(engine, FileContentStore(settings.evidence_dir))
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
        sink = PostgresEvidenceSink(engine, FileContentStore(settings.evidence_dir))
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
