"""Metric tools (SPEC 6.4.1): `metrics.service_kpis`, `metrics.compare`, `metrics.top_anomalies`.

Each compares a window with a baseline using robust statistics (`tools.stats`). For
`service_kpis` and `top_anomalies` the baseline is the `BASELINE_SPAN` before the window, cut to the
investigation's range; it is part of the query window, so the `QuerySpec` alone replays it. Full
results keep every point read, so the Verifier can check a claim such as "the error ratio rose at
12:00:30" against the data, not the digest.
"""

import asyncio
import math
from datetime import timedelta
from typing import Final

from pydantic import JsonValue

from faultline.domain.base import TimeWindow
from faultline.domain.calls import (
    MetricsCompare,
    MetricsServiceKpis,
    MetricsTopAnomalies,
)
from faultline.security.redaction import Redactor
from faultline.telemetry.backend import TelemetryBackend
from faultline.telemetry.metric_catalog import catalog_names, template
from faultline.telemetry.types import SeriesPoint
from faultline.tools import digests as fmt
from faultline.tools import stats
from faultline.tools.digests import Digest
from faultline.tools.registry import Bounds, JsonObject, ToolContext
from faultline.tools.windows import cover

BASELINE_SPAN: Final = timedelta(minutes=30)


def _baseline_before(window: TimeWindow, context: ToolContext) -> TimeWindow:
    start = max(window.start - BASELINE_SPAN, context.bounds.start)
    return TimeWindow(start=start, end=window.start)


def summarize(
    points: list[SeriesPoint],
    window: TimeWindow,
    baseline: TimeWindow,
    *,
    keep_points: bool,
    find_change_point: bool = True,
) -> JsonObject:
    """Baseline and current statistics of one series, with its change point. Pure.

    The baseline is half-open (`[start, end)`), the window closed, and the change point is searched
    over every point of the range that covers both, in time order. A statistic that is not a
    finite number (a series near the float limits overflows) is `None`, never infinity, so the
    full result always serializes (security review of slice 3, finding 2).
    """
    before = [p.value for p in points if baseline.start <= p.ts < baseline.end]
    during = [p.value for p in points if window.start <= p.ts <= window.end]
    span = cover(baseline, window)
    ordered = [p for p in points if span.start <= p.ts <= span.end]
    reference = stats.baseline(before) if before else None
    current = stats.baseline(during) if during else None
    split = stats.change_point([p.value for p in ordered]) if find_change_point else None
    z = None
    if reference is not None and current is not None and math.isfinite(reference.scale):
        z = finite(stats.robust_z(current.median, reference))
    summary: JsonObject = {
        "baseline": None
        if reference is None
        else {"median": finite(reference.median), "mad": finite(reference.mad), "n": reference.n},
        "current": None
        if current is None
        else {
            "median": finite(current.median),
            "min": min(during),
            "max": max(during),
            "last": during[-1],
            "n": current.n,
        },
        "robust_z": z,
        "change_point": None if split is None else ordered[split].ts.isoformat(),
    }
    if keep_points:
        summary["points"] = [[p.ts.isoformat(), p.value] for p in ordered]
    return summary


def finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _row(metric: str, unit: str, summary: JsonObject) -> str:
    current, reference = summary["current"], summary["baseline"]
    if not isinstance(current, dict):
        return f"{metric} ({unit}): no data in the window"
    parts = [
        f"{metric} ({unit}): now median {fmt.num(_f(current['median']))}"
        f" (min {fmt.num(_f(current['min']))}, max {fmt.num(_f(current['max']))},"
        f" n={current['n']})"
    ]
    if isinstance(reference, dict):
        parts.append(
            f"baseline {fmt.num(_f(reference['median']))}"
            f" (MAD {fmt.num(_f(reference['mad']))}, n={reference['n']})"
        )
        parts.append(f"z {fmt.zscore(_f(summary['robust_z']))}")
    else:
        parts.append("no baseline data")
    if isinstance(summary["change_point"], str):
        parts.append(f"shift at {fmt.ts_text(summary['change_point'])}")
    return " | ".join(parts)


def _f(value: JsonValue) -> float | None:
    return float(value) if isinstance(value, int | float) else None


class ServiceKpis:
    bounds: Bounds = "investigation"

    def query_window(self, call: MetricsServiceKpis, context: ToolContext) -> TimeWindow:
        return cover(_baseline_before(call.window, context), call.window)

    async def fetch(
        self,
        call: MetricsServiceKpis,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        baseline = TimeWindow(start=window.start, end=call.window.start)
        metrics: list[JsonValue] = []
        for metric in catalog_names():
            series = await backend.query_series(metric, window, call.service)
            points = list(series[0].points) if series else []
            entry = await asyncio.to_thread(
                summarize, points, call.window, baseline, keep_points=True
            )
            metrics.append({"metric": metric, "unit": template(metric).unit, **entry})
        return {
            "service": call.service,
            "window": _window_json(call.window),
            "baseline": _window_json(baseline),
            "metrics": metrics,
        }

    def render(self, call: MetricsServiceKpis, window: TimeWindow, result: JsonObject) -> Digest:
        header = [
            f"metrics.service_kpis service={call.service} window={fmt.window(call.window)}"
            f" baseline={fmt.ts(window.start)}..{fmt.ts(call.window.start)}",
            "robust z = (window median - baseline median) / (1.4826 MAD); 15 s step",
        ]
        rows = [
            _row(str(entry["metric"]), str(entry["unit"]), entry)
            for entry in _objects(result["metrics"])
        ]
        return Digest(header, rows)


class Compare:
    bounds: Bounds = "investigation"

    def query_window(self, call: MetricsCompare, context: ToolContext) -> TimeWindow:
        return cover(call.baseline, call.window)

    async def fetch(
        self,
        call: MetricsCompare,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        series = await backend.query_series(call.metric, window, call.service)
        points = list(series[0].points) if series else []
        summary = await asyncio.to_thread(
            summarize, points, call.window, call.baseline, keep_points=True
        )
        current, reference = summary["current"], summary["baseline"]
        delta = relative = None
        if isinstance(current, dict) and isinstance(reference, dict):
            now, before = _f(current["median"]), _f(reference["median"])
            if now is not None and before is not None:
                delta = finite(now - before)
                relative = finite(delta / abs(before)) if delta is not None and before else None
        return {
            "service": call.service,
            "metric": call.metric,
            "unit": template(call.metric).unit,
            "window": _window_json(call.window),
            "baseline_window": _window_json(call.baseline),
            "delta": delta,
            "relative_delta": relative,
            **summary,
        }

    def render(self, call: MetricsCompare, window: TimeWindow, result: JsonObject) -> Digest:
        header = [
            f"metrics.compare service={call.service} metric={call.metric}"
            f" window={fmt.window(call.window)} baseline={fmt.window(call.baseline)}",
            _row(call.metric, str(result["unit"]), result),
            f"delta {fmt.num(_f(result['delta']))}"
            + (
                f" ({fmt.num(100 * v)}%)" if (v := _f(result["relative_delta"])) is not None else ""
            ),
        ]
        return Digest(header)


class TopAnomalies:
    bounds: Bounds = "investigation"

    def query_window(self, call: MetricsTopAnomalies, context: ToolContext) -> TimeWindow:
        return cover(_baseline_before(call.window, context), call.window)

    async def fetch(
        self,
        call: MetricsTopAnomalies,
        window: TimeWindow,
        backend: TelemetryBackend,
        rules: Redactor,
    ) -> JsonObject:
        baseline = TimeWindow(start=window.start, end=call.window.start)
        fetched = [
            (metric, series)
            for metric in catalog_names()
            for series in await backend.query_series(metric, window)
        ]

        def score() -> list[tuple[float, str, str, JsonObject]]:
            # No change point here: the ranking needs only z, and this runs over every series.
            scored = []
            for metric, series in fetched:
                summary = summarize(
                    list(series.points), call.window, baseline,
                    keep_points=False, find_change_point=False,
                )  # fmt: skip
                z = _f(summary["robust_z"])
                if z is not None:
                    scored.append((-abs(z), metric, fmt.clean_name(series.service, rules), summary))
            return sorted(scored, key=lambda item: item[:3])

        scored = await asyncio.to_thread(score)
        return {
            "window": _window_json(call.window),
            "baseline": _window_json(baseline),
            "series": [
                {"metric": metric, "service": service, **summary}
                for _, metric, service, summary in scored
            ],
        }

    def render(self, call: MetricsTopAnomalies, window: TimeWindow, result: JsonObject) -> Digest:
        entries = _objects(result["series"])
        header = [
            f"metrics.top_anomalies window={fmt.window(call.window)}"
            f" baseline={fmt.ts(window.start)}..{fmt.ts(call.window.start)}"
            f" k={call.k} of {len(entries)} scored series",
            "ranked by |robust z| of the window median against the baseline",
        ]
        rows = [
            f"{rank}. {fmt.name(str(entry['service']))} {entry['metric']}:"
            f" z {fmt.zscore(_f(entry['robust_z']))},"
            f" now {fmt.num(_current_median(entry))}"
            f" vs baseline {fmt.num(_baseline_median(entry))}"
            for rank, entry in enumerate(entries[: call.k], start=1)
        ]
        return Digest(header, rows)


def _window_json(window: TimeWindow) -> JsonObject:
    return {"start": window.start.isoformat(), "end": window.end.isoformat()}


def _objects(value: JsonValue) -> list[JsonObject]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _current_median(entry: JsonObject) -> float | None:
    current = entry["current"]
    return _f(current["median"]) if isinstance(current, dict) else None


def _baseline_median(entry: JsonObject) -> float | None:
    reference = entry["baseline"]
    return _f(reference["median"]) if isinstance(reference, dict) else None
