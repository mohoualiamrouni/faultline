"""Scrub the attributes that identify the recording machine from recorded telemetry.

OTLP resource attributes name the host the demo runs on: its host name, kernel build, CPU model,
Docker container ids, process command lines and owners. None of it is evidence of a fault in the
demo, and committed recordings would publish it (security review of the slice 6 demo session,
finding 1). Recordings are scrubbed before they are written; this is not part of redaction, whose
versions are frozen and measured on free text.

Pure functions. Values keep their key so a parser still finds the attribute; a container id
becomes a short hash of itself, so spans of the same container still group together.
"""

import hashlib
import re
from collections.abc import Mapping
from typing import Any, Final

PLACEHOLDER: Final = "[HOST]"
# Exact keys, in their OTLP spelling; Prometheus label spellings (`host_name`) are derived.
SCRUBBED_KEYS: Final = frozenset(
    {
        "host.name",
        "host.id",
        "host.ip",
        "host.mac",
        "host.image.id",
        "os.description",
        "os.version",
        "os.build_id",
        "process.command",
        "process.command_line",
        "process.command_args",
        "process.executable.path",
        "process.owner",
        "net.host.name",
    }
)
SCRUBBED_PREFIXES: Final = ("host.cpu.",)
HASHED_KEYS: Final = frozenset({"container.id"})
_LABEL_SPELLING: Final = {key.replace(".", "_"): key for key in SCRUBBED_KEYS | HASHED_KEYS}


def _canonical(key: str) -> str:
    return _LABEL_SPELLING.get(key, key)


def is_scrubbed(key: str) -> bool:
    key = _canonical(key)
    return key in SCRUBBED_KEYS or key.startswith(SCRUBBED_PREFIXES) or key in HASHED_KEYS


_HASHED: Final = re.compile(r"container-[0-9a-f]{12}")


def container_hash(value: str) -> str:
    """A short hash of the id; an id already hashed is kept, so scrubbing is idempotent."""
    if value == PLACEHOLDER or _HASHED.fullmatch(value):
        return value
    return "container-" + hashlib.sha256(value.encode()).hexdigest()[:12]


def _replacement(key: str, value: Any) -> Any:
    if _canonical(key) in HASHED_KEYS and isinstance(value, str):
        return container_hash(value)
    return PLACEHOLDER


def scrub_host_attributes(value: Any) -> Any:
    """A copy of `value` with every host-identifying attribute replaced.

    Handles OTLP attributes (`{"key": k, "value": {"stringValue": v}}`, any value type becomes a
    string placeholder), flattened maps (`{"host.name": v}`, OpenSearch `resource`) and
    Prometheus label sets (`{"host_name": v}`).
    """
    if isinstance(value, Mapping):
        key = value.get("key")
        inner = value.get("value")
        if isinstance(key, str) and isinstance(inner, Mapping) and is_scrubbed(key):
            original = inner.get("stringValue")
            return {**value, "value": {"stringValue": _replacement(key, original)}}
        return {
            k: _replacement(k, v)
            if isinstance(k, str) and is_scrubbed(k) and not isinstance(v, Mapping | list)
            else scrub_host_attributes(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [scrub_host_attributes(item) for item in value]
    return value
