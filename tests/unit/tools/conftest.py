"""Shared fixtures for tool tests: the synthetic snapshot, a context, one call per tool."""

import dataclasses
import hashlib
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from pydantic import TypeAdapter

from faultline.domain.calls import AnyToolCall, ToolCall
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.tools.catalog import default_registry
from faultline.tools.evidence import EvidenceSink, InMemoryEvidenceSink
from faultline.tools.investigation import alert_context
from faultline.tools.registry import ToolContext, ToolRegistry
from tests.fixtures import synthetic_snapshot as fixture

T0 = fixture.T0
MIN = timedelta(minutes=1)
CALLS: TypeAdapter[AnyToolCall] = TypeAdapter(ToolCall)


def window(start: float, end: float) -> dict[str, str]:
    return {"start": (T0 + start * MIN).isoformat(), "end": (T0 + end * MIN).isoformat()}


# The first failed trace of the fixture: traces start every 10 s from the events' start,
# T0 - 45 min (47 minutes before the alert at T0 + 2 min), and every even-numbered trace after T0
# fails (tests/fixtures/synthetic_snapshot.py).
FAILED_TRACE_ID = hashlib.sha256(b"trace-270").hexdigest()[:32]

# One call per tool, named for its golden digest file. Windows end at T0 + 7 min, "now" on the
# fixture's replay (5 minutes after its alert).
TOOL_CALLS: dict[str, dict[str, Any]] = {
    "metrics_service_kpis": {"tool": "metrics.service_kpis", "service": "checkout",
                             "window": window(-2, 7)},
    "metrics_compare": {"tool": "metrics.compare", "service": "payment", "metric": "error_ratio",
                        "window": window(0, 7), "baseline": window(-32, -12)},
    "metrics_top_anomalies": {"tool": "metrics.top_anomalies", "window": window(-2, 7), "k": 5},
    "changes_recent": {"tool": "changes.recent", "window": window(-30, 7), "service": None},
    "topology_graph": {"tool": "topology.graph"},
    "topology_neighbors": {"tool": "topology.neighbors", "service": "checkout", "depth": 2},
    "topology_blast_radius": {"tool": "topology.blast_radius", "service": "payment", "depth": 3},
    "status_upstream": {"tool": "status.upstream", "provider": "stripe"},
    "logs_templates": {"tool": "logs.templates", "service": "payment", "window": window(-32, 7),
                       "min_level": "info", "k": 5},
    "logs_new_templates": {"tool": "logs.new_templates", "window": window(0, 7),
                           "baseline": window(-32, -12), "k": 5},
    "logs_search": {"tool": "logs.search", "service": "payment", "text": "processor",
                    "window": window(0, 7), "limit": 3},
    "traces_error_hotspots": {"tool": "traces.error_hotspots", "window": window(0, 7), "k": 5},
    "traces_latency_breakdown": {"tool": "traces.latency_breakdown", "service": "frontend",
                                 "operation": "GET /api/checkout", "window": window(0, 7),
                                 "baseline": window(-32, -12)},
    "traces_get": {"tool": "traces.get", "trace_id": FAILED_TRACE_ID},
}  # fmt: skip


def call(payload: dict[str, Any]) -> AnyToolCall:
    return CALLS.validate_python(payload)


@pytest.fixture
def backend() -> Iterator[ReplayBackend]:
    opened = ReplayBackend.open(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID)
    yield opened
    opened.close()


@pytest.fixture
def sink() -> InMemoryEvidenceSink:
    return InMemoryEvidenceSink()


@pytest.fixture
def registry() -> ToolRegistry:
    return default_registry()


def make_context(backend: Any, sink: EvidenceSink, **overrides: Any) -> ToolContext:
    """The context the agent side builds for the fixture's alert (ADR 0010), with overrides."""
    context = alert_context(
        fixture.ALERT_STARTS_AT,
        fixture.REPLAY_NOW,  # the end of the recorded data, 5 minutes after the alert
        investigation_id="inv-1",
        agent="cli",
        backend=backend,
        sink=sink,
    )
    return dataclasses.replace(context, **overrides)


@pytest.fixture
def context(backend: ReplayBackend, sink: InMemoryEvidenceSink) -> ToolContext:
    return make_context(backend, sink)
