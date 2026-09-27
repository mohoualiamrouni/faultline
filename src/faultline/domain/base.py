"""Base contract and time window, shared by the contracts and the typed calls (SPEC 6.8)."""

from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from faultline.domain.time import UtcDatetime


class Contract(BaseModel):
    """Base for every contract: strict about shape, immutable once built."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class TimeWindow(Contract):
    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def _end_not_before_start(self) -> Self:
        if self.end < self.start:
            raise ValueError("window end is before its start")
        return self
