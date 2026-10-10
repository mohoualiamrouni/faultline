"""Catalog series from Prometheus `/api/v1/query_range` (v3.13.1, checked 2026-09-27).

The query is the catalog template (never built from a model-written value), evaluated at the
catalog step over the window aligned to the step, so live points fall on the same grid as a
snapshot's (ADR 0006). The service filter is applied in Python on the template's service label.
Sample timestamps are Unix seconds; values are strings, which may be `NaN` or `+Inf` (for example
`histogram_quantile` with no traffic): those points are dropped, because canonical values are
finite, and the number dropped is logged. Native histogram samples (`histograms`) are not part of
any catalog template and are ignored.

Checked in `web/api/v1/api.go` at v3.13.1 (2026-10-10):
- Resolution (l. 648): Prometheus refuses `(end - start) / step > 11000`, with Go's integer
  division of durations, so the largest accepted range has 11,000 steps and 11,001 points. The
  same bound is checked before the call (`steps_fit`).
- Annotations (`respond`, l. 2152): a `success` answer can carry `warnings` and `infos`. Warnings
  come from PromQL annotations and from storage (a failed remote read, "results truncated due to
  limit"), so they can mean the result is incomplete: an answer with warnings is refused as
  unavailable. Infos (for example "metric might not be a counter") are logged and the result is
  kept. Neither text reaches a digest: it is backend text, and only their number is logged.
"""

import math
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Final, NoReturn

import httpx2
from pydantic import JsonValue, ValidationError

from faultline.domain.base import TimeWindow
from faultline.domain.calls import KpiMetric
from faultline.domain.errors import BackendUnavailable, TimestampError, ToolError
from faultline.observability.logging import get_logger
from faultline.telemetry.live.http import request_json
from faultline.telemetry.metric_catalog import STEP, align, template
from faultline.telemetry.timeparse import from_unix_seconds, to_rfc3339
from faultline.telemetry.types import Series, SeriesPoint

BACKEND: Final = "prometheus"
MAX_STEPS: Final = 11_000  # Prometheus refuses (end - start) / step > 11000 (api.go l. 648)
MAX_SERIES: Final = 500
_log = get_logger(__name__)

Matrix = list[tuple[dict[str, str], list[tuple[datetime, float]]]]


def steps_fit(window: TimeWindow, step: timedelta) -> bool:
    """Whether Prometheus accepts this range at this step: `(end - start) // step <= 11000`, the
    integer division Go applies to two durations. Pure."""
    return (window.end - window.start) // step <= MAX_STEPS


def annotations(body: JsonValue, key: str) -> int:
    """The number of `warnings` or `infos` in an answer; a malformed list counts as one. Pure."""
    value = body.get(key) if isinstance(body, dict) else None
    if value is None:
        return 0
    return len(value) if isinstance(value, list) else 1


def parse_matrix(body: JsonValue) -> tuple[Matrix, int]:
    """The series of a `query_range` answer and the number of non-finite points dropped. Pure.

    Anything but a well-formed success envelope with a matrix and no warnings raises
    `BackendUnavailable`."""
    if not isinstance(body, dict) or body.get("status") != "success":
        kind = body.get("errorType") if isinstance(body, dict) else None
        raise BackendUnavailable(
            f"{BACKEND} query failed ({kind if isinstance(kind, str) else 'malformed answer'})"
        )
    if annotations(body, "warnings"):
        raise BackendUnavailable(f"{BACKEND} answered with warnings; the result may be incomplete")
    data = body.get("data")
    if not isinstance(data, dict) or data.get("resultType") != "matrix":
        raise BackendUnavailable(f"{BACKEND} answer is not a matrix")
    result = data.get("result")
    if not isinstance(result, list) or len(result) > MAX_SERIES:
        raise BackendUnavailable(
            f"{BACKEND} answer has no result list or more than {MAX_SERIES} series"
        )
    matrix: Matrix = []
    dropped = 0
    for entry in result:
        if not isinstance(entry, dict):
            raise BackendUnavailable(f"{BACKEND} answer has a malformed series")
        labels = entry.get("metric")
        values = entry.get("values", [])
        too_long = isinstance(values, list) and len(values) > MAX_STEPS + 1
        if not isinstance(labels, dict) or not isinstance(values, list) or too_long:
            raise BackendUnavailable(f"{BACKEND} answer has a malformed series")
        points: list[tuple[datetime, float]] = []
        for sample in values:
            if not (isinstance(sample, list) and len(sample) == 2 and isinstance(sample[1], str)):
                raise BackendUnavailable(f"{BACKEND} answer has a malformed sample")
            try:
                ts = from_unix_seconds(sample[0])  # type: ignore[arg-type]
                value = float(sample[1])
            except (TimestampError, ValueError) as error:
                raise BackendUnavailable(f"{BACKEND} answer has a malformed sample") from error
            if math.isfinite(value):
                points.append((ts, value))
            else:
                dropped += 1
        matrix.append(({str(k): str(v) for k, v in labels.items()}, points))
    return matrix, dropped


def to_series(
    metric: KpiMetric, matrix: Matrix, service_label: str, service: str | None
) -> list[Series]:
    """Canonical series: one per service, ordered by service, points by time. Pure.

    A series without the service label is skipped (it cannot be attributed); two series with the
    same service raise `BackendUnavailable`, since a catalog template aggregates by service."""
    by_service: dict[str, list[tuple[datetime, float]]] = {}
    for labels, points in matrix:
        name = labels.get(service_label)
        if not name or (service is not None and name != service):
            continue
        if name in by_service:
            raise BackendUnavailable(f"{BACKEND} returned two series for one service")
        by_service[name] = points
    try:
        return [
            Series(
                metric=metric,
                service=name,
                points=tuple(SeriesPoint(ts=ts, value=value) for ts, value in sorted(points)),
            )
            for name, points in sorted(by_service.items())
            if points
        ]
    except ValidationError as error:  # two samples at one time
        raise BackendUnavailable(f"{BACKEND} returned a malformed series") from error


class PrometheusReader:
    def __init__(self, http: httpx2.AsyncClient) -> None:
        self._http = http

    async def query_series(
        self, metric: KpiMetric, window: TimeWindow, service: str | None = None
    ) -> list[Series]:
        entry = template(metric)
        grid = align(window, STEP)
        if not steps_fit(grid, STEP):
            raise ToolError(f"the window has more than {MAX_STEPS + 1} points at the catalog step")
        response = await request_json(
            self._http,
            BACKEND,
            "GET",
            "/api/v1/query_range",
            params={
                "query": entry.promql,
                "start": to_rfc3339(grid.start),
                "end": to_rfc3339(grid.end),
                "step": f"{int(STEP.total_seconds())}s",
            },
        )
        if response.status >= 400:
            _error(response.body, response.status)
        matrix, dropped = parse_matrix(response.body)
        if infos := annotations(response.body, "infos"):
            _log.info("prometheus_infos_ignored", metric=metric, infos=infos)
        if dropped:
            _log.info("prometheus_non_finite_points_dropped", metric=metric, dropped=dropped)
        return to_series(metric, matrix, entry.service_label, service)


def _error(body: JsonValue, status: int) -> NoReturn:
    """A 4xx answer from Prometheus carries the error envelope: report its type, not its text."""
    if isinstance(body, Mapping) and isinstance(body.get("errorType"), str):
        raise BackendUnavailable(f"{BACKEND} answered HTTP {status} ({body['errorType']})")
    raise BackendUnavailable(f"{BACKEND} answered HTTP {status}")
