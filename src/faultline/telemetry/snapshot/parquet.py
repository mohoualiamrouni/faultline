"""Parquet files of a snapshot, with the SPEC 5.5 columns. The only module that imports pyarrow.

pyarrow ships no type information, so it stays behind these typed functions (mypy override in
`pyproject.toml`). Writing is deterministic: the same rows in the same order give the same bytes
with the same pyarrow version (checked by `test_snapshot_format.py`). The pyarrow version is part
of the file (`created_by`), and `meta.json` records it. Reading is DuckDB's job (replay backend).
Callers pass rows already in canonical order.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import pyarrow as pa
import pyarrow.parquet as pq

from faultline.telemetry.types import LogRecord, Series, SpanRecord

PYARROW_VERSION: Final[str] = str(pa.__version__)
_TS = pa.timestamp("us", tz="UTC")

METRICS_SCHEMA = pa.schema(
    [
        ("ts", _TS),
        ("metric", pa.string()),
        ("service", pa.string()),
        ("labels_json", pa.string()),
        ("value", pa.float64()),
    ]
)
TRACES_SCHEMA = pa.schema(
    [
        ("trace_id", pa.string()),
        ("span_id", pa.string()),
        ("parent_span_id", pa.string()),
        ("service", pa.string()),
        ("operation", pa.string()),
        ("start_ts", _TS),
        ("duration_ms", pa.float64()),
        ("status_code", pa.string()),
        ("attrs_json", pa.string()),
    ]
)
LOGS_SCHEMA = pa.schema(
    [
        ("ts", _TS),
        ("service", pa.string()),
        ("severity", pa.string()),
        ("body", pa.string()),
        ("attrs_json", pa.string()),
        ("trace_id", pa.string()),
    ]
)


def canonical_json(value: dict[str, str]) -> str:
    """Attribute maps as stored: sorted keys, no whitespace. Pure."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def write_metrics(path: Path, series: Sequence[Series]) -> None:
    rows = [
        (point.ts, entry.metric, entry.service, "{}", point.value)
        for entry in series
        for point in entry.points
    ]
    _write(path, METRICS_SCHEMA, rows)


def write_traces(path: Path, spans: Sequence[SpanRecord]) -> None:
    rows = [
        (
            span.trace_id,
            span.span_id,
            span.parent_span_id,
            span.service,
            span.operation,
            span.start_ts,
            span.duration_ms,
            span.status_code,
            canonical_json(span.attrs),
        )
        for span in spans
    ]
    _write(path, TRACES_SCHEMA, rows)


def write_logs(path: Path, logs: Sequence[LogRecord]) -> None:
    rows = [
        (log.ts, log.service, log.severity, log.body, canonical_json(log.attrs), log.trace_id)
        for log in logs
    ]
    _write(path, LOGS_SCHEMA, rows)


def _write(path: Path, schema: pa.Schema, rows: Sequence[tuple[object, ...]]) -> None:
    columns = {name: [row[index] for row in rows] for index, name in enumerate(schema.names)}
    table = pa.Table.from_pydict(columns, schema=schema)
    pq.write_table(table, path, compression="zstd")
