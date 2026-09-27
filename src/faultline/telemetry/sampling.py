"""Which traces a snapshot keeps, decided the same way in both modes (M1 plan, contradiction 2).

A snapshot keeps every trace that has an error span and a fixed share of the others (SPEC 5.5,
default 10 percent). Live Jaeger holds every trace, so the live backend applies the same
selection before building results; otherwise counts over traces would differ between modes. The
choice depends on the trace id only, never on time or order, so it is stable. Pure.
"""

from collections import defaultdict
from collections.abc import Iterable
from typing import Final

from faultline.telemetry.types import SpanRecord

OK_TRACE_SAMPLE_PCT: Final = 10


def keep_trace(trace_id: str, has_error: bool, pct: int = OK_TRACE_SAMPLE_PCT) -> bool:
    """True for an error trace, and for an OK trace whose id falls in the kept share."""
    return has_error or int(trace_id[-8:], 16) % 100 < pct


def select_traces(spans: Iterable[SpanRecord], pct: int = OK_TRACE_SAMPLE_PCT) -> list[SpanRecord]:
    """The spans of the kept traces, in input order."""
    materialized = list(spans)
    errors: dict[str, bool] = defaultdict(bool)
    for span in materialized:
        errors[span.trace_id] |= span.status_code == "error"
    return [span for span in materialized if keep_trace(span.trace_id, errors[span.trace_id], pct)]
