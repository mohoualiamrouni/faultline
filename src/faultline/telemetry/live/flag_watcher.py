"""The flag watcher: turns flagd's event stream into `ChangeEvent`s with a time interval (M1 plan,
condition 3 and slice 6a).

flagd's `EventStream` says which flags changed, not when nor how. On each `configuration_change`
(and on `provider_ready`, after a reconnect) the watcher fetches every flag *definition* from the
sync service (`flagd_sync.FetchAllFlags`) and diffs it with the last known definitions: state,
default variant, variants and targeting. Values evaluated without a context would miss a change
that only edits targeting, as the demo's flag UI does for `productCatalogFailure`.

Each change gets:
- on the stream: `ts_earliest` = receipt time of the previous message (flagd sends a keep-alive
  after 20 s without events), minus `PROPAGATION_MARGIN` (the measured delay between a write to
  the flag file and flagd's notification); `ts_latest` = the time the definitions were fetched,
  not the notification's receipt: a second write between the two is in the fetched state, so its
  interval must reach the fetch;
- after a disconnect: `ts_earliest` = the last message before the disconnect (minus the margin),
  `ts_latest` = the fetch after `provider_ready` on the new stream;
- `observed_at` = when the watcher built the event (never earlier than `ts_latest`).
The first accepted fetch only records the starting state: nothing says when it was set.

An empty fetch is never a state. `provider_ready` is sent as soon as a stream opens, before
flagd may have loaded its file after a restart (`flag_evaluator_v1.go` l. 170-175), and the sync
service waits at most 5 s for the first load: the fetch is retried, and if it stays empty the
previous state and its pending interval are kept, so a restart creates no false removals.

`FlagWatcher` is the pure state machine (times are passed in); `watch` is the loop that feeds it
from a live stream, reconnects with a capped backoff, and treats `IDLE_DEADLINE` without any
message as a disconnect.
"""

import asyncio
import contextlib
import hashlib
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime, timedelta
from typing import Final, Protocol

from ulid import ULID

from faultline.domain.errors import BackendUnavailable
from faultline.observability.logging import get_logger
from faultline.telemetry.live.flagd import FlagEvent
from faultline.telemetry.live.flagd_sync import Definitions, FlagDefinition
from faultline.telemetry.types import ChangeEvent

PROPAGATION_MARGIN: Final = timedelta(seconds=0)  # set from the slice 6 measurement
IDLE_DEADLINE: Final = timedelta(seconds=65)  # three keep-alives missed, plus slack
BACKOFF_START: Final = 1.0
BACKOFF_MAX: Final = 30.0
EMPTY_RETRIES: Final = 3
EMPTY_RETRY_SECONDS: Final = 2.0
MAX_SHOWN: Final = 300  # a longer targeting rule or variant map is shown by hash
_log = get_logger(__name__)


def new_change_id() -> str:
    return f"flag-{str(ULID()).lower()}"


def _shown(text: str | None) -> str:
    if text is None:
        return "none"
    if len(text) <= MAX_SHOWN:
        return text
    return f"sha256:{hashlib.sha256(text.encode()).hexdigest()[:12]}"


def describe(key: str, before: FlagDefinition | None, after: FlagDefinition | None) -> str:
    """One line naming what changed, with the old and new values. Pure."""
    if after is None:
        return f"flag {key} removed"
    if before is None:
        targeting = "with" if after.targeting is not None else "without"
        return (
            f"flag {key} created: state {after.state},"
            f" defaultVariant {after.default_variant}, {targeting} targeting"
        )
    parts: list[str] = []
    if before.state != after.state:
        parts.append(f"state {before.state} -> {after.state}")
    if before.default_variant != after.default_variant:
        parts.append(f"defaultVariant {before.default_variant} -> {after.default_variant}")
    if before.variants != after.variants:
        parts.append(f"variants {_shown(before.variants)} -> {_shown(after.variants)}")
    if before.targeting != after.targeting:
        parts.append(f"targeting {_shown(before.targeting)} -> {_shown(after.targeting)}")
    return f"flag {key} changed: " + "; ".join(parts)


class FlagWatcher:
    def __init__(
        self,
        id_factory: Callable[[], str] = new_change_id,
        margin: timedelta = PROPAGATION_MARGIN,
    ) -> None:
        self._state: Definitions | None = None
        self._last_heard: datetime | None = None
        self._pending_since: datetime | None = None  # last message before a disconnect
        self._ids = id_factory
        self._margin = margin

    @property
    def state(self) -> Definitions | None:
        return None if self._state is None else dict(self._state)

    def disconnected(self) -> None:
        """The stream broke: changes until the next accepted fetch get the interval from the
        last message heard."""
        if self._pending_since is None:
            self._pending_since = self._last_heard

    def heard(self, event: FlagEvent, received_at: datetime) -> bool:
        """Record a message; True when the caller must fetch the definitions and call
        `fetched`."""
        needs_fetch = event.type in ("provider_ready", "configuration_change")
        if not needs_fetch:
            self._last_heard = received_at
        return needs_fetch

    def fetched(
        self,
        event: FlagEvent,
        definitions: Definitions,
        fetched_at: datetime,
        observed_at: datetime,
    ) -> list[ChangeEvent]:
        """The changes a fetch after a `provider_ready` or `configuration_change` reveals. An
        empty fetch changes nothing, not even the interval (see the module docstring)."""
        if not definitions:
            return []
        previous, self._state = self._state, dict(definitions)
        # A pending disconnect interval wins over keep-alives heard on the new stream: the change
        # may have happened while the stream was down.
        since = self._pending_since if self._pending_since is not None else self._last_heard
        self._pending_since = None
        self._last_heard = fetched_at
        if previous is None or since is None:
            return []  # the starting state: its time is unknown
        earliest = min(since - self._margin, fetched_at)
        return [
            ChangeEvent(
                id=self._ids(),
                kind="flag",
                target=key,
                service=None,
                description=describe(key, previous.get(key), definitions.get(key)),
                author=None,
                ts_earliest=earliest,
                ts_latest=fetched_at,
                observed_at=max(observed_at, fetched_at),
            )
            for key in sorted(set(previous) | set(definitions))
            if previous.get(key) != definitions.get(key)
        ]


class ChangeSink(Protocol):
    async def add(self, changes: list[ChangeEvent]) -> None: ...


async def fetch_loaded(
    fetch: Callable[[], Awaitable[Definitions]],
    sleep: Callable[[float], Awaitable[None]],
) -> Definitions:
    """The definitions, retried while flagd answers with none (not loaded yet after a
    restart). Still empty after `EMPTY_RETRIES`: logged, and returned empty."""
    for attempt in range(EMPTY_RETRIES + 1):
        definitions = await fetch()
        if definitions:
            return definitions
        if attempt < EMPTY_RETRIES:
            await sleep(EMPTY_RETRY_SECONDS)
    _log.warning("flag_definitions_empty", retries=EMPTY_RETRIES)
    return {}


async def watch(
    events: Callable[[], AsyncGenerator[FlagEvent]],
    fetch: Callable[[], Awaitable[Definitions]],
    sink: ChangeSink,
    clock: Callable[[], datetime],
    watcher: FlagWatcher | None = None,
    *,
    stop: asyncio.Event | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Follow the stream until `stop` is set, reconnecting after each failure."""
    watcher = watcher or FlagWatcher()
    stop = stop or asyncio.Event()
    backoff = BACKOFF_START
    while not stop.is_set():
        try:
            async with contextlib.aclosing(events()) as stream:
                while not stop.is_set():
                    try:
                        event = await asyncio.wait_for(anext(stream), IDLE_DEADLINE.total_seconds())
                    except StopAsyncIteration:
                        break
                    if watcher.heard(event, clock()):
                        definitions = await fetch_loaded(fetch, sleep)
                        fetched_at = clock()
                        changes = watcher.fetched(event, definitions, fetched_at, clock())
                        if changes:
                            await sink.add(changes)
                            _log.info("flag_changes_recorded", count=len(changes))
                    backoff = BACKOFF_START
        except (BackendUnavailable, TimeoutError) as error:
            _log.warning("flag_stream_disconnected", reason=type(error).__name__)
        watcher.disconnected()
        if not stop.is_set():
            await sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)
