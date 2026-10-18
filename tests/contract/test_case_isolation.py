"""No case information reaches the agent side (ADR 0010, owner's decision of 2026-10-17).

Everything an agent sees during an evaluation must also exist in production, and `case.yaml`
does not: it holds T0, the fault-free control and incident windows, the decoys, the scenario,
the case's alert and the label. Nor does the recording time, minutes after T0. Proving that the
agent side does not need the file is not proving that nothing of it shows (evaluation review,
2026-10-17), so four checks:
- static, deny by default: no module of `src` outside the evaluation side's short list imports
  or uses the case's types and loaders, reads a case field (`getattr` included), or names
  `case.yaml` outside a docstring;
- no open: every v1 tool, and `faultline tools call`, answer with `case.yaml` present, and
  Python's audit hook sees no open of it;
- perturbation: snapshots with the same data and alert, but another T0, other case windows,
  decoys, scenario, label and recording time, give the agent side an equal view (a property over
  every case the recorder keeps), and byte-identical answers, refusals and clock;
- without the file: every tool, and `faultline tools call`, answer on a snapshot directory
  without `case.yaml`, as they do with it.
Limits, so that a pass is read for what it is (security review, 2026-10-17): the scan reads
names, so a path built from pieces ("case" + ".yaml") passes it; the audit hook sees Python's
opens only, not those of native code (pyarrow, DuckDB) or of a subprocess. The case id is the
snapshot id, which the agent side needs to open the snapshot: M2 makes it opaque (M1 plan,
notes for M2).
"""

import ast
import dataclasses
import functools
import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import TypeAdapter
from typer.testing import CliRunner

from faultline.cli import app
from faultline.domain.calls import AnyToolCall, ToolCall
from faultline.domain.contracts import CaseLabel, FaultCategory, GroundTruthCause
from faultline.domain.errors import SnapshotError
from faultline.security.redaction import REDACTION_VERSION
from faultline.telemetry.replay.backend import ReplayBackend
from faultline.telemetry.sampling import OK_TRACE_SAMPLE_PCT
from faultline.telemetry.snapshot.format import SnapshotCase
from faultline.telemetry.snapshot.store import (
    SnapshotContents,
    load_snapshot,
    load_snapshot_data,
    write_snapshot,
)
from faultline.tools import parity
from faultline.tools.catalog import TELEMETRY_TOOLS
from faultline.tools.investigation import choose_alert, replay_alerts, replay_now
from tests.fixtures import synthetic_snapshot as fixture
from tests.unit.tools.conftest import TOOL_CALLS, window

SRC = Path(__file__).resolve().parents[2] / "src" / "faultline"
# The evaluation side: the only modules that may touch the case. Every other module of `src`,
# present or future, is scanned. Three of them also serve the agent side, which the dynamic
# tests below cover instead: `faultline tools call` (cli.py, ledger/commands.py) and
# `load_snapshot_data`, the data-only loader next to `load_snapshot` (store.py).
EVALUATION_SIDE = frozenset(
    {
        "telemetry/snapshot/format.py",  # defines the case
        "telemetry/snapshot/store.py",  # writes and loads it
        "telemetry/snapshot/exporter.py",  # records it
        "ledger/commands.py",  # snapshot record and verify
        "cli.py",  # snapshot verify prints it
        "domain/__init__.py",  # re-exports CaseLabel, the label M2 writes
    }
)
EVALUATION_PACKAGES = ("evals/",)
CASE_NAMES = frozenset(
    {"SnapshotCase", "SnapshotWindows", "LoadedSnapshot", "TriggerAlert", "CaseLabel",
     "load_snapshot", "CASE_FILE", "MANIFEST_FILES", "case_extents", "default_case",
     "trigger_alert", "_read_snapshot_files", "_load_yaml"}
)  # fmt: skip
# Fields of the case. `files` and `recorded_at` are not here: the ledger has its own, and the
# agent side's `DataMeta` has neither.
CASE_ATTRIBUTES = CASE_NAMES | {"case", "t0", "decoy_times", "scenario", "label"}
CALLS: TypeAdapter[AnyToolCall] = TypeAdapter(ToolCall)
# Calls the agent side refuses, so that refusal texts are compared too: windows before the
# events' range and before the investigation's range, and one that ends in the future.
REFUSED_CALLS: dict[str, dict[str, Any]] = {
    "refused_early_logs": {"tool": "logs.search", "service": "payment", "text": "error",
                           "window": window(-90, -80), "limit": 5},
    "refused_early_series": {"tool": "metrics.compare", "service": "payment",
                             "metric": "error_ratio", "window": window(-180, -150),
                             "baseline": window(-240, -210)},
    "refused_future": {"tool": "traces.error_hotspots", "window": window(5, 30), "k": 5},
}  # fmt: skip


def scanned_modules() -> list[Path]:
    return [
        path
        for path in sorted(SRC.rglob("*.py"))
        if (name := path.relative_to(SRC).as_posix()) not in EVALUATION_SIDE
        and not name.startswith(EVALUATION_PACKAGES)
    ]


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


def _getattr_name(node: ast.Call) -> object:
    """The attribute a `getattr(x, "name")` call reads, or None."""
    if isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) > 1:
        name = node.args[1]
        return name.value if isinstance(name, ast.Constant) else None
    return None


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
        elif isinstance(node, ast.Call) and _getattr_name(node) in CASE_ATTRIBUTES:
            found.append(f"getattr {_getattr_name(node)}")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "case.yaml" in node.value
            and id(node) not in docstrings
        ):
            found.append("names case.yaml")
    return found


def test_the_scan_covers_the_agent_side() -> None:
    names = {path.relative_to(SRC).as_posix() for path in scanned_modules()}
    assert {"tools/registry.py", "tools/investigation.py", "tools/parity.py",
            "telemetry/replay/backend.py", "telemetry/reference.py", "telemetry/live/backend.py",
            "mcp_servers/telemetry.py", "llm/gateway.py"} <= names  # fmt: skip


@pytest.mark.parametrize(
    "source",
    [
        "from faultline.telemetry.snapshot.store import load_snapshot\n",
        "from faultline.telemetry.snapshot.format import SnapshotCase\n",
        "from faultline.domain import CaseLabel\n",
        "from faultline.telemetry.snapshot import store\nstore.load_snapshot(d, 'x')\n",
        "import faultline.telemetry.snapshot.format as f\nNAME = f.CASE_FILE\n",
        "from faultline.telemetry.snapshot.format import MANIFEST_FILES\n",
        "from faultline.telemetry.snapshot import store\nstore._read_snapshot_files(d, 'x', n)\n",
        "def f(snapshot):\n    return snapshot.case.windows.control\n",
        "def f(snapshot):\n    return getattr(snapshot, 'case')\n",
        "def f(case):\n    return case.trigger_alert\n",
        "def f(case):\n    return case.t0, case.decoy_times\n",
        "def f(case):\n    return case.scenario or case.label\n",
        "PATH = 'data/cases/x/case.yaml'\n",
    ],
)
def test_the_scan_finds_each_way_to_reach_the_case(source: str) -> None:
    assert case_readings(source)


def test_the_scan_ignores_docstrings() -> None:
    source = '"""Never reads `case.yaml`."""\n\ndef f():\n    """Nor here: case.yaml."""\n'
    assert case_readings(source) == []


@pytest.mark.parametrize(
    "path", scanned_modules(), ids=lambda path: path.relative_to(SRC).as_posix()
)
def test_no_module_outside_the_evaluation_side_reaches_the_case(path: Path) -> None:
    assert case_readings(path.read_text(encoding="utf-8")) == []


@dataclasses.dataclass
class _Watch:
    on: bool = False
    opened: list[str] = dataclasses.field(default_factory=list)


WATCH = _Watch()


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if WATCH.on and event == "open" and "case.yaml" in str(args[0]):
        WATCH.opened.append(str(args[0]))


# An audit hook cannot be removed; this one records only while a test watches, from any thread.
sys.addaudithook(_audit)


@functools.cache
def _contents() -> SnapshotContents:
    return fixture.contents()


def _write(cases_dir: Path, case: SnapshotCase, recorded_at: datetime) -> None:
    write_snapshot(
        cases_dir,
        dataclasses.replace(_contents(), case=case),
        recorded_at=recorded_at,
        redaction_version=REDACTION_VERSION,
        ok_trace_sample_pct=OK_TRACE_SAMPLE_PCT,
    )


def _calls() -> dict[str, AnyToolCall]:
    payloads = {**TOOL_CALLS, **REFUSED_CALLS}
    return {name: CALLS.validate_python(payload) for name, payload in payloads.items()}


async def _agent_answers(cases_dir: Path, other_dir: Path) -> list[parity.ParityResult]:
    """Every call on both snapshots, in the context the agent side builds from the alert."""
    left = ReplayBackend.open(cases_dir, fixture.SNAPSHOT_ID)
    right = ReplayBackend.open(other_dir, fixture.SNAPSHOT_ID)
    try:
        now = replay_now(left.snapshot)
        alert = choose_alert(replay_alerts(left.snapshot), None, now)
        assert replay_now(right.snapshot) == now
        assert choose_alert(replay_alerts(right.snapshot), None, now) == alert
        return await parity.compare(_calls(), left, right, alert_start=alert.starts_at, now=now)
    finally:
        left.close()
        right.close()


def _outcomes(results: list[parity.ParityResult]) -> dict[str, str]:
    return {result.name: result.left.outcome for result in results}


def _tools_command(cases_dir: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`faultline tools call` on one call, its output without the run's random ids."""
    monkeypatch.setenv("FAULTLINE_CASES_DIR", str(cases_dir))
    params = json.dumps(
        {key: value for key, value in TOOL_CALLS["topology_graph"].items() if key != "tool"}
    )
    result = CliRunner().invoke(
        app,
        ["tools", "call", "topology.graph", "--snapshot", fixture.SNAPSHOT_ID, "--ledger",
         "memory", "--params", params],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    return [line for line in result.output.splitlines() if not line.startswith("-- evidence")]


async def test_the_case_file_is_never_opened_while_the_tools_answer() -> None:
    WATCH.opened.clear()
    WATCH.on = True
    try:
        results = await _agent_answers(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOTS_DIR)
        assert WATCH.opened == []
        load_snapshot(fixture.SNAPSHOTS_DIR, fixture.SNAPSHOT_ID)  # the evaluation side does
        assert WATCH.opened, "the audit hook saw no open of case.yaml at all"
    finally:
        WATCH.on = False
    assert {result.tool for result in results} == set(TELEMETRY_TOOLS)


def _other_case(
    t0: datetime,
    incident_end: datetime,
    lead: timedelta,
    decoys: tuple[timedelta, ...],
    scenario: dict[str, str],
    labelled: bool,
) -> SnapshotCase:
    """The fixture's case with another T0, incident, decoys (after the control window's end),
    scenario and label; the alert, its series' window and the data stay. Validated, as the
    recorder would."""
    case = _contents().case
    label = CaseLabel(
        case_id=case.case_id, scenario_id="cart-failure", family="flags", split="dev",
        root_causes=[GroundTruthCause(service="cart", fault_category=FaultCategory.CODE_ERROR)],
        injected_at=t0, reverted_at=None, change_visibility="visible", decoy_change_ids=[],
        expected_propagation=["checkout", "frontend"], expected_runbook_ids=[], observable=True,
        observability_deltas={},
    )  # fmt: skip
    return SnapshotCase.model_validate(
        {
            **case.model_dump(),
            "t0": t0,
            "windows": {
                "history": case.windows.history,
                "control": {"start": t0 - timedelta(minutes=32), "end": t0 - timedelta(minutes=12)},
                "incident": {"start": t0 - lead, "end": incident_end},
            },
            "decoy_times": [t0 - timedelta(minutes=12) + after for after in decoys],
            "scenario": scenario,
            "label": label if labelled else None,
        }
    )


# Every case the recorder keeps for the fixture's alert A (12:02): T0 from 12 minutes before A to
# A, the fault on more than 5 minutes after A (`test_case_extents.py`), decoys after the control
# window, any scenario and label, and any recording time after the data settled.
A = fixture.ALERT_STARTS_AT
SCENARIO_TEXT = "abcxyzAZ019%-_."  # as the recorder's `--scenario key=value`
OTHER_CASES = st.builds(
    _other_case,
    t0=st.integers(min_value=0, max_value=720).map(lambda s: A - timedelta(seconds=s)),
    incident_end=st.integers(min_value=301, max_value=7200).map(lambda s: A + timedelta(seconds=s)),
    lead=st.integers(min_value=0, max_value=600).map(lambda s: timedelta(seconds=s)),
    decoys=st.lists(st.integers(min_value=0, max_value=1620), max_size=3).map(
        lambda offsets: tuple(timedelta(seconds=s) for s in offsets)
    ),
    scenario=st.dictionaries(st.text(SCENARIO_TEXT, min_size=1, max_size=5),
                             st.text(SCENARIO_TEXT, max_size=8), max_size=3),
    labelled=st.booleans(),
)  # fmt: skip
RECORDED_AT = st.integers(min_value=30, max_value=86_400).map(
    lambda s: fixture.REPLAY_NOW + timedelta(seconds=s)
)


@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(OTHER_CASES, RECORDED_AT)
def test_any_kept_case_on_the_same_data_and_alert_gives_the_agent_the_same_view(
    other: SnapshotCase, recorded_at: datetime
) -> None:
    """The agent side's whole view, data and the data part of the manifest, is equal; only the
    evaluation side's view differs."""
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        _write(root / "base", _contents().case, fixture.RECORDED_AT)
        _write(root / "other", other, recorded_at)
        base = load_snapshot(root / "base", fixture.SNAPSHOT_ID)
        perturbed = load_snapshot(root / "other", fixture.SNAPSHOT_ID)
        assert load_snapshot_data(root / "other", fixture.SNAPSHOT_ID) == base.data
    assert perturbed.data == base.data
    assert perturbed.case == other


def _two_cases(tmp_path: Path) -> tuple[Path, Path]:
    """The fixture, and the same data and alert with T0 12 minutes before the alert instead of
    2, another incident, a decoy, another scenario, a label and another recording time."""
    other = _other_case(
        A - timedelta(minutes=12), A + timedelta(minutes=41), timedelta(minutes=5),
        (timedelta(minutes=4),), {"flag": "cartFailure", "variant": "on"}, labelled=True,
    )  # fmt: skip
    _write(tmp_path / "first", _contents().case, fixture.RECORDED_AT)
    _write(tmp_path / "second", other, fixture.RECORDED_AT + timedelta(hours=3, seconds=23))
    first = load_snapshot(tmp_path / "first", fixture.SNAPSHOT_ID)
    second = load_snapshot(tmp_path / "second", fixture.SNAPSHOT_ID)
    assert (first.case.t0, first.meta.recorded_at) != (second.case.t0, second.meta.recorded_at)
    assert first.meta.files["case.yaml"] != second.meta.files["case.yaml"]
    return tmp_path / "first", tmp_path / "second"


async def test_another_case_on_the_same_data_and_alert_changes_no_answer(tmp_path: Path) -> None:
    """Every tool, the refusals and the clock, with `case.yaml` present and watched."""
    first, second = _two_cases(tmp_path)
    WATCH.opened.clear()
    WATCH.on = True
    try:
        results = await _agent_answers(first, second)
        assert WATCH.opened == []
    finally:
        WATCH.on = False
    assert all(result.identical for result in results), parity.report(results)
    outcomes = _outcomes(results)
    assert {name for name, outcome in outcomes.items() if outcome != "ok"} == set(REFUSED_CALLS)


def test_the_tools_command_never_opens_the_case_and_ignores_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`faultline tools call` lives next to the recording commands, which need the case: the
    scan cannot cover it, so it runs here with `case.yaml` present and watched, on two cases."""
    first, second = _two_cases(tmp_path)
    WATCH.opened.clear()
    WATCH.on = True
    try:
        commands = [_tools_command(first, monkeypatch), _tools_command(second, monkeypatch)]
        assert WATCH.opened == []
    finally:
        WATCH.on = False
    assert commands[0] == commands[1]
    assert commands[0][0].startswith("topology.graph from 2026-09-27T11:30:00Z..")


async def test_every_tool_answers_without_the_case_file(tmp_path: Path) -> None:
    copy = tmp_path / fixture.SNAPSHOT_ID
    shutil.copytree(fixture.SNAPSHOTS_DIR / fixture.SNAPSHOT_ID, copy)
    (copy / "case.yaml").unlink()
    with pytest.raises(SnapshotError):  # the evaluation side needs it,
        load_snapshot(tmp_path, fixture.SNAPSHOT_ID)
    results = await _agent_answers(fixture.SNAPSHOTS_DIR, tmp_path)  # the agent side does not
    assert {result.tool for result in results} == set(TELEMETRY_TOOLS)
    assert all(result.identical for result in results), parity.report(results)
    outcomes = _outcomes(results)
    assert {name for name, outcome in outcomes.items() if outcome != "ok"} == set(REFUSED_CALLS)


def test_the_tools_command_answers_without_the_case_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """And without the file, as with it."""
    shutil.copytree(fixture.SNAPSHOTS_DIR / fixture.SNAPSHOT_ID, tmp_path / fixture.SNAPSHOT_ID)
    (tmp_path / fixture.SNAPSHOT_ID / "case.yaml").unlink()
    without = _tools_command(tmp_path, monkeypatch)
    assert without == _tools_command(fixture.SNAPSHOTS_DIR, monkeypatch)
    assert without[0].startswith("topology.graph from 2026-09-27T11:30:00Z..2026-09-27T11:50:00Z")
