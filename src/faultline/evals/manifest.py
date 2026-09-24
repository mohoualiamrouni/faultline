"""Checksum manifest for the frozen evaluation data (EVALS.md section 2).

`evals/datasets/frozen/MANIFEST.sha256` lists every file under the frozen directory in `sha256sum`
format (`<hex digest>  <posix relative path>`, sorted by path), so running
`sha256sum -c MANIFEST.sha256` inside that directory checks the same thing. Verification fails on a
changed byte, a missing file, an unlisted file, a symlink, or a malformed manifest line. The
functions here only read; nothing in this module writes under the frozen directory.
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from faultline.domain.errors import FrozenManifestMismatch

# The frozen data lives in the repository, not in the package: resolve it from this file's place in
# the source checkout (src/faultline/evals/), never from the working directory, so the check cannot
# miss the data by being run from another directory.
REPO_ROOT = Path(__file__).resolve().parents[3]
FROZEN_DIR = REPO_ROOT / "evals" / "datasets" / "frozen"
MANIFEST_NAME = "MANIFEST.sha256"

_LINE = re.compile(r"^(?P<digest>[0-9a-f]{64})  (?P<path>[^\n\r]+)$")
_CHUNK = 1 << 20


@dataclass(frozen=True)
class ManifestDiff:
    """Differences between a manifest and the files on disk. Empty means they match."""

    changed: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    unlisted: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not (self.changed or self.missing or self.unlisted)

    def describe(self) -> str:
        parts = [
            f"{label}: {', '.join(paths)}"
            for label, paths in (
                ("changed", self.changed),
                ("missing", self.missing),
                ("unlisted", self.unlisted),
            )
            if paths
        ]
        return "; ".join(parts)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def compute_manifest(root: Path) -> dict[str, str]:
    """Map each file under `root` (except the manifest itself) to its SHA-256 hex digest.

    Raises `FrozenManifestMismatch` on a symlink: the frozen data must be plain files inside `root`.
    """
    entries: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise FrozenManifestMismatch(f"symlink not allowed in frozen data: {path}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise FrozenManifestMismatch(f"not a regular file: {path}")
        relative = path.relative_to(root).as_posix()
        if relative == MANIFEST_NAME:
            continue
        entries[relative] = sha256_file(path)
    return entries


def render_manifest(entries: dict[str, str]) -> str:
    """Render entries in `sha256sum` format, sorted by path, with a trailing newline."""
    for relative in entries:
        if "\n" in relative or "\r" in relative:
            raise FrozenManifestMismatch(f"path contains a line break: {relative!r}")
    return "".join(f"{entries[relative]}  {relative}\n" for relative in sorted(entries))


def parse_manifest(text: str) -> dict[str, str]:
    """Parse `sha256sum` format. Raise `FrozenManifestMismatch` on a malformed or repeated line."""
    entries: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        match = _LINE.match(line)
        if match is None:
            raise FrozenManifestMismatch(f"{MANIFEST_NAME} line {number} is malformed: {line!r}")
        relative = match["path"]
        if relative in entries:
            raise FrozenManifestMismatch(f"{MANIFEST_NAME} lists {relative} twice")
        entries[relative] = match["digest"]
    return entries


def diff_manifest(expected: dict[str, str], actual: dict[str, str]) -> ManifestDiff:
    """Pure comparison of a manifest (`expected`) with digests computed from disk (`actual`)."""
    return ManifestDiff(
        changed=tuple(
            sorted(p for p in expected.keys() & actual.keys() if expected[p] != actual[p])
        ),
        missing=tuple(sorted(expected.keys() - actual.keys())),
        unlisted=tuple(sorted(actual.keys() - expected.keys())),
    )


def verify_frozen(root: Path | None = None) -> int | None:
    """Check `root` (default `FROZEN_DIR`) against its manifest; return the number of files checked.

    Returns None when `root` does not exist (no frozen split yet). Raises `FrozenManifestMismatch`
    when the default root is used outside a source checkout (the no-op would then be meaningless),
    when `root` is a symlink, or when the manifest is absent, empty, malformed, or does not match
    the files.
    """
    if root is None:
        if not (REPO_ROOT / "pyproject.toml").is_file():
            raise FrozenManifestMismatch(
                f"{REPO_ROOT} is not a source checkout; pass the frozen directory explicitly"
            )
        root = FROZEN_DIR
    if root.is_symlink():
        raise FrozenManifestMismatch(f"{root} is a symlink")
    if not root.exists():
        return None
    manifest_path = root / MANIFEST_NAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise FrozenManifestMismatch(f"{manifest_path} is missing")
    expected = parse_manifest(manifest_path.read_text(encoding="utf-8"))
    if not expected:
        raise FrozenManifestMismatch(f"{manifest_path} lists no files")
    diff = diff_manifest(expected, compute_manifest(root))
    if not diff.ok:
        raise FrozenManifestMismatch(f"{root} does not match {MANIFEST_NAME}: {diff.describe()}")
    return len(expected)
