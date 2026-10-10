"""The content store, the database URL, and the ledger CLI commands with the memory ledger."""

import gzip
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from faultline.cli import app
from faultline.domain.errors import ConfigError
from faultline.ledger.db import async_url
from faultline.ledger.store import EvidenceStoreError, FileContentStore, reference_for
from tests.fixtures import synthetic_snapshot as fixture

DATA = b'{"a":1}'


def test_put_get_round_trip_and_idempotence(tmp_path: Path) -> None:
    store = FileContentStore(tmp_path)
    reference = store.put(DATA)
    assert reference == reference_for(DATA)
    assert store.put(DATA) == reference
    assert store.get(reference) == DATA
    sha = reference.removeprefix("cas:sha256:")
    assert (tmp_path / sha[:2] / f"{sha}.json.gz").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "reference",
    ["cas:sha256:../../etc/passwd", "file:///etc/passwd", "cas:sha256:" + "A" * 64, "", "cas:x"],
)
def test_malformed_references_never_become_paths(tmp_path: Path, reference: str) -> None:
    with pytest.raises(EvidenceStoreError, match="malformed"):
        FileContentStore(tmp_path).get(reference)


def test_a_modified_file_is_refused(tmp_path: Path) -> None:
    store = FileContentStore(tmp_path)
    reference = store.put(DATA)
    sha = reference.removeprefix("cas:sha256:")
    (tmp_path / sha[:2] / f"{sha}.json.gz").write_bytes(gzip.compress(b'{"a":2}'))
    with pytest.raises(EvidenceStoreError, match="does not match"):
        store.get(reference)


def test_concurrent_writers_of_the_same_content_all_succeed(tmp_path: Path) -> None:
    store = FileContentStore(tmp_path)
    with ThreadPoolExecutor(8) as pool:
        references = set(pool.map(lambda _: store.put(DATA), range(64)))
    assert references == {reference_for(DATA)}
    assert not list(tmp_path.rglob("*.tmp"))


def test_a_corrupted_copy_is_rewritten(tmp_path: Path) -> None:
    store = FileContentStore(tmp_path)
    reference = store.put(DATA)
    sha = reference.removeprefix("cas:sha256:")
    (tmp_path / sha[:2] / f"{sha}.json.gz").write_bytes(b"garbage")
    assert store.put(DATA) == reference
    assert store.get(reference) == DATA


def test_a_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    store = FileContentStore(tmp_path)
    reference = store.put(DATA)
    sha = reference.removeprefix("cas:sha256:")
    path = tmp_path / sha[:2] / f"{sha}.json.gz"
    path.unlink()
    os.mkfifo(path)
    with pytest.raises(EvidenceStoreError, match="not a regular file"):
        store.get(reference)


def test_a_symlinked_shard_is_refused(tmp_path: Path) -> None:
    store = FileContentStore(tmp_path / "store")
    reference = store.put(DATA)
    sha = reference.removeprefix("cas:sha256:")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    shard = tmp_path / "store" / sha[:2]
    for child in shard.iterdir():
        child.unlink()
    shard.rmdir()
    shard.symlink_to(elsewhere)
    with pytest.raises(EvidenceStoreError, match="not a plain directory"):
        store.put(DATA)
    assert list(elsewhere.iterdir()) == []
    assert (tmp_path / "store").stat().st_mode & 0o777 == 0o700


def test_a_symlinked_file_is_refused(tmp_path: Path) -> None:
    store = FileContentStore(tmp_path / "store")
    reference = store.put(DATA)
    sha = reference.removeprefix("cas:sha256:")
    path = tmp_path / "store" / sha[:2] / f"{sha}.json.gz"
    copy = tmp_path / "copy.gz"
    copy.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(copy)
    with pytest.raises(EvidenceStoreError, match="not in the store"):
        store.get(reference)


def test_missing_and_oversized(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FileContentStore(tmp_path)
    with pytest.raises(EvidenceStoreError, match="not in the store"):
        store.get(reference_for(b"absent"))
    from faultline.ledger import store as module

    monkeypatch.setattr(module, "MAX_RESULT_BYTES", 3)
    with pytest.raises(EvidenceStoreError, match="larger"):
        store.put(DATA)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://u:p@h:5432/d", "postgresql+psycopg://u:p@h:5432/d"),
        ("postgres://u@h/d", "postgresql+psycopg://u@h/d"),
        ("postgresql+psycopg://h/d", "postgresql+psycopg://h/d"),
    ],
)
def test_async_url(url: str, expected: str) -> None:
    assert async_url(url) == expected


def test_async_url_refuses_other_databases() -> None:
    with pytest.raises(ConfigError, match="postgresql://"):
        async_url("sqlite:///x.db")


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here: the CLI reads only the variables below
    monkeypatch.setenv("FAULTLINE_CASES_DIR", str(fixture.SNAPSHOTS_DIR.resolve()))
    monkeypatch.setenv("FAULTLINE_EVIDENCE_DIR", str(tmp_path / "evidence"))


def test_tools_list(cli_env: None) -> None:
    result = CliRunner().invoke(app, ["tools", "list"])
    assert result.exit_code == 0
    assert len(result.output.split()) == 14
    assert "metrics.service_kpis" in result.output


def test_tools_call_with_the_memory_ledger(cli_env: None) -> None:
    params = {"service": "checkout", "depth": 1}
    result = CliRunner().invoke(app, ["tools", "call", "topology.neighbors", "--snapshot",
                                      fixture.SNAPSHOT_ID, "--params", json.dumps(params),
                                      "--ledger", "memory"])  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "topology.neighbors service=checkout depth=1" in result.output
    assert "-- evidence ev_" in result.output


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["topology.neighbors", "--params", "[1]"], "JSON object"),
        (["topology.neighbors", "--params", "{"], "JSONDecodeError"),
        (["topology.neighbors", "--params", '{"service": "a"}'], "depth: Field required"),
        (["promql", "--params", "{}"], "FAILED"),
        (["topology.graph", "--ledger", "sqlite"], "postgres or memory"),
        (["topology.graph", "--params", "[" * 100_000], "larger than"),
        (["topology.graph", "--params", "[" * 50_000 + "]" * 50_000], "FAILED"),
    ],
)
def test_tools_call_errors_do_not_echo_values(cli_env: None, args: list[str], message: str) -> None:
    result = CliRunner().invoke(app, ["tools", "call", *args, "--snapshot", fixture.SNAPSHOT_ID])
    assert result.exit_code == 1
    assert message in result.output


def test_a_write_past_the_budget_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    """Security review of slice 5, finding 11: the evidence directory has a total budget."""
    first, second = os.urandom(4000), os.urandom(4000)  # incompressible
    store = FileContentStore(tmp_path / "evidence", max_total_bytes=6000)
    store.put(first)
    with pytest.raises(EvidenceStoreError, match="budget"):
        store.put(second)
    with pytest.raises(EvidenceStoreError):
        store.get(reference_for(second))
    assert store.put(first) == reference_for(first)  # stored content costs nothing again


def test_the_budget_counts_what_is_already_on_disk(tmp_path: Path) -> None:
    root = tmp_path / "evidence"
    FileContentStore(root).put(os.urandom(4000))
    (root / "not-a-shard").mkdir()
    (root / "not-a-shard" / "big").write_bytes(b"x" * 10_000)
    fresh = FileContentStore(root, max_total_bytes=6000)
    assert 4000 < fresh.used_bytes() < 5000
    with pytest.raises(EvidenceStoreError, match="budget"):
        fresh.put(os.urandom(4000))


def test_a_symlink_in_a_shard_is_not_counted(tmp_path: Path) -> None:
    root = tmp_path / "evidence"
    store = FileContentStore(root)
    reference = store.put(b"{}")
    outside = tmp_path / "outside"
    outside.write_bytes(b"x" * 10_000)
    shard = root / reference.removeprefix("cas:sha256:")[:2]
    (shard / "link").symlink_to(outside)
    assert store.used_bytes() < 100
