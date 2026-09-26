import os
import re
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from faultline.cli import app
from faultline.domain.errors import FrozenManifestMismatch
from faultline.evals import manifest
from faultline.evals.manifest import (
    FROZEN_DIR,
    MANIFEST_NAME,
    REPO_ROOT,
    compute_manifest,
    diff_manifest,
    parse_manifest,
    render_manifest,
    verify_frozen,
)

FILES = {"labels/case-001.json": b'{"root_cause": "cart"}\n', "splits.yaml": b"test: [1]\n"}

names = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=12)
relative_paths = st.lists(names, min_size=1, max_size=3).map(
    lambda parts: "/".join(parts) + ".json"
)
# Directories have no suffix and files end in ".json", so a file never collides with a directory.
file_sets = st.dictionaries(relative_paths, st.binary(max_size=256), min_size=1, max_size=6)


def write_frozen(root: Path, files: dict[str, bytes]) -> None:
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (root / MANIFEST_NAME).write_text(render_manifest(compute_manifest(root)), encoding="utf-8")


def test_absent_directory_is_a_noop(tmp_path: Path) -> None:
    assert verify_frozen(tmp_path / "frozen") is None


def test_matching_manifest_passes(tmp_path: Path) -> None:
    write_frozen(tmp_path, FILES)
    assert verify_frozen(tmp_path) == len(FILES)


def test_manifest_is_sha256sum_format(tmp_path: Path) -> None:
    write_frozen(tmp_path, {"a.json": b"abc"})
    digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert (tmp_path / MANIFEST_NAME).read_text() == f"{digest}  a.json\n"


def test_missing_manifest_fails(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_bytes(b"{}")
    with pytest.raises(FrozenManifestMismatch, match="missing"):
        verify_frozen(tmp_path)


def test_missing_file_fails(tmp_path: Path) -> None:
    write_frozen(tmp_path, FILES)
    (tmp_path / "splits.yaml").unlink()
    with pytest.raises(FrozenManifestMismatch, match=re.escape("missing: splits.yaml")):
        verify_frozen(tmp_path)


def test_unlisted_file_fails(tmp_path: Path) -> None:
    write_frozen(tmp_path, FILES)
    (tmp_path / "labels" / "extra.json").write_bytes(b"{}")
    with pytest.raises(FrozenManifestMismatch, match=re.escape("unlisted: labels/extra.json")):
        verify_frozen(tmp_path)


def test_symlink_fails(tmp_path: Path) -> None:
    write_frozen(tmp_path, FILES)
    (tmp_path / "link.json").symlink_to(tmp_path / "splits.yaml")
    with pytest.raises(FrozenManifestMismatch, match="symlink"):
        verify_frozen(tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "not a manifest\n",
        f"{'a' * 64} one-space-only.json\n",
        f"{'A' * 64}  uppercase-digest.json\n",
        f"{'a' * 64}  dup.json\n{'b' * 64}  dup.json\n",
    ],
)
def test_malformed_manifest_fails(text: str) -> None:
    with pytest.raises(FrozenManifestMismatch):
        parse_manifest(text)


# No Hypothesis deadline on the two tests that write files. The deadline measures speed, not the
# manifest: in 5,000 examples measured on 2026-09-25 (WSL 2, ARM64) the median was 2 ms, the 99th
# percentile 8 ms and the maximum 30 ms, and none of the slowest examples stayed slow when replayed.
# The rare failures were DeadlineExceeded (over 200 ms) from machine stalls, never a wrong verdict.
# The generated domain and the number of examples are unchanged.
@settings(deadline=None)
@given(files=file_sets, data=st.data())
def test_any_changed_byte_fails(files: dict[str, bytes], data: st.DataObject) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write_frozen(root, files)
        target = data.draw(st.sampled_from(sorted(files)))
        original = files[target]
        if original:
            index = data.draw(st.integers(0, len(original) - 1))
            flipped = original[index] ^ data.draw(st.integers(1, 255))
            tampered = original[:index] + bytes([flipped]) + original[index + 1 :]
        else:
            tampered = b"\x00"
        (root / target).write_bytes(tampered)
        with pytest.raises(FrozenManifestMismatch, match=re.escape(f"changed: {target}")):
            verify_frozen(root)


@settings(deadline=None)  # see the comment above test_any_changed_byte_fails
@given(files=file_sets)
def test_render_parse_roundtrip(files: dict[str, bytes]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write_frozen(root, files)
        entries = compute_manifest(root)
        assert parse_manifest(render_manifest(entries)) == entries
        assert diff_manifest(entries, entries).ok


def test_cli_reports_absent_directory(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["verify-frozen", "--root", str(tmp_path / "frozen")])
    assert result.exit_code == 0
    assert "no frozen split yet (M2)" in result.output


def test_cli_fails_on_mismatch(tmp_path: Path) -> None:
    write_frozen(tmp_path, FILES)
    (tmp_path / "splits.yaml").write_bytes(b"test: [2]\n")
    result = CliRunner().invoke(app, ["verify-frozen", "--root", str(tmp_path)])
    assert result.exit_code == 1
    assert "changed: splits.yaml" in result.output


def test_default_root_does_not_depend_on_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert FROZEN_DIR.is_absolute()
    assert FROZEN_DIR.parts[-3:] == ("evals", "datasets", "frozen")
    assert (REPO_ROOT / "pyproject.toml").is_file()


def test_empty_manifest_fails(tmp_path: Path) -> None:
    (tmp_path / MANIFEST_NAME).write_text("", encoding="utf-8")
    with pytest.raises(FrozenManifestMismatch, match="lists no files"):
        verify_frozen(tmp_path)


def test_unlisted_hidden_file_fails(tmp_path: Path) -> None:
    write_frozen(tmp_path, FILES)
    (tmp_path / ".hidden.json").write_bytes(b"{}")
    with pytest.raises(FrozenManifestMismatch, match=re.escape("unlisted: .hidden.json")):
        verify_frozen(tmp_path)


def test_symlinked_manifest_fails(tmp_path: Path) -> None:
    root = tmp_path / "frozen"
    write_frozen(root, FILES)
    moved = tmp_path / "elsewhere.sha256"
    (root / MANIFEST_NAME).rename(moved)
    (root / MANIFEST_NAME).symlink_to(moved)
    with pytest.raises(FrozenManifestMismatch, match="missing"):
        verify_frozen(root)


def test_symlinked_root_fails(tmp_path: Path) -> None:
    real = tmp_path / "real"
    write_frozen(real, FILES)
    (tmp_path / "frozen").symlink_to(real, target_is_directory=True)
    with pytest.raises(FrozenManifestMismatch, match="is a symlink"):
        verify_frozen(tmp_path / "frozen")


def test_special_file_fails(tmp_path: Path) -> None:
    write_frozen(tmp_path, FILES)
    os.mkfifo(tmp_path / "pipe")
    with pytest.raises(FrozenManifestMismatch, match="not a regular file"):
        verify_frozen(tmp_path)


def test_default_root_outside_source_checkout_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A non-editable install puts the module under site-packages, where no frozen data can exist.
    monkeypatch.setattr(manifest, "REPO_ROOT", tmp_path / "site-packages")
    monkeypatch.setattr(manifest, "FROZEN_DIR", tmp_path / "site-packages" / "evals")
    with pytest.raises(FrozenManifestMismatch, match="not a source checkout"):
        verify_frozen()


def test_default_root_in_source_checkout_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    frozen = tmp_path / "evals" / "datasets" / "frozen"
    write_frozen(frozen, FILES)
    monkeypatch.setattr(manifest, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(manifest, "FROZEN_DIR", frozen)
    assert verify_frozen() == len(FILES)
