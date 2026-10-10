"""Flag definitions from flagd v0.16.0's sync service (checked against the `flagd/v0.16.0` source
and flagd-schemas `9f823b5` on 2026-10-10, M1 plan slice 6a; ADR 0009).

Why this API: the evaluation service only returns values evaluated for a context, so a change
in `targeting` is invisible to `ResolveAll` with an empty context (the demo's flag UI turns
`productCatalogFailure` on by editing `targeting.if[1]`, `src/flagd-ui/lib/flagd_ui/storage.ex`
l. 87-95). `flagd.sync.v1.FlagSyncService/FetchAllFlags` returns the definitions.

- Native gRPC only (grpc-go, plaintext HTTP/2, no Connect, no reflection), on the sync port 8015,
  enabled by default with `flagd start` (`flagd/cmd/start.go` l. 55). The demo overlay publishes
  it on 127.0.0.1 only.
- The server starts serving after every source's first sync or after 5 s
  (`flag-sync/sync_service.go` l. 130-138), so an answer can still be empty right after a
  restart: the watcher never treats an empty set as a state.
- Request `FetchAllFlagsRequest {provider_id = 1; selector = 2}`: both empty, so the encoded
  message is empty. Response `FetchAllFlagsResponse {string flag_configuration = 1}`: a JSON
  document `{"flags": {key: {"state", "defaultVariant", "variants", "targeting"?, "source",
  "metadata"?}}}` (`flag-sync/handler.go` l. 115-121, `core/pkg/model/flag.go` l. 10-20).
  Both messages are encoded and decoded here by hand (a few lines of protobuf wire format), so
  there is no generated code and no protobuf schema to vendor.

Everything flagd sends is untrusted: the message size, the number of flags and the size of each
definition are capped, and a malformed answer raises `BackendUnavailable` with a fixed message.
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Final

import grpc
from grpc import aio
from pydantic import JsonValue

from faultline.domain.errors import BackendUnavailable

BACKEND: Final = "flagd-sync"
METHOD: Final = "/flagd.sync.v1.FlagSyncService/FetchAllFlags"
MAX_MESSAGE_BYTES: Final = 4 * 1024 * 1024
MAX_FLAGS: Final = 1000
MAX_KEY_LENGTH: Final = 200
TIMEOUT_SECONDS: Final = 10.0
_WIRE_VARINT, _WIRE_I64, _WIRE_LEN, _WIRE_I32 = 0, 1, 2, 5


@dataclass(frozen=True)
class FlagDefinition:
    """What decides a flag's behaviour, in canonical JSON (sorted keys, compact). `source` and
    `metadata` are left out: they do not change what a service gets."""

    state: str
    default_variant: str
    variants: str
    targeting: str | None

    @property
    def sha256(self) -> str:
        text = json.dumps(
            [self.state, self.default_variant, self.variants, self.targeting], separators=(",", ":")
        )
        return hashlib.sha256(text.encode()).hexdigest()


Definitions = dict[str, FlagDefinition]


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if pos >= len(data) or shift > 63:
            raise ValueError("truncated varint")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def decode_fetch_all(data: bytes) -> str:
    """`flag_configuration` (field 1) of a `FetchAllFlagsResponse`; other fields are skipped, as
    protobuf requires of unknown fields. Pure; malformed input raises `BackendUnavailable`."""
    configuration = ""
    pos = 0
    try:
        while pos < len(data):
            tag, pos = _varint(data, pos)
            number, wire = tag >> 3, tag & 0x7
            if wire == _WIRE_VARINT:
                _, pos = _varint(data, pos)
            elif wire == _WIRE_I64:
                pos += 8
            elif wire == _WIRE_I32:
                pos += 4
            elif wire == _WIRE_LEN:
                length, pos = _varint(data, pos)
                if pos + length > len(data):
                    raise ValueError("truncated field")
                if number == 1:
                    configuration = data[pos : pos + length].decode("utf-8")
                pos += length
            else:
                raise ValueError("unsupported wire type")
            if pos > len(data):
                raise ValueError("truncated field")
    except (ValueError, UnicodeDecodeError) as error:
        raise BackendUnavailable(f"{BACKEND} answer is not a FetchAllFlagsResponse") from error
    return configuration


def _canonical(value: JsonValue) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def parse_definitions(configuration: str) -> Definitions:
    """Flag key -> definition, from the `flag_configuration` JSON. Pure."""
    try:
        document: JsonValue = json.loads(configuration)
    except (ValueError, RecursionError) as error:
        raise BackendUnavailable(f"{BACKEND} flag configuration is not JSON") from error
    flags = document.get("flags") if isinstance(document, dict) else None
    if not isinstance(flags, dict) or len(flags) > MAX_FLAGS:
        raise BackendUnavailable(f"{BACKEND} flag configuration is malformed or too long")
    definitions: Definitions = {}
    for key, flag in flags.items():
        if not 0 < len(key) <= MAX_KEY_LENGTH or not isinstance(flag, dict):
            raise BackendUnavailable(f"{BACKEND} flag configuration has a malformed flag")
        state, default, variants = (
            flag.get("state"),
            flag.get("defaultVariant"),
            flag.get("variants"),
        )
        if not isinstance(state, str) or not isinstance(default, str):
            raise BackendUnavailable(f"{BACKEND} flag configuration has a malformed flag")
        if not isinstance(variants, dict):
            raise BackendUnavailable(f"{BACKEND} flag configuration has a malformed flag")
        targeting = flag.get("targeting")
        definitions[key] = FlagDefinition(
            state=state,
            default_variant=default,
            variants=_canonical(variants),
            targeting=None if targeting in (None, {}) else _canonical(targeting),
        )
    return definitions


class FlagdSyncClient:
    """`FetchAllFlags` over a plaintext gRPC channel, one call at a time, with a deadline."""

    def __init__(self, address: str, channel: aio.Channel | None = None) -> None:
        self._channel = channel or aio.insecure_channel(
            address,
            options=[
                ("grpc.max_receive_message_length", MAX_MESSAGE_BYTES),
                ("grpc.enable_http_proxy", 0),  # a proxy variable must not reroute the read
            ],
        )
        self._fetch: aio.UnaryUnaryMultiCallable[None, str] = self._channel.unary_unary(
            METHOD,
            request_serializer=lambda _: b"",
            response_deserializer=decode_fetch_all,
        )

    async def fetch_all(self) -> Definitions:
        try:
            configuration = await self._fetch(None, timeout=TIMEOUT_SECONDS)
        except grpc.aio.AioRpcError as error:
            raise BackendUnavailable(f"{BACKEND} answered {error.code().name}") from error
        if not isinstance(configuration, str):
            raise BackendUnavailable(f"{BACKEND} answer is not a FetchAllFlagsResponse")
        return parse_definitions(configuration)

    async def close(self) -> None:
        await self._channel.close()
