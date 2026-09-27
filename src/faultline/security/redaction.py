"""Secret and PII redaction, versioned (M1 plan, condition 2).

Pattern matching is a net, not the control: the control is never logging request headers or
bodies, and never passing raw telemetry to a model. The net catches what slips through.

Versions. Evidence and snapshots record the version that redacted them, and replay applies that
version, so a better redactor never changes the hash of an old full result. `REDACTION_VERSIONS`
maps each released version to a frozen `Redactor`; a released version is never edited (a golden
hash per version over the test corpus fails if it is), a change adds a version.
- "1": the M0 rules: secret-shaped values (`redact_secrets`) and e-mail addresses (`redact_pii`).
- "2" (current): "1" plus payment card numbers that pass the Luhn check, values under keys that
  name a card, CVV or e-mail, and high-entropy base64-like tokens (4.5 bits per character, the
  default of detect-secrets, REFERENCES 33). Attribute maps are also redacted by key name.
  Hexadecimal tokens are kept on purpose: trace ids, span ids and hashes are hexadecimal and are
  what an investigation follows. The over-masking rate on the corpus measures this choice.

Every rule runs in linear time (security review of slice 4, finding 1). The `key=value` rule of
version 1 was a backtracking regular expression, cubic on text such as `token.token.token...`;
it is now `_mask_key_values`, which finds each maximal name run once and checks it, with the same
output (a property test compares it with the original expression on short inputs). A released
version's behavior is pinned twice: a hash of its output on the corpus and a hash of its
definition (`Redactor.definition`: pattern sources, flags, constants, the Unicode version).
"""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from faultline.domain.errors import FaultlineError

REDACTED = "[REDACTED]"

# A secret starts after a character that is not alphanumeric: `\b` would miss `OPENAI_KEY_sk-...`,
# since `_` counts as a word character.
_START = r"(?<![A-Za-z0-9])"
_KEY_WORDS = (
    r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)"
)
# `key=value`, `key: value` and JSON `"key": "value"` where the key names a secret: the key is a
# maximal run of name characters; the separator and value follow it directly.
_NAME_RUN = re.compile(r"(?<![A-Za-z0-9_.-])[A-Za-z0-9_.-]+")
_SEPARATOR_VALUE = re.compile(r"[\"']?\s*[=:]\s*(?P<value>\"[^\"]*\"|'[^']*'|[^\s\"',;&]+)")
_V1_KEY_WORD = re.compile(_KEY_WORDS, re.IGNORECASE)
_SECRET_VALUES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+"), rf"\1 {REDACTED}"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), f"://{REDACTED}@"),
)
_PROVIDER_KEYS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(rf"{_START}(sk-[A-Za-z0-9_-]{{8,}}|hf_[A-Za-z0-9]{{8,}})"), REDACTED),
    (
        re.compile(rf"{_START}(gh[pousr]_[A-Za-z0-9]{{20,}}|github_pat_[A-Za-z0-9_]{{20,}})"),
        REDACTED,
    ),
    (re.compile(rf"{_START}xox[abposr]-[A-Za-z0-9-]{{10,}}"), REDACTED),
    (re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])"), REDACTED),
    # JSON Web Tokens: three base64url segments, the first one a JSON header.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), REDACTED),
)
_EMAIL = (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]")
# The same rule, linear: a local part is a maximal run of `_LOCAL` characters, tried once, from
# its first position where `\b` holds (a word character after a non-word one). The original
# expression retried every such position of a long run, quadratic on `a.a.a.a...` with no `@`.
_LOCAL_RUN = re.compile(r"[A-Za-z0-9._%+-]+")
_WORD = re.compile(r"[A-Za-z0-9_]")
_DOMAIN = re.compile(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# Percent-encoded addresses (`alice%40example.com` in a URL): the local part cannot hold `%`,
# or it would swallow the `%40`.
_ENCODED_LOCAL_RUN = re.compile(r"[A-Za-z0-9._+-]+")


def _mask_key_values(text: str, key_word: re.Pattern[str], separator: re.Pattern[str]) -> str:
    """Replace the value after every name run that contains a key word. Linear: each run is
    found once, and a replaced value is skipped, as the original expression's scan did."""
    out: list[str] = []
    position = 0
    for run in _NAME_RUN.finditer(text):
        if run.start() < position or not key_word.search(run.group()):
            continue
        match = separator.match(text, run.end())
        if match is None:
            continue
        out.append(text[position : match.start("value")])
        out.append(REDACTED)
        position = match.end()
    out.append(text[position:])
    return "".join(out)


def redact_secrets(text: str) -> str:
    """Mask secret-shaped substrings: bearer and basic credentials, URL credentials, values of
    secret-named keys, `sk-`, `hf_`, GitHub, Slack and AWS access keys, and JWTs. Pure."""
    for pattern, replacement in _SECRET_VALUES:
        text = pattern.sub(replacement, text)
    text = _mask_key_values(text, _V1_KEY_WORD, _SEPARATOR_VALUE)
    for pattern, replacement in _PROVIDER_KEYS:
        text = pattern.sub(replacement, text)
    return text


def redact_pii(text: str) -> str:
    """Mask e-mail addresses. Pure."""
    return _mask_emails(text, "@", _LOCAL_RUN)


def _boundary(text: str, index: int) -> bool:
    """`\\b` at `index`: one side is a word character and the other is not."""
    before = index > 0 and _WORD.match(text, index - 1) is not None
    return before != (_WORD.match(text, index) is not None)


def _mask_emails(text: str, at: str, local: re.Pattern[str]) -> str:
    """Replace every `local{at}domain` e-mail address with `[EMAIL]`. Linear."""
    out: list[str] = []
    position = 0
    for run in local.finditer(text):
        if run.end() <= position:
            continue
        start = next(
            (i for i in range(max(run.start(), position), run.end()) if _boundary(text, i)),
            None,
        )
        if start is None or not text.startswith(at, run.end()):
            continue
        domain = _DOMAIN.match(text, run.end() + len(at))
        if domain is None:
            continue
        out.append(text[position:start])
        out.append("[EMAIL]")
        position = domain.end()
    out.append(text[position:])
    return "".join(out)


class UnknownRedactionVersion(FaultlineError):
    """Evidence or a snapshot names a redaction version this build does not have."""


# Version 2 additions.
# Card numbers: an issuer first digit (2 to 6), 13, 15, 16 or 19 digits, one optional space, dash
# or dot between digits, never inside a longer run of letters or digits (so epoch timestamps,
# which start with 1, and hexadecimal ids stay).
_CARD = re.compile(r"(?<![A-Za-z0-9])[2-6](?:[ .-]?[0-9]){12,18}(?![A-Za-z0-9])")
CARD_LENGTHS: Final = frozenset({13, 15, 16, 19})
# Key words, each ending at a letter boundary: `input_tokens`, `tokenizer` and `classname` are not
# keys of secrets; `userPassword`, `db_password` and `card_cvv` are.
_V2_KEY_WORDS = (
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|credential|authorization|cookie|card[_.-]?(?:number|num|cvv|cvc|pin)|cvv|cvc"
    r"|e[_-]?mail|ssn)(?![a-z])"
)
_V2_KEY_WORD = re.compile(_V2_KEY_WORDS, re.IGNORECASE)
# The separator also accepts a JSON-escaped quote: `\"password\":\"hunter2\"`.
_V2_SEPARATOR_VALUE = re.compile(
    r"\\?[\"']?\s*[=:]\s*(?P<value>\\\"[^\"\\]*\\\"|\"[^\"]*\"|'[^']*'|[^\s\"',;&\\]+)"
)
_V2_SENSITIVE_KEY = _V2_KEY_WORD
_TOKEN = re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]{20,}(?![A-Za-z0-9+/_=-])")
MIN_TOKEN_CHARS: Final = 20
BASE64_ENTROPY_LIMIT: Final = 4.5  # detect-secrets Base64HighEntropyString default (REFERENCES 33)
_HEX = re.compile(r"[0-9a-fA-F-]+")
# Identifiers Faultline writes or reads that are random by design, not secrets: evidence ids and
# ULIDs (Crockford base32).
_KNOWN_IDS = re.compile(r"ev_[0-9a-z]{26}|[0-9A-HJKMNP-TV-Z]{26}")


def luhn_valid(digits: str) -> bool:
    """The Luhn checksum of a digit string. Pure."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def shannon_entropy(text: str) -> float:
    """Bits per character of `text`. Pure."""
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def _mask_card(match: re.Match[str]) -> str:
    return _mask_card_groups(re.split(r"([ .-])", match.group(0)))


def _mask_card_groups(parts: list[str]) -> str:
    """`parts` alternates digit groups and separators. The longest run of whole groups that is a
    card is masked, then the groups left and right of it are searched the same way: a card next
    to other digits (`4000 0000 0000 006 500`) is still found. At most 19 groups. Pure."""
    groups = parts[::2]
    for size in range(len(groups), 0, -1):
        for first in range(len(groups) - size + 1):
            digits = "".join(groups[first : first + size])
            if len(digits) in CARD_LENGTHS and digits[0] in "23456" and luhn_valid(digits):
                before = parts[: max(0, 2 * first - 1)]  # groups and separators before the card
                after = parts[2 * (first + size) :]  # groups and separators after the card
                left = _mask_card_groups(before) + parts[2 * first - 1] if first else ""
                right = parts[2 * (first + size) - 1] + _mask_card_groups(after) if after else ""
                return left + "[CARD]" + right
    return "".join(parts)


def _mask_token(match: re.Match[str]) -> str:
    token = match.group(0)
    if _HEX.fullmatch(token) or _KNOWN_IDS.fullmatch(token):
        return token  # trace ids, span ids, hashes, UUIDs, evidence ids: kept on purpose
    if not (re.search(r"[A-Za-z]", token) and re.search(r"[0-9]", token)):
        return token
    return REDACTED if shannon_entropy(token) >= BASE64_ENTROPY_LIMIT else token


def _v1_text(text: str) -> str:
    return redact_pii(redact_secrets(text))


def _v2_text(text: str) -> str:
    """Version 1's steps with version 2's `key=value` rule (key words at a letter boundary, so
    `input_tokens=1200` and `max_tokens=4096` stay), then the version 2 additions."""
    for pattern, replacement in _SECRET_VALUES:
        text = pattern.sub(replacement, text)
    text = _mask_key_values(text, _V2_KEY_WORD, _V2_SEPARATOR_VALUE)
    for pattern, replacement in _PROVIDER_KEYS:
        text = pattern.sub(replacement, text)
    text = _mask_emails(text, "@", _LOCAL_RUN)
    text = _mask_emails(text, "%40", _ENCODED_LOCAL_RUN)
    text = _CARD.sub(_mask_card, text)
    return _TOKEN.sub(_mask_token, text)


@dataclass(frozen=True)
class Redactor:
    """One released set of rules. `text` redacts free text; `attrs` redacts an attribute map:
    values under a sensitive key are replaced whole, other values go through `text`. The key is
    checked after NFKC and with invisible characters removed, so a fullwidth `password` or a key
    with a zero-width space inside is still a password key. `definition` describes the rules
    (pattern sources, flags, constants); its hash is pinned by a test, like the output hash."""

    version: str
    text: Callable[[str], str]
    sensitive_key: re.Pattern[str] | None
    definition: str

    def attrs(self, values: Mapping[str, str]) -> dict[str, str]:
        return {key: self.value(key, value) for key, value in values.items()}

    def value(self, key: str, value: str) -> str:
        if self.sensitive_key is not None and self.sensitive_key.search(normalize_key(key)):
            return REDACTED
        return self.text(value)


def normalize_key(key: str) -> str:
    """NFKC, without format or control characters. Pure."""
    folded = unicodedata.normalize("NFKC", key)
    return "".join(c for c in folded if unicodedata.category(c) not in ("Cf", "Cc"))


def _describe(*parts: object) -> str:
    lines = []
    for part in parts:
        if isinstance(part, re.Pattern):
            lines.append(f"re {part.flags} {part.pattern}")
        else:
            lines.append(repr(part))
    return "\n".join(lines)


_V1_DEFINITION = _describe(
    *(p for p, _ in _SECRET_VALUES), _NAME_RUN, _SEPARATOR_VALUE, _V1_KEY_WORD,
    *(p for p, _ in _PROVIDER_KEYS), _LOCAL_RUN, _WORD, _DOMAIN, "@",
)  # fmt: skip
_V2_DEFINITION = _describe(
    *(p for p, _ in _SECRET_VALUES), _NAME_RUN, _V2_KEY_WORD, _V2_SEPARATOR_VALUE,
    *(p for p, _ in _PROVIDER_KEYS), _LOCAL_RUN, _WORD, _DOMAIN, "@", _ENCODED_LOCAL_RUN, "%40",
    _CARD,
    sorted(CARD_LENGTHS), _TOKEN, MIN_TOKEN_CHARS, BASE64_ENTROPY_LIMIT, _HEX, _KNOWN_IDS,
    "attribute keys: NFKC, Cf and Cc removed", unicodedata.unidata_version,
)  # fmt: skip

REDACTION_VERSIONS: Final[Mapping[str, Redactor]] = MappingProxyType(
    {
        "1": Redactor("1", _v1_text, None, _V1_DEFINITION),
        "2": Redactor("2", _v2_text, _V2_SENSITIVE_KEY, _V2_DEFINITION),
    }
)
REDACTION_VERSION: Final = "2"


def redactor(version: str = REDACTION_VERSION) -> Redactor:
    """The frozen redactor of a released version, or `UnknownRedactionVersion`."""
    try:
        return REDACTION_VERSIONS[version]
    except KeyError as error:
        message = f"redaction version {version!r} is not in this build"
        raise UnknownRedactionVersion(message) from error
