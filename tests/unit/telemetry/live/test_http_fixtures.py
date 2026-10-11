"""The HTTP fixtures recorded on the demo (M1 slice 6 demo session): no raw PII, and every
recorded response parses.

Owner's instruction, 2026-09-27: the demo ran with `emitRawPii` on, which makes checkout and
payment put `user.email`, `demo.payment.card_number` and `demo.payment.card_cvv` on their spans.
The demo's collector deletes the e-mail and the CVV and keeps the card's last four digits; the
recorder also applies redaction version 3 to free text. This test guards what is committed: if
either layer changes, it fails before raw values enter git. It proves nothing about redaction,
because no positive reaches the backends (owner's decision 7, 2026-10-11): that proof is
`tests/live/test_planted_pii_demo.py`, with planted values sent through the collector.
"""

import gzip
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from faultline.security.host_attributes import scrub_host_attributes
from faultline.security.redaction import luhn_valid
from faultline.telemetry.live.jaeger import parse_spans
from faultline.telemetry.live.opensearch import parse_page
from faultline.telemetry.live.prometheus import parse_matrix

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "http"
RECORDINGS = (
    sorted(path for path in FIXTURES.iterdir() if path.is_dir()) if FIXTURES.exists() else []
)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
DIGIT_RUN = re.compile(r"\d(?:[ -]?\d){12,18}")
# Kernel build and CPU vendor of the recording machine, as they appeared before scrubbing.
HOST_TEXT = re.compile(r"microsoft-standard|WSL2|Qualcomm", re.IGNORECASE)
MASKED_CARD = re.compile(r"(\*{4}-){3}\d{4}|\[REDACTED\]|\[CARD\]")


def walk(value: Any, key: str = "") -> Iterator[tuple[str, Any]]:
    """Every (key, scalar) pair; OTLP attributes are read as their key and value."""
    if isinstance(value, dict):
        if isinstance(value.get("key"), str) and isinstance(value.get("value"), dict):
            for inner in value["value"].values():
                yield from walk(inner, value["key"])
            return
        for k, v in value.items():
            yield from walk(v, str(k))
    elif isinstance(value, list):
        for item in value:
            yield from walk(item, key)
    else:
        yield key, value


def exchanges(recording: Path) -> list[dict[str, Any]]:
    """The committed copy is gzipped and trimmed (manifest `trimmed_for_git`); the full
    recording, kept out of git, is plain JSON and passes the same tests."""
    packed = recording / "exchanges.json.gz"
    text = (
        gzip.decompress(packed.read_bytes()).decode()
        if packed.exists()
        else ((recording / "exchanges.json").read_text())
    )
    loaded: list[dict[str, Any]] = json.loads(text)
    return loaded


def test_there_is_a_recording() -> None:
    assert RECORDINGS, "no recording under tests/fixtures/http"


@pytest.mark.parametrize("recording", RECORDINGS, ids=lambda p: p.name)
def test_no_raw_pii_in_the_recording(recording: Path) -> None:
    pairs = [pair for exchange in exchanges(recording) for pair in walk(exchange["response"])]
    changes = json.loads((recording / "changes.json").read_text())
    pairs += [pair for change in changes for pair in walk(change)]
    text_values = [(key, value) for key, value in pairs if isinstance(value, str)]
    assert not [v for _, v in text_values if EMAIL.search(v)], "an e-mail address is recorded"
    assert not [k for k, _ in pairs if "card_cvv" in k], "a card CVV is recorded"
    for key, value in text_values:
        if "card_number" in key:
            assert MASKED_CARD.fullmatch(value), "an unmasked card number is recorded"
        for run in DIGIT_RUN.findall(value):
            digits = re.sub(r"\D", "", run)
            if "card" in key:
                assert not luhn_valid(digits), "a Luhn-valid number is recorded in a card field"


@pytest.mark.parametrize("recording", RECORDINGS, ids=lambda p: p.name)
def test_every_recorded_response_parses(recording: Path) -> None:
    parsed = {"prometheus": 0, "jaeger": 0, "opensearch": 0}
    for exchange in exchanges(recording):
        if exchange["status"] != 200:
            continue
        path, body = exchange["path"], exchange["response"]
        if path.endswith("/api/v1/query_range"):
            parse_matrix(body)
            parsed["prometheus"] += 1
        elif "/api/v3/traces" in path:
            parse_spans(body)
            parsed["jaeger"] += 1
        elif path == "/_search":
            parse_page(body)
            parsed["opensearch"] += 1
    assert all(parsed.values()), parsed


@pytest.mark.parametrize("recording", RECORDINGS, ids=lambda p: p.name)
def test_no_host_identifying_value_in_the_recording(recording: Path) -> None:
    """Recordings are scrubbed before they are written (slice 6 demo session review, finding 1)."""
    for exchange in exchanges(recording):
        response = exchange["response"]
        assert scrub_host_attributes(response) == response, "a host attribute is recorded"
        assert not HOST_TEXT.search(json.dumps(response)), "host-identifying text is recorded"
