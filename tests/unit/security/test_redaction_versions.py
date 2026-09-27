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
    "1": "1e7acdb6365e8b2f8fed1ab602df177e7cf4557ba998475dcb092c138f2e749d",
    "2": "ec9d8739c061b04f144964689359a1d5542cb78d87769bf0c074df79cc3cfa02",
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


# Failures per corpus category (leaks for positives, changes for negatives): the numbers in
# docs/RESULTS.md, with their intervals there. Categories not listed have 0.
FAILURES = {
    "1": {"key-glpat": 200, "pem-block": 200, "high-entropy-20-64": 200, "hex-32": 200,
          "hex-40": 200, "hex-64": 200, "card-plain": 200, "card-spaced": 200,
          "card-dashed": 200, "email-idn": 200, "attr-sensitive-key": 200, "token-counter": 330},
    "2": {"key-glpat": 171, "pem-block": 80, "high-entropy-20-64": 54, "hex-32": 200,
          "hex-40": 200, "hex-64": 200, "email-idn": 200, "hash-base64": 330,
          "uuid-digits-only": 30},
}  # fmt: skip


@pytest.mark.parametrize("version", sorted(FAILURES))
def test_failures_per_category_are_what_docs_results_says(version: str) -> None:
    measured = corpus.rates(REDACTION_VERSIONS[version])
    assert {category: bad for category, (bad, _) in measured.items() if bad} == FAILURES[version]
    # Every category has at least 200 cases, except the distinct real demo lines (n = 10).
    assert all(
        total >= corpus.PER_CATEGORY for c, (_, total) in measured.items() if c != "demo-line"
    )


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


@pytest.mark.parametrize("key", ["token", "secret", "api_key", "password", "authorization"])
def test_hex_under_a_secret_key_is_masked_by_the_key_rule(key: str) -> None:
    """Owner's review of slice 4: the value rule keeps hexadecimal tokens (trace ids, hashes), so
    a hexadecimal secret is caught only by its key. Both the `key=value` text form and the
    attribute form must mask it."""
    value = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    rules = redactor("2")
    assert rules.text(f"trace 4bf92f3577b34da6a3ce929d0e0e4736 {value}").endswith(value)
    assert value not in rules.text(f"{key}={value}")
    assert value not in rules.text(f'{{"{key}": "{value}"}}')
    assert rules.attrs({key: value}) == {key: REDACTED}


@pytest.mark.parametrize(
    "text",
    [
        '{\\"password\\":\\"hunter2abc\\"}',  # JSON-escaped
        "GET /reset?to=alice.martin%40example.com",  # percent-encoded address
        "card 4111.1111.1111.1111 ok",  # dotted card
        "items 4111 1111 1111 1111 500",  # card next to other digits
        "payment failed cvv=731",
        '{"card_cvv": 482}',
    ],
)
def test_shapes_found_by_the_slice_4_review_are_masked(text: str) -> None:
    out = redactor("2").text(text)
    for secret in ("hunter2abc", "alice.martin", "4111", "731", "482"):
        assert secret not in out
