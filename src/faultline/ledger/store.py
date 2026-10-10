"""Content-addressed store for full results (SPEC 6.6 `full_result_ref`).

A full result is stored once, under the sha256 of its canonical bytes, as
`<root>/<sha[:2]>/<sha>.json.gz`, and referenced as `cas:sha256:<sha>`. The reference is parsed
with a strict pattern before it becomes a path, so a reference cannot leave the root.

Every file operation is relative to directory descriptors opened with `O_NOFOLLOW`: the shard
directory (`<sha[:2]>`) cannot be swapped for a symbolic link that sends writes elsewhere, and a
blob must be a regular file (a FIFO is refused without blocking). Writes go to a temporary file
with a random name, created with `O_EXCL`, fsynced, renamed over the final name (atomic, so
concurrent writers of the same content all succeed and a reader never sees a partial file), and
the shard directory is fsynced so the rename survives a crash. Writing content that is already
stored and intact is a no-op; a corrupted copy is rewritten. Every read decompresses under a size
cap and checks the hash. The root and shard directories are private (0700), files 0600 (security
review of slice 5).

The store has a total size budget (`FAULTLINE_EVIDENCE_MAX_BYTES`, compressed bytes; security
review of slice 5, finding 11): live mode can write many distinct results. The first write of a
store object sums the blobs on disk, later writes add their own size. A write that would exceed
the budget raises `EvidenceStoreError`, so the tool call fails rather than leaving a result
without evidence or filling the disk; crossing `WARN_FRACTION` of the budget logs a warning.
Several processes writing at once can each overshoot by what they write before their next scan,
which a fresh store object per command keeps small.
"""

import contextlib
import gzip
import hashlib
import io
import os
import re
import secrets
import stat
from pathlib import Path
from typing import Final

from faultline.domain.errors import FaultlineError
from faultline.observability.logging import get_logger

MAX_RESULT_BYTES: Final = 64 * 1024 * 1024  # uncompressed; the largest full results are series
DEFAULT_MAX_TOTAL_BYTES: Final = 1024 * 1024 * 1024  # compressed, on disk
WARN_FRACTION: Final = 0.8
_SHARD: Final = re.compile(r"[0-9a-f]{2}")
_log = get_logger(__name__)
_REFERENCE: Final = re.compile(r"cas:sha256:(?P<sha>[0-9a-f]{64})")
_DIRECTORY_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class EvidenceStoreError(FaultlineError):
    """A full result is missing, corrupted, too large, or its reference is malformed."""


def reference_for(data: bytes) -> str:
    return f"cas:sha256:{hashlib.sha256(data).hexdigest()}"


class FileContentStore:
    def __init__(self, root: Path, max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES) -> None:
        self._root = root
        self._max_total = max_total_bytes
        self._used: int | None = None

    def used_bytes(self) -> int:
        """The size of the blobs on disk: regular files in the shard directories, symbolic links
        not followed. Temporary files of writes in progress count too."""
        total = 0
        try:
            shards = list(os.scandir(self._root))
        except FileNotFoundError:
            return 0
        for shard in shards:
            if not (_SHARD.fullmatch(shard.name) and shard.is_dir(follow_symlinks=False)):
                continue
            with os.scandir(shard.path) as entries:
                for entry in entries:
                    if entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
        return total

    def _reserve(self, size: int) -> None:
        if self._used is None:
            self._used = self.used_bytes()
        if self._used + size > self._max_total:
            _log.error("evidence_store_full", used=self._used, budget=self._max_total)
            raise EvidenceStoreError(
                f"the evidence store would exceed its budget of {self._max_total} bytes"
                " (FAULTLINE_EVIDENCE_MAX_BYTES)"
            )
        before = self._used
        self._used += size
        if before < WARN_FRACTION * self._max_total <= self._used:
            _log.warning("evidence_store_nearly_full", used=self._used, budget=self._max_total)

    def put(self, data: bytes) -> str:
        if len(data) > MAX_RESULT_BYTES:
            raise EvidenceStoreError(f"a full result is larger than {MAX_RESULT_BYTES} bytes")
        reference = reference_for(data)
        sha = _sha(reference)
        try:
            self.get(reference)
            return reference  # already stored and intact
        except EvidenceStoreError:
            pass  # absent or corrupted: (re)write it
        payload = gzip.compress(data, mtime=0)
        self._reserve(len(payload))
        self._root.mkdir(parents=True, exist_ok=True)
        self._root.chmod(0o700)
        root = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            shard = _open_shard(root, sha[:2], create=True)
            try:
                _write_atomically(shard, f"{sha}.json.gz", payload)
            finally:
                os.close(shard)
        finally:
            os.close(root)
        return reference

    def get(self, reference: str) -> bytes:
        sha = _sha(reference)
        try:
            root = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError as error:
            raise EvidenceStoreError(f"{reference} is not in the store") from error
        try:
            shard = _open_shard(root, sha[:2], create=False)
            try:
                compressed = _read_regular(shard, f"{sha}.json.gz", reference)
            finally:
                os.close(shard)
        finally:
            os.close(root)
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
                data = stream.read(MAX_RESULT_BYTES + 1)
        except (OSError, EOFError) as error:
            raise EvidenceStoreError(f"{reference} is corrupted") from error
        if len(data) > MAX_RESULT_BYTES:
            raise EvidenceStoreError(f"{reference} is larger than {MAX_RESULT_BYTES} bytes")
        if reference_for(data) != reference:
            raise EvidenceStoreError(f"{reference} does not match its content")
        return data


def _sha(reference: str) -> str:
    match = _REFERENCE.fullmatch(reference)
    if match is None:
        raise EvidenceStoreError("malformed full result reference")
    return match["sha"]


def _open_shard(root: int, name: str, *, create: bool) -> int:
    if create:
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=root)
    try:
        return os.open(name, _DIRECTORY_FLAGS, dir_fd=root)
    except FileNotFoundError as error:
        raise EvidenceStoreError(f"shard {name} is not in the store") from error
    except OSError as error:  # a symbolic link (O_NOFOLLOW) or not a directory
        raise EvidenceStoreError(f"shard {name} is not a plain directory") from error


def _read_regular(directory: int, name: str, reference: str) -> bytes:
    try:
        descriptor = os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory
        )
    except OSError as error:
        raise EvidenceStoreError(f"{reference} is not in the store") from error
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise EvidenceStoreError(f"{reference} is not a regular file")
        if info.st_size > MAX_RESULT_BYTES:
            raise EvidenceStoreError(f"{reference} is larger than {MAX_RESULT_BYTES} bytes")
        chunks = []
        while chunk := os.read(descriptor, 1 << 20):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _write_atomically(directory: int, name: str, payload: bytes) -> None:
    temporary = f".{name}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)
        raise
