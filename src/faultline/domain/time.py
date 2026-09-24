"""Timezone-aware UTC timestamps (CLAUDE.md rule 13).

Timestamp misalignment is a known top failure mode of RCA agents (REFERENCES 1), so every datetime
in a contract is `UtcDatetime`: naive values are rejected, aware values in any offset are converted
to UTC.
"""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime


def to_utc(value: datetime) -> datetime:
    """Convert an aware datetime to UTC. `AwareDatetime` has already rejected naive values."""
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(to_utc)]
