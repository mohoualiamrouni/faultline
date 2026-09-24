from typing import Any, ClassVar

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import AnyHttpUrl

from faultline import __version__
from faultline.observability import tracing
from faultline.observability.tracing import build_tracer_provider, otlp_traces_url


def test_span_carries_service_resource() -> None:
    exporter = InMemorySpanExporter()
    provider = build_tracer_provider(None, exporter=exporter)
    with provider.get_tracer("test").start_as_current_span("gateway.call") as span:
        span.set_attribute("faultline.agent", "triage")
    [finished] = exporter.get_finished_spans()
    assert finished.name == "gateway.call"
    assert finished.attributes == {"faultline.agent": "triage"}
    assert finished.resource.attributes["service.name"] == "faultline"
    assert finished.resource.attributes["service.version"] == __version__


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        (None, None),
        ("http://localhost:6006", "http://localhost:6006/v1/traces"),
        ("http://localhost:6006/", "http://localhost:6006/v1/traces"),
        ("http://phoenix:6006/v1/traces", "http://phoenix:6006/v1/traces"),
    ],
)
def test_otlp_traces_url(endpoint: str | None, expected: str | None) -> None:
    assert otlp_traces_url(None if endpoint is None else AnyHttpUrl(endpoint)) == expected


class ExporterSpy:
    created: ClassVar[list[dict[str, Any]]] = []

    def __init__(self, **kwargs: Any) -> None:
        ExporterSpy.created.append(kwargs)

    def export(self, spans: Any) -> None:  # pragma: no cover - never reached in these tests
        raise AssertionError("no export expected")

    def shutdown(self) -> None:
        pass


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> type[ExporterSpy]:
    ExporterSpy.created = []
    monkeypatch.setattr(tracing, "OTLPSpanExporter", ExporterSpy)
    return ExporterSpy


def test_no_endpoint_creates_no_exporter(spy: type[ExporterSpy]) -> None:
    build_tracer_provider(None).shutdown()
    assert spy.created == []


def test_endpoint_creates_otlp_exporter_with_timeout(spy: type[ExporterSpy]) -> None:
    build_tracer_provider(AnyHttpUrl("http://localhost:6006")).shutdown()
    assert spy.created == [
        {"endpoint": "http://localhost:6006/v1/traces", "timeout": tracing.EXPORT_TIMEOUT_SECONDS}
    ]
