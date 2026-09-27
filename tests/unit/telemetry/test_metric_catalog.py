"""The metric catalog: one template per catalog name, a stable hash, a fixed grid."""

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from faultline.domain.base import TimeWindow
from faultline.telemetry import metric_catalog as mc
from faultline.telemetry.timeparse import EPOCH


def test_every_catalog_name_has_exactly_one_template() -> None:
    assert sorted(entry.name for entry in mc.CATALOG) == sorted(mc.catalog_names())


def test_hash_is_stable() -> None:
    assert mc.catalog_sha256() == mc.catalog_sha256()
    assert mc.catalog_sha256(tuple(reversed(mc.CATALOG))) == mc.catalog_sha256()


@pytest.mark.parametrize("field", ["name", "promql", "service_label", "unit"])
def test_hash_changes_with_any_template_field(field: str) -> None:
    first = mc.CATALOG[0]
    value: Any = "latency_p50_ms" if field == "name" else getattr(first, field) + " "
    changed = (dataclasses.replace(first, **{field: value}), *mc.CATALOG[1:])
    assert mc.catalog_sha256(changed) != mc.catalog_sha256()


def test_hash_changes_with_step_and_rate_window_but_not_verification() -> None:
    assert mc.catalog_sha256(step=timedelta(seconds=30)) != mc.catalog_sha256()
    assert mc.catalog_sha256(rate_window="5m") != mc.catalog_sha256()
    verified = tuple(dataclasses.replace(entry, verified=True) for entry in mc.CATALOG)
    assert mc.catalog_sha256(verified) == mc.catalog_sha256()


def test_no_template_has_a_service_placeholder() -> None:
    # Service names never enter PromQL: live mode filters the all-services result in Python.
    for entry in mc.CATALOG:
        assert "{service" not in entry.promql
        assert "=~" not in entry.promql


def test_align_to_the_grid() -> None:
    start = datetime(2026, 9, 27, 12, 0, 7, tzinfo=UTC)
    aligned = mc.align(TimeWindow(start=start, end=start + timedelta(seconds=50)))
    assert aligned.start == datetime(2026, 9, 27, 12, 0, 0, tzinfo=UTC)
    assert aligned.end == datetime(2026, 9, 27, 12, 1, 0, tzinfo=UTC)


times = st.datetimes(
    min_value=datetime(2000, 1, 1),  # noqa: DTZ001
    max_value=datetime(2100, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC),
)


@given(times, st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=1)))
def test_aligned_window_contains_the_window_and_sits_on_the_grid(
    start: datetime, length: timedelta
) -> None:
    window = TimeWindow(start=start, end=start + length)
    aligned = mc.align(window)
    assert aligned.start <= window.start <= window.end <= aligned.end
    assert (aligned.start - EPOCH) % mc.STEP == timedelta(0)
    assert (aligned.end - EPOCH) % mc.STEP == timedelta(0)
    assert aligned.start > window.start - mc.STEP
    assert aligned.end < window.end + mc.STEP
    assert mc.align(aligned) == aligned
