"""The redaction test corpus (M1 plan, condition 4), generated, never committed as data.

SecretBench's data needs a signed agreement (M1 plan, condition 4), so the corpus is built here,
deterministically (no clock, no randomness), at least `PER_CATEGORY` cases per category (owner's
review of slice 4: a rate without an interval supports no conclusion, and 26 cases give intervals
up to 18 points wide).

Positives, each a secret planted in a line shaped like the demo's log messages: provider keys with
known prefixes (`sk-ant-`, `hf_`, `ghp_`, `AKIA`, `xox`, `glpat-`), JWTs, Bearer and Basic
headers, URLs with credentials, PEM private key blocks, high-entropy tokens of 20 to 64
characters, bare hexadecimal secrets of 32, 40 and 64 characters, card numbers in three formats,
and e-mail addresses (ASCII and internationalized). Hexadecimal and IDN leaks are expected by
design; they are counted, not hidden.

Negatives, values an investigation must keep: trace and span ids, hashes, UUIDs, epoch times in
seconds, milliseconds and nanoseconds, IPv4 and IPv6 addresses, versions and image tags, pod
names, ULIDs and evidence ids, and real messages from the pinned demo source (3.1.0).

Secrets are assembled at run time from a prefix and deterministic characters, so the repository
holds no string a secret scanner would flag.

`python -m tests.fixtures.redaction_corpus` prints, per version and category, the count, the rate
and its 95 percent Wilson interval: the table in docs/RESULTS.md.
"""

import hashlib
import string
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache, partial
from typing import Final

from faultline.evals.stats import wilson_interval
from faultline.security.redaction import REDACTION_VERSIONS, Redactor, luhn_valid

PER_CATEGORY: Final = 200
NEGATIVE_PER_CATEGORY: Final = 330  # more negatives than positives in total
UPPER_DIGITS = string.ascii_uppercase + string.digits
ALNUM = string.ascii_letters + string.digits
BASE64URL = ALNUM + "-_"
BASE64 = ALNUM + "+/"
HEX = "0123456789abcdef"


@dataclass(frozen=True)
class Case:
    category: str
    name: str
    text: str = ""
    attrs: dict[str, str] = field(default_factory=dict)
    secrets: tuple[str, ...] = ()  # substrings that must not survive; empty for a negative


def chars(seed: str, alphabet: str, length: int) -> str:
    """Deterministic pseudo-random characters from `alphabet`."""
    out: list[str] = []
    counter = 0
    while len(out) < length:
        digest = hashlib.sha256(f"{seed}:{counter}".encode()).digest()
        out.extend(alphabet[byte % len(alphabet)] for byte in digest)
        counter += 1
    return "".join(out[:length])


def number(seed: str, low: int, high: int) -> int:
    """A deterministic integer in [low, high]."""
    value = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:8], "big")
    return low + value % (high - low + 1)


def card(prefix: str, length: int, seed: str) -> str:
    """A Luhn-valid card number with the given issuer prefix and length."""
    body = prefix + "".join(str(int(c, 16) % 10) for c in hashlib.sha256(seed.encode()).hexdigest())
    body = body[: length - 1]
    check = next(str(d) for d in range(10) if luhn_valid(body + str(d)))
    return body + check


LINES: Final = (  # demo-shaped carriers for a planted value
    "Charge request received. value {x}",
    "Error creating flagd provider: {x}",
    "Database connection established with {x}",
    "sending to postProcessor {x}",
    "failed to begin lock contention transaction {x}",
    "order confirmation email sent {x} ok",
)


def planted(category: str, index: int, secret: str, *, line: str | None = None) -> Case:
    template = line or LINES[index % len(LINES)]
    return Case(category, f"{category}-{index}", template.format(x=secret), secrets=(secret,))


def _planted_key(category: str, make_key: Callable[[int], str], index: int) -> Case:
    return planted(category, index, make_key(index))


def _planted_hex(category: str, length: int, index: int) -> Case:
    return planted(category, index, chars(f"{category}{index}", HEX, length))


def _generate(category: str, make: Callable[[int], Case], size: int = PER_CATEGORY) -> list[Case]:
    return [make(i) for i in range(size)]


def _pem(i: int) -> Case:
    kind = ("RSA PRIVATE KEY", "EC PRIVATE KEY", "OPENSSH PRIVATE KEY", "PRIVATE KEY")[i % 4]
    body = [chars(f"pem{i}:{row}", BASE64, 64) for row in range(number(f"pemrows{i}", 2, 6))]
    body.append(chars(f"pemlast{i}", BASE64, number(f"pemlen{i}", 8, 63)) + "=")
    block = "\n".join([f"-----BEGIN {kind}-----", *body, f"-----END {kind}-----"])
    return Case("pem-block", f"pem-{i}", f"loaded key\n{block}\nstartup", secrets=tuple(body))


def _card(fmt: str) -> Callable[[int], Case]:
    issuers = (("4", 16), ("51", 16), ("37", 15), ("6011", 16))

    def make(i: int) -> Case:
        prefix, length = issuers[i % len(issuers)]
        digits = card(prefix, length, f"card{fmt}{i}")
        if fmt == "plain":
            shown = digits
        else:
            sep = " " if fmt == "spaced" else "-"
            groups = [digits[:4], digits[4:10], digits[10:]] if length == 15 else \
                [digits[j : j + 4] for j in range(0, 16, 4)]  # fmt: skip
            shown = sep.join(groups)
        return planted(f"card-{fmt}", i, shown)

    return make


_SENSITIVE_KEYS: Final = (
    "user.email", "demo.payment.card_number", "demo.payment.card_cvv", "db.password",
    "http.request.header.authorization", "app.api_key", "session_token",
)  # fmt: skip


def _sensitive_attr(i: int) -> Case:
    """An attribute under a sensitive key, including the `emitRawPii` shapes of the pinned demo
    (`src/checkout/main.go`) and disguised keys (fullwidth, zero-width space inside)."""
    key = _SENSITIVE_KEYS[i % len(_SENSITIVE_KEYS)]
    if i % 5 == 3:
        key = "".join(chr(ord(c) + 0xFEE0) if c.isalpha() else c for c in key)
    elif i % 5 == 4:
        key = key[:3] + chr(0x200B) + key[3:]
    value = chars(f"attr{i}", string.digits if "card" in key else ALNUM, number(f"al{i}", 3, 24))
    return Case("attr-sensitive-key", f"attr-sensitive-key-{i}",
                attrs={key: value, "http.status_code": "500"}, secrets=(value,))  # fmt: skip


_IDN_DOMAINS: Final = ("bücher.example", "пример.рф", "例子.广告", "exämple.de", "café.fr")
_NAMES: Final = ("alice", "bob.martin", "c.dupont", "ops-team", "x_y")


def positives() -> list[Case]:
    cases: list[Case] = []
    keys = {
        "key-sk-ant": lambda i: "sk-ant-api03-" + chars(f"ant{i}", BASE64URL, 40),
        "key-hf": lambda i: "hf_" + chars(f"hf{i}", ALNUM, 34),
        "key-ghp": lambda i: "ghp_" + chars(f"ghp{i}", ALNUM, 36),
        "key-akia": lambda i: "AKIA" + chars(f"aws{i}", UPPER_DIGITS, 16),
        "key-xox": lambda i: "xoxb-" + chars(f"sl{i}", string.digits, 12) + "-"
        + chars(f"sl2{i}", ALNUM, 24),
        "key-glpat": lambda i: "glpat-" + chars(f"gl{i}", BASE64URL, 20),
    }  # fmt: skip
    for category, make_key in keys.items():
        cases += _generate(category, partial(_planted_key, category, make_key))
    cases += _generate("jwt", lambda i: planted("jwt", i, ".".join((
        "eyJhbGciOiJIUzI1NiJ9", chars(f"j1{i}", BASE64URL, number(f"jl{i}", 20, 60)),
        chars(f"j2{i}", BASE64URL, 43)))))  # fmt: skip
    cases += _generate("header-bearer", lambda i: planted(
        "header-bearer", i, chars(f"b{i}", BASE64URL, number(f"bl{i}", 20, 64)),
        line="Authorization: Bearer {x}"))  # fmt: skip
    cases += _generate("header-basic", lambda i: planted(
        "header-basic", i, chars(f"ba{i}", BASE64, 28) + "==",
        line="Authorization: Basic {x}"))  # fmt: skip
    cases += _generate(
        "url-credentials",
        lambda i: planted(
            "url-credentials",
            i,
            chars(f"u{i}", ALNUM, number(f"ul{i}", 8, 24)),
            line=("postgres", "redis", "https", "amqp")[i % 4] + "://app:{x}@db.internal:5432/x",
        ),
    )
    cases += _generate("pem-block", _pem)
    cases += _generate("high-entropy-20-64", lambda i: planted(
        "high-entropy-20-64", i, chars(f"he{i}", ALNUM, 20 + i % 45)))  # fmt: skip
    for length in (32, 40, 64):
        category = f"hex-{length}"
        cases += _generate(category, partial(_planted_hex, category, length))
    for fmt in ("plain", "spaced", "dashed"):
        cases += _generate(f"card-{fmt}", _card(fmt))
    cases += _generate(
        "email-ascii",
        lambda i: planted(
            "email-ascii", i, f"{_NAMES[i % 5]}{i}@{('example.com', 'corp.io', 'mail.org')[i % 3]}"
        ),
    )
    cases += _generate(
        "email-idn",
        lambda i: planted(
            "email-idn", i, f"{('anna', 'josé', 'müller', 'li')[i % 4]}{i}@{_IDN_DOMAINS[i % 5]}"
        ),
    )
    cases += _generate("attr-sensitive-key", _sensitive_attr)
    return cases


_DEMO_LINES: Final = (
    "Charge request received.",
    "Database connection established",
    "Failed to set flagd as the provider",
    "Warning: FeatureFlag 'kafkaQueueProblems' is activated, overloading queue now.",
    "failed to acquire lock for lock contention scenario",
    "get_product_list: cache miss",
    "lock contention scenario active: holding ACCESS EXCLUSIVE lock on catalog.products",
    "order confirmation email sent",
    "sending to postProcessor",
    "Checkout gRPC server stopped",
)
_CROCKFORD: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _negative(
    category: str,
    make: Callable[[int], str],
    attrs: Callable[[int], dict[str, str]] | None = None,
) -> list[Case]:
    return [
        Case(category, f"{category}-{i}", make(i), attrs=attrs(i) if attrs else {})
        for i in range(NEGATIVE_PER_CATEGORY)
    ]


def negatives() -> list[Case]:
    epoch = 1_790_000_000
    pod_alphabet = "bcdfghjklmnpqrstvwxz2456789"  # Kubernetes' safe alphabet for generated names
    cases: list[Case] = []
    cases += _negative("trace-id", lambda i: f"trace_id={chars(f't{i}', HEX, 32)} status=500")
    cases += _negative("span-id", lambda i: f"span {chars(f's{i}', HEX, 16)} ended")
    cases += _negative("hash-hex", lambda i: f"sha {chars(f'h{i}', HEX, (32, 40, 64)[i % 3])} ok")
    cases += _negative("hash-base64", lambda i: f"integrity sha256-{chars(f'hb{i}', BASE64, 43)}=")
    cases += _negative("uuid-hex", lambda i: "request " + "-".join(
        chars(f"u{i}:{j}", HEX, n) for j, n in enumerate((8, 4, 4, 4, 12))))  # fmt: skip
    # A stress shape, rare in real data: UUIDs whose 32 characters are all digits.
    cases += _negative("uuid-digits-only", lambda i: "request " + "-".join(
        chars(f"ud{i}:{j}", string.digits, n) for j, n in enumerate((8, 4, 4, 4, 12))))  # fmt: skip
    cases += _negative("epoch-s", lambda i: f"at {epoch + number(f'es{i}', 0, 10**8)} done")
    cases += _negative("epoch-ms", lambda i: f"ts={epoch * 10**3 + number(f'em{i}', 0, 10**11)}")
    cases += _negative("epoch-ns", lambda i: f"ts={epoch * 10**9 + number(f'en{i}', 0, 10**17)}")
    cases += _negative(
        "ipv4",
        lambda i: (
            "connect to "
            + ".".join(str(number(f"ip{i}:{j}", 0, 255)) for j in range(4))
            + f":{number(f'p{i}', 1, 65535)}"
        ),
    )
    cases += _negative("ipv6", lambda i: "peer " + ":".join(
        chars(f"v6{i}:{j}", HEX, 4) for j in range(8)))  # fmt: skip
    cases += _negative("version", lambda i: (
        f"v{i % 4}.{i % 17}.{i % 9}", f"ghcr.io/open-telemetry/demo:3.1.{i}-checkout",
        f"1.{i}.0-rc.{i % 5}+build.{i}")[i % 3] + " deployed")  # fmt: skip
    cases += _negative("pod-name", lambda i: (
        f"pod {('checkout', 'cart', 'frontend-proxy')[i % 3]}-{chars(f'rs{i}', pod_alphabet, 10)}"
        f"-{chars(f'pd{i}', pod_alphabet, 5)} restarted"))  # fmt: skip
    cases += _negative("ulid", lambda i: (
        f"evidence ev_{chars(f'ev{i}', _CROCKFORD, 26).lower()}"
        if i % 2 else f"job {chars(f'ul{i}', _CROCKFORD, 26)}"))  # fmt: skip
    cases += _negative("token-counter", lambda i: " ".join(
        f"{name}={number(f'tc{i}:{name}', 0, 200_000)}"
        for name in _COUNTERS[i % len(_COUNTERS)]))  # fmt: skip
    cases += _negative("attr-plain", lambda i: "", attrs=lambda i: {
        "http.status_code": str(number(f"sc{i}", 200, 599)),
        "app.order.id": chars(f"oid{i}", ALNUM, 10),
        "rpc.method": ("PlaceOrder", "Charge", "GetCart")[i % 3]})  # fmt: skip
    # The distinct real messages of the pinned demo source: n is the number of distinct lines.
    cases += [Case("demo-line", f"demo-line-{i}", line) for i, line in enumerate(_DEMO_LINES)]
    return cases


_COUNTERS: Final = (
    ("input_tokens", "output_tokens"),
    ("max_tokens",),
    ("cached_tokens", "total_tokens"),
    ("prompt_tokens", "completion_tokens", "max_tokens"),
)


@cache
def _positives() -> tuple[Case, ...]:
    return tuple(positives())


@cache
def _negatives() -> tuple[Case, ...]:
    return tuple(negatives())


def apply(rules: Redactor, case: Case) -> str:
    """Everything a redactor produces for one case, as one string."""
    attrs = rules.attrs(case.attrs)
    return rules.text(case.text) + "\n" + "\n".join(f"{k}={v}" for k, v in sorted(attrs.items()))


def _before(case: Case) -> str:
    return case.text + "\n" + "\n".join(f"{k}={v}" for k, v in sorted(case.attrs.items()))


def leaks(rules: Redactor) -> list[str]:
    return [c.name for c in _positives() if any(s in apply(rules, c) for s in c.secrets)]


def over_masked(rules: Redactor) -> list[str]:
    return [c.name for c in _negatives() if apply(rules, c) != _before(c)]


def rates(rules: Redactor) -> dict[str, tuple[int, int]]:
    """Per category: (failures, cases). A failure is a leak for a positive category and a change
    for a negative one."""
    failed = set(leaks(rules)) | set(over_masked(rules))
    counts: dict[str, tuple[int, int]] = {}
    for case in (*_positives(), *_negatives()):
        bad, total = counts.get(case.category, (0, 0))
        counts[case.category] = (bad + (case.name in failed), total + 1)
    return counts


def output_sha256(rules: Redactor) -> str:
    joined = "\n---\n".join(apply(rules, case) for case in (*_positives(), *_negatives()))
    return hashlib.sha256(joined.encode()).hexdigest()


def main() -> None:
    positive = {case.category for case in _positives()}
    for version, rules in REDACTION_VERSIONS.items():
        sys.stdout.write(f"version {version}\n")
        for category, (bad, total) in rates(rules).items():
            low, high = wilson_interval(bad, total)
            kind = "leak" if category in positive else "over-mask"
            sys.stdout.write(
                f"  {category:22s} {kind:9s} {bad:4d}/{total:<4d} {100 * bad / total:5.1f}%"
                f"  [{100 * low:5.1f}%, {100 * high:5.1f}%]\n"
            )


if __name__ == "__main__":
    main()
