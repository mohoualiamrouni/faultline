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
    bound_ids,
    configure_logging,
    get_logger,
    redact_secret_keys,
)
from faultline.security.redaction import REDACTED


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


def test_exception_locals_are_never_rendered(output: io.StringIO) -> None:
    def call_provider() -> None:
        api_key = "sk-live-local-0123456789"
        db_url = "postgresql://user:hunter2@db/x"
        raise RuntimeError(f"connect failed for {db_url} with {api_key}")

    try:
        call_provider()
    except RuntimeError:
        get_logger("faultline.test").exception("failed")
    text = output.getvalue()
    assert "hunter2" not in text
    assert "sk-live-local" not in text
    [line] = lines(output)
    assert all("locals" not in frame for frame in line["exception"][0]["frames"])


def test_secrets_inside_lists_are_masked(output: io.StringIO) -> None:
    requests = [{"api_key": "sk-live-abc12345"}, {"Authorization": "Bearer zzz"}]
    get_logger("faultline.test").info("provider.calls", requests=requests)
    [line] = lines(output)
    assert line["requests"] == [{"api_key": REDACTED}, {"Authorization": REDACTED}]


@pytest.mark.parametrize(
    ("message", "leaked"),
    [
        ("connecting with Authorization: Bearer abc.def-123", "abc.def-123"),
        ("dsn postgresql://faultline:hunter2@db:5432/x", "hunter2"),
        ("key sk-ant-api03-abcdefgh1234 rejected", "sk-ant-api03-abcdefgh1234"),
        ("hub token hf_abcdefgh12345678 expired", "hf_abcdefgh12345678"),
    ],
)
def test_secret_shaped_text_in_stdlib_messages_is_masked(
    output: io.StringIO, message: str, leaked: str
) -> None:
    logging.getLogger("httpx").warning("%s", message)
    assert leaked not in output.getvalue()
    assert REDACTED in lines(output)[0]["event"]


def test_ordinary_text_is_unchanged() -> None:
    event = {"event": "p99 of cart rose from 120 ms to 1.4 s", "tool": "metrics.compare"}
    assert redact_secret_keys(None, "info", dict(event)) == event


@given(secret=st.lists(st.dictionaries(secret_keys, values, min_size=1), min_size=1, max_size=3))
def test_redaction_walks_lists_of_mappings(secret: list[dict[str, str]]) -> None:
    result = redact_secret_keys(None, "info", {"items": secret, "pair": tuple(secret)})
    for masked in (*result["items"], *result["pair"]):
        assert set(masked.values()) == {REDACTED}
    assert isinstance(result["pair"], tuple)
