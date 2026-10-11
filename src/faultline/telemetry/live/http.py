"""HTTP access to the live backends: explicit timeouts, a response size cap, one error type.

Every live backend reads through `request_json`. A transport error, a timeout, a 5xx answer, a
body larger than `MAX_RESPONSE_BYTES` or a body that is not JSON raises `BackendUnavailable`, which
the tool layer turns into evidence (SPEC 11). A 4xx answer is returned with its status, because
some backends answer "nothing found" that way (Jaeger's API v3 returns 404 for no trace). The body
is read in chunks and abandoned at the cap, so a hostile or broken backend cannot exhaust memory.
Error messages carry the backend name and the status, never the body, which is untrusted text.
"""

import asyncio
import json
from dataclasses import dataclass
from typing import Final

import httpx2
from pydantic import JsonValue

from faultline.domain.errors import BackendUnavailable

MAX_RESPONSE_BYTES: Final = 16 * 1024 * 1024
TIMEOUT: Final = httpx2.Timeout(15.0, connect=3.0)
# The whole request, however slowly the body trickles in: the read timeout above applies to each
# chunk only (security review of slice 7, finding 2).
REQUEST_DEADLINE_SECONDS: Final = 60.0


@dataclass(frozen=True)
class JsonResponse:
    status: int
    body: JsonValue
    size: int = 0  # bytes of the body as received


def client(
    base_url: str, *, transport: httpx2.AsyncBaseTransport | None = None
) -> httpx2.AsyncClient:
    """One client per backend: fixed base URL, explicit timeouts, no redirects, no environment
    proxies (a proxy variable must not silently reroute telemetry reads)."""
    return httpx2.AsyncClient(
        base_url=base_url.rstrip("/"),
        timeout=TIMEOUT,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
    )


async def request_json(
    http: httpx2.AsyncClient,
    backend: str,
    method: str,
    path: str,
    *,
    params: dict[str, str] | None = None,
    body: JsonValue = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> JsonResponse:
    try:
        async with (
            asyncio.timeout(REQUEST_DEADLINE_SECONDS),
            http.stream(
                method, path, params=params, json=body if body is not None else None
            ) as response,
        ):
            if response.status_code >= 500:
                raise BackendUnavailable(f"{backend} answered HTTP {response.status_code}")
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data += chunk
                if len(data) > max_bytes:
                    raise BackendUnavailable(f"{backend} answer is larger than {max_bytes} bytes")
            status = response.status_code
    except (httpx2.TimeoutException, TimeoutError) as error:
        raise BackendUnavailable(f"{backend} timed out") from error
    except httpx2.HTTPError as error:
        raise BackendUnavailable(f"{backend} is unreachable ({type(error).__name__})") from error
    if not data:
        return JsonResponse(status, None)
    try:
        return JsonResponse(status, json.loads(data), len(data))
    except (ValueError, RecursionError) as error:
        raise BackendUnavailable(
            f"{backend} answered HTTP {status} with a body that is not JSON"
        ) from error


def expect_ok(response: JsonResponse, backend: str) -> JsonValue:
    """The body of a 2xx answer; any other status raises `BackendUnavailable`."""
    if not 200 <= response.status < 300:
        raise BackendUnavailable(f"{backend} answered HTTP {response.status}")
    return response.body
