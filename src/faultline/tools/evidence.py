"""Evidence rows and the sink that stores them (SPEC 6.6). Postgres arrives in slice 5.

Every tool call writes one `Evidence` row whose `QuerySpec` replays to the same full result. The
full result is stored as canonical JSON (sorted keys, no whitespace, no NaN), and
`full_result_sha256` is the hash of those bytes, so replay compares bytes, not objects.
`call_key` identifies a query (the canonical `QuerySpec`), which is how a repeated call within an
investigation finds its earlier row (SPEC 6.4 rule 5).
"""

import hashlib
import json
from typing import Protocol

from pydantic import JsonValue
from ulid import ULID

from faultline.domain.contracts import Evidence, QuerySpec
from faultline.domain.errors import ToolError


def canonical_bytes(value: JsonValue) -> bytes:
    """The one serialization that is hashed and stored. Pure."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def call_key(spec: QuerySpec) -> str:
    """Hash of the canonical query: tool, typed parameters, window, backend, snapshot. Pure."""
    return sha256_hex(canonical_bytes(spec.model_dump(mode="json")))


def new_evidence_id() -> str:
    return f"ev_{str(ULID()).lower()}"


class EvidenceSink(Protocol):
    async def store_full_result(self, data: bytes) -> str:
        """Store the canonical bytes of a full result; return its reference."""
        ...

    async def append(self, evidence: Evidence, call_key: str) -> None: ...

    async def find(self, investigation_id: str, call_key: str) -> Evidence | None:
        """The row an identical earlier call wrote in this investigation, if any."""
        ...

    async def full_result(self, reference: str) -> bytes: ...


class InMemoryEvidenceSink:
    """Append-only, in process. For unit tests and the CLI until the ledger exists (slice 5)."""

    def __init__(self) -> None:
        self.rows: list[Evidence] = []
        self._by_key: dict[tuple[str, str], Evidence] = {}
        self._blobs: dict[str, bytes] = {}

    async def store_full_result(self, data: bytes) -> str:
        reference = f"mem:sha256:{sha256_hex(data)}"
        self._blobs[reference] = data
        return reference

    async def append(self, evidence: Evidence, call_key: str) -> None:
        if any(row.id == evidence.id for row in self.rows):
            raise ToolError("evidence ids are unique")
        self.rows.append(evidence)
        self._by_key.setdefault((evidence.investigation_id, call_key), evidence)

    async def find(self, investigation_id: str, call_key: str) -> Evidence | None:
        return self._by_key.get((investigation_id, call_key))

    async def full_result(self, reference: str) -> bytes:
        try:
            return self._blobs[reference]
        except KeyError as error:
            raise ToolError("unknown full result reference") from error
