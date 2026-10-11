"""Planted secrets and personal data, sent as OTLP logs to the demo's collector (owner's decision 7,
M1 slice 6).

The demo emits no secret, and its collector removes the personal data `emitRawPii` adds to spans
(`transform/redact_sensitive_data` and `redaction` in the traces pipeline), so the recorded
fixtures hold no positive and their blocking test cannot fail. Its logs pipeline has no redaction
processor: records sent to the OTLP receiver reach OpenSearch as sent. This module makes those
records. Values are drawn from a seeded generator at run time, in the categories redaction
version 3 claims to cover; nothing comes from an evaluation split.
"""

import random
import string
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from faultline.security.redaction import luhn_valid

SERVICE: Final = "faultline-planted"
ALNUM: Final = string.ascii_letters + string.digits
BASE64URL: Final = ALNUM + "-_"
UPPER_DIGITS: Final = string.ascii_uppercase + string.digits
# Prose around each value, as an application log line would carry it.
FRAMES: Final = (
    "payment declined for {value}, retrying",
    "config loaded: {value}",
    "request from {value} rejected with 403",
    "exporting with {value} to upstream",
)


@dataclass(frozen=True)
class Planted:
    category: str
    value: str  # the exact text that must never survive redaction
    body: str
    attribute: str  # the attribute key the value is also planted under


def _chars(rng: random.Random, alphabet: str, size: int) -> str:
    return "".join(rng.choice(alphabet) for _ in range(size))


def _card(rng: random.Random) -> str:
    body = rng.choice(["4", "51", "37"]) + _chars(rng, string.digits, 13)
    return body + next(str(d) for d in range(10) if luhn_valid(body + str(d)))


def _email(rng: random.Random) -> str:
    lower = string.ascii_lowercase
    user = f"{_chars(rng, lower, 6)}.{_chars(rng, lower, 7)}"
    return f"{user}@{_chars(rng, lower, 6)}.{rng.choice(['com', 'org', 'net'])}"


def _values(rng: random.Random) -> list[tuple[str, str, str]]:
    """(category, value, attribute key). Keys are neutral: a key that names the secret would be
    masked by key alone, and the value rule would go untested."""
    return [
        ("aws_access_key", "AKIA" + _chars(rng, UPPER_DIGITS, 16), "upstream.key_ref"),
        ("github_token", "ghp_" + _chars(rng, ALNUM, 36), "ci.ref"),
        ("anthropic_key", "sk-ant-api03-" + _chars(rng, BASE64URL, 40), "client.ref"),
        ("huggingface_token", "hf_" + _chars(rng, ALNUM, 34), "model.ref"),
        ("email", _email(rng), "customer.contact"),
        ("card_number", _card(rng), "payment.ref"),
        ("password_assignment", "password=" + _chars(rng, ALNUM, 12), "login.detail"),
    ]


def planted_batch(seed: int, copies: int = 3) -> list[Planted]:
    """`copies` records per category, each with its own value and frame."""
    rng = random.Random(seed)  # noqa: S311 (test data, not a secret)
    batch: list[Planted] = []
    for _ in range(copies):
        for category, value, key in _values(rng):
            frame = rng.choice(FRAMES)
            batch.append(Planted(category, value, frame.format(value=value), key))
    return batch


def otlp_logs(batch: list[Planted], at: datetime, run_id: str) -> dict[str, object]:
    """An OTLP/JSON `ExportLogsServiceRequest` with one record per planted value. `run_id` is an
    attribute of every record, so a test reads back only its own records."""
    nanos = str(int(at.timestamp() * 1_000_000_000))

    def text(value: str) -> dict[str, str]:
        return {"stringValue": value}

    records = [
        {
            "timeUnixNano": nanos,
            "observedTimeUnixNano": nanos,
            "severityNumber": 13,
            "severityText": "WARN",
            "body": text(item.body),
            "attributes": [
                {"key": item.attribute, "value": text(item.value)},
                {"key": "faultline.run_id", "value": text(run_id)},
                {"key": "faultline.category", "value": text(item.category)},
            ],
        }
        for item in batch
    ]
    return {
        "resourceLogs": [
            {
                "resource": {"attributes": [{"key": "service.name", "value": text(SERVICE)}]},
                "scopeLogs": [{"scope": {"name": "faultline.planted"}, "logRecords": records}],
            }
        ]
    }
