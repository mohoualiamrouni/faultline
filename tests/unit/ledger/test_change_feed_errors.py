"""A change feed write that cannot reach Postgres is a typed error the watcher survives
(slice 6 demo session review, finding 3)."""

from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from faultline.domain.errors import BackendUnavailable, ChangeFeedUnavailable
from faultline.ledger.changes import PostgresChangeFeed
from faultline.telemetry.types import ChangeEvent

T = datetime(2026, 10, 10, 18, 0, tzinfo=UTC)
CHANGE = ChangeEvent(
    id="c1",
    kind="flag",
    target="paymentFailure",
    service=None,
    description="off to 50%",
    author=None,
    ts_earliest=T - timedelta(seconds=2),
    ts_latest=T,
    observed_at=T,
)


class RefusingEngine:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def begin(self) -> AbstractAsyncContextManager[Any]:
        raise self.error


@pytest.mark.parametrize("error", [ConnectionRefusedError(111, "refused"), OSError("unreachable")])
async def test_a_refused_connection_is_a_change_feed_error(error: OSError) -> None:
    feed = PostgresChangeFeed(cast(AsyncEngine, RefusingEngine(error)))
    with pytest.raises(ChangeFeedUnavailable) as raised:
        await feed.add([CHANGE])
    assert raised.value.__cause__ is error
    assert isinstance(raised.value, BackendUnavailable)  # what the watcher catches and retries
