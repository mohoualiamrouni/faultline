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

# Measured on the demo, 2026-10-10: a flag-file write (as the flag UI writes it) reached the
# event stream after 844 to 1,016 ms (median 977, n = 11). A keep-alive heard between the write
# and its notification would otherwise start the interval after the write; 2 s covers the maximum.
PROPAGATION_MARGIN: Final = timedelta(seconds=2)
IDLE_DEADLINE: Final = timedelta(seconds=65)  # three keep-alives missed, plus slack
BACKOFF_START: Final = 1.0
BACKOFF_MAX: Final = 30.0
EMPTY_RETRIES: Final = 3
EMPTY_RETRY_SECONDS: Final = 2.0
MAX_SHOWN: Final = 300  # a longer targeting rule or variant map is shown by hash
MAX_NAME: Final = 64  # a longer key, state or variant name is shown by hash
MAX_DESCRIPTION: Final = 2000  # the change feed's column limit (migration 0002)
_log = get_logger(__name__)


def new_change_id() -> str:
    return f"flag-{str(ULID()).lower()}"


def _shown(text: str | None, limit: int = MAX_SHOWN) -> str:
    if text is None:
        return "none"
    if len(text) <= limit:
        return text
    return f"sha256:{hashlib.sha256(text.encode()).hexdigest()[:12]}"


def describe(key: str, before: FlagDefinition | None, after: FlagDefinition | None) -> str:
    """One line naming what changed, with the old and new values, at most `MAX_DESCRIPTION`
    characters (the change feed's limit). Every field from flagd is capped or shown by hash
    (security review of slice 6, finding 3). Pure."""
    name = _shown(key, MAX_NAME)
    if after is None:
        text = f"flag {name} removed"
    elif before is None:
        targeting = "with" if after.targeting is not None else "without"
        text = (
            f"flag {name} created: state {_shown(after.state, MAX_NAME)},"
            f" defaultVariant {_shown(after.default_variant, MAX_NAME)}, {targeting} targeting"
        )
    else:
        parts: list[str] = []
        if before.state != after.state:
            parts.append(
                f"state {_shown(before.state, MAX_NAME)} to {_shown(after.state, MAX_NAME)}"
            )
        if before.default_variant != after.default_variant:
            parts.append(
                f"defaultVariant {_shown(before.default_variant, MAX_NAME)}"
                f" to {_shown(after.default_variant, MAX_NAME)}"
            )
        if before.variants != after.variants:
            parts.append(f"variants {_shown(before.variants)} to {_shown(after.variants)}")
        if before.targeting != after.targeting:
            parts.append(f"targeting {_shown(before.targeting)} to {_shown(after.targeting)}")
        text = f"flag {name} changed: " + "; ".join(parts)
    return text if len(text) <= MAX_DESCRIPTION else _shown(text, 0)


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

    def diff(
        self,
        event: FlagEvent,
        definitions: Definitions,
        fetched_at: datetime,
        observed_at: datetime,
    ) -> list[ChangeEvent]:
        """The changes a fetch after a `provider_ready` or `configuration_change` reveals, without
        moving the state: `accept` does, once the changes are stored, so a failed write loses
        nothing (the next fetch finds the same differences). An empty fetch reveals nothing."""
        previous = self._state
        since = self._pending_since if self._pending_since is not None else self._last_heard
        if not definitions or previous is None or since is None:
            return []  # nothing loaded, or the starting state: its time is unknown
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

    def accept(self, definitions: Definitions, fetched_at: datetime) -> None:
        """Make the fetched definitions the known state. An empty fetch changes nothing, not
        even the pending interval (see the module docstring)."""
        if not definitions:
            return
        # A pending disconnect interval wins over keep-alives heard on the new stream: the change
        # may have happened while the stream was down; it is spent once the state is accepted.
        self._state = dict(definitions)
        self._pending_since = None
        self._last_heard = fetched_at

    def fetched(
        self,
        event: FlagEvent,
        definitions: Definitions,
        fetched_at: datetime,
        observed_at: datetime,
    ) -> list[ChangeEvent]:
        """`diff` then `accept`, for a sink that cannot fail."""
        changes = self.diff(event, definitions, fetched_at, observed_at)
        self.accept(definitions, fetched_at)
        return changes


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
    on_handled: Callable[[], None] | None = None,
) -> None:
    """Follow the stream until `stop` is set, reconnecting after each failure.

    `on_handled` is called after each message is fully handled, keep-alives included, and any
    change it carried is stored: a supervisor reads it as "connected and recording" (the
    container's heartbeat, `faultline changes watch --heartbeat`)."""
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
                        changes = watcher.diff(event, definitions, fetched_at, clock())
                        if changes:
                            # A failed write (ChangeFeedUnavailable) leaves the state where it
                            # was: after the reconnect, the same differences are found again.
                            await sink.add(changes)
                            _log.info("flag_changes_recorded", count=len(changes))
                        watcher.accept(definitions, fetched_at)
                    backoff = BACKOFF_START
                    if on_handled is not None:
                        on_handled()
        except (BackendUnavailable, TimeoutError) as error:
            _log.warning("flag_stream_disconnected", reason=type(error).__name__)
        watcher.disconnected()
        if not stop.is_set():
            await sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)
