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
# add a version instead (never edit one), then pin its hash below. `GOLDEN` covers the categories
# of version 3's pre-registration and has not changed since. Each category added later gets its
# own pins in `GOLDEN_ADDED` (`corpus.ADDED_AFTER_VERSION_3`, version 4 backlog in
# docs/RESULTS.md), so adding one never re-pins another (eval audit, 2026-10-17).
GOLDEN = {
    "1": "294480c677b5243ed70041c47ef50bf0bc32f895cb7f959165e4b02cd8925aa1",
    "2": "9c6f3bfe904e463001b4161ebcd1c9b460c06fc332b1cd4f8c90f8bf048cd583",
    "3": "d152a212ac336605a217409c5ac66ae40036417eb3d0c44c4269dd7c9b168148",
}
GOLDEN_ADDED = {
    "hashed-email": {
        "1": "f9189d5c0137b12c24546588968845480eb052bf7f965d523c660796b3c2c548",
        "2": "c33969a26420df241f4a09e351766294d2d77d9ff922a6b4c3ffc5eab1e83fd5",
        "3": "c33969a26420df241f4a09e351766294d2d77d9ff922a6b4c3ffc5eab1e83fd5",
    },
    "hash-key-not-personal": {
        "1": "3151126d9a31646a065bc72f4496b775ede7b06461c3bd976df29027b766773b",
        "2": "3151126d9a31646a065bc72f4496b775ede7b06461c3bd976df29027b766773b",
        "3": "3151126d9a31646a065bc72f4496b775ede7b06461c3bd976df29027b766773b",
    },
}
# The evaluation corpora whose tables docs/RESULTS.md publishes, as measured: every released
# version's whole output on each (checked against the corpus of commit 7f3ba3f, 2026-10-18).
GOLDEN_EVAL = {
    corpus.EVAL_SEED_DRAFT: {
        "1": "153b7b38b5bf43c3e06a4d99984f2565ad20b57d1f1effe69ce7aa0e02104c8e",
        "2": "28b37ddf26276c05779d166505fe2c0b3fdb8a210c8e8c426f34eb956916109d",
        "3": "48028057cc9cc41c570940db110427442b4040ea2d862580e46f35e164a2452a",
    },
    corpus.EVAL_SEED: {
        "1": "e7235ca29fcb59c4fc7a41620e2b6b199d127837f975b63104f9e79bb608442a",
        "2": "92b8960c9d13b200749bfb3a076c13c0486462174186372306301ea6a3de9f42",
        "3": "640ed31cb7c4ead5c15a8170bca6e23548795ca6ff9dd74fd6ddce615b2e4b64",
    },
}
# The definition of each released version: pattern sources, flags, constants, Unicode version.
# Catches an edit the corpus does not exercise (security review of slice 4, finding 6).
DEFINITIONS = {
    "1": "844b662c64e3a4fdbdfb65be6cc745c9221cb90f668e0e846b834b6450e2a249",
    "2": "e734a20711afc9b656f9fe86cd05da0737283cc3b0900e29d1cdadca0629984a",
    "3": "dc2a304ce6ff778dbe8e694ddb9b28b3c94fcca0f7a691942048b0bcac954684",
}


def test_every_released_version_is_pinned() -> None:
    assert set(REDACTION_VERSIONS) == set(GOLDEN)
    assert max(REDACTION_VERSIONS, key=int) == REDACTION_VERSION


@pytest.mark.parametrize("version", sorted(GOLDEN))
def test_released_versions_do_not_change(version: str) -> None:
    rules = REDACTION_VERSIONS[version]
    assert corpus.output_sha256(rules) == GOLDEN[version]
    assert {c: corpus.output_sha256(rules, c) for c in GOLDEN_ADDED} == {
        c: pins[version] for c, pins in GOLDEN_ADDED.items()
    }


def test_every_added_category_is_pinned() -> None:
    assert set(GOLDEN_ADDED) == corpus.ADDED_AFTER_VERSION_3
    assert set(corpus.categories().values()) >= corpus.ADDED_AFTER_VERSION_3  # development


@pytest.mark.parametrize("seed", sorted(GOLDEN_EVAL))
def test_the_published_evaluation_corpora_do_not_change(seed: str) -> None:
    """The published evaluation tables reproduce byte for byte: categories added later are not
    in these corpora, and every released version's output on them is pinned."""
    try:
        corpus.use_corpus(seed)
        measured = set(corpus.categories().values())
        hashes = {v: corpus.output_sha256(rules) for v, rules in REDACTION_VERSIONS.items()}
    finally:
        corpus.use_corpus(corpus.DEV_SEED)
    assert not measured & corpus.ADDED_AFTER_VERSION_3
    assert hashes == GOLDEN_EVAL[seed]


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
          "card-dashed": 200, "email-idn": 200, "attr-sensitive-key": 200,
          "hex-after-key-word": 167, "short-token-in-context": 167, "password-shapes": 133,
          "token-counter": 330, "hashed-email": 200},
    "2": {"key-glpat": 171, "pem-block": 80, "high-entropy-20-64": 54, "hex-32": 200,
          "hex-40": 200, "hex-64": 200, "email-idn": 200, "hex-after-key-word": 167,
          "short-token-in-context": 164, "password-shapes": 133, "hash-base64": 330,
          "uuid-digits-only": 30, "identifier-acronym": 1, "value-position-plain": 1,
          "digest-bare-base64": 57, "hashed-email": 140},
    "3": {"high-entropy-20-64": 54, "hex-32": 200, "hex-40": 200, "hex-64": 200,
          "email-idn": 200, "short-token-in-context": 1, "uuid-digits-only": 30,
          "identifier-acronym": 1, "word-then-value": 82, "value-position-plain": 1,
          "hashed-email": 140},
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
