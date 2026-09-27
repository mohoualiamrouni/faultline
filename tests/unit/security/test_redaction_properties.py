"""Property tests: a planted secret never survives redaction; ordinary text is left alone."""

from hypothesis import given
from hypothesis import strategies as st

from faultline.security.redaction import luhn_valid, redactor
from faultline.security.sanitize import sanitize
from tests.fixtures.redaction_corpus import ALNUM, BASE64URL, UPPER_DIGITS

WORDS = ["checkout", "payment", "order", "failed", "received", "cache", "miss", "latency",
         "ms", "retry", "status", "500", "42", "12:00:00", "GET", "/api/cart", "user", "done",
         "->"]  # fmt: skip
text = st.lists(st.sampled_from(WORDS), max_size=12).map(" ".join)


def chars(alphabet: str, size: int) -> st.SearchStrategy[str]:
    return st.text(alphabet=alphabet, min_size=size, max_size=size)


@st.composite
def luhn_cards(draw: st.DrawFn) -> str:
    body = draw(st.sampled_from(["4", "51", "37"])) + draw(chars("0123456789", 13))
    return body + next(str(d) for d in range(10) if luhn_valid(body + str(d)))


secrets = st.one_of(
    chars(UPPER_DIGITS, 16).map(lambda s: "AKIA" + s),
    chars(ALNUM, 36).map(lambda s: "ghp_" + s),
    chars(BASE64URL, 40).map(lambda s: "sk-ant-api03-" + s),
    chars(ALNUM, 34).map(lambda s: "hf_" + s),
    st.from_regex(r"[a-z]{3,10}\.[a-z]{3,10}@[a-z]{3,8}\.(com|org|net)", fullmatch=True),
    luhn_cards(),
    chars(ALNUM, 12).map(lambda s: f"password={s}"),
)


@given(text, secrets, text)
def test_a_planted_secret_never_survives(before: str, secret: str, after: str) -> None:
    line = f"{before} {secret} {after}"
    value = secret.split("=", 1)[-1]
    assert value not in redactor().text(line)
    assert value not in sanitize(line).text


@given(text)
def test_ordinary_log_text_is_unchanged(line: str) -> None:
    assert redactor().text(line) == line


@given(st.dictionaries(st.sampled_from(["http.status_code", "rpc.method", "app.order.id"]), text))
def test_ordinary_attributes_are_unchanged(attrs: dict[str, str]) -> None:
    assert redactor().attrs(attrs) == attrs


def test_luhn() -> None:
    assert luhn_valid("4111111111111111")
    assert not luhn_valid("4111111111111112")
