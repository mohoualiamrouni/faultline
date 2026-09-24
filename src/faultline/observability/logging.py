"""Structured JSON logs (CLAUDE.md code style).

Every line is one JSON object with an ISO-8601 UTC `timestamp`, `level`, `event`, and the
`investigation_id` and `case_id` bound to the current context. Standard library loggers (httpx, the
provider SDKs) go through the same renderer, so their lines carry the same ids. Values under
secret-looking keys are masked before rendering.
"""

import logging
import re
import sys
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from typing import Any, TextIO

import structlog
from structlog.typing import EventDict, Processor

REDACTED = "[REDACTED]"
_SECRET_KEY = re.compile(
    r"(api[_-]?key|token|secret|password|passwd|authorization|cookie|credential)", re.IGNORECASE
)


def redact_secret_keys(logger: Any, method_name: str, event_dict: EventDict) -> EventDict:
    """Mask the value of every key that names a secret, at any depth of nested mappings."""
    del logger, method_name
    return _redact(event_dict)


def _redact(mapping: MutableMapping[str, Any]) -> EventDict:
    for key, value in mapping.items():
        if _SECRET_KEY.search(str(key)):
            mapping[key] = REDACTED
        elif isinstance(value, MutableMapping):
            mapping[key] = _redact(dict(value))
    return dict(mapping)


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
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
    )
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)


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
