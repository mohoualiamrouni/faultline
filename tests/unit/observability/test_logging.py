import io
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
import structlog
from hypothesis import given
from hypothesis import strategies as st

from faultline.observability.logging import (
    REDACTED,
    bound_ids,
    configure_logging,
    get_logger,
    redact_secret_keys,
)


@pytest.fixture
def output() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    stream = io.StringIO()
    configure_logging(stream=stream)
    yield stream
    root.handlers, root.level = saved_handlers, saved_level
    structlog.reset_defaults()


def lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_line_is_json_with_bound_ids(output: io.StringIO) -> None:
    with bound_ids("inv-1", case_id="case-7"):
        get_logger("faultline.test").info("tool.called", tool="metrics.compare")
    [line] = lines(output)
    assert line["event"] == "tool.called"
    assert line["level"] == "info"
    assert line["investigation_id"] == "inv-1"
    assert line["case_id"] == "case-7"
    assert line["tool"] == "metrics.compare"


def test_timestamp_is_iso_8601_utc(output: io.StringIO) -> None:
    get_logger("faultline.test").info("tick")
    [line] = lines(output)
    parsed = datetime.fromisoformat(line["timestamp"])
    assert parsed.utcoffset() == UTC.utcoffset(None)


def test_stdlib_logs_are_rendered_with_the_same_ids(output: io.StringIO) -> None:
    with bound_ids("inv-2"):
        logging.getLogger("httpx").warning("retrying %s", "GET /api/v1/query")
    [line] = lines(output)
    assert line["event"] == "retrying GET /api/v1/query"
    assert line["logger"] == "httpx"
    assert line["investigation_id"] == "inv-2"
    assert "case_id" not in line


def test_ids_are_unbound_after_the_block(output: io.StringIO) -> None:
    with bound_ids("inv-3"):
        pass
    get_logger("faultline.test").info("after")
    assert "investigation_id" not in lines(output)[0]


def test_exception_is_structured(output: io.StringIO) -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        get_logger("faultline.test").exception("failed")
    [line] = lines(output)
    assert line["exception"][0]["exc_type"] == "ValueError"


def test_secret_keys_are_masked_in_output(output: io.StringIO) -> None:
    get_logger("faultline.test").info(
        "provider.call", api_key="sk-live-123", headers={"Authorization": "Bearer x"}
    )
    [line] = lines(output)
    assert line["api_key"] == REDACTED
    assert line["headers"]["Authorization"] == REDACTED
    assert "sk-live-123" not in output.getvalue()


secret_keys = st.sampled_from(
    ["api_key", "API-KEY", "hf_token", "webhook_secret", "password", "Authorization", "cookie"]
)
plain_keys = st.sampled_from(["event", "tool", "service", "window", "count"])
values = st.text(min_size=8, max_size=20, alphabet="abcdefghijklmnopqrstuvwxyz0123456789")


@given(
    secret=st.dictionaries(secret_keys, values, min_size=1),
    plain=st.dictionaries(plain_keys, values),
)
def test_redaction_masks_every_secret_and_keeps_the_rest(
    secret: dict[str, str], plain: dict[str, str]
) -> None:
    event = {**plain, "nested": dict(secret), **secret}
    result = redact_secret_keys(None, "info", dict(event))
    for key in secret:
        assert result[key] == REDACTED
        assert result["nested"][key] == REDACTED
    for key, value in plain.items():
        assert result[key] == value
