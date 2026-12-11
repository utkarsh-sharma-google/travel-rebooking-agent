"""OpenTelemetry distributed tracing linking request, agent, tool, and memory spans."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Span, Status, StatusCode, Tracer

_TRACER_PROVIDER: TracerProvider | None = None
_MEMORY_EXPORTER: InMemorySpanExporter | None = None


def configure_tracing(
    *,
    service_name: str = "travel-rebooking-agent",
    otlp_endpoint: str = "",
    enable_in_memory_exporter: bool = False,
    custom_exporter: SpanExporter | None = None,
) -> InMemorySpanExporter | None:
    """Configure OpenTelemetry TracerProvider with OTLP or in-memory span export.

    Args:
        service_name: Service resource attribute attached to all spans.
        otlp_endpoint: Optional OTLP HTTP/gRPC endpoint (e.g., Cloud Trace Collector).
        enable_in_memory_exporter: When True, attaches an InMemorySpanExporter for tests/auditing.
        custom_exporter: Optional custom OpenTelemetry SpanExporter.

    Returns:
        The attached InMemorySpanExporter when enabled, else None.
    """
    global _TRACER_PROVIDER, _MEMORY_EXPORTER

    # OpenTelemetry allows setting the global TracerProvider only once per process.
    # Reusing the existing provider avoids override warnings while letting tests clear
    # or attach an InMemorySpanExporter cleanly across runs.
    if _TRACER_PROVIDER is not None:
        if enable_in_memory_exporter:
            if _MEMORY_EXPORTER is None:
                _MEMORY_EXPORTER = InMemorySpanExporter()
                _TRACER_PROVIDER.add_span_processor(SimpleSpanProcessor(_MEMORY_EXPORTER))
            else:
                _MEMORY_EXPORTER.clear()
        return _MEMORY_EXPORTER

    resource = Resource.create({"service.name": service_name})
    provider = TracerProvider(resource=resource)

    if otlp_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint)))
        except Exception:
            # Keep tracing active with local processors even if OTLP exporter is unavailable.
            pass

    if custom_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(custom_exporter))

    memory_exporter: InMemorySpanExporter | None = None
    if enable_in_memory_exporter:
        memory_exporter = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(memory_exporter))

    _TRACER_PROVIDER = provider
    _MEMORY_EXPORTER = memory_exporter
    trace.set_tracer_provider(provider)
    return memory_exporter


def get_tracer(name: str = "travel_rebooking_agent") -> Tracer:
    """Return an OpenTelemetry tracer bound to the active provider."""
    if _TRACER_PROVIDER is not None:
        return _TRACER_PROVIDER.get_tracer(name)
    return trace.get_tracer(name)


def get_current_trace_context() -> dict[str, str]:
    """Extract current active `trace_id` and `span_id` hex strings for log correlation."""
    span = trace.get_current_span()
    span_context = span.get_span_context() if span is not None else None
    if span_context is not None and span_context.is_valid:
        return {
            "trace_id": f"{span_context.trace_id:032x}",
            "span_id": f"{span_context.span_id:016x}",
        }
    return {"trace_id": "none", "span_id": "none"}


@contextmanager
def start_span(
    name: str,
    *,
    attributes: dict[str, Any] | None = None,
    tracer_name: str = "travel_rebooking_agent",
) -> Iterator[Span]:
    """Context manager creating a linked OpenTelemetry child span with safe error recording."""
    tracer = get_tracer(tracer_name)
    with tracer.start_as_current_span(name) as span:
        if attributes:
            for key, value in attributes.items():
                if value is not None:
                    span.set_attribute(
                        key, str(value) if not isinstance(value, (bool, int, float)) else value
                    )
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            raise
