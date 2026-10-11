"""Flag watcher on scripted streams: definition diffs, intervals, restarts (M1 plan slice 6a)."""

import asyncio
import itertools
import json
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from faultline.domain.errors import BackendUnavailable, ChangeFeedUnavailable
from faultline.telemetry.live.flag_watcher import PROPAGATION_MARGIN, FlagWatcher, describe, watch
from faultline.telemetry.live.flagd import FlagEvent
from faultline.telemetry.live.flagd_sync import Definitions, parse_definitions
from faultline.telemetry.types import ChangeEvent
from tests.unit.telemetry.live.test_flagd_sync import OFF, ON

T0 = datetime(2026, 9, 27, 12, 0, tzinfo=UTC)
READY = FlagEvent("provider_ready", ())
KEEP_ALIVE = FlagEvent("keep_alive", ())
CHANGE = FlagEvent("configuration_change", ("productCatalogFailure",))
PLAIN: dict[str, Any] = {
    "state": "ENABLED",
    "defaultVariant": "off",
    "variants": {"off": False, "on": True},
}


def defs(**flags: dict[str, Any]) -> Definitions:
    return parse_definitions(json.dumps({"flags": flags}))


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def watcher(margin: timedelta = timedelta(0)) -> FlagWatcher:
    counter = itertools.count()
    return FlagWatcher(id_factory=lambda: f"flag-{next(counter)}", margin=margin)


def test_margin_starts_the_interval_before_the_previous_message() -> None:
    """A write at 19.5 s, a keep-alive heard at 20 s, the notification at 20.5 s: without the
    margin the interval would start after the write."""
    w = watcher(PROPAGATION_MARGIN)
    w.fetched(READY, defs(a=PLAIN), at(0), at(0))
    w.heard(KEEP_ALIVE, at(20))
    (change,) = w.fetched(CHANGE, defs(a=PLAIN | {"defaultVariant": "on"}), at(20.6), at(20.6))
    assert change.ts_earliest <= at(19.5) <= change.ts_latest
    assert timedelta(seconds=1.016) <= PROPAGATION_MARGIN


def test_targeting_only_toggle_is_recorded() -> None:
    """Audit, flagd MAJOR: the flag UI turns `productCatalogFailure` on through targeting only."""
    w = watcher()
    assert w.fetched(READY, defs(productCatalogFailure=OFF), at(0), at(0)) == []
    w.heard(KEEP_ALIVE, at(20))
    (change,) = w.fetched(CHANGE, defs(productCatalogFailure=ON), at(31), at(31))
    assert change.target == "productCatalogFailure"
    assert '"on","off"' in change.description
    assert change.description.startswith("flag productCatalogFailure changed: targeting ")
    assert (change.ts_earliest, change.ts_latest) == (at(20), at(31))


def test_interval_ends_at_the_fetch_not_the_notification() -> None:
    """Audit, flagd MINOR: a write between the notification and the fetch is in the fetched
    state, so the interval must end at the fetch."""
    w = watcher()
    w.fetched(READY, defs(a=PLAIN), at(0), at(0))
    assert w.heard(CHANGE, at(10))  # notification received at 10 s
    (change,) = w.fetched(CHANGE, defs(a=PLAIN | {"defaultVariant": "on"}), at(12), at(12))
    assert change.ts_latest == at(12)
    assert change.observed_at >= change.ts_latest


def test_unchanged_definitions_write_nothing() -> None:
    w = watcher()
    w.fetched(READY, defs(a=PLAIN), at(0), at(0))
    assert w.fetched(CHANGE, defs(a=PLAIN), at(5), at(5)) == []


def test_starting_state_writes_nothing() -> None:
    assert watcher().fetched(READY, defs(a=PLAIN), at(0), at(0)) == []


def test_disconnect_interval_is_not_shrunk_by_new_keep_alives() -> None:
    w = watcher()
    w.fetched(READY, defs(a=PLAIN), at(0), at(0))
    w.heard(KEEP_ALIVE, at(20))
    w.disconnected()
    w.heard(READY, at(60))
    assert w.fetched(READY, {}, at(61), at(61)) == []  # flagd not loaded yet
    w.heard(KEEP_ALIVE, at(80))
    (change,) = w.fetched(CHANGE, defs(a=PLAIN | {"state": "DISABLED"}), at(85), at(85))
    assert (change.ts_earliest, change.ts_latest) == (at(20), at(85))


def test_empty_fetch_after_a_restart_creates_no_removals() -> None:
    """Audit, flagd MINOR: `provider_ready` does not mean the flags are loaded."""
    w = watcher()
    w.fetched(READY, defs(a=PLAIN, b=OFF), at(0), at(0))
    w.disconnected()
    assert w.fetched(READY, {}, at(30), at(30)) == []
    assert w.state == defs(a=PLAIN, b=OFF)
    assert w.fetched(CHANGE, defs(a=PLAIN, b=OFF), at(31), at(31)) == []


def test_creation_and_removal() -> None:
    w = watcher()
    w.fetched(READY, defs(a=PLAIN), at(0), at(0))
    changes = w.fetched(CHANGE, defs(b=OFF), at(5), at(5))
    assert [(c.target, c.description) for c in changes] == [
        ("a", "flag a removed"),
        ("b", "flag b created: state ENABLED, defaultVariant off, with targeting"),
    ]


def test_long_values_are_shown_by_hash() -> None:
    big = PLAIN | {"variants": {f"v{i}": i for i in range(100)}}
    before, after = defs(a=PLAIN)["a"], defs(a=big)["a"]
    text = describe("a", before, after)
    assert "sha256:" in text
    assert len(text) < 400


class Script:
    """A scripted flagd: each stream yields its events then fails; fetches pop answers."""

    def __init__(self, streams: list[list[FlagEvent]], fetches: list[Definitions]) -> None:
        self.streams = streams
        self.fetches = fetches
        self.sleeps: list[float] = []
        self.stop = asyncio.Event()
        self.now = T0

    def clock(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now

    def events(self) -> Callable[[], AsyncGenerator[FlagEvent]]:
        async def stream() -> AsyncGenerator[FlagEvent]:
            if not self.streams:
                self.stop.set()
                raise BackendUnavailable("flagd stream closed")
            for event in self.streams.pop(0):
                yield event
            raise BackendUnavailable("flagd stream closed")

        return stream

    async def fetch(self) -> Definitions:
        return self.fetches.pop(0)

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


class Sink:
    def __init__(self) -> None:
        self.changes: list[ChangeEvent] = []

    async def add(self, changes: list[ChangeEvent]) -> None:
        self.changes += changes


async def test_watch_loop_retries_empty_fetches_and_records_the_toggle() -> None:
    script = Script(
        streams=[[READY, KEEP_ALIVE], [READY, CHANGE]],
        fetches=[
            defs(productCatalogFailure=OFF),
            {},  # after the reconnect: flagd restarted and has not loaded its file yet
            defs(productCatalogFailure=OFF),
            defs(productCatalogFailure=ON),
        ],
    )
    sink = Sink()
    await watch(
        script.events(), script.fetch, sink, script.clock, watcher(), stop=script.stop,
        sleep=script.sleep,
    )  # fmt: skip
    (change,) = sink.changes
    assert change.target == "productCatalogFailure"
    assert change.ts_earliest < change.ts_latest
    assert script.fetches == []
    assert 2.0 in script.sleeps  # the empty-fetch retry


class FailingSink:
    async def add(self, changes: list[ChangeEvent]) -> None:
        raise ChangeFeedUnavailable("the change feed did not store the batch")


async def test_heartbeat_follows_every_handled_message_keep_alives_included() -> None:
    script = Script(
        streams=[[READY, KEEP_ALIVE, CHANGE]],
        fetches=[defs(productCatalogFailure=OFF), defs(productCatalogFailure=ON)],
    )
    beats: list[int] = []
    sink = Sink()
    await watch(
        script.events(), script.fetch, sink, script.clock, watcher(), stop=script.stop,
        sleep=script.sleep, on_handled=lambda: beats.append(len(sink.changes)),
    )  # fmt: skip
    assert beats == [0, 0, 1]  # the beat after the change comes once it is stored


async def test_no_heartbeat_when_the_change_is_not_stored() -> None:
    """A watcher that cannot write looks unhealthy to its supervisor, not alive."""
    script = Script(
        streams=[[READY, CHANGE]],
        fetches=[defs(productCatalogFailure=OFF), defs(productCatalogFailure=ON)],
    )
    beats: list[None] = []
    await watch(
        script.events(), script.fetch, FailingSink(), script.clock, watcher(), stop=script.stop,
        sleep=script.sleep, on_handled=lambda: beats.append(None),
    )  # fmt: skip
    assert beats == [None]  # READY only
