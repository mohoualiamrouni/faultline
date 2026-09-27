"""Digests never exceed their token budget (M1 acceptance: property tests)."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.tools.budget import MIN_BUDGET, estimate_tokens, fit_to_budget
from faultline.tools.registry import ToolContext, ToolRegistry
from tests.unit.tools.conftest import TOOL_CALLS, call

lines = st.text(max_size=300).map(lambda text: text.replace("\n", " "))
budgets = st.integers(min_value=MIN_BUDGET, max_value=2000)


@given(st.lists(lines, max_size=4), st.lists(lines, max_size=200), budgets)
def test_fitted_text_is_within_budget(header: list[str], rows: list[str], budget: int) -> None:
    fitted = fit_to_budget(header, rows, budget)
    assert estimate_tokens(fitted.text) <= budget


@given(st.lists(lines, max_size=3), st.lists(lines, max_size=100), budgets)
def test_truncated_iff_rows_were_dropped(header: list[str], rows: list[str], budget: int) -> None:
    fitted = fit_to_budget(header, rows, budget)
    assert fitted.truncated == (fitted.rows_shown < len(rows))
    shown = fitted.text.split("\n")
    if fitted.truncated:
        assert shown[-1] == f"[{len(rows) - fitted.rows_shown} more rows not shown]"


@given(st.lists(lines, max_size=3), st.lists(lines, max_size=50))
def test_everything_fits_in_a_large_budget(header: list[str], rows: list[str]) -> None:
    fitted = fit_to_budget(header, rows, 10**6)
    assert not fitted.truncated
    assert fitted.text == "\n".join([*header, *rows])


def test_estimate_is_bytes_over_three_rounded_up() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abc") == 1
    assert estimate_tokens("abcd") == 2
    assert estimate_tokens("é") == 1  # two UTF-8 bytes


def test_a_budget_below_the_minimum_is_refused() -> None:
    with pytest.raises(ValueError, match="at least"):
        fit_to_budget(["x"], [], MIN_BUDGET - 1)


@pytest.mark.parametrize("budget", [MIN_BUDGET, 60, 120, 800])
@pytest.mark.parametrize("name", sorted(TOOL_CALLS))
async def test_every_tool_digest_fits_its_budget(
    registry: ToolRegistry, context: ToolContext, name: str, budget: int
) -> None:
    small = context.__class__(**{**context.__dict__, "token_budget": budget})
    result = await registry.call(small, call(TOOL_CALLS[name]))
    assert estimate_tokens(result.digest) <= budget
    assert result.stats.estimated_tokens <= budget
