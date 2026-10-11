"""The metric catalog: named PromQL templates both modes read (M1 plan, contradiction 1, ADR 0006).

Replay cannot recompute `rate` or `histogram_quantile` from raw samples and get Prometheus's exact
numbers, so parity needs both modes to read the same derived series. Each catalog entry is one
PromQL query over all services at once, evaluated by Prometheus at `STEP` over a window aligned to
`STEP`. Live mode runs it and filters by service in Python; the snapshot exporter runs the same
query and stores its output in `metrics.parquet` under the entry's name. No service name ever
enters a PromQL string, so a model-written value cannot change a query.

`catalog_sha256()` identifies the catalog. A snapshot records it in `meta.json`, and replay refuses
a snapshot recorded with another catalog (M1 plan, condition 1): a changed template changes what a
stored series means.

Sources, checked 2026-09-27 against the pinned demo (3.1.0):
- span metrics: `traces_span_metrics_calls_total` and
  `traces_span_metrics_duration_milliseconds_bucket` with labels `service_name` and `status_code`
  (values such as `STATUS_CODE_ERROR`), as the demo's own Grafana dashboards query them
  (`src/grafana/provisioning/dashboards/demo/`);
- the demo's Prometheus scrapes nothing: every series is pushed over OTLP by the collector, whose
  span metrics connector and `docker_stats` receiver set the resolution. The overlay sets the
  connector's flush interval to `SPAN_METRICS_FLUSH_INTERVAL` (owner's decision, M1 slice 6:
  15.0 s measured, against 60 s by default), and every snapshot records it in `meta.json`.
  `RATE_WINDOW` (4 minutes) was chosen as four samples at 60 s and is unchanged: changing it
  changes the catalog;
- checked on the running demo on 2026-10-10 (M1 plan, slice 6 demo session): `span_kind` has the
  value `SPAN_KIND_SERVER`; raw samples arrive every 60 s for span metrics (median of 341 gaps,
  58.8 to 61.2 s) and every 10 s for container metrics (median of 1,881 gaps, at most 32.5 s).
  The `docker_stats` names first written here (`container_cpu_usage_total_nanoseconds_total`,
  `container_memory_rss_bytes`) returned no series: the demo has
  `container_cpu_usage_nanoseconds_total` and `container_memory_usage_total_bytes` (RSS is an
  optional `docker_stats` metric, off by default), with the label `container_name`.
"""

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Final, get_args

from faultline.domain.base import TimeWindow
from faultline.domain.calls import KpiMetric
from faultline.telemetry.timeparse import EPOCH

STEP: Final = timedelta(seconds=15)
RATE_WINDOW: Final = "4m"
# Must equal `metrics_flush_interval` in deploy/otel-demo/overlays/otelcol-config-extras.yml.
SPAN_METRICS_FLUSH_INTERVAL: Final = timedelta(seconds=15)


@dataclass(frozen=True)
class MetricTemplate:
    name: KpiMetric
    promql: str
    service_label: str  # the label that names the service in the query's output
    unit: str
    verified: bool  # checked against the running demo's Prometheus


_SERVER = 'span_kind="SPAN_KIND_SERVER"'
_CALLS = f"traces_span_metrics_calls_total{{{_SERVER}}}"
_ERRORS = f'traces_span_metrics_calls_total{{{_SERVER},status_code="STATUS_CODE_ERROR"}}'
_BUCKETS = f"traces_span_metrics_duration_milliseconds_bucket{{{_SERVER}}}"


def _rate_by_service(selector: str) -> str:
    return f"sum by (service_name) (rate({selector}[{RATE_WINDOW}]))"


def _quantile(q: str) -> str:
    return f"histogram_quantile({q}, sum by (le, service_name) (rate({_BUCKETS}[{RATE_WINDOW}])))"


CATALOG: Final[tuple[MetricTemplate, ...]] = (
    MetricTemplate("rps", _rate_by_service(_CALLS), "service_name", "1/s", verified=True),
    MetricTemplate(
        "error_ratio",
        # A service with no error series gets 0, not a missing point.
        f"({_rate_by_service(_ERRORS)} or {_rate_by_service(_CALLS)} * 0)"
        f" / {_rate_by_service(_CALLS)}",
        "service_name",
        "1",
        verified=True,
    ),
    MetricTemplate("latency_p50_ms", _quantile("0.5"), "service_name", "ms", verified=True),
    MetricTemplate("latency_p95_ms", _quantile("0.95"), "service_name", "ms", verified=True),
    MetricTemplate("latency_p99_ms", _quantile("0.99"), "service_name", "ms", verified=True),
    MetricTemplate(
        "cpu_cores",
        "sum by (container_name) (rate(container_cpu_usage_nanoseconds_total"
        f"[{RATE_WINDOW}])) / 1e9",
        "container_name",
        "cores",
        verified=True,
    ),
    MetricTemplate(
        "memory_bytes",
        "sum by (container_name) (container_memory_usage_total_bytes)",
        "container_name",
        "By",
        verified=True,
    ),
)


def template(name: KpiMetric) -> MetricTemplate:
    """The catalog entry for `name`. Every `KpiMetric` has exactly one (checked by a test)."""
    return next(entry for entry in CATALOG if entry.name == name)


def catalog_sha256(
    catalog: tuple[MetricTemplate, ...] = CATALOG,
    step: timedelta = STEP,
    rate_window: str = RATE_WINDOW,
) -> str:
    """SHA-256 of the canonical catalog: names, PromQL, service labels, units, step, rate window.

    `verified` is left out: checking a template against the demo does not change its meaning.
    Pure.
    """
    entries = [
        {key: value for key, value in asdict(entry).items() if key != "verified"}
        for entry in catalog
    ]
    canonical = {
        "entries": sorted(entries, key=lambda entry: str(entry["name"])),
        "step_seconds": step / timedelta(seconds=1),
        "rate_window": rate_window,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def align(window: TimeWindow, step: timedelta = STEP) -> TimeWindow:
    """The smallest window on `step` boundaries (counted from the epoch) that contains `window`.

    Both modes evaluate and read series on the same grid, so a query at 12:00:07 and one at
    12:00:03 read the same points. Pure.
    """
    start_steps = (window.start - EPOCH) // step
    end_steps = -((EPOCH - window.end) // step)  # ceiling division
    return TimeWindow(start=EPOCH + start_steps * step, end=EPOCH + end_steps * step)


def catalog_names() -> tuple[KpiMetric, ...]:
    return get_args(KpiMetric)
