"""Structured JSON logs (CLAUDE.md code style).

Every line is one JSON object with an ISO-8601 UTC `timestamp`, `level`, `event`, and the
`investigation_id` and `case_id` bound to the current context. Standard library loggers (httpx, the
provider SDKs) go through the same renderer, so their lines carry the same ids. Secrets are masked
before rendering (`redact_secret_keys`), and exception frames are rendered without their locals.
"""

import logging
import re
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, TextIO

import structlog
from structlog.typing import EventDict, Processor

from faultline.security.redaction import REDACTED, redact_secrets

# Provider SDKs and their HTTP stacks.
QUIET_LOGGERS = ("anthropic", "openai", "httpx", "httpx2", "httpcore", "httpcore2")
_SECRET_KEY = re.compile(
    r"(api[_-]?key|token|secret|password|passwd|authorization|cookie|credential)", re.IGNORECASE
)


def redact_secret_keys(logger: Any, method_name: str, event_dict: EventDict) -> EventDict:
    """Mask secrets anywhere in the event: values under secret-looking keys, at any depth of nested
    mappings, lists and tuples, and secret-shaped substrings (bearer tokens, URL credentials, `sk-`
    and `hf_` keys) in every string, including the event message.
    """
    del logger, method_name
    redacted: EventDict = _redact(event_dict)
    return redacted


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: REDACTED if _SECRET_KEY.search(str(key)) else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, tuple) and not hasattr(value, "_fields"):
        # Keep tuples as tuples: `exc_info` is a (type, value, traceback) tuple.
        return tuple(_redact(item) for item in value)
    if isinstance(value, str):
        # Last-resort net for secrets in free text, such as a formatted standard library message.
        return redact_secrets(value)
    return value


def _shared_processors() -> list[Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        redact_secret_keys,
    ]


def configure_logging(level: int | str = logging.INFO, stream: TextIO | None = None) -> None:
    """Route structlog and standard library logging to one JSON handler on `stream` (stdout)."""
    shared = _shared_processors()
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            # Frame locals would carry secrets past redaction, so they are never rendered.
            structlog.processors.ExceptionRenderer(
                structlog.tracebacks.ExceptionDictTransformer(show_locals=False)
            ),
            # Again after rendering the exception: its messages are new strings.
            redact_secret_keys,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
    )
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    for name in QUIET_LOGGERS:
        # At DEBUG these log request bodies, which hold prompt text. WARNING whatever `level` is.
        logging.getLogger(name).setLevel(logging.WARNING)


@contextmanager
def bound_ids(investigation_id: str, case_id: str | None = None) -> Iterator[None]:
    """Attach `investigation_id` (and `case_id` when evaluating a case) to every log line inside."""
    ids = {"investigation_id": investigation_id}
    if case_id is not None:
        ids["case_id"] = case_id
    with structlog.contextvars.bound_contextvars(**ids):
        yield


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.stdlib.get_logger(name)
    return logger
