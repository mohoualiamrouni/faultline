"""The redaction test corpus (M1 plan, condition 4), generated, never committed as data.

SecretBench's data needs a signed agreement (M1 plan, condition 4), so the corpus is built here,
deterministically (no clock, no randomness), at least `PER_CATEGORY` cases per category (owner's
review of slice 4: a rate without an interval supports no conclusion, and 26 cases give intervals
up to 18 points wide).

Positives, each a secret planted in a line shaped like the demo's log messages: provider keys with
known prefixes (`sk-ant-`, `hf_`, `ghp_`, `AKIA`, `xox`, `glpat-`), JWTs, Bearer and Basic
headers, URLs with credentials, PEM private key blocks, high-entropy tokens of 20 to 64
characters, bare hexadecimal secrets of 32, 40 and 64 characters, card numbers in three formats,
e-mail addresses (ASCII and internationalized), and hashed e-mail addresses (an unsalted SHA-256,
as the demo's `user.hash`; version 4 backlog, docs/RESULTS.md). Hexadecimal and IDN leaks are
expected by design; they are counted, not hidden.

Negatives, values an investigation must keep: trace and span ids, hashes, content digests under
keys that name a hash, UUIDs, epoch times in seconds, milliseconds and nanoseconds, IPv4 and IPv6
addresses, versions and image tags, pod names, ULIDs and evidence ids, and real messages from the
pinned demo source (3.1.0).

Secrets are assembled at run time from a prefix and deterministic characters, so the repository
holds no string a secret scanner would flag.

`python -m tests.fixtures.redaction_corpus [--eval]` prints, per version and category, the count,
the rate and its 95 percent Wilson interval, on the development corpus (default) or the
evaluation corpus: the tables in docs/RESULTS.md.
"""

import hashlib
import string
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache, partial
from typing import Final

from faultline.evals.stats import holm, mcnemar_exact, wilson_interval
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
    template: str = ""  # the line shape the case was built from: cases sharing one are not
    # independent evidence about a rule that decides by shape (eval audit of version 3)


# The corpus seed. "" is the development corpus, on which redaction rules were diagnosed and tuned;
# `EVAL_SEED` builds the evaluation corpus, never used while tuning (CLAUDE.md rule 8). Same
# generator, other values. `EVAL_SEED_DRAFT` measured a first draft of version 3; the eval audit
# then found shapes it could not see, the draft was revised on the development corpus, and that
# seed became unusable as held-out data: it is kept only to reproduce the recorded draft result.
DEV_SEED: Final = ""
EVAL_SEED_DRAFT: Final = "eval-2026-09-27"
EVAL_SEED: Final = "eval-2026-09-27-b"
# Categories added after version 3's pre-registration (2026-10-17, version 4 backlog in
# docs/RESULTS.md). The evaluation corpora measured so far leave them out, so their published
# tables reproduce, and the released versions are pinned on the older categories and on these
# separately (eval audit of the corpus change, 2026-10-17).
ADDED_AFTER_VERSION_3: Final = frozenset({"hashed-email", "hash-key-not-personal"})
_seed = DEV_SEED


def _key(seed: str) -> str:
    return seed if not _seed else f"{_seed}|{seed}"


def chars(seed: str, alphabet: str, length: int) -> str:
    """Deterministic pseudo-random characters from `alphabet`."""
    out: list[str] = []
    counter = 0
    while len(out) < length:
        digest = hashlib.sha256(f"{_key(seed)}:{counter}".encode()).digest()
        out.extend(alphabet[byte % len(alphabet)] for byte in digest)
        counter += 1
    return "".join(out[:length])


def number(seed: str, low: int, high: int) -> int:
    """A deterministic integer in [low, high]."""
    value = int.from_bytes(hashlib.sha256(_key(seed).encode()).digest()[:8], "big")
    return low + value % (high - low + 1)


def card(prefix: str, length: int, seed: str) -> str:
    """A Luhn-valid card number with the given issuer prefix and length."""
    digest = hashlib.sha256(_key(seed).encode()).hexdigest()
    body = prefix + "".join(str(int(c, 16) % 10) for c in digest)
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
    return Case(category, f"{category}-{index}", template.format(x=secret), secrets=(secret,),
                template=template)  # fmt: skip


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


_ASCII_DOMAINS: Final = ("example.com", "corp.io", "mail.org")
_IDN_NAMES: Final = ("anna", "josé", "müller", "li")
_IDN_DOMAINS: Final = ("bücher.example", "пример.рф", "例子.广告", "exämple.de", "café.fr")
_NAMES: Final = ("alice", "bob.martin", "c.dupont", "ops-team", "x_y")


_KEY_WORD_LINES: Final = (
    "auth_token {x}", "secret {x}", "api key {x}", "password {x} rejected",
    "using access key {x}", "refresh token: {x}",
)  # fmt: skip


def _hex_after_key_word(i: int) -> Case:
    """A hexadecimal secret written after a secret-named word, without `=` (eval audit of the
    enlarged corpus): the value rule keeps hexadecimal, so only the word can catch it."""
    return planted("hex-after-key-word", i, chars(f"hk{i}", HEX, (32, 40, 64)[i % 3]),
                   line=_KEY_WORD_LINES[i % len(_KEY_WORD_LINES)])  # fmt: skip


_CONTEXT_LINES: Final = (
    "api key: {x}", 'password "{x}"', "auth_token={x}", "session token {x}",
    "secret key = {x}", "Authorization: Token {x}",
)  # fmt: skip


def _short_token_in_context(i: int) -> Case:
    """A short random token (16 to 24 characters) after a secret-named word or key: the case
    the entropy limit misses and context should catch (owner's decision on version 3)."""
    token = chars(f"st{i}", ALNUM, 16 + i % 9)
    return planted("short-token-in-context", i, token,
                   line=_CONTEXT_LINES[i % len(_CONTEXT_LINES)])  # fmt: skip


_PASSWORD_LINES: Final = (
    "password: {x}", "credentials admin:{x}", "pwd '{x}'", "login failed, password {x}",
    "PASSWORD={x}", "api key {x}",
)  # fmt: skip


def _password_shape(i: int) -> Case:
    """Human-chosen password shapes: a word, digits and a symbol (security review of the
    version 3 draft: `P@ssw0rd!` and `credentials admin:S3cretPass` leaked)."""
    word = ("Summer", "hunter", "Welcome", "Dragon", "letmein", "Spring")[i % 6]
    digits = str(number(f"pd{i}", 10, 9999))
    symbol = "!@#$%&*"[i % 7]
    shape = (word + digits + symbol, word[0] + symbol + word[1:] + digits, symbol + word + digits)
    return planted("password-shapes", i, shape[i % 3],
                   line=_PASSWORD_LINES[i % len(_PASSWORD_LINES)])  # fmt: skip


# A hashed e-mail address is pseudonymized personal data: an unsalted SHA-256, reversible with a
# dictionary of addresses. The demo's collector writes one as `user.hash` when `emitRawPii` is on,
# and every released version keeps it under the exemption of hexadecimal values (owner,
# 2026-10-17: a case for version 4, which decides between masking hashed identifiers by key name
# and an accepted, justified risk). Ten carriers, since the template is the unit (EVALS section 4).
_HASHED_EMAIL_ATTRS: Final = ("user.hash", "user.email_hash", "enduser.hash", "customer.hash")
_HASHED_EMAIL_LINES: Final = (
    "user.hash={x}",
    '{{"user.hash": "{x}", "order": "placed"}}',
    "email_sha256={x}",
    "hashed_email: {x}",
    "PlaceOrder for user {x}",
    "recipient {x} notified",
)


def _hashed_email(i: int) -> Case:
    address = f"{_NAMES[i % 5]}{chars(f'hm-addr{i}', HEX, 4)}@{_ASCII_DOMAINS[i % 3]}"
    digest = hashlib.sha256(address.encode()).hexdigest()
    shape = i % (len(_HASHED_EMAIL_ATTRS) + len(_HASHED_EMAIL_LINES))
    if shape < len(_HASHED_EMAIL_ATTRS):
        key = _HASHED_EMAIL_ATTRS[shape]
        attrs = {key: digest, "rpc.method": "PlaceOrder"}
        return Case("hashed-email", f"hashed-email-{i}", attrs=attrs, secrets=(digest,),
                    template=f"attribute {key}")  # fmt: skip
    return planted(
        "hashed-email", i, digest, line=_HASHED_EMAIL_LINES[shape - len(_HASHED_EMAIL_ATTRS)]
    )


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
            "email-ascii",
            i,
            f"{_NAMES[i % 5]}{chars(f'ea{i}', HEX, 4)}@{_ASCII_DOMAINS[i % 3]}",
        ),
    )
    cases += _generate(
        "email-idn",
        lambda i: planted(
            "email-idn",
            i,
            f"{_IDN_NAMES[i % 4]}{chars(f'ei{i}', HEX, 4)}@{_IDN_DOMAINS[i % 5]}",
        ),
    )
    cases += _generate("attr-sensitive-key", _sensitive_attr)
    cases += _generate("hex-after-key-word", _hex_after_key_word)
    cases += _generate("short-token-in-context", _short_token_in_context)
    cases += _generate("password-shapes", _password_shape)
    cases += _generate("hashed-email", _hashed_email)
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
    templates: int = 1,
) -> list[Case]:
    return [
        Case(
            category,
            f"{category}-{i}",
            make(i),
            attrs=attrs(i) if attrs else {},
            template=f"{category}#{i % templates}",
        )
        for i in range(NEGATIVE_PER_CATEGORY)
    ]


# The paired negative of `hashed-email`: digests of content, not of a person, under keys that name
# a hash. A version 4 rule that masks hashed identifiers by key name must keep these.
_CONTENT_HASH_ATTRS: Final = ("file.hash", "artifact.sha256", "commit.hash", "content_hash",
                              "build.digest")  # fmt: skip
_CONTENT_HASH_LINES: Final = (
    "file.hash={x}",
    '{{"artifact.sha256": "{x}"}}',
    "checksum sha256={x} verified",
    "cache entry hash {x} hit",
    "git commit {x} deployed",
)


def _content_hash(i: int) -> Case:
    shape = i % (len(_CONTENT_HASH_ATTRS) + len(_CONTENT_HASH_LINES))
    value = chars(f"ch{i}", HEX, 40 if shape == len(_CONTENT_HASH_ATTRS) + 4 else 64)
    if shape < len(_CONTENT_HASH_ATTRS):
        key = _CONTENT_HASH_ATTRS[shape]
        attrs = {key: value, "rpc.method": "Deploy"}
        return Case("hash-key-not-personal", f"hash-key-not-personal-{i}", attrs=attrs,
                    template=f"attribute {key}")  # fmt: skip
    line = _CONTENT_HASH_LINES[shape - len(_CONTENT_HASH_ATTRS)]
    return Case("hash-key-not-personal", f"hash-key-not-personal-{i}", line.format(x=value),
                template=line)  # fmt: skip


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
        f"v{number(f'va{i}', 0, 9)}.{number(f'vb{i}', 0, 40)}.{number(f'vc{i}', 0, 20)}",
        f"ghcr.io/open-telemetry/demo:3.1.{number(f'vd{i}', 0, 999)}-checkout",
        f"1.{number(f've{i}', 0, 99)}.0-rc.{i % 5}+build.{number(f'vf{i}', 0, 9999)}",
    )[i % 3] + " deployed", templates=3)  # fmt: skip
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
    cases += _negative("identifier", _identifier)
    cases += _negative("log-prose", _prose, templates=len(_PROSE))
    # Shapes found by the eval audit of the version 3 draft, added to both corpora before the
    # revision: they are where a context rule can over-mask.
    cases += _negative("identifier-acronym", _acronym_identifier)
    cases += _negative("word-then-value", _word_then_value, templates=len(_WORD_THEN))
    cases += _negative("value-position-plain", _value_position_plain, templates=4)
    cases += _negative("digest-bare-base64", lambda i: (
        f"Content-MD5: {chars(f'md{i}', BASE64, 22)}==",
        f'ETag: "{chars(f"et{i}", BASE64, 27)}="',
    )[i % 2], templates=2)  # fmt: skip
    cases += [_content_hash(i) for i in range(NEGATIVE_PER_CATEGORY)]
    # The distinct real messages of the pinned demo source: n is the number of distinct lines.
    cases += [Case("demo-line", f"demo-line-{i}", line) for i, line in enumerate(_DEMO_LINES)]
    return cases


_WORDS: Final = (
    "Order", "Product", "Catalog", "Checkout", "Payment", "Cart", "Http", "Grpc", "Service",
    "Handler", "Client", "Request", "Response", "Cache", "Queue",
)  # fmt: skip


def _identifier(i: int) -> str:
    """Mixed-case identifiers with digits, as class, method and message names appear in logs
    and stack traces (`OrderServiceV2Handler`, `getCart2`): an entropy rule must keep them."""
    parts = [
        _WORDS[number(f"iw{i}:{j}", 0, len(_WORDS) - 1)] for j in range(number(f"in{i}", 2, 4))
    ]
    name = "".join(parts) + ("V" + str(i % 3 + 1) if i % 2 else str(number(f"id{i}", 2, 2025)))
    if i % 3 == 0:
        name = name[0].lower() + name[1:]
    return f"at {name}.{('handle', 'process', 'call')[i % 3]}(line {i % 400})"


_PROSE: Final = (
    "password verification failed for user {n}",
    "token refresh scheduled in {n}s",
    "api key rotated successfully after {n} days",
    "authorization header missing on request {n}",
    "secret manager unavailable, retry {n}",
    "cookie consent accepted by visitor {n}",
    "access key permissions checked in {n} ms",
    "credentials expired at attempt {n}",
)


def _prose(i: int) -> str:
    """Log prose that names secrets without containing one: a key-word rule must keep it."""
    return _PROSE[i % len(_PROSE)].format(n=number(f"pr{i}", 1, 99_999))


_ACRONYMS: Final = ("S3", "OAuth2", "K8s", "Http2", "Base64", "Sha256", "Utf8", "Json", "V1",
                     "V2beta1", "Ipv6", "Tls13")  # fmt: skip
_NOUNS: Final = ("Client", "Token", "Provider", "Decoder", "Handler", "Pod", "Status", "Url",
                 "Reader", "Cache", "Signer", "Config")  # fmt: skip


def _acronym_name(i: int, tag: str) -> str:
    count = number(f"{tag}n{i}", 3, 5)
    pools = (_ACRONYMS, _NOUNS)
    return "".join(pools[j % 2][number(f"{tag}{i}:{j}", 0, 11)] for j in range(count))


def _acronym_identifier(i: int) -> str:
    """Identifiers built from acronyms with digits (`S3ClientV2Base64Url`), where character
    classes change often: the hardest negatives for a shape rule."""
    return f"at {_acronym_name(i, 'ac')}.{('call', 'handle', 'apply')[i % 3]}(x)"


_WORD_THEN: Final = (
    "auth {ts}", "token {ms} issued", "password {ident} failed", "token expires {ts}",
    "secret rotation at {s}", "api key {ident} loaded", "credentials {ts} expired",
    "cookie {ms} set",
)  # fmt: skip


def _word_then_value(i: int) -> str:
    """A secret-named word followed by a value that is not a secret: a timestamp, an epoch
    number, an identifier (eval audit of the version 3 draft: `auth 2026-09-27T12:15:00Z`)."""
    epoch = 1_790_000_000 + number(f"wt{i}", 0, 10**7)
    month, day = number(f"mo{i}", 1, 12), number(f"dy{i}", 1, 28)
    hour, minute = number(f"hr{i}", 0, 23), number(f"mi{i}", 0, 59)
    ts = f"2026-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:00Z"
    return _WORD_THEN[i % len(_WORD_THEN)].format(
        ts=ts, ms=epoch * 1000 + number(f"wm{i}", 0, 999), s=epoch, ident=_acronym_name(i, "wi")
    )


def _value_position_plain(i: int) -> str:
    """A value after `:` or `=` that is not a secret."""
    uuid = "-".join(chars(f"vu{i}:{j}", HEX, n) for j, n in enumerate((8, 4, 4, 4, 12)))
    return (
        f"k8s.pod.uid:{uuid}",
        f"handler={_acronym_name(i, 'vh')}",
        f"service.version:{_acronym_name(i, 'vv')}",
        f"region={('eu-west-1', 'us-east-2', 'ap-south-1')[i % 3]} zone=b{number(f'vz{i}', 1, 9)}",
    )[i % 4]


_COUNTERS: Final = (
    ("input_tokens", "output_tokens"),
    ("max_tokens",),
    ("cached_tokens", "total_tokens"),
    ("prompt_tokens", "completion_tokens", "max_tokens"),
)


@cache
def _cases(seed: str) -> tuple[tuple[Case, ...], tuple[Case, ...]]:
    global _seed
    previous, _seed = _seed, seed
    try:
        positive, negative = tuple(positives()), tuple(negatives())
    finally:
        _seed = previous
    if seed in (EVAL_SEED_DRAFT, EVAL_SEED):  # measured before these categories existed
        positive = tuple(c for c in positive if c.category not in ADDED_AFTER_VERSION_3)
        negative = tuple(c for c in negative if c.category not in ADDED_AFTER_VERSION_3)
    return positive, negative


_corpus_seed = DEV_SEED


def use_corpus(seed: str) -> None:
    """Select the corpus the functions below read: `DEV_SEED` (default) or `EVAL_SEED`."""
    global _corpus_seed
    _corpus_seed = seed


def _positives() -> tuple[Case, ...]:
    return _cases(_corpus_seed)[0]


def _negatives() -> tuple[Case, ...]:
    return _cases(_corpus_seed)[1]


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


def failures(rules: Redactor) -> set[str]:
    """Names of the failing cases: leaks among positives, changes among negatives."""
    return set(leaks(rules)) | set(over_masked(rules))


def categories() -> dict[str, str]:
    """Case name -> its category: for paired comparisons."""
    return {case.name: case.category for case in (*_positives(), *_negatives())}


def templates() -> dict[str, tuple[str, str]]:
    """Case name -> (category, template): to report failures per template."""
    return {case.name: (case.category, case.template) for case in (*_positives(), *_negatives())}


def rates(rules: Redactor) -> dict[str, tuple[int, int]]:
    """Per category: (failures, cases). A failure is a leak for a positive category and a change
    for a negative one."""
    failed = set(leaks(rules)) | set(over_masked(rules))
    counts: dict[str, tuple[int, int]] = {}
    for case in (*_positives(), *_negatives()):
        bad, total = counts.get(case.category, (0, 0))
        counts[case.category] = (bad + (case.name in failed), total + 1)
    return counts


def output_sha256(rules: Redactor, category: str | None = None) -> str:
    """The hash of what `rules` produce on one category, or, without one, on every category of
    version 3's pre-registration (`ADDED_AFTER_VERSION_3` aside)."""
    cases = (*_positives(), *_negatives())
    chosen = (
        [case for case in cases if case.category not in ADDED_AFTER_VERSION_3]
        if category is None
        else [case for case in cases if case.category == category]
    )
    joined = "\n---\n".join(apply(rules, case) for case in chosen)
    return hashlib.sha256(joined.encode()).hexdigest()


def compare(first: Redactor, second: Redactor) -> dict[str, tuple[int, int, float]]:
    """Per category with any discordant case: (failed only with `first`, failed only with
    `second`, Holm-adjusted exact McNemar p) (EVALS section 4)."""
    failed_first, failed_second = failures(first), failures(second)
    category = categories()
    only_first = Counter(category[name] for name in failed_first - failed_second)
    only_second = Counter(category[name] for name in failed_second - failed_first)
    tested = {
        name: mcnemar_exact(only_first[name], only_second[name])
        for name in set(only_first) | set(only_second)
    }
    adjusted = holm(tested)
    return {name: (only_first[name], only_second[name], adjusted[name]) for name in adjusted}


def main() -> None:
    seeds = {"--eval": EVAL_SEED, "--eval-draft": EVAL_SEED_DRAFT}
    if sys.argv[1:2] and sys.argv[1] in seeds:
        use_corpus(seeds[sys.argv[1]])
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
    sys.stdout.write("version 2 against version 3 (only v2 fails, only v3 fails, Holm p)\n")
    for category, (only_first, only_second, p) in sorted(
        compare(REDACTION_VERSIONS["2"], REDACTION_VERSIONS["3"]).items()
    ):
        sys.stdout.write(f"  {category:22s} {only_first:4d} {only_second:4d}  p={p:.1e}\n")


if __name__ == "__main__":
    main()
