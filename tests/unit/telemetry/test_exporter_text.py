"""Text a snapshot stores gives the tools the same result as the raw text (M1 slice 7).

The exporter stores `stored_text` (sanitized, redacted, never cut); the tools clean what they read
(`digests.clean`, `traces._attrs_json`). Parity needs cleaning the stored text to equal cleaning
the raw text, on the redaction corpus, on the log lines and span attributes recorded on the demo,
on long bodies, and on generated text.
"""

import gzip
import json
from pathlib import Path
from typing import Literal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.security.redaction import REDACTION_VERSION, redactor
from faultline.telemetry.live.jaeger import parse_spans
from faultline.telemetry.live.opensearch import parse_page
from faultline.telemetry.snapshot.exporter import stored_attrs, stored_text
from faultline.tools.catalog.traces import _attrs_json
from faultline.tools.digests import clean
from tests.fixtures.redaction_corpus import negatives, positives

RULES = redactor()
RECORDING = Path(__file__).resolve().parents[2] / "fixtures" / "http" / "demo-3.1.0-2026-10-10"


def _recorded() -> tuple[list[str], list[dict[str, str]]]:
    exchanges = json.loads(gzip.decompress((RECORDING / "exchanges.json.gz").read_bytes()))
    texts: list[str] = []
    attrs: list[dict[str, str]] = []
    for exchange in exchanges:
        if exchange["status"] != 200:
            continue
        if exchange["path"] == "/_search":
            for record, _ in parse_page(exchange["response"])[0]:
                texts.append(record.body)
                attrs.append(record.attrs)
        elif "/api/v3/traces" in exchange["path"]:
            for span in parse_spans(exchange["response"]):
                texts.append(span.operation)
                attrs.append(span.attrs)
    return texts, attrs


CORPUS = positives() + negatives()
TEXTS = [case.text for case in CORPUS if case.text]
ATTRS = [dict(case.attrs) for case in CORPUS if case.attrs]
RECORDED_TEXTS, RECORDED_ATTRS = _recorded()


def test_cleaning_stored_text_equals_cleaning_raw_text() -> None:
    texts = TEXTS + RECORDED_TEXTS
    texts += [text * 40 for text in texts[:200]]  # longer than the cleaning's first cut
    assert len(texts) > 5000
    different = [
        text for text in texts if clean(stored_text(text, RULES), RULES) != clean(text, RULES)
    ]
    assert not different


def test_stored_attributes_render_as_raw_ones() -> None:
    maps = ATTRS + RECORDED_ATTRS
    assert len(maps) > 500
    different = [
        a for a in maps if _attrs_json(stored_attrs(a, RULES), RULES) != _attrs_json(a, RULES)
    ]
    assert not different


def test_stored_text_is_redacted_and_not_cut() -> None:
    secret_line = next(case.text for case in positives() if case.text and case.category != "pem")
    assert stored_text(secret_line, RULES) != secret_line
    long = "x " * 20_000
    assert stored_text(long, RULES) == long


@given(st.text(max_size=300))
def test_any_text(text: str) -> None:
    assert clean(stored_text(text, RULES), RULES) == clean(text, RULES)


# Unassigned code points (Cn) are left out of generated keys under redaction version 3 only:
# tag characters inside a sensitive key are its known divergence
# (`test_a_tag_character_inside_a_sensitive_key_redacts_the_same_in_both_modes`, strict xfail).
# Once a later version is current, the exclusion lifts by itself, so the property test checks
# that version 4 fixed the whole class, not only the one example.
EXCLUDED_KEY_CATEGORIES: tuple[Literal["Cs", "Cn"], ...] = (
    ("Cs", "Cn") if REDACTION_VERSION == "3" else ("Cs",)
)
KEYS = st.text(st.characters(exclude_categories=EXCLUDED_KEY_CATEGORIES), max_size=30)


@given(st.dictionaries(KEYS, st.text(max_size=80), max_size=6))
def test_any_attributes(attrs: dict[str, str]) -> None:
    assert _attrs_json(stored_attrs(attrs, RULES), RULES) == _attrs_json(attrs, RULES)


def test_colliding_keys_keep_the_same_value_in_both_modes() -> None:
    """Security review of slice 7, finding 4: "a\u200b" and "a" clean to the same key."""
    attrs = {"a\u200b": "one", "a": "two"}
    assert _attrs_json(stored_attrs(attrs, RULES), RULES) == _attrs_json(attrs, RULES)


@pytest.mark.xfail(
    strict=True,
    reason="security review of slice 7, finding 3: `normalize_key` keeps unassigned tag code"
    " points that `sanitize` removes, so the sensitive-key rule sees another key live than on"
    " replay; redaction version 4 normalizes the key first, the same way in both modes",
)
def test_a_tag_character_inside_a_sensitive_key_redacts_the_same_in_both_modes() -> None:
    attrs = {"pass\U000e0002word": "hunter2"}
    live = _attrs_json(attrs, RULES)
    replay = _attrs_json(stored_attrs(attrs, RULES), RULES)
    assert live == replay
    assert "hunter2" not in json.dumps([live, replay])


def test_the_key_exclusion_belongs_to_version_3_only() -> None:
    """The Cn exclusion above and the strict xfail are one decision: a later version must bring
    unassigned code points back into the generated keys."""
    if REDACTION_VERSION == "3":
        assert "Cn" in EXCLUDED_KEY_CATEGORIES
    else:
        assert EXCLUDED_KEY_CATEGORIES == ("Cs",)
