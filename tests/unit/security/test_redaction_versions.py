"""Released redaction versions are frozen, and replay applies the recorded one (condition 2)."""

import hashlib

import pytest

from faultline.security.redaction import (
    REDACTED,
    REDACTION_VERSION,
    REDACTION_VERSIONS,
    UnknownRedactionVersion,
    redactor,
)
from tests.fixtures import redaction_corpus as corpus

# The output of each released version on the corpus. A change to a released version fails here:
# add a version instead (never edit one), then pin its hash below.
GOLDEN = {
    "1": "d4d4bc62cd400c094aee6cd0c46226ce36e11bb0402185c9cb5acf270e2d6cf7",
    "2": "801619470c8c1604f6c5a3ef2db46446ab06043410def4a9a3df0d13e1c3bfcc",
}
# The definition of each released version: pattern sources, flags, constants, Unicode version.
# Catches an edit the corpus does not exercise (security review of slice 4, finding 6).
DEFINITIONS = {
    "1": "844b662c64e3a4fdbdfb65be6cc745c9221cb90f668e0e846b834b6450e2a249",
    "2": "e734a20711afc9b656f9fe86cd05da0737283cc3b0900e29d1cdadca0629984a",
}


def test_every_released_version_is_pinned() -> None:
    assert set(REDACTION_VERSIONS) == set(GOLDEN)
    assert max(REDACTION_VERSIONS, key=int) == REDACTION_VERSION


@pytest.mark.parametrize("version", sorted(GOLDEN))
def test_released_versions_do_not_change(version: str) -> None:
    assert corpus.output_sha256(REDACTION_VERSIONS[version]) == GOLDEN[version]


@pytest.mark.parametrize("version", sorted(DEFINITIONS))
def test_released_definitions_do_not_change(version: str) -> None:
    definition = REDACTION_VERSIONS[version].definition
    assert hashlib.sha256(definition.encode()).hexdigest() == DEFINITIONS[version]


def test_unknown_version_is_refused() -> None:
    with pytest.raises(UnknownRedactionVersion):
        redactor("9")


def test_version_2_leaks_and_over_masks_what_docs_results_says() -> None:
    """Numbers recorded in docs/RESULTS.md. `opaque-token` is a 32-character random token below
    the 4.5-bit entropy limit (see the corpus module)."""
    rules = REDACTION_VERSIONS["2"]
    assert corpus.leaks(rules) == ["opaque-token"]
    assert corpus.over_masked(rules) == []


def test_version_1_is_the_m0_behavior() -> None:
    rules = REDACTION_VERSIONS["1"]
    assert "card-plain" in corpus.leaks(rules)
    assert corpus.over_masked(rules) == ["keep-11", "keep-14"]  # max_tokens, input_tokens


def test_emit_raw_pii_attributes_redacted() -> None:
    """The three attributes the demo's checkout emits with `emitRawPii` (src/checkout/main.go)."""
    attrs = redactor().attrs(
        {"user.email": "bob@example.org", "demo.payment.card_number": "4111111111111111",
         "demo.payment.card_cvv": "123", "app.order.id": "o-1"}
    )  # fmt: skip
    assert attrs == {"user.email": REDACTED, "demo.payment.card_number": REDACTED,
                     "demo.payment.card_cvv": REDACTED, "app.order.id": "o-1"}  # fmt: skip


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("4111111111111", False),  # 13 digits, Luhn-invalid
        ("4222222222222", True),  # 13 digits, Luhn-valid Visa
        ("411111111111111111", False),  # 18 digits: not a card length
        ("4111111111111111", True),
        ("1790510400123", False),  # epoch milliseconds: first digit 1 is no issuer
        ("x4111111111111111", False),  # inside an identifier
        ("4111-1111-1111-1111", True),
        ("4111.1111.1111.1111", True),
    ],
)
def test_card_boundaries(text: str, masked: bool) -> None:
    assert ("[CARD]" in redactor("2").text(text)) is masked


@pytest.mark.parametrize(
    ("key", "masked"),
    [("password", True), ("userPassword", True), ("db_password", True), ("pwd", True),
     ("api-key", True), ("card_cvv", True), ("user.email", True), ("Authorization", True),
     ("input_tokens", False), ("tokenizer", False), ("classname", False), ("passwordHash", False)],
)  # fmt: skip
def test_sensitive_key_boundaries(key: str, masked: bool) -> None:
    assert (redactor("2").value(key, "v") == REDACTED) is masked


def test_tokens_below_twenty_characters_are_kept() -> None:
    nineteen, twenty = "aB3dE5fG7hJ9kL1mN2p", "aB3dE5fG7hJ9kL1mN2pQ"
    assert redactor("2").text(f"t {nineteen}") == f"t {nineteen}"
    assert len(twenty) == 20
