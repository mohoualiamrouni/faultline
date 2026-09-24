"""OpenTelemetry traces of Faultline itself (SPEC 9).

Faultline's own spans go to Phoenix over OTLP/HTTP, never to the demo's Jaeger: the investigator
must not investigate itself. With no endpoint configured, spans are recorded but not exported, and
a log line says so. Tests pass their own exporter (for example `InMemorySpanExporter`).
"""

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.semconv.attributes import service_attributes
from pydantic import AnyHttpUrl

from faultline import __version__
from faultline.observability.logging import get_logger

SERVICE_NAME = "faultline"
OTLP_TRACES_PATH = "/v1/traces"
EXPORT_TIMEOUT_SECONDS = 10.0

log = get_logger(__name__)


def otlp_traces_url(endpoint: AnyHttpUrl | None) -> str | None:
    """The OTLP/HTTP traces URL for a collector base URL, or None when export is disabled."""
    if endpoint is None:
        return None
    base = str(endpoint).rstrip("/")
    return base if base.endswith(OTLP_TRACES_PATH) else base + OTLP_TRACES_PATH


def build_tracer_provider(
    endpoint: AnyHttpUrl | None, *, exporter: SpanExporter | None = None
) -> TracerProvider:
    """A tracer provider for the `faultline` service.

    `exporter`, when given, receives every span synchronously (tests). Otherwise spans are batched
    to the OTLP endpoint, or kept local when `endpoint` is None.
    """
    resource = Resource.create(
        {
            service_attributes.SERVICE_NAME: SERVICE_NAME,
            service_attributes.SERVICE_VERSION: __version__,
        }
    )
    provider = TracerProvider(resource=resource)
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        return provider
    url = otlp_traces_url(endpoint)
    if url is None:
        log.info("tracing.export_disabled", reason="FAULTLINE_OTLP_ENDPOINT is not set")
        return provider
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=url, timeout=EXPORT_TIMEOUT_SECONDS))
    )
    log.info("tracing.export_enabled", endpoint=url)
    return provider


def configure_tracing(endpoint: AnyHttpUrl | None) -> TracerProvider:
    """Build the provider and install it as the global one. Call once at process start."""
    provider = build_tracer_provider(endpoint)
    trace.set_tracer_provider(provider)
    return provider
