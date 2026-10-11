"""Redaction runs in linear time (security review of slice 4, finding 1), with version 1's output
unchanged: the linear rewrite of the M0 `key=value` and e-mail rules is compared with the original
expressions, which are only used here, on inputs short enough for them to finish."""

import re
import time

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from faultline.security.redaction import REDACTED, REDACTION_VERSIONS, redact_pii, redact_secrets

PEM_BEGIN = "-----" + "BEGIN"  # split so the private key hook does not fire
_START = r"(?<![A-Za-z0-9])"
_WORDS = r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)"
M0_KEY_VALUE = re.compile(
    rf"(?i){_START}([A-Za-z0-9_.-]*{_WORDS}[A-Za-z0-9_.-]*[\"']?\s*[=:]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s\"',;&]+)"
)
M0_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
M0_BEFORE = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+"), rf"\1 {REDACTED}"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), f"://{REDACTED}@"),
)


def m0_key_values(text: str) -> str:
    for pattern, replacement in M0_BEFORE:
        text = pattern.sub(replacement, text)
    return M0_KEY_VALUE.sub(rf"\1{REDACTED}", text)


key_value_text = st.text(alphabet="abtokenpasswdsecretAPIkey_.-=: \"'x0,;&", max_size=40)
email_text = st.text(alphabet="ab.x@-_%+1 c.om", max_size=40)


@settings(max_examples=3000)
@given(key_value_text)
def test_key_value_rule_matches_m0(text: str) -> None:
    assert redact_secrets(text) == _m0_secrets(text)


def _m0_secrets(text: str) -> str:
    from faultline.security import redaction

    text = m0_key_values(text)
    for pattern, replacement in redaction._PROVIDER_KEYS:
        text = pattern.sub(replacement, text)
    return text


@settings(max_examples=3000)
@given(email_text)
def test_email_rule_matches_m0(text: str) -> None:
    assert redact_pii(text) == M0_EMAIL.sub("[EMAIL]", text)


HOSTILE = [
    "token." * 20_000,
    "a." * 50_000,
    "x@" + "a1." * 30_000,
    "2 " * 50_000,
    "://a:" * 20_000,
    "password" * 12_000,
    "a%40" * 25_000,
    "token " * 16_000,  # version 3: a secret word followed by a space, over and over
    "api key aB3" * 9_000,
    f"{PEM_BEGIN} RSA PRIVATE KEY-----" * 3_000,  # BEGIN lines with no END
    "aB3dE5fG7h" * 10_000,  # one 100 KB token for the shape rule
    f"{PEM_BEGIN} PRIVATE KEY-----\n" + "A" * 20 + "\n-----END PUBLIC KEY-----" * 2_000,
    "password\n" * 12_000,
    "credentials a:" * 7_000,
]


@pytest.mark.parametrize("version", sorted(REDACTION_VERSIONS))
@pytest.mark.parametrize("text", HOSTILE, ids=lambda text: repr(text[:8]))
def test_hostile_input_of_100_kb_is_redacted_quickly(version: str, text: str) -> None:
    started = time.perf_counter()
    REDACTION_VERSIONS[version].text(text)
    assert time.perf_counter() - started < 2.0


GROWTH_SHAPES = [
    f"{PEM_BEGIN} PRIVATE KEY-----",  # quadratic in the version 3 draft (security re-review)
    f"{PEM_BEGIN} RSA PRIVATE KEY-----\n" + "A" * 20 + "\n",
    "password S3cr3t!Pass ",
    "auth " + "a1" * 10 + " ",
]


@pytest.mark.parametrize("version", sorted(REDACTION_VERSIONS))
@pytest.mark.parametrize("unit", GROWTH_SHAPES, ids=lambda unit: repr(unit[:8]))
def test_time_grows_linearly_from_100_kb_to_1_mb(version: str, unit: str) -> None:
    """Ten times the input may take at most twenty times as long (quadratic would be a hundred)."""
    rules = REDACTION_VERSIONS[version]

    def seconds(size: int) -> float:
        text = unit * (size // len(unit))
        started = time.perf_counter()
        rules.text(text)
        return time.perf_counter() - started

    # Both sizes keep their best of three: one machine stall made a single 1 MB timing take 1.5 s
    # against a bound of 0.5 s (2026-10-11, the demo running). Super-linear time is slow on every
    # attempt, so the best of three still catches it; a fast first attempt stops early.
    small = min(seconds(100_000) for _ in range(3))
    bound = max(20 * small, 0.5)
    large = seconds(1_000_000)
    for _ in range(2):
        if large < bound:
            break
        large = min(large, seconds(1_000_000))
    assert large < bound
