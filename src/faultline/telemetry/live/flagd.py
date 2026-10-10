"""flagd v0.16.0's event stream over the Connect protocol, on the evaluation port 8013 (checked
against the `flagd/v0.16.0` source on 2026-10-10, M1 plan slice 6a).

Only the stream is used here: it says that flags changed. What they changed to comes from the
sync service (`flagd_sync`), since the evaluation service returns values, not definitions.

- `POST /flagd.evaluation.v1.Service/EventStream` (server stream, `application/connect+json`,
  works over HTTP/1.1): the request and every answer are enveloped, one byte of flags then a
  4-byte big-endian length then the JSON message. Flag 0x02 marks the end-of-stream message,
  `{"error": {...}?, "metadata": ...?}`; flag 0x01 (compressed) is refused, since no compression
  is negotiated. Events (`core/pkg/service/iservice.go` l. 12-17): `provider_ready`, sent as soon
  as the stream opens whether or not flags are loaded; `keep_alive` after 20 s without another
  event; `configuration_change` with `data.flags` mapping each changed key to
  `{"type": "write" | "update" | "delete"}` (`core/pkg/model/notification.go` l. 6-8; "write" is
  a creation, there is no "create"), computed by flagd from the definitions; `provider_shutdown`.

Everything flagd sends is untrusted: sizes are capped, and a malformed frame ends the stream with
`BackendUnavailable`, which the watcher treats as a disconnect.
"""

import json
import struct
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Final

import httpx2
from pydantic import JsonValue

from faultline.domain.errors import BackendUnavailable

BACKEND: Final = "flagd"
SERVICE: Final = "/flagd.evaluation.v1.Service"
MAX_MESSAGE_BYTES: Final = 1024 * 1024
MAX_FLAGS: Final = 1000
END_STREAM: Final = 0x02
COMPRESSED: Final = 0x01
_HEADER: Final = struct.Struct(">BI")


@dataclass(frozen=True)
class FlagEvent:
    type: str
    changed: tuple[str, ...]  # flag keys named by a `configuration_change`, sorted


def envelope(message: JsonValue, flags: int = 0) -> bytes:
    payload = json.dumps(message, separators=(",", ":")).encode()
    return _HEADER.pack(flags, len(payload)) + payload


class EnvelopeDecoder:
    """Incremental decoder of Connect stream envelopes. Feed it bytes as they arrive; it returns
    the complete messages. Pure apart from its buffer."""

    def __init__(self, max_message_bytes: int = MAX_MESSAGE_BYTES) -> None:
        self._buffer = bytearray()
        self._max = max_message_bytes
        self.ended = False

    def feed(self, data: bytes) -> list[JsonValue]:
        if self.ended:
            raise BackendUnavailable(f"{BACKEND} sent data after the end of the stream")
        self._buffer += data
        messages: list[JsonValue] = []
        while len(self._buffer) >= _HEADER.size:
            flags, length = _HEADER.unpack_from(self._buffer)
            if length > self._max:
                raise BackendUnavailable(
                    f"{BACKEND} stream message is larger than {self._max} bytes"
                )
            if flags & COMPRESSED:
                raise BackendUnavailable(
                    f"{BACKEND} sent a compressed message; none was negotiated"
                )
            if len(self._buffer) < _HEADER.size + length:
                break
            payload = bytes(self._buffer[_HEADER.size : _HEADER.size + length])
            del self._buffer[: _HEADER.size + length]
            message = _json(payload)
            if flags & END_STREAM:
                self.ended = True
                error = message.get("error") if isinstance(message, dict) else None
                if error:
                    code = error.get("code") if isinstance(error, dict) else None
                    kind = code if isinstance(code, str) else "unknown"
                    raise BackendUnavailable(f"{BACKEND} ended the stream with an error ({kind})")
                if self._buffer:
                    raise BackendUnavailable(f"{BACKEND} sent data after the end of the stream")
                break
            messages.append(message)
        return messages


def _json(payload: bytes) -> JsonValue:
    try:
        value: JsonValue = json.loads(payload)
    except (ValueError, RecursionError) as error:
        raise BackendUnavailable(f"{BACKEND} sent a message that is not JSON") from error
    return value


def parse_event(message: JsonValue) -> FlagEvent:
    """One `EventStream` answer as a `FlagEvent`. Pure."""
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        raise BackendUnavailable(f"{BACKEND} sent a malformed event")
    data = message.get("data")
    flags = data.get("flags") if isinstance(data, dict) else None
    changed = sorted(str(key) for key in flags) if isinstance(flags, dict) else []
    if len(changed) > MAX_FLAGS:
        raise BackendUnavailable(f"{BACKEND} event names more than {MAX_FLAGS} flags")
    return FlagEvent(type=str(message["type"]), changed=tuple(changed))


class FlagdClient:
    def __init__(self, http: httpx2.AsyncClient) -> None:
        self._http = http

    async def events(self) -> AsyncGenerator[FlagEvent]:
        """The event stream until it ends. Any failure, including a normal end, raises
        `BackendUnavailable` or returns; the caller reconnects. No read timeout: flagd sends a
        keep-alive every 20 s, and the watcher applies its own deadline between messages."""
        decoder = EnvelopeDecoder()
        try:
            async with self._http.stream(
                "POST",
                f"{SERVICE}/EventStream",
                content=envelope({}),
                headers={
                    "Content-Type": "application/connect+json",
                    "Connect-Protocol-Version": "1",
                },
                timeout=httpx2.Timeout(15.0, connect=3.0, read=None),
            ) as response:
                if response.status_code != 200:
                    raise BackendUnavailable(
                        f"{BACKEND} EventStream answered HTTP {response.status_code}"
                    )
                async for chunk in response.aiter_bytes():
                    for message in decoder.feed(chunk):
                        yield parse_event(message)
                    if decoder.ended:
                        return
        except httpx2.HTTPError as error:
            raise BackendUnavailable(f"{BACKEND} stream failed ({type(error).__name__})") from error
        raise BackendUnavailable(f"{BACKEND} stream closed without an end-of-stream message")
