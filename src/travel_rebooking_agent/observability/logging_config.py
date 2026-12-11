"""Structured JSON logging with automatic OpenTelemetry trace correlation and PII scrubbing."""

from __future__ import annotations

import logging
import sys
from typing import Any, TextIO

import structlog

from travel_rebooking_agent.observability.pii_redactor import PiiRedactor, get_pii_redactor
from travel_rebooking_agent.observability.tracing import get_current_trace_context

_CONFIGURED = False


def _inject_trace_context(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """Attach active OpenTelemetry trace_id and span_id to every JSON log entry."""
    ctx = get_current_trace_context()
    event_dict.setdefault("trace_id", ctx["trace_id"])
    event_dict.setdefault("span_id", ctx["span_id"])
    return event_dict


def _make_pii_scrub_processor(redactor: PiiRedactor) -> Any:
    """Create a structlog processor that actively scrubs PII from every event field."""

    def _scrub_pii(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
        return redactor.redact_value(event_dict)

    return _scrub_pii


def configure_logging(
    *,
    log_level: str = "INFO",
    stream: TextIO | None = None,
    redactor: PiiRedactor | None = None,
    force: bool = False,
) -> None:
    """Configure process-wide structured JSON logging via `structlog`.

    Args:
        log_level: Logging severity threshold (e.g., INFO, DEBUG, WARNING).
        stream: Output stream (defaults to stderr so CLI stdout stays clean).
        redactor: Optional custom PiiRedactor; defaults to the global redactor.
        force: Reconfigure even if logging was previously initialized (useful in tests).
    """
    global _CONFIGURED
    if _CONFIGURED and not force:
        return

    level = getattr(logging, log_level.upper(), logging.INFO)
    active_redactor = redactor or get_pii_redactor()
    target_stream = stream or sys.stderr

    logging.basicConfig(
        format="%(message)s",
        stream=target_stream,
        level=level,
        force=True,
    )

    # Processor order matters: inject OpenTelemetry trace_id/span_id first, then actively
    # scrub PII across all structured fields before serializing to single-line JSON.
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _inject_trace_context,
            _make_pii_scrub_processor(active_redactor),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=target_stream),
        cache_logger_on_first_use=False,
    )
    _CONFIGURED = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a structured JSON logger bound with component metadata."""
    if not _CONFIGURED:
        configure_logging()
    return structlog.get_logger(component=name)
