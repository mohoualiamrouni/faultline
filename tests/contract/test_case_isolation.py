"""No agent-side code reads the case (ADR 0010, owner's decision of 2026-10-17).

Everything an agent sees during an evaluation must also exist in production, and `case.yaml`
does not: it holds T0, the fault-free control window, the scenario, the case's alert and the
label. Two checks:
- static: no module of the agent side imports the case's types or loaders, reads a `case` or
  `trigger_alert` attribute, or names `case.yaml` outside a docstring;
- dynamic: every v1 tool answers on a snapshot directory without `case.yaml`, in the context the
  agent side builds from the snapshot's alert, with the digests it gives when the file is there.
"""

import ast
import json
import shutil
from pathlib import Path

import pytest
from pydantic import TypeAdapter
from typer.testing import CliRunner

from faultline.cli import app
from faultline.domain.calls import AnyToolCall, ToolCall
from faultline.domain.errors import SnapshotError
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.telemetry.snapshot.store import load_snapshot
from faultline.tools import parity
from faultline.tools.catalog import TELEMETRY_TOOLS
from faultline.tools.investigation import choose_alert, replay_now
from tests.fixtures import synthetic_snapshot as fixture
from tests.unit.tools.conftest import TOOL_CALLS

SRC = Path(__file__).resolve().parents[2] / "src" / "faultline"
# The agent side: what serves tools to an investigator. `mcp_servers` joins in M1 slice 8, the
# agents and the orchestrator in M3 and M4.
AGENT_SIDE = (
    SRC / "tools",
    SRC / "telemetry" / "replay",
    SRC / "telemetry" / "live",
    SRC / "telemetry" / "reference.py",
    SRC / "mcp_servers",
    SRC / "agents",
    SRC / "orchestrator",
)
CASE_NAMES = frozenset(
    {"SnapshotCase", "SnapshotWindows", "LoadedSnapshot", "load_snapshot", "CASE_FILE",
     "case_extents", "default_case", "trigger_alert"}
)  # fmt: skip
CASE_ATTRIBUTES = frozenset({"case", "trigger_alert"})
CALLS: TypeAdapter[AnyToolCall] = TypeAdapter(ToolCall)


def agent_side_modules() -> list[Path]:
    found: list[Path] = []
    for root in AGENT_SIDE:
        found += [root] if root.is_file() else sorted(root.rglob("*.py"))
    return found


def _docstrings(tree: ast.Module) -> set[int]:
    """The ids of the module, class and function docstring nodes."""
    kinds = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
    owners = [tree, *(node for node in ast.walk(tree) if isinstance(node, kinds))]
    return {
        id(owner.body[0].value)
        for owner in owners
        if owner.body
        and isinstance(owner.body[0], ast.Expr)
        and isinstance(owner.body[0].value, ast.Constant)
        and isinstance(owner.body[0].value.value, str)
    }


def case_readings(source: str) -> list[str]:
    """Every way a module could reach the case. Pure."""
    tree = ast.parse(source)
    docstrings = _docstrings(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found += [f"imports {alias.name}" for alias in node.names if alias.name in CASE_NAMES]
        elif isinstance(node, ast.Name) and node.id in CASE_NAMES:
            found.append(f"uses {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr in CASE_ATTRIBUTES:
            found.append(f"reads .{node.attr}")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "case.yaml" in node.value
            and id(node) not in docstrings
        ):
            found.append("names case.yaml")
    return found


def test_the_scan_sees_the_agent_side() -> None:
    names = {path.relative_to(SRC).as_posix() for path in agent_side_modules()}
    assert {"tools/registry.py", "tools/investigation.py", "telemetry/replay/backend.py",
            "telemetry/reference.py", "telemetry/live/backend.py"} <= names  # fmt: skip


@pytest.mark.parametrize(
    "source",
    [
        "from faultline.telemetry.snapshot.store import load_snapshot\n",
        "from faultline.telemetry.snapshot.format import SnapshotCase\n",
        "def f(snapshot):\n    return snapshot.case.windows.control\n",
        "def f(case):\n    return case.trigger_alert\n",
        "PATH = 'data/cases/x/case.yaml'\n",
    ],
)
def test_the_scan_finds_each_way_to_reach_the_case(source: str) -> None:
    assert case_readings(source)


def test_the_scan_ignores_docstrings() -> None:
    assert (
        case_readings(
            '"""Never reads `case.yaml`."""\n\ndef f():\n    """Nor here: case.yaml."""\n'
        )
        == []
    )


@pytest.mark.parametrize(
    "path", agent_side_modules(), ids=lambda path: path.relative_to(SRC).as_posix()
)
def test_no_agent_side_module_reads_the_case(path: Path) -> None:
    assert case_readings(path.read_text(encoding="utf-8")) == []


async def test_every_tool_answers_without_the_case_file(tmp_path: Path) -> None:
    copy = tmp_path / fixture.SNAPSHOT_ID
    shutil.copytree(fixture.SNAPSHOTS_DIR / fixture.SNAPSHOT_ID, copy)
    (copy / "case.yaml").unlink()
    with pytest.raises(SnapshotError):  # the evaluation side needs it,
        load_snapshot(tmp_path, fixture.SNAPSHOT_ID)
    without = ReplayBackend.open(tmp_path, fixture.SNAPSHOT_ID)  # the agent side does not
    with_case = ReplayBackend.open(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID)
    alert = choose_alert(without.snapshot.alerts, None)  # the snapshot's only alert to investigate
    calls = {name: CALLS.validate_python(payload) for name, payload in TOOL_CALLS.items()}
    results = await parity.compare(
        calls, with_case, without, alert_start=alert.starts_at, now=replay_now(without.snapshot)
    )
    assert {result.tool for result in results} == set(TELEMETRY_TOOLS)
    report = parity.report(results)
    assert all(result.left.outcome == "ok" and result.identical for result in results), report


def test_the_tools_command_answers_without_the_case_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`faultline tools call` lives next to the recording commands, which need the case: the
    scan cannot cover it, so it runs here on a snapshot without the file."""
    shutil.copytree(fixture.SNAPSHOTS_DIR / fixture.SNAPSHOT_ID, tmp_path / fixture.SNAPSHOT_ID)
    (tmp_path / fixture.SNAPSHOT_ID / "case.yaml").unlink()
    monkeypatch.setenv("FAULTLINE_CASES_DIR", str(tmp_path))
    params = json.dumps(
        {key: value for key, value in TOOL_CALLS["topology_graph"].items() if key != "tool"}
    )
    result = CliRunner().invoke(
        app,
        [
            "tools",
            "call",
            "topology.graph",
            "--snapshot",
            fixture.SNAPSHOT_ID,
            "--ledger",
            "memory",
            "--params",
            params,
        ],
    )
    assert result.exit_code == 0, result.output
    assert "topology.graph from 2026-09-27T11:30:00Z..2026-09-27T11:50:00Z" in result.output
