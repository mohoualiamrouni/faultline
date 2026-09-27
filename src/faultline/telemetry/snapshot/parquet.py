"""Parquet files of a snapshot, with the SPEC 5.5 columns. The only module that imports pyarrow.

pyarrow ships no type information, so it stays behind these typed functions (mypy override in
`pyproject.toml`). Writing is deterministic: the same rows in the same order give the same bytes
with the same pyarrow version (checked by `test_snapshot_format.py`). The pyarrow version is part
of the file (`created_by`), and `meta.json` records it. Callers pass rows in canonical order.

Reading works on bytes already verified against the manifest, never on a path: the row count is
checked from the footer before any data is decoded, then the schema must equal the expected one
exactly, so a crafted file cannot smuggle extra columns or other types into DuckDB (security
review of slice 2, findings 2 and 3).
"""

import io
import json
from collections.abc import Sequence
from typing import Any, Final

import pyarrow as pa
import pyarrow.parquet as pq

from faultline.domain.errors import SnapshotError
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


# Row caps per file, far above a 2 h 30 min recording of the demo; slice 7 measures real counts.
MAX_ROWS: Final = {"metrics": 2_000_000, "traces": 2_000_000, "logs": 2_000_000}
SCHEMAS: Final = {"metrics": METRICS_SCHEMA, "traces": TRACES_SCHEMA, "logs": LOGS_SCHEMA}

ArrowTable = Any  # pyarrow.Table; untyped outside this module on purpose


def metrics_bytes(series: Sequence[Series]) -> bytes:
    rows = [
        (point.ts, entry.metric, entry.service, "{}", point.value)
        for entry in series
        for point in entry.points
    ]
    return _encode(METRICS_SCHEMA, rows)


def traces_bytes(spans: Sequence[SpanRecord]) -> bytes:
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
    return _encode(TRACES_SCHEMA, rows)


def logs_bytes(logs: Sequence[LogRecord]) -> bytes:
    rows = [
        (log.ts, log.service, log.severity, log.body, canonical_json(log.attrs), log.trace_id)
        for log in logs
    ]
    return _encode(LOGS_SCHEMA, rows)


def read_checked(data: bytes, kind: str, name: str) -> ArrowTable:
    """The table in verified Parquet bytes, or `SnapshotError` naming only the file."""
    try:
        rows = pq.read_metadata(pa.BufferReader(data)).num_rows
        if rows > MAX_ROWS[kind]:
            raise SnapshotError(f"{name} has more than {MAX_ROWS[kind]} rows")
        table = pq.read_table(pa.BufferReader(data))
    except SnapshotError:
        raise
    except Exception as error:
        raise SnapshotError(f"{name} is not a readable Parquet file") from error
    if not table.schema.equals(SCHEMAS[kind]):
        raise SnapshotError(f"{name} does not have the expected columns and types")
    return table


def _encode(schema: pa.Schema, rows: Sequence[tuple[object, ...]]) -> bytes:
    columns = {name: [row[index] for row in rows] for index, name in enumerate(schema.names)}
    table = pa.Table.from_pydict(columns, schema=schema)
    buffer = io.BytesIO()
    pq.write_table(table, buffer, compression="zstd")
    return buffer.getvalue()
