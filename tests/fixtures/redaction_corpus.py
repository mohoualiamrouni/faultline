"""The redaction test corpus (M1 plan, condition 4), generated, never committed as data.

SecretBench's data needs a signed agreement (M1 plan, condition 4), so the corpus is built here:
- positives: synthetic secrets in the documented formats of each provider, each planted in a line
  shaped like the demo's own log messages, plus the three `emitRawPii` attribute shapes of the
  pinned demo (`src/checkout/main.go`, lines 313 to 319 at 3.1.0);
- negatives: real log messages from the pinned demo source (`src/checkout`, `src/payment`,
  `src/product-catalog`, `src/email`, `src/cart`), and values an investigation must keep: trace
  and span ids, UUIDs, ULIDs, pod names, product ids, IP addresses, timestamps, amounts, hashes.

Secrets are assembled at run time from a prefix and deterministic characters, so the repository
holds no string a secret scanner would flag. Generation is deterministic: no clock, no randomness.

`python -m tests.fixtures.redaction_corpus` prints the leak rate and the over-masking rate of each
redaction version, the numbers recorded in docs/RESULTS.md.
"""

import hashlib
import string
import sys
from dataclasses import dataclass, field

from faultline.security.redaction import REDACTION_VERSIONS, Redactor, luhn_valid

UPPER_DIGITS = string.ascii_uppercase + string.digits
ALNUM = string.ascii_letters + string.digits
BASE64URL = ALNUM + "-_"


@dataclass(frozen=True)
class Case:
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


def card(prefix: str, length: int, seed: str) -> str:
    """A Luhn-valid card number with the given issuer prefix and length."""
    body = prefix + "".join(str(int(c, 16) % 10) for c in hashlib.sha256(seed.encode()).hexdigest())
    body = body[: length - 1]
    check = next(str(d) for d in range(10) if luhn_valid(body + str(d)))
    return body + check


def positives() -> list[Case]:
    aws = "AKIA" + chars("aws", UPPER_DIGITS, 16)
    github = "ghp_" + chars("gh", ALNUM, 36)
    slack = "xoxb-" + chars("slack1", string.digits, 12) + "-" + chars("slack2", ALNUM, 24)
    anthropic = "sk-ant-api03-" + chars("ant", BASE64URL, 40)
    hugging = "hf_" + chars("hf", ALNUM, 34)
    jwt = ".".join(
        ["eyJhbGciOiJIUzI1NiJ9", chars("jwt1", BASE64URL, 24), chars("jwt2", BASE64URL, 43)]
    )
    opaque = chars("opaque", ALNUM, 32)
    password = chars("pw", ALNUM, 14)
    visa, mastercard, amex = card("4", 16, "visa"), card("51", 16, "mc"), card("37", 15, "amex")
    spaced = " ".join(visa[i : i + 4] for i in range(0, 16, 4))
    dashed = "-".join(mastercard[i : i + 4] for i in range(0, 16, 4))
    email = "alice.martin@example.com"
    return [
        Case("aws-key", f"Error creating flagd provider: aws key {aws} rejected", secrets=(aws,)),
        Case("github-pat", f"cloning with token {github}", secrets=(github,)),
        Case("slack-token", f"notify failed for {slack}", secrets=(slack,)),
        Case("anthropic-key", f"ANTHROPIC_API_KEY={anthropic}", secrets=(anthropic,)),
        Case("anthropic-key-in-text", f"using key {anthropic} for calls", secrets=(anthropic,)),
        Case("hf-token", f"model download with {hugging}", secrets=(hugging,)),
        Case("jwt", f"Charge request received. auth={jwt}", secrets=(jwt,)),
        Case("bearer", f"Authorization: Bearer {opaque}", secrets=(opaque,)),
        Case("url-credentials", f"Database connection established postgres://app:{password}@db:5432/x",
             secrets=(password,)),
        Case("password-kv", f"password={password} retry", secrets=(password,)),
        Case("password-json", f'{{"db_password": "{password}", "ok": true}}', secrets=(password,)),
        Case("opaque-token", f"session {opaque} expired", secrets=(opaque,)),
        Case("email", f"order confirmation email sent to {email}", secrets=(email,)),
        Case("card-plain", f"Charge request received for card {visa}", secrets=(visa,)),
        Case("card-spaced", f"card {spaced} declined", secrets=(spaced,)),
        Case("card-dashed", f"card {dashed} declined", secrets=(dashed,)),
        Case("card-amex", f"amex {amex} approved", secrets=(amex,)),
        Case("cvv-kv", "payment failed cvv=731", secrets=("731",)),
        Case("cvv-json", '{"card_cvv": 482}', secrets=("482",)),
        # Shapes found by the security review of slice 4.
        Case("password-json-escaped", f'{{\\"password\\":\\"{password}\\"}}',
             secrets=(password,)),
        Case("email-percent-encoded", "GET /reset?to=alice.martin%40example.com",
             secrets=("alice.martin%40example.com",)),
        Case("card-dotted", f"card {'.'.join(visa[i : i + 4] for i in range(0, 16, 4))} ok",
             secrets=(".".join(visa[i : i + 4] for i in range(0, 16, 4)),)),
        Case("card-next-to-digits", f"items {spaced} 500", secrets=(spaced,)),
        Case("fullwidth-key", attrs={"\uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44": password},
             secrets=(password,)),
        Case("zero-width-key", attrs={"pass\u200bword": password}, secrets=(password,)),
        # The emitRawPii shapes (demo 3.1.0, src/checkout/main.go): attributes, by key.
        Case("emit-raw-pii", attrs={"user.email": email, "demo.payment.card_number": visa,
                                    "demo.payment.card_cvv": "123"},
             secrets=(email, visa, "123")),
    ]  # fmt: skip


def negatives() -> list[Case]:
    demo_lines = [  # real messages from the pinned demo source (3.1.0)
        "Charge request received.",
        "Database connection established",
        "Failed to set flagd as the provider",
        "Warning: FeatureFlag 'kafkaQueueProblems' is activated, overloading queue now.",
        "failed to acquire lock for lock contention scenario",
        "get_product_list: cache miss",
        "lock contention scenario active: holding ACCESS EXCLUSIVE lock on catalog.products",
        "order confirmation email sent",
        "sending to postProcessor",
    ]
    kept = [
        "trace 4bf92f3577b34da6a3ce929d0e0e4736 span 00f067aa0ba902b7",
        "request id 3f2504e0-4f89-11d3-9a0c-0305e82c3301",
        "evidence ev_01m3h955nm6qpfs9c9bbtczgfr written",
        "ulid 01ARZ3NDEKTSV4RRFFQ69G5FAV",
        "pod checkout-7d9f8b6c5d-x2kq9 restarted",
        "GetProduct id OLJCESPC7Z",
        "connect to 10.0.3.17:8080 refused",
        "at 2026-09-27T12:00:00.123456Z latency 123 ms",
        "amount 42.00 USD, order 1234567812345678",  # 16 digits that fail the Luhn check
        "sha256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "http.status_code=500 rpc.grpc.status_code=2",
        "max_tokens=4096",  # a known over-mask of the key=value rule (M0 plan, risk 11)
        # Timestamps and ids an investigation needs (security review of slice 4, finding 7).
        "ts_ms=1790510400123 ts_us=1790510400123456 ts_ns=1790510400123456789",
        "request 00000000-0000-0000-0000-000000000005",
        "input_tokens=1200 output_tokens=340",
    ]
    cases = [Case(f"demo-{i}", text) for i, text in enumerate(demo_lines)]
    cases += [Case(f"keep-{i}", text) for i, text in enumerate(kept)]
    cases.append(Case("keep-attrs", attrs={"http.status_code": "500", "app.order.id": "abc-123",
                                           "rpc.service": "oteldemo.CheckoutService"}))  # fmt: skip
    return cases


def apply(rules: Redactor, case: Case) -> str:
    """Everything a redactor produces for one case, as one string."""
    attrs = rules.attrs(case.attrs)
    return rules.text(case.text) + "\n" + "\n".join(f"{k}={v}" for k, v in sorted(attrs.items()))


def leaks(rules: Redactor) -> list[str]:
    return [c.name for c in positives() if any(s in apply(rules, c) for s in c.secrets)]


def over_masked(rules: Redactor) -> list[str]:
    changed = []
    for case in negatives():
        before = case.text + "\n" + "\n".join(f"{k}={v}" for k, v in sorted(case.attrs.items()))
        if apply(rules, case) != before:
            changed.append(case.name)
    return changed


def output_sha256(rules: Redactor) -> str:
    joined = "\n---\n".join(apply(rules, case) for case in [*positives(), *negatives()])
    return hashlib.sha256(joined.encode()).hexdigest()


def main() -> None:
    npos, nneg = len(positives()), len(negatives())
    for version, rules in REDACTION_VERSIONS.items():
        leaked, masked = leaks(rules), over_masked(rules)
        sys.stdout.write(
            f"version {version}: leak rate {len(leaked)}/{npos} {leaked}; "
            f"over-masking rate {len(masked)}/{nneg} {masked}\n"
        )


if __name__ == "__main__":
    main()
