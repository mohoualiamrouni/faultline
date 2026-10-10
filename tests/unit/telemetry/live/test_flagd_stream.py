"""flagd `EventStream` over Connect: envelope decoding, event parsing, the HTTP stream."""

import json
import struct

import httpx2
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from faultline.domain.errors import BackendUnavailable
from faultline.telemetry.live.flagd import (
    COMPRESSED,
    END_STREAM,
    EnvelopeDecoder,
    FlagdClient,
    FlagEvent,
    envelope,
    parse_event,
)
from faultline.telemetry.live.http import client

# Event payloads as flagd v0.16.0 sends them (`eventing.go` l. 56-61, `notification.go` l. 6-8).
READY: JsonValue = {"type": "provider_ready"}
CHANGE: JsonValue = {
    "type": "configuration_change",
    "data": {"flags": {"productCatalogFailure": {"type": "update"}, "newFlag": {"type": "write"}}},
}
KEEP_ALIVE: JsonValue = {"type": "keep_alive"}
END = envelope({}, END_STREAM)


@given(st.lists(st.integers(1, 7), min_size=1, max_size=20))
def test_messages_split_anywhere_decode_the_same(cuts: list[int]) -> None:
    data = envelope(READY) + envelope(CHANGE) + END
    decoder = EnvelopeDecoder()
    messages = []
    position = 0
    for size in itertools_cycle(cuts, len(data)):
        messages += decoder.feed(data[position : position + size])
        position += size
        if position >= len(data):
            break
    assert messages == [READY, CHANGE]
    assert decoder.ended


def itertools_cycle(sizes: list[int], total: int) -> list[int]:
    out: list[int] = []
    while sum(out) < total:
        out += sizes
    return out


def test_end_of_stream_with_an_error_raises_without_its_message() -> None:
    error = envelope({"error": {"code": "unavailable", "message": "secret=hunter2"}}, END_STREAM)
    with pytest.raises(BackendUnavailable) as raised:
        EnvelopeDecoder().feed(error)
    assert "unavailable" in str(raised.value)
    assert "hunter2" not in str(raised.value)


@pytest.mark.parametrize(
    "data",
    [
        envelope(READY, COMPRESSED),
        struct.pack(">BI", 0, 2 * 1024 * 1024),
        struct.pack(">BI", 0, 3) + b"{x}",
        END + envelope(READY),
    ],
)
def test_bad_frames_are_refused(data: bytes) -> None:
    with pytest.raises(BackendUnavailable):
        EnvelopeDecoder().feed(data)


def test_change_event_names_the_flags_sorted() -> None:
    assert parse_event(CHANGE) == FlagEvent(
        "configuration_change", ("newFlag", "productCatalogFailure")
    )
    assert parse_event({"type": "keep_alive"}) == FlagEvent("keep_alive", ())


def test_malformed_event_is_refused() -> None:
    with pytest.raises(BackendUnavailable):
        parse_event({"data": {}})


async def test_stream_over_http() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        body = envelope(READY) + envelope(KEEP_ALIVE) + envelope(CHANGE) + END
        return httpx2.Response(200, content=body)

    flagd = FlagdClient(client("http://flagd:8013", transport=httpx2.MockTransport(handle)))
    events = [event.type async for event in flagd.events()]
    assert events == ["provider_ready", "keep_alive", "configuration_change"]
    (request,) = seen
    assert request.url.path == "/flagd.evaluation.v1.Service/EventStream"
    assert request.headers["content-type"] == "application/connect+json"
    assert json.loads(request.content[5:]) == {}


async def test_stream_closed_without_end_message_raises() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=envelope(READY))

    flagd = FlagdClient(client("http://flagd:8013", transport=httpx2.MockTransport(handle)))
    with pytest.raises(BackendUnavailable):
        [event async for event in flagd.events()]
