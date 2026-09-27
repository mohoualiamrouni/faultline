"""Token budgets for digests (SPEC 6.4 rule 2, CLAUDE.md rule 4).

`estimate_tokens` is conservative on purpose: one token per three UTF-8 bytes, rounded up.
Claude's tokenizers produce fewer tokens than that on English, digits and ISO timestamps, and the
budget must hold without calling the tokenizer (unit tests and replay make no network call). M3
compares the estimate with `count_tokens` on recorded digests (M1 plan, risk 2).

`fit_to_budget` keeps the header whole and drops rows from the tail, then says how many were
dropped. A digest never exceeds its budget: when even the header does not fit, it is cut and says
so. All functions are pure.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

DEFAULT_BUDGET: Final = 800
BYTES_PER_TOKEN: Final = 3
MIN_BUDGET: Final = 32
MIN_CUT_ROOM: Final = 16  # tokens a cut header needs for its marker


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text.encode("utf-8")) / BYTES_PER_TOKEN)


@dataclass(frozen=True)
class Fitted:
    text: str
    rows_total: int
    rows_shown: int

    @property
    def truncated(self) -> bool:
        return self.rows_shown < self.rows_total


def fit_to_budget(
    header: Sequence[str], rows: Sequence[str], budget: int, footer: Sequence[str] = ()
) -> Fitted:
    """Header lines, then as many rows as fit, then a line counting the rows left out, then the
    footer. The footer (for example the closing line of a data block) is always kept."""
    if budget < MIN_BUDGET:
        raise ValueError(f"a digest budget is at least {MIN_BUDGET} tokens")
    lines = list(header)
    for shown, row in enumerate(rows):
        left_out = len(rows) - shown - 1
        candidate = [*lines, row, *([_more(left_out)] if left_out else []), *footer]
        if estimate_tokens("\n".join(candidate)) > budget:
            tail = [_more(len(rows) - shown), *footer]
            return Fitted(_with_tail(lines, tail, budget), len(rows), shown)
        lines.append(row)
    text = "\n".join([*lines, *footer])
    if estimate_tokens(text) > budget:  # only the header and footer can be too long here
        return Fitted(_with_tail(list(header), list(footer), budget), len(rows), len(rows))
    return Fitted(text, len(rows), len(rows))


def _with_tail(lines: list[str], tail: list[str], budget: int) -> str:
    """The lines then the tail, cutting the lines if needed so the tail (the count of rows left
    out, the footer) is never lost; if even the tail is too long, everything is cut."""
    text = "\n".join([*lines, *tail])
    if estimate_tokens(text) <= budget:
        return text
    tail_text = "\n".join(tail)
    room = budget - estimate_tokens("\n" + tail_text) if tail else budget
    if room < MIN_CUT_ROOM:
        return _cut(text, budget)
    return _cut("\n".join(lines), room) + ("\n" + tail_text if tail else "")


def _more(count: int) -> str:
    return f"[{count} more rows not shown]"


def _cut(text: str, budget: int) -> str:
    marker = "\n[header cut to fit the token budget]"
    room = max(0, budget * BYTES_PER_TOKEN - len(marker.encode("utf-8")))
    return text.encode("utf-8")[:room].decode("utf-8", errors="ignore") + marker
