"""flagd sync client: hand-decoded `FetchAllFlagsResponse`, definitions, and one round trip over
an in-process gRPC server on the loopback interface."""

import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import grpc
import pytest
from grpc import aio
from hypothesis import given
from hypothesis import strategies as st

from faultline.domain.errors import BackendUnavailable
from faultline.telemetry.live.flagd_sync import (
    METHOD,
    FlagdSyncClient,
    decode_fetch_all,
    parse_definitions,
)

# `productCatalogFailure` as the demo 3.1.0 ships it (`src/flagd/demo.flagd.json` l. 159-181),
# and as the flag UI writes it when turned on: it sets `targeting.if[1]` (`storage.ex` l. 87-95).
OFF: dict[str, Any] = {
    "defaultVariant": "off",
    "state": "ENABLED",
    "targeting": {"if": [{"==": [{"var": "product_id"}, "OLJCESPC7Z"]}, "off", "off"]},
    "variants": {"off": False, "on": True},
    "source": "file:./etc/flagd/demo.flagd.json",
}
ON: dict[str, Any] = OFF | {
    "targeting": {"if": [{"==": [{"var": "product_id"}, "OLJCESPC7Z"]}, "on", "off"]}
}


def configuration(**flags: dict[str, Any]) -> str:
    return json.dumps({"flags": flags})


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def encode(text: str, *, unknown: bytes = b"") -> bytes:
    payload = text.encode()
    return unknown + b"\x0a" + _varint(len(payload)) + payload


def test_decode_reads_field_one() -> None:
    assert decode_fetch_all(encode('{"flags":{}}')) == '{"flags":{}}'
    assert decode_fetch_all(b"") == ""


def test_decode_skips_unknown_fields() -> None:
    unknown = b"\x10\x96\x01" + b"\x1a\x02hi" + b"\x21" + b"\x00" * 8 + b"\x2d" + b"\x00" * 4
    assert decode_fetch_all(encode("x", unknown=unknown)) == "x"


@pytest.mark.parametrize(
    "data", [b"\x0a\x05abc", b"\x0a", b"\x0a\xff", b"\x0b\x00", b"\x0a\x02\xff\xfe"]
)
def test_decode_refuses_malformed_messages(data: bytes) -> None:
    with pytest.raises(BackendUnavailable):
        decode_fetch_all(data)


@given(st.text(max_size=200), st.integers(0, 2**63))
def test_decode_round_trips(text: str, number: int) -> None:
    """With an unknown varint field (number 2) before field 1."""
    assert decode_fetch_all(encode(text, unknown=b"\x10" + _varint(number))) == text


@given(st.binary(max_size=64))
def test_decode_never_raises_anything_else(data: bytes) -> None:
    with contextlib.suppress(BackendUnavailable):
        decode_fetch_all(data)


def test_targeting_change_changes_the_definition() -> None:
    """Audit, flagd MAJOR: `productCatalogFailure` turned on differs only in targeting."""
    before = parse_definitions(configuration(productCatalogFailure=OFF))
    after = parse_definitions(configuration(productCatalogFailure=ON))
    assert before["productCatalogFailure"].default_variant == "off"
    assert after["productCatalogFailure"].default_variant == "off"
    assert before["productCatalogFailure"] != after["productCatalogFailure"]
    assert before["productCatalogFailure"].sha256 != after["productCatalogFailure"].sha256


def test_definition_ignores_key_order_and_source() -> None:
    reordered = json.loads(json.dumps(OFF, sort_keys=True)) | {"source": "elsewhere"}
    assert parse_definitions(configuration(f=OFF)) == parse_definitions(configuration(f=reordered))


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"flags": []}',
        configuration(f={"state": "ENABLED", "defaultVariant": "off"}),
        configuration(f=OFF | {"defaultVariant": 1}),
        json.dumps({"flags": {"": OFF}}),
        json.dumps({"flags": {f"f{i}": OFF for i in range(1001)}}),
    ],
)
def test_malformed_configuration_is_refused(text: str) -> None:
    with pytest.raises(BackendUnavailable):
        parse_definitions(text)


@pytest.fixture
async def sync_server() -> AsyncIterator[tuple[str, list[bytes]]]:
    """A gRPC server on 127.0.0.1 that answers `FetchAllFlags` like flagd and records requests."""
    requests: list[bytes] = []

    async def fetch_all(request: bytes, context: aio.ServicerContext[bytes, bytes]) -> bytes:
        requests.append(request)
        return encode(configuration(productCatalogFailure=ON))

    handler = grpc.method_handlers_generic_handler(
        "flagd.sync.v1.FlagSyncService",
        {"FetchAllFlags": grpc.unary_unary_rpc_method_handler(fetch_all)},
    )
    server = aio.server()
    server.add_generic_rpc_handlers((handler,))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    yield f"127.0.0.1:{port}", requests
    await server.stop(None)


async def test_fetch_all_over_grpc(sync_server: tuple[str, list[bytes]]) -> None:
    address, requests = sync_server
    client = FlagdSyncClient(address)
    try:
        definitions = await client.fetch_all()
    finally:
        await client.close()
    assert METHOD == "/flagd.sync.v1.FlagSyncService/FetchAllFlags"
    assert requests == [b""]
    assert definitions == parse_definitions(configuration(productCatalogFailure=ON))


async def test_unreachable_sync_service_is_backend_unavailable() -> None:
    client = FlagdSyncClient("127.0.0.1:1")
    try:
        with pytest.raises(BackendUnavailable) as raised:
            await client.fetch_all()
    finally:
        await client.close()
    assert "UNAVAILABLE" in str(raised.value)
