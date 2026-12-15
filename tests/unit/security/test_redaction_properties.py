"""Property tests: a planted secret never survives redaction; ordinary text is left alone.

Ordinary text holds no card number by the documented rule of versions 2 and 3. `card_candidates`
is that rule written a second time, on the string, as the oracle of these tests. What version 3
does with lists of small numbers is counted on every list of `500` and `42`: the lists it masks
as cards (over-masking) and the cards it does not see (under-masking), both recorded in
docs/RESULTS.md, "Redaction version 4 backlog", item 5.
"""

import itertools
import string

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.security.redaction import luhn_valid, redactor
from faultline.security.sanitize import sanitize
from tests.fixtures.redaction_corpus import ALNUM, BASE64URL, UPPER_DIGITS

WORDS = ["checkout", "payment", "order", "failed", "received", "cache", "miss", "latency",
         "ms", "retry", "status", "500", "42", "12:00:00", "GET", "/api/cart", "user", "done",
         "->"]  # fmt: skip
text = st.lists(st.sampled_from(WORDS), max_size=12).map(" ".join)
CARD_DIGIT_COUNTS = (13, 15, 16, 19)
SEPARATORS = frozenset(" .-")
DIGITS = frozenset(string.digits)


def luhn_passes(digits: str) -> bool:
    """The Luhn check, written apart from the redactor's `luhn_valid`: from the right, every
    second digit is doubled and the digits of the products are summed. Pure."""
    doubled = [int(char) * 2 for char in digits[-2::-2]]
    kept = [int(char) for char in digits[-1::-2]]
    return (sum(value // 10 + value % 10 for value in doubled) + sum(kept)) % 10 == 0


def card_candidates(line: str) -> list[str]:
    """Every substring of `line` that the documented card rule names (redaction.py, "Card
    numbers"): it starts with a digit 2 to 6 that no letter or digit precedes, goes on with
    digits, each after at most one space, dot or dash, ends where no letter or digit follows,
    holds 13, 15, 16 or 19 digits and passes the Luhn check. Every start and every end is tried,
    not only the match the redactor's greedy expression takes: in `42 42 12:00:00` a run can end
    at the `12` of the time. Written on the string, with no code of the redactor. Pure."""
    found = []
    for start, char in enumerate(line):
        if char not in "23456" or (start > 0 and line[start - 1] in ALNUM):
            continue
        digits, end = char, start
        while True:
            closed = end + 1 == len(line) or line[end + 1] not in ALNUM
            if closed and len(digits) in CARD_DIGIT_COUNTS and luhn_passes(digits):
                found.append(line[start : end + 1])
            step = end + 2 if line[end + 1 : end + 2] in SEPARATORS else end + 1
            if len(digits) == max(CARD_DIGIT_COUNTS) or line[step : step + 1] not in DIGITS:
                break
            digits, end = digits + line[step], step
    return found


def no_card(line: str) -> bool:
    return not card_candidates(line)


def chars(alphabet: str, size: int) -> st.SearchStrategy[str]:
    return st.text(alphabet=alphabet, min_size=size, max_size=size)


@st.composite
def luhn_cards(draw: st.DrawFn) -> str:
    body = draw(st.sampled_from(["4", "51", "37"])) + draw(chars("0123456789", 13))
    return body + next(str(d) for d in range(10) if luhn_valid(body + str(d)))


@st.composite
def near_cards(draw: st.DrawFn) -> str:
    """A digit run that starts like a card and is none: 13, 15, 16 or 19 digits that fail the
    Luhn check, or 14, 17 or 18 digits, about half of which pass it. In one piece or in groups
    of one size, with a space, a dot or a dash between the groups."""
    count = draw(st.integers(13, 19))
    body = draw(st.sampled_from(list("23456"))) + draw(chars(string.digits, count - 2))
    check = next(digit for digit in string.digits if luhn_passes(body + digit))
    if count in CARD_DIGIT_COUNTS:
        last = draw(st.sampled_from(sorted(DIGITS - {check})))
    else:
        last = check if draw(st.booleans()) else draw(st.sampled_from(sorted(DIGITS)))
    digits = body + last
    size = draw(st.integers(1, 6))
    separator = draw(st.sampled_from(["", " ", ".", "-"]))
    return separator.join(digits[index : index + size] for index in range(0, count, size))


secrets = st.one_of(
    chars(UPPER_DIGITS, 16).map(lambda s: "AKIA" + s),
    chars(ALNUM, 36).map(lambda s: "ghp_" + s),
    chars(BASE64URL, 40).map(lambda s: "sk-ant-api03-" + s),
    chars(ALNUM, 34).map(lambda s: "hf_" + s),
    st.from_regex(r"[a-z]{3,10}\.[a-z]{3,10}@[a-z]{3,8}\.(com|org|net)", fullmatch=True),
    luhn_cards(),
    chars(ALNUM, 12).map(lambda s: f"password={s}"),
)
# Ordinary text: the same lists of words, alone or around a near card, without the lines that
# hold a card by the documented rule (owner's decision, 2026-12-14: the test is corrected, the
# frozen redactor is not). Long digit runs that are no card stay in and must come out unchanged:
# seven `42` are 14 digits, and most runs of 13, 15, 16 or 19 digits fail the Luhn check.
near_card_lines = st.tuples(text, near_cards(), text).map(" ".join).filter(no_card)
ordinary_text = st.one_of(text.filter(no_card), near_card_lines)


@given(text, secrets, text)
def test_a_planted_secret_never_survives(before: str, secret: str, after: str) -> None:
    line = f"{before} {secret} {after}"
    value = secret.split("=", 1)[-1]
    assert value not in redactor().text(line)
    assert value not in sanitize(line).text


@given(ordinary_text)
def test_ordinary_log_text_is_unchanged(line: str) -> None:
    assert redactor().text(line) == line


@given(
    st.dictionaries(
        st.sampled_from(["http.status_code", "rpc.method", "app.order.id"]), ordinary_text
    )
)
def test_ordinary_attributes_are_unchanged(attrs: dict[str, str]) -> None:
    assert redactor().attrs(attrs) == attrs


@given(near_card_lines)
def test_a_long_digit_run_that_is_no_card_is_unchanged(line: str) -> None:
    """The near card of ordinary text, in every example."""
    assert redactor().text(line) == line
    assert redactor().attrs({"rpc.method": line}) == {"rpc.method": line}


@pytest.mark.parametrize(
    ("line", "candidates", "version_3"),
    [
        ("4111 1111 1111 1111", ["4111 1111 1111 1111"], "[CARD]"),
        ("paid with 4111-1111-1111-1111.", ["4111-1111-1111-1111"], "paid with [CARD]."),
        ("4111 1111-1111.1111", ["4111 1111-1111.1111"], "[CARD]"),
        ("id=4111111111111111", ["4111111111111111"], "id=[CARD]"),
        ("4222222222222", ["4222222222222"], "[CARD]"),  # 13 digits
        ("378282246310005", ["378282246310005"], "[CARD]"),  # 15 digits
        ("4000000000000000006", ["4000000000000000006"], "[CARD]"),  # 19 digits
        # A letter or a digit before or after, two separators, a first digit out of 2 to 6.
        ("x4111111111111111", [], "x4111111111111111"),
        ("4111111111111111x", [], "4111111111111111x"),
        ("4111  1111 1111 1111", [], "4111  1111 1111 1111"),
        ("9000000000000001", [], "9000000000000001"),
        # No card: the Luhn check fails, or 14, 17 or 18 digits pass it.
        ("4111 1111 1111 1112", [], "4111 1111 1111 1112"),
        ("4111111111110", [], "4111111111110"),
        ("411111111111117", [], "411111111111117"),
        ("4111111111111111111", [], "4111111111111111111"),
        ("30569309025904", [], "30569309025904"),
        ("3056 9309 0259 04", [], "3056 9309 0259 04"),
        ("40000000000000006", [], "40000000000000006"),
        ("400000000000000002", [], "400000000000000002"),
        ("42 42 42 42 42 42 42", [], "42 42 42 42 42 42 42"),
    ],
)
def test_the_documented_card_rule_case_by_case(
    line: str, candidates: list[str], version_3: str
) -> None:
    assert card_candidates(line) == candidates
    assert redactor("3").text(line) == version_3


@given(st.text(string.digits, min_size=1, max_size=24))
def test_the_oracle_and_the_redactor_agree_on_the_luhn_check(digits: str) -> None:
    assert luhn_passes(digits) == luhn_valid(digits)


def test_version_3_on_every_list_of_500_and_42() -> None:
    """Every list of 1 to 12 words drawn from `500` and `42`, the two bare numbers of `WORDS`:
    8,190 lines, the family of the lines that used to fail `test_ordinary_log_text_is_unchanged`.
    Version 3 is frozen, so the counts are constants. No line without a candidate is changed:
    the ordinary text property, exhaustive on this family. The rest is known and recorded in
    docs/RESULTS.md, "Redaction version 4 backlog", item 5. 1,529 lines are masked: lists of
    small numbers read as a card (over-masking). 1,674 lines hold a candidate and come out
    unchanged, and 36 of the masked lines still hold one (under-masking): the expression takes
    at most 19 digits, its matches do not overlap, and only whole groups inside one match are
    tried, so a candidate that straddles the end of a match is not seen. The same lists before
    `12:00:00`, whose `12` can end a card: 1,555 are masked, 26 of them up to that `12`."""
    lines = [
        " ".join(words)
        for size in range(1, 13)
        for words in itertools.product(["500", "42"], repeat=size)
    ]
    version_3 = redactor("3")
    masked = [line for line in lines if version_3.text(line) != line]
    with_candidate = [line for line in lines if card_candidates(line)]
    assert len(lines) == 8190
    assert [line for line in masked if no_card(line)] == []
    assert len(masked) == 1529
    assert len(with_candidate) == 3203
    assert len(set(with_candidate) - set(masked)) == 1674
    assert len([line for line in masked if card_candidates(version_3.text(line))]) == 36
    timed = {f"{line} 12:00:00": version_3.text(f"{line} 12:00:00") for line in lines}
    masked_timed = [line for line, out in timed.items() if out != line]
    assert [line for line in masked_timed if no_card(line)] == []
    assert len(masked_timed) == 1555
    assert sum("[CARD]:00:00" in out for out in timed.values()) == 26


def test_a_list_of_small_numbers_that_passes_the_rule_is_masked_by_version_3() -> None:
    """Known over-masking of version 3, pinned (docs/RESULTS.md, "Redaction version 4 backlog",
    item 5). Eight `42` are 16 digits that start with 4 and pass the Luhn check. The `12` of a
    time can end such a run: the time loses its hour."""
    assert card_candidates("42 42 42 42 42 42 42 42") == ["42 42 42 42 42 42 42 42"]
    assert redactor("3").text("42 42 42 42 42 42 42 42") == "[CARD]"
    assert card_candidates("42 500 500 42 42 42 12:00:00") == ["42 500 500 42 42 42 12"]
    assert redactor("3").text("42 500 500 42 42 42 12:00:00") == "[CARD]:00:00"


@pytest.mark.parametrize(
    ("line", "candidates", "version_3"),
    [
        # The match, `500 500 4111 1111 1111`, has 18 digits and no run of whole groups is a card.
        ("500 500 4111 1111 1111 1111", ["4111 1111 1111 1111"], "500 500 4111 1111 1111 1111"),
        # A year is enough: the match, `2025 4111 1111 1111`, has 16 digits that fail Luhn.
        ("2025 4111 1111 1111 1111", ["4111 1111 1111 1111"], "2025 4111 1111 1111 1111"),
        # The match is `2025 30000 4111 1111`. Its run `2025 30000 4111` is a card by the rule and
        # is masked: 12 of the card's 16 digits stay after the mark, and they are no card.
        (
            "2025 30000 4111 1111 1111 1111",
            ["2025 30000 4111", "4111 1111 1111 1111"],
            "[CARD] 1111 1111 1111",
        ),
        # The match, 19 digits, holds the whole card. Of its runs of 4 groups, two are cards and
        # the first takes the mark: `204 4111 1111 1111`, 15 digits. The last group stays visible.
        (
            "204 4111 1111 1111 1111",
            ["204 4111 1111 1111", "4111 1111 1111 1111"],
            "[CARD] 1111",
        ),
    ],
)
def test_a_grouped_card_after_other_numbers_is_missed_by_version_3(
    line: str, candidates: list[str], version_3: str
) -> None:
    """Known under-masking of version 3, pinned (docs/RESULTS.md, "Redaction version 4 backlog",
    item 5). A match holds at most 19 digits, so one that starts 4 digits or more before a card
    of 16 digits in groups cannot hold it whole. Inside a match, the run with the most groups that
    is a card by the rule takes the mark, the first one if several, even when it starts before
    the real card. Either way the real card can be missed, wholly or in part. The same card in
    one piece is masked."""
    assert card_candidates(line) == candidates
    assert redactor("3").text(line) == version_3
    one_piece = line.replace("4111 1111 1111 1111", "4111111111111111")
    assert redactor("3").text(one_piece) == one_piece.replace("4111111111111111", "[CARD]")


def test_luhn() -> None:
    assert luhn_valid("4111111111111111")
    assert not luhn_valid("4111111111111112")
