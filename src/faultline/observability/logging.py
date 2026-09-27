"""Structured JSON logs (CLAUDE.md code style).

Every line is one JSON object with an ISO-8601 UTC `timestamp`, `level`, `event`, and the
`investigation_id` and `case_id` bound to the current context. Standard library loggers (httpx, the
provider SDKs) go through the same renderer, so their lines carry the same ids. Secrets are masked
before rendering (`redact_secret_keys`), and exception frames are rendered without their locals.
"""

import logging
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from types import TracebackType
from typing import Any, TextIO

import structlog
from structlog.typing import EventDict, Processor

from faultline.security.redaction import REDACTED, normalize_key, redactor
from faultline.security.sanitize import sanitize

# Provider SDKs and their HTTP stacks.
QUIET_LOGGERS = ("anthropic", "openai", "httpx", "httpx2", "httpcore", "httpcore2", "drain3")


def redact_secret_keys(logger: Any, method_name: str, event_dict: EventDict) -> EventDict:
    """Mask secrets anywhere in the event: values under secret-looking keys, at any depth of nested
    mappings, lists and tuples, and secret-shaped substrings (bearer tokens, URL credentials, `sk-`
    and `hf_` keys) in every string, including the event message.
    """
    del logger, method_name
    redacted: EventDict = _redact(event_dict)
    return redacted


_KEPT_AS_IS = (bool, int, float, BaseException, type, TracebackType)
MAX_DEPTH = 20
LOG_TEXT_MAX_CHARS = 20_000


def _redact(value: Any, depth: int = 0, seen: frozenset[int] = frozenset()) -> Any:
    """Redact an event value. Never raises: a value that cannot be printed is logged as
    `<unprintable TYPE>`, and nesting deeper than `MAX_DEPTH` or a cycle is cut (security review
    of M1 slice 4)."""
    if value is None or isinstance(value, _KEPT_AS_IS):
        return value  # numbers stay numbers; exceptions go to the formatter, which drops locals
    if isinstance(value, str):
        # Last-resort net for secrets and PII in free text, such as a formatted library message.
        return sanitize(value, max_chars=LOG_TEXT_MAX_CHARS).text
    if depth >= MAX_DEPTH or id(value) in seen:
        return f"<{type(value).__name__} not logged: nested too deep or cyclic>"
    inner = seen | {id(value)}
    if isinstance(value, Mapping):
        return {
            key: REDACTED if _secret_key(str(key)) else _redact(item, depth + 1, inner)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, depth + 1, inner) for item in value]
    if isinstance(value, tuple) and hasattr(value, "_fields"):
        # A namedtuple: redact its fields by name and keep its type when it can be rebuilt.
        items = [REDACTED if _secret_key(str(name)) else _redact(item, depth + 1, inner)
                 for name, item in zip(value._fields, value, strict=False)]  # fmt: skip
        try:
            return type(value)(*items)
        except Exception:  # noqa: BLE001  a custom __new__: fall back to a plain tuple
            return tuple(items)
    if isinstance(value, tuple):
        # Keep tuples as tuples: `exc_info` is a (type, value, traceback) tuple.
        return tuple(_redact(item, depth + 1, inner) for item in value)
    try:
        text = str(value)
    except Exception:  # noqa: BLE001  logging must never fail because of a value
        return f"<unprintable {type(value).__name__}>"
    return sanitize(text, max_chars=LOG_TEXT_MAX_CHARS).text


def _secret_key(key: str) -> bool:
    """A key that names a secret, checked like attribute keys (NFKC, invisible characters
    removed, key words ending at a letter boundary, so `input_tokens` is not a secret key)."""
    sensitive = redactor().sensitive_key
    return sensitive is not None and sensitive.search(normalize_key(key)) is not None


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
